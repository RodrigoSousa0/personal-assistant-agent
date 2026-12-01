"""The one chat tool of learned action workflows: `workflow(name, inputs)` (AD-35 section 3.5;
D7.6c). The only module that registers a tool.

It is hidden unless the pack listed a workflow in this turn (`state.listed_workflows`), closed in a
`lan` turn (it runs through `guarded`, so `allowed_tools` denies it) and absent when the agent has
no edit tools. Only a name the pack listed runs, only an active workflow of this owner (the store
is owner-scoped), and the inputs are typed by code. Each step then calls the same tool body the
chat agent would, so every limit, hold and taint of the direct call applies unchanged.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from dataclasses import replace

from pydantic_ai import RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from pa.action_workflows.invoker import LiveInvoker, typed_inputs
from pa.action_workflows.pack import needs_flight_skill
from pa.action_workflows.runner import RunMode, RunRecord, RunRequest, RunResult, RunStatus
from pa.action_workflows.store import WorkflowSignal
from pa.agents.chat_flights import SKILL as FLIGHT_SKILL
from pa.agents.chat_tools import ToolDeps, clip_lines, data_block, guarded, slim_schema
from pa.channel.result_lines import object_line
from pa.core.action_workflows import ActionWorkflowState, ModelRole, SignalKind
from pa.core.results import ErrorCategory, PaError

logger = logging.getLogger(__name__)
TOOL_NAME = "workflow"
# Fixed, code-written: no model or owner text. The model reads the skill, then calls again.
SKILL_FIRST = (
    f"read the {FLIGHT_SKILL} skill first (skill view {FLIGHT_SKILL}),"
    " then call this workflow again"
)
DESCRIPTION = "Run a listed workflow instead of its steps."
_SIGNALS = {
    RunStatus.AMBIGUOUS: SignalKind.PICK_AMBIGUOUS,
    RunStatus.FAILED: SignalKind.STEP_FAILED,
    RunStatus.UNKNOWN_RECEIPT: SignalKind.UNKNOWN_RECEIPT,
}


async def workflow(ctx: RunContext[ToolDeps], name: str, inputs: dict[str, str | int]) -> str:
    deps = ctx.deps
    # The local model copies the whole pack entry, `what-is-on(day:date)` (measured, 3 of 3). A
    # name is a slug and never holds "(", so the cut changes no real name; the listed check stays.
    name = name.split("(", 1)[0].strip()
    args: dict[str, object] = {"n": name, "i": sorted(inputs.items())}

    async def body() -> str:
        env, state = deps.env, deps.state
        services = env.action_workflows
        if services is None or state.chooser is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "workflows are not available here")
        if name not in state.listed_workflows:
            raise PaError(ErrorCategory.INVALID_INPUT, "that is not a workflow listed this turn")
        active = await env.blocking(lambda: services.store.list_active(deps.ctx))
        found = [s for s in active if s.workflow.name == name]
        if len(found) != 1 or found[0].state is not ActionWorkflowState.ACTIVE:
            raise PaError(ErrorCategory.INVALID_INPUT, "no one active workflow has that name")
        stored = found[0]
        if needs_flight_skill(stored) and FLIGHT_SKILL not in state.loaded_skills:
            # Code never grants a skill to the live turn: the model loads it and calls again.
            raise PaError(ErrorCategory.PERMISSION_DENIED, SKILL_FIRST)
        typed = typed_inputs(stored.workflow, inputs, state.sent_at)
        invoker = LiveInvoker(ctx)
        result = await services.runner.run(
            RunRequest(
                ctx=deps.ctx,
                workflow=stored,
                inputs=typed,
                mode=RunMode.LIVE,
                invoker=invoker,
                chooser=state.chooser,
            )
        )
        state.workflow_run = True  # so the trace hook never learns a replay as a new action
        try:
            await env.blocking(lambda: _record(deps, stored.workflow_id, stored.version, result))
        except sqlite3.Error as exc:  # the steps already ran: a ledger fault must not hide that
            logger.warning("action workflow run not recorded (%s)", type(exc).__name__)
        state.add_effect(str(object_line("awf_used", f"{name} v{stored.version}", state.language)))
        return _answer(deps, result, invoker.texts)

    return await guarded(ctx, TOOL_NAME, args, body)


def _record(deps: ToolDeps, workflow_id: str, version: int, result: RunResult) -> None:
    """The run row, the use count and the signal. One row per (turn, workflow, call number), so a
    re-delivered message that runs it again adds none."""
    env, state = deps.env, deps.state
    services = env.action_workflows
    if services is None:
        return
    key = f"{state.turn_id}|{workflow_id}|{state.next_seq('awf_run')}"
    now = env.clock.now()
    services.store.record_run(
        deps.ctx,
        RunRecord(
            run_id="run_" + hashlib.sha256(key.encode()).hexdigest()[:32],
            workflow_id=workflow_id,
            version=version,
            turn_id=state.turn_id,
            at=now,
            status=result.status,
            category=result.category,
            model_calls=result.model_calls,
            mode=RunMode.LIVE,
        ),
    )
    services.store.touch_used(deps.ctx, workflow_id, version)
    outcome = "failed" if result.category is not None else "ok"
    for _ in range(result.model_calls):
        services.store.record_model_call(deps.ctx, ModelRole.CHOOSER, outcome)
    kind = _SIGNALS.get(result.status)
    if kind is not None:
        services.store.record_signal(
            deps.ctx,
            WorkflowSignal(
                workflow_id=workflow_id, version=version, kind=kind, at=now, turn_id=state.turn_id
            ),
        )


def _answer(deps: ToolDeps, result: RunResult, texts: list[str]) -> str:
    """The result the model answers from. A step's own result comes back as the tool gave it; a
    run that stopped says where, in fixed words, and never claims more than was done."""
    step = result.steps[-1].index if result.steps else 0
    shown = clip_lines("\n".join(texts).split("\n")) if texts else ""
    match result.status:
        case RunStatus.COMPLETED:
            return f"{shown}\nok: workflow done".strip()
        case RunStatus.STOPPED_BEFORE_EFFECT:
            return f"{shown}\nstopped: workflow ends before its effect; nothing was done".strip()
        case RunStatus.HELD:
            return (
                f"{shown}\nneeds_confirmation: workflow stopped at step {step}; the owner is"
                " asked to confirm; nothing has changed yet. Do not call this tool again."
            ).strip()
        case RunStatus.AMBIGUOUS:
            options = data_block(deps, "workflow", "\n".join(result.lines))
            return f"ambiguous: workflow stopped at step {step}; ask the owner which one\n{options}"
        case _:
            category = result.category or ErrorCategory.VERIFIER_FAILED
            raise PaError(category, f"the workflow stopped at step {step}; nothing was retried")


async def prepare_tool(
    ctx: RunContext[ToolDeps], definition: ToolDefinition
) -> ToolDefinition | None:
    if not ctx.deps.state.listed_workflows:
        return None
    slim = await slim_schema(ctx, definition)
    # The nested schema of `inputs` only costs tokens: the values are typed by code on arrival.
    properties = {**slim.parameters_json_schema["properties"], "inputs": {"type": "object"}}
    return replace(
        slim, parameters_json_schema={**slim.parameters_json_schema, "properties": properties}
    )


def workflow_tool() -> Tool[ToolDeps]:
    return Tool(
        workflow,
        takes_ctx=True,
        name=TOOL_NAME,
        description=DESCRIPTION,
        max_retries=0,  # an effect-bearing run is never retried by the framework
        sequential=True,
        prepare=prepare_tool,
    )


__all__ = ["TOOL_NAME", "workflow", "workflow_tool"]
