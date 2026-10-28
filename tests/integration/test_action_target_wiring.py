"""D6.6 wiring: the real proposers pass the connection their action acts on.

`ActionService.propose` takes `target_connection_id`; these tests drive the existing proposers
(reminder delivery, owner replies, the G1 and G2 fixture replays) and check the stored target,
so a paused or revoked connection really stops what they would have sent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from pa import app
from pa.channel import notifications
from pa.channel.inbound import LoopOutcome
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.core.models import ConnectionState, Job, JobKind, JobState
from pa.ops.g_fixture import CALENDAR_CONNECTION, OWNER_CONNECTION
from tests.integration.d6_support import CONTROL_CONN, ProcessDied, World, build_world, count, rows
from tests.integration.test_gate_replays import _forbid_real_model  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_owner_channel_loop import make_loop, msg


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def deliver(w: World) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")


def test_a_reminder_carries_the_control_channel_connection_and_its_generation(w: World) -> None:
    assert deliver(w) == ReminderReport(delivered=1)

    (action,) = rows(w.store, "SELECT * FROM actions")
    assert action["capability"] == "notify_owner" and action["state"] == "confirmed"
    assert (action["target_connection_id"], action["target_connection_generation"]) == (
        CONTROL_CONN,
        1,
    )


def pause(w: World) -> None:
    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.PAUSED, w.clock.now()
    )


def resume(w: World) -> None:
    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.ACTIVE, w.clock.now()
    )


def reminder_job(w: World) -> Job:
    (job,) = (j for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER)
    return job


def test_a_reminder_is_deferred_not_failed_while_the_control_connection_is_paused(
    w: World,
) -> None:
    pause(w)

    assert deliver(w) == ReminderReport(deferred=1)

    assert count(w.store, "actions") == 0 and w.channel.log == []  # nothing was proposed
    job = reminder_job(w)
    assert job.state is JobState.LEASED  # not finished: it is looked at again, not consumed
    # The same pass interval governs the re-check: a pass inside the lease does nothing, so a
    # long pause is one look every lease period and never a busy loop.
    assert deliver(w) == ReminderReport()
    assert reminder_job(w).attempt == job.attempt


def test_a_deferred_reminder_is_sent_once_after_the_connection_resumes(w: World) -> None:
    pause(w)
    assert deliver(w) == ReminderReport(deferred=1)
    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(deferred=1)  # still paused: deferred again, still due
    assert reminder_job(w).state is JobState.LEASED

    resume(w)
    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(delivered=1)

    assert len(w.channel.log) == 1
    (action,) = rows(w.store, "SELECT * FROM actions")
    assert action["state"] == "confirmed"
    assert action["target_connection_generation"] == 3  # the generation after pause and resume
    assert reminder_job(w).state is JobState.SUCCEEDED
    assert deliver(w) == ReminderReport()  # and not again
    assert len(w.channel.log) == 1 and count(w.store, "sent_messages") == 1


def test_a_reminder_stored_then_cancelled_by_a_pause_is_proposed_again_as_a_new_action(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def process_dies_before_the_claim(*args: object, **kwargs: object) -> None:
        raise ProcessDied

    # The reminder is stored `ready`, and the worker dies before it is dispatched.
    monkeypatch.setattr(notifications.Outbox, "dispatch", process_dies_before_the_claim)
    with pytest.raises(ProcessDied):
        deliver(w)
    (action,) = rows(w.store, "SELECT state, target_connection_id FROM actions")
    assert (action["state"], action["target_connection_id"]) == ("ready", CONTROL_CONN)
    monkeypatch.undo()

    pause(w)

    (cancelled,) = rows(w.store, "SELECT state, cancel_reason FROM actions")
    assert tuple(cancelled) == ("cancelled", "connection_unavailable")
    w.clock.advance(timedelta(minutes=6))  # the dead worker's lease runs out
    assert deliver(w) == ReminderReport(deferred=1)
    assert count(w.store, "actions") == 1 and w.channel.log == []

    resume(w)
    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(delivered=1)

    states = [r["state"] for r in rows(w.store, "SELECT state FROM actions ORDER BY rowid")]
    assert states == ["cancelled", "confirmed"]  # one new action, the old one stays cancelled
    assert len(w.channel.log) == 1 and count(w.store, "sent_messages") == 1
    assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1


def test_a_generation_mismatch_found_at_claim_time_cancels_and_the_next_pass_sends_a_new_one(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection changed in a way the cancelling trigger did not see (the guard in the
    dispatch claim): the stale action is closed, the reminder is deferred, and the next pass
    proposes a new action for the new generation and sends it once."""

    def process_dies_before_the_claim(*args: object, **kwargs: object) -> None:
        raise ProcessDied

    monkeypatch.setattr(notifications.Outbox, "dispatch", process_dies_before_the_claim)
    with pytest.raises(ProcessDied):
        deliver(w)
    monkeypatch.undo()
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER cancel_actions_on_connection_change")
        conn.execute(
            "UPDATE connections SET generation = generation + 1 WHERE connection_id = ?",
            (CONTROL_CONN,),
        )  # still active, another generation
    w.clock.advance(timedelta(minutes=6))

    assert deliver(w) == ReminderReport(deferred=1)

    assert w.channel.log == [] and count(w.store, "dispatch_attempts") == 0
    (action,) = rows(w.store, "SELECT state, cancel_reason FROM actions")
    assert tuple(action) == ("cancelled", "connection_unavailable")
    assert reminder_job(w).state is JobState.LEASED  # not failed, not consumed

    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(delivered=1)
    assert len(w.channel.log) == 1
    assert [r["state"] for r in rows(w.store, "SELECT state FROM actions ORDER BY rowid")] == [
        "cancelled",
        "confirmed",
    ]


