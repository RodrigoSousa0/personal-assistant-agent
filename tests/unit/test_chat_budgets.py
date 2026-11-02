"""D4.17b budgets (AD-30 section 4): the template, the core tool schemas and the context pack each
stay inside their share of the 6,144 input tokens, and at least 1,000 tokens are left for tool
results. The numbers are measured with the S0a meter, on the real template and the real tool
definitions, so a longer description or a new tool fails here instead of in front of the owner."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import ToolDefinition

from pa.agents.agent_template import john_template
from pa.agents.chat_context import MIN_TOOL_RESULT_ROOM, PACK_BUDGET, SHARES
from pa.agents.chat_tools import TOOL_NAMES, ToolDeps, core_tools
from pa.agents.context_budget import CHAT_BUDGET
from pa.agents.roles import CHAT
from pa.agents.tokens import estimate_request, estimate_tokens

TEMPLATE_BUDGET = 400
SCHEMA_BUDGET = 2_000


def tool_definitions(*, edits: bool = True) -> list[ToolDefinition]:
    """The tool definitions the model receives, as the agent builds them for a request."""
    seen: list[AgentInfo] = []

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info)
        return ModelResponse(parts=[TextPart("ok")])

    agent: Agent[ToolDeps, str] = Agent(
        FunctionModel(respond),
        output_type=str,
        deps_type=ToolDeps,
        tools=core_tools(edits=edits),
    )
    asyncio.run(agent.run("x", deps=cast("ToolDeps", None)))  # the tools are listed, not called
    return list(seen[0].function_tools)


def schema_tokens(definitions: list[ToolDefinition]) -> int:
    return estimate_request([], definitions, instructions="x") - estimate_request(
        [], [], instructions="x"
    )


def test_the_template_is_at_most_400_tokens() -> None:
    assert estimate_tokens(john_template().body) <= TEMPLATE_BUDGET


def test_the_template_names_exactly_the_core_tools() -> None:
    assert set(john_template().tools) == set(TOOL_NAMES)
    assert {d.name for d in tool_definitions()} == set(TOOL_NAMES)


def test_the_core_tool_schemas_are_at_most_2000_tokens() -> None:
    assert schema_tokens(tool_definitions()) <= SCHEMA_BUDGET


def test_the_budgets_leave_a_thousand_tokens_for_tool_results() -> None:
    template = estimate_tokens(john_template().body)
    left = CHAT_BUDGET.input_limit - template - schema_tokens(tool_definitions()) - PACK_BUDGET
    assert left >= MIN_TOOL_RESULT_ROOM, left


def test_the_schema_the_model_receives_has_no_token_only_noise() -> None:
    for definition in tool_definitions():
        schema = definition.parameters_json_schema
        assert "additionalProperties" not in schema
        assert all("default" not in spec for spec in schema.get("properties", {}).values())


def test_without_edits_only_the_read_tools_exist() -> None:
    names = {d.name for d in tool_definitions(edits=False)}
    assert names == {"calendar_read", "search"}


def test_the_section_shares_are_named_for_every_section() -> None:
    assert set(SHARES) >= {"dates", "notes", "sources", "agenda", "tasks", "retrieval", "recent"}


def test_the_chat_card_is_one_episode_of_eight_calls() -> None:
    assert CHAT.request_limit == 8 and CHAT.thinking is False
    assert CHAT.max_output_tokens <= CHAT_BUDGET.output_tokens


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_each_tool_has_a_one_line_description(name: str) -> None:
    tool = next(t for t in core_tools() if t.name == name)
    assert tool.description and "\n" not in tool.description and len(tool.description) <= 100
    assert ToolDeps  # the tools take the turn's dependencies
