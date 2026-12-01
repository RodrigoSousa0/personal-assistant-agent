"""The fixed call sites of action workflows (AD-35, D7.6a): what the chat path calls.

Each function only delegates, to `trace_hooks` (D7.6b) or `chat_hooks` (D7.6c), so the one-line call
sites in `chat_tools.py`, `chat.py` and `chat_context.py` never change again. Every function is a
no-op until its slice fills the module behind it, and none may raise into the turn: a fault in a
learned-workflow hook must never change what the owner is told.

Signatures follow the brief, with two additions the brief could not avoid: `workflow_pack_lines`
and `redistil` take the services (or the trace store) as an argument, because a hook that read them
from a module global would hold hidden state that tests and a second process could not isolate.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from pa.action_workflows import chat_hooks, trace_hooks
from pa.core.action_workflows import ActionWorkflow
from pa.core.models import TrustedContext

if TYPE_CHECKING:
    from pydantic_ai import Tool
    from pydantic_ai.models import Model

    from pa.action_workflows.services import ActionWorkflowServices
    from pa.action_workflows.traces import SqliteActionTraceStore
    from pa.agents.chat import ChatOutcome
    from pa.agents.chat_state import TurnLimits, TurnState
    from pa.agents.chat_tools import ChatEnv, ToolDeps
    from pa.agents.role_tools import ChatBudget

_LOG = logging.getLogger(__name__)


def _safely(hook: Callable[..., None], *args: object) -> None:
    """The two hooks that run inside a turn never change what it answers: a fault is logged by
    class and dropped."""
    try:
        hook(*args)
    except Exception as exc:
        _LOG.warning("action workflow hook failed (%s)", type(exc).__name__)


def _or[T](default: T, hook: Callable[..., T], *args: object, **kwargs: object) -> T:
    """The hooks that feed a turn (the chooser, the pack lines, the tool list) answer `default`
    when they fail, so a fault in a learned workflow never changes the turn or its pack."""
    try:
        return hook(*args, **kwargs)
    except Exception as exc:
        _LOG.warning("action workflow hook failed (%s)", type(exc).__name__)
        return default


def record_call(
    deps: ToolDeps,
    tool: str,
    args: Mapping[str, object],
    result: str,
    category: str | None,
) -> None:
    _safely(trace_hooks.record_call, deps, tool, args, result, category)


def after_turn(
    env: ChatEnv,
    ctx: TrustedContext,
    state: TurnState,
    outcome: ChatOutcome,
    limits: TurnLimits | None,
) -> None:
    _safely(trace_hooks.after_turn, env, ctx, state, outcome, limits)


def redistil(
    ctx: TrustedContext, trace_id: str, traces: SqliteActionTraceStore
) -> ActionWorkflow | None:
    return trace_hooks.redistil(ctx, trace_id, traces)


def attach_chooser(state: TurnState, model: Model, budget: ChatBudget) -> None:
    _or(None, chat_hooks.attach_chooser, state, model, budget)


def workflow_pack_lines(
    services: ActionWorkflowServices,
    ctx: TrustedContext,
    state: TurnState,
    message: str,
    room: int,
) -> list[str]:
    return _or([], chat_hooks.workflow_pack_lines, services, ctx, state, message, room)


def workflow_tools(*, edits: bool) -> list[Tool[ToolDeps]]:
    return _or([], chat_hooks.workflow_tools, edits=edits)
