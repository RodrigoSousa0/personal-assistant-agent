"""TV2-a: the owner's words as a task's due (`due_target`) and the follow-up time of a waiting task.

Both are pure: no database, no clock. The words are read against the time the message was sent,
in Brussels, with the D4.10 resolver, and only a certain reading is used. Synthetic data only.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from pa.core.models import TimeWindow
from pa.obligations.reminders import SnoozeProblem, due_target, follow_up_time

# Thursday 22 Oct 2026, 23:30 in Brussels (CEST).
THURSDAY_NIGHT = datetime(2026, 10, 22, 21, 30, tzinfo=UTC)
MONDAY = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
# The evening before the clocks go back, 19:05 CEST.
SATURDAY = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def problem(when: str, sent: datetime = SATURDAY, now: datetime | None = None) -> SnoozeProblem:
    outcome = due_target(when, sent_at=sent, now=now or sent)
    assert outcome.window is None, outcome.window
    assert outcome.problem is not None
    return outcome.problem


def window(when: str, sent: datetime = SATURDAY, now: datetime | None = None) -> TimeWindow:
    outcome = due_target(when, sent_at=sent, now=now or sent)
    assert outcome.problem is None and outcome.window is not None, outcome.problem
    return outcome.window


def test_friday_sent_on_thursday_night_and_handled_on_monday_has_passed_and_is_not_next_week() -> (
    None
):
    assert problem("friday 10:00", THURSDAY_NIGHT, MONDAY) is SnoozeProblem.PAST
    assert problem("friday", THURSDAY_NIGHT, MONDAY) is SnoozeProblem.PAST  # the day is over too


def test_the_same_words_handled_at_once_are_the_friday_after_the_message() -> None:
    assert window("friday 10:00", THURSDAY_NIGHT).start == datetime(2026, 10, 23, 8, 0, tzinfo=UTC)


def test_an_instant_stays_an_instant_and_a_day_stays_a_day() -> None:
    instant = window("tomorrow 9am")
    assert instant.start == instant.end == datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    assert instant.label is None and instant.uncertain is False
    named = window("2026-12-20")
    assert (named.start, named.start_day, named.end_day) == (
        None,
        date(2026, 12, 20),
        date(2026, 12, 21),
    )


def test_by_a_day_keeps_only_the_end_of_that_day() -> None:
    deadline = window("by 2026-12-20")
    assert deadline.start is None and deadline.start_day is None
    assert deadline.end == datetime(2026, 12, 20, 22, 59, 59, tzinfo=UTC)  # 23:59:59 CET
    assert window("by friday", THURSDAY_NIGHT).end is not None


def test_the_hour_that_happens_twice_is_asked_and_the_zone_word_picks_one() -> None:
    assert problem("25 oct 02:30") is SnoozeProblem.REPEATED_HOUR
    cet = window("25 oct 02:30 CET")
    cest = window("25 oct 02:30 CEST")
    assert cet.start == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert cest.start == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert cet.uncertain is False and cest.uncertain is False


def test_the_hour_that_does_not_exist_and_a_misplaced_zone_word_are_refused() -> None:
    spring = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    assert problem("29 march 02:30", spring) is SnoozeProblem.SKIPPED_HOUR
    assert problem("tomorrow 9am CET") is SnoozeProblem.UNREADABLE  # not a repeated time


@pytest.mark.parametrize(
    "words",
    ["", "whenever you like", "friday maybe", "by friday maybe", "next week", "every friday"],
)
def test_words_the_reader_did_not_use_or_cannot_make_certain_are_refused(words: str) -> None:
    assert problem(words, THURSDAY_NIGHT) in {
        SnoozeProblem.UNREADABLE,
        SnoozeProblem.AMBIGUOUS,
        SnoozeProblem.NEEDS_TIME,
    }


def test_a_day_that_has_passed_before_the_message_is_past() -> None:
    assert problem("yesterday") in {SnoozeProblem.PAST, SnoozeProblem.UNREADABLE}
    assert problem("2026-10-23 09:00") is SnoozeProblem.PAST


def test_a_message_time_outside_the_band_is_unreadable_not_an_overflow() -> None:
    far = datetime(2999, 1, 1, tzinfo=UTC)
    assert problem("friday", far, far) is SnoozeProblem.UNREADABLE


# --- the follow-up time -----------------------------------------------------------------------


def test_the_default_follow_up_is_three_days_later_at_eight_in_brussels() -> None:
    # 24 Oct 19:05 CEST: three days on is Tuesday 27 Oct, after the clocks went back (CET).
    assert follow_up_time(SATURDAY, TimeWindow(label="x", uncertain=True), None) == datetime(
        2026, 10, 27, 7, 0, tzinfo=UTC
    )


def test_an_asked_follow_up_stands_unless_the_due_reminder_comes_first() -> None:
    uncertain = TimeWindow(label="someday", uncertain=True)
    asked = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    assert follow_up_time(SATURDAY, uncertain, asked) == asked  # an uncertain due says nothing
    friday = TimeWindow(start_day=date(2026, 10, 30), zone="Europe/Brussels", uncertain=False)
    # Friday 30 Oct, 08:00 CET is the due's own reminder: the follow-up is not later than it.
    assert follow_up_time(SATURDAY, friday, asked) == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)
    sooner = datetime(2026, 10, 26, 8, 0, tzinfo=UTC)
    assert follow_up_time(SATURDAY, friday, sooner) == sooner
