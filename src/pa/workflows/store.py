"""The owner-scoped, versioned workflow store (AD-25).

Versions are immutable. The payload hash is computed here from the validated definition, never
taken from a caller, and recomputed on every load: a row whose stored hash no longer matches its
definition is refused (`verifier_failed`), as is an approval that names a different hash than the
one stored. Approval binds the exact payload the owner was shown. Another owner's workflow is
indistinguishable from a missing one. Callers are trusted runtime code; no model-facing entry
point exists here (H-3).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.canonical import canonical_json, payload_hash
from pa.core.clock import Clock
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.codec import from_text, opt_from_text, to_text
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.workflows.model import (
    FingerprintState,
    LadderOutcomeKind,
    LadderRecord,
    Rung,
    Workflow,
    WorkflowRole,
    WorkflowRunResult,
    WorkflowState,
    parse_workflow,
    validate_workflow,
)
from pa.workflows.trace import DiscoveryRecord

_TRUSTED = frozenset(
    {TrustedChannel.WORKER, TrustedChannel.OWNER_CHAT, TrustedChannel.CLI, TrustedChannel.FIXTURE}
)


def _require_trusted(ctx: TrustedContext) -> None:
    if not isinstance(ctx, TrustedContext) or ctx.channel not in _TRUSTED:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "a trusted context is required")
    if ctx.channel is TrustedChannel.FIXTURE and ctx.mode is not RuntimeMode.FIXTURE:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the fixture channel needs fixture mode")


@dataclass(frozen=True, slots=True)
class StoredWorkflow:
    workflow: Workflow
    state: WorkflowState
    payload_hash: str
    created_at: datetime
    approved_at: datetime | None
    retired_at: datetime | None


class ArchiveVerdict(StrEnum):
    """What the curator's archive did to one version. Only the first three change the store."""

    ARCHIVED_UNUSED = "archived_unused"  # approved, never ran since approval
    ARCHIVED_STALE = "archived_stale"  # approved, last ran before the cutoff
    ARCHIVED_CANDIDATE = "archived_candidate"  # a candidate nobody approved in time
    KEPT_ACTIVE = "kept_active"
    KEPT_IN_USE = "kept_in_use"  # an approved workflow still uses this fragment
    KEPT_CHANGED = "kept_changed"  # the version moved since the curator looked


@dataclass(frozen=True, slots=True)
class StoredRun:
    run_id: str
    workflow_id: str
    version: int
    stop: str
    failure_category: str | None
    steps_executed: int
    records_extracted: int
    records_dropped: int
    drift_steps: int
    model_calls: int
    step_outcomes_json: str
    started_at: datetime


@dataclass(frozen=True, slots=True)
class StoredDiscovery:
    """One stored discovery trace. `steps_json` and `hosts_json` are content-free."""

    trace_id: str
    site_key: str
    task_family: str
    host: str
    route_kind: str | None
    outcome: str
    failure_category: str | None
    trace_hash: str | None
    steps_json: str
    hosts_json: str
    request_count: int
    non_get_requests: int
    locators_flagged: int
    labeller_calls: int
    input_tokens: int
    output_tokens: int
    elapsed_ms: int
    candidate_workflow_id: str | None
    candidate_version: int | None
    candidate_hash: str | None


MAX_SNAPSHOT_BYTES = 20_000  # the table's own check; a larger region is not kept
MAX_SNAPSHOT_LINES = 300
SNAPSHOT_RUNS_KEPT = 20  # newest runs per workflow version that keep their regions


@dataclass(frozen=True, slots=True)
class StoredRegion:
    """One step's region as a run saw it. `fingerprint_state` says whether it matched the
    version's fingerprint then, so the last matching region is the baseline for what changed."""

    run_id: str
    step_index: int
    fingerprint_state: FingerprintState
    region: str
    captured_at: datetime


def _keepable(region: str) -> bool:
    return (
        0 < len(region.encode("utf-8")) <= MAX_SNAPSHOT_BYTES
        and region.count("\n") < MAX_SNAPSHOT_LINES
    )


