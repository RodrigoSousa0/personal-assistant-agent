"""The trace side of the call-site hooks (D7.6b fills these three; today each does nothing).

`hooks.py` delegates here, so the chat path and the supervisor never change when the bodies arrive.
Rules the bodies must keep (AD-35 sections 3.2 and 11.5):

* only an authenticated owner turn is traced (`TurnLimits.writes`), from any of the three
  interfaces; a `lan` turn never is;
* the hook runs after the turn, never inside a model call, and a fault in it must never change what
  the turn answered (catch, log the class, move on);
* the turn's own `tainted_direct`, `confirmations` and `edits` say whether a change was held: the
  `category` of `TurnState.trace` is `None` for a success and for a held change alike.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from pa.core.action_workflows import ActionWorkflow
from pa.core.models import TrustedContext

if TYPE_CHECKING:
    from pa.action_workflows.traces import ActionTraceStore
    from pa.agents.chat import ChatOutcome
    from pa.agents.chat_state import TurnLimits, TurnState
    from pa.agents.chat_tools import ChatEnv, ToolDeps


def record_call(
    deps: ToolDeps,
    tool: str,
    args: Mapping[str, object],
    result: str,
    category: str | None,
) -> None:
    """One tool call finished inside `guarded`. `args` are under the keys `guarded` received (some
    are one letter): `pa.core.action_workflows.GUARDED_ARG_NAMES` maps them to argument names."""
    return None


def after_turn(
    env: ChatEnv,
    ctx: TrustedContext,
    state: TurnState,
    outcome: ChatOutcome,
    limits: TurnLimits | None,
) -> None:
    """The turn is over and its plan is built: store its `ActionTrace` (`state.calls`)."""
    return None


def redistil(ctx: TrustedContext, trace_id: str, traces: ActionTraceStore) -> ActionWorkflow | None:
    """The model-free distiller on a stored trace: the workflow code would draft from it now, or
    None. D7.6e's review uses it to make a fix version. `traces` is the one place a trace is read:
    the hooks hold no global state."""
    return None
