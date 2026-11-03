"""D6.9: quiet hours as pure wall-clock policy, urgency, the held-channel adapter, the settings and
the schedule that says which briefing is owed. No database."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from pa.actions.adapters import FakeOwnerChannel, send_hold
from pa.channel.briefing import BriefingKind, due_briefing
from pa.channel.quiet_hours import (
    QuietHours,
    QuietHoursAdapter,
    is_urgent,
    parse_clock_time,
)
from pa.core.clock import VirtualClock
from pa.core.models import (
    ClosurePredicate,
    EvidenceRef,
    Obligation,
    ObligationKind,
    ObligationState,
    TimeWindow,
)
from pa.ops.config import Settings

NIGHT = QuietHours(time(22, 0), time(8, 0))
DAYTIME = QuietHours(time(13, 0), time(14, 30))  # does not cross midnight


def utc(day: int, hour: int, minute: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - runtime-only argument


def test_a_window_that_crosses_midnight_holds_both_sides_of_it() -> None:
    # 21:59 CEST is open, 22:00 CEST to 07:59 CEST is quiet, 08:00 CEST is open again.
    assert not NIGHT.contains(utc(20, 19, 59))
    assert NIGHT.contains(utc(20, 20, 0))
    assert NIGHT.contains(utc(20, 22, 30))  # 00:30 the next morning, local
    assert NIGHT.contains(utc(21, 5, 59))
    assert not NIGHT.contains(utc(21, 6, 0))


def test_a_window_inside_one_day_and_its_end() -> None:
    assert not DAYTIME.contains(utc(20, 10, 59))  # 12:59 CEST
    assert DAYTIME.contains(utc(20, 11, 0))
    assert not DAYTIME.contains(utc(20, 12, 30))  # 14:30 CEST, end exclusive
    assert DAYTIME.next_end(utc(20, 11, 30)) == utc(20, 12, 30)


def test_the_end_after_midnight_is_the_next_morning() -> None:
    assert NIGHT.next_end(utc(20, 21, 0)) == utc(21, 6, 0)  # 23:00 CEST -> 08:00 CEST
    assert NIGHT.next_end(utc(21, 3, 0)) == utc(21, 6, 0)  # 05:00 CEST -> 08:00 CEST


def test_the_dst_night_of_25_october_2026_ends_at_eight_local() -> None:
    """03:00 CEST becomes 02:00 CET. The window is wall-clock, so the repeated hour is inside it
    both times and the end is 08:00 CET = 07:00Z, eleven hours after the 22:00 CEST start."""
    first_two = utc(25, 0, 30)  # 02:30 CEST
    second_two = utc(25, 1, 30)  # 02:30 CET, the repeated hour
    assert NIGHT.contains(first_two) and NIGHT.contains(second_two)
    assert NIGHT.next_end(first_two) == NIGHT.next_end(second_two) == utc(25, 7, 0)
    assert NIGHT.next_end(utc(24, 20, 0)) - utc(24, 20, 0) == timedelta(hours=11)
    assert not NIGHT.contains(utc(25, 7, 0))


def test_equal_start_and_end_is_not_a_window() -> None:
    with pytest.raises(ValueError, match="different"):
        QuietHours(time(8, 0), time(8, 0))


def test_clock_times_are_hh_mm_only() -> None:
    assert parse_clock_time("07:05") == time(7, 5)
    for bad in ("7:05", "24:00", "08:60", "eight", ""):
        with pytest.raises(ValueError, match="HH:MM"):
            parse_clock_time(bad)


def test_the_settings_default_to_ten_pm_to_eight_am_and_can_turn_off() -> None:
    default = settings()
    assert default.quiet_hours == NIGHT
    assert default.briefing is True and default.weekly_review is True
    assert settings(quiet_start="06:00", quiet_end="06:00").quiet_hours is None
    with pytest.raises(ValidationError):
        settings(quiet_start="late")


def _obligation(due: TimeWindow) -> Obligation:
    stamp = utc(24, 17, 0)
    return Obligation.model_validate(
        {
            "obligation_id": "obl_1",
            "owner_id": "owner_a",
            "creation_key": "k",
            "kind": ObligationKind.OTHER,
            "title": "Synthetic task",
            "state": ObligationState.ACTIVE,
            "due": due,
            "tentative": False,
            "evidence": (
                EvidenceRef(
                    source_event_id="evt_1",  # pyright: ignore[reportArgumentType] - synthetic ID
                    revision="1",
                    provider_id="msg_1",
                    span_start=0,
                    span_end=5,
                    observed_at=stamp,
                ),
            ),
            "revision": 1,
            "closure": ClosurePredicate.BOOKING_CONFIRMATION,
            "created_at": stamp,
            "updated_at": stamp,
        }
    )


def test_only_a_certain_due_instant_before_the_window_ends_is_urgent() -> None:
    now = utc(24, 21, 0)  # 23:00 CEST, inside the window, which ends 06:00Z
    inside = _obligation(TimeWindow(start=utc(25, 3, 0), uncertain=False))
    after = _obligation(TimeWindow(start=utc(25, 9, 0), uncertain=False))
    past = _obligation(TimeWindow(start=utc(24, 18, 0), uncertain=False))
    guessed = _obligation(TimeWindow(start=utc(25, 3, 0), uncertain=True))
    date_only = _obligation(TimeWindow(start_day=utc(25, 3).date(), uncertain=False))
    assert is_urgent(inside, NIGHT, now)
    assert not is_urgent(after, NIGHT, now)  # the window ends first
    assert not is_urgent(past, NIGHT, now)  # overdue is not urgent; the briefing lists it
    assert not is_urgent(guessed, NIGHT, now)  # a guessed hour must not wake the owner
    assert not is_urgent(date_only, NIGHT, now)


def test_a_date_only_due_is_not_urgent_even_on_its_own_day() -> None:
    """A task due 'Friday' has no hour: even at 22:30 on that Friday it must not wake the owner."""
    now = utc(24, 20, 30)  # 22:30 CEST on the 24th
    due_today = _obligation(TimeWindow(end_day=utc(24, 12).date(), uncertain=False))
    assert not is_urgent(due_today, NIGHT, now)


def test_the_adapter_reports_a_hold_only_inside_the_window() -> None:
    clock = VirtualClock(utc(20, 12, 0))  # 14:00 CEST
    inner = FakeOwnerChannel("conn_c", "chat_c", clock)
    adapter = QuietHoursAdapter(inner, NIGHT, clock.now)
    assert (adapter.connection_id, adapter.chat_id) == ("conn_c", "chat_c")
    assert send_hold(adapter) is None
    clock.set_wall(utc(20, 21, 0))
    assert send_hold(adapter) == "quiet hours"
    clock.set_wall(utc(21, 6, 0))
    assert send_hold(adapter) is None
    assert inner.log == []  # asking never sends


def test_the_adapter_lets_the_inner_channel_hold_for_its_own_reason() -> None:
    clock = VirtualClock(utc(20, 12, 0))

    class Flooded(FakeOwnerChannel):
        def hold_reason(self) -> str | None:
            return "flood wait"

    adapter = QuietHoursAdapter(Flooded("c", "d", clock), NIGHT, clock.now)
    assert send_hold(adapter) == "flood wait"


# --- which briefing is owed ---------------------------------------------------------------------


def test_the_daily_briefing_is_owed_from_the_end_of_quiet_hours_for_six_hours() -> None:
    assert due_briefing(utc(21, 5, 59), quiet=NIGHT, daily=True, weekly=True) is None
    assert due_briefing(utc(21, 6, 0), quiet=NIGHT, daily=True, weekly=True) == (
        BriefingKind.DAILY,
        "daily:2026-10-21",
    )
    assert due_briefing(utc(21, 11, 59), quiet=NIGHT, daily=True, weekly=True) is not None
    assert due_briefing(utc(21, 12, 0), quiet=NIGHT, daily=True, weekly=True) is None  # 14:00
    assert due_briefing(utc(21, 6, 0), quiet=NIGHT, daily=False, weekly=True) is None


def test_the_briefing_day_follows_the_local_date_on_the_dst_morning() -> None:
    assert due_briefing(utc(25, 7, 0), quiet=NIGHT, daily=True, weekly=True) == (
        BriefingKind.DAILY,
        "daily:2026-10-25",
    )


def test_the_weekly_review_is_owed_on_sunday_evening_only() -> None:
    sunday_evening = utc(25, 17, 30)  # 18:30 CET, Sunday 25 October 2026
    assert due_briefing(sunday_evening, quiet=NIGHT, daily=True, weekly=True) == (
        BriefingKind.WEEKLY,
        "weekly:2026-10-25",
    )
    assert due_briefing(utc(25, 16, 30), quiet=NIGHT, daily=True, weekly=True) is None
    assert due_briefing(utc(24, 17, 30), quiet=NIGHT, daily=True, weekly=True) is None  # Saturday
    assert due_briefing(sunday_evening, quiet=NIGHT, daily=True, weekly=False) is None
    assert due_briefing(utc(25, 21, 30), quiet=NIGHT, daily=True, weekly=True) is None  # 22:30
