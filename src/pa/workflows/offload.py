"""Run a blocking call (SQLite, the embedder's loopback HTTP) without stalling the event loop.

The ladder, the interpreter and the research step are `async` because the browser is. Everything
else they do is synchronous: store reads and writes, and the dense lane's query embedding. Those
calls go through a `Blocking` runner. The supervisor hands in its own (a worker thread in
production, an inline call in tests so time stays virtual); `run_in_worker` is the default.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

import anyio.to_thread

__all__ = ["Blocking", "run_in_worker"]


class Blocking(Protocol):
    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


async def run_in_worker[T](fn: Callable[[], T]) -> T:
    # Not abandoned on cancel: a thread inside a store call must finish before the store closes.
    return await anyio.to_thread.run_sync(fn)
