"""D11.3b: the pure rules of `/snooze` and of a late reminder's label, with no database.

`snooze_target` turns the owner's words into one UTC instant, or says what is missing. It never
guesses: the double hour of 25 October 2026, a skipped hour, an unreadable phrase and a day with
no time all come back as a named problem. The words are read against the message's own time, not
against the moment the message is processed.
"""

from __future__ import annotations

import zoneinfo
from datetime import UTC, date, datetime, timedelta

import pytest

from pa.obligations.reminders import (
    LATE_AFTER,
    SnoozeProblem,
    is_late,
    snooze_target,
    was_due_text,
)

BRUSSELS = zoneinfo.ZoneInfo("Europe/Brussels")
# Saturday 24 Oct 2026 19:05 CEST: the evening before the clocks go back.
SENT = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def target(when: str, *, sent: datetime = SENT, now: datetime | None = None) -> datetime:
    outcome = snooze_target(when, sent_at=sent, now=now or sent)
    assert outcome.problem is None, outcome
    assert outcome.run_at is not None
    return outcome.run_at


def problem(when: str, *, sent: datetime = SENT, now: datetime | None = None) -> SnoozeProblem:
    outcome = snooze_target(when, sent_at=sent, now=now or sent)
    assert outcome.run_at is None, outcome
    assert outcome.problem is not None
    return outcome.problem


# --- readable phrases ---------------------------------------------------------------------------


def test_tomorrow_morning_across_the_autumn_change_is_09_00_winter_time() -> None:
    # 09:00 CET is 08:00Z, not the 07:00Z that summer time would give.
    assert target("tomorrow 9am") == datetime(2026, 10, 25, 8, 0, tzinfo=UTC)


def test_a_day_without_a_time_is_the_digest_hour_of_that_day() -> None:
    assert target("tomorrow") == datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # 08:00 CET
    assert target("friday") == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)
    spring = datetime(2027, 3, 20, 12, 0, tzinfo=UTC)
    assert target("28 March 2027", sent=spring) == datetime(2027, 3, 28, 6, 0, tzinfo=UTC)  # CEST


def test_an_iso_date_with_a_time() -> None:
    assert target("2026-11-03 09:00") == datetime(2026, 11, 3, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("words", "minutes"),
    [
        ("30m", 30),
        ("in 2h", 120),
        ("in 2 hours", 120),
        ("2 hours", 120),
        ("1 hour", 60),
        ("90 minutes", 90),
        ("24h", 1440),
        ("48h", 2880),
    ],
)
def test_an_elapsed_time_is_counted_from_the_message(words: str, minutes: int) -> None:
    assert target(words) == SENT + timedelta(minutes=minutes)


def test_an_elapsed_time_across_the_change_is_elapsed_time() -> None:
    sent = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST, an hour before the change
    assert target("in 2h", sent=sent) == datetime(2026, 10, 25, 2, 30, tzinfo=UTC)  # 03:30 CET


def test_a_time_alone_is_its_next_occurrence_after_the_message() -> None:
    assert target("21:00") == datetime(2026, 10, 24, 19, 0, tzinfo=UTC)  # tonight, CEST
    assert target("18:00") == datetime(2026, 10, 25, 17, 0, tzinfo=UTC)  # tomorrow, CET


# --- the words are read against the message's time ----------------------------------------------


def test_tomorrow_means_the_day_after_the_message_not_after_processing() -> None:
    processed_late = SENT + timedelta(days=2)
    assert problem("tomorrow 9am", now=processed_late) is SnoozeProblem.PAST


def test_a_time_that_has_already_passed_is_refused_not_moved() -> None:
    assert problem("today 18:00") is SnoozeProblem.PAST
    assert problem("yesterday 9am") is SnoozeProblem.PAST
    assert problem("in 2h", now=SENT + timedelta(hours=3)) is SnoozeProblem.PAST


def test_the_morning_of_today_has_passed_so_a_time_is_asked_for() -> None:
    assert problem("today") is SnoozeProblem.NEEDS_TIME


def test_a_week_is_not_a_moment() -> None:
    assert problem("next week") is SnoozeProblem.NEEDS_TIME


# --- never a guess ------------------------------------------------------------------------------


def test_the_hour_that_happens_twice_is_asked_not_guessed() -> None:
    assert problem("25 Oct 02:30") is SnoozeProblem.REPEATED_HOUR
    assert problem("2026-10-25 02:30") is SnoozeProblem.REPEATED_HOUR
    assert problem("tomorrow 2:30am") is SnoozeProblem.REPEATED_HOUR


