"""D2.3 acceptance 7 (queue half), 10, 11 and 12: materialization, bounds, crash and leases."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    JobKind,
    JobState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.store import Store, open_store

OWNER_A = OwnerId("owner_a")
CHAT = ConnectionId("conn_chat")
T0 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def ctx(owner: OwnerId = OWNER_A) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def make_event(n: int, *, generation: int = 1, revision: str = "1") -> tuple[SourceEvent, str]:
    text = f"synthetic message number {n} revision {revision}"
    event = SourceEvent(
        event_id=EventId(f"evt_{n}_{revision}"),
        owner_id=OWNER_A,
        connection_id=CHAT,
        connection_generation=generation,
        provider_id=f"msg_{n}",
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id="thread_1",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=T0,
            zone="Europe/Brussels",
        ),
        observed_at=T0,
        content_hash=content_hash(text),
    )
    return event, text


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db")
    opened.connections.register_connection(
        ctx(),
        Connection(
            connection_id=CHAT,
            owner_id=OWNER_A,
            provider="chat_fixture",
            provider_principal="principal_1",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    yield opened
    opened.close()


def record(store: Store, n: int, **kwargs: Any) -> SourceEvent:
    event, body = make_event(n, **kwargs)
    assert store.events.record_source_event(ctx(), event, body) is True
    return event


def record_many(store: Store, start: int, stop: int) -> None:
    """Bulk intake for the large tests. One commit per event costs about 4 ms with
    synchronous=FULL, so 10,000 events would spend a minute on fsync; this runs the same intake
    logic (`_record_in`, which `record_source_event` wraps) inside one transaction instead."""
    with store.writer.transaction() as conn:
        for n in range(start, stop):
            event, body = make_event(n)
            assert store.events._record_in(conn, ctx(), event, body) is True


def states(store: Store) -> dict[JobState, int]:
    out: dict[JobState, int] = {}
    for job in store.jobs.list_jobs(ctx()):
        out[job.state] = out.get(job.state, 0) + 1
    return out


# --- 7. Pausing cancels pending jobs; an older generation is never leased -----------------------


def test_pausing_a_connection_cancels_its_pending_jobs(store: Store) -> None:
    for n in range(3):
        record(store, n)
    store.jobs.materialize_jobs(ctx(), T0)
    assert states(store) == {JobState.PENDING: 3}

    paused = store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)
    assert paused.generation == 2
    assert paused.state is ConnectionState.PAUSED
    assert states(store) == {JobState.CANCELLED: 3}
    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None


def test_a_job_from_an_older_generation_is_cancelled_not_leased(store: Store) -> None:
    older = record(store, 1)
    (job,) = store.jobs.materialize_jobs(ctx(), T0)
    assert job.connection_generation == 1
    # Simulate the race where the generation moved without the pending-job sweep (for example
    # a job inserted just after it): the lease path must still refuse it.
    with store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET generation = 2 WHERE connection_id = ?", (CHAT,))

    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None
    stored = store.jobs.get_job(ctx(), job.job_id)
    assert stored is not None
    assert stored.state is JobState.CANCELLED
    assert stored.attempt == 0
    assert stored.source_event_id == older.event_id


def test_an_expired_lease_on_an_older_generation_is_cancelled_not_reclaimed(
    store: Store,
) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    leased = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert leased is not None
    with store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET generation = 2 WHERE connection_id = ?", (CHAT,))

    assert store.jobs.lease_next(ctx(), "worker_2", T0 + MINUTE, MINUTE) is None
    stored = store.jobs.get_job(ctx(), leased.job_id)
    assert stored is not None
    assert (stored.state, stored.lease_owner, stored.attempt) == (JobState.CANCELLED, None, 1)


def test_pausing_cancels_a_leased_job_and_its_worker_cannot_commit(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    leased = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert leased is not None
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)

    with pytest.raises(PaError) as caught:
        store.jobs.complete(ctx(), leased.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert caught.value.category is ErrorCategory.STALE_REVISION
    stored = store.jobs.get_job(ctx(), leased.job_id)
    assert stored is not None
    assert (stored.state, stored.lease_owner) == (JobState.CANCELLED, None)


def test_an_event_waiting_for_its_job_is_cancelled_when_the_connection_paused(
    store: Store,
) -> None:
    waiting = record(store, 1)  # intake only; no job yet
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)

    created = store.jobs.materialize_jobs(ctx(), T0)
    assert [j.state for j in created] == [JobState.CANCELLED]  # kept for audit, never runnable
    assert created[0].source_event_id == waiting.event_id
    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None
    assert store.jobs.materialize_jobs(ctx(), T0) == ()  # watermark moved past it


def test_resuming_does_not_revive_old_work(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.ACTIVE, T0)
    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None
    assert states(store) == {JobState.CANCELLED: 1}


def test_setting_the_same_state_again_changes_nothing(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    same = store.connections.set_connection_state(ctx(), CHAT, ConnectionState.ACTIVE, T0)
    assert same.generation == 1
    assert states(store) == {JobState.PENDING: 1}


# --- 10. Bounded materialization ----------------------------------------------------------------


def test_materialization_stops_at_capacity_and_resumes_when_a_job_finishes(
    store: Store,
) -> None:
    record_many(store, 0, 1001)
    created = store.jobs.materialize_jobs(ctx(), T0, capacity=1000)
    assert len(created) == 1000
    assert states(store) == {JobState.PENDING: 1000}
    # Jobs follow intake order, so the one event left waiting is the last to arrive.
    waiting = store.events.find_event(ctx(), CHAT, "msg_1000", "1")
    assert waiting is not None
    assert waiting.event_id not in {j.source_event_id for j in created}
    assert store.jobs.materialize_jobs(ctx(), T0, capacity=1000) == ()  # still full

    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
    last = store.jobs.materialize_jobs(ctx(), T0, capacity=1000)
    assert [j.source_event_id for j in last] == [waiting.event_id]
    assert states(store) == {JobState.PENDING: 1000, JobState.SUCCEEDED: 1}


def test_leased_jobs_count_against_capacity(store: Store) -> None:
    record_many(store, 0, 5)
    store.jobs.materialize_jobs(ctx(), T0, capacity=2)
    leased = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert leased is not None
    assert store.jobs.materialize_jobs(ctx(), T0, capacity=2) == ()  # 1 pending + 1 leased
    store.jobs.complete(ctx(), leased.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert len(store.jobs.materialize_jobs(ctx(), T0, capacity=2)) == 1


def test_a_lowered_capacity_below_the_active_count_creates_nothing(store: Store) -> None:
    record_many(store, 0, 6)
    assert len(store.jobs.materialize_jobs(ctx(), T0, capacity=3)) == 3
    # 3 active > capacity 1: the room is negative, so no triage row may create a job.
    assert store.jobs.materialize_jobs(ctx(), T0, capacity=1) == ()
    assert states(store) == {JobState.PENDING: 3}


def test_a_full_queue_still_routes_calendar_and_retraction_events_but_holds_triage_ones(
    store: Store,
) -> None:
    """Audit4-3: a triage backlog returned before routing anything, so a stored calendar change
    was not projected for hours. Only a row that needs a triage job waits, and the watermark
    stops before it."""
    record_many(store, 0, 3)
    assert len(store.jobs.materialize_jobs(ctx(), T0, capacity=3)) == 3

    def raw(n: int, kind: EventKind, revision: str) -> None:
        event, body = make_event(n, revision=revision)
        if kind is EventKind.DELETE:
            body = ""  # a delete carries no text
        changed = event.model_copy(update={"event_kind": kind, "content_hash": content_hash(body)})
        store.events.record_source_event(ctx(), changed, body)

    raw(50, EventKind.CALENDAR_CHANGE, "c1")
    raw(51, EventKind.DELETE, "d1")
    raw(52, EventKind.MESSAGE, "1")  # needs a job: waits
    raw(53, EventKind.DELETE, "d2")  # behind the waiting row: not reached this pass
    assert store.jobs.materialize_jobs(ctx(), T0, capacity=3) == ()

    with store.db.reader() as conn:
        routed = {r["event_id"]: r["route"] for r in conn.execute("SELECT * FROM event_routes")}
    assert routed["evt_50_c1"] == "calendar" and routed["evt_51_d1"] == "retraction"
    assert "evt_52_1" not in routed and "evt_53_d2" not in routed

    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
    (waiting,) = store.jobs.materialize_jobs(ctx(), T0, capacity=3)
    assert waiting.source_event_id == "evt_52_1"


def test_capacity_must_be_positive(store: Store) -> None:
    with pytest.raises(PaError) as err:
        store.jobs.materialize_jobs(ctx(), T0, capacity=0)
    assert err.value.category is ErrorCategory.INVALID_INPUT


def test_ten_thousand_events_drain_through_lease_complete_materialize(store: Store) -> None:
    total = 10_000
    record_many(store, 0, total)
    with store.db.reader() as conn:
        event_ids = {r[0] for r in conn.execute("SELECT event_id FROM source_events")}
    assert len(event_ids) == total

    done: list[str] = []
    rounds = 0
    while True:
        created = store.jobs.materialize_jobs(ctx(), T0, capacity=1000)
        job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
        if job is None:
            assert created == ()
            break
        rounds += 1
        # Drain everything leasable, then loop back to materialize more: the 1,000 bound holds
        # throughout because leased and pending jobs both count.
        while job is not None:
            assert job.source_event_id is not None
            done.append(job.source_event_id)
            store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
            job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)

    assert rounds == 10
    assert len(done) == total
    assert len(set(done)) == total  # no event handled twice
    all_jobs = store.jobs.list_jobs(ctx())
    assert len(all_jobs) == total
    assert {j.source_event_id for j in all_jobs} == event_ids  # none missed
    assert {j.state for j in all_jobs} == {JobState.SUCCEEDED}
    assert len({j.dedupe_key for j in all_jobs}) == total


# --- 11. Crash mid-drain ------------------------------------------------------------------------


def test_fault_partway_through_materialization_commits_no_jobs_and_no_watermark(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(5):
        record(store, n)
    real_insert = JobRepository.insert_job
    calls = 0

    def flaky(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("injected crash on the third job")
        return real_insert(*args, **kwargs)

    monkeypatch.setattr(JobRepository, "insert_job", staticmethod(flaky))
    with pytest.raises(RuntimeError, match="injected crash"):
        store.jobs.materialize_jobs(ctx(), T0)
    assert calls == 3  # two jobs really were inserted before the crash
    assert store.jobs.list_jobs(ctx()) == ()
    assert store.jobs.watermark(ctx()) == 0

    monkeypatch.undo()
    created = store.jobs.materialize_jobs(ctx(), T0)
    assert len(created) == 5
    assert len(store.jobs.list_jobs(ctx())) == 5
    assert store.jobs.materialize_jobs(ctx(), T0) == ()  # exactly once
    assert len({j.source_event_id for j in store.jobs.list_jobs(ctx())}) == 5


def test_watermark_moves_in_the_same_transaction_as_the_jobs(store: Store) -> None:
    for n in range(3):
        record(store, n)
    assert store.jobs.watermark(ctx()) == 0
    store.jobs.materialize_jobs(ctx(), T0)
    with store.db.reader() as conn:
        top = conn.execute("SELECT MAX(seq) FROM source_events").fetchone()[0]
    assert store.jobs.watermark(ctx()) == top


# --- 12. Leases ---------------------------------------------------------------------------------


def test_oldest_due_job_is_leased_first_and_attempt_increments(store: Store) -> None:
    first = record(store, 1)
    second = record(store, 2)
    store.jobs.materialize_jobs(ctx(), T0)

    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    assert job.source_event_id == first.event_id
    assert job.state is JobState.LEASED
    assert job.lease_owner == "worker_1"
    assert job.lease_until == T0 + MINUTE
    assert job.attempt == 1

    nxt = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert nxt is not None
    assert nxt.source_event_id == second.event_id
    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None  # both leased, unexpired


def test_lease_next_can_be_limited_to_job_kinds(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    assert store.jobs.lease_next(ctx(), "w", T0, MINUTE, kinds=(JobKind.TRIAGE_WINDOW,)) is None
    leased = store.jobs.lease_next(ctx(), "w", T0, MINUTE, kinds=(JobKind.TRIAGE_SOURCE_EVENT,))
    assert leased is not None
    assert leased.kind is JobKind.TRIAGE_SOURCE_EVENT
    with pytest.raises(PaError) as caught:
        store.jobs.lease_next(ctx(), "w", T0, MINUTE, kinds=())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_job_scheduled_for_the_future_is_not_leased(store: Store) -> None:
    record(store, 1)
    later = T0 + timedelta(hours=1)
    (job,) = store.jobs.materialize_jobs(ctx(), later)
    assert job.run_at == later

    assert store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE) is None
    leased = store.jobs.lease_next(ctx(), "worker_1", later, MINUTE)
    assert leased is not None
    assert leased.job_id == job.job_id


def test_an_expired_lease_can_be_reclaimed_and_the_first_worker_loses(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    first = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert first is not None

    # Still held: another worker gets nothing.
    assert store.jobs.lease_next(ctx(), "worker_2", T0 + timedelta(seconds=30), MINUTE) is None

    expired_at = T0 + MINUTE  # lease_until is exclusive: at that instant the lease is over
    # Worker 1 cannot finish an expired lease even before anyone reclaims it...
    with pytest.raises(PaError) as late:
        store.jobs.complete(ctx(), first.job_id, "worker_1", JobState.SUCCEEDED, expired_at)
    assert late.value.category is ErrorCategory.STALE_REVISION

    second = store.jobs.lease_next(ctx(), "worker_2", expired_at, MINUTE)
    assert second is not None
    assert second.job_id == first.job_id
    assert second.lease_owner == "worker_2"
    assert second.attempt == 2

    # ...and after the reclaim, worker 1 still loses even if its clock thinks it is in time.
    with pytest.raises(PaError) as stale:
        store.jobs.complete(ctx(), first.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert stale.value.category is ErrorCategory.STALE_REVISION
    held = store.jobs.get_job(ctx(), first.job_id)
    assert held is not None
    assert held.state is JobState.LEASED
    assert held.lease_owner == "worker_2"

    done = store.jobs.complete(ctx(), first.job_id, "worker_2", JobState.SUCCEEDED, expired_at)
    assert done.state is JobState.SUCCEEDED
    assert done.lease_owner is None
    assert done.lease_until is None
    assert done.attempt == 2


def test_a_finished_job_cannot_be_completed_again(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.FAILED, T0)
    with pytest.raises(PaError) as err:
        store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert err.value.category is ErrorCategory.STALE_REVISION
    final = store.jobs.get_job(ctx(), job.job_id)
    assert final is not None
    assert final.state is JobState.FAILED


@pytest.mark.parametrize("outcome", [JobState.PENDING, JobState.LEASED, JobState.CANCELLED])
def test_complete_accepts_only_a_finishing_outcome(store: Store, outcome: JobState) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    with pytest.raises(PaError) as err:
        store.jobs.complete(ctx(), job.job_id, "worker_1", outcome, T0)
    assert err.value.category is ErrorCategory.INVALID_INPUT


def test_finishing_a_job_changes_nothing_outside_the_jobs_table(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None

    def snapshot() -> dict[str, list[tuple[Any, ...]]]:
        with store.db.reader() as conn:
            return {
                t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")]  # noqa: S608 - table names come from a fixed tuple in this test
                for t in (
                    "owners",
                    "connections",
                    "source_bodies",
                    "source_events",
                    "job_watermarks",
                )
            }

    before = snapshot()
    store.jobs.complete(ctx(), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert snapshot() == before


def test_another_owner_cannot_complete_my_lease(store: Store) -> None:
    record(store, 1)
    store.jobs.materialize_jobs(ctx(), T0)
    job = store.jobs.lease_next(ctx(), "worker_1", T0, MINUTE)
    assert job is not None
    with pytest.raises(PaError) as err:
        store.jobs.complete(ctx(OwnerId("owner_b")), job.job_id, "worker_1", JobState.SUCCEEDED, T0)
    assert err.value.category is ErrorCategory.STALE_REVISION
    held = store.jobs.get_job(ctx(), job.job_id)
    assert held is not None
    assert held.state is JobState.LEASED


@pytest.mark.parametrize(("worker", "lease_for"), [("", MINUTE), ("w", timedelta(0))])
def test_lease_arguments_are_validated(store: Store, worker: str, lease_for: timedelta) -> None:
    with pytest.raises(PaError) as err:
        store.jobs.lease_next(ctx(), worker, T0, lease_for)
    assert err.value.category is ErrorCategory.INVALID_INPUT


# --- AUDIT-REL R7: a job whose work kills the process is not leased for ever --------------------


def test_a_job_that_keeps_losing_its_lease_is_failed_at_the_cap_not_leased_again(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    from pa.db.jobs import MAX_LEASE_ATTEMPTS

    record(store, 1)
    (job,) = store.jobs.materialize_jobs(ctx(), T0)
    now = T0
    for attempt in range(1, MAX_LEASE_ATTEMPTS + 1):  # each lease expires unfinished (a crash)
        leased = store.jobs.lease_next(ctx(), "worker_1", now, MINUTE)
        assert leased is not None and leased.attempt == attempt
        now += MINUTE
    assert store.jobs.lease_next(ctx(), "worker_1", now, MINUTE) is None
    stored = store.jobs.get_job(ctx(), job.job_id)
    assert stored is not None
    assert (stored.state, stored.lease_owner, stored.attempt) == (
        JobState.FAILED,
        None,
        MAX_LEASE_ATTEMPTS,
    )
    assert "budget_exhausted" in caplog.text and "synthetic" not in caplog.text
