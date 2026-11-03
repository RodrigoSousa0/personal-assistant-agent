"""The daily honing and curator passes the supervisor runs (D5.6c).

Both are code-owned and write no active version: honing stores a *candidate* (the next version of
an approved workflow) and tells the owner once, with Accept and Dismiss buttons; the owner's tap
is the existing approval by exact payload hash (`pa.channel.tap_handler`). The curator only
retires. Neither runs in fixture mode (the supervisor checks the mode before starting them).

Honing costs a model call only when a step drifted and has to be re-labelled by the quarantined
labeller. So:
- a version is looked at at most once a day (an in-memory stamp, and a durable one: every attempt
  is recorded, so a failed heal is not retried after a restart), however often the step wakes; a
  version whose latest candidate the owner dismissed is not honed again until it is replaced;
- the labeller runs under the supervisor's model lock after a waiting owner question has gone
  first, and its `LabelSession` counts every call against its own budget before making it (three
  calls in all, repairs included);
- at most `MAX_PER_PASS` workflows are healed in one pass, and a pass with no drift needs no
  model and takes no lock;
- the run rows decide which steps to look at (`signals_from_runs`), so a workflow with no
  drift, fallback or failed step is not looked at again.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import anyio
from pydantic_ai.models import Model

from pa.actions.adapters import OwnerChannelAdapter
from pa.channel.workflow_notices import deliver_workflow_notice
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.workflows.curator import Curator, CuratorReport
from pa.workflows.distill import LabelSession
from pa.workflows.honing import (
    HoneOutcome,
    HonePlan,
    StepSnapshot,
    heal,
    hone,
    propose,
    signals_from_runs,
    snapshots_of,
)
from pa.workflows.memory import WorkflowMemory
from pa.workflows.model import WorkflowRole, WorkflowState
from pa.workflows.offload import Blocking
from pa.workflows.store import StoredWorkflow, WorkflowStore
from pa.workflows.trace import ElementOffer, LabelKind, LabelUsage

HONING_PERIOD = timedelta(days=1)
NOTICE_LOOKBACK = timedelta(days=3)  # an unannounced candidate this old is still announced
MAX_PER_PASS = 3
SNAPSHOT_MAX_AGE = timedelta(days=30)


class _NoLabeller:
    """For a plan with nothing to re-label: heal() never calls it, and if it did, it refuses."""

    usage = LabelUsage()

    async def label(
        self, kind: LabelKind, slots: Sequence[str], offers: Sequence[ElementOffer]
    ) -> dict[str, str]:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no model call was planned")


@dataclass(slots=True)
class HoningState:
    """When each workflow was last looked at (this process); the durable stamp is the candidate
    row itself."""

    looked_at: dict[str, datetime] = field(default_factory=dict[str, datetime])


@dataclass(frozen=True, slots=True)
class HoningReport:
    examined: int = 0
    proposed: tuple[tuple[str, int], ...] = ()
    notified: int = 0
    model_calls: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class _Case:
    stored: StoredWorkflow
    plan: HonePlan
    snapshots: tuple[StepSnapshot, ...]


def _due(
    workflows: WorkflowStore,
    ctx: TrustedContext,
    clock: Clock,
    state: HoningState,
) -> list[_Case]:
    """The approved workflows with something to hone, at most once a day each. Blocking."""
    now = clock.now()
    versions = workflows.list_versions(ctx)
    attempts = workflows.last_attempts(ctx)
    cases: list[_Case] = []
    for stored in versions:
        w = stored.workflow
        if stored.state is not WorkflowState.APPROVED or w.role is not WorkflowRole.WORKFLOW:
            continue
        stamp = state.looked_at.get(w.workflow_id)
        if stamp is not None and now - stamp < HONING_PERIOD:
            continue
        if any(
            other.workflow.workflow_id == w.workflow_id
            and other.workflow.parent_version == w.version
            and now - other.created_at < HONING_PERIOD
            for other in versions
        ):
            continue  # a candidate from this version was made in the last day
        tried = attempts.get((w.workflow_id, w.version))
        if tried is not None and now - tried < HONING_PERIOD:
            continue  # attempted today, whatever came of it (survives a restart)
        children = [
            other
            for other in versions
            if other.workflow.workflow_id == w.workflow_id
            and other.workflow.parent_version == w.version
        ]
        if children and max(children, key=lambda c: c.workflow.version).state is (
            WorkflowState.RETIRED
        ):
            continue  # the owner dismissed the latest candidate: wait for the parent to change
        signals = signals_from_runs(w, workflows.runs(ctx, w.workflow_id))
        if not signals.steps:
            continue
        snapshots = snapshots_of(w, workflows.regions(ctx, w.workflow_id, w.version))
        if not snapshots:
            continue
        cases.append(_Case(stored, hone(w, snapshots, only=signals.steps), snapshots))
        if len(cases) >= MAX_PER_PASS:
            break
    return cases


async def run_honing(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    state: HoningState,
    *,
    model: Model | None,
    blocking: Blocking,
    model_lock: anyio.Lock,
    before_model: Callable[[], Awaitable[None]] | None = None,
    adapter: OwnerChannelAdapter | None = None,
) -> HoningReport:
    """One pass: hone what the recent runs point at, store candidates, announce them. Never
    approves, never activates. Without `adapter` candidates are stored and not announced."""
    workflows = WorkflowStore(store, clock)
    cases = await blocking(lambda: _due(workflows, ctx, clock, state))
    proposed: list[tuple[str, int]] = []
    calls = 0
    failed = 0
    for case in cases:
        w = case.stored.workflow
        needs_model = bool(case.plan.drifted)
        if needs_model and model is None:
            continue  # nothing to re-label with; looked at again once a model is wired
        state.looked_at[w.workflow_id] = clock.now()
        if model is not None and needs_model:
            if before_model is not None:
                await before_model()
            async with model_lock:
                try:
                    session = LabelSession(model, clock)
                except PaError:
                    failed += 1
                    await blocking(
                        lambda w=w: workflows.record_attempt(ctx, w.workflow_id, w.version)
                    )
                    continue
                outcome = await heal(w, case.plan, case.snapshots, session)
        else:
            outcome = await heal(w, case.plan, case.snapshots, _NoLabeller())
        calls += outcome.labeller_calls
        if outcome.failure is ErrorCategory.SOURCE_UNAVAILABLE:
            state.looked_at.pop(w.workflow_id, None)  # the model was away: not the day's attempt
        else:
            await blocking(lambda w=w: workflows.record_attempt(ctx, w.workflow_id, w.version))
        if outcome.candidate is None:
            failed += 1 if outcome.failure is not None or outcome.unhealed else 0
            continue
        made = await blocking(
            lambda case=case, outcome=outcome: _store(workflows, ctx, case, outcome)
        )
        if made is not None:
            proposed.append(made)
    notified = 0
    if adapter is not None:
        notified = await blocking(lambda: _announce(ctx, store, workflows, adapter, clock))
    return HoningReport(len(cases), tuple(proposed), notified, calls, failed)


def _store(
    workflows: WorkflowStore, ctx: TrustedContext, case: _Case, outcome: HoneOutcome
) -> tuple[str, int] | None:
    try:
        stored = propose(workflows, ctx, case.stored, outcome)
    except PaError:
        return None  # stale: the version it was honed from is no longer the live one
    if stored is None:
        return None
    return stored.workflow.workflow_id, stored.workflow.version


def _announce(
    ctx: TrustedContext,
    store: Store,
    workflows: WorkflowStore,
    adapter: OwnerChannelAdapter,
    clock: Clock,
) -> int:
    """One notice per honed candidate that is still waiting; a repeat finds the stored notice and
    sends nothing, so a crash between storing and telling is repaired by the next pass. Blocking."""
    now = clock.now()
    sent = 0
    for stored in workflows.list_versions(ctx):
        w = stored.workflow
        if (
            stored.state is not WorkflowState.CANDIDATE
            or now - stored.created_at > NOTICE_LOOKBACK
            or workflows.honed_origin(ctx, w.workflow_id, w.version) is None
        ):
            continue
        _, healed = workflows.honed_origin(ctx, w.workflow_id, w.version) or ("", ())
        parent = (
            None
            if w.parent_version is None
            else workflows.get(ctx, w.workflow_id, w.parent_version)
        )
        outcome = deliver_workflow_notice(
            ctx,
            store,
            adapter,
            clock,
            stored,
            workflows.origin(ctx, w.workflow_id, w.version),
            healed,
            parent,
        )
        if outcome is not None:
            sent += 1
    return sent


def run_curator(
    ctx: TrustedContext, store: Store, clock: Clock, *, memory: WorkflowMemory | None = None
) -> CuratorReport:
    """The daily sweep. Retires only; the workflow memory follows. Blocking."""
    workflows = WorkflowStore(store, clock)
    report = Curator(workflows, clock, memory or WorkflowMemory(store, workflows, clock)).sweep(ctx)
    workflows.purge_snapshots_before(ctx, clock.now() - SNAPSHOT_MAX_AGE)  # page text ages out
    return report
