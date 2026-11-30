"""The run side of the call-site hooks (D7.6c fills these three functions; today each does nothing).

`hooks.py` delegates here. The bodies keep these rules (AD-35 sections 3.5, 11.3):

* the pack lists a workflow only for an authenticated owner turn that may write, and sets
  `state.listed_workflows` to the IDs it listed, which is the one thing that makes the `workflow`
  tool visible in that turn (the `prepare` gate); the extra schema is counted against the input cap;
* the chooser is the role card `ACTION_CHOOSER`, charged to the turn's `ChatBudget` (at most 6 of
  the 8 calls of the run), thinking off, no tools, one repair;
* `workflow_tools` is empty with `edits=False`, which is the evaluation switch, and the one tool is
  registered in `chat_tool.py` only.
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
    return None


def workflow_pack_lines(
    services: ActionWorkflowServices,
    ctx: TrustedContext,
    state: TurnState,
    message: str,
    room: int,
) -> list[str]:
    """The pack section: at most 3 active workflows for `message`, within `room` tokens."""
    return []


def workflow_tools(*, edits: bool) -> list[Tool[ToolDeps]]:
    """The `workflow` chat tool, or none."""
    return []
