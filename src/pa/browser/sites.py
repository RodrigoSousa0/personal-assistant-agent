"""Watched sites (AD-42): the owner's approved deadline read, replayed as a source.

A site is a row in `browser_sites` plus a `browser_site` connection. Watching is that connection's
state (active or paused), so the supervisor's existing discovery and sync tasks replay it every
30 minutes while `john run` runs, and the existing publication, change gate, retraction and job
materialization handle the records. Each deadline is one source object keyed `<site_id>:<item_id>`;
an unchanged deadline is not published at all, a changed one is a new revision, and a deadline
that left the list is a delete event (the tombstone the retraction route flags).

The browser profile lives at `<data_dir>/browser/<site_id>`, which only John uses. Every replay
holds the service's one lock, so only one browser job runs at a time; no database transaction is
open while the browser runs.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import sqlite3
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

import anyio

from pa.browser.driver import FixtureBrowser, LiveBrowser, SiteResponder, sign_in
from pa.core.canonical import content_hash, payload_hash
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EventId, new_id
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    CursorExpired,
    EventKind,
    FlightSearch,
    ProviderPage,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.jobs import SITE_PROVIDER
from pa.db.store import Store
from pa.obligations.site_deadlines import site_item_body
from pa.workflows.bundled import (
    COURSE_DEADLINES,
    LEHO_START_PATH,
    bundled_leho_workflow,
    seed_and_approve,
)
from pa.workflows.interpreter import WorkflowInterpreter
from pa.workflows.model import (
    DEADLINE_ZONE,
    SiteStop,
    WorkflowRunResult,
    WorkflowState,
    WorkflowStop,
    validate_workflow,
)
from pa.workflows.store import WorkflowStore

__all__ = [
    "SITE_PROVIDER",
    "BrowserSite",
    "BrowserSites",
    "SiteAdapter",
    "SiteState",
    "browser_profile",
]

MAX_NAME = 40
# A sign-in window can hold the browser for up to 600 s, and a wait on a thread lock cannot be
# cancelled: every wait is bounded so stop and restart never queue behind it (audit R3).
_LOCK_WAIT_S = 5.0
BROWSER_BUSY = "browser busy, try again"
_SITE_ID = re.compile(r"site_[0-9a-f]{16}")  # what `add` creates; the sweep touches nothing else
_LOG = logging.getLogger(__name__)
MAX_ASSET_HOSTS = 3
GONE_PREFIX = "gone:"
SIGN_IN_AGAIN = "Sign in to {name} again"  # code-rendered notice (the brief's wording)
# A deadline read declares no outbound field, so `input_values` reads nothing from this; the
# interpreter's signature still takes a typed search.
_NO_SEARCH = FlightSearch(
    departure_airport="BRU",
    arrival_airport="LIS",
    outbound_date=datetime(2026, 1, 1).date(),  # noqa: DTZ001 - a date only, never an instant
    currency="EUR",
    max_stops=0,
    max_minor=1,
)


class SiteState(StrEnum):
    OK = "ok"
    SIGNED_OUT = "signed_out"
    LAYOUT_CHANGED = "layout_changed"
    NEVER_READ = "never_read"


@dataclass(frozen=True, slots=True)
class BrowserSite:
    site_id: str
    name: str
    host: str
    family: str
    workflow_id: str
    connection_id: ConnectionId
    sign_in_paths: tuple[str, ...]
    state: SiteState
    last_read_at: datetime | None
    items: int
    watching: bool
    signed_out_notified: bool

    @property
    def signed_in(self) -> bool | None:
        """Known only after a read: a sign-in stop says no, any other read says yes."""
        if self.state is SiteState.NEVER_READ:
            return None
        return self.state is not SiteState.SIGNED_OUT


def browser_profile(data_dir: Path, site_id: str) -> Path:
    return data_dir / "browser" / site_id


def _site(row: sqlite3.Row) -> BrowserSite:
    return BrowserSite(
        site_id=row["site_id"],
        name=row["name"],
        host=row["host"],
        family=row["family"],
        workflow_id=row["workflow_id"],
        connection_id=ConnectionId(row["connection_id"]),
        sign_in_paths=tuple(json.loads(row["sign_in_paths_json"])),
        state=SiteState(row["state"]),
        last_read_at=None if row["last_read_at"] is None else from_text(row["last_read_at"]),
        items=row["items"],
        watching=row["conn_state"] == ConnectionState.ACTIVE.value,
        signed_out_notified=bool(row["signed_out_notified"]),
    )


_SELECT = (
    "SELECT s.*, c.state AS conn_state FROM browser_sites s JOIN connections c"
    " ON c.owner_id = s.owner_id AND c.connection_id = s.connection_id WHERE s.owner_id = ?"
)

BrowserFactory = Callable[[BrowserSite], tuple[FixtureBrowser, SiteResponder | None]]


class BrowserSites:
    """The owner's watched sites: the rows, their reads and the source adapter over them."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        data_dir: Path,
        *,
        browsers: BrowserFactory | None = None,
        executable_path: Path | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._data_dir = data_dir
        self._workflows = WorkflowStore(store, clock)
        self._interpreter = WorkflowInterpreter(self._workflows, clock)
        self._executable = executable_path
        self._fixture = browsers is not None
        self._browsers = browsers or self._live_browser
        # One browser job at a time across the watch task, the app's jobs (each in its own thread
        # and event loop) and the chat: a thread lock, taken from a worker thread so no loop
        # blocks. Not cancellable while waiting, so a cancelled wait can never leak the lock.
        self._lock = threading.Lock()
        self._sweep_orphan_profiles()

    def _take_lock(self) -> None:
        if not self._lock.acquire(timeout=_LOCK_WAIT_S):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, BROWSER_BUSY)

    @asynccontextmanager
    async def _one_browser(self) -> AsyncIterator[None]:
        # Busy: a typed failure, and the watch's next period tries again.
        await anyio.to_thread.run_sync(self._take_lock)
        try:
            yield
        finally:
            self._lock.release()

    def _sweep_orphan_profiles(self) -> None:
        """Delete profile folders whose site row is gone (a removal that stopped half-way, or one
        from before removal deleted the folder first). Folders are listed before the rows are
        read: `add` writes the row before any browser creates the folder, so a site added
        meanwhile is never swept."""
        root = self._data_dir / "browser"
        if not root.is_dir():
            return
        found = [p for p in root.iterdir() if p.is_dir() and _SITE_ID.fullmatch(p.name)]
        if not found:
            return
        with self._store.db.reader() as conn:
            known = {r[0] for r in conn.execute("SELECT site_id FROM browser_sites")}
        for folder in found:
            if folder.name not in known:
                try:
                    shutil.rmtree(folder)
                except OSError as exc:  # in use: the next start-up tries again
                    _LOG.warning("an orphan browser profile stayed (%s)", type(exc).__name__)

    def profile(self, site_id: str) -> Path:
        return browser_profile(self._data_dir, site_id)

    def _live_browser(self, site: BrowserSite) -> tuple[FixtureBrowser, SiteResponder | None]:
        browser = LiveBrowser(
            self.profile(site.site_id),
            self._clock,
            site_id=site.site_id,
            sign_in_paths=site.sign_in_paths,
            executable_path=self._executable,
        )
        return browser, None

    # --- rows --------------------------------------------------------------------------------

    def add(
        self,
        ctx: TrustedContext,
        name: str,
        host: str,
        asset_hosts: tuple[str, ...] = (),
        *,
        family: str = COURSE_DEADLINES,
    ) -> BrowserSite:
        """Register a site and approve its bundled read. Called only after the owner confirmed
        it (the app's code card, the terminal, or fixture mode's stand-in), which is the owner
        approval of the workflow. Unwatched until the owner switches watching on."""
        name, host = name.strip(), host.strip().lower()
        if family != COURSE_DEADLINES:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown site family")
        if not 1 <= len(name) <= MAX_NAME or len(asset_hosts) > MAX_ASSET_HOSTS:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid site name or asset hosts")
        if self.by_name(ctx, name) is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "a site with that name exists")
        site_id = "site_" + secrets.token_hex(8)
        workflow = validate_workflow(
            bundled_leho_workflow(f"{family}_{site_id[5:]}", host, tuple(asset_hosts))
        )
        now = self._clock.now()
        connection_id = ConnectionId(new_id("conn"))
        self._store.connections.register_connection(
            ctx,
            Connection(
                connection_id=connection_id,
                owner_id=ctx.owner_id,
                provider=SITE_PROVIDER,
                provider_principal=host,
                state=ConnectionState.PAUSED,
                generation=1,
            ),
            now,
        )
        seed_and_approve(self._workflows, ctx, workflow)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO browser_sites (owner_id, site_id, name, host, family, workflow_id,"
                " connection_id, sign_in_paths_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    ctx.owner_id,
                    site_id,
                    name,
                    host,
                    family,
                    workflow.workflow_id,
                    connection_id,
                    "[]",
                    to_text(now),
                ),
            )
        return self.must_get(ctx, site_id)

    def list(self, ctx: TrustedContext) -> tuple[BrowserSite, ...]:
        with self._store.db.reader() as conn:
            rows = conn.execute(_SELECT + " ORDER BY s.name", (ctx.owner_id,)).fetchall()
        return tuple(_site(r) for r in rows)

    def get(self, ctx: TrustedContext, site_id: str) -> BrowserSite | None:
        with self._store.db.reader() as conn:
            row = conn.execute(_SELECT + " AND s.site_id = ?", (ctx.owner_id, site_id)).fetchone()
        return None if row is None else _site(row)

    def by_name(self, ctx: TrustedContext, name: str) -> BrowserSite | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                _SELECT + " AND lower(s.name) = lower(?)", (ctx.owner_id, name.strip())
            ).fetchone()
        return None if row is None else _site(row)

    def must_get(self, ctx: TrustedContext, site_id: str) -> BrowserSite:
        site = self.get(ctx, site_id)
        if site is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown site")
        return site

    def set_watch(self, ctx: TrustedContext, site_id: str, on: bool) -> bool:
        site = self.must_get(ctx, site_id)
        state = ConnectionState.ACTIVE if on else ConnectionState.PAUSED
        self._store.connections.set_connection_state(
            ctx, site.connection_id, state, self._clock.now()
        )
        return on

    def record_read(self, ctx: TrustedContext, site_id: str, result: WorkflowRunResult) -> bool:
        """Store the outcome of one read. True exactly once per sign-out: the site just became
        signed out and the owner has not been told yet (the caller sends the notice)."""
        state = _state_of(result)
        items = len(result.items)
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT state, items, signed_out_notified FROM browser_sites"
                " WHERE owner_id = ? AND site_id = ?",
                (ctx.owner_id, site_id),
            ).fetchone()
            if row is None:
                return False  # deleted while the browser ran
            # A stopped read keeps the last good count.
            kept = items if state is SiteState.OK else row["items"]
            notified = 0 if state is SiteState.OK else row["signed_out_notified"]
            conn.execute(
                "UPDATE browser_sites SET state = ?, items = ?, last_read_at = ?,"
                " signed_out_notified = ? WHERE owner_id = ? AND site_id = ?",
                (
                    state.value,
                    kept,
                    to_text(result.finished_at),
                    notified,
                    ctx.owner_id,
                    site_id,
                ),
            )
        return state is SiteState.SIGNED_OUT and not notified

    def mark_notified(self, ctx: TrustedContext, site_id: str) -> None:
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE browser_sites SET signed_out_notified = 1"
                " WHERE owner_id = ? AND site_id = ?",
                (ctx.owner_id, site_id),
            )

    def unnotified_sign_outs(self, ctx: TrustedContext) -> tuple[BrowserSite, ...]:
        return tuple(
            s
            for s in self.list(ctx)
            if s.state is SiteState.SIGNED_OUT and not s.signed_out_notified
        )

    def delete(self, ctx: TrustedContext, site_id: str) -> None:
        """Forget the site: the profile folder with the site's cookies first, then its connection
        (which erases its events) and its row. Under the browser lock, so no browser has the
        profile open; a folder that cannot be deleted keeps the row, so the owner can retry and
        a signed-in profile is never left behind unlisted (audit S4). The approved workflow stays
        in the workflow history."""
        site = self.must_get(ctx, site_id)
        self._take_lock()
        try:
            shutil.rmtree(self.profile(site_id))
        except FileNotFoundError:
            pass  # never read, or a fixture site: no profile was made
        except OSError as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "the site's browser profile could not be deleted, try again",
            ) from exc
        finally:
            self._lock.release()
        self._store.connections.set_connection_state(
            ctx, site.connection_id, ConnectionState.FORGOTTEN, self._clock.now()
        )
        with self._store.writer.transaction() as conn:
            conn.execute(
                "DELETE FROM browser_sites WHERE owner_id = ? AND site_id = ?",
                (ctx.owner_id, site_id),
            )

    def live_heads(self, ctx: TrustedContext, connection_id: ConnectionId) -> dict[str, str | None]:
        """provider_id -> content hash of the current head, None when the head is a delete."""
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT h.provider_id, e.event_kind, e.content_hash FROM source_heads h"
                " JOIN source_events e ON e.owner_id = h.owner_id AND e.event_id = h.event_id"
                " WHERE h.owner_id = ? AND h.connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchall()
        return {
            r["provider_id"]: None
            if r["event_kind"] == EventKind.DELETE.value
            else r["content_hash"]
            for r in rows
        }

    # --- reads -------------------------------------------------------------------------------

    async def read(self, ctx: TrustedContext, site_id: str) -> tuple[WorkflowRunResult, bool]:
        """Replay the site's approved read once, record the outcome, and return it with whether
        the owner must now be told to sign in again. No model, no publication."""
        site = await anyio.to_thread.run_sync(lambda: self.must_get(ctx, site_id))
        browser, responder = self._browsers(site)
        async with self._one_browser(), browser:
            result = await self._interpreter.run(
                ctx, site.workflow_id, _NO_SEARCH, browser=browser, site=responder
            )
        tell = await anyio.to_thread.run_sync(lambda: self.record_read(ctx, site_id, result))
        return result, tell

    async def sign_in(self, ctx: TrustedContext, site_id: str, timeout_s: float = 600) -> bool:
        """Open the site's start page in a visible window on John's own profile, for the owner to
        sign in. John never reads or types the credentials; the window ends when the owner closes
        it, the start page loads signed in, or the timeout passes. Fixture mode's synthetic page
        has no sign-in."""
        site = await anyio.to_thread.run_sync(lambda: self.must_get(ctx, site_id))
        if self._fixture:
            return True
        async with self._one_browser():
            return await sign_in(
                self.profile(site.site_id),
                site.site_id,
                f"https://{site.host}{LEHO_START_PATH}",
                executable_path=self._executable,
                sign_in_paths=site.sign_in_paths,
                timeout_s=timeout_s,
            )

    def check_new(self, family: str, host: str, asset_hosts: tuple[str, ...]) -> bool:
        """Whether a read-only deadline read may use this host (not an IP, a path or a port), so
        the owner never confirms a site that could not be added (the app's add route asks)."""
        if family != COURSE_DEADLINES or len(asset_hosts) > MAX_ASSET_HOSTS:
            return False
        try:
            validate_workflow(bundled_leho_workflow("course_deadlines_x", host, asset_hosts))
        except (PaError, ValueError):
            return False
        return True

    def sign_in_now(self, ctx: TrustedContext, site_id: str) -> bool:
        """`sign_in` for a worker thread (the app's job), which has no event loop of its own."""
        return anyio.run(self.sign_in, ctx, site_id)

    def read_now(self, ctx: TrustedContext, site_id: str) -> None:
        """`read` for a worker thread (the app's job)."""
        anyio.run(self.read, ctx, site_id)

    def approved(self, ctx: TrustedContext, site: BrowserSite) -> bool:
        stored = self._workflows.get(ctx, site.workflow_id, 1)
        return stored is not None and stored.state is WorkflowState.APPROVED

    def adapter(self, ctx: TrustedContext, connection: Connection) -> SiteAdapter | None:
        """The source factory's adapter for a `browser_site` connection (None: no such site)."""
        site = next(
            (s for s in self.list(ctx) if s.connection_id == connection.connection_id), None
        )
        if site is None:
            return None

        async def read() -> tuple[WorkflowRunResult, Mapping[str, str | None]]:
            result, _ = await self.read(ctx, site.site_id)  # the supervisor's notice step tells
            heads = await anyio.to_thread.run_sync(lambda: self.live_heads(ctx, site.connection_id))
            return result, heads

        return SiteAdapter(site, read)


