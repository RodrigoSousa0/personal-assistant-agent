"""Hand-checked UTC/date interval boundaries, including both Brussels autumn folds."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from pa.core.models import TimeWindow


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        (datetime(2026, 10, 24, 21, 59, tzinfo=UTC), False),
        (datetime(2026, 10, 24, 22, tzinfo=UTC), True),
        (datetime(2026, 10, 25, 0, 30, tzinfo=UTC), True),
        (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), True),
        (datetime(2026, 10, 25, 22, 59, tzinfo=UTC), True),
        (datetime(2026, 10, 25, 23, tzinfo=UTC), False),
    ],
)
def test_date_window_uses_source_zone_and_half_open_25_hour_day(
    at: datetime, expected: bool
) -> None:
    from pa.memory.temporal import match_window

    window = TimeWindow(
        start_day=date(2026, 10, 25),
        end_day=date(2026, 10, 26),
        zone="Europe/Brussels",
        uncertain=False,
    )
    assert match_window(window, at) is expected


@pytest.mark.parametrize(
    "window",
    [
        TimeWindow(uncertain=True, label="some later day"),
        TimeWindow(start_day=date(2026, 10, 25), uncertain=False),
        TimeWindow(start=datetime(2026, 10, 25, tzinfo=UTC), uncertain=True),
    ],
)
def test_unknown_zone_or_uncertain_time_never_invents_an_instant(window: TimeWindow) -> None:
    from pa.memory.temporal import match_window

    assert match_window(window, datetime(2026, 10, 25, 1, 30, tzinfo=UTC)) is None


def test_instant_window_distinguishes_both_repeated_local_wall_times() -> None:
    from pa.memory.temporal import match_window

    window = TimeWindow(
        start=datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
        end=datetime(2026, 10, 25, 1, 30, tzinfo=UTC),
        uncertain=False,
    )
    assert match_window(window, datetime(2026, 10, 25, 0, 30, tzinfo=UTC)) is True
    assert match_window(window, datetime(2026, 10, 25, 1, 30, tzinfo=UTC)) is False