def refuse_then_pause_and_resume(w: World) -> None:
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=1)
    (stored,) = rows(w.store, "SELECT state FROM actions")
    assert stored["state"] == "known_not_sent"
    pause(w)
    resume(w)


def test_a_known_not_sent_reminder_is_not_stuck_after_a_pause_and_resume(w: World) -> None:
    """Regression (both reviews): the action stayed `known_not_sent` at the old generation,
    every pass linked to it, the claim refused, and the reminder was deferred for good."""
    refuse_then_pause_and_resume(w)
    w.clock.advance(timedelta(minutes=6))  # the job's lease runs out

    assert deliver(w) == ReminderReport(delivered=1)

    assert [r["state"] for r in rows(w.store, "SELECT state FROM actions ORDER BY rowid")] == [
        "cancelled",
        "confirmed",
    ]
    assert len(w.channel.log) == 1 and count(w.store, "sent_messages") == 1  # exactly once
    assert reminder_job(w).state is JobState.SUCCEEDED
    assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1


def test_a_known_not_sent_reminder_is_not_stuck_even_without_the_trigger(w: World) -> None:
    """The claim-time cancel on a generation mismatch is the second guard."""
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=1)
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER cancel_actions_on_connection_change")
    pause(w)
    resume(w)
    w.clock.advance(timedelta(minutes=6))

    assert deliver(w) == ReminderReport(deferred=1)  # the claim closes the stale action
    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(delivered=1)

    assert len(w.channel.log) == 1 and count(w.store, "sent_messages") == 1
    assert [r["state"] for r in rows(w.store, "SELECT state FROM actions ORDER BY rowid")] == [
        "cancelled",
        "confirmed",
    ]


def test_an_owner_reply_carries_the_control_channel_connection(w: World) -> None:
    result = make_loop(w).process(msg("/status"))

    assert result.outcome is LoopOutcome.REPLIED
    (action,) = rows(w.store, "SELECT * FROM actions WHERE capability = 'notify_owner'")
    assert action["target_connection_id"] == CONTROL_CONN
    assert action["target_connection_generation"] == 1


def test_a_reply_is_not_proposed_or_sent_while_the_control_connection_is_paused(
    w: World,
) -> None:
    loop = make_loop(w)
    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.PAUSED, w.clock.now()
    )

    result = loop.process(msg("/status"))

    assert result.outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert w.channel.log == [] and count(w.store, "actions") == 0


def test_g1_notices_carry_the_owner_control_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g1.db"
    assert app.main(["fixture", "g1", "--db", str(path)]) == 0
    capsys.readouterr()

    with closing(sqlite3.connect(path)) as conn:
        found = conn.execute(
            "SELECT DISTINCT target_connection_id FROM actions WHERE capability = 'notify_owner'"
        ).fetchall()
    assert found == [(str(OWNER_CONNECTION),)]


def test_g2_calendar_move_carries_the_calendar_connection_and_its_approval_request_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g2.db"
    assert app.main(["fixture", "g2", "--db", str(path)]) == 0
    capsys.readouterr()

    with closing(sqlite3.connect(path)) as conn:
        (move,) = conn.execute(
            "SELECT target_connection_id, target_connection_generation, state FROM actions"
            " WHERE capability = 'calendar_move_event'"
        ).fetchall()
        request = conn.execute(
            "SELECT DISTINCT target_connection_id FROM actions WHERE capability = 'notify_owner'"
            " AND payload_json IS NULL"
        ).fetchall()
        provider = conn.execute(
            "SELECT provider FROM connections WHERE connection_id = ?", (str(CALENDAR_CONNECTION),)
        ).fetchone()
    assert move == (str(CALENDAR_CONNECTION), 1, "confirmed")
    assert request == [(str(OWNER_CONNECTION),)]  # redacted once sent, still targeted
    assert provider == ("calendar_fixture",)


def test_a_reminder_that_meets_a_pre_020_untargeted_action_is_deferred_then_sent_once(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored action for the same intent has no target (it predates migration 020), so
    `propose` says `ambiguous`: counted, not failed, not consumed. Its pending action expires
    within its lifetime, after which the next pass sends a targeted one exactly once."""

    def process_dies_before_the_claim(*args: object, **kwargs: object) -> None:
        raise ProcessDied

    monkeypatch.setattr(notifications.Outbox, "dispatch", process_dies_before_the_claim)
    with pytest.raises(ProcessDied):
        deliver(w)
    monkeypatch.undo()
    with w.store.writer.transaction() as conn:  # make the stored `ready` action look pre-020
        conn.execute("DROP TRIGGER actions_target_connection_fixed")
        conn.execute(
            "UPDATE actions SET target_connection_id = NULL, target_connection_generation = NULL"
        )
    w.clock.advance(timedelta(minutes=6))  # the dead worker's lease runs out

    assert deliver(w) == ReminderReport(ambiguous=1)

    assert w.channel.log == [] and count(w.store, "dispatch_attempts") == 0
    assert reminder_job(w).state is JobState.LEASED  # not failed, not closed
    assert count(w.store, "actions") == 1  # and no duplicate was proposed

    w.clock.advance(timedelta(hours=25))  # past the old action's 24 hour lifetime
    assert deliver(w) == ReminderReport(delivered=1, late=1)  # a day late, and it says so (D11.3b)

    assert len(w.channel.log) == 1 and count(w.store, "sent_messages") == 1
    states = [r["state"] for r in rows(w.store, "SELECT state FROM actions ORDER BY rowid")]
    assert states == ["expired", "confirmed"]
    assert deliver(w) == ReminderReport()
