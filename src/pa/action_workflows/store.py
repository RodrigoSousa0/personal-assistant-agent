"""The action-workflow store (AD-35 section 3, D7.6a): immutable versions, a closed state machine
and the ledger, over migration 042.

Every method takes the `TrustedContext` and binds its `owner_id` in every statement, so a workflow
of another owner is never found, changed or counted. The store is synchronous like the other
stores; callers wrap it in the supervisor's `blocking` runner. Methods are short transactions with
no model, network or browser I/O inside.

What the store refuses, so that no caller has to remember it:

* an illegal state move, a stale payload hash or a version that is no longer in the state the caller
  saw (`stale_revision`, a compare-and-set on state and hash);
* `active` for a `changes` workflow unless the caller names `ActivationVia.OWNER_CODE` (the spent
  one-use app confirmation code, which only `channel/held_changes.py` is allowed to name), and
  `auto_reads` for anything but a `reads` workflow that the check passed (`permission_denied`);
* a second draft of a shape this owner already has in any state but `removed`, or one the owner
  removed in the last 30 days (`ShapeRefused`).

The same rules are CHECK constraints and triggers in the migration, so a second writer cannot break
them either.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from pydantic import Field, StrictInt

from pa.action_workflows.runner import RunMode, RunRecord, RunStatus
from pa.core.action_workflows import (
    LEGAL_TRANSITIONS,
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    EffectClass,
    HistoryActor,
    HistoryOp,
    ModelRole,
    SignalKind,
    StoredActionWorkflow,
    payload_hash_of,
)
from pa.core.canonical import canonical_json
from pa.core.clock import Clock, UtcDatetime
from pa.core.models import (
    OwnerInterface,
    Record,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, opt_from_text, to_text
from pa.db.store import Store

_LOG = logging.getLogger(__name__)

REMOVED_SHAPE_DAYS = 30
MIN_SOURCE_REF = 7
MAX_SOURCE_REF = 300
MAX_DETAIL_CHARS = 500
_OWNER_CHANNELS = frozenset({TrustedChannel.CLI, TrustedChannel.OWNER_CHAT, TrustedChannel.FIXTURE})


class ShapeStatus(StrEnum):
    NEW = "new"
    EXISTS = "exists"  # this owner has a workflow of the shape, in any state but `removed`
    REMOVED_RECENTLY = "removed_recently"  # removed in the last 30 days


class ShapeRefused(PaError):
    """`create_draft` refused a shape that is not new. `status` says which of the two."""

    def __init__(self, status: ShapeStatus) -> None:
        super().__init__(ErrorCategory.STALE_REVISION, f"not a new action shape ({status.value})")
        self.status = status


class ReviewState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class HistoryRow(Record):
    seq: StrictInt
    workflow_id: str
    version: StrictInt
    op: HistoryOp
    actor: HistoryActor
    interface: OwnerInterface | None
    reason_code: str
    at: UtcDatetime
    detail_text: str | None


class WorkflowSignal(Record):
    """Something that happened to a workflow that a review may weigh (AD-35 section 3.7). A repeat
    of the identical record is one row; a turn-less signal leaves `turn_id` empty."""

    workflow_id: str
    version: StrictInt = Field(ge=1)
    kind: SignalKind
    at: UtcDatetime
    turn_id: str = Field(default="", max_length=128)


class ReviewRecord(Record):
    workflow_id: str
    state: ReviewState
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None = None
    signal_count: StrictInt = Field(ge=0)


# --- the contract --------------------------------------------------------------------------------


class ActionWorkflowStore(Protocol):
    """What D7.6b, D7.6c and D7.6e call. `SqliteActionWorkflowStore` is the one implementation;
    tests of those slices may fake it against this Protocol."""

    def create_draft(
        self,
        ctx: TrustedContext,
        workflow: ActionWorkflow,
        trace_id: str,
        sources: Sequence[str],
    ) -> StoredActionWorkflow: ...

    def shape_status(self, ctx: TrustedContext, shape_hash: str) -> ShapeStatus: ...

    def get(
        self, ctx: TrustedContext, workflow_id: str, version: int | None = None
    ) -> StoredActionWorkflow | None: ...

    def list(
        self, ctx: TrustedContext, states: Collection[ActionWorkflowState] | None = None
    ) -> tuple[StoredActionWorkflow, ...]: ...

    def list_active(self, ctx: TrustedContext) -> tuple[StoredActionWorkflow, ...]: ...

    def set_state(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        to: ActionWorkflowState,
        expected_hash: str,
        via: ActivationVia | None = None,
        reason: str = "state_change",
        *,
        actor: HistoryActor | None = None,
        interface: OwnerInterface | None = None,
    ) -> StoredActionWorkflow: ...

    def new_version(
        self,
        ctx: TrustedContext,
        workflow: ActionWorkflow,
        parent_version: int,
        sources: Sequence[str],
    ) -> StoredActionWorkflow: ...

    def history(self, ctx: TrustedContext, workflow_id: str) -> tuple[HistoryRow, ...]: ...

    def last_actor_at(self, ctx: TrustedContext, actor: HistoryActor) -> datetime | None:
        """The time of the newest history row written by `actor`, or None (the curator's sweep
        marker: one query, whatever the number of workflows)."""
        ...

    def record_run(self, ctx: TrustedContext, run: RunRecord) -> bool: ...

    def runs(
        self, ctx: TrustedContext, workflow_id: str, limit: int = 20
    ) -> tuple[RunRecord, ...]: ...

    def record_signal(self, ctx: TrustedContext, signal: WorkflowSignal) -> bool: ...

    def signals(
        self, ctx: TrustedContext, workflow_id: str, since: datetime | None = None
    ) -> tuple[WorkflowSignal, ...]: ...

    def open_review(self, ctx: TrustedContext, workflow_id: str) -> ReviewRecord: ...

    def reviews(
        self, ctx: TrustedContext, *, open_only: bool = True
    ) -> tuple[ReviewRecord, ...]: ...

    def close_review(self, ctx: TrustedContext, workflow_id: str) -> bool: ...

    def set_pinned(self, ctx: TrustedContext, workflow_id: str, pinned: bool) -> None: ...

    def touch_used(self, ctx: TrustedContext, workflow_id: str, version: int) -> None: ...

    def record_model_call(self, ctx: TrustedContext, role: ModelRole, outcome: str) -> None: ...

    def model_calls_since(self, ctx: TrustedContext, role: ModelRole, since: datetime) -> int: ...


# --- helpers -------------------------------------------------------------------------------------


def _require_trusted(ctx: TrustedContext) -> None:
    if not isinstance(ctx, TrustedContext):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "a trusted context is required")
    if ctx.channel is TrustedChannel.FIXTURE and ctx.mode is not RuntimeMode.FIXTURE:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the fixture channel needs fixture mode")


def _require_owner_channel(ctx: TrustedContext) -> None:
    _require_trusted(ctx)
    if ctx.channel not in _OWNER_CHANNELS:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "this needs the owner's own channel")


def _check_sources(sources: Sequence[str]) -> tuple[str, ...]:
    refs = tuple(dict.fromkeys(sources))
    if not refs:
        raise PaError(ErrorCategory.INVALID_INPUT, "a workflow names the messages it came from")
    for ref in refs:
        if (
            not ref.startswith("event:")
            or not MIN_SOURCE_REF <= len(ref) <= MAX_SOURCE_REF
            or not ref.isprintable()
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "a source is an event: reference")
    return refs


def refuse_erased_sources(
    conn: sqlite3.Connection, ctx: TrustedContext, sources: Sequence[str]
) -> None:
    """A message erased or retracted meanwhile has already fired its erasure triggers, so a row
    derived from it now would never be erased. Refuse it (`stale_revision`). Deny by default: a
    reference that is not an existing event of this owner is refused too, because a row derived
    from nothing could never be erased with anything."""
    for ref in sources:
        event_id = ref.removeprefix("event:")
        row = conn.execute(
            "SELECT retention FROM source_events WHERE owner_id = ? AND event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
        gone = conn.execute(
            "SELECT 1 FROM source_retractions WHERE owner_id = ? AND event_id = ? LIMIT 1",
            (ctx.owner_id, event_id),
        ).fetchone()
        if row is None or row[0] == "erased" or gone is not None:
            raise PaError(ErrorCategory.STALE_REVISION, "a source message is missing or erased")


def _stored_rows(rows: Sequence[sqlite3.Row]) -> tuple[StoredActionWorkflow, ...]:
    """Every row that parses and matches its hash. A bad row is logged by exception class and
    left out: one corrupt row must not hide the owner's other workflows."""
    found: list[StoredActionWorkflow] = []
    for row in rows:
        try:
            found.append(_stored(row))
        except (PaError, ValueError) as exc:  # pydantic's ValidationError is a ValueError
            _LOG.warning("an action workflow row was skipped (%s)", type(exc).__name__)
    return tuple(found)


