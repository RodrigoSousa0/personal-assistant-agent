"""D3.7 acceptance: the `pa run` supervisor, driven with fakes and a virtual clock.

Every provider, model and transport is a fake. Time is virtual: the supervisor sleeps through an
injected function, and `VirtualTime.run_for` wakes its sleepers in order while advancing the
clock, so an hour of scheduling takes milliseconds and the call counts are exact. A hot loop is
caught by a count that explodes instead of by a timeout. Blocking calls run inline (no threads).
Shutdown tests use short real time for the grace period. Synthetic data only.
"""

from __future__ import annotations

import heapq
import json
import random
import signal
import sqlite3
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import anyio
import anyio.lowlevel
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

import pa.ops.runtime as runtime_module
from pa import app
from pa.actions.adapters import FakeOwnerChannel
from pa.agents.runtime import NextStepService
from pa.app import build_parser, main
from pa.channel.notifications import deliver_due_reminders
from pa.channel.telegram import TelegramApiError, TelegramClient
from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.connectors.sync import SyncRunner
from pa.core.canonical import payload_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    CursorExpired,
    EventKind,
    JobState,
    LinkOutcome,
    LinkResult,
    ObligationLinkCommand,
    ObligationState,
    ProviderPage,
    RuntimeMode,
    SyncBatch,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.ports import SourceAdapter
from pa.core.results import ErrorCategory, PaError
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.db.sync import SyncRepository
from pa.obligations.service import ObligationService
from pa.ops.backup import create_backup, instance_lock, list_backups, restore_backup, verify_backup
from pa.ops.config import Settings
from pa.ops.deletion_manifest import MANIFEST_FILE_NAME, open_deletion_manifest
from pa.ops.engine import SqliteProfile
from pa.ops.recovery import RecoveryReason, RecoveryService
from pa.ops.runtime import (
    RUN_ACTIVE_MESSAGE,
    InstanceBusy,
    RuntimeHealth,
    RuntimeParts,
    Supervisor,
    TriageDeps,
    database_path,
    install_stop_signals,
    read_run_status,
    sync_now,
)
from pa.ops.sources import SourceRegistry
from pa.ops.storage import StorageGuard
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER_HANDLE,
    ProcessDied,
    World,
    build_world,
    count,
    rows,
)
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.telegram_support import failure, memory_secrets
from tests.integration.test_assistant_workflows import NOW as WORKFLOW_NOW
from tests.integration.test_assistant_workflows import handoff, scripted_model
from tests.integration.test_assistant_workflows import seed as workflow_seed
from tests.integration.test_specialist_claim_recovery import claim_rows, strand
from tests.integration.test_specialist_claim_recovery import owner_ctx as claim_ctx

OWNER = OwnerId("owner_run")
START = datetime(2026, 10, 26, 9, tzinfo=UTC)
CTX = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
HOUR = timedelta(hours=1)

EMPTY: dict[str | None, FakePage | CursorExpired] = {
    None: FakePage((), final_token="tok")
}  # a run publishes nothing


# --- harness ----------------------------------------------------------------------------------


class VirtualTime:
    """A clock plus a sleep function whose sleepers wake in order as time is advanced."""

    def __init__(self, start: datetime = START) -> None:
        self.clock = VirtualClock(start)
        self._waiters: list[tuple[datetime, int, anyio.Event]] = []
        self._seq = 0
        self.hot_loop = False  # set by a fake that is being called far too often
        self.sleeps = 0  # timed sleeps requested so far: the supervisor's wake-ups

    async def fast_forward(self, delta: timedelta, step: timedelta = timedelta(minutes=30)) -> None:
        """Cross a long quiet span cheaply: the clock jumps `step` at a time and every sleeper due
        by then wakes once, instead of once per period. Only for spans in which nothing is
        expected to happen on a schedule finer than `step`; `run_for` covers the part that is
        under test."""
        end = self.clock.now() + delta
        while self.clock.now() < end:
            await self.settle(12)
            if self.hot_loop:
                raise AssertionError("a loop is calling its adapter without sleeping (hot loop)")
            target = min(self.clock.now() + step, end)
            self.clock.advance(target - self.clock.now())
            due = []
            while self._waiters and self._waiters[0][0] <= target:
                due.append(heapq.heappop(self._waiters))
            for _, _, event in due:
                event.set()
        await self.settle()

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            await anyio.lowlevel.checkpoint()
            return
        self._seq += 1
        self.sleeps += 1
        event = anyio.Event()
        heapq.heappush(
            self._waiters, (self.clock.now() + timedelta(seconds=seconds), self._seq, event)
        )
        await event.wait()

    async def settle(self, rounds: int = 300) -> None:
        for _ in range(rounds):
            await anyio.lowlevel.checkpoint()

    async def run_for(self, delta: timedelta) -> None:
        end = self.clock.now() + delta
        while True:
            await self.settle(12)  # a woken task reaches its next sleep within a few turns
            if self.hot_loop:
                raise AssertionError("a loop is calling its adapter without sleeping (hot loop)")
            if not self._waiters or self._waiters[0][0] > end:
                break
            at, _, event = heapq.heappop(self._waiters)
            if at > self.clock.now():
                self.clock.advance(at - self.clock.now())
            event.set()
        if end > self.clock.now():
            self.clock.advance(end - self.clock.now())
        await self.settle()


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


def settings_for(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "mode": RuntimeMode.FIXTURE,
        "data_dir": tmp_path / "data",
        "run_owner": str(OWNER),
        "run_shutdown_grace_s": 0.3,
        "run_start_jitter_s": 0,  # tests that want a jitter ask for it
        # Quiet hours default on (D6.9) and the virtual days start at 07:30 or 10:00 local, so
        # a held notice would hide what these tests look for; the quiet-hours tests ask for it.
        "quiet_start": "00:00",
        "quiet_end": "00:00",
        "briefing": False,  # its own tests turn it on; here it would add a notice at 08:00
        "weekly_review": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def seed(db: Path, *connections: tuple[str, str], owner: OwnerId = OWNER) -> None:
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with open_store(db) as store:
        for connection_id, provider in connections:
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=ConnectionId(connection_id),
                    owner_id=owner,
                    provider=provider,
                    provider_principal="principal_synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                START,
            )


def registry_of(
    settings: Settings, adapters: Mapping[str, SourceAdapter], providers: tuple[str, ...]
) -> SourceRegistry:
    """One factory per provider that hands out the adapter registered for the connection ID."""
    registry = SourceRegistry(settings)
    for provider in providers:
        registry.register(provider, lambda connection: adapters.get(connection.connection_id))
    return registry


@dataclass
class Rig:
    vt: VirtualTime
    settings: Settings
    parts: RuntimeParts
    db: Path

    def supervisor(self, owner: OwnerId = OWNER) -> Supervisor:
        return Supervisor(self.settings, self.parts, owner=owner, db_path=self.db)


def make_rig(
    tmp_path: Path,
    adapters: Mapping[str, SourceAdapter] | None = None,
    *,
    providers: tuple[str, ...] = ("fake_mail",),
    db: Path | None = None,
    start: datetime = START,
    triage: Callable[[Store], TriageDeps] | None = None,
    channel: Any = None,
    **overrides: Any,
) -> Rig:
    settings = settings_for(tmp_path, **overrides)
    vt = VirtualTime(start)
    parts = RuntimeParts(
        registry=registry_of(settings, adapters or {}, providers),
        secrets=memory_secrets(),
        triage=triage,
        owner_channel=None if channel is None else (lambda store: channel),
        clock=vt.clock,
        sleep=vt.sleep,
        blocking=inline,
        rng=random.Random(7),  # noqa: S311 - seeded jitter for a test
    )
    return Rig(vt, settings, parts, db if db is not None else tmp_path / "pa.db")


@asynccontextmanager
async def running(sup: Supervisor) -> AsyncIterator[Supervisor]:
    """Run `sup` in the background; on exit, request a graceful stop and wait for it."""
    async with anyio.create_task_group() as tg:
        tg.start_soon(sup.run)
        with anyio.fail_after(10):
            await sup.started.wait()
        try:
            yield sup
        finally:
            sup.request_stop()


class Times:
    """Virtual instants at which a fake adapter was asked for a page."""

    def __init__(self, vt: VirtualTime) -> None:
        self.vt = vt
        self.at: list[datetime] = []

    def hook(self, batch: SyncBatch, token: str | None, page: str | None) -> None:
        self.at.append(self.vt.clock.now())
        if len(self.at) > 300:  # no schedule here is anywhere near this many calls an hour
            self.vt.hot_loop = True

    def gaps(self) -> list[float]:
        return [(b - a).total_seconds() for a, b in zip(self.at, self.at[1:], strict=False)]


def provider(
    vt: VirtualTime,
    pages: Mapping[str | None, FakePage | CursorExpired] | None = None,
    *,
    name: str = "fake_mail",
    query: str = "inbox",
    fail_with: Exception | None = None,
) -> tuple[FakeProvider, Times]:
    times = Times(vt)
    adapter = FakeProvider(
        EMPTY if pages is None else pages,
        provider=name,
        query=query,
        fail_with=fail_with,
        on_fetch=times.hook,
    )
    return adapter, times


def sync_state(sup: Supervisor, adapter: FakeProvider, connection_id: str) -> Any:
    return sup.store.sync.get_sync_state(
        sup.ctx, ConnectionId(connection_id), adapter.query_fingerprint()
    )


