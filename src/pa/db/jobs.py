"""Job repository: materialization from intake, leases and completion.

Intake and job creation are separate transactions (H-15): `record_source_event` never makes a
job, and `materialize_jobs` turns events past the owner's watermark into jobs, bounded by a
capacity, moving the watermark in the same transaction as the jobs it covers.

Routing by kind (AD-27 item 5, H-6): only a message, edit or email that is not retracted gets a
triage job, so the model never sees a delete, a calendar change or a revision of a deleted
object. A delete was retracted when it was recorded (`pa.ingest.retraction`); a calendar change
goes to the calendar projection (`pa.memory.calendar_projection`, D3.15) in the same transaction
that records its route. Every other event is still passed by the watermark, and `event_routes`
records where it went and why.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection
from datetime import datetime, timedelta

from pa.core.canonical import stable_key
from pa.core.ids import JobId, new_id
from pa.core.models import (
    ConnectionState,
    EventKind,
    Job,
    JobKind,
    JobState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import job_from_row, to_text
from pa.db.connection import Database

DEFAULT_CAPACITY = 1000
# Leases a job may take before it is failed instead of leased again: a job whose work kills the
# process would otherwise be leased after every restart for ever. Above the triage worker's own
# limit (`MAX_JOB_ATTEMPTS`, 20), which ends its window with a recorded failure first. Reminder
# jobs are exempt: they wait out a paused or busy owner channel by letting their lease expire
# (`pa.channel.notifications`), and their sends are capped by the notice's attempts.
MAX_LEASE_ATTEMPTS = 25
_LOG = logging.getLogger(__name__)
_FINISHING = frozenset({JobState.SUCCEEDED, JobState.FAILED})
# The kinds a model may read. Everything else is routed without a job.
# A watched site's records (AD-42) never go to triage: `project_site_event_in` writes the ledger.
SITE_PROVIDER = "browser_site"
ROUTE_REASON_SITE = "site_record"
_TRIAGE_KINDS = frozenset({EventKind.MESSAGE.value, EventKind.EDIT.value, EventKind.EMAIL.value})
ROUTE_REASON_RETRACTED = "retracted"
ROUTE_REASON_DELETE = "retracted_at_intake"
ROUTE_REASON_REFUSED_DELETE = "delete_not_by_author"
ROUTE_REASON_UNCHANGED = "unchanged_content"


class JobRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- materialization -------------------------------------------------------------------

    def materialize_jobs(
        self, ctx: TrustedContext, now: datetime, capacity: int = DEFAULT_CAPACITY
    ) -> tuple[Job, ...]:
        """Create triage jobs, in intake order, for events past the owner's watermark.

        Only `message`, `edit` and `email` events that are not retracted get a job. A `delete`
        was already retracted at intake; a `calendar_change` is projected into `calendar_slots`
        in this same transaction (busy and free time, no event text). Neither calls a model. The
        watermark passes every event, and `event_routes` keeps the route and the reason (for a
        calendar change: projected, superseded by a newer head, unprojectable, ...).

        Stops at the first event that needs a runnable triage job once the owner has `capacity`
        pending-or-leased jobs, so a burst of intake waits as events, not as an unbounded queue.
        Routes that create no such job (calendar projection, retraction, skips) never wait on it.
        An event whose connection moved on since intake (paused, revoked, newer generation) gets a
        cancelled job: the work is recorded as never
        runnable, and the watermark can still pass it. Returns the jobs created.
        """
        if capacity < 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "capacity must be at least 1")
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            # A connection that is active again at a newer generation gets its calendar slots
            # back from the source heads (the projection's own rule; no model, no I/O).
            from pa.memory.calendar_projection import rebuild_stale_in

            rebuild_stale_in(conn, ctx.owner_id, now)
            active = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE owner_id = ? AND state IN (?, ?)",
                (ctx.owner_id, JobState.PENDING.value, JobState.LEASED.value),
            ).fetchone()[0]
            room = capacity - active
            events = conn.execute(
                "SELECT e.seq, e.event_id, e.event_kind, e.connection_id,"
                " e.connection_generation, e.provider_id, e.revision, c.state AS conn_state,"
                " c.provider AS provider,"
                " c.generation AS conn_generation, EXISTS (SELECT 1 FROM source_retractions r"
                " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id) AS retracted,"
                " EXISTS (SELECT 1 FROM refused_deletes f WHERE f.owner_id = e.owner_id"
                " AND f.event_id = e.event_id) AS refused,"
                # The same text and flags as a live earlier revision of the object: nothing for the
                # model to read again (a second selected label, a rebuild after a re-add).
                " EXISTS (SELECT 1 FROM source_events p WHERE p.owner_id = e.owner_id"
                " AND p.connection_id = e.connection_id AND p.provider_id = e.provider_id"
                " AND p.seq < e.seq AND p.event_kind <> 'delete'"
                " AND p.content_hash = e.content_hash AND p.from_me = e.from_me"
                " AND p.forwarded = e.forwarded"
                " AND p.quoted_message_id IS e.quoted_message_id"
                " AND NOT EXISTS (SELECT 1 FROM source_retractions q WHERE q.owner_id = p.owner_id"
                " AND q.event_id = p.event_id)) AS unchanged"
                " FROM source_events e JOIN connections c"
                " ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
                " WHERE e.owner_id = ? AND e.seq > ?"
                " ORDER BY e.seq LIMIT ?",
                (ctx.owner_id, self._watermark(conn, ctx), capacity),
            ).fetchall()
            if not events:
                return ()
            created: list[Job] = []
            last_seq: int | None = None
            for ev in events:
                route, reason = self._route(ev)
                runnable = (
                    ev["conn_state"] == ConnectionState.ACTIVE.value
                    and ev["conn_generation"] == ev["connection_generation"]
                )
                if route == "triage" and runnable and room <= 0:
                    break  # the watermark stays before this row, so it is never skipped
                if route == "skipped" and reason == ROUTE_REASON_SITE:
                    # A watched site's deadline is typed already: code projects it, no model
                    # (AD-42). Imported here for the same cycle as the calendar projection.
                    from pa.obligations.site_deadlines import project_site_event_in

                    reason = project_site_event_in(conn, ctx.owner_id, ev["event_id"], now)
                if route == "calendar":
                    # Imported here: pa.memory imports the stores, which import this module.
                    from pa.memory.calendar_projection import project_event_in

                    reason = project_event_in(conn, ctx.owner_id, ev["event_id"], now)
                conn.execute(
                    "INSERT OR IGNORE INTO event_routes (owner_id, event_id, route, reason,"
                    " routed_at) VALUES (?, ?, ?, ?, ?)",
                    (ctx.owner_id, ev["event_id"], route, reason, stamp),
                )
                last_seq = ev["seq"]
                if route != "triage":
                    continue
                job = Job(
                    job_id=JobId(new_id("job")),
                    owner_id=ctx.owner_id,
                    kind=JobKind.TRIAGE_SOURCE_EVENT,
                    dedupe_key=stable_key(
                        JobKind.TRIAGE_SOURCE_EVENT,
                        ctx.owner_id,
                        ev["connection_id"],
                        ev["provider_id"],
                        ev["revision"],
                    ),
                    source_event_id=ev["event_id"],
                    connection_id=ev["connection_id"],
                    connection_generation=ev["connection_generation"],
                    run_at=now,
                    state=JobState.PENDING if runnable else JobState.CANCELLED,
                    created_at=now,
                )
                if self.insert_job(conn, job):
                    created.append(job)
                    room -= int(runnable)
            if last_seq is None:
                return ()
            conn.execute(
                "INSERT INTO job_watermarks (owner_id, last_event_seq, updated_at)"
                " VALUES (?, ?, ?) ON CONFLICT (owner_id) DO UPDATE SET"
                " last_event_seq = excluded.last_event_seq, updated_at = excluded.updated_at",
                (ctx.owner_id, last_seq, stamp),
            )
        return tuple(created)

    @staticmethod
    def _route(event: sqlite3.Row) -> tuple[str, str | None]:
        """(route, reason) for one event row, from stored facts only."""
        kind = event["event_kind"]
        if kind == EventKind.DELETE.value:
            if event["refused"]:
                return "skipped", ROUTE_REASON_REFUSED_DELETE
            return "retraction", ROUTE_REASON_DELETE
        if kind == EventKind.CALENDAR_CHANGE.value:
            return "calendar", None  # the reason is the projection's outcome, set by the caller
        if event["provider"] == SITE_PROVIDER:
            # Before the unchanged gate: a deadline moved back to an earlier date has the content
            # of an older revision but must still revise the obligation (the projection compares).
            return "skipped", ROUTE_REASON_SITE  # replaced by the projection's outcome
        if kind in _TRIAGE_KINDS and event["retracted"]:
            return "skipped", ROUTE_REASON_RETRACTED
        if kind in _TRIAGE_KINDS and event["unchanged"]:
            return "skipped", ROUTE_REASON_UNCHANGED
        return "triage", None

    @staticmethod
    def insert_job(conn: sqlite3.Connection, job: Job) -> bool:
        """Insert one job inside the caller's write transaction; False when its dedupe key
        already exists (nothing is duplicated). Other repositories that create jobs (windows)
        call this instead of writing their own INSERT."""
        cursor = conn.execute(
            "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, source_event_id,"
            " connection_id, connection_generation, run_at, state, lease_owner, lease_until,"
            " attempt, episode_id, obligation_id, obligation_revision, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?)"
            " ON CONFLICT (owner_id, dedupe_key) DO NOTHING",
            (
                job.job_id,
                job.owner_id,
                job.kind.value,
                job.dedupe_key,
                job.source_event_id,
                job.connection_id,
                job.connection_generation,
                to_text(job.run_at),
                job.state.value,
                job.attempt,
                job.episode_id,
                job.obligation_id,
                job.obligation_revision,
                to_text(job.created_at),
            ),
        )
        return cursor.rowcount == 1

    @staticmethod
    def _watermark(conn: sqlite3.Connection, ctx: TrustedContext) -> int:
        row = conn.execute(
            "SELECT last_event_seq FROM job_watermarks WHERE owner_id = ?", (ctx.owner_id,)
        ).fetchone()
        return 0 if row is None else row["last_event_seq"]

    def watermark(self, ctx: TrustedContext) -> int:
        with self._db.reader() as conn:
            return self._watermark(conn, ctx)

    # --- leases ----------------------------------------------------------------------------

    def lease_next(
        self,
        ctx: TrustedContext,
        worker_id: str,
        now: datetime,
        lease_for: timedelta,
        kinds: Collection[JobKind] | None = None,
    ) -> Job | None:
        """Lease the oldest due job: pending with `run_at <= now`, or leased with an expired
        lease. A job whose connection moved on (older generation, or no longer active) is
        cancelled instead of handed out. `kinds` limits the lease to the job kinds a worker
        handles, so one worker never holds another's job. Returns None when nothing is due."""
        if kinds is not None and not kinds:
            raise PaError(ErrorCategory.INVALID_INPUT, "kinds, when given, cannot be empty")
        if not worker_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "worker_id is empty")
        if lease_for <= timedelta(0):
            raise PaError(ErrorCategory.INVALID_INPUT, "lease_for must be positive")
        stamp = to_text(now)
        until = to_text(now + lease_for)
        with self._db.writer.transaction() as conn:
            while True:
                row = self._oldest_due(conn, ctx, stamp, kinds)
                if row is None:
                    return None
                if self._connection_moved_on(conn, row):
                    conn.execute(
                        "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
                        " WHERE job_id = ?",
                        (JobState.CANCELLED.value, row["job_id"]),
                    )
                    continue
                if (
                    row["attempt"] >= MAX_LEASE_ATTEMPTS
                    and row["kind"] != JobKind.OBLIGATION_REMINDER.value
                ):
                    conn.execute(
                        "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
                        " WHERE job_id = ?",
                        (JobState.FAILED.value, row["job_id"]),
                    )
                    _LOG.warning(
                        "a %s job was failed after %d leases (%s)",
                        row["kind"],
                        row["attempt"],
                        ErrorCategory.BUDGET_EXHAUSTED.value,
                    )
                    continue
                conn.execute(
                    "UPDATE jobs SET state = ?, lease_owner = ?, lease_until = ?,"
                    " attempt = attempt + 1 WHERE job_id = ?",
                    (JobState.LEASED.value, worker_id, until, row["job_id"]),
                )
                leased = conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (row["job_id"],)
                ).fetchone()
                return job_from_row(leased)

    @staticmethod
    def _oldest_due(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        stamp: str,
        kinds: Collection[JobKind] | None,
    ) -> sqlite3.Row | None:
        # Two indexed lookups instead of one OR query, which would scan every finished job.
        # The kind filter is placeholders only; the values are bound parameters.
        names = sorted(JobKind(k).value for k in kinds) if kinds is not None else []
        kind_sql = f" AND kind IN ({', '.join('?' * len(names))})" if names else ""
        pending = conn.execute(
            "SELECT rowid AS rid, * FROM jobs WHERE owner_id = ? AND state = ? AND run_at <= ?"  # noqa: S608 - kind_sql holds only "?" placeholders
            + kind_sql
            + " ORDER BY run_at, rowid LIMIT 1",
            (ctx.owner_id, JobState.PENDING.value, stamp, *names),
        ).fetchone()
        expired = conn.execute(
            "SELECT rowid AS rid, * FROM jobs WHERE owner_id = ? AND state = ?"  # noqa: S608 - kind_sql holds only "?" placeholders
            " AND lease_until <= ?" + kind_sql + " ORDER BY run_at, rowid LIMIT 1",
            (ctx.owner_id, JobState.LEASED.value, stamp, *names),
        ).fetchone()
        candidates = [r for r in (pending, expired) if r is not None]
        if not candidates:
            return None
        return min(candidates, key=lambda r: (r["run_at"], r["rid"]))

    @staticmethod
    def _connection_moved_on(conn: sqlite3.Connection, job: sqlite3.Row) -> bool:
        if job["connection_id"] is None:
            return False
        current = conn.execute(
            "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (job["owner_id"], job["connection_id"]),
        ).fetchone()
        return (
            current is None
            or current["state"] != ConnectionState.ACTIVE.value
            or job["connection_generation"] is None
            or current["generation"] > job["connection_generation"]
        )

    def complete(
        self,
        ctx: TrustedContext,
        job_id: JobId,
        worker_id: str,
        outcome: JobState,
        now: datetime,
    ) -> Job:
        """Finish a job as succeeded or failed, only if `worker_id` still holds an unexpired
        lease (compare-and-set). Otherwise STALE_REVISION: another worker may own it now.
        Touches the jobs table only; a finished job never closes an obligation."""
        if outcome not in _FINISHING:
            raise PaError(ErrorCategory.INVALID_INPUT, "outcome must be succeeded or failed")
        with self._db.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
                " WHERE job_id = ? AND owner_id = ? AND state = ? AND lease_owner = ?"
                " AND lease_until > ?",
                (
                    outcome.value,
                    job_id,
                    ctx.owner_id,
                    JobState.LEASED.value,
                    worker_id,
                    to_text(now),
                ),
            )
            if cursor.rowcount != 1:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "job is not leased to this worker any more"
                )
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return job_from_row(row)

    @staticmethod
    def defer_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        job_id: JobId,
        worker_id: str,
        run_at: datetime,
        now: datetime,
        *,
        uncounted: bool = False,
    ) -> Job:
        """Hand a leased job back as pending, due at `run_at`, for work that could not start (the
        local model was not reachable). Same compare-and-set as `complete`: only the unexpired
        lease holder may do it, otherwise STALE_REVISION. The attempt count stays, so the caller
        can scale its backoff by it. Runs in the caller's transaction so the job and the
        budget it gives back move together.

        `uncounted` takes this lease out of the count again: the hosted model refused before
        any inference (AD-34), which says nothing about this job, so it must not bring the
        job nearer to the attempt limit that ends it."""
        cursor = conn.execute(
            "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL, run_at = ?,"
            " attempt = MAX(attempt - ?, 0)"
            " WHERE job_id = ? AND owner_id = ? AND state = ? AND lease_owner = ?"
            " AND lease_until > ?",
            (
                JobState.PENDING.value,
                to_text(run_at),
                1 if uncounted else 0,
                job_id,
                ctx.owner_id,
                JobState.LEASED.value,
                worker_id,
                to_text(now),
            ),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "job is not leased to this worker any more")
        return job_from_row(
            conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        )

    def requeue_failed_by_last_run(
        self,
        ctx: TrustedContext,
        now: datetime,
        kind: JobKind,
        *,
        stage: str,
        message: str,
    ) -> int:
        """Put failed jobs of `kind` back to pending when the LAST run recorded for the job is a
        budget failure that made no model call, with exactly this `stage` and `message`. Returns
        how many.

        This is the one-time retry for a failure that a later rule would no longer cause (a
        window too large for the old fit). It cannot loop: the retry records a newer run, which
        is no longer the old pair, so the job is not selected again. The queue state changes in
        one statement; the attempt count and the job's episode (no call was ever charged) stay.
        """
        with self._db.writer.transaction() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL, run_at = ?"
                " WHERE owner_id = ? AND kind = ? AND state = ?"
                " AND EXISTS (SELECT 1 FROM runs r WHERE r.owner_id = jobs.owner_id"
                " AND r.job_id = jobs.job_id AND r.status = 'budget_exhausted'"
                " AND r.model_calls = 0 AND r.failure_stage = ? AND r.failure_message = ?"
                " AND r.rowid = (SELECT MAX(x.rowid) FROM runs x WHERE x.owner_id = r.owner_id"
                " AND x.job_id = r.job_id))",
                (
                    JobState.PENDING.value,
                    to_text(now),
                    ctx.owner_id,
                    kind.value,
                    JobState.FAILED.value,
                    stage,
                    message,
                ),
            )
            return cursor.rowcount

    # --- reads -----------------------------------------------------------------------------

    def get_job(self, ctx: TrustedContext, job_id: JobId) -> Job | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE owner_id = ? AND job_id = ?", (ctx.owner_id, job_id)
            ).fetchone()
        return None if row is None else job_from_row(row)

    def list_jobs(self, ctx: TrustedContext, state: JobState | None = None) -> tuple[Job, ...]:
        """The owner's jobs in creation order, optionally only those in one state."""
        with self._db.reader() as conn:
            if state is None:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE owner_id = ? ORDER BY rowid", (ctx.owner_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE owner_id = ? AND state = ? ORDER BY rowid",
                    (ctx.owner_id, state.value),
                ).fetchall()
        return tuple(job_from_row(row) for row in rows)
