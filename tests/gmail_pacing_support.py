"""Fakes shared by the D3.3 pacing tests: a virtual clock whose sleep advances it, a provider
that enforces Google's two limits, and one that limits chosen messages a set number of times."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import anyio
import anyio.lowlevel

from pa.connectors.base import RateLimited
from pa.connectors.fake_gmail import FakeGmailApi
from pa.connectors.gmail import GmailMessage
from pa.core.clock import VirtualClock

NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


class Time:
    """A virtual clock and the sleeps taken on it. `sleep` moves the clock, so a pause is felt by
    the pace and by the fake provider's per-second window, and costs no real time."""

    def __init__(self) -> None:
        self.clock = VirtualClock(NOW)
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))


class QuotaFake(FakeGmailApi):
    """Google's two limits as the live account met them: more than `per_second` reads in any
    second, or more than `in_flight_max` at once, is a 403 `rateLimitExceeded`."""

    def __init__(
        self,
        time: Time,
        *,
        per_second: int = 10,
        in_flight_max: int = 3,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(page_size=100)
        self._time = time
        self._per_second = per_second
        self._in_flight_max = in_flight_max
        self._retry_after_s = retry_after_s
        self._accepted: list[float] = []
        self._busy = 0
        self.rejected = 0

    async def get_message(self, message_id: str) -> GmailMessage:
        now = self._time.clock.monotonic()
        self._accepted = [t for t in self._accepted if now - t < 1.0 - 1e-6]
        self._busy += 1
        try:
            if len(self._accepted) >= self._per_second or self._busy > self._in_flight_max:
                self.rejected += 1
                raise RateLimited(
                    "gmail api rate limit (HTTP 403)", retry_after_s=self._retry_after_s
                )
            self._accepted.append(now)
            await anyio.lowlevel.checkpoint()  # let the other reads of the page overlap
            return await super().get_message(message_id)
        finally:
            self._busy -= 1


class FailFirst(FakeGmailApi):
    """Reads of `limited` ids answer rate limited the first `times` times each."""

    def __init__(self, limited: set[str], times: int, retry_after_s: float | None = None) -> None:
        super().__init__()
        self._left = dict.fromkeys(limited, times)
        self._retry_after_s = retry_after_s

    async def get_message(self, message_id: str) -> GmailMessage:
        if self._left.get(message_id):
            self._left[message_id] -= 1
            self.get_calls.append(message_id)
            raise RateLimited("gmail api rate limit (HTTP 429)", retry_after_s=self._retry_after_s)
        return await super().get_message(message_id)