# --- acceptance 1: one process per database --------------------------------------------------


@pytest.mark.anyio
async def test_second_run_and_restore_are_refused_while_the_first_holds_the_lock(
    tmp_path: Path,
) -> None:
    seed(tmp_path / "pa.db")
    rig = make_rig(tmp_path)
    async with running(rig.supervisor()) as first:
        with pytest.raises(InstanceBusy) as second:
            await rig.supervisor().run()
        assert "instance lock" in str(second.value)

        backup = create_backup(first.store, tmp_path / "backups", now=rig.vt.clock.now())
        before = rig.db.stat().st_size
        with pytest.raises(PaError) as restore:
            restore_backup(
                backup.path,
                rig.db,
                deletion_manifest_path=rig.settings.data_dir / MANIFEST_FILE_NAME,
                secret_store=memory_secrets(),
                mode=RuntimeMode.FIXTURE,
                now=rig.vt.clock.now(),
            )
        assert restore.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        assert "instance lock" in str(restore.value)
        assert rig.db.exists() and rig.db.stat().st_size >= before

    # The first run released it on stop: a new run can start and stop again.
    async with running(rig.supervisor()):
        pass


# --- acceptance 2: the personal-mode storage gate ---------------------------------------------


class _Secrets:
    def round_trip_check(self) -> None:
        return None


class _Encryption:
    def __init__(self, value: int) -> None:
        self.value = value

    def protection_value(self, directory: Path) -> int:
        return self.value


class _Access:
    def problems_for(self, directory: Path) -> tuple[str, ...]:
        return ()


def guard(tmp_path: Path, *, encrypted: bool) -> StorageGuard:
    return StorageGuard(
        secret_store_factory=lambda: _Secrets(),  # pyright: ignore[reportArgumentType] - a fake with the one method used
        encryption_probe=_Encryption(1 if encrypted else 0),
        access_probe=_Access(),
        retention_smoke=lambda: None,
        sqlite_probe=lambda: SqliteProfile(
            version="3.53.1",
            source_id="synthetic",
            fts5=True,
            wal=True,
            foreign_keys=True,
            wal_reset_fix=True,
        ),
        repo_root=tmp_path / "not-the-repo",
    )


@pytest.mark.anyio
async def test_personal_mode_without_the_storage_gate_is_refused_before_the_lock_is_taken(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, db=tmp_path / "data" / "personal" / "pa.db")
    rig.parts.guard = guard(tmp_path, encrypted=False)

    # The lock is held elsewhere as well: the gate must answer first.
    with instance_lock(rig.db), pytest.raises(PaError) as refused:
        await rig.supervisor().run()

    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert "personal mode refused" in str(refused.value)

    fresh = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, db=tmp_path / "data" / "other" / "pa.db")
    fresh.parts.guard = guard(tmp_path, encrypted=False)
    with pytest.raises(PaError):
        await fresh.supervisor().run()
    assert not fresh.db.parent.exists()  # no lock file, no database: nothing was touched


@pytest.mark.anyio
async def test_personal_mode_starts_when_every_storage_check_passes(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, db=tmp_path / "data" / "personal" / "pa.db")
    rig.parts.guard = guard(tmp_path, encrypted=True)
    async with running(rig.supervisor()) as sup:
        assert sup.startup is not None


# --- start-up order and acceptance 3: the deletion manifest ------------------------------------


