"""Time: aware-UTC types, the owner's display zone, and real and virtual clocks.

Contract v1, pending Andrei's review. Stored times are aware UTC; the source zone is kept
next to them, and the owner sees Europe/Brussels. Wall time and active (monotonic) time are
separate, because the episode budget must not stretch when the wall clock jumps (plan 24.3).
"""

from __future__ import annotations

import time
import zoneinfo
from datetime import UTC, datetime, timedelta
from typing import Annotated, Protocol

from pydantic import AfterValidator

OWNER_TIMEZONE = "Europe/Brussels"


def ensure_utc(value: datetime) -> datetime:
    """Return `value` in UTC; a naive datetime is an error, never assumed to be local or UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetime: give an aware time")
    return value.astimezone(UTC)


_MAX_ZONE_KEY = 64  # the longest IANA key is about 32 characters


def check_zone(key: str) -> str:
    """Accept an IANA zone key only if this machine can load it (Windows needs tzdata).

    Provider metadata can carry the key, so a directory name ("Europe") or an overlong key
    must fail as a validation error, not as a raw OSError that fails a whole source batch."""
    if len(key) > _MAX_ZONE_KEY:
        raise ValueError("unknown IANA time zone: key too long")
    try:
        zoneinfo.ZoneInfo(key)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(f"unknown IANA time zone: {key!r}") from exc
    return key


UtcDatetime = Annotated[datetime, AfterValidator(ensure_utc)]
ZoneKey = Annotated[str, AfterValidator(check_zone)]


def to_owner_local(value: datetime) -> datetime:
    return ensure_utc(value).astimezone(zoneinfo.ZoneInfo(OWNER_TIMEZONE))


class Clock(Protocol):
    def now(self) -> datetime:
        """Current wall time, aware UTC."""
        ...

    def monotonic(self) -> float:
        """Seconds on a clock that never goes backwards; for active-time budgets only."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


class VirtualClock:
    """Test and evaluation clock. Wall time can jump either way; monotonic time only advances."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, delta: timedelta) -> None:
        """Let time pass: wall and monotonic time move together."""
        if delta < timedelta(0):
            raise ValueError("advance() cannot go backwards; use set_wall() for a clock jump")
        self._now += delta
        self._monotonic += delta.total_seconds()

    def set_wall(self, when: datetime) -> None:
        """Jump the wall clock (sleep/resume, manual change) without moving monotonic time."""
        self._now = ensure_utc(when)


class ModelReplayClock(VirtualClock):
    """Synthetic wall time with real active timing for model-backed fixture replays.

    VirtualClock remains deterministic for unit tests and evaluation. A manually run fixture
    advances its historical source time explicitly, while real inference must still spend its
    cumulative episode budget even when no virtual time advances during the request.
    """

    def monotonic(self) -> float:
        return time.monotonic()
