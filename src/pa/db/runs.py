"""Owner-scoped cumulative episodes and recorded triage runs over migration 003."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from pa.core.canonical import stable_key
from pa.core.ids import EpisodeId, JobId, RunId
from pa.core.models import (
    EpisodeBudget,
    RunOutcome,
    RunStatus,
    SourceEvent,
    TriageExtraction,
    TrustedContext,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.codec import from_text, to_text
from pa.db.connection import Database


def episode_id_for_job(job_id: JobId) -> EpisodeId:
    return EpisodeId("episode_" + stable_key("triage_episode", job_id)[7:39])


def episode_id_for_key(key: str) -> EpisodeId:
    """The episode of one keyed attempt (D6.7): its budget is its own, not its source job's."""
    return EpisodeId("episode_" + stable_key("keyed_episode", key)[7:39])


def _budget(row: sqlite3.Row) -> EpisodeBudget:
    return EpisodeBudget(
        episode_id=EpisodeId(row["episode_id"]),
        max_calls=row["max_calls"],
        max_active_ms=row["max_active_ms"],
        max_repairs=row["max_repairs"],
        calls_used=row["calls_used"],
        active_ms_used=row["active_ms_used"],
        repairs_used=row["repairs_used"],
        cancelled=bool(row["cancelled"]),
    )


class EpisodeRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, ctx: TrustedContext, episode_id: EpisodeId) -> EpisodeBudget | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM episodes WHERE owner_id = ? AND episode_id = ?",
                (ctx.owner_id, episode_id),
            ).fetchone()
        return None if row is None else _budget(row)

    def get_or_create(self, ctx: TrustedContext, job_id: JobId, now: datetime) -> EpisodeBudget:
        episode_id = episode_id_for_job(job_id)
        with self._db.writer.transaction() as conn:
            owned = conn.execute(
                "SELECT 1 FROM jobs WHERE owner_id = ? AND job_id = ?", (ctx.owner_id, job_id)
            ).fetchone()
            if owned is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "episode requires an owned job")
            conn.execute(
                "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms,"
                " max_repairs, calls_used, active_ms_used, repairs_used, cancelled,"
                " created_at, updated_at)"
                " VALUES (?, ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?) ON CONFLICT DO NOTHING",
                (episode_id, ctx.owner_id, to_text(now), to_text(now)),
            )
            row = conn.execute(
                "SELECT * FROM episodes WHERE owner_id = ? AND episode_id = ?",
                (ctx.owner_id, episode_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "episode belongs to another owner")
            conn.execute(
                "UPDATE jobs SET episode_id = ? WHERE owner_id = ? AND job_id = ?",
                (episode_id, ctx.owner_id, job_id),
            )
            return _budget(row)

    def get_or_create_keyed(self, ctx: TrustedContext, key: str, now: datetime) -> EpisodeBudget:
        """The episode for one request key, created on first use with the standard budget.

        A preparation attempt must not share the triage job's episode: a window with two
        obligations would otherwise exhaust one 8-call budget between them. No job row is
        touched; the episode belongs to the owner and is found again by the same key."""
        episode_id = episode_id_for_key(key)
        with self._db.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms,"
                " max_repairs, calls_used, active_ms_used, repairs_used, cancelled,"
                " created_at, updated_at)"
                " VALUES (?, ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?) ON CONFLICT DO NOTHING",
                (episode_id, ctx.owner_id, to_text(now), to_text(now)),
            )
            row = conn.execute(
                "SELECT * FROM episodes WHERE owner_id = ? AND episode_id = ?",
                (ctx.owner_id, episode_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "episode belongs to another owner")
            return _budget(row)

    @staticmethod
    def save_in(
        conn: sqlite3.Connection, ctx: TrustedContext, budget: EpisodeBudget, now: datetime
    ) -> None:
        cursor = conn.execute(
            "UPDATE episodes SET calls_used = ?, active_ms_used = ?, repairs_used = ?,"
            " cancelled = ?, updated_at = ? WHERE owner_id = ? AND episode_id = ?"
            " AND calls_used <= ? AND active_ms_used <= ? AND repairs_used <= ?"
            " AND cancelled <= ?",
            (
                budget.calls_used,
                budget.active_ms_used,
                budget.repairs_used,
                int(budget.cancelled),
                to_text(now),
                ctx.owner_id,
                budget.episode_id,
                budget.calls_used,
                budget.active_ms_used,
                budget.repairs_used,
                int(budget.cancelled),
            ),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "episode counters cannot move backwards")

    def save(self, ctx: TrustedContext, budget: EpisodeBudget, now: datetime) -> None:
        with self._db.writer.transaction() as conn:
            self.save_in(conn, ctx, budget, now)

    @staticmethod
    def release_call_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        episode_id: EpisodeId,
        reserved_calls: int,
        now: datetime,
    ) -> None:
        """Give back the one call that was reserved before a request that never left this
        machine (a refused connection). `save_in` forbids counters that move backwards because a
        charge is a fact; this is the one exception. It is a compare-and-set on the value the
        caller reserved (`reserved_calls`), so a counter that moved on is never decremented, and
        it touches nothing else: no active time was charged, and only a first call (never a
        repair) is ever given back."""
        cursor = conn.execute(
            "UPDATE episodes SET calls_used = calls_used - 1, updated_at = ?"
            " WHERE owner_id = ? AND episode_id = ? AND calls_used = ? AND calls_used >= 1",
            (to_text(now), ctx.owner_id, episode_id, reserved_calls),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "no reserved call to give back")