@pytest.mark.anyio
async def test_start_up_order_is_gate_lock_manifest_synchronise_then_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(tmp_path / "pa.db")
    rig = make_rig(tmp_path)
    order: list[str] = []

    def spy(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            order.append(name)
            return original(*args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        runtime_module, "_require_admission", spy("gate", runtime_module._require_admission)
    )
    monkeypatch.setattr(runtime_module, "instance_lock", spy("lock", runtime_module.instance_lock))
    monkeypatch.setattr(
        runtime_module,
        "open_deletion_manifest",
        spy("manifest", runtime_module.open_deletion_manifest),
    )
    monkeypatch.setattr(
        runtime_module,
        "synchronise_on_open",
        spy("synchronise", runtime_module.synchronise_on_open),
    )
    monkeypatch.setattr(
        RecoveryService, "verify_identity", spy("verify", RecoveryService.verify_identity)
    )

    async with running(rig.supervisor()):
        pass

    # two locks: the instance lock, then the model lock `john run` holds for its life
    assert order == ["gate", "lock", "lock", "manifest", "synchronise", "verify"]


@pytest.mark.anyio
async def test_start_up_applies_the_deletion_manifest_before_any_loop_starts(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_a", "fake_mail"))
    seeding, _ = provider(
        VirtualTime(), {None: FakePage((FakeItem("m1", "erased later"),), final_token="t")}
    )
    with open_store(db) as store:
        runner = SyncRunner(store.sync, store.jobs)
        await runner.run_once(CTX, seeding, ConnectionId("conn_a"), START)
        (event,) = store.events.list_events(CTX)
        assert store.events.get_body(CTX, event.event_id) is not None

    # Only the manifest knows this identity was erased (the database still holds the text).
    settings = settings_for(tmp_path)
    secrets = memory_secrets()
    manifest = open_deletion_manifest(settings.data_dir / MANIFEST_FILE_NAME, secrets)
    manifest.record_event_erased(
        OWNER, event.connection_id, event.provider_id, event.revision, START
    )

    rig = make_rig(tmp_path, db=db)
    rig.parts.secrets = secrets
    seen_at_first_fetch: list[bool] = []
    box: dict[str, Supervisor] = {}

    def check(batch: SyncBatch, token: str | None, page: str | None) -> None:
        sup = box["sup"]
        seen_at_first_fetch.append(sup.store.events.get_body(CTX, event.event_id) is None)

    adapter = FakeProvider(EMPTY, on_fetch=check)
    rig.parts.registry.register("fake_mail", lambda connection: adapter)

    sup = rig.supervisor()
    box["sup"] = sup
    async with running(sup):
        # The seeding run was at START, so the restart floor holds the first fetch five minutes.
        await rig.vt.run_for(timedelta(minutes=6))
        assert sup.startup is not None and sup.startup.events_erased == 1
        assert sup.store.events.get_body(CTX, event.event_id) is None

    assert seen_at_first_fetch and all(seen_at_first_fetch)


# --- acceptance 4: schedules, backoff, pause, no hot loop -------------------------------------


@pytest.mark.anyio
async def test_two_connections_sync_on_their_own_schedules_and_a_failing_one_backs_off(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_ok", "fake_mail"), ("conn_bad", "fake_mail"))
    vt = VirtualTime()
    good, good_times = provider(vt, query="good")
    bad, bad_times = provider(
        vt, query="bad", fail_with=PaError(ErrorCategory.SOURCE_UNAVAILABLE, "provider is down")
    )
    rig = make_rig(tmp_path, {"conn_ok": good, "conn_bad": bad}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(HOUR)
        failing_line = [line for line in sup.health.status_lines() if "fake_mail:1" in line]
        state = sync_state(sup, bad, "conn_bad")

    # The healthy connection ran on its own 5-minute schedule, undisturbed by the other.
    assert 12 <= len(good_times.at) <= 13
    assert set(good_times.gaps()) == {300.0}
    # The failing one backed off exponentially from the stored next_due_at (60 s doubling,
    # 0.75-1.0 jitter, capped at one hour) instead of retrying every cycle.
    gaps = bad_times.gaps()
    assert 5 <= len(bad_times.at) <= 8
    for attempt, gap in enumerate(gaps, start=1):
        ceiling = min(3600.0, 60.0 * 2 ** (attempt - 1))
        assert 0.75 * ceiling - 1 <= gap <= ceiling + 1, (attempt, gap)
    assert state.consecutive_failures == len(bad_times.at)
    assert failing_line and "source_unavailable" in failing_line[0]
    assert "provider is down" not in failing_line[0]  # the category only, never the message


@pytest.mark.anyio
async def test_a_paused_connection_stops_and_state_is_rechecked_before_every_run(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_keep", "fake_mail"), ("conn_pause", "fake_mail"))
    vt = VirtualTime()
    keep, keep_times = provider(vt, query="keep")
    pause, pause_times = provider(vt, query="pause")
    rig = make_rig(tmp_path, {"conn_keep": keep, "conn_pause": pause}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=12))
        assert len(pause_times.at) == 3  # t = 0, 5, 10 minutes
        # Pause while its task is asleep until the next scheduled run.
        sup.store.connections.set_connection_state(
            sup.ctx, ConnectionId("conn_pause"), ConnectionState.PAUSED, vt.clock.now()
        )
        await vt.run_for(timedelta(minutes=30))
        paused_calls = len(pause_times.at)
        kept_calls = len(keep_times.at)

        assert paused_calls == 3  # woke, re-read the state, stopped without a call
        assert kept_calls >= 8
        assert not any("fake_mail:2" in line for line in sup.health.status_lines())

        # Resuming it brings the task back at the next discovery (state is re-read there too).
        sup.store.connections.set_connection_state(
            sup.ctx, ConnectionId("conn_pause"), ConnectionState.ACTIVE, vt.clock.now()
        )
        await vt.run_for(timedelta(minutes=2))
        assert len(pause_times.at) == paused_calls + 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("name", "interval_s"), [("gmail", 300), ("google_calendar", 600), ("whatsapp", 60)]
)
async def test_an_empty_publication_never_runs_faster_than_the_base_interval(
    tmp_path: Path, name: str, interval_s: int
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_quiet", name))
    vt = VirtualTime()
    quiet, times = provider(vt, name=name)
    rig = make_rig(tmp_path, {"conn_quiet": quiet}, providers=(name,), db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()):
        await vt.run_for(HOUR)

    expected = 3600 // interval_s
    assert expected <= len(times.at) <= expected + 1
    assert min(times.gaps()) >= interval_s


@pytest.mark.anyio
async def test_a_repeated_cursor_expiry_does_not_hot_loop(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_expired", "fake_mail"))
    vt = VirtualTime()
    expired, times = provider(vt, {None: CursorExpired(provider_status=410)})
    rig = make_rig(tmp_path, {"conn_expired": expired}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()):
        await vt.run_for(HOUR)

    assert 12 <= len(times.at) <= 13
    assert min(times.gaps()) >= 300


@pytest.mark.anyio
async def test_a_batch_left_staging_resumes_soon_and_then_waits_the_base_interval(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_big", "fake_mail"))
    vt = VirtualTime()
    pages: dict[str | None, FakePage | CursorExpired] = {}
    for n in range(12):  # a slice is 10 pages, so one run cannot finish
        key = None if n == 0 else f"p{n}"
        nxt = f"p{n + 1}" if n < 11 else None
        pages[key] = FakePage(
            (FakeItem(f"m{n}", f"item {n}"),), next_page=nxt, final_token="tok" if n == 11 else None
        )
    big, times = provider(vt, pages)
    rig = make_rig(tmp_path, {"conn_big": big}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(seconds=30))
        published = len(sup.store.events.list_events(sup.ctx))
        first_run_calls = len(times.at)
        assert published == 12 and first_run_calls == 12  # resumed after 5 s; nothing refetched

        # The batch published, so the next run waits the full base interval (5 minutes).
        await vt.run_for(timedelta(minutes=4))
        assert len(times.at) == 12
        await vt.run_for(timedelta(minutes=2))
        assert len(times.at) > 12


@pytest.mark.anyio
async def test_five_lost_races_in_a_row_count_as_a_failure_for_backoff(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_race", "fake_mail"))
    vt = VirtualTime()
    racy, times = provider(
        vt, fail_with=PaError(ErrorCategory.STALE_REVISION, "another run published first")
    )
    rig = make_rig(tmp_path, {"conn_race": racy}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(seconds=16))
        early = sync_state(sup, racy, "conn_race")
        assert len(times.at) == 4  # t = 0, 5, 10, 15: retried after the short delay
        assert early.consecutive_failures == 0  # a lost race alone says nothing about health

        await vt.run_for(timedelta(seconds=5))
        fifth = sync_state(sup, racy, "conn_race")
        assert len(times.at) == 5
        assert fifth.consecutive_failures == 1
        assert fifth.last_failure_category is ErrorCategory.STALE_REVISION
        assert fifth.next_due_at is not None and fifth.next_due_at >= vt.clock.now() + timedelta(
            seconds=40
        )

        await vt.run_for(timedelta(seconds=30))
        assert len(times.at) == 5  # backing off now, not retrying every five seconds
        await vt.run_for(timedelta(seconds=60))
        assert len(times.at) == 6


@pytest.mark.anyio
async def test_a_connection_with_no_adapter_is_reported_and_does_not_stop_the_rest(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_orphan", "gmail"), ("conn_fine", "fake_mail"))
    vt = VirtualTime()
    fine, times = provider(vt)
    rig = make_rig(tmp_path, {"conn_fine": fine}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=20))
        lines = sup.health.status_lines()

    assert len(times.at) >= 4
    assert any("gmail:1" in line and "no adapter" in line for line in lines)


# --- acceptance 5: triage, one job at a time --------------------------------------------------


class NullLinker:
    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        return LinkResult(outcome=LinkOutcome.NO_MATCH)


@pytest.mark.anyio
async def test_the_triage_worker_drains_sync_jobs_one_at_a_time(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    items = tuple(
        FakeItem(f"m{n}", f"Vens cá no Natal? {n}", kind=EventKind.MESSAGE) for n in range(4)
    )
    mail, _ = provider(vt, {None: FakePage(items, final_token="t")})

    state = {"active": 0, "peak": 0, "calls": 0}
    answer = json.dumps(
        {
            "kind": "travel",
            "commitment": "none",
            "owner_must_act": False,
            "when_quote": None,
            "destination_quote": None,
            "origin_airport_quote": None,
            "title": "Christmas travel",
        }
    )

    async def respond(messages: Any, info: Any) -> ModelResponse:
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        state["calls"] += 1
        await (
            anyio.lowlevel.checkpoint()
        )  # a real suspension point: a second worker would interleave here
        await anyio.lowlevel.checkpoint()
        state["active"] -= 1
        return ModelResponse(
            parts=[TextPart(answer)], usage=RequestUsage(input_tokens=200, output_tokens=40)
        )

    model = FunctionModel(
        respond,
        model_name="synthetic-triage",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )
    rig = make_rig(
        tmp_path,
        {"conn_mail": mail},
        db=db,
        triage=lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"})),
    )
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=3))
        jobs = sup.store.jobs.list_jobs(sup.ctx)

    assert state["calls"] == 4  # one model call per window, none repeated
    assert state["peak"] == 1  # never two at once: one GPU job at a time
    assert all(j.state is JobState.SUCCEEDED for j in jobs)
    assert len([j for j in jobs if j.kind.value == "triage_window"]) == 4


def _triage_rig(
    tmp_path: Path, db: Path, item: FakeItem | tuple[FakeItem, ...], calls: list[str]
) -> Rig:
    vt = VirtualTime()
    items = item if isinstance(item, tuple) else (item,)
    mail, _ = provider(vt, {None: FakePage(items, final_token="t")})
    answer = json.dumps(
        {
            "kind": "travel",
            "commitment": "none",
            "owner_must_act": False,
            "when_quote": None,
            "destination_quote": None,
            "origin_airport_quote": None,
            "title": "Trip",
        }
    )

    async def respond(messages: Any, info: Any) -> ModelResponse:
        calls.append(str(messages))
        return ModelResponse(
            parts=[TextPart(answer)], usage=RequestUsage(input_tokens=200, output_tokens=40)
        )

    model = FunctionModel(
        respond,
        model_name="synthetic-triage",
        profile={"supports_thinking": True, "supports_json_schema_output": True},
    )
    rig = make_rig(
        tmp_path,
        {"conn_mail": mail},
        db=db,
        triage=lambda store: TriageDeps(model, NullLinker(), frozenset({"owner_handle"})),
    )
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    return rig


@pytest.mark.anyio
async def test_a_window_the_old_rule_refused_is_retried_once_when_the_worker_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import pa.ingest.triage as triage_module
    import pa.ingest.triage_job as triage_job_module

    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    item = FakeItem("big", "Vens cá no Natal? " + "texto longo. " * 3000, kind=EventKind.MESSAGE)
    calls: list[str] = []

    # First process: the size rule as it was before the change. Nothing fits, nothing is sent,
    # and the job ends as the old worker left it (a budget failure at the bare stage `context`).
    with monkeypatch.context() as old:
        old.setattr(
            triage_module,
            "TRIAGE_BUDGET",
            type(triage_module.TRIAGE_BUDGET)(
                context_window=8192, input_cap=1500, output_tokens=1024, safety_tokens=1024
            ),
        )
        old.setattr(triage_job_module, "FIT_FAILURE_STAGE", "context")
        rig = _triage_rig(tmp_path, db, item, calls)
        async with running(rig.supervisor()) as sup:
            await rig.vt.run_for(timedelta(minutes=3))
            failed = [
                j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"
            ]
    assert [j.state for j in failed] == [JobState.FAILED] and not calls

    # Second process: the current rule. The window goes back to pending once, is read as an
    # excerpt and triaged; the activity log says so with counts only.
    caplog.set_level("INFO", logger="pa.activity")
    rig = _triage_rig(tmp_path, db, item, calls)
    async with running(rig.supervisor()) as sup:
        await rig.vt.run_for(timedelta(minutes=3))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
    assert [j.state for j in jobs] == [JobState.SUCCEEDED] and len(calls) == 1
    lines = [r.getMessage() for r in caplog.records if r.name == "pa.activity"]
    assert any("code=requeued_fit n=1" in line for line in lines)
    assert any("area=triage code=cut_messages" in line and " n=1" in line for line in lines)
    assert not any("texto longo" in line for line in lines)


@pytest.mark.anyio
async def test_a_cut_window_is_logged_when_its_job_ends_not_after_the_whole_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The lines were written only after the drain loop ended, so a stop or a fault in the middle
    of a long backlog lost every one of them. The first job's lines must exist before the second
    job is taken."""
    caplog.set_level("INFO", logger="pa.activity")
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    items = (
        FakeItem("big1", "Vens cá no Natal? " + "texto longo. " * 3000, kind=EventKind.MESSAGE),
        FakeItem("big2", "Vens cá no Ano Novo? " + "texto longo. " * 3000, kind=EventKind.MESSAGE),
    )
    calls: list[str] = []
    seen_before_next: list[list[str]] = []
    real = runtime_module.process_triage_jobs

    async def watching(*args: Any, **kwargs: Any) -> Any:
        seen_before_next.append([r.getMessage() for r in caplog.records if r.name == "pa.activity"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime_module, "process_triage_jobs", watching)
    rig = _triage_rig(tmp_path, db, items, calls)
    async with running(rig.supervisor()) as sup:
        await rig.vt.run_for(timedelta(minutes=3))
        jobs = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
    assert [j.state for j in jobs] == [JobState.SUCCEEDED] * 2 and len(calls) == 2
    # A look taken between the two jobs already holds the first job's line and not the second's.
    counts = [sum("code=cut_messages" in line for line in seen) for seen in seen_before_next]
    assert 1 in counts and counts.index(1) < len(counts) - 1
    ours = [r.getMessage() for r in caplog.records if r.name == "pa.activity"]
    assert sum("code=cut_messages" in line for line in ours) == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("fit-v2:cut=2,left_out=0", [("cut_messages", 2)]),
        ("fit-v2:cut=2,left_out=3", [("read_in_part", 3), ("cut_messages", 2)]),
        ("fit-v2:cut=1,left_out=0;quotes_dropped:when_quote", [("cut_messages", 1)]),
        ("fit-v2:cut=0,left_out=4;quotes_dropped:when_quote,title", [("read_in_part", 4)]),
        ("fit-v2:cut=1,left_out=0;recovered_after_lost_call", [("cut_messages", 1)]),
        ("quotes_dropped:when_quote", []),
    ],
)
async def test_the_cut_lines_name_the_counts_for_every_stage_shape(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    stage: str,
    expected: list[tuple[str, int]],
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    item = FakeItem("one", "Vens cá no Natal?", kind=EventKind.MESSAGE)
    rig = _triage_rig(tmp_path, db, item, [])
    caplog.set_level("INFO", logger="pa.activity")
    async with running(rig.supervisor()) as sup:
        await rig.vt.run_for(timedelta(minutes=3))
        (job,) = [j for j in sup.store.jobs.list_jobs(sup.ctx) if j.kind.value == "triage_window"]
        assert job.state is JobState.SUCCEEDED
        with sup.store.writer.transaction() as conn:
            conn.execute("UPDATE runs SET failure_stage = ? WHERE job_id = ?", (stage, job.job_id))
        caplog.clear()
        sup._log_triage_end(RunRepository(sup.store.db), job)  # pyright: ignore[reportPrivateUsage] - the per-job log step itself
    lines = [r.getMessage() for r in caplog.records if r.name == "pa.activity"]
    assert [line for line in lines if "area=triage" in line] == [
        f"area=triage code={code} ref={job.job_id} n={n}" for code, n in expected
    ]
    assert any("code=finished" in line for line in lines)


# --- acceptance 6: the owner channel poller ---------------------------------------------------


class FakeChannel:
    """Satisfies `OwnerChannelPort`; `script` items are consumed one per poll (an exception is
    raised, an int is the update count) and the poll then returns 0."""

    def __init__(self, adapter: FakeOwnerChannel, script: list[Any] | None = None) -> None:
        self.adapter = adapter
        self.script = list(script or [])
        self.prepared = 0
        self.polls = 0
        self.pruned: list[datetime] = []
        self.closed = False

    def prepare(self) -> object:
        self.prepared += 1
        return None

    def poll_once(self, timeout_s: int) -> int:
        self.polls += 1
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return int(item)
        return 0

    def prune_receipts(self, now: datetime) -> int:
        self.pruned.append(now)
        return 0

    def close(self) -> None:
        self.closed = True


def world_rig(tmp_path: Path, **kwargs: Any) -> tuple[Rig, World, FakeChannel]:
    """A database with one active reminder due at START (the D6 world), a fake owner channel."""
    world = build_world(tmp_path)
    world.store.close()
    vt = VirtualTime(world.clock.now())
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock, owner_handle=OWNER_HANDLE)
    script = kwargs.pop("script", None)
    channel = FakeChannel(adapter, script)
    rig = make_rig(
        tmp_path, db=tmp_path / "pa.db", channel=channel, start=world.clock.now(), **kwargs
    )
    return rig, world, channel


@pytest.mark.anyio
async def test_a_poller_that_raises_runtime_error_is_restarted_and_the_rest_keep_running(
    tmp_path: Path,
) -> None:
    rig, _, channel = world_rig(tmp_path, script=[RuntimeError("boom"), RuntimeError("again")])
    seed(rig.db, ("conn_mail", "fake_mail"), owner=WORLD_OWNER)
    mail, times = provider(rig.vt)
    rig.parts.registry.register("fake_mail", lambda connection: mail)

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(seconds=1))
        assert channel.polls == 2  # the first failure restarted it after 1 s (x2 now)
        assert any(
            "owner_channel: failing (RuntimeError x2" in ln for ln in sup.health.status_lines()
        )

        await rig.vt.run_for(timedelta(minutes=10))
        recovered = not any("owner_channel" in line for line in sup.health.status_lines())

    assert channel.polls > 10  # restarted twice, then polling normally
    assert recovered
    assert "boom" not in " ".join(sup.health.status_lines())
    assert len(times.at) >= 2  # sync never noticed
    assert len(channel.adapter.log) == 1  # the due reminder was still delivered


@pytest.mark.anyio
async def test_a_409_conflict_is_visible_in_the_status_lines(tmp_path: Path) -> None:
    conflict = TelegramApiError(
        ErrorCategory.SOURCE_UNAVAILABLE, "telegram reports another consumer", conflict=True
    )
    rig, _, channel = world_rig(tmp_path, script=[conflict, conflict, conflict])

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(seconds=5))
        lines = sup.health.status_lines()

    assert any("owner_channel" in ln and "409 conflict" in ln for ln in lines)
    status = read_run_status(rig.db)
    assert status is not None
    assert any("409 conflict" in line for line in cast("list[str]", status["lines"]))
    assert channel.polls >= 2


def test_a_real_409_from_the_bot_api_is_marked_as_a_conflict() -> None:
    with pytest.raises(TelegramApiError) as caught:
        TelegramClient._result(
            "getUpdates", failure(409, "Conflict: terminated by other getUpdates request")
        )
    assert caught.value.conflict is True
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    other = failure(502, "Bad Gateway")
    with pytest.raises(TelegramApiError) as plain:
        TelegramClient._result("getUpdates", other)
    assert plain.value.conflict is False


@pytest.mark.anyio
async def test_a_rejected_token_stops_only_the_poller(tmp_path: Path) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, channel = world_rig(tmp_path, script=[rejected])
    seed(rig.db, ("conn_mail", "fake_mail"), owner=WORLD_OWNER)
    mail, times = provider(rig.vt)
    rig.parts.registry.register("fake_mail", lambda connection: mail)

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        # D3.20a: the channel is opened again every five minutes so a fixed token works without a
        # restart; until then it is not polled with a token that cannot work.
        await rig.vt.run_for(timedelta(minutes=4))
        lines = sup.health.status_lines()
        polls = channel.polls
        await rig.vt.run_for(timedelta(minutes=2))  # sync's second run falls after the five

    assert polls == 1
    assert any(
        "owner_channel" in ln and "stopped" in ln and "permission_denied" in ln for ln in lines
    )
    assert len(times.at) >= 2 and len(channel.adapter.log) == 1  # sync and delivery went on


# --- acceptance 7: the Outbox tick -------------------------------------------------------------


def attempts(sup: Supervisor) -> int:
    return count(sup.store, "dispatch_attempts")


@pytest.mark.anyio
async def test_a_notice_is_dispatched_once_across_ticks(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=10))  # 20 ticks of 30 s
        (action,) = rows(sup.store, "SELECT state, capability FROM actions")
        used = attempts(sup)

    assert len(channel.adapter.log) == 1
    assert (action["state"], action["capability"]) == ("confirmed", "notify_owner")
    assert used == 1


@pytest.mark.anyio
async def test_an_unknown_outcome_is_not_retried_across_ticks(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)
    channel.adapter.timeout_next()  # the call times out and leaves no trace at the provider

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=30))  # 60 ticks and several reconcile asks
        (action,) = rows(sup.store, "SELECT state FROM actions")
        used = attempts(sup)

    assert action["state"] == "unknown"  # no evidence, so it stays unknown; never resent
    assert used == 1
    assert channel.adapter.log == []


@pytest.mark.anyio
async def test_a_crash_after_accept_of_a_notice_stays_unknown_and_is_not_resent(
    tmp_path: Path,
) -> None:
    """DR1b: a notice cannot be looked up at the real owner channel (the Bot API lists no sent
    messages), so the reconciler no longer asks about it; it is counted under "check by hand".
    A write that CAN be looked up is reconciled from provider evidence in
    `test_delivery_reliability.py` (`test_13_...`)."""
    rig, _, channel = world_rig(tmp_path)
    channel.adapter.crash_after_accept_next()  # accepted and logged, but the answer was lost

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=5))
        (action,) = rows(sup.store, "SELECT state FROM actions")
        used = attempts(sup)

    assert len(channel.adapter.log) == 1  # one message at the provider, ever
    assert action["state"] == "unknown"  # nothing asks about a notice; never resent either
    assert used == 1


@pytest.mark.anyio
async def test_recovery_keeps_sync_running_but_pauses_notices(tmp_path: Path) -> None:
    rig, _, channel = world_rig(tmp_path)
    seed(rig.db, ("conn_mail", "fake_mail"), owner=WORLD_OWNER)
    with open_store(rig.db) as store:
        store.recovery.enter(RecoveryReason.RESTORE, rig.vt.clock.now())
    mail, times = provider(rig.vt)
    rig.parts.registry.register("fake_mail", lambda connection: mail)

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=20))
        lines = sup.health.status_lines()

    assert len(times.at) >= 4  # sync runs
    assert channel.adapter.log == []  # no notice was sent
    assert any(line.startswith("notices: paused") for line in lines)


# --- backups and prune -------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_scheduled_backup_runs_each_period_and_keeps_seven_copies(tmp_path: Path) -> None:
    seed(tmp_path / "pa.db")
    # The period is a setting; hourly keeps ten virtual periods short. Retention stays 7.
    rig = make_rig(tmp_path, run_backup_interval_h=1)
    folder = rig.settings.data_dir / "backups"

    async with running(rig.supervisor()) as sup:
        await rig.vt.run_for(timedelta(hours=9, minutes=30))
        healthy = not sup.health.failing("backup")

    kept = list_backups(folder)
    assert len(kept) == 7  # ten were taken, only the newest seven remain
    stamps = [p.stem for p in kept]
    assert stamps == sorted(stamps) and len(set(stamps)) == 7
    # Backups are signed with the deletion manifest's key (D2.9), so verify with the same one.
    assert rig.parts.secrets is not None
    manifest = open_deletion_manifest(
        rig.settings.data_dir / MANIFEST_FILE_NAME, rig.parts.secrets, read_only=True
    )
    verified = verify_backup(kept[-1], deletion_manifest=manifest)
    assert verified.record.schema_version >= 1 and healthy


@pytest.mark.anyio
async def test_a_backup_failure_is_shown_and_nothing_stops(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    mail, times = provider(vt)
    rig = make_rig(tmp_path, {"conn_mail": mail}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    rig.settings.data_dir.mkdir(parents=True)
    blocker = rig.settings.data_dir / "backups"
    blocker.write_text("a file where the folder should be", encoding="utf-8")

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=30))
        shown = [line for line in sup.health.status_lines() if line.startswith("backup")]
        status = read_run_status(db)
        calls_while_failing = len(times.at)

        assert shown and "failing" in shown[0] and "FileExistsError" in shown[0]
        assert status is not None and status["state"] == "running"
        assert calls_while_failing >= 6  # sync was not stopped by it

        blocker.unlink()  # the owner fixes the folder; the next try is an hour after the failure
        await vt.run_for(timedelta(hours=2))
        assert not any(line.startswith("backup") for line in sup.health.status_lines())
        assert len(list_backups(blocker)) == 1

    final = read_run_status(db)
    assert final is not None and final["state"] == "stopped"


@pytest.mark.anyio
async def test_the_receipt_prune_runs_once_per_period_not_once_per_message(tmp_path: Path) -> None:
    # The period is a setting; one hour keeps the virtual run short without changing the logic.
    rig, _, channel = world_rig(tmp_path, run_prune_interval_h=1)
    rig.parts.poll_gap_s = 3600.0  # polling is not under test

    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(hours=2, minutes=30))

    assert len(channel.pruned) == 3  # at start, then once per period, not once per message
    assert [(b - a) for a, b in zip(channel.pruned, channel.pruned[1:], strict=False)] == [
        timedelta(hours=1)
    ] * 2


# --- acceptance 9: shutdown --------------------------------------------------------------------


class SteppedAdapter:
    """Two pages. The second one holds (forever, or for `delay` real seconds) so a test can stop
    the supervisor in the middle of a slice."""

    provider = "fake_mail"

    def __init__(self, *, hold: bool = False, delay: float = 0.0) -> None:
        self.hold = hold
        self.delay = delay
        self.pages: list[str | None] = []
        self.entered = anyio.Event()

    def query_fingerprint(self) -> str:
        return payload_hash({"provider": "fake_mail", "query": "stepped"})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        self.pages.append(page)
        if page is None:
            return ProviderPage(
                items=(FakeProvider.stage_item(batch, FakeItem("m1", "one")),), next_page="p2"
            )
        self.entered.set()
        if self.hold:
            await anyio.sleep_forever()
        await anyio.sleep(self.delay)
        return ProviderPage(
            items=(FakeProvider.stage_item(batch, FakeItem("m2", "two")),), final_token="tok-1"
        )


def staged_rows(db: Path) -> int:
    with open_store(db) as store:
        return count(store, "sync_staged_events")


@pytest.mark.anyio
async def test_shutdown_during_a_slice_publishes_nothing_frees_the_lock_and_a_restart_resumes(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_step", "fake_mail"))
    stuck = SteppedAdapter(hold=True)
    rig = make_rig(tmp_path, {"conn_step": stuck}, db=db)

    async with anyio.create_task_group() as tg:
        sup = rig.supervisor()
        tg.start_soon(sup.run)
        with anyio.fail_after(10):
            await sup.started.wait()
            await rig.vt.settle()
            await stuck.entered.wait()  # the slice is in its second page
        sup.request_stop()  # grace is 0.3 s of real time; the held fetch cannot finish

    with open_store(db) as store:
        assert store.events.list_events(CTX) == ()  # no partial publication
        assert count(store, "sync_staged_events") == 1  # the first page is kept for resumption
    with instance_lock(db):  # the lock was released
        pass

    resumed = SteppedAdapter()
    rig2 = make_rig(tmp_path, {"conn_step": resumed}, db=db)
    async with running(rig2.supervisor()) as sup2:
        # The restart floor: the batch was left staging at the first start, so it resumes after
        # the short retry delay, not at once.
        await rig2.vt.run_for(timedelta(seconds=10))
        events = sup2.store.events.list_events(sup2.ctx)

    assert resumed.pages == ["p2"]  # it resumed the batch, not refetched the first page
    assert sorted(e.provider_id for e in events) == ["m1", "m2"]
    assert staged_rows(db) == 0


@pytest.mark.anyio
async def test_a_stop_lets_work_in_flight_finish_inside_the_grace_period(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_step", "fake_mail"))
    slow = SteppedAdapter(delay=0.1)
    rig = make_rig(tmp_path, {"conn_step": slow}, db=db, run_shutdown_grace_s=5.0)

    async with anyio.create_task_group() as tg:
        sup = rig.supervisor()
        tg.start_soon(sup.run)
        with anyio.fail_after(10):
            await sup.started.wait()
            await rig.vt.settle()
            await slow.entered.wait()
        sup.request_stop()

    with open_store(db) as store:
        assert sorted(e.provider_id for e in store.events.list_events(CTX)) == ["m1", "m2"]
        assert count(store, "sync_staged_events") == 0


@pytest.mark.anyio
async def test_sigterm_is_a_graceful_stop_that_releases_the_lock(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db)
    rig = make_rig(tmp_path, db=db)
    sup = rig.supervisor()
    restore = install_stop_signals(sup)
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup.run)
            with anyio.fail_after(10):
                await sup.started.wait()
            signal.raise_signal(signal.SIGTERM)
    finally:
        restore()

    with instance_lock(db):
        pass
    final = read_run_status(db)
    assert final is not None and final["state"] == "stopped"


@pytest.mark.anyio
async def test_sighup_is_a_graceful_stop_that_releases_the_lock(tmp_path: Path) -> None:
    """A shell that dies sends SIGHUP on POSIX; it must drain like SIGTERM, not kill the run."""
    sighup = getattr(signal, "SIGHUP", None)
    if sighup is None:
        pytest.skip("no SIGHUP on this platform")
    db = tmp_path / "pa.db"
    seed(db)
    rig = make_rig(tmp_path, db=db)
    sup = rig.supervisor()
    restore = install_stop_signals(sup)
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(sup.run)
            with anyio.fail_after(10):
                await sup.started.wait()
            signal.raise_signal(sighup)
    finally:
        restore()

    with instance_lock(db):
        pass
    final = read_run_status(db)
    assert final is not None and final["state"] == "stopped"


# --- acceptance 10: pa sync --now --------------------------------------------------------------


@pytest.mark.anyio
async def test_sync_now_is_refused_while_pa_run_runs_and_works_when_it_does_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_manual", "fake_mail"))
    vt = VirtualTime()
    manual, times = provider(
        vt, {None: FakePage((FakeItem("m1", "one"), FakeItem("m2", "two")), final_token="t")}
    )
    rig = make_rig(tmp_path, {"conn_manual": manual}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    said: list[str] = []

    # The sync loop of the running supervisor would also call the adapter; use an unrelated
    # connection set for it so only `sync_now`'s own calls are counted below.
    other = make_rig(tmp_path, db=db)
    other.vt = vt
    other.parts.clock, other.parts.sleep = vt.clock, vt.sleep
    async with running(other.supervisor()):
        refused = await sync_now(
            rig.settings, rig.parts, OWNER, ConnectionId("conn_manual"), said.append, db_path=db
        )
        # Through the real command line, as the owner would type it.
        monkeypatch.setenv("PA_DATA_DIR", str(rig.settings.data_dir))
        monkeypatch.setenv("PA_MODE", "fixture")
        code = await anyio.to_thread.run_sync(
            main, ["sync", "--now", "conn_manual", "--owner", str(OWNER), "--db", str(db)]
        )
    assert refused == 1 and said == [RUN_ACTIVE_MESSAGE]
    assert "stop it first" not in RUN_ACTIVE_MESSAGE and "sync" in RUN_ACTIVE_MESSAGE
    assert code == 1 and RUN_ACTIVE_MESSAGE in capsys.readouterr().out
    assert times.at == []  # the refused passes never reached the provider

    said.clear()
    done = await sync_now(
        rig.settings, rig.parts, OWNER, ConnectionId("conn_manual"), said.append, db_path=db
    )
    assert done == 0 and said == ["synced: 2 new, 0 duplicate, 0 quarantined; cursor version 1"]
    assert len(times.at) == 1
    with open_store(db) as store:
        assert len(store.events.list_events(CTX)) == 2
    with instance_lock(db):  # and it let go of the lock
        pass


@pytest.mark.anyio
async def test_sync_now_reports_an_unknown_or_unconfigured_connection(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_orphan", "gmail"))
    rig = make_rig(tmp_path, db=db)
    said: list[str] = []

    assert (
        await sync_now(
            rig.settings, rig.parts, OWNER, ConnectionId("nope"), said.append, db_path=db
        )
        == 1
    )
    assert (
        await sync_now(
            rig.settings, rig.parts, OWNER, ConnectionId("conn_orphan"), said.append, db_path=db
        )
        == 1
    )
    assert said[0].startswith("invalid_input") and "no adapter is configured" in said[1]


# --- command line and small units --------------------------------------------------------------


def test_the_command_line_has_run_and_sync_now() -> None:
    parser = build_parser()
    assert parser.parse_args(["run", "--owner", "o"]).command == "run"
    sync = parser.parse_args(["sync", "--now", "conn_x"])
    assert (sync.command, sync.connection, sync.now) == ("sync", "conn_x", True)
    with pytest.raises(SystemExit):
        parser.parse_args(["sync", "conn_x"])  # --now is the only mode and must be explicit


def test_the_database_path_follows_the_mode(tmp_path: Path) -> None:
    fixture = settings_for(tmp_path)
    personal = settings_for(tmp_path, mode=RuntimeMode.PERSONAL)
    assert database_path(fixture) == fixture.data_dir / "fixture" / "pa.db"
    assert database_path(personal) == personal.data_dir / "pa.db"


def test_health_lines_carry_categories_and_class_names_only(tmp_path: Path) -> None:
    clock = VirtualClock(START)
    health = RuntimeHealth(clock, tmp_path / "status.json")
    assert health.status_lines() == ()
    health.ok("backup")
    clock.advance(timedelta(hours=3))
    health.fail("backup", "OSError")
    health.fail("backup", "OSError")
    health.note("triage", "not configured")
    assert health.status_lines() == (
        "backup: failing (OSError x2, last ok 3 h ago)",
        "triage: not configured",
    )
    health.ok("backup")
    assert health.status_lines() == ("triage: not configured",)
    written = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert written["lines"] == ["triage: not configured"]


# --- review round: S1 the database path, S2 the control channel and labels ----------------------


def adopt(rig: Rig, vt: VirtualTime) -> None:
    """Make `rig` use `vt` (adapters built from `vt` need the same clock the supervisor has)."""
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep


@pytest.mark.anyio
@pytest.mark.parametrize("relative", [False, True])
async def test_personal_mode_refuses_a_database_outside_the_data_directory_and_creates_nothing(
    tmp_path: Path, relative: bool
) -> None:
    outside = tmp_path / "elsewhere"
    # `..` must not smuggle a path out of the data directory.
    db = (
        tmp_path / "data" / "inside" / ".." / ".." / "elsewhere" / "pa.db"
        if relative
        else outside / "pa.db"
    )
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, db=db)
    rig.parts.guard = guard(tmp_path, encrypted=True)  # the gate would pass: the path is the issue
    said: list[str] = []

    with pytest.raises(PaError) as refused:
        await rig.supervisor().run()
    code = await sync_now(
        rig.settings, rig.parts, OWNER, ConnectionId("conn_x"), said.append, db_path=db
    )

    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert "under the data directory" in str(refused.value)
    assert code == 1 and "under the data directory" in said[0]
    assert not outside.exists()  # no lock file, no database, no folder


@pytest.mark.anyio
async def test_fixture_mode_leaves_the_database_path_free(tmp_path: Path) -> None:
    db = tmp_path / "anywhere" / "pa.db"  # not under data_dir
    fresh(db.parent)
    seed(db)
    async with running(make_rig(tmp_path, db=db).supervisor()) as sup:
        assert sup.startup is not None


@pytest.mark.anyio
async def test_the_control_channel_is_never_a_sync_candidate_and_no_connection_id_is_shown(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    bot_connection = "conn_telegram_123456789"  # the real one carries the bot ID
    seed(db, (bot_connection, "telegram"), ("conn_mail", "fake_mail"), ("conn_orphan", "gmail"))
    vt = VirtualTime()
    control, control_times = provider(vt, name="telegram", query="control")
    mail, mail_times = provider(
        vt, query="mail", fail_with=PaError(ErrorCategory.SOURCE_UNAVAILABLE, "down")
    )
    rig = make_rig(
        tmp_path,
        {bot_connection: control, "conn_mail": mail},
        providers=("telegram", "fake_mail"),
        db=db,
    )
    adopt(rig, vt)

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=30))
        lines = sup.health.status_lines()

    # Even with a factory registered for it, the control chat is never staged as a source:
    # owner commands can never become source events.
    assert control_times.at == []
    assert not any("telegram" in line for line in lines)
    assert len(mail_times.at) >= 3 and len(lines) >= 2  # the others were reported
    written = (tmp_path / "pa.db.run-status.json").read_text(encoding="utf-8")
    assert "conn_" not in written and "123456789" not in written
    assert any(line.startswith("sync:fake_mail:1") for line in lines)
    assert any(line.startswith("sync:gmail:1") for line in lines)
    assert not any("conn_" in line for line in lines)


# --- review round: R1 start-up recovery -----------------------------------------------------


class DiesInsideTheCall(FakeOwnerChannel):
    """The process dies inside the provider call; with `accepted`, after the provider logged it."""

    accepted = False

    def execute(self, payload: Any, correlation: str) -> Any:
        if self.accepted:
            super().execute(payload, correlation)
        raise ProcessDied


def stranded_dispatch(tmp_path: Path, *, accepted: bool) -> tuple[Rig, DiesInsideTheCall]:
    """A database whose reminder was claimed and sent (or not) when the process died."""
    world = build_world(tmp_path)
    dying = DiesInsideTheCall(CONTROL_CONN, CONTROL_CHAT, world.clock, owner_handle=OWNER_HANDLE)
    dying.accepted = accepted
    with pytest.raises(ProcessDied):
        deliver_due_reminders(world.ctx, world.store, dying, world.clock, "worker_dead")
    assert rows(world.store, "SELECT state FROM actions")[0][0] == "dispatching"
    world.store.close()
    # The dead worker's lease has expired by the time the new process starts.
    rig = make_rig(
        tmp_path,
        db=tmp_path / "pa.db",
        channel=FakeChannel(dying),
        start=world.clock.now() + timedelta(minutes=6),
    )
    return rig, dying


@pytest.mark.anyio
async def test_a_dispatch_in_flight_at_a_crash_becomes_unknown_at_start_and_is_never_resent(
    tmp_path: Path,
) -> None:
    rig, dying = stranded_dispatch(tmp_path, accepted=False)

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        assert sup.startup is not None and sup.startup.attempts_made_unknown == 1
        await rig.vt.run_for(timedelta(minutes=20))  # many ticks and reconcile asks
        (action,) = rows(sup.store, "SELECT state FROM actions")
        used = count(sup.store, "dispatch_attempts")

    assert action["state"] == "unknown"  # the provider has no record: never a guess
    assert dying.log == [] and used == 1  # nothing was sent from here


@pytest.mark.anyio
async def test_an_accepted_notice_in_flight_at_a_crash_stays_unknown_and_is_not_resent(
    tmp_path: Path,
) -> None:
    rig, dying = stranded_dispatch(tmp_path, accepted=True)  # the provider has the message

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        assert sup.startup is not None and sup.startup.attempts_made_unknown == 1
        await rig.vt.run_for(timedelta(minutes=5))
        (action,) = rows(sup.store, "SELECT state FROM actions")
        used = count(sup.store, "dispatch_attempts")

    assert len(dying.log) == 1  # the one message from before the crash, no second one
    assert action["state"] == "unknown" and used == 1  # a notice is checked by hand (DR1b)


@pytest.mark.anyio
async def test_a_specialist_claim_stranded_by_a_crash_is_retired_at_start(tmp_path: Path) -> None:
    path = tmp_path / "specialist.db"
    await workflow_seed(path)
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(WORKFLOW_NOW), scripted_model([]))
        strand(service, store, claim_ctx(), handoff(store))
        assert claim_rows(store) == [("deadline", "pending", None)]
    rig = make_rig(tmp_path, db=path, start=WORKFLOW_NOW)

    async with running(rig.supervisor(app.FIXTURE_OWNER)) as sup:
        assert sup.startup is not None and sup.startup.specialist_claims_retired == 1
        assert claim_rows(sup.store) == [("deadline", "invalidated", None)]


# --- review round: R2 owner-channel factory, R3 discovery health ---------------------------------


@pytest.mark.anyio
async def test_a_failing_owner_channel_factory_does_not_stop_pa_run(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_mail", "fake_mail"))
    vt = VirtualTime()
    mail, times = provider(vt)
    rig = make_rig(tmp_path, {"conn_mail": mail}, db=db)
    adopt(rig, vt)

    def paused(store: Store) -> FakeChannel:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the Telegram connection is not active")

    rig.parts.owner_channel = paused

    async with running(rig.supervisor()) as sup:
        await vt.run_for(timedelta(minutes=20))
        lines = sup.health.status_lines()

    assert len(times.at) >= 4  # sync ran
    assert any(line.startswith("owner_channel: failing (permission_denied") for line in lines)
    assert not any("not configured" in line and "owner_channel" in line for line in lines)


@pytest.mark.anyio
async def test_a_transient_discovery_failure_clears_on_the_next_good_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_orphan", "gmail"))  # no adapter, so every pass looks the connection up
    rig = make_rig(tmp_path, db=db)

    async with running(rig.supervisor()) as sup:
        await rig.vt.settle()
        real = sup.store.connections.get_connection
        failures = {"left": 1}

        def flaky(ctx: TrustedContext, connection_id: ConnectionId) -> Connection | None:
            if failures["left"]:
                failures["left"] -= 1
                raise sqlite3.OperationalError("database is locked")
            return real(ctx, connection_id)

        monkeypatch.setattr(sup.store.connections, "get_connection", flaky)
        await rig.vt.run_for(timedelta(seconds=30.5))  # the pass at +30 s fails
        failing = [x for x in sup.health.status_lines() if x.startswith("sync: failing")]
        assert failing and "OperationalError" in failing[0]
        await rig.vt.run_for(timedelta(seconds=3))  # retried after the 1 s backoff
        assert not any(x.startswith("sync: ") for x in sup.health.status_lines())


# --- review round: R4 failure floor, R5 restart floor, R6 jitter and concurrency ----------------


@pytest.mark.anyio
async def test_a_failure_whose_bookkeeping_did_not_persist_cannot_hot_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_down", "fake_mail"))
    vt = VirtualTime()
    down, times = provider(
        vt, fail_with=PaError(ErrorCategory.SOURCE_UNAVAILABLE, "provider is down")
    )
    rig = make_rig(tmp_path, {"conn_down": down}, db=db)
    adopt(rig, vt)

    def lost(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(SyncRepository, "record_sync_failure", lost)  # no stored backoff

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(seconds=60))

    assert 10 <= len(times.at) <= 13  # the retry-delay floor alone: one try every 5 s
    assert min(times.gaps()) >= 5


@pytest.mark.anyio
async def test_a_restart_does_not_call_the_provider_before_the_last_attempt_plus_the_interval(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_flap", "fake_mail"))
    with open_store(db) as store:  # the previous process ran at START and published
        before, _ = provider(VirtualTime())
        runner = SyncRunner(store.sync, store.jobs)
        await runner.run_once(CTX, before, ConnectionId("conn_flap"), START)
    vt = VirtualTime(START + timedelta(minutes=1))  # the process was restarted a minute later
    flap, times = provider(vt)
    rig = make_rig(tmp_path, {"conn_flap": flap}, db=db)
    adopt(rig, vt)

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(minutes=10))

    assert times.at[0] == START + timedelta(minutes=5)  # not at the restart


@pytest.mark.anyio
async def test_a_restart_resumes_a_staging_batch_after_the_short_delay_not_the_interval(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_big", "fake_mail"))
    pages: dict[str | None, FakePage | CursorExpired] = {}
    for n in range(12):
        key = None if n == 0 else f"p{n}"
        nxt = f"p{n + 1}" if n < 11 else None
        pages[key] = FakePage(
            (FakeItem(f"m{n}", f"item {n}"),), next_page=nxt, final_token="tok" if n == 11 else None
        )
    with open_store(db) as store:  # a first process fetched one slice, then died
        first, _ = provider(VirtualTime(), pages)
        runner = SyncRunner(store.sync, store.jobs)
        assert await runner.run_once(CTX, first, ConnectionId("conn_big"), START) is None
    vt = VirtualTime(START + timedelta(seconds=1))
    resumed, times = provider(vt, pages)
    rig = make_rig(tmp_path, {"conn_big": resumed}, db=db)
    adopt(rig, vt)

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(seconds=30))

    assert times.at[0] == START + timedelta(seconds=5)


def fresh(folder: Path) -> Path:
    folder.mkdir(parents=True)
    return folder


async def first_call_offsets(tmp_path: Path, jitter: int) -> list[float]:
    fresh(tmp_path)
    db = tmp_path / "pa.db"
    ids = ("conn_a", "conn_b", "conn_c")
    seed(db, *((i, "fake_mail") for i in ids))
    vt = VirtualTime()
    found = {i: provider(vt, query=i) for i in ids}
    rig = make_rig(tmp_path, {i: found[i][0] for i in ids}, db=db, run_start_jitter_s=jitter)
    adopt(rig, vt)
    async with running(rig.supervisor()):
        await vt.run_for(timedelta(seconds=jitter + 1))
    return [(found[i][1].at[0] - START).total_seconds() for i in ids]


@pytest.mark.anyio
async def test_connections_start_with_a_seeded_jitter_so_they_do_not_call_together(
    tmp_path: Path,
) -> None:
    first = await first_call_offsets(tmp_path / "one", 30)
    again = await first_call_offsets(tmp_path / "two", 30)

    assert all(0 <= offset <= 30 for offset in first)
    assert len(set(first)) == 3  # spread out, not simultaneous
    assert first == again  # a seeded generator: the same run twice gives the same schedule


class CountingAdapter:
    """Counts how many slices run at the same time across all instances sharing `peak`."""

    provider = "fake_mail"

    def __init__(self, name: str, peak: dict[str, int]) -> None:
        self._name = name
        self._peak = peak
        self.calls = 0

    def query_fingerprint(self) -> str:
        return payload_hash({"provider": "fake_mail", "query": self._name})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        self.calls += 1
        self._peak["active"] += 1
        self._peak["peak"] = max(self._peak["peak"], self._peak["active"])
        for _ in range(5):  # a real suspension: others would interleave here if allowed
            await anyio.lowlevel.checkpoint()
        self._peak["active"] -= 1
        return ProviderPage(items=(), final_token="tok")


@pytest.mark.anyio
@pytest.mark.parametrize(("cap", "expected_peak"), [(2, 2), (1, 1), (5, 5)])
async def test_sync_slices_run_under_a_concurrency_cap_across_connections(
    tmp_path: Path, cap: int, expected_peak: int
) -> None:
    db = tmp_path / "pa.db"
    ids = [f"conn_{n}" for n in range(5)]
    seed(db, *((i, "fake_mail") for i in ids))
    peak = {"active": 0, "peak": 0}
    adapters = {i: CountingAdapter(i, peak) for i in ids}
    rig = make_rig(tmp_path, adapters, db=db, run_sync_concurrency=cap)

    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(seconds=40))

    assert all(a.calls == 1 for a in adapters.values())  # every connection did sync
    assert peak["peak"] == expected_peak


def test_the_default_concurrency_cap_is_two_and_the_jitter_is_ten_seconds() -> None:
    plain = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    assert (plain.run_sync_concurrency, plain.run_start_jitter_s) == (2, 10)


# --- review round 2: N1 damaged stamps, N2 the control channel in sync --now ---------------------


async def seed_with_a_run(db: Path, *ids: str) -> None:
    """Connections that each ran once at START (so a sync state row exists)."""
    seed(db, *((i, "fake_mail") for i in ids))
    with open_store(db) as store:
        runner = SyncRunner(store.sync, store.jobs)
        for i in ids:
            before, _ = provider(VirtualTime(), query=i)
            await runner.run_once(CTX, before, ConnectionId(i), START)


def stamp_attempt(db: Path, connection_id: str, raw: str) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "UPDATE source_sync_state SET last_attempt_at = ? WHERE connection_id = ?",
            (raw, connection_id),
        )
        conn.commit()


@pytest.mark.anyio
async def test_a_stamp_in_the_far_future_delays_the_first_run_by_one_interval_at_most(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    await seed_with_a_run(db, "conn_future")
    stamp_attempt(db, "conn_future", "2099-01-01T00:00:00.000000Z")
    vt = VirtualTime(START + timedelta(minutes=1))
    future, times = provider(vt, query="conn_future")
    rig = make_rig(tmp_path, {"conn_future": future}, db=db)
    adopt(rig, vt)

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(minutes=10))

    assert times.at and times.at[0] <= START + timedelta(minutes=1) + timedelta(seconds=300)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "raw",
    ["9999-12-31T23:59:59.000000Z", "2026-13-45T99:99:99.000000Z"],
    ids=["overflow", "invalid"],
)
async def test_an_unusable_stamp_does_not_end_pa_run_and_the_other_connections_are_unaffected(
    tmp_path: Path, raw: str
) -> None:
    db = tmp_path / "pa.db"
    await seed_with_a_run(db, "conn_bad", "conn_fine")
    stamp_attempt(db, "conn_bad", raw)
    vt = VirtualTime(START + timedelta(minutes=1))
    bad, bad_times = provider(vt, query="conn_bad")
    fine, fine_times = provider(vt, query="conn_fine")
    rig = make_rig(tmp_path, {"conn_bad": bad, "conn_fine": fine}, db=db)
    adopt(rig, vt)

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(minutes=20))

    assert len(bad_times.at) >= 3  # the damaged connection still syncs, on the interval
    assert min(bad_times.gaps()) >= 300
    assert fine_times.at[0] == START + timedelta(minutes=5)  # the restart floor, untouched
    assert len(fine_times.at) >= 3


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["telegram", "Telegram ", " TELEGRAM"])
async def test_the_control_channel_is_refused_by_sync_now_and_discovery_under_any_spelling(
    tmp_path: Path, name: str
) -> None:
    db = tmp_path / "pa.db"
    seed(db, ("conn_control", name))
    vt = VirtualTime()
    control, times = provider(vt, name=name, query="control")
    rig = make_rig(tmp_path, {"conn_control": control}, providers=(name,), db=db)
    adopt(rig, vt)
    said: list[str] = []

    code = await sync_now(
        rig.settings, rig.parts, OWNER, ConnectionId("conn_control"), said.append, db_path=db
    )
    assert code == 1
    assert said == ["invalid_input: the connection is unknown or not active"]  # as if unknown

    async with running(rig.supervisor()):
        await vt.run_for(timedelta(minutes=10))
    assert times.at == []


@pytest.mark.anyio
async def test_the_outbox_pass_offers_the_google_consent_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3.20b's notice for a refused Google source is only useful if the supervisor delivers it:
    the outbox pass calls it with the owner's context and the paired channel's adapter."""
    from pa.channel import consent_notice
    from pa.ops import runtime

    calls: list[object] = []

    def spy(ctx: object, store: object, adapter: object, clock: object) -> object:
        calls.append(adapter)
        return consent_notice.ConsentNoticeReport()

    monkeypatch.setattr(runtime, "deliver_consent_notice", spy)
    rig, _, channel = world_rig(tmp_path)

    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=2))

    assert calls and all(adapter is channel.adapter for adapter in calls)


@pytest.mark.anyio
async def test_a_rate_limited_sync_logs_the_call_reason_header_and_backoffs_and_shows_the_sentence(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from pa.connectors.base import RateLimited
    from pa.ops.logging import ACTIVITY_LOGGER, parse_activity_line

    caplog.set_level(logging.INFO, logger=ACTIVITY_LOGGER)
    db = tmp_path / "pa.db"
    seed(db, ("conn_bad", "fake_mail"))
    vt = VirtualTime()
    limited = RateLimited(
        "gmail rate limited on messages.get (HTTP 403, reason userRateLimitExceeded, "
        "no Retry-After)",
        reason="userRateLimitExceeded",
        call="messages.get",
    )
    limited.backoffs = 3
    bad, _ = provider(vt, query="bad", fail_with=limited)
    rig = make_rig(tmp_path, {"conn_bad": bad}, db=db)
    rig.vt = vt
    rig.parts.clock, rig.parts.sleep = vt.clock, vt.sleep
    async with running(rig.supervisor()) as sup:
        await vt.run_for(HOUR)
        line = next(x for x in sup.health.status_lines() if "fake_mail:1" in x)
    assert "rate_limited" in line  # a provider outside the Google ones shows the category only
    # For Gmail the supervisor shows the code-written sentence as it is.
    shown = runtime_module._detail(limited, message=True)  # pyright: ignore[reportPrivateUsage]
    assert shown == "rate_limited: " + limited.failure.message
    records = [
        parse_activity_line(f"2026-11-08T10:00:00Z INFO {r.name} {r.getMessage()}")
        for r in caplog.records
        if r.name == ACTIVITY_LOGGER
    ]
    why = [r for r in records if r is not None and r.code == "rate_limit_why"]
    assert why and why[0].count == 3
    assert why[0].ref == "why_userRateLimitExceeded.no_retry_after.messages.get"
    assert any(r is not None and r.code == "rate_limited" for r in records)


# --- D3.x: tasks made from history ------------------------------------------------------------


def _edit_world(db: Path, sql: str, *args: object) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(sql, args)
        conn.commit()


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _make_world_task_old(rig: Rig, world: World) -> None:
    """The world's task cites a message first seen at T0 and is undated. Saying the message was
    first seen 60 days after it was written makes it a task made from old mail."""
    _edit_world(
        rig.db,
        "UPDATE source_events SET observed_at = ? WHERE event_id = 'evt_1'",
        _stamp(world.clock.now() + timedelta(days=60)),
    )


def _marker(db: Path) -> Path:
    return db.with_name(db.name + runtime_module.TIDY_MARKER_SUFFIX)


@pytest.mark.anyio
async def test_the_one_time_tidy_runs_at_start_once_and_the_status_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="pa.activity")
    rig, world, _ = world_rig(tmp_path)
    _make_world_task_old(rig, world)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        obligation = ObligationService(sup.store).get_obligation(sup.ctx, world.obligation_id)
        assert obligation is not None and obligation.state is ObligationState.CANCELLED
        events = ObligationService(sup.store).history(sup.ctx, world.obligation_id)
        assert events[-1].reason == "stale_on_arrival"
        assert "tidied: Tidied 1 outdated tasks from old messages" in sup.health.status_lines()
    lines = [r.getMessage() for r in caplog.records if r.name == "pa.activity"]
    assert any("area=tasks code=tidied_old n=1" in line for line in lines)
    assert _marker(rig.db).exists()  # a finished pass is recorded

    # The next start finds nothing: no second line, no second log entry.
    caplog.clear()
    rig2 = make_rig(tmp_path, db=rig.db, start=world.clock.now())
    async with running(rig2.supervisor(WORLD_OWNER)) as sup:
        assert not any(line.startswith("tidied:") for line in sup.health.status_lines())
    assert not any("code=tidied_old" in r.getMessage() for r in caplog.records)


@pytest.mark.anyio
async def test_with_the_marker_present_a_later_start_does_nothing_even_for_new_stale_tasks(
    tmp_path: Path,
) -> None:
    rig, world, _ = world_rig(tmp_path)
    async with running(rig.supervisor(WORLD_OWNER)):
        pass  # nothing stale: the pass finishes and the marker is written
    assert _marker(rig.db).exists()
    _make_world_task_old(rig, world)
    rig2 = make_rig(tmp_path, db=rig.db, start=world.clock.now(), triage_undated_max_age_days=1)
    async with running(rig2.supervisor(WORLD_OWNER)) as sup:
        found = ObligationService(sup.store).get_obligation(sup.ctx, world.obligation_id)
        assert found is not None and found.state is ObligationState.ACTIVE
        assert not any(line.startswith("tidied:") for line in sup.health.status_lines())


@pytest.mark.anyio
async def test_an_incomplete_or_faulty_pass_leaves_the_marker_unwritten_so_the_next_start_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.obligations.staleness import TidyReport

    rig, world, _ = world_rig(tmp_path)
    _make_world_task_old(rig, world)
    real = runtime_module.tidy_stale_on_arrival
    with monkeypatch.context() as patched:
        patched.setattr(
            runtime_module,
            "tidy_stale_on_arrival",
            lambda *a, **k: TidyReport(examined=5, cancelled=0, complete=False),
        )
        async with running(rig.supervisor(WORLD_OWNER)):
            pass
        assert not _marker(rig.db).exists()

        def boom(*a: Any, **k: Any) -> TidyReport:
            raise RuntimeError("synthetic fault")

        patched.setattr(runtime_module, "tidy_stale_on_arrival", boom)
        async with running(rig.supervisor(WORLD_OWNER)):
            pass
        assert not _marker(rig.db).exists()
        patched.setattr(runtime_module, "tidy_stale_on_arrival", real)
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        found = ObligationService(sup.store).get_obligation(sup.ctx, world.obligation_id)
        assert found is not None and found.state is ObligationState.CANCELLED
    assert _marker(rig.db).exists()


@pytest.mark.anyio
async def test_the_prune_pass_expires_a_stale_proposal_and_logs_counts_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="pa.activity")
    rig, world, _ = world_rig(tmp_path)
    due = TimeWindow(
        start_day=date(2026, 10, 1),
        end_day=date(2026, 10, 2),
        zone="Europe/Brussels",
        uncertain=False,
    )
    _edit_world(
        rig.db,
        "UPDATE obligations SET state = 'proposed', due_json = ?, created_at = ?,"
        " updated_at = ? WHERE obligation_id = ?",
        due.model_dump_json(),
        _stamp(datetime(2026, 10, 1, tzinfo=UTC)),
        _stamp(datetime(2026, 10, 1, tzinfo=UTC)),
        world.obligation_id,
    )
    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=1))
        service = ObligationService(sup.store)
        found = service.get_obligation(sup.ctx, world.obligation_id)
        assert found is not None and found.state is ObligationState.CANCELLED
        assert service.history(sup.ctx, world.obligation_id)[-1].reason == "expired_unanswered"
        assert "closed: Closed 1 unanswered suggestions" in sup.health.status_lines()
    lines = [r.getMessage() for r in caplog.records if r.name == "pa.activity"]
    assert any("area=tasks code=expired n=1" in line for line in lines)
