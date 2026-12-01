"""One review per workflow (AD-35 section 3.7, the D7.2 design; D7.6e). All of it is code.

A review only moves toward less capability: an unknown receipt, or two failed steps within seven
days, switches the workflow off; an Undo closes the review; a pick that is often ambiguous is shown
as "asks often" (derived, nothing stored). The one thing it may add is a fix draft, the next version
of the workflow made by the model-free distiller from a newer trace; the check pass and the owner's
switch-on decide what becomes of it, so a review never activates anything.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import timedelta
from itertools import pairwise
from typing import TYPE_CHECKING

from pydantic import ValidationError

from pa.action_workflows import hooks
from pa.action_workflows.signals import by_workflow
from pa.action_workflows.store import WorkflowSignal
from pa.core.action_workflows import (
    ActionTrace,
    ActionWorkflow,
    ActionWorkflowState,
    BindingClass,
    ConstValue,
    HistoryActor,
    SignalKind,
    StoredActionWorkflow,
)
from pa.core.results import PaError

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)
REVIEW_QUIET_DAYS = 14
FAILED_WINDOW = timedelta(days=7)
AMBIGUOUS_LIMIT = 3
FIX_LIMIT = 2
_S = ActionWorkflowState
# A review covers a workflow that can still be used or offered; a removed or archived one has none.
OPEN_STATES = (_S.DRAFT, _S.CHECKED, _S.ACTIVE, _S.OFF, _S.STALE)


def asks_often(signals: Sequence[WorkflowSignal], version: int) -> bool:
    asked = sum(s.kind is SignalKind.PICK_AMBIGUOUS and s.version == version for s in signals)
    return asked >= AMBIGUOUS_LIMIT


def current_version(versions: Sequence[StoredActionWorkflow]) -> StoredActionWorkflow | None:
    """The version the owner means: the live one, else the newest that is not closed out."""
    open_ones = [v for v in versions if v.state not in (_S.SUPERSEDED, _S.REJECTED)]
    live = [v for v in open_ones if v.state is _S.ACTIVE]
    ordered = live or sorted(open_ones, key=lambda v: v.workflow.version)
    return ordered[-1] if ordered else None


def review_pass(deps: IdleDeps) -> int:
    """Open, merge, decide and close; the number of changes made."""
    ctx, store, now = deps.ctx, deps.store, deps.clock.now()
    open_counts = {r.workflow_id: r.signal_count for r in store.reviews(ctx)}
    closed_at = {
        r.workflow_id: r.closed_at for r in store.reviews(ctx, open_only=False) if r.closed_at
    }
    changed = 0
    grouped = by_workflow(store.list(ctx, OPEN_STATES))
    for workflow_id, versions in grouped.items():
        current = current_version(versions)
        signals = store.signals(ctx, workflow_id)
        last_close = closed_at.get(workflow_id)
        fresh = [s for s in signals if last_close is None or s.at > last_close]
        undone = any(s.kind is SignalKind.OWNER_UNDID for s in fresh)
        quiet = bool(signals) and now - max(s.at for s in signals) >= timedelta(
            days=REVIEW_QUIET_DAYS
        )
        if current is not None and current.state is _S.ACTIVE and fresh and not undone:
            # Narrowing comes first: an old unknown receipt still switches the workflow off.
            changed += _decide(deps, current, versions, signals)
        if current is None or undone or quiet:
            if workflow_id in open_counts:
                changed += store.close_review(ctx, workflow_id)
            continue
        if not fresh:
            continue
        store.open_review(ctx, workflow_id)
        changed += open_counts.get(workflow_id) != len(signals)
    for workflow_id in open_counts.keys() - grouped.keys():  # removed or archived since
        changed += store.close_review(ctx, workflow_id)
    return changed


def _decide(
    deps: IdleDeps,
    active: StoredActionWorkflow,
    versions: Sequence[StoredActionWorkflow],
    signals: Sequence[WorkflowSignal],
) -> int:
    version = active.workflow.version
    since = active.activated_at or active.created_at  # a switch-on starts the count again
    mine = [s for s in signals if s.version == version and s.at >= since]
    failed = sorted(s.at for s in mine if s.kind is SignalKind.STEP_FAILED)
    twice = any(b - a <= FAILED_WINDOW for a, b in pairwise(failed))
    if twice or any(s.kind is SignalKind.UNKNOWN_RECEIPT for s in mine):
        try:
            deps.lifecycle.deactivate(
                deps.ctx, active.workflow.workflow_id, version, HistoryActor.SYSTEM
            )
        except PaError:
            return 0  # it moved meanwhile; the next pass sees where it is
        return 1
    if max(v.workflow.version for v in versions) == version:
        return _fix(deps, active, mine)
    return 0


def _fix(deps: IdleDeps, active: StoredActionWorkflow, mine: Sequence[WorkflowSignal]) -> int:
    """Two `done_without` or `owner_corrected` signals: ask the distiller about the newest trace,
    when its constants differ from the workflow's, and store the answer as the next draft."""
    ctx = deps.ctx
    if sum(s.kind in _FIX_KINDS for s in mine) < FIX_LIMIT:
        return 0
    traces = [
        t
        for s in sorted(mine, key=lambda s: (s.at, s.turn_id))
        if s.kind is SignalKind.DONE_WITHOUT and (t := deps.traces.get(ctx, s.turn_id)) is not None
    ]
    if not traces or _consts_of_trace(traces[-1]) == _consts_of(active.workflow):
        return 0
    newest = traces[-1]
    drafted = hooks.redistil(ctx, newest.trace_id, deps.traces)
    if drafted is None:
        return 0
    parent = active.workflow
    try:
        fix = ActionWorkflow.model_validate(
            drafted.model_dump()
            | {
                "workflow_id": parent.workflow_id,
                "version": parent.version + 1,
                "parent_version": parent.version,
                "name": parent.name,
                "use_when": parent.use_when,
                "source_trace_id": newest.trace_id,
            }
        )
        deps.store.new_version(ctx, fix, parent.version, [f"event:{newest.message_event}"])
    except (PaError, ValidationError) as exc:
        _LOG.info("action workflow fix not stored (%s)", type(exc).__name__)
        return 0
    return 1


_FIX_KINDS = (SignalKind.DONE_WITHOUT, SignalKind.OWNER_CORRECTED)


def _consts_of(workflow: ActionWorkflow) -> set[str]:
    return {
        str(b.value)
        for step in workflow.steps
        for b in step.args.values()
        if isinstance(b, ConstValue) and b.value is not None
    }


def _consts_of_trace(trace: ActionTrace) -> set[str]:
    return {
        a.value
        for call in trace.calls
        for a in call.args
        if a.binding_class is BindingClass.CONST and a.value is not None
    }