def _with_trace_sources(
    conn: sqlite3.Connection, ctx: TrustedContext, trace_id: str, refs: tuple[str, ...]
) -> tuple[str, ...]:
    """The caller's sources plus the ones the named trace derives from, so a caller that leaves
    the trace's own message out cannot make a workflow that outlives it."""
    rows = conn.execute(
        "SELECT source_ref FROM action_workflow_derivations"
        " WHERE owner_id = ? AND subject_kind = 'trace' AND subject_id = ?",
        (ctx.owner_id, trace_id),
    ).fetchall()
    return tuple(dict.fromkeys([*refs, *(r["source_ref"] for r in rows)]))


def _stored(row: sqlite3.Row) -> StoredActionWorkflow:
    """Parse one row and recompute its hash: a payload that no longer matches is refused."""
    workflow = ActionWorkflow.model_validate_json(row["definition_json"])
    digest = payload_hash_of(workflow)
    if digest != row["payload_hash"]:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "a stored workflow does not match its hash")
    return StoredActionWorkflow(
        workflow=workflow,
        state=ActionWorkflowState(row["state"]),
        payload_hash=digest,
        pinned=bool(row["pinned"]),
        created_at=from_text(row["created_at"]),
        activated_at=opt_from_text(row["activated_at"]),
        last_used_at=opt_from_text(row["last_used_at"]),
        removed_at=opt_from_text(row["removed_at"]),
        use_count=int(row["use_count"]),
        activated_via=None if row["activated_via"] is None else ActivationVia(row["activated_via"]),
    )