def _state_of(result: WorkflowRunResult) -> SiteState:
    if result.stop is WorkflowStop.COMPLETED:
        return SiteState.OK
    if result.stop_reason is SiteStop.SIGNED_OUT:
        return SiteState.SIGNED_OUT
    return SiteState.LAYOUT_CHANGED  # any other failed read: nothing trustworthy was seen


SiteRead = Callable[[], Awaitable[tuple[WorkflowRunResult, Mapping[str, str | None]]]]


class SiteAdapter:
    """One read of a watched site as one source page. Never touches the database: the reads of
    the current heads come through `read`, which trusted code built."""

    provider = SITE_PROVIDER

    def __init__(self, site: BrowserSite, read: SiteRead) -> None:
        self._site = site
        self._read = read

    def query_fingerprint(self) -> str:
        return payload_hash({"site": self._site.site_id, "workflow": self._site.workflow_id})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        result, heads = await self._read()
        if result.failure is not None:
            # Signed out, a changed page or a blocked host: nothing is published, and above all
            # no deadline is tombstoned because a read saw an empty or foreign page.
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the site could not be read")
        at = result.finished_at
        stamp = to_text(at)
        staged: list[StagedEvent] = []
        seen: set[str] = set()
        for item in result.items:
            provider_id = f"{self._site.site_id}:{item.item_id}"
            seen.add(provider_id)
            body = site_item_body(item)
            digest = content_hash(body)
            if provider_id in heads and heads[provider_id] == digest:
                continue  # unchanged: nothing to publish, so nothing downstream runs
            # A first sighting uses the plain hash; a change or a return gets the read time too,
            # so A -> B -> A is a new revision instead of a duplicate of the first A.
            revision = digest if provider_id not in heads else f"{digest}@{stamp}"
            staged.append(self._stage(batch, provider_id, revision, EventKind.EMAIL, body, at))
        # A row the read could not use may still be on the page: no tombstones from such a read.
        gone = {} if result.records_dropped else heads
        for provider_id, head in sorted(gone.items()):
            if head is not None and provider_id not in seen:
                staged.append(
                    self._stage(
                        batch, provider_id, f"{GONE_PREFIX}{stamp}", EventKind.DELETE, "", at
                    )
                )
        return ProviderPage(items=tuple(staged), final_token=f"read:{stamp}")

    def _stage(
        self,
        batch: SyncBatch,
        provider_id: str,
        revision: str,
        kind: EventKind,
        body: str,
        at: datetime,
    ) -> StagedEvent:
        event = SourceEvent(
            event_id=EventId(new_id("evt")),
            owner_id=batch.owner_id,
            connection_id=batch.connection_id,
            connection_generation=batch.connection_generation,
            provider_id=provider_id,
            revision=revision,
            revision_authority=RevisionAuthority.UNORDERED,
            event_kind=kind,
            provider_principal=self._site.host,
            resource_id=self._site.site_id,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=at,
                zone=DEADLINE_ZONE,
            ),
            observed_at=at,
            content_hash=content_hash(body),
        )
        return StagedEvent(event=event, body=body)


def fixture_browsers(data_dir: Path, clock: Clock) -> BrowserFactory:
    """Fixture mode: a headless browser whose only site is the synthetic Canvas-like page."""
    from pa.browser.fixtures.sites import leho_site

    def build(site: BrowserSite) -> tuple[FixtureBrowser, SiteResponder | None]:
        return FixtureBrowser(browser_profile(data_dir, site.site_id), clock), leho_site()

    return build
