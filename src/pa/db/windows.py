"""Window repository over migration 002's `conversation_windows` and `window_events` tables.

Admitting an event and closing a window are each one short writer transaction. A close creates
the window's triage job in that same transaction (through `JobRepository.insert_job`), so a
window is never closed without its job, and a failure rolls back both. Nothing here calls a
model: processing an event job is a deterministic admission into the chat's window.

A window is also the unit triage reads in one prompt. Admission therefore closes a window before
an event that would make it too large to triage (`window_fits_triage`), so a burst becomes
consecutive windows that each fit, each with its own job and run, instead of one window triage
must refuse and, by the no-re-prompt rule, never reads.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from pa.core.canonical import stable_key
from pa.core.ids import ConnectionId, EventId, JobId
from pa.core.models import (
    ConversationWindow,
    Job,
    JobKind,
    JobState,
    SourceEvent,
    TrustedContext,
    WindowCloseReason,
    WindowLimits,
    WindowState,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import event_from_row, from_text, opt_from_text, opt_to_text, to_text
from pa.db.connection import Database
from pa.db.jobs import JobRepository
from pa.ingest.triage_fit import window_fits_triage
from pa.ingest.windows import admit, close_deadline, close_window, due_to_close

_DEFAULT_LIMITS = WindowLimits()


@dataclass(frozen=True, slots=True)
class WindowAdmission:
    """`window` holds the event now. `closed` lists the windows this admission closed: the
    chat's earlier window when its quiet or age deadline passed before the event arrived, and
    `window` itself when a size limit closed it. `admitted` is False when the event was already
    in a window."""

    window: ConversationWindow
    closed: tuple[ConversationWindow, ...]
    admitted: bool


def _window_from_row(conn: sqlite3.Connection, row: sqlite3.Row) -> ConversationWindow:
    members = conn.execute(
        "SELECT event_id FROM window_events WHERE owner_id = ? AND window_id = ? ORDER BY position",
        (row["owner_id"], row["window_id"]),
    ).fetchall()
    return ConversationWindow(
        window_id=row["window_id"],
        owner_id=row["owner_id"],
        connection_id=ConnectionId(row["connection_id"]),
        resource_id=row["resource_id"],
        state=WindowState(row["state"]),
        opened_at=from_text(row["opened_at"]),
        last_event_at=from_text(row["last_event_at"]),
        event_ids=tuple(EventId(m["event_id"]) for m in members),
        total_bytes=row["total_bytes"],
        closed_at=opt_from_text(row["closed_at"]),
        close_reason=None
        if row["close_reason"] is None
        else WindowCloseReason(row["close_reason"]),
    )


def _insert_window(conn: sqlite3.Connection, window: ConversationWindow) -> None:
    conn.execute(
        "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
        " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            window.window_id,
            window.owner_id,
            window.connection_id,
            window.resource_id,
            window.state.value,
            to_text(window.opened_at),
            to_text(window.last_event_at),
            window.total_bytes,
            opt_to_text(window.closed_at),
            None if window.close_reason is None else window.close_reason.value,
        ),
    )


def _update_window(conn: sqlite3.Connection, window: ConversationWindow) -> None:
    conn.execute(
        "UPDATE conversation_windows SET state = ?, last_event_at = ?, total_bytes = ?,"
        " closed_at = ?, close_reason = ? WHERE owner_id = ? AND window_id = ?",
        (
            window.state.value,
            to_text(window.last_event_at),
            window.total_bytes,
            opt_to_text(window.closed_at),
            None if window.close_reason is None else window.close_reason.value,
            window.owner_id,
            window.window_id,
        ),
    )


def _create_triage_job(conn: sqlite3.Connection, window: ConversationWindow) -> None:
    """The closed window's one triage job, in the caller's transaction. Its source event is
    the window's last event; the dedupe key makes a repeat close a no-op."""
    closed_at = window.closed_at
    if closed_at is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "only a closed window gets a triage job")
    last = window.event_ids[-1]
    generation = conn.execute(
        "SELECT connection_generation FROM source_events WHERE owner_id = ? AND event_id = ?",
        (window.owner_id, last),
    ).fetchone()[0]
    dedupe_key = stable_key(JobKind.TRIAGE_WINDOW, window.owner_id, window.window_id)
    JobRepository.insert_job(
        conn,
        Job(
            job_id=JobId("job_" + dedupe_key[7:39]),
            owner_id=window.owner_id,
            kind=JobKind.TRIAGE_WINDOW,
            dedupe_key=dedupe_key,
            source_event_id=last,
            connection_id=window.connection_id,
            connection_generation=generation,
            run_at=closed_at,
            state=JobState.PENDING,
            created_at=closed_at,
        ),
    )


class WindowRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- admission -------------------------------------------------------------------------

    def admit_event(
        self, ctx: TrustedContext, event_id: EventId, limits: WindowLimits = _DEFAULT_LIMITS
    ) -> WindowAdmission:
        """Put a stored event into its chat's window, in one transaction.

        An event already in a window is returned as is (nothing counted twice). If the chat's
        open window was already due when this event was observed, it is closed first, with its
        triage job, so bursts separated by quiet never share a window even when no tick ran in
        between. A size limit closes the window this event lands in.
        """
        with self._db.writer.transaction() as conn:
            row = conn.execute(
                "SELECT e.*, LENGTH(CAST(COALESCE(b.body, '') AS BLOB)) AS body_bytes,"
                " COALESCE(b.body, '') AS body_text"
                " FROM source_events e LEFT JOIN source_bodies b"
                " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
                " AND e.body_ref IS NOT 'dropped'"
                " WHERE e.owner_id = ? AND e.event_id = ?",
                (ctx.owner_id, event_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown event for this owner")
            event: SourceEvent = event_from_row(row)

            held = conn.execute(
                "SELECT w.* FROM window_events m JOIN conversation_windows w"
                " ON w.owner_id = m.owner_id AND w.window_id = m.window_id"
                " WHERE m.owner_id = ? AND m.event_id = ?",
                (ctx.owner_id, event_id),
            ).fetchone()
            if held is not None:
                return WindowAdmission(_window_from_row(conn, held), (), admitted=False)

            closed: list[ConversationWindow] = []
            open_row = conn.execute(
                "SELECT * FROM conversation_windows WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id = ? AND state = ?",
                (ctx.owner_id, event.connection_id, event.resource_id, WindowState.OPEN.value),
            ).fetchone()
            current = None if open_row is None else _window_from_row(conn, open_row)
            if current is not None and due_to_close(current, event.observed_at, limits):
                # The chat went quiet (or the window grew old) before this event arrived: the
                # earlier burst closes at its own deadline and this event opens a new window.
                deadline = close_deadline(current, limits)
                if deadline is not None:
                    done = close_window(current, deadline[0], deadline[1])
                    _update_window(conn, done)
                    _create_triage_job(conn, done)
                    closed.append(done)
                    current = None

            if current is not None and not self._fits_triage_with(conn, current, row["body_text"]):
                # Adding this event would leave a window triage cannot read in one prompt. Close
                # it at its own last event and let this event open the next one; the earlier
                # window becomes the new one's lead-in, which triage drops first when short.
                done = close_window(current, WindowCloseReason.MAX_BYTES, current.last_event_at)
                _update_window(conn, done)
                _create_triage_job(conn, done)
                closed.append(done)
                current = None

            window, just_closed = admit(current, event, row["body_bytes"], limits)
            if current is None:
                _insert_window(conn, window)
            else:
                _update_window(conn, window)
            conn.execute(
                "INSERT INTO window_events (window_id, owner_id, position, event_id)"
                " VALUES (?, ?, ?, ?)",
                (window.window_id, ctx.owner_id, len(window.event_ids) - 1, event_id),
            )
            if just_closed is not None:
                _create_triage_job(conn, just_closed)
                closed.append(just_closed)
        return WindowAdmission(window, tuple(closed), admitted=True)

    @staticmethod
    def _fits_triage_with(
        conn: sqlite3.Connection, window: ConversationWindow, new_body: str
    ) -> bool:
        """Whether the window's messages plus `new_body` still fit one triage prompt."""
        bodies = [
            r[0]
            for r in conn.execute(
                "SELECT COALESCE(b.body, '') FROM window_events m JOIN source_events e"
                " ON e.owner_id = m.owner_id AND e.event_id = m.event_id"
                " LEFT JOIN source_bodies b ON b.owner_id = e.owner_id"
                " AND b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped'"
                " WHERE m.owner_id = ? AND m.window_id = ? ORDER BY m.position",
                (window.owner_id, window.window_id),
            )
        ]
        return window_fits_triage([*bodies, new_body])

    def close_due_windows(
        self, ctx: TrustedContext, now: datetime, limits: WindowLimits = _DEFAULT_LIMITS
    ) -> tuple[ConversationWindow, ...]:
        """Close the owner's open windows whose quiet or age deadline has passed at `now`.

        One transaction per window, re-checked inside it, so a concurrent admission that moved
        the deadline wins. `closed_at` is the policy deadline, not the tick time.
        """
        with self._db.reader() as conn:
            ids = [
                r["window_id"]
                for r in conn.execute(
                    "SELECT window_id FROM conversation_windows WHERE owner_id = ? AND state = ?"
                    " ORDER BY opened_at, window_id",
                    (ctx.owner_id, WindowState.OPEN.value),
                )
            ]
        closed: list[ConversationWindow] = []
        for window_id in ids:
            with self._db.writer.transaction() as conn:
                row = conn.execute(
                    "SELECT * FROM conversation_windows WHERE owner_id = ? AND window_id = ?"
                    " AND state = ?",
                    (ctx.owner_id, window_id, WindowState.OPEN.value),
                ).fetchone()
                if row is None:
                    continue
                window = _window_from_row(conn, row)
                reason = due_to_close(window, now, limits)
                deadline = close_deadline(window, limits)
                if reason is None or deadline is None:
                    continue
                done = close_window(window, reason, deadline[1])
                _update_window(conn, done)
                _create_triage_job(conn, done)
                closed.append(done)
        return tuple(closed)

    # --- event jobs ------------------------------------------------------------------------

    def process_event_jobs(
        self,
        ctx: TrustedContext,
        jobs: JobRepository,
        worker_id: str,
        now: datetime,
        lease_for: timedelta,
        limits: WindowLimits = _DEFAULT_LIMITS,
    ) -> tuple[Job, ...]:
        """Lease due `triage_source_event` jobs, admit each event to its window and complete
        the job. Deterministic: no model call. Returns the jobs it completed. Only event jobs
        are leased, so a window's triage job is never held by intake.
        """
        done: list[Job] = []
        while True:
            job = jobs.lease_next(
                ctx, worker_id, now, lease_for, kinds=(JobKind.TRIAGE_SOURCE_EVENT,)
            )
            if job is None:
                break
            if job.source_event_id is None:
                # An event job without its event cannot be admitted.
                done.append(jobs.complete(ctx, job.job_id, worker_id, JobState.FAILED, now))
                continue
            outcome = JobState.SUCCEEDED
            try:
                self.admit_event(ctx, job.source_event_id, limits)
            except PaError:
                outcome = JobState.FAILED
            done.append(jobs.complete(ctx, job.job_id, worker_id, outcome, now))
        return tuple(done)

    # --- reads -----------------------------------------------------------------------------

    def get_window(self, ctx: TrustedContext, window_id: str) -> ConversationWindow | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_windows WHERE owner_id = ? AND window_id = ?",
                (ctx.owner_id, window_id),
            ).fetchone()
            return None if row is None else _window_from_row(conn, row)

    def open_window(
        self, ctx: TrustedContext, connection_id: ConnectionId, resource_id: str
    ) -> ConversationWindow | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_windows WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id = ? AND state = ?",
                (ctx.owner_id, connection_id, resource_id, WindowState.OPEN.value),
            ).fetchone()
            return None if row is None else _window_from_row(conn, row)

    def closed_window_ending_with(
        self, ctx: TrustedContext, event_id: EventId
    ) -> ConversationWindow | None:
        """The owner's closed window whose last event is `event_id` (a triage job's source), or
        None. Reads the one membership row by its unique (owner, event) key, not every window."""
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT w.* FROM window_events m JOIN conversation_windows w"
                " ON w.owner_id = m.owner_id AND w.window_id = m.window_id"
                " WHERE m.owner_id = ? AND m.event_id = ? AND w.state = ?"
                " AND m.position = (SELECT MAX(position) FROM window_events"
                " WHERE window_id = m.window_id)",
                (ctx.owner_id, event_id, WindowState.CLOSED.value),
            ).fetchone()
            return None if row is None else _window_from_row(conn, row)

    def previous_closed_window(
        self, ctx: TrustedContext, window: ConversationWindow
    ) -> ConversationWindow | None:
        """The same chat's closed window that opened last before `window` (triage's lead-in), or
        None. The same answer as the window before this one in `list_windows`' order
        (`opened_at`, then rowid), found in SQL so only that one window's members are read. The
        rowid breaks a tie, because windows split from one burst can share `opened_at` (a virtual
        clock, a bulk import) and each must still see the one before it.

        There is no index on (connection, resource, opened_at), so the query still scans the
        owner's window rows; reading just one window's members is what removes the cost."""
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_windows WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id = ? AND state = ? AND (opened_at < ? OR (opened_at = ?"
                " AND rowid < (SELECT rowid FROM conversation_windows"
                " WHERE owner_id = ? AND window_id = ?)))"
                " ORDER BY opened_at DESC, rowid DESC LIMIT 1",
                (
                    ctx.owner_id,
                    window.connection_id,
                    window.resource_id,
                    WindowState.CLOSED.value,
                    to_text(window.opened_at),
                    to_text(window.opened_at),
                    ctx.owner_id,
                    window.window_id,
                ),
            ).fetchone()
            return None if row is None else _window_from_row(conn, row)

    def list_windows(
        self, ctx: TrustedContext, state: WindowState | None = None
    ) -> tuple[ConversationWindow, ...]:
        """The owner's windows in opening order, optionally only those in one state."""
        with self._db.reader() as conn:
            if state is None:
                rows = conn.execute(
                    "SELECT * FROM conversation_windows WHERE owner_id = ?"
                    " ORDER BY opened_at, rowid",
                    (ctx.owner_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM conversation_windows WHERE owner_id = ? AND state = ?"
                    " ORDER BY opened_at, rowid",
                    (ctx.owner_id, state.value),
                ).fetchall()
            return tuple(_window_from_row(conn, r) for r in rows)
