"""Virtual reveal clock and discrete-event time accounting (D8.4; plan 15.1, 24.7).

Three rules, each testable on its own:

* An event is revealed only when its observed time has been reached, keeps its original observed
  time, and at equal timestamps comes in the case's frozen tie order (source correction or
  cancellation, owner pause/revoke/forget, ordinary arrival, then due work and dispatch).
* Measured active durations advance virtual time 1:1; scripted waits jump to their declared
  time; queue delay advances wall time but is not active work and never spends the 120 s budget.
* An event that falls due while a step is running is revealed after that step, in tie order,
  before the next decision: a step decides on what was visible when it started.
* Active time is the union of intervals: a parent span and the child spans inside it are one
  stretch of work, never added twice.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Self

from pydantic import model_validator

from pa.core.clock import VirtualClock
from pa.evaluation.manifest import DEFAULT_SAME_TIME_ORDER, EvalModel, ManifestEvent, RevealRole


class ActiveInterval(EvalModel):
    """One span of active work, in whole milliseconds from the start of its step. Nested spans
    (a model call inside a role inside an episode) are expected and may overlap."""

    start_ms: int
    end_ms: int

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start_ms < 0 or self.end_ms < self.start_ms:
            raise ValueError("an active interval starts at or after 0 and ends after it starts")
        return self


def union_ms(intervals: Iterable[ActiveInterval]) -> int:
    """Total milliseconds covered by at least one interval; touching intervals merge."""
    total = 0
    cursor_start: int | None = None
    cursor_end = 0
    for interval in sorted(intervals, key=lambda i: (i.start_ms, i.end_ms)):
        if cursor_start is None:
            cursor_start, cursor_end = interval.start_ms, interval.end_ms
        elif interval.start_ms <= cursor_end:
            cursor_end = max(cursor_end, interval.end_ms)
        else:
            total += cursor_end - cursor_start
            cursor_start, cursor_end = interval.start_ms, interval.end_ms
    if cursor_start is not None:
        total += cursor_end - cursor_start
    return total


def crossed_during(start: datetime, end: datetime, instant: datetime) -> bool:
    """Whether `instant` was reached while virtual time moved from `start` to `end`."""
    return start < instant <= end


class RevealSchedule:
    """Releases scripted events by observed time; nothing in the future is reachable."""

    def __init__(
        self,
        events: Iterable[ManifestEvent],
        order: Sequence[RevealRole] = DEFAULT_SAME_TIME_ORDER,
    ) -> None:
        rank = {role: position for position, role in enumerate(order)}
        # Declared position breaks ties inside one role, so the order is total and repeatable.
        indexed = list(enumerate(events))
        indexed.sort(key=lambda pair: (pair[1].observed_at, rank[pair[1].role], pair[0]))
        self._pending: list[ManifestEvent] = [event for _, event in indexed]

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def next_time(self) -> datetime | None:
        """When the next hidden event becomes observable, or None when all were revealed."""
        return self._pending[0].observed_at if self._pending else None

    def reveal(self, now: datetime) -> tuple[ManifestEvent, ...]:
        """Pop and return the events observed at or before `now`, in tie order. Each event is
        returned once and with its original observed time, however late it is picked up."""
        count = 0
        while count < len(self._pending) and self._pending[count].observed_at <= now:
            count += 1
        revealed = tuple(self._pending[:count])
        del self._pending[:count]
        return revealed


class Timeline:
    """Moves a `VirtualClock` by the declared rules and keeps the three durations apart."""

    def __init__(self, clock: VirtualClock) -> None:
        self._clock = clock
        self.active_ms = 0
        self.queue_delay_ms = 0
        self.scripted_wait_ms = 0

    def advance_to(self, when: datetime) -> None:
        """A scripted wait: jump to `when` (never backwards). Not active work."""
        gap = when - self._clock.now()
        if gap > timedelta(0):
            self.scripted_wait_ms += int(gap.total_seconds() * 1000)
            self._clock.set_wall(when)

    def add_queue_delay(self, ms: int) -> None:
        """Waiting for a worker: wall time passes, active time and the budget do not."""
        if ms < 0:
            raise ValueError("queue delay cannot be negative")
        if ms:
            self.queue_delay_ms += ms
            self._clock.set_wall(self._clock.now() + timedelta(milliseconds=ms))

    def spend_active(self, intervals: Iterable[ActiveInterval]) -> int:
        """Advance 1:1 by the union of the intervals and return those milliseconds."""
        ms = union_ms(intervals)
        if ms:
            self.active_ms += ms
            self._clock.advance(timedelta(milliseconds=ms))
        return ms
