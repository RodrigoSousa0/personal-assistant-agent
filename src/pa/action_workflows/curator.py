"""The daily curator of action workflows (AD-35 section 3.7; D7.6e). Code only, never a model.

It stales what is unused, archives what stays unused, caps the live ones, retires offers nobody
answered and drafts nobody checked, and prunes settled traces, old model-call rows and the
runs of gone workflows. It never deletes a workflow row and
never touches a pinned workflow. The legal moves are `LEGAL_TRANSITIONS`: a live workflow cannot be
archived in one move, so it goes `stale` first, and a `checked` one can only be removed (its row and
history stay), not archived.

A sweep runs when the last one is over 24 hours old. The last one is the newer of two marks: the
process's own memory of its last sweep (so a sweep that moved nothing, which writes no row, is still
not repeated), and the newest history row written by the curator (so a restarted process waits out
the same day after a sweep that moved something). A restart after a sweep that moved nothing runs
one more idempotent sweep. The thresholds are unmeasured defaults (AD-35 3.7).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.core.action_workflows import (
    ActionWorkflowState,
    HistoryActor,
    HistoryOp,
    StoredActionWorkflow,
)
from pa.core.results import PaError

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)
_S = ActionWorkflowState
# Rows the curator can still move; archived, removed, rejected and superseded ones are left alone.
_SWEPT_STATES = (_S.DRAFT, _S.CHECKED, _S.ACTIVE, _S.STALE, _S.OFF)
_LAST_SWEEP: WeakKeyDictionary[SqliteActionWorkflowStore, datetime] = WeakKeyDictionary()


@dataclass(frozen=True, slots=True)
class CuratorPolicy:
    stale_days: int = 30
    archive_days: int = 90
    max_active: int = 40
    unanswered_days: int = 30
    unchecked_days: int = 7
    sweep_hours: int = 24
    trace_keep_days: int = 30
    model_call_keep_days: int = 2
    run_keep_days: int = 30


def last_used(stored: StoredActionWorkflow) -> datetime:
    """`max(last_used_at, activated_at)`; a never-activated row falls back to its creation."""
    return max(t for t in (stored.last_used_at, stored.activated_at, stored.created_at) if t)


def curate(deps: IdleDeps, policy: CuratorPolicy = CuratorPolicy()) -> int:  # noqa: B008 - frozen
    """One sweep (and the trace prune with it), if the last one is over a day old; the number of
    rows moved or pruned."""
    ctx, store, now = deps.ctx, deps.store, deps.clock.now()
    marks = (_LAST_SWEEP.get(store), store.last_actor_at(ctx, HistoryActor.CURATOR))
    last = max((t for t in marks if t is not None), default=None)
    if last is not None and now - last < timedelta(hours=policy.sweep_hours):
        return 0
    moved = _sweep(deps, policy)
    moved += deps.traces.prune_settled(ctx, now - timedelta(days=policy.trace_keep_days))
    # Model calls are only read for the last day, and runs of a gone workflow not at all.
    moved += store.prune_rows(
        ctx,
        now - timedelta(days=policy.model_call_keep_days),
        now - timedelta(days=policy.run_keep_days),
    )
    _LAST_SWEEP[store] = now
    return moved


def _sweep(deps: IdleDeps, policy: CuratorPolicy) -> int:
    ctx, store, now = deps.ctx, deps.store, deps.clock.now()

    def move(
        stored: StoredActionWorkflow, to: ActionWorkflowState, reason: str
    ) -> StoredActionWorkflow | None:
        try:
            done = store.set_state(
                ctx,
                stored.workflow.workflow_id,
                stored.workflow.version,
                to,
                stored.payload_hash,
                reason=reason,
                actor=HistoryActor.CURATOR,
            )
        except PaError as exc:  # it moved meanwhile: leave it to the next sweep
            _LOG.info("curator move skipped (%s)", exc.category.value)
            return None
        _drop_from_index(deps, stored)
        return done

    def retire(stored: StoredActionWorkflow, reason: str) -> bool:
        """Stale, and archived too when it has stayed unused long enough or is over the cap."""
        staled = stored if stored.state is _S.STALE else move(stored, _S.STALE, reason)
        if staled is None:
            return False
        if reason == "over_cap" or now - last_used(staled) >= timedelta(days=policy.archive_days):
            return _archive(deps, staled)
        return True

    moved = 0
    rows = store.list(ctx, _SWEPT_STATES)
    for stored in rows:
        age = now - stored.created_at
        if stored.state is _S.DRAFT and age >= timedelta(days=policy.unchecked_days):
            moved += move(stored, _S.REJECTED, "unchecked") is not None
        elif stored.state is _S.CHECKED:
            if now - _checked_at(deps, stored) >= timedelta(days=policy.unanswered_days):
                moved += move(stored, _S.REMOVED, "unanswered") is not None
        elif stored.state in (_S.ACTIVE, _S.STALE, _S.OFF) and not stored.pinned:
            idle = now - last_used(stored)
            if stored.state is _S.ACTIVE and idle >= timedelta(days=policy.stale_days):
                moved += retire(stored, "unused_stale")
            elif stored.state is not _S.ACTIVE and idle >= timedelta(days=policy.archive_days):
                moved += (
                    retire(stored, "unused_archive")
                    if stored.state is _S.STALE
                    else _archive(deps, stored)
                )

    live = store.list_active(ctx)
    excess = len(live) - policy.max_active
    if excess > 0:
        oldest = sorted(
            (v for v in live if not v.pinned),
            key=lambda v: (last_used(v), v.created_at, v.workflow.workflow_id),
        )
        moved += sum(retire(v, "over_cap") for v in oldest[:excess])
    return moved


def _checked_at(deps: IdleDeps, stored: StoredActionWorkflow) -> datetime:
    """When this version was last checked or restored: only a `checked` row needs its history."""
    rows = deps.store.history(deps.ctx, stored.workflow.workflow_id)
    return max(
        (
            h.at
            for h in rows
            if h.version == stored.workflow.version and h.op in (HistoryOp.CHECK, HistoryOp.RESTORE)
        ),
        default=stored.created_at,
    )


def _archive(deps: IdleDeps, stored: StoredActionWorkflow) -> bool:
    try:
        deps.lifecycle.archive(
            deps.ctx, stored.workflow.workflow_id, stored.workflow.version, HistoryActor.CURATOR
        )
    except PaError:
        return False
    return True


def _drop_from_index(deps: IdleDeps, stored: StoredActionWorkflow) -> None:
    try:
        deps.index.remove(deps.ctx, stored.workflow.workflow_id)
    except Exception as exc:  # a stale index row is harmless: a run checks the stored state
        _LOG.warning("action workflow index not updated (%s)", type(exc).__name__)