_OP_OF_MOVE: dict[tuple[ActionWorkflowState | None, ActionWorkflowState], HistoryOp] = {
    (None, ActionWorkflowState.CHECKED): HistoryOp.CHECK,
    (None, ActionWorkflowState.REJECTED): HistoryOp.REJECT,
    (None, ActionWorkflowState.ACTIVE): HistoryOp.ACTIVATE,
    (None, ActionWorkflowState.OFF): HistoryOp.DEACTIVATE,
    (None, ActionWorkflowState.STALE): HistoryOp.STALE,
    (None, ActionWorkflowState.SUPERSEDED): HistoryOp.SUPERSEDE,
    (None, ActionWorkflowState.ARCHIVED): HistoryOp.ARCHIVE,
    (None, ActionWorkflowState.REMOVED): HistoryOp.REMOVE,
    (ActionWorkflowState.ARCHIVED, ActionWorkflowState.CHECKED): HistoryOp.RESTORE,
}


_REASON_CODE = re.compile(r"[a-z_]{1,40}")


def _history(
    conn: sqlite3.Connection,
    owner_id: str,
    workflow_id: str,
    version: int,
    op: HistoryOp,
    actor: HistoryActor,
    reason: str,
    at: str,
    interface: OwnerInterface | None = None,
) -> None:
    # History rows outlive erasure, so a reason is a code and never free text.
    if _REASON_CODE.fullmatch(reason) is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "a reason code is 1 to 40 of a-z and _")
    conn.execute(
        "INSERT INTO action_workflow_history (owner_id, workflow_id, version, op, actor,"
        " interface, reason_code, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            owner_id,
            workflow_id,
            version,
            op.value,
            actor.value,
            None if interface is None else interface.value,
            reason,
            at,
        ),
    )


def _check_activation(
    ctx: TrustedContext, current: StoredActionWorkflow, via: ActivationVia | None
) -> ActivationVia:
    """Who may switch a workflow on, and how. The rule of AD-35 section 11.1."""
    if via is None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "switching on needs a named way")
    changes = current.workflow.effect_class is EffectClass.CHANGES
    if changes and via is not ActivationVia.OWNER_CODE:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "a workflow that changes things needs the owner's code"
        )
    if via is ActivationVia.AUTO_READS:
        if current.state is not ActionWorkflowState.CHECKED:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only a checked workflow comes on alone")
    else:
        _require_owner_channel(ctx)
    return via


# --- the SQLite store ----------------------------------------------------------------------------


