"""D3.9: per-connection sync state, recorded by `SyncRunner.run_once`.

Synthetic data only. The jitter comes from a seeded `random.Random`, so a backoff is an exact
number a test can compare, and a different seed gives a different one.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.connectors.sync import SYNC_BACKOFF_BASE, SYNC_BACKOFF_CAP, SyncRunner
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    CursorCoverage,
    CursorExpired,
    RuntimeMode,
    SourceSyncState,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_state")
CONN = ConnectionId("conn_state")
T0 = datetime(2026, 10, 26, 8, tzinfo=UTC)
CTX = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
OK: dict[str | None, FakePage | CursorExpired] = {
    None: FakePage((FakeItem("m1", "first"),), final_token="tok-1")
}
MARKER = "STATE-MARKER-91c2"


def seeded(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311 - a seeded jitter source for a test, not a secret


@pytest.fixture
def store(tmp_path: Path):
    with open_store(tmp_path / "state.db") as opened:
        opened.connections.register_connection(
            CTX,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_fake",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield opened


def runner_for(store: Store, seed: int = 1) -> SyncRunner:
    return SyncRunner(store.sync, store.jobs, rng=seeded(seed))


def state_of(store: Store, provider: FakeProvider) -> SourceSyncState:
    found = store.sync.get_sync_state(CTX, CONN, provider.query_fingerprint())
    assert found is not None
    return found


async def fail_once(
    runner: SyncRunner, provider: FakeProvider, at: datetime, category: ErrorCategory
) -> None:
    with pytest.raises(PaError) as err:
        await runner.run_once(CTX, provider, CONN, at)
    assert err.value.category is category


# --- 7. success, failure and the backoff ---------------------------------------------------------


@pytest.mark.anyio
async def test_a_success_records_the_attempt_and_the_published_version(store: Store) -> None:
    provider = FakeProvider(OK)
    await runner_for(store).run_once(CTX, provider, CONN, T0)

    state = state_of(store, provider)
    assert (state.last_attempt_at, state.last_success_at) == (T0, T0)
    assert (state.consecutive_failures, state.last_failure_category, state.next_due_at) == (
        0,
        None,
        None,
    )
    assert state.last_published_version == 1
    assert (state.quarantined_count, state.oldest_quarantine_at) == (0, None)


@pytest.mark.anyio
async def test_three_source_failures_back_off_with_increasing_due_times_within_the_cap(
    store: Store,
) -> None:
    broken = FakeProvider(OK, fail_with=ConnectionError("provider down"))
    runner = runner_for(store)
    dues: list[datetime] = []
    delays: list[timedelta] = []
    for n in range(3):
        at = T0 + timedelta(minutes=10 * n)
        await fail_once(runner, broken, at, ErrorCategory.SOURCE_UNAVAILABLE)
        state = state_of(store, broken)
        assert state.next_due_at is not None
        dues.append(state.next_due_at)
        delays.append(state.next_due_at - at)
        assert state.consecutive_failures == n + 1
        assert state.last_failure_category is ErrorCategory.SOURCE_UNAVAILABLE
        assert state.last_attempt_at == at

    assert delays[0] < delays[1] < delays[2]  # exponential, and jitter never reorders the steps
    assert all(timedelta(0) < d <= SYNC_BACKOFF_CAP for d in delays)
    assert delays[0] <= SYNC_BACKOFF_BASE
    assert delays[1] <= 2 * SYNC_BACKOFF_BASE and delays[2] <= 4 * SYNC_BACKOFF_BASE


@pytest.mark.anyio
async def test_the_jitter_is_seeded_and_changes_with_the_seed(store: Store) -> None:
    broken = FakeProvider(OK, fail_with=ConnectionError("provider down"))

    async def first_delay(seed: int) -> timedelta:
        await fail_once(runner_for(store, seed), broken, T0, ErrorCategory.SOURCE_UNAVAILABLE)
        due = state_of(store, broken).next_due_at
        assert due is not None
        with store.writer.transaction() as conn:  # start the next sample from zero failures
            conn.execute("DELETE FROM source_sync_state")
        return due - T0

    same = [await first_delay(7), await first_delay(7)]
    other = await first_delay(8)

    assert same[0] == same[1]
    assert other != same[0]


@pytest.mark.anyio
async def test_the_backoff_stops_growing_at_the_cap(store: Store) -> None:
    broken = FakeProvider(OK, fail_with=ConnectionError("provider down"))
    runner = runner_for(store)
    for n in range(14):  # 60 s * 2**13 is far past the cap
        await fail_once(runner, broken, T0 + timedelta(hours=n), ErrorCategory.SOURCE_UNAVAILABLE)

    state = state_of(store, broken)
    assert state.consecutive_failures == 14
    assert state.next_due_at is not None
    delay = state.next_due_at - (T0 + timedelta(hours=13))
    assert SYNC_BACKOFF_CAP * 0.5 <= delay <= SYNC_BACKOFF_CAP  # jittered, never above the cap


@pytest.mark.anyio
async def test_a_success_after_failures_resets_the_count_and_the_backoff(store: Store) -> None:
    broken = FakeProvider(OK, fail_with=ConnectionError("provider down"))
    runner = runner_for(store)
    await fail_once(runner, broken, T0, ErrorCategory.SOURCE_UNAVAILABLE)
    await fail_once(runner, broken, T0 + timedelta(minutes=5), ErrorCategory.SOURCE_UNAVAILABLE)
    assert state_of(store, broken).consecutive_failures == 2

    healthy = FakeProvider(OK)
    later = T0 + timedelta(hours=1)
    await runner.run_once(CTX, healthy, CONN, later)

    state = state_of(store, healthy)
    assert (state.consecutive_failures, state.next_due_at, state.last_failure_category) == (
        0,
        None,
        None,
    )
    assert (state.last_success_at, state.last_attempt_at) == (later, later)


@pytest.mark.anyio
@pytest.mark.parametrize("category", [ErrorCategory.RATE_LIMITED, ErrorCategory.BUDGET_EXHAUSTED])
async def test_rate_limited_and_budget_exhausted_are_recorded_with_their_category(
    store: Store, category: ErrorCategory
) -> None:
    limited = FakeProvider(OK, fail_with=PaError(category, "synthetic"))
    await fail_once(runner_for(store), limited, T0, category)

    state = state_of(store, limited)
    assert state.last_failure_category is category
    assert state.consecutive_failures == 1
    assert state.next_due_at is not None and state.next_due_at > T0


@pytest.mark.anyio
async def test_an_over_cap_rebuild_records_budget_exhausted_and_keeps_rebuild_required(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = runner_for(store)
    await runner.run_once(CTX, FakeProvider(OK), CONN, T0)
    fingerprint = FakeProvider(OK).query_fingerprint()
    store.sync.mark_rebuild_required(CTX, CONN, fingerprint, T0, base_version=1)
    monkeypatch.setattr("pa.db.sync.SYNC_BATCH_MAX_ITEMS", 2)
    big = FakeProvider(
        {None: FakePage(tuple(FakeItem(f"m{n}", f"text {n}") for n in range(3)), final_token="t")}
    )

    await fail_once(runner, big, T0 + timedelta(minutes=5), ErrorCategory.BUDGET_EXHAUSTED)

    cursor = store.sync.get_cursor(CTX, CONN, fingerprint)
    assert cursor is not None
    assert (cursor.coverage, cursor.version) == (CursorCoverage.REBUILD_REQUIRED, 1)
    state = state_of(store, big)
    assert state.last_failure_category is ErrorCategory.BUDGET_EXHAUSTED
    assert state.last_published_version == 1  # nothing was truncated into a newer version
    assert [e.provider_id for e in store.events.list_events(CTX)] == ["m1"]


@pytest.mark.anyio
async def test_losing_a_race_is_an_attempt_not_a_failure(store: Store) -> None:
    store.sync.record_sync_failure(
        CTX,
        CONN,
        FakeProvider(OK).query_fingerprint(),
        T0,
        ErrorCategory.SOURCE_UNAVAILABLE,
        seeded(1),
    )
    store.sync.record_sync_attempt(
        CTX, CONN, FakeProvider(OK).query_fingerprint(), T0 + timedelta(minutes=1)
    )

    state = state_of(store, FakeProvider(OK))
    assert state.consecutive_failures == 1  # a lost compare-and-set neither adds nor clears
    assert state.last_attempt_at == T0 + timedelta(minutes=1)


@pytest.mark.anyio
async def test_recording_state_for_an_unknown_or_forgotten_connection_leaves_no_row(
    store: Store,
) -> None:
    fingerprint = FakeProvider(OK).query_fingerprint()
    store.sync.record_sync_failure(
        CTX,
        ConnectionId("conn_unknown"),
        fingerprint,
        T0,
        ErrorCategory.INVALID_INPUT,
        seeded(1),
    )
    store.connections.set_connection_state(CTX, CONN, ConnectionState.FORGOTTEN, T0)
    store.sync.record_sync_failure(
        CTX, CONN, fingerprint, T0, ErrorCategory.PERMISSION_DENIED, seeded(1)
    )

    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_sync_state").fetchone()[0] == 0


@pytest.mark.anyio
async def test_a_failing_run_records_no_provider_text(store: Store) -> None:
    broken = FakeProvider(OK, fail_with=ConnectionError(f"provider echoed {MARKER}"))
    await fail_once(runner_for(store), broken, T0, ErrorCategory.SOURCE_UNAVAILABLE)

    with store.db.reader() as conn:
        dumped = repr([tuple(row) for row in conn.execute("SELECT * FROM source_sync_state")])
    assert MARKER not in dumped and "echoed" not in dumped


# --- the bookkeeping never changes the run's result ----------------------------------------------


def unavailable(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("state store unavailable")


@pytest.mark.anyio
async def test_a_failing_state_write_never_replaces_the_runs_own_error(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store.sync, "record_sync_failure", unavailable)
    limited = FakeProvider(OK, fail_with=PaError(ErrorCategory.RATE_LIMITED, "synthetic"))

    await fail_once(runner_for(store), limited, T0, ErrorCategory.RATE_LIMITED)


@pytest.mark.anyio
async def test_a_failing_state_write_does_not_skip_job_materialization(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store.sync, "record_sync_success", unavailable)

    receipt = await runner_for(store).run_once(CTX, FakeProvider(OK), CONN, T0)

    assert receipt is not None and receipt.events_new == 1
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
