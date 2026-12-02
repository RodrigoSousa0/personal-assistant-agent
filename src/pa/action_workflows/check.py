"""Check pass: dry-run each draft against its source run, then reject it or switch a `reads`
workflow on (AD-35 sections 3.3, 11.1; D7.6c). Must never import `pa.channel`.

A draft is replayed with `RunMode.DRY_RUN`: read steps run again over a fresh, read-only turn, a
`pick` must choose the recorded ID from the recorded offered set, and a `change` step is rendered
to the arguments the live tool would use and compared with the recorded ones by canonical digest,
never dispatched. Any mismatch rejects the draft for good (a new shape drafts a new one). A pass
makes it `checked`, and then:

* `reads`: it switches itself on, and the owner gets the learned notice with an Undo, through
  `offers` (a held `skill_undo` tap, bound to the owner and the interface that asked);
* `changes`: nothing is switched on. The owner gets a held `workflow_on` item that only a spent
  typed app code can accept; if the source interface cannot hold items (the terminal), Telegram is
  tried when open, else the workflow stays `checked`.

Only the chooser needs the model, so the model lock is taken per chooser call, and a check makes at
most 4 of them. A model that is down leaves the draft for a later pass.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import anyio

from pa.action_workflows.chooser import ModelChooser
from pa.action_workflows.distil import recorded_calls
from pa.action_workflows.invoker import typed_inputs
from pa.action_workflows.offers import OfferStatus
from pa.action_workflows.report import PassReport
from pa.action_workflows.runner import (
    Choice,
    ChoiceContext,
    OfferedItem,
    RunMode,
    RunRequest,
    RunResult,
    RunStatus,
    StepRunner,
    ToolInvoker,
    call_of,
    unrecorded_args,
)
from pa.agents.role_tools import ChatBudget
from pa.core.action_workflows import (
    ActionStepKind,
    ActionTrace,
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    EffectClass,
    InputRef,
    ModelRole,
    StoredActionWorkflow,
)
from pa.core.clock import UtcDatetime
from pa.core.ids import EpisodeId, new_id
from pa.core.models import EpisodeBudget, OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)
MAX_PER_LOOK = 2
MAX_CHOOSER_CALLS = 4
_LATER = frozenset({ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.RATE_LIMITED})


@runtime_checkable
class CheckReads(Protocol):
    """What the check needs besides the stores: a read-only invoker over a fresh turn dated at the
    source message. The idle step has no chat environment of its own, so the wiring passes the
    index object that also holds one (`ops.awf_wiring.LateCheckingIndex`).
    shortcut: this rides on the index until `IdleDeps` carries it, which is a core change."""

    def reader(self, ctx: TrustedContext, sent_at: UtcDatetime) -> ToolInvoker: ...


class _LockedChooser:
    """The chooser, with the model lock taken for each call only."""

    def __init__(self, inner: ModelChooser, lock: anyio.Lock) -> None:
        self._inner = inner
        self._lock = lock

    @property
    def calls(self) -> int:
        return self._inner.calls

    async def choose(self, items: Sequence[OfferedItem], context: ChoiceContext) -> Choice:
        async with self._lock:
            return await self._inner.choose(items, context)


def recorded_inputs(workflow: ActionWorkflow, trace: ActionTrace) -> dict[str, str]:
    """The values of the workflow's inputs as the source run had them: the traced argument that
    each step binds to an input. A value that was not kept is absent, and the check then rejects
    the draft as not replayable."""
    values: dict[str, str] = {}
    for step in workflow.steps:
        if step.kind in (ActionStepKind.PICK, ActionStepKind.STOP_BEFORE_EFFECT):
            continue
        call = call_of(workflow.steps, step.index, recorded_calls(trace))
        if call is None:
            continue
        recorded = {a.name: a.value for a in call.args}
        for name, binding in step.args.items():
            value = recorded.get(name)
            if isinstance(binding, InputRef) and value is not None:
                values.setdefault(binding.name, value)
    return values


async def check_pass(deps: IdleDeps) -> PassReport:
    ctx = deps.ctx
    settled = calls = 0
    # A reads workflow left `checked` (an offer or the switch-on failed) is finished first.
    checked = await deps.blocking(lambda: deps.store.list(ctx, (ActionWorkflowState.CHECKED,)))
    stuck = [c for c in checked if c.workflow.effect_class is EffectClass.READS]
    looked = 0
    for stored in stuck:
        source = stored.workflow.source_trace_id
        trace = await deps.blocking(lambda s=source: deps.traces.get(ctx, s))
        if trace is None:  # pruned after 30 days: it cannot be finished and must not hold a slot
            continue
        await _finish(deps, stored, trace)
        settled += 1
        looked += 1
        if looked == MAX_PER_LOOK:
            break
    reads = deps.index if isinstance(deps.index, CheckReads) else None
    drafts = await deps.blocking(lambda: deps.store.list(ctx, (ActionWorkflowState.DRAFT,)))
    if not drafts:
        return PassReport(settled)
    if reads is None:
        return PassReport(settled, unavailable=True)  # nothing can be replayed without a source
    for stored in drafts[:MAX_PER_LOOK]:
        done, used, later = await _check_one(deps, reads, stored)
        calls += used
        if later:
            return PassReport(settled, calls, unavailable=True)
        settled += done
    return PassReport(settled, calls)


async def _check_one(
    deps: IdleDeps, reads: CheckReads, stored: StoredActionWorkflow
) -> tuple[int, int, bool]:
    """(settled, model calls, try again later)."""
    ctx = deps.ctx
    trace = await deps.blocking(lambda: deps.traces.get(ctx, stored.workflow.source_trace_id))
    if trace is None:
        return await _reject(deps, stored, "no_trace", 0)
    try:
        inputs = typed_inputs(stored.workflow, recorded_inputs(stored.workflow, trace), trace.at)
    except PaError:
        return await _reject(deps, stored, "inputs_not_recorded", 0)
    used = recorded_calls(trace)
    for step in stored.workflow.steps:
        call = call_of(stored.workflow.steps, step.index, used)
        if step.kind is ActionStepKind.CHANGE and (call is None or unrecorded_args(step, call)):
            return await _reject(deps, stored, "inputs_not_recorded", 0)  # fail closed
    episode = EpisodeBudget(episode_id=EpisodeId(new_id("episode")), max_calls=MAX_CHOOSER_CALLS)
    budget = ChatBudget(episode)
    chooser = _LockedChooser(ModelChooser(deps.model, budget), deps.model_lock)
    result = await StepRunner().run(
        RunRequest(
            ctx=ctx,
            workflow=stored,
            inputs=inputs,
            mode=RunMode.DRY_RUN,
            invoker=reads.reader(ctx, trace.at),
            chooser=chooser,
            recorded=trace,
        )
    )
    outcome = "failed" if result.category is not None else "ok"
    for _ in range(result.model_calls):
        await deps.blocking(lambda: deps.store.record_model_call(ctx, ModelRole.CHOOSER, outcome))
    if result.category in _LATER:
        return 0, result.model_calls, True  # the model or a source is down: try again later
    if not _finished(stored.workflow, result):
        return await _reject(deps, stored, _reason(result), result.model_calls)
    await _pass(deps, stored, trace)
    return 1, result.model_calls, False


def _finished(workflow: ActionWorkflow, result: RunResult) -> bool:
    """A run that completed, or one that stopped at the workflow's own last step (a flight
    workflow ends in a stop before the effect). Every earlier step matched, or the run would have
    ended on it."""
    if result.status is RunStatus.COMPLETED:
        return True
    last = workflow.steps[-1]
    return (
        result.status is RunStatus.STOPPED_BEFORE_EFFECT
        and last.kind is ActionStepKind.STOP_BEFORE_EFFECT
        and result.steps[-1].index == last.index
    )


def _reason(result: RunResult) -> str:
    return "check_" + (result.category.value if result.category else result.status.value)


async def _decided(deps: IdleDeps, stored: StoredActionWorkflow) -> None:
    """The draft is checked or rejected: its source trace no longer needs its argument values."""
    trace_id = stored.workflow.source_trace_id
    await deps.blocking(lambda: deps.traces.blank(deps.ctx, trace_id))


async def _reject(
    deps: IdleDeps, stored: StoredActionWorkflow, reason: str, calls: int
) -> tuple[int, int, bool]:
    await deps.blocking(
        lambda: deps.store.set_state(
            deps.ctx,
            stored.workflow_id,
            stored.version,
            ActionWorkflowState.REJECTED,
            stored.payload_hash,
            reason=reason,
        )
    )
    await _decided(deps, stored)
    return 1, calls, False


async def _pass(deps: IdleDeps, stored: StoredActionWorkflow, trace: ActionTrace) -> None:
    ctx = deps.ctx
    checked = await deps.blocking(
        lambda: deps.store.set_state(
            ctx,
            stored.workflow_id,
            stored.version,
            ActionWorkflowState.CHECKED,
            stored.payload_hash,
            reason="check_passed",
        )
    )
    await _decided(deps, stored)
    await _finish(deps, checked, trace)


async def _finish(deps: IdleDeps, checked: StoredActionWorkflow, trace: ActionTrace) -> None:
    """Tell the owner and, for a reads workflow, switch it on. A failure is logged by class and
    leaves the workflow `checked`, so the next look finishes it. The Undo is offered before the
    switch-on, so a workflow is never on with no way for the owner to undo it."""
    ctx, asked, resource = deps.ctx, trace.interface, trace.resource_id
    try:
        if checked.workflow.effect_class is EffectClass.READS:
            await deps.blocking(lambda: deps.offers.offer_undo(ctx, checked, asked, resource))
            await deps.blocking(
                lambda: deps.lifecycle.activate(
                    ctx, checked, ActivationVia.AUTO_READS, expected_hash=checked.payload_hash
                )
            )
            return
        held = await deps.blocking(
            lambda: deps.offers.offer_switch_on(ctx, checked, asked, resource)
        )
        if held.status is OfferStatus.UNAVAILABLE and deps.channel is not None:
            chat = deps.channel.adapter.chat_id
            await deps.blocking(
                lambda: deps.offers.offer_switch_on(ctx, checked, OwnerInterface.TELEGRAM, chat)
            )
    except PaError as exc:
        _LOG.warning("action workflow not finished (%s)", exc.category.value)
