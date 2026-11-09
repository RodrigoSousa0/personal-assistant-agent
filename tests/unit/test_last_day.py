"""A day window's `end_day` is exclusive (half-open, as `match_window` reads it): `[Fri, Sat)` is
Friday. Readers that printed `end_day` showed every date-only task one day late, and the stale
gate ended it a day late (audit, 9 Nov)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from pa.agents.chat_context import due_text
from pa.channel.result_lines import task_added_line
from pa.core.models import TimeWindow
from pa.memory.temporal import last_day
from pa.obligations.staleness import ended_at, gate_reason

FRIDAY = date(2026, 11, 6)
ONE_DAY = TimeWindow(
    start_day=FRIDAY, end_day=FRIDAY + timedelta(days=1), zone="Europe/Brussels", uncertain=False
)
WEEK = TimeWindow(
    start_day=date(2026, 12, 21),
    end_day=date(2026, 12, 28),
    zone="Europe/Brussels",
    uncertain=False,
)
UNDATED = timedelta(days=14)


def test_the_last_day_of_a_one_day_window_is_that_day() -> None:
    assert last_day(ONE_DAY) == FRIDAY


def test_the_last_day_of_a_span_is_the_day_before_its_exclusive_end() -> None:
    assert last_day(WEEK) == date(2026, 12, 27)


def test_a_window_with_one_day_names_that_day() -> None:
    assert last_day(TimeWindow(start_day=FRIDAY, uncertain=False)) == FRIDAY
    assert last_day(TimeWindow(end_day=FRIDAY, uncertain=False)) == FRIDAY
    assert last_day(TimeWindow(label="Natal", uncertain=True)) is None


def test_the_chat_context_shows_a_friday_task_on_friday() -> None:
    assert due_text(ONE_DAY) == "2026-11-06 (date only)"
    assert due_text(WEEK) == "2026-12-27 (date only)"


def test_the_task_added_line_shows_the_tasks_own_day() -> None:
    line = task_added_line("Dentist", ONE_DAY)  # a `RecordLine` is a `str`
    assert "2026-11-06" in line and "2026-11-07" not in line


def test_a_friday_window_ends_at_midnight_after_friday_in_brussels() -> None:
    # 7 Nov 00:00 CET is 6 Nov 23:00 UTC.
    assert ended_at(ONE_DAY) == datetime(2026, 11, 6, 23, 0, tzinfo=UTC)
    assert ended_at(WEEK) == datetime(2026, 12, 27, 23, 0, tzinfo=UTC)


def test_the_gate_skips_a_friday_task_read_on_saturday_and_keeps_it_on_friday_night() -> None:
    saturday_early = datetime(2026, 11, 6, 23, 30, tzinfo=UTC)  # 00:30 Saturday in Brussels
    friday_late = datetime(2026, 11, 6, 22, 30, tzinfo=UTC)  # 23:30 Friday in Brussels
    assert gate_reason(ONE_DAY, None, saturday_early, UNDATED) == "stale:past_due"
    assert gate_reason(ONE_DAY, None, friday_late, UNDATED) is None


SIX_PM = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)  # Friday 18:00 in Brussels


def test_an_event_at_a_set_time_stays_current_until_the_end_of_its_day() -> None:
    # The resolver writes an event time as `start == end`; a meeting at 18:00 read at 18:30 is not
    # an outdated task yet (review, 9 Nov).
    event = TimeWindow(start=SIX_PM, end=SIX_PM, zone="Europe/Brussels", uncertain=False)
    assert ended_at(event) == datetime(2026, 11, 6, 23, 0, tzinfo=UTC)
    assert gate_reason(event, None, SIX_PM + timedelta(minutes=30), UNDATED) is None
    assert gate_reason(event, None, datetime(2026, 11, 6, 23, 30, tzinfo=UTC), UNDATED) == (
        "stale:past_due"
    )


def test_a_deadline_and_a_range_end_at_their_end() -> None:
    deadline = TimeWindow(end=SIX_PM, zone="Europe/Brussels", uncertain=False)
    assert ended_at(deadline) == SIX_PM
    meeting = TimeWindow(
        start=SIX_PM - timedelta(hours=1), end=SIX_PM, zone="Europe/Brussels", uncertain=False
    )
    assert ended_at(meeting) == SIX_PM