class WorkflowStore:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    # --- writes -------------------------------------------------------------------------------

    def save_candidate(self, ctx: TrustedContext, workflow: Workflow) -> StoredWorkflow:
        """Validate and store a new immutable candidate version; it cannot run until approved."""
        _require_trusted(ctx)
        workflow = parse_workflow(workflow.model_dump(mode="json"))
        digest = payload_hash(workflow)
        now = to_text(self._clock.now())
        try:
            with self._store.writer.transaction() as conn:
                if workflow.parent_version is not None:
                    parent = conn.execute(
                        "SELECT 1 FROM workflows WHERE owner_id = ? AND workflow_id = ?"
                        " AND version = ?",
                        (ctx.owner_id, workflow.workflow_id, workflow.parent_version),
                    ).fetchone()
                    if parent is None:
                        raise PaError(ErrorCategory.INVALID_INPUT, "the parent version is unknown")
                conn.execute(
                    "INSERT INTO workflows (owner_id, workflow_id, version, role, task_family,"
                    " site_key, state, definition_json, payload_hash, parent_version, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?, ?)",
                    (
                        ctx.owner_id,
                        workflow.workflow_id,
                        workflow.version,
                        workflow.role.value,
                        workflow.task_family,
                        workflow.site_key,
                        canonical_json(workflow).decode("utf-8"),
                        digest,
                        workflow.parent_version,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise PaError(
                    ErrorCategory.STALE_REVISION, "that workflow version already exists"
                ) from exc
            raise PaError(ErrorCategory.INVALID_INPUT, "workflow row violates the schema") from exc
        return self._must_get(ctx, workflow.workflow_id, workflow.version)

    def approve(
        self, ctx: TrustedContext, workflow_id: str, version: int, *, expected_hash: str
    ) -> StoredWorkflow:
        """Approve exactly the payload the owner saw, retiring any previously approved version."""
        require_owner_channel(ctx)
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            row = self._row_in(conn, ctx.owner_id, workflow_id, version)
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown workflow version")
            stored = _load(row)  # recomputes the hash and refuses a mismatch
            if stored.payload_hash != expected_hash:
                raise PaError(ErrorCategory.VERIFIER_FAILED, "approval names a different payload")
            if stored.state is not WorkflowState.CANDIDATE:
                raise PaError(ErrorCategory.STALE_REVISION, "only a candidate can be approved")
            newest = conn.execute(
                "SELECT max(version) FROM workflows WHERE owner_id = ? AND workflow_id = ?"
                " AND approved_at IS NOT NULL",
                (ctx.owner_id, workflow_id),
            ).fetchone()[0]
            if newest is not None and version < newest:
                # Approving an older candidate would roll the workflow back past a version the
                # owner already approved; a rollback is a new candidate, not a stale approval.
                raise PaError(
                    ErrorCategory.STALE_REVISION, "a newer version of this workflow was approved"
                )
            conn.execute(
                "UPDATE workflows SET state = 'retired', retired_at = ? WHERE owner_id = ?"
                " AND workflow_id = ? AND (state = 'approved' OR (state = 'candidate'"
                " AND version < ?))",
                (now, ctx.owner_id, workflow_id, version),
            )
            conn.execute(
                "UPDATE workflows SET state = 'approved', approved_at = ? WHERE owner_id = ?"
                " AND workflow_id = ? AND version = ?",
                (now, ctx.owner_id, workflow_id, version),
            )
            # The replaced versions are retired and never honed again: their regions go.
            conn.execute(
                "DELETE FROM workflow_step_snapshots WHERE owner_id = ? AND workflow_id = ?"
                " AND version < ?",
                (ctx.owner_id, workflow_id, version),
            )
        return self._must_get(ctx, workflow_id, version)

    def erase_snapshots(self, ctx: TrustedContext, workflow_id: str | None = None) -> int:
        """Delete the stored regions of one workflow, or of all this owner's workflows. The runs
        and versions stay (they are the audit trail and hold no page text). Returns the count."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            if workflow_id is None:
                done = conn.execute(
                    "DELETE FROM workflow_step_snapshots WHERE owner_id = ?", (ctx.owner_id,)
                )
            else:
                done = conn.execute(
                    "DELETE FROM workflow_step_snapshots WHERE owner_id = ? AND workflow_id = ?",
                    (ctx.owner_id, workflow_id),
                )
        return done.rowcount

    def regions(
        self, ctx: TrustedContext, workflow_id: str, version: int
    ) -> tuple[StoredRegion, ...]:
        """The kept regions of one version, oldest first."""
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT run_id, step_index, fingerprint_state, region, captured_at"
                " FROM workflow_step_snapshots WHERE owner_id = ? AND workflow_id = ?"
                " AND version = ? ORDER BY captured_at, rowid",
                (ctx.owner_id, workflow_id, version),
            ).fetchall()
        return tuple(
            StoredRegion(
                r["run_id"],
                r["step_index"],
                FingerprintState(r["fingerprint_state"]),
                r["region"],
                from_text(r["captured_at"]),
            )
            for r in rows
        )

    def record_attempt(self, ctx: TrustedContext, workflow_id: str, version: int) -> None:
        """Note that honing or healing looked at this version now (durable, content-free)."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO workflow_honing_attempts (owner_id, workflow_id, version,"
                " attempted_at) VALUES (?, ?, ?, ?)",
                (ctx.owner_id, workflow_id, version, to_text(self._clock.now())),
            )

    def last_attempts(self, ctx: TrustedContext) -> dict[tuple[str, int], datetime]:
        """The newest honing attempt of each version that has one."""
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT workflow_id, version, max(attempted_at) AS at"
                " FROM workflow_honing_attempts WHERE owner_id = ? GROUP BY workflow_id, version",
                (ctx.owner_id,),
            ).fetchall()
        return {(r["workflow_id"], r["version"]): from_text(r["at"]) for r in rows}

    def purge_snapshots_before(self, ctx: TrustedContext, cutoff: datetime) -> int:
        """Delete stored regions captured before `cutoff` (page text is not kept indefinitely)."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            done = conn.execute(
                "DELETE FROM workflow_step_snapshots WHERE owner_id = ? AND captured_at < ?",
                (ctx.owner_id, to_text(cutoff)),
            )
        return done.rowcount

    def retire(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        *,
        expected_state: WorkflowState | None = None,
    ) -> None:
        """Retire a version. With `expected_state`, only when it is still in that state: a
        Dismiss must not retire a version the owner approved in the meantime."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            row = self._row_in(conn, ctx.owner_id, workflow_id, version)
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown workflow version")
            if expected_state is not None and row["state"] != expected_state.value:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "the version is no longer in that state"
                )
            if row["state"] == WorkflowState.RETIRED.value:
                return
            conn.execute(
                "UPDATE workflows SET state = 'retired', retired_at = ? WHERE owner_id = ?"
                " AND workflow_id = ? AND version = ?",
                (to_text(self._clock.now()), ctx.owner_id, workflow_id, version),
            )
            _drop_snapshots(conn, ctx.owner_id, workflow_id, version)

    def archive_idle(
        self, ctx: TrustedContext, workflow_id: str, version: int, *, cutoff: datetime
    ) -> ArchiveVerdict:
        """Retire a candidate, or an approved version, that has seen no use since `cutoff`.

        This is the curator's only write (AD-25 item 6) and it only takes capability away: the
        row is retired, never deleted (the table's trigger forbids a delete anyway), and a
        retired version can always be proposed again as a new candidate. Staleness is judged
        inside the transaction, so a run recorded after the curator looked keeps the version.
        A fragment an approved workflow still uses is kept: retiring it would break that parent.
        """
        _require_trusted(ctx)
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            row = self._row_in(conn, ctx.owner_id, workflow_id, version)
            if row is None or row["state"] == WorkflowState.RETIRED.value:
                return ArchiveVerdict.KEPT_CHANGED
            if row["state"] == WorkflowState.CANDIDATE.value:
                if from_text(row["created_at"]) >= cutoff:
                    return ArchiveVerdict.KEPT_ACTIVE
                verdict = ArchiveVerdict.ARCHIVED_CANDIDATE
            else:
                last = conn.execute(
                    "SELECT max(started_at) FROM workflow_runs WHERE owner_id = ?"
                    " AND workflow_id = ? AND version = ?",
                    (ctx.owner_id, workflow_id, version),
                ).fetchone()[0]
                seen = from_text(last) if last is not None else None
                if (seen or from_text(row["approved_at"])) >= cutoff:
                    return ArchiveVerdict.KEPT_ACTIVE
                if row["role"] == WorkflowRole.FRAGMENT.value and _used_by_approved(
                    conn, ctx.owner_id, workflow_id
                ):
                    return ArchiveVerdict.KEPT_IN_USE
                verdict = (
                    ArchiveVerdict.ARCHIVED_UNUSED
                    if seen is None
                    else ArchiveVerdict.ARCHIVED_STALE
                )
            conn.execute(
                "UPDATE workflows SET state = 'retired', retired_at = ? WHERE owner_id = ?"
                " AND workflow_id = ? AND version = ?",
                (now, ctx.owner_id, workflow_id, version),
            )
            _drop_snapshots(conn, ctx.owner_id, workflow_id, version)
        return verdict

    def record_run(
        self,
        ctx: TrustedContext,
        result: WorkflowRunResult,
        regions: Mapping[int, tuple[str, FingerprintState]] | None = None,
    ) -> None:
        """Record a run and, in the same transaction, the regions its steps acted on. A region
        over the size cap is skipped (honing then sees no snapshot for that step), and only the
        newest `SNAPSHOT_RUNS_KEPT` runs of a version keep theirs."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO workflow_runs (owner_id, run_id, workflow_id, version, started_at,"
                " finished_at, stop, failure_category, steps_executed, records_extracted,"
                " records_dropped, drift_steps, model_calls, elapsed_ms, step_outcomes_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    result.run_id,
                    result.workflow_id,
                    result.version,
                    to_text(result.started_at),
                    to_text(result.finished_at),
                    result.stop.value,
                    result.failure.category.value if result.failure else None,
                    len(result.steps),
                    len(result.records) + len(result.items),
                    result.records_dropped,
                    len(result.drift_steps),
                    result.model_calls,
                    result.elapsed_ms,
                    canonical_json(result.steps).decode("utf-8"),
                ),
            )
            kept = {
                index: item
                for index, item in (regions or {}).items()
                if _keepable(item[0]) and item[1] is not FingerprintState.NOT_APPLICABLE
            }
            for index, (region, state) in sorted(kept.items()):
                conn.execute(
                    "INSERT INTO workflow_step_snapshots (owner_id, run_id, step_index,"
                    " workflow_id, version, fingerprint_state, region, captured_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ctx.owner_id,
                        result.run_id,
                        index,
                        result.workflow_id,
                        result.version,
                        state.value,
                        region,
                        to_text(result.finished_at),
                    ),
                )
            if kept:
                conn.execute(
                    "DELETE FROM workflow_step_snapshots WHERE owner_id = ? AND workflow_id = ?"
                    " AND version = ? AND run_id NOT IN (SELECT run_id FROM ("
                    "SELECT run_id, max(captured_at) AS at FROM workflow_step_snapshots"
                    " WHERE owner_id = ? AND workflow_id = ? AND version = ?"
                    " GROUP BY run_id ORDER BY at DESC, rowid DESC LIMIT ?))",
                    (
                        ctx.owner_id,
                        result.workflow_id,
                        result.version,
                        ctx.owner_id,
                        result.workflow_id,
                        result.version,
                        SNAPSHOT_RUNS_KEPT,
                    ),
                )

    # --- reads --------------------------------------------------------------------------------

    def get(self, ctx: TrustedContext, workflow_id: str, version: int) -> StoredWorkflow | None:
        """One version for the context's owner, or None. The hash is verified on the way out."""
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            row = self._row_in(conn, ctx.owner_id, workflow_id, version)
        return None if row is None else _load(row)

    def _must_get(self, ctx: TrustedContext, workflow_id: str, version: int) -> StoredWorkflow:
        stored = self.get(ctx, workflow_id, version)
        if stored is None:  # written in the transaction that just committed
            raise PaError(ErrorCategory.STALE_REVISION, "workflow version vanished")
        return stored

    def versions(self, ctx: TrustedContext, workflow_id: str) -> tuple[StoredWorkflow, ...]:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows WHERE owner_id = ? AND workflow_id = ? ORDER BY version",
                (ctx.owner_id, workflow_id),
            ).fetchall()
        return tuple(_load(row) for row in rows)

    def approved_for_family(
        self, ctx: TrustedContext, task_family: str, site_key: str | None = None
    ) -> tuple[StoredWorkflow, ...]:
        """Approved workflows (not fragments) of one family, for the cheapest-first ladder."""
        _require_trusted(ctx)
        sql = (
            "SELECT * FROM workflows WHERE owner_id = ? AND task_family = ? AND state = 'approved'"
            " AND role = 'workflow'"
        )
        args: list[str] = [ctx.owner_id, task_family]
        if site_key is not None:
            sql += " AND site_key = ?"
            args.append(site_key)
        with self._store.db.reader() as conn:
            rows = conn.execute(sql + " ORDER BY workflow_id", args).fetchall()
        return tuple(_load(row) for row in rows)

    def load_runnable(
        self, ctx: TrustedContext, workflow_id: str, *, role: WorkflowRole | None = None
    ) -> StoredWorkflow:
        """The approved version of a workflow for this owner, or a typed refusal.

        A missing workflow and another owner's workflow give the same `invalid_input`; a version
        that exists but is not approved gives `permission_denied`.
        """
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows WHERE owner_id = ? AND workflow_id = ?"
                " ORDER BY version DESC",
                (ctx.owner_id, workflow_id),
            ).fetchall()
        if not rows:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown workflow")
        approved = [row for row in rows if row["state"] == WorkflowState.APPROVED.value]
        if not approved:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "no approved version of this workflow")
        stored = _load(approved[0])
        if role is not None and stored.workflow.role is not role:
            raise PaError(ErrorCategory.INVALID_INPUT, f"that workflow is not a {role.value}")
        return stored

    def runs(self, ctx: TrustedContext, workflow_id: str) -> tuple[StoredRun, ...]:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_runs WHERE owner_id = ? AND workflow_id = ?"
                " ORDER BY started_at, rowid",
                (ctx.owner_id, workflow_id),
            ).fetchall()
        return tuple(
            StoredRun(
                run_id=row["run_id"],
                workflow_id=row["workflow_id"],
                version=row["version"],
                stop=row["stop"],
                failure_category=row["failure_category"],
                steps_executed=row["steps_executed"],
                records_extracted=row["records_extracted"],
                records_dropped=row["records_dropped"],
                drift_steps=row["drift_steps"],
                model_calls=row["model_calls"],
                step_outcomes_json=row["step_outcomes_json"],
                started_at=from_text(row["started_at"]),
            )
            for row in rows
        )

    def list_versions(self, ctx: TrustedContext) -> tuple[StoredWorkflow, ...]:
        """Every version this owner has, workflows and fragments, by id and version."""
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows WHERE owner_id = ? ORDER BY workflow_id, version",
                (ctx.owner_id,),
            ).fetchall()
        return tuple(_load(row) for row in rows)

    # --- discovery traces and ladder records (D5.6b) -------------------------------------------

    def record_discovery(self, ctx: TrustedContext, record: DiscoveryRecord) -> None:
        """Store the content-free trace of one discovery. A trace never changes."""
        _require_trusted(ctx)
        trace = record.trace
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO workflow_discovery_traces (owner_id, trace_id, site_key, task_family,"
                " host, route_kind, outcome, failure_category, trace_hash, steps_json, hosts_json,"
                " request_count, non_get_requests, locators_flagged, labeller_calls, input_tokens,"
                " output_tokens, elapsed_ms, candidate_workflow_id, candidate_version,"
                " candidate_hash,"
                " started_at, finished_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    record.trace_id,
                    trace.site_key,
                    trace.task_family,
                    trace.host,
                    trace.route_kind,
                    record.outcome,
                    record.failure.category.value if record.failure else None,
                    None if record.failure else trace.trace_hash,
                    canonical_json(trace.steps).decode("utf-8"),
                    canonical_json(trace.hosts_contacted).decode("utf-8"),
                    trace.request_count,
                    trace.non_get_requests,
                    trace.locators_flagged,
                    record.labeller_calls,
                    record.input_tokens,
                    record.output_tokens,
                    record.elapsed_ms,
                    record.candidate_workflow_id,
                    record.candidate_version,
                    record.candidate_hash,
                    to_text(record.started_at),
                    to_text(record.finished_at),
                ),
            )

    def discoveries(
        self, ctx: TrustedContext, site_key: str | None = None
    ) -> tuple[StoredDiscovery, ...]:
        _require_trusted(ctx)
        sql = "SELECT * FROM workflow_discovery_traces WHERE owner_id = ?"
        args: list[str] = [ctx.owner_id]
        if site_key is not None:
            sql += " AND site_key = ?"
            args.append(site_key)
        with self._store.db.reader() as conn:
            rows = conn.execute(sql + " ORDER BY started_at, rowid", args).fetchall()
        return tuple(
            StoredDiscovery(**{name: row[name] for name in StoredDiscovery.__slots__})
            for row in rows
        )

    def record_ladder(self, ctx: TrustedContext, record: LadderRecord) -> None:
        """Store the cost line of one request. It never changes."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO workflow_ladder_requests (owner_id, request_id, task_family, site_key,"
                " phrase_hash, phrase_length, search_hash, rungs_tried, final_rung, outcome,"
                " failure_category, workflow_id, workflow_version, candidate_workflow_id,"
                " candidate_version, candidate_hash, derived_from_id, derived_from_version,"
                " model_calls, input_tokens, output_tokens,"
                " elapsed_ms, records_returned, started_at, finished_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    ctx.owner_id,
                    record.request_id,
                    record.task_family,
                    record.site_key,
                    record.phrase_hash,
                    record.phrase_length,
                    record.search_hash,
                    ",".join(rung.value for rung in record.rungs_tried),
                    record.final_rung.value,
                    record.outcome.value,
                    record.failure.category.value if record.failure else None,
                    record.workflow_id,
                    record.workflow_version,
                    record.candidate_workflow_id,
                    record.candidate_version,
                    record.candidate_hash,
                    record.derived_from_id,
                    record.derived_from_version,
                    record.model_calls,
                    record.input_tokens,
                    record.output_tokens,
                    record.elapsed_ms,
                    record.records_returned,
                    to_text(record.started_at),
                    to_text(record.finished_at),
                ),
            )

    def record_origin(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        healed_steps: tuple[int, ...],
    ) -> None:
        """Note that this candidate was made by honing: 'healed' (with the steps that were
        re-labelled) or 'honed' (tightened only). Written once; a second call changes nothing."""
        _require_trusted(ctx)
        text = ",".join(str(index) for index in healed_steps)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO workflow_candidate_origins (owner_id, workflow_id, version,"
                " origin, healed_steps, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    workflow_id,
                    version,
                    "healed" if healed_steps else "honed",
                    text,
                    to_text(self._clock.now()),
                ),
            )

    def honed_origin(
        self, ctx: TrustedContext, workflow_id: str, version: int
    ) -> tuple[str, tuple[int, ...]] | None:
        """`("honed" | "healed", healed step indexes)` for a candidate honing made, else None."""
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT origin, healed_steps FROM workflow_candidate_origins WHERE owner_id = ?"
                " AND workflow_id = ? AND version = ?",
                (ctx.owner_id, workflow_id, version),
            ).fetchone()
        if row is None:
            return None
        steps = tuple(int(item) for item in row["healed_steps"].split(",") if item)
        return row["origin"], steps

    def origin(self, ctx: TrustedContext, workflow_id: str, version: int) -> str | None:
        """Where a version came from, for the approval page: honing (with the healed steps), a
        rung 2 re-parameterisation (with its source), or a discovery. None for a hand-authored
        or older version."""
        _require_trusted(ctx)
        honed = self.honed_origin(ctx, workflow_id, version)
        if honed is not None:
            kind, steps = honed
            stored = self.get(ctx, workflow_id, version)
            parent = None if stored is None else stored.workflow.parent_version
            if kind == "honed":
                return f"honed from version {parent}: ladders and fingerprints tightened"
            where = ", ".join(str(index + 1) for index in steps)
            return f"healed from version {parent}: step {where} re-labelled after the page changed"
        with self._store.db.reader() as conn:
            derived = conn.execute(
                "SELECT derived_from_id, derived_from_version FROM workflow_ladder_requests"
                " WHERE owner_id = ? AND candidate_workflow_id = ? AND candidate_version = ?"
                " AND derived_from_id IS NOT NULL ORDER BY started_at, rowid LIMIT 1",
                (ctx.owner_id, workflow_id, version),
            ).fetchone()
            if derived is not None:
                return (
                    f"reparameterised from {derived[0]} version {derived[1]}, "
                    "not yet tested on this site"
                )
            traced = conn.execute(
                "SELECT trace_id FROM workflow_discovery_traces WHERE owner_id = ?"
                " AND candidate_workflow_id = ? AND candidate_version = ?"
                " ORDER BY started_at, rowid LIMIT 1",
                (ctx.owner_id, workflow_id, version),
            ).fetchone()
        return None if traced is None else f"found by discovery (trace {traced[0]})"

    def ladder_requests(self, ctx: TrustedContext) -> tuple[LadderRecord, ...]:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_ladder_requests WHERE owner_id = ?"
                " ORDER BY started_at, rowid",
                (ctx.owner_id,),
            ).fetchall()
        return tuple(_ladder_from_row(row) for row in rows)

    @staticmethod
    def _row_in(
        conn: sqlite3.Connection, owner_id: OwnerId, workflow_id: str, version: int
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM workflows WHERE owner_id = ? AND workflow_id = ? AND version = ?",
            (owner_id, workflow_id, version),
        ).fetchone()
        return row


def _drop_snapshots(
    conn: sqlite3.Connection, owner_id: OwnerId, workflow_id: str, version: int
) -> None:
    """A retired version is never honed again, so its regions (page text) go with it."""
    conn.execute(
        "DELETE FROM workflow_step_snapshots WHERE owner_id = ? AND workflow_id = ?"
        " AND version = ?",
        (owner_id, workflow_id, version),
    )


def _used_by_approved(conn: sqlite3.Connection, owner_id: OwnerId, fragment_id: str) -> bool:
    for row in conn.execute(
        "SELECT definition_json FROM workflows WHERE owner_id = ? AND state = 'approved'"
        " AND role = 'workflow'",
        (owner_id,),
    ):
        steps = json.loads(row["definition_json"]).get("steps", [])
        if any(step.get("sub_workflow_id") == fragment_id for step in steps):
            return True
    return False


def _load(row: sqlite3.Row) -> StoredWorkflow:
    """Parse, validate and hash-check a stored row. Tampering is refused, never repaired."""
    workflow = parse_workflow(row["definition_json"])
    validate_workflow(workflow)
    if payload_hash(workflow) != row["payload_hash"]:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "workflow payload hash mismatch")
    if (
        workflow.workflow_id != row["workflow_id"]
        or workflow.version != row["version"]
        or workflow.role.value != row["role"]
        or workflow.task_family != row["task_family"]
        or workflow.site_key != row["site_key"]
        or workflow.parent_version != row["parent_version"]
    ):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "workflow row disagrees with its definition")
    return StoredWorkflow(
        workflow=workflow,
        state=WorkflowState(row["state"]),
        payload_hash=row["payload_hash"],
        created_at=from_text(row["created_at"]),
        approved_at=opt_from_text(row["approved_at"]),
        retired_at=opt_from_text(row["retired_at"]),
    )


def _ladder_from_row(row: sqlite3.Row) -> LadderRecord:
    failure = (
        None
        if row["failure_category"] is None
        else Failure(
            category=ErrorCategory(row["failure_category"]), message="recorded failure category"
        )
    )
    return LadderRecord(
        request_id=row["request_id"],
        task_family=row["task_family"],
        site_key=row["site_key"],
        phrase_hash=row["phrase_hash"],
        phrase_length=row["phrase_length"],
        search_hash=row["search_hash"],
        rungs_tried=tuple(Rung(name) for name in row["rungs_tried"].split(",")),
        final_rung=Rung(row["final_rung"]),
        outcome=LadderOutcomeKind(row["outcome"]),
        failure=failure,
        workflow_id=row["workflow_id"],
        workflow_version=row["workflow_version"],
        candidate_workflow_id=row["candidate_workflow_id"],
        candidate_version=row["candidate_version"],
        candidate_hash=row["candidate_hash"],
        derived_from_id=row["derived_from_id"],
        derived_from_version=row["derived_from_version"],
        model_calls=row["model_calls"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        elapsed_ms=row["elapsed_ms"],
        records_returned=row["records_returned"],
        started_at=from_text(row["started_at"]),
        finished_at=from_text(row["finished_at"]),
    )
