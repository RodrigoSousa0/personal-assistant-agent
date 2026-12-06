"""The single writer: one connection, one lock, short synchronous transactions.

All writes go through `Writer.transaction()` (`BEGIN IMMEDIATE`, commit on success, roll back on
any exception). No network, model, browser or file I/O belongs inside one, so the API refuses
what it can detect: coroutine functions (`run`), awaitables handed back from `run`, and nested
transactions. Misuse raises TypeError or RuntimeError, not PaError: it is a programming error,
not a failure category the owner could ever see.
"""

from __future__ import annotations

import contextlib
import inspect
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text

CHECKPOINT_PENDING_FLAG = "wal_checkpoint_pending"
BUSY_TEXT = "the database is busy: another John AI program is writing to it; try again in a moment"


class DatabaseBusy(PaError, sqlite3.OperationalError):
    """The write lock stayed taken for the whole busy timeout (another process writing, such as a
    terminal command beside `john run`). Nothing was written, so the caller may try again.

    Also an `sqlite3.OperationalError`, so the many handlers that already treat a store fault as
    transient (`except sqlite3.Error`) keep doing so; a `PaError` handler prints the typed line."""

    def __init__(self) -> None:
        PaError.__init__(self, ErrorCategory.SOURCE_UNAVAILABLE, BUSY_TEXT)


class Writer:
    def __init__(
        self,
        conn: sqlite3.Connection,
        guard: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        self._conn = conn
        self._guard = guard  # raises inside each transaction when the schema moved under us
        self._lock = threading.Lock()
        self._holder: int | None = None  # thread inside a transaction, to detect nesting
        self._closed = False

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        me = threading.get_ident()
        if self._holder == me:
            raise RuntimeError("nested write transaction: finish the outer one first")
        with self._lock:
            self._holder = me
            try:
                try:
                    self._conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if _busy(exc):
                        raise DatabaseBusy from None
                    raise
                try:
                    if self._guard is not None:
                        self._guard(self._conn)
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
        text does not linger in the -wal file. Returns False when an open reader kept it busy.

        A busy result is also written to `maintenance_flags` (its own short transaction), so the
        unfinished scrub survives a restart and is visible to `checkpoint_pending`; the next
        successful checkpoint, including the one `close` attempts, clears it. There is
        no retry loop: each attempt already waits up to the connection's busy timeout."""
        if self._holder == threading.get_ident():
            raise RuntimeError("checkpoint cannot run inside a write transaction")
        with self._lock:
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy != 0:
                # The erasure already committed; failing to record the flag must not make the
                # caller report a failed erasure. The scrub is still incomplete (False).
                with contextlib.suppress(sqlite3.Error):
                    self._write_flag(present=True)
                return False
            if self._flag_row() is not None:
                self._write_flag(present=False)
            return True

    def checkpoint_pending(self) -> bool:
        """True while a checkpoint requested after an erasure has not yet completed."""
        if self._holder == threading.get_ident():
            raise RuntimeError("checkpoint_pending cannot run inside a write transaction")
        with self._lock:
            return self._flag_row() is not None

    def _flag_row(self) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT 1 FROM maintenance_flags WHERE flag = ?", (CHECKPOINT_PENDING_FLAG,)
        ).fetchone()

    def _write_flag(self, *, present: bool) -> None:
        """Set or clear the flag in a short transaction; the caller holds the lock."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if present:
                self._conn.execute(
                    "INSERT OR REPLACE INTO maintenance_flags (flag, recorded_at) VALUES (?, ?)",
                    (CHECKPOINT_PENDING_FLAG, to_text(datetime.now(UTC))),
                )
            else:
                self._conn.execute(
                    "DELETE FROM maintenance_flags WHERE flag = ?", (CHECKPOINT_PENDING_FLAG,)
                )
            self._conn.execute("COMMIT")
        except BaseException:
            self._rollback()
            raise

    def close(self) -> None:
        """Close the connection. When a post-erasure checkpoint is still pending, try it once
        first (a closing application has usually released its readers). The attempt is best
        effort: on failure the durable flag stays until a later checkpoint or close succeeds."""
        if not self._closed:
            try:
                if self.checkpoint_pending():
                    self.checkpoint()
            except sqlite3.Error:
                pass  # shutdown must not fail on housekeeping; the flag row is still there
        with self._lock:
            self._closed = True
            self._conn.close()

    def _rollback(self) -> None:
        if self._conn.in_transaction:
            self._conn.execute("ROLLBACK")


def _busy(exc: sqlite3.OperationalError) -> bool:
    """SQLite's "database is locked" / "database is busy" (SQLITE_BUSY), and nothing else."""
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xFF == sqlite3.SQLITE_BUSY
    text = str(exc).lower()
    return "database is locked" in text or "database is busy" in text