@dataclass(frozen=True, slots=True)
class RecordedRun:
    outcome: RunOutcome
    window_id: str | None
    output: TriageExtraction | None


def _record(row: sqlite3.Row) -> RecordedRun:
    failure = (
        None
        if row["failure_category"] is None
        else Failure(
            category=ErrorCategory(row["failure_category"]), message=row["failure_message"]
        )
    )
    outcome = RunOutcome(
        run_id=RunId(row["run_id"]),
        owner_id=row["owner_id"],
        episode_id=row["episode_id"],
        job_id=row["job_id"],
        status=RunStatus(row["status"]),
        model_id=row["model_id"],
        prompt_version=row["prompt_version"],
        skill_version=row["skill_version"],
        model_calls=row["model_calls"],
        started_at=from_text(row["started_at"]),
        ended_at=from_text(row["ended_at"]),
        failure=failure,
        failure_stage=row["failure_stage"],
        estimated_input_tokens=row["estimated_input_tokens"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
    )
    output = (
        None
        if row["output_json"] is None
        else TriageExtraction.model_validate_json(row["output_json"])
    )
    return RecordedRun(outcome, row["window_id"], output)


class RunRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def list_runs(self, ctx: TrustedContext) -> tuple[RecordedRun, ...]:
        with self._db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE owner_id = ? ORDER BY rowid", (ctx.owner_id,)
            ).fetchall()
        return tuple(_record(row) for row in rows)

    def last_stage(self, ctx: TrustedContext, job_id: str) -> str | None:
        """The `failure_stage` of the job's newest run, or None (no run, or no stage). For
        content-free reporting of how a window was read."""
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT failure_stage FROM runs WHERE owner_id = ? AND job_id = ?"
                " ORDER BY rowid DESC LIMIT 1",
                (ctx.owner_id, job_id),
            ).fetchone()
        return None if row is None else row["failure_stage"]

    def last_failure(self, ctx: TrustedContext, job_id: str) -> tuple[str, str | None] | None:
        """`(failure category, failure stage)` of the job's newest run, or None when it has no
        run or that run did not fail. Content-free: the category and the stage name only."""
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT failure_category, failure_stage FROM runs WHERE owner_id = ?"
                " AND job_id = ? ORDER BY rowid DESC LIMIT 1",
                (ctx.owner_id, job_id),
            ).fetchone()
        if row is None or row["failure_category"] is None:
            return None
        return str(row["failure_category"]), row["failure_stage"]

    def completed(
        self, ctx: TrustedContext, window_id: str, prompt_version: str, model_id: str
    ) -> RecordedRun | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM runs WHERE owner_id = ? AND window_id = ? AND prompt_version = ?"
                " AND model_id = ? AND status = 'completed' AND output_json IS NOT"
                " NULL ORDER BY rowid LIMIT 1",
                (ctx.owner_id, window_id, prompt_version, model_id),
            ).fetchone()
        return None if row is None else _record(row)

    @staticmethod
    def validate_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        job_id: JobId,
        worker_id: str,
        now: datetime,
        sources: tuple[SourceEvent, ...],
        *,
        require_lease: bool = True,
    ) -> bool:
        """Check the job, its connection and its evidence still stand; True when this worker also
        still holds the lease.

        `require_lease=False` tolerates a lapsed or taken-over lease on a job that is still
        leased (so not finished or cancelled): the caller keeps a validated answer for recovery
        and publishes nothing from it. Evidence, retraction and connection checks always apply."""
        job = conn.execute(
            "SELECT j.*, c.state AS connection_state, c.generation AS generation"
            " FROM jobs j LEFT JOIN connections c ON c.owner_id = j.owner_id AND"
            " c.connection_id = j.connection_id"
            " WHERE j.owner_id = ? AND j.job_id = ?",
            (ctx.owner_id, job_id),
        ).fetchone()
        if job is None or job["state"] != "leased":
            raise PaError(ErrorCategory.STALE_REVISION, "triage job lease is no longer held")
        held = job["lease_owner"] == worker_id and job["lease_until"] > to_text(now)
        if not held and require_lease:
            raise PaError(ErrorCategory.STALE_REVISION, "triage job lease is no longer held")
        if job["connection_state"] != "active" or job["generation"] != job["connection_generation"]:
            raise PaError(ErrorCategory.STALE_REVISION, "triage connection changed")
        for event in sources:
            row = conn.execute(
                "SELECT e.retention, e.content_hash, e.revision, b.body, EXISTS (SELECT 1 FROM"
                " source_retractions r WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)"
                " AS retracted FROM source_events e"
                " LEFT JOIN source_bodies b ON b.owner_id = e.owner_id AND"
                " b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped'"
                " WHERE e.owner_id = ? AND e.event_id = ?",
                (ctx.owner_id, event.event_id),
            ).fetchone()
            if row is not None and row["retracted"]:
                # The delete landed after the context was built: the result must not publish.
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "triage evidence was retracted by a delete"
                )
            if (
                row is None
                or row["retention"] != "retained"
                or row["body"] is None
                or row["content_hash"] != event.content_hash
                or row["revision"] != event.revision
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "triage evidence changed or was erased")
        return held

    def record(
        self,
        ctx: TrustedContext,
        outcome: RunOutcome,
        budget: EpisodeBudget,
        window_id: str | None,
        output: TriageExtraction | None,
        *,
        worker_id: str,
        sources: tuple[SourceEvent, ...] = (),
        keep_if_lease_lapsed: bool = False,
    ) -> bool:
        """Record one run; True when it was published under a lease this worker still holds.

        With `keep_if_lease_lapsed`, a completed run whose lease lapsed during the model call is
        still stored (its evidence is checked as usual) and False is returned: the caller must
        not link or complete the job, and the next worker reuses the stored answer instead of
        calling the model again, which the episode budget would refuse."""
        if outcome.owner_id != ctx.owner_id or outcome.episode_id != budget.episode_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "run scope does not match episode")
        with self._db.writer.transaction() as conn:
            return self.record_in(
                conn,
                ctx,
                outcome,
                budget,
                window_id,
                output,
                worker_id=worker_id,
                sources=sources,
                keep_if_lease_lapsed=keep_if_lease_lapsed,
            )

    def record_in(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        outcome: RunOutcome,
        budget: EpisodeBudget,
        window_id: str | None,
        output: TriageExtraction | None,
        *,
        worker_id: str,
        sources: tuple[SourceEvent, ...] = (),
        keep_if_lease_lapsed: bool = False,
    ) -> bool:
        """`record` inside the caller's transaction, so a run can be stored with the job and
        budget change it belongs to."""
        if outcome.owner_id != ctx.owner_id or outcome.episode_id != budget.episode_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "run scope does not match episode")
        held = True
        if outcome.status is RunStatus.COMPLETED and outcome.job_id is not None:
            held = self.validate_in(
                conn,
                ctx,
                outcome.job_id,
                worker_id,
                outcome.ended_at,
                sources,
                require_lease=not keep_if_lease_lapsed,
            )
        EpisodeRepository.save_in(conn, ctx, budget, outcome.ended_at)
        failure = outcome.failure
        conn.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, job_id, window_id, status,"
            " model_id, prompt_version, skill_version, model_calls, started_at,"
            " ended_at, failure_category,"
            " failure_message, failure_stage, estimated_input_tokens,"
            " input_tokens, output_tokens, output_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                outcome.run_id,
                ctx.owner_id,
                outcome.episode_id,
                outcome.job_id,
                window_id,
                outcome.status.value,
                outcome.model_id,
                outcome.prompt_version,
                outcome.skill_version,
                outcome.model_calls,
                to_text(outcome.started_at),
                to_text(outcome.ended_at),
                None if failure is None else failure.category.value,
                None if failure is None else failure.message,
                outcome.failure_stage,
                outcome.estimated_input_tokens,
                outcome.input_tokens,
                outcome.output_tokens,
                None if output is None else output.model_dump_json(),
            ),
        )
        return held
