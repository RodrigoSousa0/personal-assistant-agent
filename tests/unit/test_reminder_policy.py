"""D4.3: the pure reminder-time policy, including the 25 October 2026 DST change."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime

import pytest

from pa.obligations.reminders import next_digest_time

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
