"""The daily curator of action workflows (AD-35 section 3.7; D7.6e). Code only, never a model.

It stales what is unused, archives what stays unused, caps the live ones, retires offers nobody
answered and drafts nobody checked. It never deletes a row and never touches a pinned workflow.
The legal moves are `LEGAL_TRANSITIONS`: a live workflow cannot be archived in one move, so it goes
`stale` first, and a `checked` one can only be removed (its row and history stay), not archived.

The only memory of a sweep is the history row each move writes (actor `curator`), so a restarted
process waits out the same 24 hours. A sweep that moves nothing leaves no row, and is cheap.
The thresholds are unmeasured defaults (AD-35 3.7).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pa.action_workflows.signals import by_workflow
from pa.core.action_workflows import (
    ActionWorkflowState,
    HistoryActor,
    HistoryOp,
    StoredActionWorkflow,
)
from pa.core.models import TrustedContext
from pa.core.results import PaError

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)
_S = ActionWorkflowState


@dataclass(frozen=True, slots=True)
class CuratorPolicy:
    stale_days: int = 30
    archive_days: int = 90
    max_active: int = 40
    unanswered_days: int = 30
    unchecked_days: int = 7
    sweep_hours: int = 24
    trace_keep_days: int = 30


@runtime_checkable
class PrunableTraces(Protocol):
    def prune_settled(self, ctx: TrustedContext, before: datetime) -> int: ...


def prune_traces(deps: IdleDeps, policy: CuratorPolicy = CuratorPolicy()) -> int:  # noqa: B008
    """Delete settled traces past their keep time, with their derivation rows. A pending trace
    is the draft pass's work and stays."""
    if not isinstance(deps.traces, PrunableTraces):
        return 0
    before = deps.clock.now() - timedelta(days=policy.trace_keep_days)
    return deps.traces.prune_settled(deps.ctx, before)


def last_used(stored: StoredActionWorkflow) -> datetime:
    """`max(last_used_at, activated_at)`; a never-activated row falls back to its creation."""
    return max(t for t in (stored.last_used_at, stored.activated_at, stored.created_at) if t)


def curate(deps: IdleDeps, policy: CuratorPolicy = CuratorPolicy()) -> int:  # noqa: B008 - frozen
    """One sweep, if the last one is over a day old; the number of workflows moved."""
    ctx, store, now = deps.ctx, deps.store, deps.clock.now()
    rows = store.list(ctx)
    history = {wid: store.history(ctx, wid) for wid in by_workflow(rows)}
    swept = [h.at for rows_ in history.values() for h in rows_ if h.actor is HistoryActor.CURATOR]
    if swept and now - max(swept) < timedelta(hours=policy.sweep_hours):
        return 0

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
        if to is not _S.ARCHIVED:  # an archive goes through the lifecycle, which drops the index
            _drop_from_index(deps, stored)
        return done

    def retire(stored: StoredActionWorkflow, reason: str) -> bool:
        """Stale, and archived too when it has stayed unused long enough or is over the cap."""
        staled = stored if stored.state is _S.STALE else move(stored, _S.STALE, reason)
        if staled is None:
            return False
        if reason == "over_cap" or now - last_used(staled) >= timedelta(days=policy.archive_days):
            try:
                deps.lifecycle.archive(
                    ctx, staled.workflow.workflow_id, staled.workflow.version, HistoryActor.CURATOR
                )
            except PaError:
                return False
        return True

    moved = 0
    for stored in rows:
        age = now - stored.created_at
        if stored.state is _S.DRAFT and age >= timedelta(days=policy.unchecked_days):
            moved += move(stored, _S.REJECTED, "unchecked") is not None
        elif stored.state is _S.CHECKED:
            checked = max(
                (
                    h.at
                    for h in history[stored.workflow.workflow_id]
                    if h.version == stored.workflow.version
                    and h.op in (HistoryOp.CHECK, HistoryOp.RESTORE)
                ),
                default=stored.created_at,
            )
            if now - checked >= timedelta(days=policy.unanswered_days):
                moved += move(stored, _S.REMOVED, "unanswered") is not None
        elif stored.state in (_S.ACTIVE, _S.STALE, _S.OFF) and not stored.pinned:
            idle = now - last_used(stored)
            if stored.state is _S.ACTIVE and idle >= timedelta(days=policy.stale_days):
                moved += retire(stored, "unused_30d")
            elif stored.state is not _S.ACTIVE and idle >= timedelta(days=policy.archive_days):
                if stored.state is _S.STALE:
                    moved += retire(stored, "unused_90d")
                else:
                    moved += _archive(deps, stored)

    live = store.list_active(ctx)
    excess = len(live) - policy.max_active
    if excess > 0:
        oldest = sorted(
            (v for v in live if not v.pinned),
            key=lambda v: (last_used(v), v.created_at, v.workflow.workflow_id),
        )
        moved += sum(retire(v, "over_cap") for v in oldest[:excess])
    return moved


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
