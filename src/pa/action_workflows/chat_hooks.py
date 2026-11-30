"""The run side of the call-site hooks (D7.6c). `hooks.py` delegates here and catches any fault.

Rules these keep (AD-35 sections 3.5, 11.3):

* the pack lists a workflow only for an authenticated owner turn that may write, and sets
  `state.listed_workflows` to the names it listed, which is the one thing that makes the
  `workflow` tool visible in that turn (the `prepare` gate);
* the chooser is the role card `ACTION_CHOOSER`, charged to the turn's `ChatBudget`, thinking off,
  no tools, one repair;
* `workflow_tools` is empty with `edits=False`, which is the evaluation switch, and the one tool is
  registered in `chat_tool.py` only.

The imports are inside the functions because the chat tools import `hooks`, which imports this.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pa.core.models import TrustedContext

if TYPE_CHECKING:
    from pydantic_ai import Tool
    from pydantic_ai.models import Model

    from pa.action_workflows.services import ActionWorkflowServices
    from pa.agents.chat_state import TurnState
    from pa.agents.chat_tools import ToolDeps
    from pa.agents.role_tools import ChatBudget


def attach_chooser(state: TurnState, model: Model, budget: ChatBudget) -> None:
    """Give the turn its chooser, built over `model` and charged to `budget`."""
    from pa.action_workflows.chooser import ModelChooser

    state.chooser = ModelChooser(model, budget)


def workflow_pack_lines(
    services: ActionWorkflowServices,
    ctx: TrustedContext,
    state: TurnState,
    message: str,
    room: int,
) -> list[str]:
    """The pack section: at most 3 active workflows for `message`, within `room` tokens."""
    from pa.action_workflows.pack import pack_lines

    return pack_lines(services, ctx, state, message, room)


def workflow_tools(*, edits: bool) -> list[Tool[ToolDeps]]:
    """The `workflow` chat tool, or none."""
    if not edits:
        return []
    from pa.action_workflows.chat_tool import workflow_tool

    return [workflow_tool()]