def test_the_zone_word_picks_one_of_the_two_02_30s() -> None:
    assert target("25 Oct 02:30 CEST") == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert target("25 Oct 02:30 CET") == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert target("25 Oct 02:30 cet") == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)


def test_a_zone_word_on_any_other_time_is_not_trusted() -> None:
    # "CEST" in November names a zone that is not in force then: the line is unclear.
    assert problem("3 November 09:00 CEST") is SnoozeProblem.UNREADABLE
    assert problem("tomorrow 9am CET extra") is SnoozeProblem.UNREADABLE


def test_words_the_reader_does_not_use_make_the_line_unclear() -> None:
    # The resolver skips words it does not know; a snooze must not read "friday please" as a
    # certain Friday when the owner's words say more than that.
    assert problem("friday maybe") is SnoozeProblem.UNREADABLE
    assert target("tomorrow at 9am") == datetime(2026, 10, 25, 8, 0, tzinfo=UTC)


def test_a_time_that_does_not_exist_is_asked() -> None:
    spring = datetime(2027, 3, 20, 12, 0, tzinfo=UTC)
    assert problem("28 March 2027 02:30", sent=spring) is SnoozeProblem.SKIPPED_HOUR


def test_a_clock_time_without_am_or_pm_is_asked() -> None:
    assert problem("today 9:30") is SnoozeProblem.AMBIGUOUS


def test_a_deadline_phrase_is_not_a_moment() -> None:
    assert problem("by friday") is SnoozeProblem.AMBIGUOUS


@pytest.mark.parametrize(
    "words",
    ["", "   ", "whenever", "soon", "every monday", "not tomorrow", "x" * 300, "tomorrow‮9am"],
)
def test_text_that_is_not_a_time_is_unreadable(words: str) -> None:
    assert problem(words) is SnoozeProblem.UNREADABLE


def test_a_date_far_in_the_future_is_refused() -> None:
    assert problem("1 December 2027") is SnoozeProblem.TOO_FAR
    assert problem("9000h") is SnoozeProblem.TOO_FAR  # 375 days


@pytest.mark.parametrize(
    "sent",
    [
        datetime.min.replace(tzinfo=UTC),
        datetime.max.replace(tzinfo=UTC),
        datetime(1800, 1, 1, tzinfo=UTC),
    ],
)
def test_a_hostile_message_time_is_unreadable_not_an_overflow(sent: datetime) -> None:
    for words in ("tomorrow 9am", "in 2h", "friday", "18:00"):
        assert problem(words, sent=sent, now=SENT) is SnoozeProblem.UNREADABLE


def test_a_naive_time_is_rejected_not_guessed() -> None:
    with pytest.raises(ValueError):
        snooze_target("in 2h", sent_at=datetime(2026, 10, 24, 17, 5), now=SENT)  # noqa: DTZ001 - naive on purpose


# --- a bare number of hours is a clock time or a duration: asked (review 1, item 8) -----------


@pytest.mark.parametrize("words", ["14h", "2h", "0h", "23h", "9 h", "14H"])
def test_a_bare_number_of_hours_is_asked_not_guessed(words: str) -> None:
    outcome = snooze_target(words, sent_at=SENT, now=SENT)
    assert outcome.run_at is None and outcome.problem is SnoozeProblem.HOURS_OR_CLOCK
    assert outcome.hours == int(words.lower().rstrip("h ").strip())


def test_the_hours_are_a_duration_when_the_words_say_so_or_the_number_is_not_a_clock_hour() -> None:
    assert target("in 14h") == SENT + timedelta(hours=14)
    assert target("14 hours") == SENT + timedelta(hours=14)
    assert target("14hrs") == SENT + timedelta(hours=14)
    assert target("24h") == SENT + timedelta(hours=24)
    assert target("30m") == SENT + timedelta(minutes=30)  # minutes are never a clock time
    assert target("14:00") == datetime(2026, 10, 25, 13, 0, tzinfo=UTC)  # the clock stays a clock


# --- only a bare clock expression gets today or tomorrow in front of it (review 1, item 2) ------


