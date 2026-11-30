"""The `workflows` section of the context pack (AD-35 section 3.5; D7.6c).

At most three active workflows that fit the owner's message, each as its name, its use-when line
(quoted as data) and its typed inputs, within the section's share of the pack, plus a coverage
line. Steps and constants never appear. It sets `state.listed_workflows`, which is the one thing
that makes the `workflow` tool visible in the turn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pa.agents.chat_context import untrusted
from pa.agents.tokens import estimate_tokens
from pa.core.action_workflows import ActionStepKind, StoredActionWorkflow, UseTarget
from pa.core.models import TrustedContext

if TYPE_CHECKING:
    from pa.action_workflows.services import ActionWorkflowServices
    from pa.agents.chat_state import TurnState

MAX_LISTED = 3
USE_WHEN_CHARS = (160, 80, 40)  # a long line is cut before a workflow is left out of the pack
HEADER = "Workflows (the workflow tool runs one):"


def needs_flight_skill(stored: StoredActionWorkflow) -> bool:
    """A `use(flight_offers)` step reads stored offers, which the flight skill gates."""
    return any(
        s.kind is ActionStepKind.USE and s.use is UseTarget.FLIGHT_OFFERS
        for s in stored.workflow.steps
    )


def _entry(stored: StoredActionWorkflow, limit: int) -> str:
    wf = stored.workflow
    inputs = ", ".join(f"{slot.name}:{slot.type.value}" for slot in wf.inputs)
    needs = " needs: flights skill" if needs_flight_skill(stored) else ""
    return f"- {wf.name}({inputs}){needs} {untrusted(wf.use_when, limit)}"


def _coverage(shown: int, total: int) -> str:
    return f"{shown} of {total} workflows shown"


def pack_lines(
    services: ActionWorkflowServices,
    ctx: TrustedContext,
    state: TurnState,
    message: str,
    room: int,
) -> list[str]:
    if not state.limits.writes:
        return []
    active = {s.workflow_id: s for s in services.store.list_active(ctx)}
    nominated = [
        active[hit.workflow_id]
        for hit in services.index.search(ctx, message, limit=MAX_LISTED)
        if hit.workflow_id in active
    ]
    entries: list[str] = []
    shown: list[str] = []
    for stored in nominated[:MAX_LISTED]:
        for limit in USE_WHEN_CHARS:
            entry = _entry(stored, limit)
            trial = [HEADER, *entries, entry, _coverage(len(entries) + 1, len(active))]
            if estimate_tokens("\n".join(trial)) <= room:
                entries.append(entry)
                shown.append(stored.workflow.name)
                break
        else:
            break
    if not shown:
        return []
    state.listed_workflows = tuple(shown)
    return [HEADER, *entries, _coverage(len(shown), len(active))]
