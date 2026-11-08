"""Owner-present read-only probes for Gmail and Calendar (D1.4; H-4 egress, H-7 scopes).

`pa probe gmail` and `pa probe calendar` run the real adapters against the real accounts and
report facts about the connection: the granted scopes, how
many items the first two pages hold, whether an incremental token was obtained, whether the
provider's expired-cursor answer maps to the typed signal, how long a page took and how old the
newest item is.

Nothing about the content survives. Each probe stages into a throwaway in-memory `SyncBatch`,
counts and measures, then drops the events: no subject, body, sender, summary, address or ID
reaches the report, a file or a database. The report carries no account identifier either: a
plain hash of an address is guessable, so none is written. Personal mode stays refused until
encryption passes, so storing synced content is out of scope here by design.

Reports are written outside the repository (`<data_dir>/probes`) and an `--out` inside the working
tree is refused.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path

import httpx

from pa.connectors.calendar import CalendarAdapter, CalendarSyncTokenExpired
from pa.connectors.calendar_http import HttpCalendarApi
from pa.connectors.gmail import (
    DEFAULT_GETS_PER_SECOND,
    GmailAdapter,
    GmailHistoryExpired,
    GmailMessageList,
)
from pa.connectors.gmail_http import HttpGmailApi
from pa.connectors.google_auth import GoogleTokenSource, build_google_client
from pa.connectors.neonize_bridge import (
    BridgeMode,
    IdHasher,
    LogKind,
    NeonizeBridge,
    load_or_create_hash_key,
    neonize_version,
    open_neonize,
    session_path,
    short_ref,
)
from pa.core.clock import Clock, SystemClock
from pa.core.ids import BatchId, ConnectionId, OwnerId, new_id
from pa.core.models import (
    BatchState,
    CursorExpired,
    ProviderPage,
    StagedEvent,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore, open_windows_secret_store

PROBE_PAGES = 2
GMAIL_PROBE_PAGE_SIZE = 25  # two pages are at most 50 message fetches
CALENDAR_ID = "primary"
# Not a real history ID of any mailbox: Gmail keeps about a week, so 1 is long gone.
EXPIRED_HISTORY_ID = "1"
BOGUS_SYNC_TOKEN = "pa-probe-expired-sync-token"  # noqa: S105  # pragma: allowlist secret  (a made-up cursor, not a credential)


def _throwaway_batch(fingerprint: str) -> SyncBatch:
    """A batch that exists only in memory so an adapter can be driven the way the runner does."""
    now = SystemClock().now()
    return SyncBatch(
        batch_id=BatchId(new_id("batch")),
        owner_id=OwnerId("owner_probe"),
        connection_id=ConnectionId("conn_probe"),
        connection_generation=1,
        query_fingerprint=fingerprint,
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=now,
        updated_at=now,
    )


class _Tally:
    """What survives a page: counts and the newest timestamp. The events are dropped."""

    def __init__(self) -> None:
        self.pages = 0
        self.items = 0
        self.seconds: list[float] = []
        self.newest: datetime | None = None
        self.last_page_reached = False
        self.final_token_obtained = False

    def add(
        self, page: ProviderPage, seconds: float, stamp: Callable[[StagedEvent], datetime | None]
    ) -> None:
        self.pages += 1
        self.items += len(page.items)
        self.seconds.append(round(seconds, 3))
        for staged in page.items:
            seen = stamp(staged)
            if seen is not None and (self.newest is None or seen > self.newest):
                self.newest = seen
        self.last_page_reached = page.next_page is None
        self.final_token_obtained = page.final_token is not None


async def _first_pages(
    adapter: GmailAdapter | CalendarAdapter,
    stamp: Callable[[StagedEvent], datetime | None],
    timer: Callable[[], float],
) -> _Tally:
    batch = _throwaway_batch(adapter.query_fingerprint())
    tally = _Tally()
    page: str | None = None
    for _ in range(PROBE_PAGES):
        started = timer()
        result = await adapter.fetch_page(batch, None, page)
        elapsed = timer() - started
        if isinstance(result, CursorExpired):
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "provider reported an expired cursor on a rebuild"
            )
        tally.add(result, elapsed, stamp)
        if result.next_page is None:
            break
        page = result.next_page
    return tally


def _age_hours(newest: datetime | None, now: datetime) -> float | None:
    if newest is None:
        return None
    return round((now - newest).total_seconds() / 3600, 2)


def _base_report(name: str, scopes: Sequence[str], now: datetime) -> dict[str, object]:
    return {
        "probe": name,
        "recorded_at": now.isoformat(),
        "granted_scopes": sorted(scopes),
    }


class _AnchorRecorder:
    """Wraps the listing so the probe can tell whether the mailbox gave a history anchor."""

    def __init__(self, api: HttpGmailApi) -> None:
        self._api = api
        self.anchor_seen = False

    async def list_messages(
        self,
        label_ids: Sequence[str],
        page_token: str | None,
        *,
        query: str | None = None,
        need_anchor: bool = True,
    ) -> GmailMessageList:
        listing = await self._api.list_messages(
            label_ids, page_token, query=query, need_anchor=need_anchor
        )
        self.anchor_seen = self.anchor_seen or bool(listing.history_id)
        return listing

    async def list_history(
        self, start_history_id: str, page_token: str | None
    ):  # delegates; the return type is the api's
        return await self._api.list_history(start_history_id, page_token)

    async def get_message(self, message_id: str):  # delegates; the return type is the api's
        return await self._api.get_message(message_id)


async def gmail_probe(
    api: HttpGmailApi,
    scopes: Sequence[str],
    *,
    clock: Clock | None = None,
    timer: Callable[[], float] = time.perf_counter,
) -> dict[str, object]:
    clock = clock or SystemClock()
    report = _base_report("gmail", scopes, clock.now())
    profile = await api.get_profile()
    recorder = _AnchorRecorder(api)
    adapter = GmailAdapter(
        recorder,
        owner_id=OwnerId("owner_probe"),
        connection_id=ConnectionId("conn_probe"),
        mailbox=profile.email_address,
        get_rate=DEFAULT_GETS_PER_SECOND,
        clock=clock,
    )
    tally = await _first_pages(adapter, lambda staged: staged.event.source_created_at, timer)
    report.update(
        pages_read=tally.pages,
        messages_counted=tally.items,
        last_page_reached=tally.last_page_reached,
        incremental_token_obtained=recorder.anchor_seen,
        page_seconds=tally.seconds,
        newest_item_age_hours=_age_hours(tally.newest, clock.now()),
        expired_history_check=await _expired_history(api),
    )
    return report


async def _expired_history(api: HttpGmailApi) -> str:
    try:
        await api.list_history(EXPIRED_HISTORY_ID, None)
    except GmailHistoryExpired:
        return "history_expired"
    except PaError as exc:
        return f"unexpected_{exc.category.value}"
    return "no_error"  # Gmail still accepted the oldest ID: the 404 mapping was not exercised


async def calendar_probe(
    api: HttpCalendarApi,
    scopes: Sequence[str],
    *,
    clock: Clock | None = None,
    timer: Callable[[], float] = time.perf_counter,
) -> dict[str, object]:
    clock = clock or SystemClock()
    report = _base_report("calendar", scopes, clock.now())
    identity = await api.get_calendar_id(CALENDAR_ID)
    adapter = CalendarAdapter(api, CALENDAR_ID, principal=identity, now=clock.now)
    tally = await _first_pages(adapter, lambda staged: staged.event.source_revision_at, timer)
    report.update(
        pages_read=tally.pages,
        events_counted=tally.items,
        last_page_reached=tally.last_page_reached,
        # Google issues the sync token with the last page only, so a long calendar reports false
        # here without anything being wrong.
        incremental_token_obtained=tally.final_token_obtained,
        page_seconds=tally.seconds,
        newest_item_age_hours=_age_hours(tally.newest, clock.now()),
        expired_sync_token_check=await _expired_sync_token(api),
    )
    return report


async def _expired_sync_token(api: HttpCalendarApi) -> str:
    try:
        await api.list_events(
            CALENDAR_ID,
            sync_token=BOGUS_SYNC_TOKEN,
            page_token=None,
            show_deleted=True,
            single_events=False,
            max_results=1,
        )
    except CalendarSyncTokenExpired:
        return "sync_token_expired"
    except PaError as exc:
        return f"unexpected_{exc.category.value}"
    return "no_error"


async def run_live_probe(
    name: str,
    store: SecretStore,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
) -> dict[str, object]:
    """Build the clients from the keyring, run one probe, close the clients. A typed failure
    becomes an `error` entry (category and fixed text), which the command turns into exit 1."""
    clock = clock or SystemClock()
    async with build_google_client(transport) as client:
        tokens = GoogleTokenSource(store, client, clock=clock)
        try:
            await tokens.access_token()  # also verifies the granted scopes
            scopes = sorted(tokens.scopes)
            if name == "gmail":
                return await gmail_probe(
                    HttpGmailApi(tokens, client, page_size=GMAIL_PROBE_PAGE_SIZE),
                    scopes,
                    clock=clock,
                )
            return await calendar_probe(HttpCalendarApi(tokens, client), scopes, clock=clock)
        except PaError as exc:
            return {
                "probe": name,
                "recorded_at": clock.now().isoformat(),
                "error": exc.category.value,
                "detail": exc.failure.message,
            }


def _repo_root() -> Path:
    """The working tree this code runs from (src/pa/ops/live_probes.py is three levels down)."""
    return Path(__file__).resolve().parents[3]


def ensure_outside_repository(out: Path) -> Path:
    """Refuse an output folder inside any git working tree.

    Two checks, because neither alone is enough: the tree this module was loaded from (also covers
    a worktree whose `.git` is a file) and any ancestor of `out` that holds a `.git` entry.
    """
    resolved = out.expanduser().resolve()
    candidates = [resolved, *resolved.parents]
    inside_this_tree = _repo_root() in candidates
    inside_a_tree = any((folder / ".git").exists() for folder in candidates)
    if inside_this_tree or inside_a_tree:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "live probe reports must stay outside the repository; choose another --out folder",
        )
    return resolved


def run_live_probe_command(
    name: str, out: Path | None, default_out: Path, emit: Callable[[str], None]
) -> int:
    """`pa probe gmail|calendar`. The report holds no content and no account identifier. It is
    written to `out`, or to `default_out` (`<data_dir>/probes`), never into the repository. A
    failed probe is printed but not written, so it cannot replace the day's good report."""
    from pa.connectors.google_auth import _open_store
    from pa.ops.probes import write_report

    try:
        folder = ensure_outside_repository(out if out is not None else default_out)
        store = _open_store()
    except PaError as exc:
        emit(str(exc))
        return 1
    report = asyncio.run(run_live_probe(name, store))
    if "error" not in report:
        emit(f"wrote {write_report(report, folder)}")
    emit(json.dumps(report, indent=2, sort_keys=True))
    return 1 if "error" in report else 0


