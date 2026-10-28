"""`pa run` prepares the next step and proposes effects for approval (D6.7).

The supervisor's `prepare` task calls `prepare_next` and `dispatch_approved` from here. Both are
bounded and crash-safe in the shape of the triage and outbox tasks.

**One preparation per obligation revision.** A candidate is an `active` obligation of the trusted
owner whose current revision has neither a recorded failed attempt nor a delivered `prepared`
notice. The specialist's own request key (`prep-<obligation>-r<revision>`) is the replay anchor:
`NextStepService` serves a completed key from its stored output and refuses any other state with
`budget_exhausted` before a model call. So an unchanged revision is never prompted twice, and
this module adds only the durable record of *what happened*:

- success: the stored preparation, a `completed` run, effect proposals, then the one `prepared`
  notice (its action is the "done" marker, so a crash before it replays from the stored output
  without another model call);
- failure: a typed `RunOutcome` (`budget_exhausted`, `failed` or `unavailable`) whose
  `failure_stage` names the revision. It is terminal for that revision, exactly as a failed
  triage job is. A crash or a shutdown in the middle of a model call leaves the specialist claim
  to start-up recovery, which invalidates it, and the next pass records `budget_exhausted`
  without calling the model (the triage recovery rule).

**Model output is data.** The notice is built from code-set fields and counts, never from the
model's prose. An effect comes only from a planner (trusted code) and only with an
owner-approval capability; `ActionService` makes it an `awaiting_approval` action and the one-use
nonce goes to the control chat in the approval request. This module sends nothing to a provider:
approved actions are dispatched by `dispatch_approved` through `Outbox`, which re-checks the
approval, the payload hash and the pinned obligation revision, and the obligation closes only on
the verified receipt.

No model, network or provider call runs inside a database transaction.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from pydantic_ai.exceptions import AgentRunError, ModelAPIError
from pydantic_ai.models import Model

from pa.actions.adapters import EffectAdapter, OwnerChannelAdapter
from pa.actions.outbox import Outbox
from pa.actions.policy import spec_for
from pa.actions.proposals import ActionService
from pa.agents.handoff import EffectPlanner, HandoffBuilder, PlannedEffect, request_key
from pa.agents.runtime import NextStepService
from pa.channel.notifications import MAX_ATTEMPTS, notify_owner_payload
from pa.channel.prepared_notices import (
    APPROVAL_TEMPLATE,
    PREPARED_TEMPLATE,
    render_prepared_notice,
)
from pa.channel.previews import render_approval_request
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId, JobId, RunId, new_id
from pa.core.models import (
    ActionState,
    ApprovalRule,
    CapabilityId,
    ContextCondition,
    DispatchOutcome,
    Obligation,
    ObligationState,
    ReceiptPhase,
    RunOutcome,
    RunStatus,
    SpecialistHandoff,
    SpecialistPublication,
    TrustedContext,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.obligations import ObligationRepository
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store
from pa.obligations.service import ObligationService, is_open

__all__ = [
    "PREPARE_PROMPT_VERSION",
    "DispatchReport",
    "PrepareDeps",
    "PrepareReport",
    "dispatch_approved",
    "prepare_next",
]

PREPARE_PROMPT_VERSION = "prepare-v1"
PREPARE_WORKER = "pa_run_prepare"
# The scan is bounded; obligations the builder cannot serve yet are skipped in memory.
MAX_SCAN = 200

_FIND = (
    "SELECT o.obligation_id, o.revision FROM obligations o"
    " WHERE o.owner_id = ? AND o.state = ?"
    # An obligation whose source the owner erased is not prepared: its text is gone.
    " AND NOT EXISTS (SELECT 1 FROM obligation_redactions d WHERE d.owner_id = o.owner_id"
    " AND d.obligation_id = o.obligation_id)"
    # A recorded failed attempt for exactly this revision is terminal.
    " AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.owner_id = o.owner_id"
    " AND r.prompt_version = ? AND r.failure_stage = 'prepare:' || o.obligation_id || ':'"
    " || o.revision)"
    # The `prepared` notice for this revision, unless it is still to send or provably unsent.
    " AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.owner_id = o.owner_id"
    " AND a.obligation_id = o.obligation_id AND a.obligation_revision = o.revision"
    " AND a.capability = 'notify_owner'"
    " AND json_extract(a.payload_json, '$.arguments.template') = ?"
    " AND NOT (a.state IN (?, ?) AND a.attempts < ?))"
    " ORDER BY o.updated_at, o.obligation_id LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class PrepareDeps:
    """What the prepare task needs beyond the store: the guarded local model and the trusted
    planners. No planner means no effect is ever proposed; the preparation is still stored."""

    model: Model
    planners: tuple[EffectPlanner, ...] = ()
    condition: ContextCondition = ContextCondition.B1


@dataclass(frozen=True, slots=True)
class PrepareReport:
    """Counts only; never an ID or any text."""

    prepared: int = 0  # a fresh specialist run stored a preparation
    replayed: int = 0  # a stored preparation finished its proposals and notice, no model call
    failed: int = 0  # a terminal typed failure was recorded
    skipped: int = 0  # the store cannot serve a handoff for this obligation yet
    approvals_asked: int = 0
    notices_failed: int = 0
    effects_refused: int = 0

    @property
    def worked(self) -> bool:
        return bool(self.prepared or self.replayed or self.failed)


@dataclass(slots=True)
class PrepareState:
    """Process-local memory of obligations the builder could not serve, so they do not hide the
    candidates behind them. Not durable on purpose: a restart looks again."""

    unservable: set[tuple[str, int]] = field(default_factory=set)


def _candidates(ctx: TrustedContext, store: Store, clock: Clock) -> list[tuple[str, int]]:
    with store.db.reader() as conn:
        rows = conn.execute(
            _FIND,
            (
                ctx.owner_id,
                ObligationState.ACTIVE.value,
                PREPARE_PROMPT_VERSION,
                PREPARED_TEMPLATE,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                MAX_ATTEMPTS,
                MAX_SCAN,
            ),
        ).fetchall()
    return [(r["obligation_id"], r["revision"]) for r in rows]


def _has_completed_run(store: Store, ctx: TrustedContext, key: str) -> bool:
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT 1 FROM specialist_runs WHERE owner_id = ? AND request_key = ?"
            " AND state = 'completed'",
            (ctx.owner_id, key),
        ).fetchone()
    return row is not None


def _failure_of(exc: BaseException) -> tuple[RunStatus, Failure]:
    """A typed failure without exception text: it can carry source or provider content."""
    if isinstance(exc, PaError):
        status = (
            RunStatus.BUDGET_EXHAUSTED
            if exc.category is ErrorCategory.BUDGET_EXHAUSTED
            else RunStatus.FAILED
        )
        return status, exc.failure
    if isinstance(exc, TimeoutError):
        return RunStatus.BUDGET_EXHAUSTED, Failure(
            category=ErrorCategory.BUDGET_EXHAUSTED, message="the preparation ran out of time"
        )
    if isinstance(exc, ModelAPIError):
        return RunStatus.UNAVAILABLE, Failure(
            category=ErrorCategory.SOURCE_UNAVAILABLE, message="the local model is unavailable"
        )
    return RunStatus.FAILED, Failure(
        category=ErrorCategory.VERIFIER_FAILED, message="the preparation run failed"
    )


def _record_run(
    store: Store,
    ctx: TrustedContext,
    model: Model,
    obligation: Obligation,
    job_id: JobId,
    calls_before: int,
    started_at: datetime,
    clock: Clock,
    failure: tuple[RunStatus, Failure] | None,
) -> None:
    """One `RunOutcome` per attempt, kept apart from obligation state and action receipts."""
    ended_at = max(started_at, clock.now())
    budget = EpisodeRepository(store.db).get_or_create(ctx, job_id, ended_at)
    status, detail = (RunStatus.COMPLETED, None) if failure is None else failure
    RunRepository(store.db).record(
        ctx,
        RunOutcome(
            run_id=RunId(new_id("run")),
            episode_id=budget.episode_id,
            owner_id=ctx.owner_id,
            status=status,
            model_id=model.model_name,
            prompt_version=PREPARE_PROMPT_VERSION,
            model_calls=max(0, budget.calls_used - calls_before),
            started_at=started_at,
            ended_at=ended_at,
            failure=detail,
            failure_stage=None
            if detail is None
            else f"prepare:{obligation.obligation_id}:{obligation.revision}",
        ),
        budget,
        None,
        None,
        worker_id=PREPARE_WORKER,
    )


def _notify(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    obligation: Obligation,
    *,
    text: str,
    intent_key: str,
    template: str,
) -> bool:
    """Propose one `notify_owner` to the control chat and dispatch it. True when it was
    delivered or is already a settled record; False when it is deferred or refused."""
    now = clock.now()
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=text,
        template=template,
        obligation_id=obligation.obligation_id,
        obligation_revision=obligation.revision,
    )
    try:
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            result = Outbox(store).dispatch(ctx, action_id, adapter, now)
            return result.outcome is DispatchOutcome.CONFIRMED
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            result = Outbox(store).retry_known_not_sent(ctx, action_id, adapter, now)
            return result.outcome is DispatchOutcome.CONFIRMED
    except PaError:
        return False
    return True


def _propose_effect(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    obligation: Obligation,
    planned: PlannedEffect,
) -> tuple[bool, bool]:
    """Returns `(asked, refused)`: whether the owner was asked to approve, and whether the
    effect was refused before it became a proposal."""
    payload = planned.payload
    try:
        authorised = (
            payload.owner_id == ctx.owner_id
            and payload.obligation_id == obligation.obligation_id
            and payload.obligation_revision == obligation.revision
            # Only an owner-approval capability can come from a planner. The fixed owner
            # notice is sent by this module alone, never by a planned effect.
            and payload.capability is not CapabilityId.NOTIFY_OWNER
            and spec_for(payload.capability).approval is ApprovalRule.OWNER_APPROVAL
        )
        if not authorised:
            return False, True
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=planned.intent_key,
            now=clock.now(),
            target_connection_id=planned.target_connection_id,
        )
    except PaError:
        return False, True
    if proposed.state is not ActionState.AWAITING_APPROVAL or proposed.nonce is None:
        # Linked to an earlier proposal (the nonce is shown once) or already settled.
        return False, False
    request = render_approval_request(
        action_id=proposed.proposal.action_id,
        payload_hash=proposed.proposal.payload_hash,
        nonce=proposed.nonce,
        preview=proposed.proposal.preview,
        expires_at=proposed.proposal.expires_at,
    )
    sent = _notify(
        ctx,
        store,
        adapter,
        clock,
        obligation,
        text=f"A prepared change for {obligation.kind.value} task {obligation.obligation_id} "
        f"needs your approval.\n{request}"[:2000],
        intent_key=f"approval-request:{proposed.proposal.action_id}",
        template=APPROVAL_TEMPLATE,
    )
    return sent, False


async def prepare_next(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    state: PrepareState,
) -> PrepareReport:
    """Prepare the next candidate obligation revision, at most one model-bound run per call.

    Run it where the supervisor holds the model (one GPU job at a time). A recovery fence holds
    everything back, like the notices and reminders."""
    if store.recovery.is_recovering():
        return PrepareReport()
    obligations = ObligationRepository(store.db)
    builder = HandoffBuilder(store, clock, condition=deps.condition)
    skipped = 0
    for obligation_id, revision in _candidates(ctx, store, clock):
        if (obligation_id, revision) in state.unservable:
            continue
        obligation = obligations.get_obligation(ctx, obligation_id)
        if obligation is None or obligation.revision != revision:
            continue
        handoff = builder.build(ctx, obligation)
        if handoff is None:
            state.unservable.add((obligation_id, revision))
            skipped += 1
            continue
        report = await _prepare_one(ctx, store, deps, adapter, clock, obligation, handoff)
        return PrepareReport(
            prepared=report.prepared,
            replayed=report.replayed,
            failed=report.failed,
            skipped=skipped,
            approvals_asked=report.approvals_asked,
            notices_failed=report.notices_failed,
            effects_refused=report.effects_refused,
        )
    return PrepareReport(skipped=skipped)


async def _prepare_one(
    ctx: TrustedContext,
    store: Store,
    deps: PrepareDeps,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    obligation: Obligation,
    handoff: SpecialistHandoff,
) -> PrepareReport:
    key = request_key(obligation)
    replay = _has_completed_run(store, ctx, key)
    started_at = clock.now()
    budget = EpisodeRepository(store.db).get_or_create(ctx, handoff.job_id, started_at)
    calls_before = budget.calls_used
    publication: SpecialistPublication
    try:
        publication = await NextStepService(store, clock, deps.model).prepare(ctx, handoff)
    except (PaError, AgentRunError, TimeoutError) as exc:
        # Terminal for this revision: the run is recorded and nothing asks the model again.
        _record_run(
            store, ctx, deps.model, obligation, handoff.job_id, calls_before, started_at, clock,
            _failure_of(exc),
        )  # fmt: skip
        return PrepareReport(failed=1)
    if not replay:
        _record_run(
            store, ctx, deps.model, obligation, handoff.job_id, calls_before, started_at, clock,
            None,
        )  # fmt: skip

    asked = refused = 0
    for planner in deps.planners:
        try:
            planned = tuple(planner(ctx, obligation, publication))
        except PaError:
            refused += 1
            continue
        for effect in planned:
            was_asked, was_refused = _propose_effect(ctx, store, adapter, clock, obligation, effect)
            asked += was_asked
            refused += was_refused

    delivered = _notify(
        ctx,
        store,
        adapter,
        clock,
        obligation,
        text=render_prepared_notice(obligation, publication, approvals_asked=asked),
        intent_key=f"prepared:{obligation.obligation_id}:{obligation.revision}",
        template=PREPARED_TEMPLATE,
    )
    return PrepareReport(
        prepared=0 if replay else 1,
        replayed=1 if replay else 0,
        approvals_asked=asked,
        notices_failed=0 if delivered else 1,
        effects_refused=refused,
    )


# --- dispatch after approval ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DispatchReport:
    """Counts only."""

    confirmed: int = 0
    unresolved: int = 0  # known_not_sent or unknown: never retried from here
    refused: int = 0
    closed: int = 0


def dispatch_approved(
    ctx: TrustedContext,
    store: Store,
    adapters: Mapping[CapabilityId, EffectAdapter],
    clock: Clock,
    settled: set[str],
) -> DispatchReport:
    """Send what the owner has approved, once, then close a meeting on its read-back receipt.

    Only owner-approval capabilities with a configured adapter are looked at; the fixed owner
    notices have their own passes. Every action is settled at its first look: sent, or recorded
    as refused with a typed reason, and never retried silently on a later pass. An approval is
    skipped when its obligation has since been cancelled, closed or revised. Blocking: call it
    from a worker thread."""
    if store.recovery.is_recovering() or not adapters:
        return DispatchReport()
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT action_id, capability, obligation_id, obligation_revision FROM actions"
            " WHERE owner_id = ? AND state = ? ORDER BY rowid",
            (ctx.owner_id, ActionState.READY.value),
        ).fetchall()
    counts = {"confirmed": 0, "unresolved": 0, "refused": 0, "closed": 0}
    outbox = Outbox(store)
    service = ObligationService(store)
    for row in rows:
        action_key = str(row["action_id"])
        try:
            capability = CapabilityId(row["capability"])
            needs_owner = spec_for(capability).approval is ApprovalRule.OWNER_APPROVAL
        except (ValueError, PaError):
            continue
        adapter = adapters.get(capability)
        if not needs_owner or adapter is None or action_key in settled:
            continue
        if row["obligation_id"]:
            current = service.get_obligation(ctx, row["obligation_id"])
            if (
                current is None
                or not is_open(current.state)
                or current.revision != row["obligation_revision"]
            ):
                settled.add(action_key)
                counts["refused"] += 1
                continue
        try:
            result = outbox.dispatch(ctx, ActionId(action_key), adapter, clock.now())
        except PaError as exc:
            if exc.category is ErrorCategory.KNOWN_NOT_SENT:
                continue  # held by recovery: nothing was written, look again later
            settled.add(action_key)
            counts["refused"] += 1
            continue
        settled.add(action_key)
        if result.outcome is not DispatchOutcome.CONFIRMED:
            counts["unresolved"] += 1
            continue
        counts["confirmed"] += 1
        if row["obligation_id"] and _close_on_receipt(
            ctx, store, service, str(row["obligation_id"]), ActionId(action_key), clock.now()
        ):
            counts["closed"] += 1
    return DispatchReport(**counts)


def _close_on_receipt(
    ctx: TrustedContext,
    store: Store,
    service: ObligationService,
    obligation_id: str,
    action_id: ActionId,
    now: datetime,
) -> bool:
    """The obligation's transition, only on the verified domain receipt. A kind whose closure
    needs a receipt that does not exist yet stays open (`verifier_failed`), honestly."""
    with store.db.reader() as conn:
        receipt = conn.execute(
            "SELECT receipt_id FROM action_receipts WHERE owner_id = ? AND action_id = ?"
            " AND phase = ?",
            (ctx.owner_id, action_id, ReceiptPhase.DOMAIN_COMPLETED.value),
        ).fetchone()
    current = service.get_obligation(ctx, obligation_id)
    if receipt is None or current is None or current.state is ObligationState.PROPOSED:
        return False
    try:
        service.close_on_receipt(
            ctx,
            obligation_id,
            expected_revision=current.revision,
            receipt_id=receipt["receipt_id"],
            now=now,
        )
    except PaError as exc:
        if exc.category not in {ErrorCategory.VERIFIER_FAILED, ErrorCategory.STALE_REVISION}:
            raise
        return False
    return True
