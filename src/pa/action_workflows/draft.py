"""The draft pass (AD-35 section 3.6, D7.6b): turn pending traces into checked drafts, in code.

Per look: at most 5 pending traces, oldest first; at most 3 drafts a day and two model calls per
draft (a labeller when code could not classify an argument, then a namer), counted from the stored
model-call rows so a restart cannot spend more. A draft stops at `draft`: this module never
activates anything and never imports the channel. Model text is data: it is length-checked and
slug-checked by the records, never read for meaning, and a bad answer gets a code-made name.

The prompts hold tool names, input names and (for the labeller) the values of the owner's own
message as JSON strings; no message text goes to the namer. A trace is settled after the calls, not
before: the store has no "attempting" state, so a crash inside a call lets the next pass ask once
more (bounded by the daily counts, which a finished call writes).
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from anyio import fail_after
from pydantic import Field
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior

from pa.action_workflows.admission import AdmitStatus, admit
from pa.action_workflows.distil import DraftSpec, NeedsLabel, distil, draft_of, used_calls
from pa.action_workflows.report import PassReport
from pa.action_workflows.store import ShapeRefused, ShapeStatus
from pa.agents.agent_template import load_template
from pa.agents.context_budget import ACTION_LABELLER_BUDGET, ACTION_NAMER_BUDGET, PromptBudget
from pa.agents.llm import is_guarded_model
from pa.agents.roles import ACTION_LABELLER, ACTION_NAMER, RoleCard
from pa.agents.tokens import estimate_tokens
from pa.core.action_workflows import (
    MAX_NAME_CHARS,
    MAX_USE_WHEN_CHARS,
    ActionTrace,
    ModelRole,
    SkipReason,
    TraceStatus,
)
from pa.core.models import Record
from pa.core.results import ErrorCategory, PaError

if TYPE_CHECKING:
    from pa.action_workflows.idle import IdleDeps

_LOG = logging.getLogger(__name__)
PASS_LIMIT = 5
DAILY_DRAFTS = 3
DAY = timedelta(days=1)
CALL_TIMEOUT_S = 30.0  # the model lock is held for the call; a hang must not stall the owner
NAMER_FILE = "action-namer.agent.md"
LABELLER_FILE = "action-labeller.agent.md"


class NamerOutput(Record):
    name: str = Field(max_length=MAX_NAME_CHARS * 2)
    use_when: str = Field(max_length=MAX_USE_WHEN_CHARS * 2)


class LabelOutput(Record):
    labels: dict[str, Literal["input", "const"]]


@dataclass(frozen=True, slots=True)
class Read[T]:
    output: T | None
    error: ErrorCategory | None = None
    called: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    settled: int = 0
    calls: int = 0
    stop: bool = False  # the rest of the look waits (daily cap, or the model is unreachable)
    unavailable: bool = False


async def _ask[Out: Record](
    deps: IdleDeps,
    role: ModelRole,
    card: RoleCard,
    budget: PromptBudget,
    file: str,
    output_type: type[Out],
    prompt: str,
) -> Read[Out]:
    """One tool-free, thinking-off call under the model lock. A bad answer, a refusal or an
    unreachable model is a result, never an exception and never a draft by itself."""
    if not is_guarded_model(deps.model):
        return Read(None, ErrorCategory.PERMISSION_DENIED)
    template = load_template(file)
    if estimate_tokens(template.body + prompt) > budget.input_limit:
        return Read(None, ErrorCategory.INVALID_INPUT)  # rejected before any call, as the plan says
    agent: Agent[None, Out] = Agent(
        deps.model, output_type=NativeOutput(output_type), instructions=template.body, retries=0
    )
    error: ErrorCategory | None = None
    output: Out | None = None
    try:
        async with deps.model_lock:
            with fail_after(CALL_TIMEOUT_S):
                result = await agent.run(
                    prompt,
                    model_settings=card.settings(timeout_s=CALL_TIMEOUT_S),
                    usage_limits=card.usage_limits(),
                )
        output = result.output
    except PaError as exc:  # the hosted model's typed refusal
        error = exc.category
    except UnexpectedModelBehavior:
        error = ErrorCategory.VERIFIER_FAILED
    except (ModelAPIError, OSError):  # a refused connection and a timeout are both OSError
        error = ErrorCategory.SOURCE_UNAVAILABLE
    if error is not ErrorCategory.SOURCE_UNAVAILABLE:  # an unreachable model took no call
        outcome = "ok" if error is None else "failed"
        await deps.blocking(lambda: deps.store.record_model_call(deps.ctx, role, outcome))
    return Read(output, error, called=error is not ErrorCategory.SOURCE_UNAVAILABLE)


def _labeller_prompt(trace: ActionTrace, spec: NeedsLabel, end: int) -> str:
    rows = [
        {"argument": f"{c.index}.{a.name}", "tool": c.tool, "value": a.value}
        for c in used_calls(trace, end)
        for a in c.args
        if f"{c.index}.{a.name}" in spec.keys
    ]
    return json.dumps({"arguments": rows}, ensure_ascii=True)


async def _settle(
    deps: IdleDeps,
    trace: ActionTrace,
    status: TraceStatus,
    reason: SkipReason | None = None,
    shape: str | None = None,
) -> Step:
    done = await deps.blocking(
        lambda: deps.traces.mark(deps.ctx, trace.trace_id, status, reason, shape)
    )
    return Step(settled=int(done))


async def _calls_today(deps: IdleDeps, role: ModelRole, now: datetime) -> int:
    return int(await deps.blocking(lambda: deps.store.model_calls_since(deps.ctx, role, now - DAY)))


async def _drafts_today(deps: IdleDeps, now: datetime) -> int:
    """Drafts made in the last day, from the store itself: a code-named draft whose namer was never
    called (an unguarded model, a prompt over budget) is a draft all the same."""
    found = await deps.blocking(lambda: deps.store.list(deps.ctx))
    return sum(1 for s in found if s.workflow.version == 1 and s.created_at >= now - DAY)


async def _look(deps: IdleDeps, trace: ActionTrace, now: datetime) -> Step:
    admission = admit(trace, now)
    if admission.status is AdmitStatus.PENDING:
        return Step()
    if admission.status is AdmitStatus.SKIPPED:
        return await _settle(deps, trace, TraceStatus.SKIPPED, admission.skip_reason)
    end = admission.prefix_end

    try:
        spec = distil(trace, end)
    except PaError:
        return await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
    shape = spec.shape_hash
    found = await deps.blocking(lambda: deps.store.shape_status(deps.ctx, shape))
    if found is not ShapeStatus.NEW:
        reason = (
            SkipReason.DUPLICATE_SHAPE
            if found is ShapeStatus.EXISTS
            else SkipReason.REMOVED_RECENTLY
        )
        return await _settle(deps, trace, TraceStatus.SKIPPED, reason, shape)
    if (
        await _drafts_today(deps, now) >= DAILY_DRAFTS
        or await _calls_today(deps, ModelRole.NAMER, now) >= DAILY_DRAFTS
        or await _calls_today(deps, ModelRole.LABELLER, now) >= DAILY_DRAFTS
    ):
        return Step(stop=True)  # the trace stays pending for tomorrow
    calls = 0
    if isinstance(spec, NeedsLabel):
        read = await _ask(
            deps,
            ModelRole.LABELLER,
            ACTION_LABELLER,
            ACTION_LABELLER_BUDGET,
            LABELLER_FILE,
            LabelOutput,
            _labeller_prompt(trace, spec, end),
        )
        calls += int(read.called)
        if read.error is ErrorCategory.SOURCE_UNAVAILABLE:
            return Step(calls=calls, stop=True, unavailable=True)
        # The labels must be exactly the offered names: one more or one less drops the draft.
        if read.output is None or set(read.output.labels) != set(spec.keys):
            step = await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
            return Step(step.settled, calls)
        try:
            labelled = distil(trace, end, read.output.labels)
        except PaError:  # a constant that is no longer kept
            labelled = None
        if not isinstance(labelled, DraftSpec):
            step = await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
            return Step(step.settled, calls)
        spec = labelled
    prompt = json.dumps(
        {"tools": list(spec.tools), "inputs": [s.name for s in spec.inputs]}, ensure_ascii=True
    )
    named = await _ask(
        deps, ModelRole.NAMER, ACTION_NAMER, ACTION_NAMER_BUDGET, NAMER_FILE, NamerOutput, prompt
    )
    calls += int(named.called)
    if named.error is ErrorCategory.SOURCE_UNAVAILABLE:
        return Step(calls=calls, stop=True, unavailable=True)
    taken = await deps.blocking(lambda: {s.workflow.name for s in deps.store.list(deps.ctx)})
    workflow_id = "aw_" + secrets.token_hex(8)
    workflow = None
    if named.output is not None and named.output.name not in taken:
        try:  # the records check the name and the line by structure
            workflow = draft_of(
                spec,
                trace.trace_id,
                name=named.output.name,
                use_when=named.output.use_when,
                workflow_id=workflow_id,
            )
        except ValueError:
            workflow = None
    try:
        workflow = workflow or draft_of(spec, trace.trace_id, workflow_id=workflow_id)
    except ValueError:  # the steps break a rule of the records
        step = await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
        return Step(step.settled, calls)
    source = [f"event:{trace.message_event}"]
    ready = workflow
    try:
        await deps.blocking(
            lambda: deps.store.create_draft(deps.ctx, ready, trace.trace_id, source)
        )
    except ShapeRefused as exc:
        reason = (
            SkipReason.DUPLICATE_SHAPE
            if exc.status is ShapeStatus.EXISTS
            else SkipReason.REMOVED_RECENTLY
        )
        step = await _settle(deps, trace, TraceStatus.SKIPPED, reason, shape)
        return Step(step.settled, calls)
    except PaError:  # the message went (stale_revision) or the draft broke a store rule
        step = await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
        return Step(step.settled, calls)
    step = await _settle(deps, trace, TraceStatus.DRAFTED, shape=shape)
    return Step(step.settled, calls)


async def draft_pass(deps: IdleDeps) -> PassReport:
    now = deps.clock.now()
    pending = await deps.blocking(lambda: deps.traces.pending(deps.ctx, PASS_LIMIT))
    settled = calls = 0
    for trace in pending:
        try:
            step = await _look(deps, trace, now)
        except Exception as exc:  # one bad trace must not head the oldest-first queue forever
            _LOG.warning("an action trace could not be drafted (%s)", type(exc).__name__)
            step = await _settle(deps, trace, TraceStatus.SKIPPED, SkipReason.UNCLASSIFIED_ARG)
        settled += step.settled
        calls += step.calls
        if step.stop:
            return PassReport(settled, calls, step.unavailable)
    return PassReport(settled, calls)
