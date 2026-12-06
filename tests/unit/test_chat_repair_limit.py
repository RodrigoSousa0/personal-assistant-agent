"""AUDIT-REL R6: the chat agent allows at most two output repairs (AGENTS.md, local model)."""

from __future__ import annotations

from pydantic_ai.models.test import TestModel

from pa.agents.agent_template import john_template
from pa.agents.chat import MAX_OUTPUT_REPAIRS, build_agent


def test_the_chat_agent_allows_at_most_two_output_repairs() -> None:
    agent = build_agent(TestModel(), john_template())
    assert MAX_OUTPUT_REPAIRS == 2
    # Pydantic AI 2.59 keeps `AgentRetries(output=...)` here; the plan rule is on this number.
    assert agent._max_output_retries == 2  # pyright: ignore[reportPrivateUsage]
