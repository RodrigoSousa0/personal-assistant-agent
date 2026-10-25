"""The single writer: one connection, one lock, short synchronous transactions.

All writes go through `Writer.transaction()` (`BEGIN IMMEDIATE`, commit on success, roll back on
any exception). No network, model, browser or file I/O belongs inside one, so the API refuses
what it can detect: coroutine functions (`run`), awaitables handed back from `run`, and nested
transactions. Misuse raises TypeError or RuntimeError, not PaError: it is a programming error,
not a failure category the owner could ever see.
"""

from __future__ import annotations

import inspect
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Writer:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._lock = threading.Lock()
        self._holder: int | None = None  # thread inside a transaction, to detect nesting

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        me = threading.get_ident()
        if self._holder == me:
            raise RuntimeError("nested write transaction: finish the outer one first")
        with self._lock:
            self._holder = me
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    yield self._conn
                except BaseException:
                    self._rollback()
                    raise
                try:
                    self._conn.execute("COMMIT")
                except BaseException:
                    self._rollback()
                    raise
            finally:
                self._holder = None

    def run[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Run a synchronous function in one transaction and return its result."""
        if inspect.iscoroutinefunction(work):
            raise TypeError("a write transaction cannot run a coroutine function")
        with self.transaction() as conn:
            result = work(conn)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()  # never awaited; silence the warning
                raise TypeError("a write transaction cannot return an awaitable")
            return result

    def checkpoint(self) -> bool:
        """Copy the WAL into the database and truncate it, outside any transaction, so erased
        text does not linger in the -wal file. Returns False when an open reader kept it busy;
        the next checkpoint (or closing the database) finishes the job."""
        if self._holder == threading.get_ident():
            raise RuntimeError("checkpoint cannot run inside a write transaction")
        with self._lock:
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        return busy == 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _rollback(self) -> None:
        if self._conn.in_transaction:
            self._conn.execute("ROLLBACK")
