"""Quiet hours: when the owner is not disturbed by notices that can wait (D6.9).

Code decides, from the owner's wall clock alone. Nothing here reads a notice's words. A window
is two wall-clock times on Europe/Brussels (default 22:00 to 08:00) and may cross midnight.
Because it is a wall-clock window, the 25 October 2026 night (03:00 becomes 02:00) is eleven
hours long and still ends at 08:00 local; the repeated 02:00 hour is inside it both times.

How it holds a notice without losing or doubling it:

* A **reminder job** that is not urgent is handed back as pending, due when the window ends
  (`JobRepository.defer_in`). The job, its dedupe key and its intent are unchanged, so the one
  notice goes out once, and a crash at any point leaves a durable pending job.
* Every other **notice path** (new tasks, source problems, prepared notices, proposals) is given
  a `QuietHoursAdapter`. It reports a send hold during the window, which the delivery passes and
  `Outbox` already honour before they claim an attempt: the stored action keeps its state and is
  sent when the window ends.
* **Urgent** items bypass it: a reminder for a task whose certain due instant falls inside the
  window, and the `unknown`-outcome reconciliation, which is given the plain adapter.
"""

from __future__ import annotations

import re
import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from pa.actions.adapters import AdapterAck, OwnerChannelAdapter, send_hold
from pa.core.clock import OWNER_TIMEZONE
from pa.core.models import ActionPayload, Obligation

_CLOCK = re.compile(r"(?P<h>[01]\d|2[0-3]):(?P<m>[0-5]\d)")
QUIET_HOLD_REASON = "quiet hours"


def parse_clock_time(text: str) -> time:
    """`HH:MM` as a wall-clock time; ValueError for anything else (a setting, not owner text)."""
    found = _CLOCK.fullmatch(text.strip())
    if found is None:
        raise ValueError("a quiet-hours time is HH:MM, for example 22:00")
    return time(int(found["h"]), int(found["m"]))


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: time
    end: time
    zone_name: str = OWNER_TIMEZONE

    def __post_init__(self) -> None:
        if self.start == self.end:
            raise ValueError("quiet hours need a start different from the end")

    @property
    def zone(self) -> zoneinfo.ZoneInfo:
        return zoneinfo.ZoneInfo(self.zone_name)

    def contains(self, now: datetime) -> bool:
        """Is `now` inside the window? Wall-clock comparison, so a repeated DST hour counts
        both times."""
        wall = now.astimezone(self.zone).time().replace(tzinfo=None)
        if self.start < self.end:
            return self.start <= wall < self.end
        return wall >= self.start or wall < self.end

    def next_end(self, now: datetime) -> datetime:
        """The first instant after `now` at which the wall clock reads the end time."""
        local = now.astimezone(self.zone)
        day = local.date()
        for _ in range(3):
            candidate = datetime.combine(day, self.end, tzinfo=self.zone).astimezone(UTC)
            if candidate > now:
                return candidate
            day += timedelta(days=1)
        raise ValueError("no end of quiet hours found")  # unreachable: one day always works

    def next_start(self, now: datetime) -> datetime:
        local = now.astimezone(self.zone)
        day = local.date()
        for _ in range(3):
            candidate = datetime.combine(day, self.start, tzinfo=self.zone).astimezone(UTC)
            if candidate > now:
                return candidate
            day += timedelta(days=1)
        raise ValueError("no start of quiet hours found")  # unreachable


def is_urgent(obligation: Obligation, quiet: QuietHours, now: datetime) -> bool:
    """A task whose certain due instant falls before the window ends cannot wait for it.

    Only a certain due with an instant counts: an uncertain or date-only due says nothing about
    the night (a guessed hour must not wake the owner). A due that is already past is overdue,
    not urgent; the briefing lists it."""
    due = obligation.due
    if due.uncertain:
        return False
    point = due.start or due.end
    return point is not None and now <= point <= quiet.next_end(now)


class QuietHoursAdapter:
    """The owner channel as seen by a notice that can wait: it says "hold" during quiet hours.

    Everything else is the real adapter's. The inner adapter's own hold (a flood wait) wins."""

    def __init__(
        self, inner: OwnerChannelAdapter, quiet: QuietHours, now: Callable[[], datetime]
    ) -> None:
        self._inner = inner
        self._quiet = quiet
        self._now = now

    @property
    def inner(self) -> OwnerChannelAdapter:
        return self._inner

    @property
    def connection_id(self) -> str:
        return self._inner.connection_id

    @property
    def chat_id(self) -> str:
        return self._inner.chat_id

    @property
    def minimal_replies(self) -> bool:
        return self._inner.minimal_replies

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        return self._inner.execute(payload, correlation)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        return self._inner.lookup(correlation)

    def hold_reason(self) -> str | None:
        inner = send_hold(self._inner)
        if inner is not None:
            return inner
        return QUIET_HOLD_REASON if self._quiet.contains(self._now()) else None