class SqliteActionWorkflowStore:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    # --- reads -------------------------------------------------------------------------------

    def _read(self, sql: str, params: Sequence[object]) -> list[sqlite3.Row]:
        with self._store.db.reader() as conn:
            return conn.execute(sql, tuple(params)).fetchall()

    def shape_status(self, ctx: TrustedContext, shape_hash: str) -> ShapeStatus:
        _require_trusted(ctx)
        with self._store.db.reader() as conn:
            return self._shape_status(conn, ctx.owner_id, shape_hash)

    def _shape_status(
        self, conn: sqlite3.Connection, owner_id: str, shape_hash: str
    ) -> ShapeStatus:
        held = conn.execute(
            "SELECT 1 FROM action_workflows WHERE owner_id = ? AND shape_hash = ?"
            " AND state NOT IN ('removed', 'rejected', 'superseded') LIMIT 1",
            (owner_id, shape_hash),
        ).fetchone()
        if held is not None:
            return ShapeStatus.EXISTS
        # A removed, rejected or superseded shape is taken for 30 days only: the curator rejects
        # drafts nobody checked, and that must not close the shape for good.
        cutoff = to_text(self._clock.now() - timedelta(days=REMOVED_SHAPE_DAYS))
        recent = conn.execute(
            "SELECT 1 FROM action_workflow_removed_shapes WHERE owner_id = ? AND shape_hash = ?"
            " AND removed_at > ?"
            " UNION ALL SELECT 1 FROM action_workflow_history AS h JOIN action_workflows AS w"
            " ON w.owner_id = h.owner_id AND w.workflow_id = h.workflow_id"
            " AND w.version = h.version WHERE h.owner_id = ? AND w.shape_hash = ?"
            " AND h.op IN ('reject', 'supersede') AND h.at > ? LIMIT 1",
            (owner_id, shape_hash, cutoff, owner_id, shape_hash, cutoff),
        ).fetchone()
        return ShapeStatus.REMOVED_RECENTLY if recent is not None else ShapeStatus.NEW

    def get(
        self, ctx: TrustedContext, workflow_id: str, version: int | None = None
    ) -> StoredActionWorkflow | None:
        _require_trusted(ctx)
        if version is None:
            rows = self._read(
                "SELECT * FROM action_workflows WHERE owner_id = ? AND workflow_id = ?"
                " ORDER BY version DESC LIMIT 1",
                (ctx.owner_id, workflow_id),
            )
        else:
            rows = self._read(
                "SELECT * FROM action_workflows WHERE owner_id = ? AND workflow_id = ?"
                " AND version = ?",
                (ctx.owner_id, workflow_id, version),
            )
        return _stored(rows[0]) if rows else None

    def list(
        self, ctx: TrustedContext, states: Collection[ActionWorkflowState] | None = None
    ) -> tuple[StoredActionWorkflow, ...]:
        _require_trusted(ctx)
        if states is None:
            rows = self._read(
                "SELECT * FROM action_workflows WHERE owner_id = ?"
                " ORDER BY created_at, workflow_id, version",
                (ctx.owner_id,),
            )
        else:
            wanted = sorted({s.value for s in states})
            if not wanted:
                return ()
            marks = ", ".join("?" for _ in wanted)
            rows = self._read(
                "SELECT * FROM action_workflows WHERE owner_id = ?"  # noqa: S608 - marks only
                f" AND state IN ({marks}) ORDER BY created_at, workflow_id, version",
                (ctx.owner_id, *wanted),
            )
        return _stored_rows(rows)

    def list_active(self, ctx: TrustedContext) -> tuple[StoredActionWorkflow, ...]:
        return self.list(ctx, (ActionWorkflowState.ACTIVE,))

    def last_actor_at(self, ctx: TrustedContext, actor: HistoryActor) -> datetime | None:
        _require_trusted(ctx)
        (row,) = self._read(
            "SELECT max(at) AS at FROM action_workflow_history WHERE owner_id = ? AND actor = ?",
            (ctx.owner_id, actor.value),
        )
        return None if row["at"] is None else from_text(row["at"])

    def history(self, ctx: TrustedContext, workflow_id: str) -> tuple[HistoryRow, ...]:
        _require_trusted(ctx)
        rows = self._read(
            "SELECT * FROM action_workflow_history WHERE owner_id = ? AND workflow_id = ?"
            " ORDER BY seq",
            (ctx.owner_id, workflow_id),
        )
        return tuple(
            HistoryRow(
                seq=r["seq"],
                workflow_id=r["workflow_id"],
                version=r["version"],
                op=HistoryOp(r["op"]),
                actor=HistoryActor(r["actor"]),
                interface=None if r["interface"] is None else OwnerInterface(r["interface"]),
                reason_code=r["reason_code"],
                at=from_text(r["at"]),
                detail_text=r["detail_text"],
            )
            for r in rows
        )

    def runs(self, ctx: TrustedContext, workflow_id: str, limit: int = 20) -> tuple[RunRecord, ...]:
        _require_trusted(ctx)
        rows = self._read(
            "SELECT * FROM action_workflow_runs WHERE owner_id = ? AND workflow_id = ?"
            " ORDER BY at DESC, run_id LIMIT ?",
            (ctx.owner_id, workflow_id, max(1, min(limit, 200))),
        )
        return tuple(
            RunRecord(
                run_id=r["run_id"],
                workflow_id=r["workflow_id"],
                version=r["version"],
                turn_id=r["turn_id"],
                at=from_text(r["at"]),
                status=RunStatus(r["status"]),
                category=None if r["category"] is None else ErrorCategory(r["category"]),
                model_calls=r["model_calls"],
                mode=RunMode(r["mode"]),
            )
            for r in rows
        )

    def signals(
        self, ctx: TrustedContext, workflow_id: str, since: datetime | None = None
    ) -> tuple[WorkflowSignal, ...]:
        _require_trusted(ctx)
        rows = self._read(
            "SELECT * FROM action_workflow_signals WHERE owner_id = ? AND workflow_id = ?"
            " AND at >= ? ORDER BY seq",
            (ctx.owner_id, workflow_id, "" if since is None else to_text(since)),
        )
        return tuple(
            WorkflowSignal(
                workflow_id=r["workflow_id"],
                version=r["version"],
                kind=SignalKind(r["kind"]),
                at=from_text(r["at"]),
                turn_id=r["turn_id"],
            )
            for r in rows
        )

    def reviews(self, ctx: TrustedContext, *, open_only: bool = True) -> tuple[ReviewRecord, ...]:
        _require_trusted(ctx)
        only_open = " AND state = 'open'" if open_only else ""
        rows = self._read(
            "SELECT * FROM action_workflow_reviews WHERE owner_id = ?"  # noqa: S608 - fixed text
            f"{only_open} ORDER BY opened_at, workflow_id",
            (ctx.owner_id,),
        )
        return tuple(_review(r) for r in rows)

    def model_calls_since(self, ctx: TrustedContext, role: ModelRole, since: datetime) -> int:
        _require_trusted(ctx)
        rows = self._read(
            "SELECT count(*) AS n FROM action_workflow_model_calls WHERE owner_id = ? AND role = ?"
            " AND at >= ?",
            (ctx.owner_id, role.value, to_text(since)),
        )
        return int(rows[0]["n"])

    # --- writes ------------------------------------------------------------------------------

    def create_draft(
        self,
        ctx: TrustedContext,
        workflow: ActionWorkflow,
        trace_id: str,
        sources: Sequence[str],
    ) -> StoredActionWorkflow:
        """Store a new workflow as a draft, once per shape. The draft derives from `sources` (event
        references), so erasing one of them deletes it."""
        _require_trusted(ctx)
        refs = _check_sources(sources)
        if workflow.version != 1 or workflow.parent_version is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "a new workflow is version 1")
        if workflow.source_trace_id != trace_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "the workflow names another trace")
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            refs = _with_trace_sources(conn, ctx, trace_id, refs)
            refuse_erased_sources(conn, ctx, refs)
            status = self._shape_status(conn, ctx.owner_id, workflow.shape_hash)
            if status is not ShapeStatus.NEW:
                raise ShapeRefused(status)
            self._insert(conn, ctx, workflow, now)
            self._derive(conn, ctx.owner_id, workflow.workflow_id, refs)
            _history(
                conn,
                ctx.owner_id,
                workflow.workflow_id,
                1,
                HistoryOp.CREATE,
                HistoryActor.SYSTEM,
                "drafted",
                now,
            )
        return self._must_get(ctx, workflow.workflow_id, 1)

    def new_version(
        self,
        ctx: TrustedContext,
        workflow: ActionWorkflow,
        parent_version: int,
        sources: Sequence[str],
    ) -> StoredActionWorkflow:
        """Store the next version of a workflow as a draft. It goes through the check and the
        switch-on again, and a `changes` version always needs the owner's code."""
        _require_trusted(ctx)
        refs = _check_sources(sources)
        if workflow.parent_version != parent_version or workflow.version != parent_version + 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "a version follows its parent directly")
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            refs = _with_trace_sources(conn, ctx, workflow.source_trace_id, refs)
            refuse_erased_sources(conn, ctx, refs)
            newest = conn.execute(
                "SELECT version, state FROM action_workflows WHERE owner_id = ? AND workflow_id = ?"
                " ORDER BY version DESC LIMIT 1",
                (ctx.owner_id, workflow.workflow_id),
            ).fetchone()
            if newest is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow")
            if newest["version"] != parent_version:
                raise PaError(ErrorCategory.STALE_REVISION, "a newer version already exists")
            if newest["state"] in ("removed", "rejected"):
                raise PaError(ErrorCategory.STALE_REVISION, "that version is closed")
            self._insert(conn, ctx, workflow, now)
            self._derive(conn, ctx.owner_id, workflow.workflow_id, refs)
            _history(
                conn,
                ctx.owner_id,
                workflow.workflow_id,
                workflow.version,
                HistoryOp.VERSION,
                HistoryActor.SYSTEM,
                "new_version",
                now,
            )
        return self._must_get(ctx, workflow.workflow_id, workflow.version)

    def _insert(
        self, conn: sqlite3.Connection, ctx: TrustedContext, workflow: ActionWorkflow, now: str
    ) -> None:
        try:
            conn.execute(
                "INSERT INTO action_workflows (owner_id, workflow_id, version, state, shape_hash,"
                " effect_class, name, use_when, definition_json, payload_hash, parent_version,"
                " source_trace_id, created_at)"
                " VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    workflow.workflow_id,
                    workflow.version,
                    workflow.shape_hash,
                    workflow.effect_class.value,
                    workflow.name,
                    workflow.use_when,
                    canonical_json(workflow).decode("utf-8"),
                    payload_hash_of(workflow),
                    workflow.parent_version,
                    workflow.source_trace_id,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc) or "PRIMARY" in str(exc):
                raise PaError(
                    ErrorCategory.STALE_REVISION, "that workflow version already exists"
                ) from exc
            raise PaError(
                ErrorCategory.INVALID_INPUT, "the workflow row violates the schema"
            ) from exc

    @staticmethod
    def _derive(
        conn: sqlite3.Connection, owner_id: str, workflow_id: str, refs: Sequence[str]
    ) -> None:
        for ref in refs:
            conn.execute(
                "INSERT OR IGNORE INTO action_workflow_derivations"
                " (owner_id, subject_kind, subject_id, source_ref) VALUES (?, 'workflow', ?, ?)",
                (owner_id, workflow_id, ref),
            )

    def _must_get(
        self, ctx: TrustedContext, workflow_id: str, version: int
    ) -> StoredActionWorkflow:
        found = self.get(ctx, workflow_id, version)
        if found is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow version")
        return found

    def set_state(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        to: ActionWorkflowState,
        expected_hash: str,
        via: ActivationVia | None = None,
        reason: str = "state_change",
        *,
        actor: HistoryActor | None = None,
        interface: OwnerInterface | None = None,
    ) -> StoredActionWorkflow:
        """Move one version to `to`, compare-and-set on its state and the payload hash the caller
        saw. Switching on supersedes the workflow's other active version in the same transaction."""
        _require_trusted(ctx)
        if to is not ActionWorkflowState.ACTIVE and via is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "only switching on names a way")
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM action_workflows WHERE owner_id = ? AND workflow_id = ?"
                " AND version = ?",
                (ctx.owner_id, workflow_id, version),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow version")
            current = _stored(row)
            if current.payload_hash != expected_hash:
                raise PaError(
                    ErrorCategory.STALE_REVISION, "the workflow changed since it was seen"
                )
            if to not in LEGAL_TRANSITIONS[current.state]:
                raise PaError(
                    ErrorCategory.STALE_REVISION,
                    f"a {current.state.value} workflow cannot become {to.value}",
                )
            how = _check_activation(ctx, current, via) if to is ActionWorkflowState.ACTIVE else None
            who = actor or (
                {
                    ActivationVia.AUTO_READS: HistoryActor.CHECK,
                    ActivationVia.OWNER_COMMAND: HistoryActor.OWNER_COMMAND,
                    ActivationVia.OWNER_CODE: HistoryActor.OWNER_CODE,
                }[how]
                if how is not None
                else HistoryActor.SYSTEM
            )
            if to is ActionWorkflowState.ACTIVE:
                self._supersede_others(conn, ctx.owner_id, workflow_id, version, now)
            op = _OP_OF_MOVE.get((current.state, to)) or _OP_OF_MOVE[(None, to)]
            sets = ["state = ?"]
            params: list[object] = [to.value]
            if to is ActionWorkflowState.ACTIVE:
                sets += ["activated_at = ?", "activated_via = ?"]
                params += [now, None if how is None else how.value]
            if to is ActionWorkflowState.REMOVED:
                sets.append("removed_at = ?")
                params.append(now)
            try:
                moved = conn.execute(
                    f"UPDATE action_workflows SET {', '.join(sets)} WHERE owner_id = ?"  # noqa: S608
                    " AND workflow_id = ? AND version = ? AND state = ? AND payload_hash = ?",
                    (
                        *params,
                        ctx.owner_id,
                        workflow_id,
                        version,
                        current.state.value,
                        expected_hash,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED, "the store refused that move"
                ) from exc
            if moved.rowcount != 1:
                raise PaError(ErrorCategory.STALE_REVISION, "the workflow moved meanwhile")
            if to is ActionWorkflowState.REMOVED:
                conn.execute(
                    "INSERT INTO action_workflow_removed_shapes (owner_id, shape_hash, removed_at)"
                    " VALUES (?, ?, ?) ON CONFLICT (owner_id, shape_hash)"
                    " DO UPDATE SET removed_at = excluded.removed_at",
                    (ctx.owner_id, current.workflow.shape_hash, now),
                )
            _history(conn, ctx.owner_id, workflow_id, version, op, who, reason, now, interface)
        return self._must_get(ctx, workflow_id, version)

    @staticmethod
    def _supersede_others(
        conn: sqlite3.Connection, owner_id: str, workflow_id: str, version: int, now: str
    ) -> None:
        for other in conn.execute(
            "SELECT version FROM action_workflows WHERE owner_id = ? AND workflow_id = ?"
            " AND state = 'active' AND version <> ?",
            (owner_id, workflow_id, version),
        ).fetchall():
            conn.execute(
                "UPDATE action_workflows SET state = 'superseded' WHERE owner_id = ?"
                " AND workflow_id = ? AND version = ?",
                (owner_id, workflow_id, other["version"]),
            )
            _history(
                conn,
                owner_id,
                workflow_id,
                other["version"],
                HistoryOp.SUPERSEDE,
                HistoryActor.SYSTEM,
                "newer_version_active",
                now,
            )

    def set_pinned(self, ctx: TrustedContext, workflow_id: str, pinned: bool) -> None:
        _require_owner_channel(ctx)
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            versions = conn.execute(
                "SELECT version FROM action_workflows WHERE owner_id = ? AND workflow_id = ?",
                (ctx.owner_id, workflow_id),
            ).fetchall()
            if not versions:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow")
            conn.execute(
                "UPDATE action_workflows SET pinned = ? WHERE owner_id = ? AND workflow_id = ?",
                (int(pinned), ctx.owner_id, workflow_id),
            )
            _history(
                conn,
                ctx.owner_id,
                workflow_id,
                max(v["version"] for v in versions),
                HistoryOp.PIN if pinned else HistoryOp.UNPIN,
                HistoryActor.OWNER,
                "pinned" if pinned else "unpinned",
                now,
            )

    def touch_used(self, ctx: TrustedContext, workflow_id: str, version: int) -> None:
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE action_workflows SET last_used_at = ?, use_count = use_count + 1"
                " WHERE owner_id = ? AND workflow_id = ? AND version = ?",
                (to_text(self._clock.now()), ctx.owner_id, workflow_id, version),
            )

    def record_run(self, ctx: TrustedContext, run: RunRecord) -> bool:
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            done = conn.execute(
                "INSERT OR IGNORE INTO action_workflow_runs (owner_id, run_id, workflow_id,"
                " version, turn_id, at, status, category, model_calls, mode)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    run.run_id,
                    run.workflow_id,
                    run.version,
                    run.turn_id,
                    to_text(run.at),
                    run.status.value,
                    None if run.category is None else run.category.value,
                    run.model_calls,
                    run.mode.value,
                ),
            )
        return done.rowcount == 1

    def record_signal(self, ctx: TrustedContext, signal: WorkflowSignal) -> bool:
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            done = conn.execute(
                "INSERT OR IGNORE INTO action_workflow_signals (owner_id, workflow_id, version,"
                " kind, at, turn_id) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    signal.workflow_id,
                    signal.version,
                    signal.kind.value,
                    to_text(signal.at),
                    signal.turn_id,
                ),
            )
        return done.rowcount == 1

    def open_review(self, ctx: TrustedContext, workflow_id: str) -> ReviewRecord:
        """The one open review of a workflow, opened now if it has none, with the count of every
        signal recorded for it so far (the signals merge into one review, never one each)."""
        _require_trusted(ctx)
        now = to_text(self._clock.now())
        with self._store.writer.transaction() as conn:
            known = conn.execute(
                "SELECT 1 FROM action_workflows WHERE owner_id = ? AND workflow_id = ? LIMIT 1",
                (ctx.owner_id, workflow_id),
            ).fetchone()
            if known is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow")
            count = conn.execute(
                "SELECT count(*) FROM action_workflow_signals WHERE owner_id = ?"
                " AND workflow_id = ?",
                (ctx.owner_id, workflow_id),
            ).fetchone()[0]
            opened = conn.execute(
                "SELECT * FROM action_workflow_reviews WHERE owner_id = ? AND workflow_id = ?"
                " AND state = 'open'",
                (ctx.owner_id, workflow_id),
            ).fetchone()
            if opened is None:
                conn.execute(
                    "INSERT INTO action_workflow_reviews (owner_id, workflow_id, state, opened_at,"
                    " signal_count) VALUES (?, ?, 'open', ?, ?)",
                    (ctx.owner_id, workflow_id, now, count),
                )
            else:
                now = opened["opened_at"]
                conn.execute(
                    "UPDATE action_workflow_reviews SET signal_count = ? WHERE owner_id = ?"
                    " AND workflow_id = ? AND state = 'open'",
                    (count, ctx.owner_id, workflow_id),
                )
            row = conn.execute(
                "SELECT * FROM action_workflow_reviews WHERE owner_id = ? AND workflow_id = ?"
                " AND opened_at = ?",
                (ctx.owner_id, workflow_id, now),
            ).fetchone()
        return _review(row)

    def close_review(self, ctx: TrustedContext, workflow_id: str) -> bool:
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            done = conn.execute(
                "UPDATE action_workflow_reviews SET state = 'closed', closed_at = ?"
                " WHERE owner_id = ? AND workflow_id = ? AND state = 'open'",
                (to_text(self._clock.now()), ctx.owner_id, workflow_id),
            )
        return done.rowcount == 1

    def record_model_call(self, ctx: TrustedContext, role: ModelRole, outcome: str) -> None:
        _require_trusted(ctx)
        if outcome not in ("ok", "failed"):
            raise PaError(ErrorCategory.INVALID_INPUT, "a model call is ok or failed")
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO action_workflow_model_calls (owner_id, role, at, outcome)"
                " VALUES (?, ?, ?, ?)",
                (ctx.owner_id, role.value, to_text(self._clock.now()), outcome),
            )

    def prune_rows(
        self, ctx: TrustedContext, model_calls_before: datetime, runs_before: datetime
    ) -> int:
        """Delete budget rows nothing reads any more: model calls before `model_calls_before`, and
        runs before `runs_before` of versions the owner removed or that were archived. The rows
        of a live workflow stay (its signals read the newest 200)."""
        _require_trusted(ctx)
        with self._store.writer.transaction() as conn:
            calls = conn.execute(
                "DELETE FROM action_workflow_model_calls WHERE owner_id = ? AND at < ?",
                (ctx.owner_id, to_text(model_calls_before)),
            ).rowcount
            runs = conn.execute(
                "DELETE FROM action_workflow_runs WHERE owner_id = ? AND at < ? AND"
                " (workflow_id, version) IN (SELECT workflow_id, version FROM action_workflows"
                " WHERE owner_id = ? AND state IN ('removed', 'archived'))",
                (ctx.owner_id, to_text(runs_before), ctx.owner_id),
            ).rowcount
        return calls + runs


def _review(row: sqlite3.Row) -> ReviewRecord:
    return ReviewRecord(
        workflow_id=row["workflow_id"],
        state=ReviewState(row["state"]),
        opened_at=from_text(row["opened_at"]),
        closed_at=opt_from_text(row["closed_at"]),
        signal_count=row["signal_count"],
    )


__all__ = [
    "REMOVED_SHAPE_DAYS",
    "ActionWorkflowStore",
    "HistoryRow",
    "ReviewRecord",
    "ReviewState",
    "ShapeRefused",
    "ShapeStatus",
    "SqliteActionWorkflowStore",
    "WorkflowSignal",
    "refuse_erased_sources",
]
