"""D2.7 acceptance: a restored, cloned or copied database cannot cause an external effect until
the owner releases it (plan 24.7, H-10). Real databases and the gateway fakes; every count of
provider-side effects comes from the in-memory calendar and owner channel."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.app import main
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.core.ids import ActionId
from pa.core.models import ActionState, JobKind, JobState, TrustedChannel
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.ops.recovery import (
    INSTANCE_FILE,
    HoldScope,
    RecoveryReason,
    RecoveryState,
)
from tests.integration.d6_support import (
    CONTROL_CONN,
    DUE,
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    DiesBeforeProvider,
    ProcessDied,
    World,
    action_state,
    approve,
    approved_move,
    build_world,
    count,
    ctx,
    notice_payload,
    propose_move,
    rows,
)

CLI = TrustedChannel.CLI


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def release_all(w: World) -> None:
    """Every owner reviews and releases every obligation and connection (the world has two
    owners in one database, and the instance leaves recovery only when nobody holds anything)."""
    now = w.clock.now()
    owner = ctx(channel=CLI)
    w.store.recovery.release(owner, HoldScope.OBLIGATION, w.obligation_id, now)
    w.store.recovery.release(owner, HoldScope.CONNECTION, SOURCE_CONN, now)
    w.store.recovery.release(owner, HoldScope.CONNECTION, CONTROL_CONN, now)
    w.store.recovery.release(ctx(OTHER, CLI), HoldScope.CONNECTION, OTHER_CONN, now)


def state_of(w: World) -> RecoveryState:
    return w.store.recovery.status(w.ctx).state


def ready_notice(w: World, key: str = "n:1") -> ActionId:
    payload = notice_payload(w, "Synthetic notice", pinned=True)
    proposed = w.actions.propose(w.ctx, payload, intent_key=key, now=w.clock.now())
    assert proposed.state is ActionState.READY
    return proposed.proposal.action_id


# --- 1. a fresh database ------------------------------------------------------------------


def test_a_fresh_database_creates_its_identity_file_and_starts_normal(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    with open_store(data / "pa.db") as store:
        status = store.recovery.status(ctx())
        assert (status.state, status.generation, status.holds_open) == (
            RecoveryState.NORMAL,
            0,
            0,
        )
    first = (data / INSTANCE_FILE).read_text(encoding="ascii")
    assert len(first.strip()) == 32

    with open_store(data / "pa.db") as again:  # reopening is not a restore
        status = again.recovery.status(ctx())
        assert (status.state, status.generation) == (RecoveryState.NORMAL, 0)
    assert (data / INSTANCE_FILE).read_text(encoding="ascii") == first


def test_two_databases_in_one_data_directory_share_the_identity(tmp_path: Path) -> None:
    with open_store(tmp_path / "a.db"):
        pass
    with open_store(tmp_path / "b.db") as second:  # new database: no recovery
        assert second.recovery.status(ctx()).state is RecoveryState.NORMAL
    with open_store(tmp_path / "a.db") as first:
        assert first.recovery.status(ctx()).state is RecoveryState.NORMAL


def test_a_database_from_before_migration_015_is_adopted_not_fenced(tmp_path: Path) -> None:
    with open_store(tmp_path / "pa.db") as store, store.writer.transaction() as conn:
        conn.execute("DELETE FROM instance_identity")
    (tmp_path / INSTANCE_FILE).unlink()

    with open_store(tmp_path / "pa.db") as store:
        assert store.recovery.status(ctx()).state is RecoveryState.NORMAL
    assert (tmp_path / INSTANCE_FILE).exists()


# --- 2. a copied database ---------------------------------------------------------------------


def copy_database(w: World, destination: Path) -> Path:
    destination.mkdir()
    w.store.writer.checkpoint()  # a copy of the main file alone must hold every commit
    target = destination / "pa.db"
    shutil.copy2(w.store.db.path, target)
    return target


def test_a_database_copied_to_a_new_directory_opens_in_recovery_before_any_job_is_leased(
    w: World, tmp_path: Path
) -> None:
    (pending,) = (j for j in w.store.jobs.list_jobs(w.ctx) if j.state is JobState.PENDING)
    copied = copy_database(w, tmp_path / "elsewhere")

    with open_store(copied) as store:
        status = store.recovery.status(w.ctx)
        assert status.state is RecoveryState.RECOVERY
        assert status.reason is RecoveryReason.UNVERIFIED_COPY
        assert status.generation == 1
        # The job queued before the copy is cancelled and nothing can lease it.
        job = store.jobs.get_job(w.ctx, pending.job_id)
        assert job is not None and job.state is JobState.CANCELLED
        assert store.jobs.lease_next(w.ctx, "worker", DUE + timedelta(days=1), timedelta(1)) is None
        assert {h.scope_id for h in store.recovery.open_holds(w.ctx)} == {
            w.obligation_id,
            SOURCE_CONN,
            "conn_owner_control",
        }

    # The copy was rebound to a fresh identity, so opening it again does not re-enter recovery.
    with open_store(copied) as store:
        assert store.recovery.status(w.ctx).generation == 1


def test_a_missing_or_different_instance_file_is_an_unverified_copy(
    w: World, tmp_path: Path
) -> None:
    copied = copy_database(w, tmp_path / "missing_file")
    # Same folder as the live database would hold the file; this one has none.
    with open_store(copied) as store:
        assert store.recovery.status(w.ctx).reason is RecoveryReason.UNVERIFIED_COPY

    other = copy_database(w, tmp_path / "different_file")
    (other.parent / INSTANCE_FILE).write_text("0" * 32 + "\n", encoding="ascii")
    with open_store(other) as store:
        assert store.recovery.status(w.ctx).state is RecoveryState.RECOVERY

    garbage = copy_database(w, tmp_path / "garbage_file")
    (garbage.parent / INSTANCE_FILE).write_text("not an id", encoding="ascii")
    with open_store(garbage) as store:
        assert store.recovery.status(w.ctx).state is RecoveryState.RECOVERY

    # The live instance was never fenced by any of this.
    assert state_of(w) is RecoveryState.NORMAL


def test_a_deleted_instance_file_fences_the_existing_database(w: World) -> None:
    path = w.store.db.path
    w.store.close()
    (path.parent / INSTANCE_FILE).unlink()

    with open_store(path) as store:
        assert store.recovery.status(w.ctx).reason is RecoveryReason.UNVERIFIED_COPY


# --- 3. snapshot taken before a send ----------------------------------------------------------


def test_a_restored_ready_action_has_its_approval_expired_and_is_held(w: World) -> None:
    action_id = approved_move(w)
    assert action_state(w.store, action_id) == "ready"

    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    assert action_state(w.store, action_id) == "ready"  # the state is not rewritten
    (held,) = rows(w.store, "SELECT * FROM recovery_action_holds")
    assert (held["prior_state"], held["approval_expired"], held["released_at"]) == (
        "ready",
        1,
        None,
    )
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0
    assert count(w.store, "dispatch_attempts") == 0


def test_a_fresh_approval_does_not_clear_the_hold(w: World) -> None:
    approved_move(w)
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    fresh = ready_notice(w)  # a new action, approved or not, on the held obligation
    proposed = propose_move(w, etag="etag-2", start=w.clock.now() + timedelta(days=40))
    assert proposed.state is ActionState.AWAITING_APPROVAL
    w.approvals.record(w.ctx, approve(w, proposed, message_id="pm_fresh"), w.clock.now())
    assert action_state(w.store, proposed.proposal.action_id) == "ready"  # truly approved

    with pytest.raises(PaError) as notice:
        w.outbox.dispatch(w.ctx, fresh, w.channel, w.clock.now())
    with pytest.raises(PaError) as move:
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert notice.value.category is move.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0 and w.channel.log == []


def test_an_action_still_awaiting_approval_expires_and_its_nonce_is_dead(w: World) -> None:
    proposed = propose_move(w)
    assert proposed.state is ActionState.AWAITING_APPROVAL

    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    assert action_state(w.store, proposed.proposal.action_id) == "expired"
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    status = w.store.recovery.status(w.ctx)
    assert status.approvals_expired == 1 and status.actions_held == 0


def test_a_restored_approval_stays_dead_after_the_holds_are_released(w: World) -> None:
    action_id = approved_move(w)
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    release_all(w)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert w.calendar.moves == 0
    assert action_state(w.store, action_id) == "expired"  # its effect reservation is released
    assert w.store.recovery.status(w.ctx).approvals_expired == 1


# --- 4. in-flight dispatch -------------------------------------------------------------------


def attempt_rows(w: World, action_id: ActionId) -> list[tuple[int, str | None, str | None]]:
    found = rows(
        w.store,
        "SELECT attempt, outcome, claimed_at FROM dispatch_attempts WHERE action_id = ?",
        action_id,
    )
    return [(r["attempt"], r["outcome"], r["claimed_at"]) for r in found]


def test_an_in_flight_dispatch_keeps_its_history_is_held_and_never_retries(w: World) -> None:
    action_id = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, DiesBeforeProvider(), w.clock.now())
    before = attempt_rows(w, action_id)
    assert before[0][:2] == (1, None)  # claimed, no outcome

    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    assert attempt_rows(w, action_id) == before  # the attempt row is unchanged
    assert action_state(w.store, action_id) == "dispatching"
    (held,) = rows(w.store, "SELECT * FROM recovery_action_holds")
    assert (held["prior_state"], held["open_attempt"], held["approval_expired"]) == (
        "dispatching",
        1,
        0,
    )
    for call in (w.outbox.dispatch, w.outbox.retry_known_not_sent):
        with pytest.raises(PaError) as caught:
            call(w.ctx, action_id, w.calendar, w.clock.now())
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0
    assert count(w.store, "dispatch_attempts") == 1  # no second attempt was claimed


# --- 5. release ----------------------------------------------------------------------------


def test_releasing_both_scopes_lets_a_newly_approved_action_dispatch_but_one_does_not(
    w: World,
) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    owner = ctx(channel=CLI)
    notice = ready_notice(w)

    w.store.recovery.release(owner, HoldScope.OBLIGATION, w.obligation_id, w.clock.now())
    with pytest.raises(PaError) as obligation_only:
        w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    assert obligation_only.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.channel.log == []

    result = w.store.recovery.release(owner, HoldScope.CONNECTION, SOURCE_CONN, w.clock.now())
    assert result.state is RecoveryState.RECOVERY  # the control connection is still held
    sent = w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    assert sent.outcome.value == "confirmed" and len(w.channel.log) == 1


def test_releasing_only_the_connection_does_not_lift_the_fence(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    notice = ready_notice(w)
    w.store.recovery.release(ctx(channel=CLI), HoldScope.CONNECTION, SOURCE_CONN, w.clock.now())

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.channel.log == []


def test_the_last_release_returns_the_instance_to_normal_and_releases_action_holds(
    w: World,
) -> None:
    action_id = ready_notice(w)
    w.store.recovery.enter(RecoveryReason.CLONE, w.clock.now())
    assert w.store.recovery.status(w.ctx).actions_held == 1
    release_all(w)

    assert state_of(w) is RecoveryState.NORMAL
    status = w.store.recovery.status(w.ctx)
    assert (status.state, status.reason, status.holds_open, status.actions_held) == (
        RecoveryState.NORMAL,
        None,
        0,
        0,
    )
    # The restored notice needed no approval, so it is sendable again after the review.
    assert w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now()).outcome.value == (
        "confirmed"
    )


def test_a_hold_cannot_be_released_twice_or_for_an_unknown_scope(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    owner = ctx(channel=CLI)
    w.store.recovery.release(owner, HoldScope.OBLIGATION, w.obligation_id, w.clock.now())

    with pytest.raises(PaError) as again:
        w.store.recovery.release(owner, HoldScope.OBLIGATION, w.obligation_id, w.clock.now())
    with pytest.raises(PaError) as unknown:
        w.store.recovery.release(owner, HoldScope.CONNECTION, "conn_nope", w.clock.now())
    assert again.value.category is unknown.value.category is ErrorCategory.INVALID_INPUT


# --- 6. unknown stays visible -----------------------------------------------------------------


def test_an_unknown_action_stays_unknown_and_undispatchable_after_release(w: World) -> None:
    action_id = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, DiesBeforeProvider(), w.clock.now())
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    assert w.outbox.recover_in_flight(w.ctx, w.clock.now()) == 1  # startup reconciliation
    assert action_state(w.store, action_id) == "unknown"

    release_all(w)

    for call in (w.outbox.dispatch, w.outbox.retry_known_not_sent):
        with pytest.raises(PaError) as caught:
            call(w.ctx, action_id, w.calendar, w.clock.now())
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, action_id) == "unknown"
    assert w.calendar.moves == 0
    (attempt,) = attempt_rows(w, action_id)
    assert attempt[1] == "unknown"


# --- 7. notices paused -------------------------------------------------------------------------


def add_due_reminder(w: World, key: str) -> str:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, attempt,"
            " obligation_id, obligation_revision, created_at)"
            " VALUES (?, ?, 'obligation_reminder', ?, ?, 'pending', 0, ?, 1, ?)",
            (
                f"job_{key}",
                OWNER,
                key,
                "2026-10-25T07:00:00.000000Z",
                w.obligation_id,
                "2026-10-24T17:05:00.000000Z",
            ),
        )
    return f"job_{key}"


def deliver(w: World) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")


def test_a_due_reminder_is_skipped_and_recorded_in_recovery_then_delivered_after_release(
    w: World,
) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    job_id = add_due_reminder(w, "after_restore")

    report = deliver(w)
    again = deliver(w)  # a second pass records nothing new

    assert report == again == ReminderReport(skipped_recovery=1)
    assert w.channel.log == []
    (skipped,) = rows(w.store, "SELECT * FROM recovery_skipped_notices")
    assert (skipped["job_id"], skipped["recovery_generation"]) == (job_id, 1)
    job = next(j for j in w.store.jobs.list_jobs(w.ctx) if j.job_id == job_id)
    assert job.state is JobState.PENDING and job.attempt == 0  # never leased
    assert w.store.recovery.status(w.ctx).notices_skipped == 1

    release_all(w)
    assert deliver(w) == ReminderReport(delivered=1)
    assert len(w.channel.log) == 1


def test_jobs_cancelled_by_recovery_include_the_reminder_that_existed_before(w: World) -> None:
    reminder = next(
        j for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER
    )
    w.store.recovery.enter(RecoveryReason.IMPORT, w.clock.now())

    cancelled = next(j for j in w.store.jobs.list_jobs(w.ctx) if j.job_id == reminder.job_id)
    assert cancelled.state is JobState.CANCELLED
    assert deliver(w) == ReminderReport()  # nothing due: nothing skipped, nothing sent
    assert w.channel.log == []


# --- 8. release authority ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "channel", [TrustedChannel.OWNER_CHAT, TrustedChannel.FIXTURE, TrustedChannel.WORKER]
)
def test_only_the_cli_can_release(w: World, channel: TrustedChannel) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    with pytest.raises(PaError) as caught:
        w.store.recovery.release(
            ctx(channel=channel), HoldScope.OBLIGATION, w.obligation_id, w.clock.now()
        )

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.store.recovery.status(w.ctx).holds_open == 3


def test_another_owner_cannot_release_this_owners_hold(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    with pytest.raises(PaError) as caught:
        w.store.recovery.release(
            ctx(OTHER, CLI), HoldScope.OBLIGATION, w.obligation_id, w.clock.now()
        )

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.store.recovery.status(w.ctx).holds_open == 3


# --- 9. entering twice -----------------------------------------------------------------------


def test_entering_twice_bumps_the_generation_without_duplicating_holds(w: World) -> None:
    first = w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    second = w.store.recovery.enter(RecoveryReason.CLONE, w.clock.now())

    assert (first, second) == (1, 2)
    per_scope = rows(
        w.store,
        "SELECT scope, scope_id, recovery_generation, COUNT(*) AS n FROM recovery_holds"
        " GROUP BY scope, scope_id, recovery_generation",
    )
    assert (
        len(per_scope) == 8
    )  # four scopes, two generations and {r["n"] for r in per_scope} == {1}
    assert {r["recovery_generation"] for r in per_scope} == {1, 2}
    status = w.store.recovery.status(w.ctx)
    assert (status.generation, status.reason) == (2, RecoveryReason.CLONE)

    # Releasing a scope releases its holds of every generation.
    result = w.store.recovery.release(
        ctx(channel=CLI), HoldScope.OBLIGATION, w.obligation_id, w.clock.now()
    )
    assert result.released == 2


def test_entry_is_atomic_when_it_fails_midway(w: World) -> None:
    approved_move(w)
    # Break the last statement of `enter` (the connection holds) and see nothing was kept.
    with w.store.writer.transaction() as conn:
        conn.execute("ALTER TABLE recovery_holds RENAME TO recovery_holds_gone")
    with pytest.raises(sqlite3.OperationalError):
        w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    with w.store.writer.transaction() as conn:
        conn.execute("ALTER TABLE recovery_holds_gone RENAME TO recovery_holds")

    status = w.store.recovery.status(w.ctx)
    assert status.state is RecoveryState.NORMAL and status.generation == 0
    assert count(w.store, "recovery_action_holds") == 0
    assert count(w.store, "jobs", "state = 'cancelled'") == 0


# --- the CLI ---------------------------------------------------------------------------------


def test_the_cli_shows_status_and_releases_one_scope(
    w: World, capsys: pytest.CaptureFixture[str]
) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    w.store.close()
    db = str(w.store.db.path)

    assert main(["recovery", "status", "--db", db, "--owner", OWNER]) == 0
    shown = capsys.readouterr().out
    assert "state recovery reason restore generation 1" in shown
    assert f"hold obligation {w.obligation_id}" in shown

    assert main(["recovery", "release", "--db", db, "--owner", OWNER, "obligation", "nope"]) == 1
    assert "invalid_input" in capsys.readouterr().out
    assert (
        main(["recovery", "release", "--db", db, "--owner", OTHER, "connection", SOURCE_CONN]) == 1
    )
    assert "permission_denied" in capsys.readouterr().out
    assert (
        main(["recovery", "release", "--db", db, "--owner", OWNER, "connection", SOURCE_CONN]) == 0
    )
    assert "released 1 hold(s); instance is recovery" in capsys.readouterr().out
    with open_store(w.store.db.path) as store:
        assert store.recovery.status(w.ctx).holds_open == 2