# --- WhatsApp (Neonize) ------------------------------------------------------------------------

WHATSAPP_PROBE_CHAT_LIMIT = 50  # chats listed in the report, busiest first; the total is exact
WHATSAPP_CONNECT_TIMEOUT_S = 120.0
WHATSAPP_MAX_MINUTES = 240.0
_DAY_S = 86_400


async def _listen(
    bridge: NeonizeBridge, seconds: float, sleep: Callable[[float], Awaitable[None]]
) -> None:
    """Wait out the window, or less if the session ends for good (logged out, replaced)."""
    window = asyncio.ensure_future(sleep(seconds))
    ended = asyncio.ensure_future(bridge.session_ended.wait())
    try:
        await asyncio.wait({window, ended}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (window, ended):
            task.cancel()
        await asyncio.gather(window, ended, return_exceptions=True)
    if window.done() and not window.cancelled() and window.exception() is not None:
        window.result()  # the window itself failed: let that surface


async def whatsapp_probe(
    bridge: NeonizeBridge,
    *,
    minutes: float,
    clock: Clock | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    """Listen read-only for `minutes` and report facts about the linked session.

    The report holds counts, times and keyed short hashes (chat, account), never a phone number,
    chat name, sender or any text: the bridge log has no text to read (probe mode) and the
    report is built only from its summary. Nothing is sent, acknowledged or announced: the
    bridge's read path has no such method.
    """
    clock = clock or SystemClock()
    baseline = bridge.log.last_allocated_seq()
    try:
        await bridge.start(connect_timeout_s=WHATSAPP_CONNECT_TIMEOUT_S)
        await _listen(bridge, minutes * 60, sleep)
    finally:
        await bridge.stop()
    now = clock.now()
    summary = bridge.log.summary(baseline)
    kinds = [kind for kind, _ in summary.connection_timeline]
    syncs = summary.history_syncs
    oldest = [sync.detail["oldest"] for sync in syncs if sync.detail.get("oldest")]
    oldest_at = min(datetime.fromisoformat(str(stamp)) for stamp in oldest) if oldest else None
    shown = summary.chats[:WHATSAPP_PROBE_CHAT_LIMIT]
    account = bridge.account_ref()
    report: dict[str, object] = {"probe": "whatsapp", "recorded_at": now.isoformat()}
    report.update(
        minutes=minutes,
        mode=BridgeMode.PROBE.value,
        bridge_epoch=bridge.epoch,
        neonize_version=neonize_version(),
        account_ref=None if account is None else short_ref(account),
        connection={
            "connected_events": kinds.count(LogKind.CONNECTED),
            "disconnected_events": kinds.count(LogKind.DISCONNECTED),
            "reconnects": max(0, kinds.count(LogKind.CONNECTED) - 1),
            "logged_out_events": kinds.count(LogKind.LOGGED_OUT),
            "stream_replaced_events": kinds.count(LogKind.STREAM_REPLACED),
            "connect_failures": kinds.count(LogKind.CONNECT_FAILURE),
            "timeline": [
                {"event": kind, "at": at.isoformat()} for kind, at in summary.connection_timeline
            ],
            "session_ended": bridge.failure,
        },
        chats_seen=len(summary.chats),
        chats_listed=len(shown),
        chats=[
            {
                "chat_ref": short_ref(tally.chat_ref),
                "group": tally.is_group,
                "live": dict(sorted(tally.live.items())),
                "history": dict(sorted(tally.history.items())),
            }
            for tally in shown
        ],
        events_logged=summary.events_logged,
        history_sync={
            "received": bool(syncs),
            "events": len(syncs),
            "events_this_run": sum(1 for sync in syncs if sync.seq > baseline),
            "conversations": sum(int(sync.detail.get("conversations") or 0) for sync in syncs),
            "messages": sum(int(sync.detail.get("messages") or 0) for sync in syncs),
            "oldest_message_at": None if oldest_at is None else oldest_at.isoformat(),
            "depth_days": None
            if oldest_at is None
            else round((now - oldest_at).total_seconds() / _DAY_S, 1),
        },
        self_chat_seen=bridge.self_chat_seen,
        newest_live_message_age_minutes=None
        if summary.newest_live_sent_at is None
        else round((now - summary.newest_live_sent_at).total_seconds() / 60, 1),
        duplicate_deliveries=summary.duplicate_deliveries,
        inexact_times=summary.inexact_times,
        malformed_events=bridge.malformed_events,
        ignored_events=bridge.ignored_events,
    )
    return report


async def run_whatsapp_probe(
    bridge: NeonizeBridge,
    *,
    minutes: float,
    clock: Clock | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    """`whatsapp_probe` with a typed failure turned into an `error` entry (exit 1)."""
    clock = clock or SystemClock()
    try:
        return await whatsapp_probe(bridge, minutes=minutes, clock=clock, sleep=sleep)
    except PaError as exc:
        return {
            "probe": "whatsapp",
            "recorded_at": clock.now().isoformat(),
            "error": exc.category.value,
            "detail": exc.failure.message,
        }


def run_whatsapp_probe_command(
    minutes: float, out: Path | None, data_dir: Path, emit: Callable[[str], None]
) -> int:
    """`pa probe whatsapp --minutes N`. Needs a session made by `pa whatsapp pair`; it never
    starts a pairing. The report goes to `out` or `<data_dir>/probes`, never into the repository."""
    from pa.ops.probes import write_report

    try:
        if not 0 < minutes <= WHATSAPP_MAX_MINUTES:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"--minutes must be above 0 and at most {WHATSAPP_MAX_MINUTES:g}",
            )
        folder = ensure_outside_repository(out if out is not None else data_dir / "probes")
        ensure_outside_repository(data_dir)
        if not session_path(data_dir).is_file():
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "no WhatsApp session; run: john whatsapp pair",
            )
        key = load_or_create_hash_key(open_windows_secret_store())
        client, classes = open_neonize(session_path(data_dir))
        bridge = NeonizeBridge(
            data_dir=data_dir,
            client=client,
            events=classes,
            hasher=IdHasher(key),
            connection_id=ConnectionId("conn_whatsapp_probe"),
        )
    except PaError as exc:
        emit(str(exc))
        return 1
    try:
        report = asyncio.run(run_whatsapp_probe(bridge, minutes=minutes))
    finally:
        bridge.close()
    if "error" not in report:
        emit(f"wrote {write_report(report, folder)}")
    emit(json.dumps(report, indent=2, sort_keys=True))
    return 1 if "error" in report else 0
