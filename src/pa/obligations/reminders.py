"""Reminder-time policy: pure, so the daylight-saving cases are tested without a database."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime, time, timedelta

from pa.core.clock import ensure_utc
from pa.core.models import TimeWindow


def next_digest_time(after: datetime, zone: zoneinfo.ZoneInfo, hour: int = 8) -> datetime:
    """The next `hour`:00 on the `zone` wall clock strictly after `after`, as aware UTC.

    The wall time is built in the zone and converted, so a day with a different UTC offset
    (25 Oct 2026, when 03:00 becomes 02:00) lands on the right instant. A wall time that does
    not exist that day moves forward to the first valid instant; one that happens twice uses
    its first occurrence. Both rules keep the result after `after`.
    """
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be 0-23, got {hour}")
    moment = ensure_utc(after)
    day = moment.astimezone(zone).date()
    while True:
        candidate = datetime.combine(day, time(hour), tzinfo=zone).astimezone(UTC)
        if candidate > moment:
            return candidate
        day += timedelta(days=1)


def reminder_time(
    requested_at: datetime, due: TimeWindow, zone: zoneinfo.ZoneInfo, hour: int = 8
) -> datetime:
    """When to remind about an obligation: the `hour`:00 of its due day, else the next digest.

    Only a certain due with a date moves the reminder; an uncertain or label-only due keeps the
    next-digest rule, because a guessed day must not silence a reminder for weeks. A due instant
    earlier than that morning is reminded an hour before it. A due day that has already begun
    falls back to the next digest, so the result is always after `requested_at`.
    """
    base = next_digest_time(requested_at, zone, hour)
    if due.uncertain:
        return base
    point = due.start or due.end
    if point is not None:
        day = point.astimezone(zoneinfo.ZoneInfo(due.zone) if due.zone else zone).date()
    elif (named := due.start_day or due.end_day) is not None:
        day = named
    else:
        return base
    midnight = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
    candidate = next_digest_time(midnight - timedelta(seconds=1), zone, hour)
    if point is not None:
        candidate = min(candidate, ensure_utc(point) - timedelta(hours=1))
    return candidate if candidate > ensure_utc(requested_at) else base
