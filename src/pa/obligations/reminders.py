"""Reminder-time policy: pure, so the daylight-saving cases are tested without a database."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, date, datetime, time, timedelta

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


def _due_anchor(due: TimeWindow, zone: zoneinfo.ZoneInfo) -> tuple[date, datetime | None] | None:
    """The due day, and the due instant when there is one, of a certain due; None when the due
    is uncertain or names no date, because a guessed day must never move a reminder."""
    if due.uncertain:
        return None
    point = due.start or due.end
    if point is not None:
        point = ensure_utc(point)
        return point.astimezone(zoneinfo.ZoneInfo(due.zone) if due.zone else zone).date(), point
    named = due.start_day or due.end_day
    return (named, None) if named is not None else None


def reminder_time(
    requested_at: datetime, due: TimeWindow, zone: zoneinfo.ZoneInfo, hour: int = 8
) -> datetime:
    """When to remind about an obligation: the `hour`:00 of its due day, else the next digest.

    Only a certain due with a date moves the reminder; an uncertain or label-only due keeps the
    next-digest rule, because a guessed day must not silence a reminder for weeks. A due instant
    still ahead is reminded before it: at that morning's digest hour, or an hour before it when
    that is earlier, but never sooner than five minutes from now unless the due is nearer, and
    never at or after the due itself. A due already past falls back to the next digest. The
    result is always after `requested_at`.
    """
    now = ensure_utc(requested_at)
    base = next_digest_time(now, zone, hour)
    anchor = _due_anchor(due, zone)
    if anchor is None:
        return base
    day, point = anchor
    midnight = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
    candidate = next_digest_time(midnight - timedelta(seconds=1), zone, hour)
    if point is None:
        return candidate if candidate > now else base
    if point <= now:
        return base
    latest = min(
        max(now + timedelta(minutes=5), point - timedelta(hours=1)), point - timedelta(minutes=1)
    )
    if latest <= now:  # the due is under a minute away: split the time that is left
        latest = now + (point - now) / 2
    # Strictly after `requested_at` even when the split rounds to nothing (a due 1 us away).
    return max(min(candidate if candidate > now else base, latest), now + timedelta(microseconds=1))


FAR_DUE = timedelta(days=30)
HEADS_UP_LEAD = timedelta(days=7)


def heads_up_time(
    requested_at: datetime, due: TimeWindow, zone: zoneinfo.ZoneInfo, hour: int = 8
) -> datetime | None:
    """The one extra reminder for a certain due more than 30 days away: `hour`:00 on the wall
    clock seven days before the due day, as aware UTC. None for everything else.

    A reminder on the due day alone is too late to act on for something booked weeks ahead (a
    flight), and one set a month early is forgotten. Only a certain due with a date qualifies, by
    the same rule as `reminder_time`: an uncertain or label-only due never gets a heads-up, since
    a guessed day must not schedule anything. The lead is counted in calendar days on the wall
    clock, so the 25 October 2026 change moves nothing. The result is always more than 23 days
    after `requested_at`.
    """
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be 0-23, got {hour}")
    now = ensure_utc(requested_at)
    anchor = _due_anchor(due, zone)
    if anchor is None:
        return None
    day, point = anchor
    start = point or datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
    if start - now <= FAR_DUE:
        return None
    return datetime.combine(day - HEADS_UP_LEAD, time(hour), tzinfo=zone).astimezone(UTC)
