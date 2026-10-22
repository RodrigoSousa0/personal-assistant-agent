"""Reminder-time policy: pure, so the daylight-saving cases are tested without a database."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime, time, timedelta

from pa.core.clock import ensure_utc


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
