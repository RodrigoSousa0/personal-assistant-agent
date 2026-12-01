"""Role cards stay inside the shared budget rules and agree with the prompt text they version."""

from __future__ import annotations

import pytest

from pa.agents import runtime
from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.planner import planner_template
from pa.agents.roles import PLANNER, ROLE_CARDS, SPECIALIST, RoleCard, RoleName
from pa.core.models import EpisodeBudget
from pa.ingest import triage_prompt
from pa.skills import learning
from pa.workflows import distill


def test_every_role_has_exactly_one_card() -> None:
    assert set(ROLE_CARDS) == set(RoleName)
    assert all(card.role is name for name, card in ROLE_CARDS.items())


@pytest.mark.parametrize("card", ROLE_CARDS.values(), ids=lambda c: c.role.value)
def test_card_respects_budget_rules(card: RoleCard) -> None:
    # Measured on qwen3.5: thinking on spent the output budget before any JSON (docs/probes).
    assert card.thinking is False
    assert 1 <= card.max_output_tokens <= TRIAGE_BUDGET.output_tokens
    assert 1 <= card.request_limit <= EpisodeBudget.model_fields["max_calls"].default
    assert card.tool_calls_limit >= 0
    settings = card.settings(timeout_s=30)
    assert settings.get("max_retries") == 0  # no hidden retries in the model path
    assert settings.get("thinking") is False


def test_tool_free_roles_get_no_tool_allowance() -> None:
    for card in ROLE_CARDS.values():
        limits = card.usage_limits()
        assert limits.request_limit == card.request_limit
        if card.tool_calls_limit == 0:
            assert limits.tool_calls_limit is None


def test_the_specialist_and_the_planner_fit_one_episode_together() -> None:
    """AD-37: code routes to the specialist (no orchestrator hop), and the planner's one call
    shares the preparation's episode."""
    episode_calls = EpisodeBudget.model_fields["max_calls"].default
    assert SPECIALIST.request_limit + PLANNER.request_limit <= episode_calls


def test_the_orchestrator_role_is_gone_and_the_planner_is_a_tool_free_card() -> None:
    assert "orchestrator" not in {role.value for role in RoleName}
    assert not hasattr(runtime, "ORCHESTRATOR") and not hasattr(runtime, "_ORCHESTRATOR")
    assert ROLE_CARDS[RoleName.PLANNER] is PLANNER
    assert PLANNER.tool_calls_limit == 0 and PLANNER.request_limit == 1
    assert PLANNER.thinking is False and PLANNER.max_output_tokens == 384


def test_the_planner_card_names_the_templates_content_hash() -> None:
    """Pinned: edit `planner.agent.md` and this fails until the card carries the new version."""
    template = planner_template()
    assert template.prompt_version == PLANNER.prompt_version
    assert (template.name, template.role, template.tools) == ("planner", "planner", ())


def test_prompt_versions_match_the_text_owners() -> None:
    assert ROLE_CARDS[RoleName.TRIAGE].prompt_version == triage_prompt.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.SKILL_AUTHOR].prompt_version == learning.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.LABELLER].prompt_version == distill.PROMPT_VERSION
    # runtime.py owns the specialist text; it is versioned through the card.
    assert runtime.SPECIALIST is SPECIALIST


def test_the_labeller_is_tool_free_makes_one_call_and_has_a_small_output_budget() -> None:
    card = ROLE_CARDS[RoleName.LABELLER]
    assert card is distill.LABELLER
    assert card.tool_calls_limit == 0 and card.request_limit == 1 and card.thinking is False
    assert card.max_output_tokens < ROLE_CARDS[RoleName.TRIAGE].max_output_tokens
    assert distill.LABELLER_BUDGET.output_tokens == card.max_output_tokens
    # Three labeller calls are all a discovery may spend of the episode's eight.
    assert (
        distill.MAX_LABELLER_CALLS * card.request_limit
        <= EpisodeBudget.model_fields["max_calls"].default
    )


def test_the_roles_the_chat_agent_replaced_have_no_card() -> None:
    """D4.17c: the ask, ask_profile, intent and tool_slots roles are gone with their modules; the
    one chat card (AD-30) is the owner's free-text path, and it is the only one that holds tools."""
    assert {role.value for role in RoleName}.isdisjoint(
        {"ask", "ask_profile", "intent", "tool_slots"}
    )
    assert ROLE_CARDS[RoleName.CHAT].tool_calls_limit > 0
    assert all(c.tool_calls_limit == 0 for n, c in ROLE_CARDS.items() if n is RoleName.TRIAGE)