@pytest.mark.parametrize(
    "words",
    [
        "in two weeks 14:00",
        "in a month 14:00",
        "next year 14:00",
        "maybe 14:00",
        "around 14:00",
        "14:00 or so",
        "after lunch 14:00",
    ],
)
def test_a_clock_time_with_other_words_is_asked_not_read_as_tomorrow(words: str) -> None:
    outcome = snooze_target(words, sent_at=SENT, now=SENT)
    assert outcome.run_at is None and outcome.problem is not None, outcome


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("14:00", datetime(2026, 10, 25, 13, 0, tzinfo=UTC)),
        ("9am", datetime(2026, 10, 25, 8, 0, tzinfo=UTC)),
        ("9:30 pm", datetime(2026, 10, 24, 19, 30, tzinfo=UTC)),
        ("tomorrow at 9am", datetime(2026, 10, 25, 8, 0, tzinfo=UTC)),
        ("friday at 9am", datetime(2026, 10, 30, 8, 0, tzinfo=UTC)),
        ("next friday 9am", datetime(2026, 10, 30, 8, 0, tzinfo=UTC)),
        ("20 November 14:00", datetime(2026, 11, 20, 13, 0, tzinfo=UTC)),
        ("amanhã às 9h", datetime(2026, 10, 25, 8, 0, tzinfo=UTC)),
    ],
)
def test_phrases_the_reader_uses_in_full_are_still_read(words: str, expected: datetime) -> None:
    assert target(words) == expected


@pytest.mark.parametrize("words", ["tomorrow maybe 9am", "friday maybe 9am"])
def test_a_word_between_the_parts_is_not_skipped_either(words: str) -> None:
    assert snooze_target(words, sent_at=SENT, now=SENT).run_at is None


# --- the label on a late reminder ---------------------------------------------------------------

DUE = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # 08:00 CET


def test_a_reminder_is_late_only_after_the_grace_window() -> None:
    assert not is_late(DUE, DUE)
    assert not is_late(DUE, DUE + LATE_AFTER)
    assert is_late(DUE, DUE + LATE_AFTER + timedelta(seconds=1))
    assert not is_late(DUE, DUE - timedelta(hours=1))  # a clock that stepped back


def test_the_label_names_the_time_it_was_due() -> None:
    assert was_due_text(DUE, DUE + timedelta(hours=3)) == "08:00"


def test_the_label_names_the_weekday_for_an_earlier_day_and_the_date_after_a_week() -> None:
    assert was_due_text(DUE, DUE + timedelta(days=1)) == "Sun 08:00"
    assert was_due_text(DUE, DUE + timedelta(days=6)) == "Sun 08:00"
    assert was_due_text(DUE, DUE + timedelta(days=8)) == "2026-10-25 08:00"


def test_the_label_uses_the_brussels_day_not_the_utc_day() -> None:
    due = datetime(2026, 10, 24, 22, 30, tzinfo=UTC)  # 00:30 CEST on the 25th
    now = datetime(2026, 10, 25, 5, 0, tzinfo=UTC)
    assert was_due_text(due, now) == "00:30"


def test_the_repeated_hour_is_told_apart_by_its_zone() -> None:
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    now = datetime(2026, 10, 25, 5, 0, tzinfo=UTC)
    assert was_due_text(first, now) == "02:30 CEST"
    assert was_due_text(second, now) == "02:30 CET"


def test_the_label_needs_aware_times() -> None:
    with pytest.raises(ValueError):
        was_due_text(datetime(2026, 10, 25, 7, 0), DUE)  # noqa: DTZ001 - naive on purpose


# --- a snooze outlives a revision of its task (review 1, item 7) -------------------------------


def test_a_snooze_is_kept_unless_the_due_moved_before_it() -> None:
    from pa.core.models import TimeWindow
    from pa.obligations.reminders import snooze_survives

    snoozed = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
    now = SENT
    later_due = TimeWindow(start=datetime(2026, 11, 20, 9, 0, tzinfo=UTC), uncertain=False)
    earlier_due = TimeWindow(start=datetime(2026, 11, 2, 9, 0, tzinfo=UTC), uncertain=False)
    day_after = TimeWindow(start_day=date(2026, 11, 20), uncertain=False)
    day_before = TimeWindow(start_day=date(2026, 11, 2), uncertain=False)
    unclear = TimeWindow(label="soon", uncertain=True)

    assert snooze_survives(snoozed, later_due, now) is True
    assert snooze_survives(snoozed, day_after, now) is True
    assert snooze_survives(snoozed, unclear, now) is True  # nothing says the due moved
    assert snooze_survives(snoozed, earlier_due, now) is False
    assert snooze_survives(snoozed, day_before, now) is False
    assert snooze_survives(now - timedelta(minutes=1), later_due, now) is False  # already past
