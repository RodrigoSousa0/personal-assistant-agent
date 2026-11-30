"""Signals of action workflows (AD-35 section 3.7; D7.6e): derived by code, never by a model.

`derive_signals` reads rows that already exist (runs, the history of an Undo, traces skipped as a
duplicate of a live workflow) and stores one signal per workflow, version, kind and turn, so the
pass can run as often as the supervisor likes. A signal carries a kind, a version and a turn ID,
never text. Declined confirmations are held in memory by the desk, not stored, so `owner_corrected`
is recorded by whoever sees the decline (`ActionWorkflowStore.record_signal`), not derived here.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pa.action_workflows.runner import RunMode, RunStatus
from pa.action_workflows.store import WorkflowSignal
from pa.core.action_workflows import (
    ActionTrace,
    ActionWorkflowState,
    HistoryOp,
    SignalKind,
    SkipReason,
    StoredActionWorkflow,
)
from pa.core.models import TrustedContext

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

# The reason code D7.6c's Undo writes on the history row of the removal it makes.
UNDO_REASON = "owner_undid"
COST_UP_BY = 3
_RUN_SIGNALS = {
    RunStatus.FAILED: SignalKind.STEP_FAILED,
    RunStatus.AMBIGUOUS: SignalKind.PICK_AMBIGUOUS,
    RunStatus.UNKNOWN_RECEIPT: SignalKind.UNKNOWN_RECEIPT,
}
_DEAD = (ActionWorkflowState.REMOVED, ActionWorkflowState.REJECTED)


@runtime_checkable
class SkippedTraces(Protocol):
    """The one read a trace store offers beyond `ActionTraceStore` (D7.6b): without it no
    `done_without` signal is derived, and nothing else changes."""

    def skipped(self, ctx: TrustedContext, reason: SkipReason) -> Sequence[ActionTrace]: ...


def by_workflow(rows: Sequence[StoredActionWorkflow]) -> dict[str, list[StoredActionWorkflow]]:
    grouped: dict[str, list[StoredActionWorkflow]] = {}
    for row in rows:
        grouped.setdefault(row.workflow.workflow_id, []).append(row)
    return grouped


def derive_signals(deps: IdleDeps) -> int:
    """Store every signal the existing rows imply; the number of new ones."""
    ctx, store = deps.ctx, deps.store
    grouped = by_workflow(store.list(ctx))
    made = 0
    live_by_shape = {
        v.workflow.shape_hash: v
        for versions in grouped.values()
        for v in versions
        if v.state is ActionWorkflowState.ACTIVE
    }
    for workflow_id, versions in grouped.items():
        if any(v.state not in _DEAD for v in versions):
            made += _from_runs(deps, workflow_id)
        made += _from_undos(deps, workflow_id)
    if isinstance(deps.traces, SkippedTraces):
        for trace in deps.traces.skipped(ctx, SkipReason.DUPLICATE_SHAPE):
            target = live_by_shape.get(trace.shape_hash or "")
            if target is None:
                continue
            workflow_id = target.workflow.workflow_id
            if trace.turn_id in {r.turn_id for r in store.runs(ctx, workflow_id, 200)}:
                continue
            made += store.record_signal(
                ctx,
                WorkflowSignal(
                    workflow_id=workflow_id,
                    version=target.workflow.version,
                    kind=SignalKind.DONE_WITHOUT,
                    at=trace.at,
                    turn_id=trace.trace_id,  # the review reads the trace back through it
                ),
            )
    return made


def _from_runs(deps: IdleDeps, workflow_id: str) -> int:
    ctx, store = deps.ctx, deps.store
    live = sorted(
        (
            r
            for r in store.runs(ctx, workflow_id, 200)
            if r.mode is RunMode.LIVE and r.status is not RunStatus.MISMATCH
        ),
        key=lambda r: (r.at, r.run_id),
    )
    made = 0
    for number, run in enumerate(live):
        kind = _RUN_SIGNALS.get(run.status)
        if kind is None and number and run.model_calls >= live[0].model_calls + COST_UP_BY:
            kind = SignalKind.COST_UP
        if kind is not None:
            made += store.record_signal(
                ctx,
                WorkflowSignal(
                    workflow_id=workflow_id,
                    version=run.version,
                    kind=kind,
                    at=run.at,
                    turn_id=run.turn_id,
                ),
            )
    return made


def _from_undos(deps: IdleDeps, workflow_id: str) -> int:
    ctx, store = deps.ctx, deps.store
    seen = {s.version for s in store.signals(ctx, workflow_id) if s.kind is SignalKind.OWNER_UNDID}
    made = 0
    for row in store.history(ctx, workflow_id):
        if (
            row.op is HistoryOp.REMOVE
            and row.reason_code == UNDO_REASON
            and row.version not in seen
        ):
            made += store.record_signal(
                ctx,
                WorkflowSignal(
                    workflow_id=workflow_id,
                    version=row.version,
                    kind=SignalKind.OWNER_UNDID,
                    at=row.at,
                    turn_id=f"h{row.seq}",
                ),
            )
            seen.add(row.version)
    return made
