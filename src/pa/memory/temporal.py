"""Temporal membership preserves unknown timing instead of resolving it by arrival."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from pa.core.clock import ensure_utc
from pa.core.models import TimeWindow


def last_day(window: TimeWindow) -> date | None:
    """The last calendar day a day window covers, or None when it has no day. `end_day` is
    exclusive (half-open, as `match_window` reads it), so the one-day window `[Fri, Sat)` is
    Friday and `[21 Dec, 28 Dec)` ends on the 27th. A window with only one of the two days names
    that day, as its readers always showed it."""
    if window.start_day is not None and window.end_day is not None:
        return max(window.start_day, window.end_day - timedelta(days=1))
    return window.start_day or window.end_day


def due_sort_key(window: TimeWindow, created_at: datetime) -> tuple[int, str]:
    """Soonest first, undated last: an instant, else the last day of a day window. Ordering by
    the ISO text avoids arithmetic on a date that may be absurd. `created_at` is the tie-break
    only for an instant-less, day-less window, so an undated task keeps its creation order."""
    instant = window.end or window.start
    if instant is not None:
        return (0, instant.astimezone(UTC).isoformat())
    day = last_day(window)
    if day is not None:
        return (0, f"{day}T")
    return (1, created_at.astimezone(UTC).isoformat())


def uncertain_window(window: TimeWindow) -> bool:
    return window.uncertain or (
        (window.start_day is not None or window.end_day is not None) and window.zone is None
    )


def match_window(window: TimeWindow, at: datetime) -> bool | None:
    """True/False for definite half-open membership; None when timing cannot decide.

    Comparing local calendar dates preserves the source's IANA zone, including 23/25-hour
    days. Instant comparisons stay in UTC and distinguish repeated local wall times.
    """
    at = ensure_utc(at)
    if uncertain_window(window):
        return None
    if window.start_day is not None or window.end_day is not None:
        if window.zone is None:
            return None
        day = at.astimezone(ZoneInfo(window.zone)).date()
        return (window.start_day is None or window.start_day <= day) and (
            window.end_day is None or day < window.end_day
        )
    if window.start is None and window.end is None:
        return None
    return (window.start is None or window.start <= at) and (window.end is None or at < window.end)
