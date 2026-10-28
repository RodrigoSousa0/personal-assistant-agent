"""Role cards stay inside the shared budget rules and agree with the prompt text they version."""

from __future__ import annotations

import pytest

from pa.agents import ask, intent, runtime, tool_slots
from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.roles import ORCHESTRATOR, ROLE_CARDS, SPECIALIST, RoleCard, RoleName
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


def test_nested_roles_fit_one_episode_together() -> None:
    episode_calls = EpisodeBudget.model_fields["max_calls"].default
    assert ORCHESTRATOR.request_limit + SPECIALIST.request_limit <= episode_calls


def test_prompt_versions_match_the_text_owners() -> None:
    assert ROLE_CARDS[RoleName.TRIAGE].prompt_version == triage_prompt.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.SKILL_AUTHOR].prompt_version == learning.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.LABELLER].prompt_version == distill.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.ASK].prompt_version == ask.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.ASK_PROFILE].prompt_version == ask.PROFILE_PROMPT_VERSION
    assert ROLE_CARDS[RoleName.INTENT].prompt_version == intent.PROMPT_VERSION
    assert ROLE_CARDS[RoleName.TOOL_SLOTS].prompt_version == tool_slots.PROMPT_VERSION
    # runtime.py owns the orchestrator and specialist text; it is versioned through the cards.
    assert runtime.ORCHESTRATOR is ORCHESTRATOR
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


def test_the_ask_roles_are_tool_free_single_call_and_fit_the_shared_budget() -> None:
    """Ask answers from a code-built context and extracts owner facts; neither holds a tool, and
    the answer's output cap plus the shared input cap stay inside the 8k profile (D4.11)."""
    for name in (RoleName.ASK, RoleName.ASK_PROFILE):
        card = ROLE_CARDS[name]
        assert card.tool_calls_limit == 0 and card.request_limit == 1 and card.thinking is False
    assert ask.ASK_BUDGET.output_tokens == ROLE_CARDS[RoleName.ASK].max_output_tokens
    assert ask.ASK_BUDGET.input_limit == TRIAGE_BUDGET.input_limit == 6144
    # One question may use a call and a repair of the episode's eight.
    assert ask.MAX_ATTEMPTS * ROLE_CARDS[RoleName.ASK].request_limit <= (
        EpisodeBudget.model_fields["max_calls"].default
    )


def test_the_chat_tool_roles_are_tool_free_single_call_and_small() -> None:
    """D4.15: a tool request is exactly two calls (the classifier names a skill, the slot filler
    fills its text slots), so each role is one request with no tools and a small output."""
    for name in (RoleName.INTENT, RoleName.TOOL_SLOTS):
        card = ROLE_CARDS[name]
        assert card.tool_calls_limit == 0 and card.request_limit == 1
        assert card.thinking is False
    assert ROLE_CARDS[RoleName.TOOL_SLOTS].max_output_tokens <= 256
    two_calls = (
        ROLE_CARDS[RoleName.INTENT].request_limit + ROLE_CARDS[RoleName.TOOL_SLOTS].request_limit
    )
    assert two_calls <= EpisodeBudget.model_fields["max_calls"].default
