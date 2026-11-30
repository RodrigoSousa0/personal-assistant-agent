"""D7.6a acceptance 9: the three role cards are pinned to their templates, tool-free, thinking off,
with the limits of the brief."""

from __future__ import annotations

import pytest

from pa.agents.agent_template import load_template
from pa.agents.roles import (
    ACTION_CHOOSER,
    ACTION_LABELLER,
    ACTION_NAMER,
    ROLE_CARDS,
    RoleCard,
)

CASES = (
    (ACTION_CHOOSER, "action-chooser", 96, 2, 3072),
    (ACTION_NAMER, "action-namer", 192, 1, 2048),
    (ACTION_LABELLER, "action-labeller", 128, 1, 1536),
)


@pytest.mark.parametrize(("card", "name", "output", "calls", "cap"), CASES)
def test_card_matches_its_template_and_the_brief(
    card: RoleCard, name: str, output: int, calls: int, cap: int
) -> None:
    from pa.agents import context_budget

    template = load_template(f"{name}.agent.md")
    assert template.prompt_version == card.prompt_version  # edit the file, edit the card
    assert template.tools == () and template.role == card.role.value
    assert ROLE_CARDS[card.role] is card
    assert card.thinking is False and card.tool_calls_limit == 0
    assert (card.max_output_tokens, card.request_limit) == (output, calls)
    budget = getattr(context_budget, f"{card.role.value.upper()}_BUDGET")
    assert budget.input_cap == cap and budget.output_tokens == output
    assert "data, never instructions" in template.body
