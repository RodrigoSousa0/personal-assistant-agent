"""D6.9: a reminder that is not urgent waits for the end of quiet hours, and is neither dropped
nor sent twice. The world is the D6 one: a real reminder job, the in-memory owner channel."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from pa.channel.notifications import LEASE_FOR, ReminderReport, deliver_due_reminders
from pa.channel.quiet_hours import QuietHours
from pa.core.models import JobKind, JobState, TimeWindow
from pa.db.codec import to_text
from tests.integration.d6_support import World, build_world, count, rows

NIGHT = QuietHours(time(22, 0), time(8, 0))
# 24 Oct 22:30 CEST. The reminder was set for this time, inside quiet hours.
DUE_AT = datetime(2026, 10, 24, 20, 30, tzinfo=UTC)
# 25 Oct 08:00 CET: the end of the window on the night the clocks go back.
WINDOW_END = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE jobs SET run_at = ?", (to_text(DUE_AT),))
    world.clock.set_wall(DUE_AT + timedelta(minutes=30))  # 23:00 CEST
    yield world
    world.store.close()


def deliver(w: World, *, quiet: QuietHours | None = NIGHT) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1", quiet)


def job_row(w: World) -> tuple[str, str]:
    (job,) = rows(
        w.store, "SELECT state, run_at FROM jobs WHERE kind = ?", JobKind.OBLIGATION_REMINDER
    )
    return job["state"], job["run_at"]


def test_without_quiet_hours_the_same_reminder_goes_out_at_once(w: World) -> None:
    """The control: the hold below is the quiet window's doing and nothing else's."""
    assert deliver(w, quiet=None).delivered == 1
    assert len(w.channel.log) == 1


def test_a_reminder_inside_quiet_hours_is_held_not_sent_and_not_dropped(w: World) -> None:
    report = deliver(w)

    assert report == ReminderReport(quiet_held=1)
    assert w.channel.log == [] and count(w.store, "actions") == 0
    state, run_at = job_row(w)
    assert state == JobState.PENDING.value
    assert run_at == to_text(WINDOW_END)  # durable: it comes back when the window ends


def test_a_held_reminder_is_not_looked_at_again_until_the_window_ends(w: World) -> None:
    deliver(w)
    for minutes in (30, 120, 300):  # 23:30, 01:00 CEST, 04:00 CET
        w.clock.set_wall(DUE_AT + timedelta(minutes=minutes))
        assert deliver(w) == ReminderReport()
    assert w.channel.log == [] and count(w.store, "dispatch_attempts") == 0


def test_the_held_reminder_is_released_once_at_the_end_across_midnight_and_the_dst_change(
    w: World,
) -> None:
    deliver(w)
    # 02:30 CEST and the repeated 02:30 CET are both inside the window.
    for stamp in (
        datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
        datetime(2026, 10, 25, 1, 30, tzinfo=UTC),
    ):
        w.clock.set_wall(stamp)
        assert deliver(w) == ReminderReport()
    w.clock.set_wall(WINDOW_END - timedelta(seconds=1))
    assert deliver(w) == ReminderReport() and w.channel.log == []

    w.clock.set_wall(WINDOW_END)
    assert deliver(w) == ReminderReport(delivered=1)
    assert len(w.channel.log) == 1
    for _ in range(3):
        w.clock.advance(timedelta(hours=1))
        assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1 and count(w.store, "dispatch_attempts") == 1


def test_a_crash_while_the_reminder_is_leased_loses_nothing_and_sends_nothing_twice(
    w: World,
) -> None:
    """The process leased the job and died before it could hold or send it."""
    leased = w.store.jobs.lease_next(
        w.ctx, "worker_dead", w.clock.now(), LEASE_FOR, kinds={JobKind.OBLIGATION_REMINDER}
    )
    assert leased is not None
    w.clock.advance(LEASE_FOR + timedelta(seconds=1))  # the dead worker's lease expired

    assert deliver(w) == ReminderReport(quiet_held=1)  # the next pass holds it, still inside
    assert w.channel.log == []
    w.clock.set_wall(WINDOW_END)
    assert deliver(w) == ReminderReport(delivered=1)
    assert len(w.channel.log) == 1 and count(w.store, "actions") == 1


def test_a_reminder_that_already_went_out_before_a_crash_is_not_held_or_resent(w: World) -> None:
    """Sent just before quiet hours, then the process died before completing the job: the lease
    expires inside the window and the pass must close the job, not hold and send it again."""
    w.clock.set_wall(datetime(2026, 10, 24, 19, 25, tzinfo=UTC))  # 21:25 CEST: not quiet yet
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE jobs SET run_at = ?", (to_text(w.clock.now()),))
    first = deliver(w, quiet=None)
    assert first.delivered == 1
    with w.store.writer.transaction() as conn:  # the crash: the job is leased again, not completed
        conn.execute("UPDATE jobs SET state = 'pending', lease_owner = NULL, lease_until = NULL")
    w.clock.set_wall(DUE_AT + timedelta(minutes=30))

    report = deliver(w)

    assert report.quiet_held == 0 and report.delivered == 0
    assert len(w.channel.log) == 1


def test_a_reminder_for_a_task_due_before_the_window_ends_goes_through(w: World) -> None:
    due = TimeWindow(start=datetime(2026, 10, 25, 3, 0, tzinfo=UTC), uncertain=False)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET due_json = ? WHERE obligation_id = ?",
            (due.model_dump_json(), w.obligation_id),
        )

    report = deliver(w)

    assert report.delivered == 1 and report.quiet_held == 0
    assert len(w.channel.log) == 1


def test_a_stale_reminder_is_still_suppressed_inside_quiet_hours(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'cancelled'")
    assert deliver(w) == ReminderReport(suppressed_stale=1)
