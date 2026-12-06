"""The desktop-only routes for the live browser and watched sites (AD-42, BROWSER-1).

The contract is `docs/slices/BROWSER-contract.md`. Every route goes through the setup gate
(`SetupGate`: a loopback app session, its budget, the body's shape) and the server's guard, which
answers `403 desktop_only` on the network listener before a handler runs. Adding and removing a
site are held setup changes in the same `SetupHolds` the confirmation routes decide, so the owner
confirms them with the one-use app code and any rule the desk applies to setup holds applies
here too. Sign-in and read are jobs in the same `Jobs` table, under one kind, so one browser job
runs at a time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import error_response, json_document, json_response, utc_text
from pa.appserver.setup import (
    SETUP_PREFIX,
    JobOutput,
    SetupDeps,
    SetupGate,
    Work,
)
from pa.channel.card_parts import Origin, Part, fixed_part, quoted_part
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.ops.logging import log_activity

BROWSER_JOB = "browser"  # one kind for sign-in and read: one browser job at a time
FIELDS = frozenset({"name", "host", "family"})
# The bundled course-deadline read, in the order its steps run (`bundled_leho_workflow`).
STEPS_TEXT = (
    ". John AI opens its start page, waits for the To Do list and reads each item's title, course "
    "and due date. It never types, presses a button that changes anything, or sends anything."
)


COURSE_DEADLINES = "course_deadlines"  # the one family the app may add (AD-42 item 4)
MAX_ASSET_HOSTS = 3


class _State(Protocol):
    @property
    def value(self) -> str: ...


class BrowserSite(Protocol):
    """One watched site as the routes read it (`pa.browser.sites.BrowserSite`)."""

    @property
    def site_id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def host(self) -> str: ...
    @property
    def family(self) -> str: ...
    @property
    def signed_in(self) -> bool | None: ...
    @property
    def watching(self) -> bool: ...
    @property
    def last_read_at(self) -> datetime | None: ...
    @property
    def state(self) -> _State: ...
    @property
    def items(self) -> int: ...


class BrowserSites(Protocol):
    """The port the supervisor passes in (`pa.browser.sites.BrowserSites`): the app server
    imports no browser or workflow code (tests/policy/test_appserver_boundaries.py)."""

    def list(self, ctx: TrustedContext) -> tuple[BrowserSite, ...]: ...
    def get(self, ctx: TrustedContext, site_id: str) -> BrowserSite | None: ...
    # `site` is one this port returned; typed Any because a parameter cannot be narrowed to the
    # port's own concrete row type without importing it.
    def approved(self, ctx: TrustedContext, site: Any) -> bool: ...
    def check_new(self, family: str, host: str, asset_hosts: tuple[str, ...]) -> bool: ...
    def add(
        self, ctx: TrustedContext, name: str, host: str, asset_hosts: tuple[str, ...]
    ) -> object: ...
    def set_watch(self, ctx: TrustedContext, site_id: str, on: bool) -> bool: ...
    def delete(self, ctx: TrustedContext, site_id: str) -> None: ...
    def sign_in_now(self, ctx: TrustedContext, site_id: str) -> bool: ...
    def read_now(self, ctx: TrustedContext, site_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class BrowserSetup:
    """The watched sites and the owner context the routes act under (trusted wiring)."""

    sites: BrowserSites
    ctx: TrustedContext


def site_view(setup: BrowserSetup, site: BrowserSite) -> dict[str, object]:
    return {
        "id": site.site_id,
        "name": site.name,
        "host": site.host,
        "family": site.family,
        "approved": setup.sites.approved(setup.ctx, site),
        "signed_in": site.signed_in,
        "watching": site.watching,
        "last_read_at": None if site.last_read_at is None else utc_text(site.last_read_at),
        "state": site.state.value,
        "items": site.items,
    }


def _ok(body: dict[str, object]) -> Response:
    return json_response(200, json_document({"schema": 1, **body}))


def _accepted(key: str, value: str) -> Response:
    return json_response(202, json_document({"schema": 1, key: value}))


def browser_routes(deps: SetupDeps, gate: SetupGate, *, confirmable: bool) -> list[Route]:
    setup = deps.browser
    if setup is None:
        return []
    sites, ctx = setup.sites, setup.ctx

    async def site_of(request: Request) -> BrowserSite | Response:
        site_id: str = request.path_params["site_id"]
        found = await gate.call(lambda: sites.get(ctx, site_id))
        if isinstance(found, Response):
            return found
        return error_response(404, "not_found") if found is None else found

    def start_job(owner: str, work: Work) -> Response:
        started = deps.jobs.start(owner, BROWSER_JOB, work)
        if started is None:
            return error_response(409, "job_running")
        log_activity("setup", "job_started", source=BROWSER_JOB)
        return _accepted("job_id", started)

    async def listing(request: Request) -> Response:
        found = gate.desktop(request)
        if isinstance(found, Response):
            return found
        rows = await gate.call(lambda: [site_view(setup, s) for s in sites.list(ctx)])
        return rows if isinstance(rows, Response) else _ok({"sites": rows})

    async def add(request: Request) -> Response:
        posted = await gate.posted(request, FIELDS, frozenset({"asset_hosts"}))
        if isinstance(posted, Response):
            return posted
        body = posted[1]
        name, host, family = body["name"], body["host"], body["family"]
        assets = body.get("asset_hosts", [])
        if (
            not isinstance(name, str)
            or not name.isprintable()
            or not isinstance(host, str)
            or family != COURSE_DEADLINES
            or not isinstance(assets, list)
            or len(assets) > MAX_ASSET_HOSTS
            or not all(isinstance(a, str) for a in assets)
        ):
            return error_response(400, "bad_body")
        name, host = name.strip(), host.strip().lower()
        asset_hosts = tuple(str(a).strip().lower() for a in assets)
        # Refused here when the host is not one a read-only deadline read may use (an IP, a path,
        # a port), so the owner never confirms a site that could not be added.
        if not sites.check_new(str(family), host, asset_hosts):
            return error_response(400, "bad_body")
        if not 1 <= len(name) <= 40:
            return error_response(400, "bad_body")
        if not confirmable:
            return error_response(503, "no_confirmations")
        preview: list[Part] = [
            fixed_part("Watch the site "),
            quoted_part(name, Origin.OWNER),
            fixed_part(" at "),
            quoted_part(host, Origin.OWNER),
        ]
        if asset_hosts:
            preview += [
                fixed_part(" (also loads "),
                quoted_part(", ".join(asset_hosts), Origin.OWNER),
                fixed_part(")"),
            ]
        preview.append(fixed_part(STEPS_TEXT))

        def apply() -> str:
            sites.add(ctx, name, host, asset_hosts)
            return "The site was added."

        item_id, _ = deps.holds.hold(
            posted[0],  # bound to the asking session: no other session can decide it
            "browser_site_add",
            {"name": name, "host": host, "assets": list(asset_hosts)},
            preview,
            apply,
        )
        return _accepted("confirmation_id", item_id)

    async def sign_in(request: Request) -> Response:
        posted = await gate.posted(request)
        if isinstance(posted, Response):
            return posted
        site = await site_of(request)
        if isinstance(site, Response):
            return site

        def work(out: JobOutput) -> dict[str, object]:
            out.line("Sign in in the window that opened, then close it.")
            done = sites.sign_in_now(ctx, site.site_id)
            return {"signed_in": done}

        return start_job(posted[0], work)

    async def watch(request: Request) -> Response:
        posted = await gate.posted(request, frozenset({"on"}))
        if isinstance(posted, Response):
            return posted
        on = posted[1]["on"]
        if not isinstance(on, bool):
            return error_response(400, "bad_body")
        site = await site_of(request)
        if isinstance(site, Response):
            return site
        changed = await gate.call(lambda: sites.set_watch(ctx, site.site_id, on))
        return changed if isinstance(changed, Response) else _ok({"watching": changed})

    async def read(request: Request) -> Response:
        posted = await gate.posted(request)
        if isinstance(posted, Response):
            return posted
        site = await site_of(request)
        if isinstance(site, Response):
            return site

        def work(out: JobOutput) -> dict[str, object]:
            sites.read_now(ctx, site.site_id)
            after = sites.get(ctx, site.site_id)
            if after is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "the site was removed")
            return {"items": after.items, "state": after.state.value}

        return start_job(posted[0], work)

    async def remove(request: Request) -> Response:
        found = gate.desktop(request)
        if isinstance(found, Response):
            return found
        site = await site_of(request)
        if isinstance(site, Response):
            return site
        if not confirmable:
            return error_response(503, "no_confirmations")
        preview = [
            fixed_part("Remove the site "),
            quoted_part(site.name, Origin.OWNER),
            fixed_part(
                ": stop watching it and delete its browser profile, with the sign-in saved there."
            ),
        ]

        def apply() -> str:
            sites.delete(ctx, site.site_id)
            return "The site was removed."

        item_id, _ = deps.holds.hold(
            found, "browser_site_delete", {"site": site.site_id}, preview, apply
        )
        return _accepted("confirmation_id", item_id)

    p = f"{SETUP_PREFIX}/browser"
    return [
        Route(p, listing, methods=["GET"]),
        Route(f"{p}/sites", add, methods=["POST"]),
        Route(f"{p}/sites/{{site_id}}/sign-in", sign_in, methods=["POST"]),
        Route(f"{p}/sites/{{site_id}}/watch", watch, methods=["POST"]),
        Route(f"{p}/sites/{{site_id}}/read", read, methods=["POST"]),
        Route(f"{p}/sites/{{site_id}}", remove, methods=["DELETE"]),
    ]


__all__ = ["BROWSER_JOB", "BrowserSetup", "browser_routes", "site_view"]
