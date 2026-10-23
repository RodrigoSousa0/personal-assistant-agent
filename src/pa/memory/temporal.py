"""Temporal membership preserves unknown timing instead of resolving it by arrival."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from pa.core.clock import ensure_utc
from pa.core.models import TimeWindow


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
