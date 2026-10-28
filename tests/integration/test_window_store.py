"""D3.2/D4.1 acceptance 6 and 11: window persistence, membership, the one-open-window rule and
the close-plus-job transaction. Event jobs are processed without any model call."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash, stable_key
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
    WindowCloseReason,
    WindowLimits,
    WindowState,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository

OWNER = OwnerId("owner_a")
OTHER = OwnerId("owner_b")
CONN = ConnectionId("conn_chat")
T0 = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)
LIMITS = WindowLimits()
SECOND = timedelta(seconds=1)


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db")
    for owner in (OWNER, OTHER):
        opened.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=CONN if owner == OWNER else ConnectionId("conn_other"),
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    yield opened
    opened.close()


@pytest.fixture
def windows(store: Store) -> WindowRepository:
    return WindowRepository(store.db)


def record(
    store: Store,
    n: int,
    at: datetime,
    *,
    chat: str = "chat_family",
    text: str | None = None,
    owner: OwnerId = OWNER,
) -> SourceEvent:
    body = text if text is not None else f"synthetic message {n}"
    event = SourceEvent(
        event_id=EventId(f"evt_{owner}_{n}"),
        owner_id=owner,
        connection_id=CONN if owner == OWNER else ConnectionId("conn_other"),
        connection_generation=1,
        provider_id=f"msg_{n}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id=chat,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=at,
            zone="Europe/Brussels",
        ),
        observed_at=at,
        content_hash=content_hash(body),
    )
    assert store.events.record_source_event(ctx(owner), event, body) is True
    return event


def rows(store: Store, sql: str, *args: Any) -> list[sqlite3.Row]:
    with store.db.reader() as conn:
        return conn.execute(sql, args).fetchall()


def window_jobs(store: Store) -> tuple[Any, ...]:
    return tuple(j for j in store.jobs.list_jobs(ctx()) if j.kind is JobKind.TRIAGE_WINDOW)


# --- Admitting and closing ---------------------------------------------------------------------


def test_the_first_admission_opens_a_stored_window(store: Store, windows: WindowRepository) -> None:
    ev = record(store, 1, T0)
    result = windows.admit_event(ctx(), ev.event_id, LIMITS)
    assert result.admitted is True
    assert result.closed == ()
    assert result.window.state is WindowState.OPEN
    stored = windows.get_window(ctx(), result.window.window_id)
    assert stored == result.window
    assert stored is not None
    assert stored.event_ids == (ev.event_id,)
    assert windows.open_window(ctx(), CONN, "chat_family") == stored


def test_two_messages_then_a_quiet_minute_close_one_window_in_order_with_one_job(
    store: Store, windows: WindowRepository
) -> None:
    first = record(store, 1, T0)
    second = record(store, 2, T0 + timedelta(seconds=30))
    windows.admit_event(ctx(), first.event_id, LIMITS)
    windows.admit_event(ctx(), second.event_id, LIMITS)

    assert windows.close_due_windows(ctx(), T0 + timedelta(seconds=89), LIMITS) == ()
    assert window_jobs(store) == ()

    now = T0 + timedelta(seconds=90)
    (closed,) = windows.close_due_windows(ctx(), now, LIMITS)
    assert closed.state is WindowState.CLOSED
    assert closed.close_reason is WindowCloseReason.QUIET
    assert closed.event_ids == (first.event_id, second.event_id)
    assert closed.closed_at == T0 + timedelta(seconds=90)  # the policy's deadline

    (job,) = window_jobs(store)
    assert job.kind is JobKind.TRIAGE_WINDOW
    assert job.state is JobState.PENDING
    assert job.source_event_id == second.event_id  # the window's last event
    assert job.connection_id == CONN
    assert job.connection_generation == 1
    assert job.dedupe_key == stable_key(JobKind.TRIAGE_WINDOW, OWNER, closed.window_id)
    assert job.run_at == closed.closed_at


def test_closing_twice_makes_one_window_one_job(store: Store, windows: WindowRepository) -> None:
    windows.admit_event(ctx(), record(store, 1, T0).event_id, LIMITS)
    later = T0 + timedelta(minutes=2)
    assert len(windows.close_due_windows(ctx(), later, LIMITS)) == 1
    assert windows.close_due_windows(ctx(), later, LIMITS) == ()
    assert len(window_jobs(store)) == 1
    assert windows.open_window(ctx(), CONN, "chat_family") is None


def test_membership_positions_follow_arrival_order(store: Store, windows: WindowRepository) -> None:
    ids = [record(store, n, T0 + n * SECOND).event_id for n in range(4)]
    for event_id in ids:
        windows.admit_event(ctx(), event_id, LIMITS)
    members = rows(store, "SELECT position, event_id FROM window_events ORDER BY position")
    assert [(r["position"], r["event_id"]) for r in members] == list(enumerate(ids))


def test_the_twenty_first_quick_message_opens_a_second_window(
    store: Store, windows: WindowRepository
) -> None:
    ids = [record(store, n, T0 + n * SECOND).event_id for n in range(21)]
    results = [windows.admit_event(ctx(), event_id, LIMITS) for event_id in ids]
    assert results[19].closed[0].close_reason is WindowCloseReason.MAX_MESSAGES
    assert results[19].closed[0].event_ids == tuple(ids[:20])
    assert results[20].window.event_ids == (ids[20],)
    assert results[20].window.state is WindowState.OPEN
    (job,) = window_jobs(store)
    assert job.source_event_id == ids[19]
    assert len(windows.list_windows(ctx())) == 2


def test_a_large_message_closes_its_window_as_max_bytes_with_a_job(
    store: Store, windows: WindowRepository
) -> None:
    big = record(store, 1, T0, text="x" * (17 * 1024))
    result = windows.admit_event(ctx(), big.event_id, LIMITS)
    assert result.window.close_reason is WindowCloseReason.MAX_BYTES
    assert result.window.total_bytes == 17 * 1024
    assert len(window_jobs(store)) == 1


def test_a_slow_trickle_closes_at_five_minutes_on_the_tick(
    store: Store, windows: WindowRepository
) -> None:
    ids = [record(store, n, T0 + 29 * n * SECOND).event_id for n in range(11)]  # 0 .. 290 s
    for event_id in ids:
        windows.admit_event(ctx(), event_id, LIMITS)
    assert windows.close_due_windows(ctx(), T0 + timedelta(seconds=299), LIMITS) == ()
    (closed,) = windows.close_due_windows(ctx(), T0 + timedelta(seconds=300), LIMITS)
    assert closed.close_reason is WindowCloseReason.MAX_AGE
    assert closed.event_ids == tuple(ids)
    assert closed.closed_at == T0 + timedelta(minutes=5)
    assert len(window_jobs(store)) == 1


def test_a_message_after_a_quiet_minute_closes_the_earlier_window_even_without_a_tick(
    store: Store, windows: WindowRepository
) -> None:
    first = record(store, 1, T0)
    later = record(store, 2, T0 + timedelta(minutes=3))
    windows.admit_event(ctx(), first.event_id, LIMITS)
    result = windows.admit_event(ctx(), later.event_id, LIMITS)

    (old,) = result.closed
    assert old.event_ids == (first.event_id,)
    assert old.close_reason is WindowCloseReason.QUIET
    assert old.closed_at == T0 + timedelta(minutes=1)  # its own deadline, not the arrival time
    assert result.window.event_ids == (later.event_id,)
    assert result.window.state is WindowState.OPEN
    (job,) = window_jobs(store)
    assert job.source_event_id == first.event_id


def test_a_message_after_five_minutes_closes_the_window_by_age_without_a_tick(
    store: Store, windows: WindowRepository
) -> None:
    ids = [record(store, n, T0 + 50 * n * SECOND).event_id for n in range(7)]  # 0 .. 300 s
    results = [windows.admit_event(ctx(), event_id, LIMITS) for event_id in ids]
    (old,) = results[-1].closed
    assert old.close_reason is WindowCloseReason.MAX_AGE
    assert old.event_ids == tuple(ids[:-1])
    assert results[-1].window.event_ids == (ids[-1],)


def test_a_tick_between_two_messages_splits_them_into_two_windows(
    store: Store, windows: WindowRepository
) -> None:
    first = record(store, 1, T0)
    later = record(store, 2, T0 + timedelta(minutes=2))
    windows.admit_event(ctx(), first.event_id, LIMITS)
    (old,) = windows.close_due_windows(ctx(), T0 + timedelta(minutes=1), LIMITS)
    result = windows.admit_event(ctx(), later.event_id, LIMITS)
    assert old.event_ids == (first.event_id,)
    assert old.close_reason is WindowCloseReason.QUIET
    assert result.window.event_ids == (later.event_id,)
    assert result.window.window_id != old.window_id
    assert len(window_jobs(store)) == 1


def test_each_chat_has_its_own_window(store: Store, windows: WindowRepository) -> None:
    a = windows.admit_event(ctx(), record(store, 1, T0, chat="chat_a").event_id, LIMITS)
    b = windows.admit_event(ctx(), record(store, 2, T0, chat="chat_b").event_id, LIMITS)
    assert a.window.window_id != b.window.window_id
    assert len(windows.list_windows(ctx(), WindowState.OPEN)) == 2


# --- 11. Persistence rules ---------------------------------------------------------------------


def test_admitting_the_same_event_twice_leaves_one_membership_row(
    store: Store, windows: WindowRepository
) -> None:
    ev = record(store, 1, T0)
    first = windows.admit_event(ctx(), ev.event_id, LIMITS)
    again = windows.admit_event(ctx(), ev.event_id, LIMITS)
    assert first.admitted is True
    assert again.admitted is False
    assert again.window == first.window
    assert rows(store, "SELECT COUNT(*) AS n FROM window_events")[0]["n"] == 1
    assert again.window.total_bytes == first.window.total_bytes  # bytes are not counted twice


def test_an_event_in_a_closed_window_is_not_admitted_again(
    store: Store, windows: WindowRepository
) -> None:
    ev = record(store, 1, T0, text="x" * (17 * 1024))
    first = windows.admit_event(ctx(), ev.event_id, LIMITS)
    again = windows.admit_event(ctx(), ev.event_id, LIMITS)
    assert again.admitted is False
    assert again.window.window_id == first.window.window_id
    assert again.closed == ()
    assert len(window_jobs(store)) == 1
    assert len(windows.list_windows(ctx())) == 1


def test_two_open_windows_for_one_chat_are_impossible(store: Store) -> None:
    insert = (
        "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
        " state, opened_at, last_event_at, total_bytes) VALUES (?, ?, ?, 'chat_family', 'open',"
        " '2026-10-24T17:02:00.000000Z', '2026-10-24T17:02:00.000000Z', 0)"
    )
    with store.writer.transaction() as conn:
        conn.execute(insert, ("win_1", OWNER, CONN))
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(insert, ("win_2", OWNER, CONN))


def _insert_then_raise(real: Any) -> Any:
    def wrapper(conn: sqlite3.Connection, job: Any) -> bool:
        real(conn, job)  # the job row exists inside the transaction...
        raise RuntimeError("boom after the job insert")  # ...and the transaction must undo it

    return staticmethod(wrapper)


def test_a_failure_while_closing_on_admission_rolls_back_the_close_the_job_and_the_event(
    store: Store, windows: WindowRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = WindowLimits(max_messages=2)
    first = record(store, 1, T0)
    second = record(store, 2, T0 + SECOND)
    windows.admit_event(ctx(), first.event_id, limits)
    monkeypatch.setattr(JobRepository, "insert_job", _insert_then_raise(JobRepository.insert_job))

    with pytest.raises(RuntimeError, match="boom"):
        windows.admit_event(ctx(), second.event_id, limits)

    monkeypatch.undo()
    assert window_jobs(store) == ()
    (still_open,) = windows.list_windows(ctx())
    assert still_open.state is WindowState.OPEN
    assert still_open.event_ids == (first.event_id,)
    assert rows(store, "SELECT COUNT(*) AS n FROM window_events")[0]["n"] == 1
    # A retry now succeeds from the clean state.
    retry = windows.admit_event(ctx(), second.event_id, limits)
    assert retry.window.close_reason is WindowCloseReason.MAX_MESSAGES
    assert len(window_jobs(store)) == 1


def test_a_failure_while_closing_a_due_window_rolls_back_both_the_close_and_the_job(
    store: Store, windows: WindowRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.admit_event(ctx(), record(store, 1, T0).event_id, LIMITS)
    monkeypatch.setattr(JobRepository, "insert_job", _insert_then_raise(JobRepository.insert_job))

    with pytest.raises(RuntimeError, match="boom"):
        windows.close_due_windows(ctx(), T0 + timedelta(minutes=2), LIMITS)

    monkeypatch.undo()
    assert window_jobs(store) == ()
    (still_open,) = windows.list_windows(ctx())
    assert still_open.state is WindowState.OPEN
    assert still_open.close_reason is None
    assert len(windows.close_due_windows(ctx(), T0 + timedelta(minutes=2), LIMITS)) == 1
    assert len(window_jobs(store)) == 1


def test_a_failure_while_opening_a_window_leaves_no_window_behind(
    store: Store, windows: WindowRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = record(store, 1, T0, text="x" * (17 * 1024))
    monkeypatch.setattr(JobRepository, "insert_job", _insert_then_raise(JobRepository.insert_job))
    with pytest.raises(RuntimeError, match="boom"):
        windows.admit_event(ctx(), big.event_id, LIMITS)
    monkeypatch.undo()
    assert windows.list_windows(ctx()) == ()
    assert rows(store, "SELECT COUNT(*) AS n FROM window_events")[0]["n"] == 0


# --- Owner scope and bad input -----------------------------------------------------------------


def test_another_owners_event_and_windows_are_invisible(
    store: Store, windows: WindowRepository
) -> None:
    mine = record(store, 1, T0)
    theirs = record(store, 1, T0, owner=OTHER)
    windows.admit_event(ctx(), mine.event_id, LIMITS)
    assert windows.list_windows(ctx(OTHER)) == ()
    with pytest.raises(PaError) as caught:
        windows.admit_event(ctx(), theirs.event_id, LIMITS)  # my context, their event
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    windows.admit_event(ctx(OTHER), theirs.event_id, LIMITS)
    assert len(windows.list_windows(ctx())) == 1
    assert len(windows.list_windows(ctx(OTHER))) == 1


def test_an_unknown_event_is_invalid_input(windows: WindowRepository) -> None:
    with pytest.raises(PaError) as caught:
        windows.admit_event(ctx(), EventId("evt_missing"), LIMITS)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_close_due_windows_only_touches_the_contexts_owner(
    store: Store, windows: WindowRepository
) -> None:
    windows.admit_event(ctx(), record(store, 1, T0).event_id, LIMITS)
    windows.admit_event(ctx(OTHER), record(store, 1, T0, owner=OTHER).event_id, LIMITS)
    later = T0 + timedelta(minutes=2)
    assert len(windows.close_due_windows(ctx(), later, LIMITS)) == 1
    assert len(windows.list_windows(ctx(OTHER), WindowState.OPEN)) == 1


# --- Processing event jobs (no model) ----------------------------------------------------------


def drain(store: Store, windows: WindowRepository, now: datetime) -> int:
    return len(windows.process_event_jobs(ctx(), store.jobs, "worker_1", now, timedelta(minutes=1)))


def test_leasing_an_event_job_admits_the_event_and_completes_the_job(
    store: Store, windows: WindowRepository
) -> None:
    first = record(store, 1, T0)
    second = record(store, 2, T0 + 30 * SECOND)
    now = T0 + timedelta(minutes=4)
    store.jobs.materialize_jobs(ctx(), now)

    assert drain(store, windows, now) == 2
    (window,) = windows.list_windows(ctx())
    assert window.event_ids == (first.event_id, second.event_id)
    jobs = store.jobs.list_jobs(ctx())
    assert [j.state for j in jobs] == [JobState.SUCCEEDED, JobState.SUCCEEDED]
    assert drain(store, windows, now) == 0  # nothing left


def test_processing_the_same_event_again_does_not_admit_it_twice(
    store: Store, windows: WindowRepository
) -> None:
    ev = record(store, 1, T0)
    windows.admit_event(ctx(), ev.event_id, LIMITS)  # e.g. admitted just before a crash
    store.jobs.materialize_jobs(ctx(), T0)
    assert drain(store, windows, T0) == 1
    assert rows(store, "SELECT COUNT(*) AS n FROM window_events")[0]["n"] == 1
    assert store.jobs.list_jobs(ctx())[0].state is JobState.SUCCEEDED


def test_draining_leaves_a_pending_window_job_alone(
    store: Store, windows: WindowRepository
) -> None:
    windows.admit_event(ctx(), record(store, 1, T0).event_id, LIMITS)
    windows.close_due_windows(ctx(), T0 + timedelta(minutes=2), LIMITS)
    (before,) = window_jobs(store)
    assert drain(store, windows, T0 + timedelta(minutes=3)) == 0
    (after,) = window_jobs(store)
    assert after == before  # still pending, attempt 0: triage owns it, not intake
    assert after.state is JobState.PENDING
    assert after.attempt == 0


def test_intake_never_leases_an_older_window_job_while_event_jobs_are_due(
    store: Store, windows: WindowRepository
) -> None:
    windows.admit_event(ctx(), record(store, 1, T0).event_id, LIMITS)
    windows.close_due_windows(ctx(), T0 + timedelta(minutes=2), LIMITS)
    (before,) = window_jobs(store)
    record(store, 2, T0 + timedelta(minutes=3))
    store.jobs.materialize_jobs(ctx(), T0 + timedelta(minutes=3))
    # The window job's run_at (its close deadline) is older than the new event job's.
    assert drain(store, windows, T0 + timedelta(minutes=3)) == 2  # both event jobs, no window job
    (after,) = window_jobs(store)
    assert (after.state, after.attempt, after.lease_owner) == (JobState.PENDING, 0, None)
    assert after == before


def test_an_event_job_for_a_paused_connection_is_never_processed(
    store: Store, windows: WindowRepository
) -> None:
    record(store, 1, T0)
    store.jobs.materialize_jobs(ctx(), T0)
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.PAUSED, T0)
    assert drain(store, windows, T0) == 0
    assert windows.list_windows(ctx()) == ()


# --- D4.14a: admission keeps every window triageable; triage's window lookups are not scans -------


def test_admission_closes_a_window_before_an_event_that_would_outgrow_one_triage_prompt(
    store: Store, windows: WindowRepository
) -> None:
    from pa.ingest.triage_fit import window_fits_triage

    admissions = [
        windows.admit_event(
            ctx(), record(store, n, T0 + n * SECOND, text=f"{n:02d} " + "a" * 137).event_id
        )
        for n in range(40)
    ]
    closing = [a for a in admissions if a.closed]
    assert closing, "forty 140-byte messages cannot share one window"
    for admission in closing:
        (closed,) = admission.closed
        assert closed.close_reason is WindowCloseReason.MAX_BYTES
        assert closed.event_ids[-1] not in admission.window.event_ids
        assert closed.closed_at == closed.last_event_at
        bodies = [store.events.get_body(ctx(), e) or "" for e in closed.event_ids]
        assert window_fits_triage(bodies)
    closed_windows = windows.list_windows(ctx(), WindowState.CLOSED)
    still_open = admissions[-1].window
    assert sum(len(w.event_ids) for w in closed_windows) + len(still_open.event_ids) == 40
    assert len(store.jobs.list_jobs(ctx(), JobState.PENDING)) == len(closed_windows)  # one each


def test_small_messages_still_share_a_window(store: Store, windows: WindowRepository) -> None:
    admissions = [
        windows.admit_event(ctx(), record(store, n, T0 + n * SECOND).event_id) for n in range(5)
    ]
    assert all(a.closed == () for a in admissions)
    assert len(admissions[-1].window.event_ids) == 5


def test_a_close_for_size_rolls_back_with_its_job_when_the_job_cannot_be_written(
    store: Store, windows: WindowRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(12):
        windows.admit_event(ctx(), record(store, n, T0 + n * SECOND, text="a" * 200).event_id)
    before = windows.list_windows(ctx())

    def refuse(conn: sqlite3.Connection, window: Any) -> None:
        raise PaError(ErrorCategory.INVALID_INPUT, "synthetic failure")

    monkeypatch.setattr("pa.db.windows._create_triage_job", refuse)
    event = record(store, 99, T0 + 99 * SECOND, text="a" * 600)
    with pytest.raises(PaError):
        windows.admit_event(ctx(), event.event_id)
    assert windows.list_windows(ctx()) == before  # the earlier window is still open, event unheld


def _bulk_closed_windows(path: Path, count: int, chats: int) -> None:
    """Thousands of closed windows written straight to the table, as a long-lived database holds
    them. Foreign keys are off only for this bulk write; the event rows are not needed here."""
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("PRAGMA foreign_keys = OFF")
    raw.execute("BEGIN")
    for i in range(count):
        opened = T0 + timedelta(seconds=10 * i)
        stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # noqa: E731 - local formatter
        window_id = f"win_bulk_{i}"
        raw.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 20, ?, 'quiet')",
            (
                window_id,
                OWNER,
                CONN,
                f"chat_bulk_{i % chats}",
                stamp(opened),
                stamp(opened + SECOND),
                stamp(opened + 2 * SECOND),
            ),
        )
        for position in range(2):
            raw.execute(
                "INSERT INTO window_events (window_id, owner_id, position, event_id)"
                " VALUES (?, ?, ?, ?)",
                (window_id, OWNER, position, f"evt_bulk_{i}_{position}"),
            )
    raw.execute("COMMIT")
    raw.close()


def test_triage_window_lookups_match_the_full_listing_and_do_not_scan_every_window(
    tmp_path: Path,
) -> None:
    import time

    path = tmp_path / "many.db"
    with open_store(path) as many:
        many.connections.register_connection(
            ctx(),
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    _bulk_closed_windows(path, 10_000, chats=50)

    with open_store(path) as many:
        repo = WindowRepository(many.db)
        everything = repo.list_windows(ctx(), WindowState.CLOSED)
        assert len(everything) == 10_000
        samples = everything[::499]

        def old_previous(window: Any) -> Any:
            found = [
                w
                for w in everything
                if w.connection_id == window.connection_id
                and w.resource_id == window.resource_id
                and w.opened_at < window.opened_at
            ]
            return found[-1] if found else None

        started = time.perf_counter()
        found = [
            (
                repo.closed_window_ending_with(ctx(), window.event_ids[-1]),
                repo.previous_closed_window(ctx(), window),
            )
            for window in samples
        ]
        elapsed = time.perf_counter() - started
        for window, (ending, previous) in zip(samples, found, strict=True):
            assert ending == window
            assert previous == old_previous(window)
        # The old path listed all 10,000 windows, about half a second each time and two or three
        # times per job: over 20 s for these 21 jobs. Now it is one filtered read per lookup
        # (about 10 ms here); the bound is generous for a loaded runner and still 10 times lower.
        assert len(samples) == 21 and elapsed < 2.0, elapsed

        # The first window of a chat has no lead-in; only a last event names a job's window.
        assert repo.previous_closed_window(ctx(), everything[0]) is None
        assert repo.closed_window_ending_with(ctx(), everything[0].event_ids[0]) is None
        assert repo.closed_window_ending_with(ctx(OTHER), everything[0].event_ids[-1]) is None


def test_windows_split_from_one_instant_each_see_the_window_before_as_their_lead_in(
    store: Store, windows: WindowRepository
) -> None:
    """A virtual clock gives a whole burst one `observed_at`; the split windows share `opened_at`
    and only the arrival order (rowid) tells which came first."""
    for n in range(30):
        windows.admit_event(ctx(), record(store, n, T0, text=f"{n:02d} " + "a" * 137).event_id)
    windows.close_due_windows(ctx(), T0 + timedelta(minutes=10))
    closed = windows.list_windows(ctx(), WindowState.CLOSED)
    assert len(closed) >= 3 and len({w.opened_at for w in closed}) == 1
    assert windows.previous_closed_window(ctx(), closed[0]) is None
    for before, after in pairwise(closed):
        assert windows.previous_closed_window(ctx(), after) == before
