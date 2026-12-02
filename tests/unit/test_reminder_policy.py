"""D4.3: the pure reminder-time policy, including the 25 October 2026 DST change."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, date, datetime, timedelta

import pytest

from pa.core.models import TimeWindow
from pa.obligations.reminders import (
    due_has_passed,
    heads_up_time,
    next_digest_time,
    reminder_time,
    snooze_survives,
)

BRUSSELS = zoneinfo.ZoneInfo("Europe/Brussels")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_the_evening_before_the_autumn_change_gives_08_00_winter_time() -> None:
    # 24 Oct 19:05 Brussels (CEST, 17:05Z); 25 Oct 08:00 is CET, one hour ahead of UTC.
    after = datetime(2026, 10, 24, 19, 5, tzinfo=BRUSSELS)
    assert after.astimezone(UTC) == utc(2026, 10, 24, 17, 5)
    assert next_digest_time(after, BRUSSELS) == utc(2026, 10, 25, 7, 0)


def test_the_morning_of_the_change_before_08_00_keeps_that_same_day() -> None:
    assert next_digest_time(utc(2026, 10, 25, 6, 30), BRUSSELS) == utc(2026, 10, 25, 7, 0)


def test_the_day_before_the_change_08_00_is_still_summer_time() -> None:
    assert next_digest_time(utc(2026, 10, 23, 20, 0), BRUSSELS) == utc(2026, 10, 24, 6, 0)


def test_after_the_change_the_next_morning_stays_winter_time() -> None:
    assert next_digest_time(utc(2026, 10, 25, 9, 0), BRUSSELS) == utc(2026, 10, 26, 7, 0)


def test_the_spring_change_moves_08_00_back_an_hour_in_utc() -> None:
    # 28 Mar 2026 is CET (07:00Z); 29 Mar 08:00 is CEST (06:00Z).
    assert next_digest_time(utc(2026, 3, 28, 12, 0), BRUSSELS) == utc(2026, 3, 29, 6, 0)


def test_exactly_08_00_is_not_after_itself() -> None:
    assert next_digest_time(utc(2026, 10, 25, 7, 0), BRUSSELS) == utc(2026, 10, 26, 7, 0)


def test_one_microsecond_before_08_00_still_uses_that_morning() -> None:
    assert next_digest_time(utc(2026, 10, 25, 6, 59, 59, 999999), BRUSSELS) == utc(
        2026, 10, 25, 7, 0
    )


def test_a_custom_hour_is_respected() -> None:
    assert next_digest_time(utc(2026, 6, 1, 0, 0), BRUSSELS, hour=18) == utc(2026, 6, 1, 16, 0)


def test_an_hour_that_does_not_exist_on_the_spring_day_moves_forward_not_back() -> None:
    # 02:00 on 29 Mar 2026 does not exist in Brussels; the result is still after the input.
    after = utc(2026, 3, 28, 23, 0)
    result = next_digest_time(after, BRUSSELS, hour=2)
    assert result > after
    assert result == utc(2026, 3, 29, 1, 0)


def test_an_hour_that_happens_twice_on_the_autumn_day_uses_the_first_occurrence() -> None:
    assert next_digest_time(utc(2026, 10, 24, 21, 0), BRUSSELS, hour=2) == utc(2026, 10, 25, 0, 0)


def test_the_result_is_always_utc_and_strictly_later() -> None:
    after = utc(2026, 12, 31, 23, 59)
    result = next_digest_time(after, BRUSSELS)
    assert result.tzinfo is UTC and result > after


def test_a_naive_input_is_rejected_not_guessed() -> None:
    with pytest.raises(ValueError, match="naive"):
        next_digest_time(datetime(2026, 10, 24, 19, 5), BRUSSELS)  # noqa: DTZ001 - the point


@pytest.mark.parametrize("hour", [-1, 24])
def test_an_hour_outside_the_day_is_rejected(hour: int) -> None:
    with pytest.raises(ValueError, match="hour"):
        next_digest_time(utc(2026, 10, 24, 12, 0), BRUSSELS, hour=hour)


# --- the heads-up for a due that is far away (D3.17, the D4.2 deferral) --------------------------

NOW = utc(2026, 9, 20, 10, 0)


def day_due(day: date, *, uncertain: bool = False) -> TimeWindow:
    return TimeWindow(start_day=day, zone="Europe/Brussels", uncertain=uncertain)


def test_a_certain_due_more_than_30_days_away_gets_a_heads_up_seven_days_before() -> None:
    # Due 1 Nov 2026: 7 days before is 25 Oct, the day the clocks went back, so 08:00 is CET.
    assert heads_up_time(NOW, day_due(date(2026, 11, 1)), BRUSSELS) == utc(2026, 10, 25, 7, 0)
    # The due-day reminder itself is unchanged: the heads-up is in addition to it.
    assert reminder_time(NOW, day_due(date(2026, 11, 1)), BRUSSELS) == utc(2026, 11, 1, 7, 0)


def test_a_summer_heads_up_is_08_00_summer_time() -> None:
    assert heads_up_time(NOW, day_due(date(2027, 7, 15)), BRUSSELS) == utc(2027, 7, 8, 6, 0)


def test_an_instant_due_counts_its_local_day() -> None:
    due = TimeWindow(start=utc(2026, 12, 24, 23, 30), zone="Europe/Brussels", uncertain=False)
    # 23:30Z is 00:30 on the 25th in Brussels, so the heads-up is the morning of the 18th.
    assert heads_up_time(NOW, due, BRUSSELS) == utc(2026, 12, 18, 7, 0)


def test_30_days_exactly_and_nearer_get_no_heads_up() -> None:
    at_limit = TimeWindow(start=NOW + timedelta(days=30), zone="Europe/Brussels", uncertain=False)
    assert heads_up_time(NOW, at_limit, BRUSSELS) is None
    just_over = TimeWindow(
        start=NOW + timedelta(days=30, minutes=1), zone="Europe/Brussels", uncertain=False
    )
    assert heads_up_time(NOW, just_over, BRUSSELS) is not None
    # A day-only due counts from the start of its day in Brussels (22:00Z the evening before).
    assert heads_up_time(NOW, day_due(date(2026, 10, 20)), BRUSSELS) is None
    assert heads_up_time(NOW, day_due(date(2026, 10, 21)), BRUSSELS) == utc(2026, 10, 14, 6, 0)


def test_an_uncertain_or_dateless_due_never_gets_a_heads_up() -> None:
    assert heads_up_time(NOW, day_due(date(2027, 1, 1), uncertain=True), BRUSSELS) is None
    assert heads_up_time(NOW, TimeWindow(label="Natal", uncertain=True), BRUSSELS) is None


def test_the_heads_up_is_always_after_the_request_and_before_the_due() -> None:
    for days in (31, 32, 45, 400):
        due = TimeWindow(start=NOW + timedelta(days=days), zone="Europe/Brussels", uncertain=False)
        found = heads_up_time(NOW, due, BRUSSELS)
        assert found is not None and found.tzinfo is UTC
        assert NOW + timedelta(days=22) < found < NOW + timedelta(days=days)


def test_a_naive_request_time_is_rejected_for_a_heads_up_too() -> None:
    with pytest.raises(ValueError, match="naive"):
        heads_up_time(
            datetime(2026, 9, 20),  # noqa: DTZ001 - the point
            day_due(date(2026, 11, 1)),
            BRUSSELS,
        )


# --- a whole-day due today, after the digest hour (Audit2-15a) ---------------------------------


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        # Mon 30 Nov 10:00 CET: this evening, 23:00 CET.
        (utc(2026, 11, 30, 9, 0), utc(2026, 11, 30, 22, 0)),
        # Sun 25 Oct 10:00 CET, a 25-hour day: 23:00 CET is still that day.
        (utc(2026, 10, 25, 9, 0), utc(2026, 10, 25, 22, 0)),
        # Sun 29 Mar 10:00 CEST, a 23-hour day.
        (utc(2026, 3, 29, 8, 0), utc(2026, 3, 29, 21, 0)),
        # 22:58 local: five minutes on, since the evening slot is nearly gone.
        (utc(2026, 11, 30, 21, 58), utc(2026, 11, 30, 22, 3)),
    ],
)
def test_a_whole_day_due_today_is_reminded_today_not_the_day_after(
    sent: datetime, expected: datetime
) -> None:
    today = sent.astimezone(BRUSSELS).date()
    assert reminder_time(sent, day_due(today), BRUSSELS) == expected


def span(first: date, end: date) -> TimeWindow:
    return TimeWindow(start_day=first, end_day=end, zone="Europe/Brussels", uncertain=False)


def test_a_week_due_runs_to_its_last_day_for_snoozes_and_lateness() -> None:
    """Audit2-15c: "next week" sent Fri 20 Nov is [23 Nov, 30 Nov), not its first day."""
    week = span(date(2026, 11, 23), date(2026, 11, 30))
    sent = utc(2026, 11, 20, 10, 0)
    assert snooze_survives(utc(2026, 11, 25, 8, 0), week, sent) is True
    assert snooze_survives(utc(2026, 11, 30, 8, 0), week, sent) is False  # after the week
    assert due_has_passed(week, utc(2026, 11, 24, 0, 30)) is False
    assert due_has_passed(week, utc(2026, 11, 29, 23, 0)) is True  # 30 Nov 00:00 CET


@pytest.mark.parametrize(
    ("window", "ends"),
    [
        # 25 Oct 2026 is a 25-hour day: [24, 27) ends 27 Oct 00:00 CET.
        (span(date(2026, 10, 24), date(2026, 10, 27)), utc(2026, 10, 26, 23, 0)),
        # 29 Mar 2026 is a 23-hour day: [28, 30) ends 30 Mar 00:00 CEST.
        (span(date(2026, 3, 28), date(2026, 3, 30)), utc(2026, 3, 29, 22, 0)),
    ],
)
def test_a_multi_day_due_ends_at_local_midnight_across_the_clock_change(
    window: TimeWindow, ends: datetime
) -> None:
    assert due_has_passed(window, ends - timedelta(minutes=1)) is False
    assert due_has_passed(window, ends) is True


def test_a_whole_day_due_before_today_still_falls_back_to_the_next_digest() -> None:
    sent = utc(2026, 11, 30, 9, 0)
    assert reminder_time(sent, day_due(date(2026, 11, 29)), BRUSSELS) == utc(2026, 12, 1, 7, 0)


def test_a_timed_due_with_an_end_is_over_only_at_its_end() -> None:
    window = TimeWindow(
        start=utc(2026, 11, 24, 9, 0), end=utc(2026, 11, 24, 17, 0), uncertain=False
    )
    assert due_has_passed(window, utc(2026, 11, 24, 12, 0)) is False  # inside the window
    assert due_has_passed(window, utc(2026, 11, 24, 17, 0)) is True
    # A snooze inside the window still makes sense; one after the end does not.
    assert snooze_survives(utc(2026, 11, 24, 15, 0), window, utc(2026, 11, 24, 10, 0)) is True
    assert snooze_survives(utc(2026, 11, 24, 18, 0), window, utc(2026, 11, 24, 10, 0)) is False
