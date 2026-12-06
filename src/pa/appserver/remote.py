"""The app away from home, through the owner's tailnet (AD-41).

Three parts. (1) The `Host` and `Origin` rules of the remote listener: only the PC's tailnet HTTPS
name. (2) `RemoteControl`, the desktop switch: status, and the two changes "turn on" and "turn
off". (3) The desktop-only routes under `/api/v1/setup/remote`. A request that came in on the
remote listener never reaches them: the guard keeps `/api/v1/setup` off every network listener.

Turning on or off is a held setup change (`SetupHolds`, kinds `remote_on` and `remote_off`): it
shows in the confirmation list with the exact fixed command (`pa.ops.tailscale`) as its preview and
needs the one-use code, like every other setup change.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import (
    BlockingRunner,
    error_response,
    header_values,
    json_document,
    json_response,
)
from pa.appserver.auth import SessionOrigin, Sessions, bearer_token
from pa.appserver.codes import session_key
from pa.channel.card_parts import Origin, Part, fixed_part, quoted_part
from pa.connectors.whatsapp import write_private
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.ops.logging import log_activity
from pa.ops.tailscale import (
    Runner,
    TailscaleStatus,
    command_text,
    read_status,
    serve_off_args,
    serve_on_args,
    serve_safe,
    turn_off,
    turn_on,
)

if TYPE_CHECKING:
    from pa.appserver.server import RemoteListener
    from pa.appserver.setup import SetupHolds

REMOTE_SETUP = "/api/v1/setup/remote"
STATUS_TTL = timedelta(seconds=10)  # the status route runs a program: at most once in 10 s


def remote_host_allowed(values: Iterable[bytes], name: str | None) -> bool:
    """Exactly one `Host` header, equal to the tailnet name (case-insensitive, no port)."""
    found = list(values)
    if name is None or len(found) != 1:
        return False
    try:
        return found[0].decode("ascii").lower() == name
    except UnicodeDecodeError:
        return False


def remote_origin_allowed(origins: list[bytes], fetch_site: list[bytes], name: str | None) -> bool:
    """The `/api` rule of the loopback listener, with `https://<tailnet name>` as the one origin."""
    if name is None or len(origins) > 1 or len(fetch_site) > 1:
        return False
    if origins and origins[0].decode("ascii", "replace").lower() != f"https://{name}":
        return False
    return not fetch_site or fetch_site[0].decode("ascii", "replace").lower() in {
        "same-origin",
        "none",
    }


def remote_state_file(data_dir: Path) -> Path:
    return data_dir / "app" / "remote.json"


def pair_url(name: str, code: str, secret: str) -> str:
    return f"https://{name}/pair#c={code}&s={secret}"


@dataclass(slots=True)
class RemoteControl:
    """What the desktop switch needs. `listener` is the remote listener the runtime owns."""

    listener: RemoteListener
    clock: Clock
    state_file: Path
    run: Runner
    _seen: tuple[datetime, TailscaleStatus] | None = None

    def wanted(self) -> bool:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and data.get("on") is True

    def _remember(self, on: bool) -> None:
        write_private(self.state_file, json.dumps({"on": on}))

    def restore(self) -> bool:
        """At start-up: listen again when remote access was left on and Tailscale still says so."""
        if not self.wanted():
            return False
        status = read_status(self.run)
        if not status.ready or not serve_safe(self.run, self.listener.port):
            return False  # a Funnel or a foreign handler on 443: stay closed
        self.listener.name = status.name
        self.listener.open()
        return True

    def _cached_status(self) -> TailscaleStatus:
        now = self.clock.now()
        if self._seen is None or now - self._seen[0] >= STATUS_TTL:
            self._seen = (now, read_status(self.run))
        return self._seen[1]

    def status(self) -> dict[str, object]:
        s = self._cached_status()
        port = self.listener.port
        return {
            "schema": 1,
            "installed": s.installed,
            "signed_in": s.signed_in,
            "https_enabled": s.https_enabled,
            "name": s.name,
            "on": self.listener.active,
            "command_on": command_text(serve_on_args(port)),
            "command_off": command_text(serve_off_args()),
        }

    def prepare(self, on: bool) -> tuple[str, Callable[[], str]] | None:
        """The exact command and the function that runs it, or None when the PC is not ready to
        turn on. Nothing runs here: the function runs once the owner's code was spent."""
        if on and not (read_status(self.run).ready and serve_safe(self.run, self.listener.port)):
            return None
        args = serve_on_args(self.listener.port) if on else serve_off_args()
        return command_text(args), self._turn_on if on else self._turn_off

    def _turn_on(self) -> str:
        status = read_status(self.run)
        if not status.ready or not turn_on(self.run, self.listener.port):
            raise RuntimeError("remote access was not turned on")
        self._seen = None
        self.listener.name = status.name
        self._remember(True)
        self.listener.open()
        log_activity("app", "remote_on")
        return "Remote access is on."

    def _turn_off(self) -> str:
        self.listener.close()  # closed first: a failed command never leaves the listener open
        self._remember(False)
        self.listener.name = None
        self._seen = None
        log_activity("app", "remote_off")
        if not turn_off(self.run, self.listener.port):
            raise RuntimeError("the Tailscale forward was not removed")
        return "Remote access is off."


def remote_routes(
    *,
    control: RemoteControl | None,
    sessions: Sessions,
    blocking: BlockingRunner,
    holds: SetupHolds | None = None,
) -> list[Route]:
    if control is None:
        return []

    def desktop(request: Request) -> str | None:
        """The session key of the desktop's loopback app session, else None."""
        token = bearer_token(header_values(request.scope, b"authorization"))
        info = sessions.info(token)
        if (
            token is None
            or info is None
            or info.origin is not SessionOrigin.LOOPBACK
            or info.interface is not OwnerInterface.APP
        ):
            return None
        return session_key(token)

    async def get_status(request: Request) -> Response:
        if desktop(request) is None:
            return error_response(403, "lan_read_only")
        return json_response(200, json_document(await blocking(control.status)))

    def held(on: bool) -> Callable[[Request], Awaitable[Response]]:
        async def handler(request: Request) -> Response:
            owner = desktop(request)
            if owner is None:
                return error_response(403, "lan_read_only")
            if holds is None:
                return error_response(503, "no_confirmations")
            made = await blocking(lambda: control.prepare(on))
            if made is None:
                return error_response(409, "remote_not_ready")
            command, apply = made
            preview: list[Part] = [
                fixed_part("Turn remote access " + ("on" if on else "off") + " by running: "),
                quoted_part(command, Origin.OWNER),
            ]
            kind = "remote_on" if on else "remote_off"
            item_id, _ = holds.hold(owner, kind, {}, preview, apply)
            body = {"schema": 1, "confirmation_id": item_id}
            return json_response(202, json_document(body))

        return handler

    return [
        Route(REMOTE_SETUP, get_status, methods=["GET"]),
        Route(f"{REMOTE_SETUP}/on", held(True), methods=["POST"]),
        Route(f"{REMOTE_SETUP}/off", held(False), methods=["POST"]),
    ]


__all__ = [
    "REMOTE_SETUP",
    "RemoteControl",
    "pair_url",
    "remote_host_allowed",
    "remote_origin_allowed",
    "remote_routes",
    "remote_state_file",
]
