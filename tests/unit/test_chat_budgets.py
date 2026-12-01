"""D4.17b budgets (AD-30 section 4): the template, the core tool schemas and the context pack each
stay inside their share of the 6,144 input tokens, and at least 1,000 tokens are left for tool
results. The numbers are measured with the S0a meter, on the real template and the real tool
definitions, so a longer description or a new tool fails here instead of in front of the owner."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import Tool, ToolDefinition

from pa.agents.agent_template import john_template
from pa.agents.chat_context import MIN_TOOL_RESULT_ROOM, PACK_BUDGET, SHARES
from pa.agents.chat_flights import SKILL_TOOL_NAMES, skill_tools
from pa.agents.chat_state import AliasEntry
from pa.agents.chat_tools import TOOL_NAMES, ToolDeps, core_tools, slim_schema
from pa.agents.chat_web import web_tools
from pa.agents.context_budget import CHAT_BUDGET
from pa.agents.roles import CHAT
from pa.agents.shipped_skills import ShippedSkill, shipped_skills
from pa.agents.tokens import estimate_request, estimate_tokens

TEMPLATE_BUDGET = 600  # raised from 400 by D4.17f (AD-30 section 11.11)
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
    # The tools are listed, not called. One note is in front of the model, so `memory` is
    # offered too: the budget is counted for the largest tool list a turn can show.
    deps = SimpleNamespace(state=SimpleNamespace(aliases={"N1": AliasEntry("note:n1", "")}))
    asyncio.run(agent.run("x", deps=cast("ToolDeps", deps)))
    return list(seen[0].function_tools)


def schema_tokens(definitions: list[ToolDefinition]) -> int:
    return estimate_request([], definitions, instructions="x") - estimate_request(
        [], [], instructions="x"
    )


def test_the_template_is_at_most_600_tokens() -> None:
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


# --- progressive disclosure (D4.17d) ------------------------------------------------------------

SKILL_COST_BUDGET = 600  # what a shipped skill may add once the model has read it: tools + text


def skill_definitions(tools: list[Tool[ToolDeps]] | None = None) -> list[ToolDefinition]:
    """The skill tools as the model receives them once their skill was read (same slimming).
    Defaults to the `flight-search` tools; a skill passes its own."""
    return [
        asyncio.run(slim_schema(None, tool.tool_def))  # type: ignore[arg-type]  # the context is never read
        for tool in (skill_tools() if tools is None else tools)
    ]


def skill_cost(skill: ShippedSkill) -> int:
    """Tokens the request grows by when `skill` is read: its tools' schemas and its text."""
    own = web_tools() if skill.name == "web-search" else skill_tools()
    marginal = schema_tokens([*tool_definitions(), *skill_definitions(own)]) - schema_tokens(
        tool_definitions()
    )
    text = estimate_tokens(
        f"Skill {skill.name}:\n{skill.body}\nTools now available: {', '.join(skill.tools)}."
    )
    return marginal + text


def test_the_skill_tools_are_not_among_the_core_tools_the_request_always_carries() -> None:
    assert not set(SKILL_TOOL_NAMES) & {d.name for d in tool_definitions()}
    assert {d.name for d in skill_definitions()} == set(SKILL_TOOL_NAMES)


def test_the_core_schemas_stay_at_the_ceiling_that_forced_progressive_disclosure() -> None:
    """The point of the skill: the 11 core tools are 1,997 of the 2,000 tokens, so a twelfth could
    not be added to them. Measured, not assumed."""
    assert 1_900 <= schema_tokens(tool_definitions()) <= SCHEMA_BUDGET
    assert schema_tokens(tool_definitions()) == SCHEMA_BUDGET  # H1a adds nothing (AD-38)


@pytest.mark.parametrize("skill", shipped_skills(), ids=lambda s: s.name)
def test_a_shipped_skill_costs_at_most_600_tokens_once_it_is_read(skill: ShippedSkill) -> None:
    assert skill_cost(skill) <= SKILL_COST_BUDGET, skill_cost(skill)


@pytest.mark.parametrize("skill", shipped_skills(), ids=lambda s: s.name)
def test_with_the_skill_read_and_the_full_pack_the_request_still_has_room(
    skill: ShippedSkill,
) -> None:
    """Worst case: a full pack and the skill read. The admission guard is the backstop, but the
    design leaves at least 700 tokens for the owner's message and the tool results."""
    used = (
        estimate_tokens(john_template().body)
        + schema_tokens(tool_definitions())
        + PACK_BUDGET
        + skill_cost(skill)
    )
    assert CHAT_BUDGET.input_limit - used >= 700, CHAT_BUDGET.input_limit - used


def test_the_index_lines_fit_the_skills_share_of_the_pack() -> None:
    header = "Skills (only for a request about one of these):\n"
    lines = "".join(f"- {skill.index_line}\n" for skill in shipped_skills())
    assert estimate_tokens(header + lines) <= SHARES["skills"] // 2


def test_the_template_keeps_memory_and_skills_for_a_request_that_needs_them() -> None:
    """D4.17g (7 Nov GPU run): the model logged a joke as a note and opened a skill for 1+1. The
    guidance is in the template, the tool description and the pack header, not in code."""
    body = john_template().body
    assert "- Jokes, sums, general questions: just answer; never call skill.\n" in body
    memory_rule = next(line for line in body.splitlines() if "Asked to remember something" in line)
    assert memory_rule == (
        "- Asked to remember something: call no tool; never say it is saved."
        " Why: code adds the Saved line later. memory: any note by N# or ID, pinned too;"
        " change or forget it when the owner asks or contradicts it; pin it if asked to keep it."
    )
    assert "noted without you" not in body
    described = {d.name: d.description for d in tool_definitions()}
    assert described["memory"] == "Correct, forget, pin or unpin note N# or its ID on request."


def test_the_memory_tool_cannot_save() -> None:
    """D4.17h: saving is the background pass's job, so the schema offers update, forget, pin
    and unpin, and a model cannot even name a save."""
    memory = next(d for d in tool_definitions() if d.name == "memory")
    props = memory.parameters_json_schema["properties"]
    assert props["action"]["enum"] == ["update", "forget", "pin", "unpin"]
    assert "key" not in props


# --- MEM-1: the `chats` scope and the two recall sections (decisions D6 and D7) ---

CORE_SCHEMA_CEILING_AFTER_MEM1 = 1_967  # measured: 1,961 before, `chats` costs 6 tokens


def test_search_gains_the_chats_scope_and_no_history_scope() -> None:
    search = next(d for d in tool_definitions() if d.name == "search")
    scope = search.parameters_json_schema["properties"]["scope"]
    assert scope["enum"] == ["messages", "memory", "sites", "tasks", "chats"]


# MEM-1 spent 6 tokens and left the rest of the 2,000 to the slice that edits the task actions
# (TV2-a, below), which is why this ceiling no longer caps the whole schema.


# --- TV2-a: `task_update` grows by four actions in the 33 tokens MEM-1 left --------------------

TASK_UPDATE_ACTIONS = [
    "done", "snooze", "accept", "dismiss", "reschedule", "wait", "resume", "step_done",
]  # fmt: skip


def test_task_update_gains_four_actions_and_no_parameter_within_the_33_tokens_left() -> None:
    """TV2-a: the core schemas were 1,967 of 2,000 after MEM-1. The four actions fit by reusing
    `until` (the owner's words for a time, the step number for `step_done`); a separate `step`
    parameter would cost 18 tokens more and not fit. `/remind` is not a chat action."""
    update = next(d for d in tool_definitions() if d.name == "task_update")
    props = update.parameters_json_schema["properties"]
    assert props["action"]["enum"] == TASK_UPDATE_ACTIONS
    assert set(props) == {"task", "action", "until"}
    assert "remind" not in TASK_UPDATE_ACTIONS
    total = schema_tokens(tool_definitions())
    assert CORE_SCHEMA_CEILING_AFTER_MEM1 < total <= SCHEMA_BUDGET
    assert total - CORE_SCHEMA_CEILING_AFTER_MEM1 <= 33


def test_the_recall_sections_take_room_inside_the_pack_not_beside_it() -> None:
    assert PACK_BUDGET == 2_250 and MIN_TOOL_RESULT_ROOM == 1_000
    assert SHARES["earlier"] == 300 and SHARES["chats"] == 60
    assert {"chat", "dates", "notes", "recent", "retrieval", "work"} <= set(SHARES)


def workflow_definition() -> ToolDefinition:
    """The tool as the model receives it (`prepare` is what slims it, in a turn that lists one)."""
    from pa.action_workflows.chat_tool import prepare_tool, workflow_tool

    deps = SimpleNamespace(state=SimpleNamespace(listed_workflows=("x",)))
    definition = asyncio.run(
        prepare_tool(cast("Any", SimpleNamespace(deps=deps)), workflow_tool().tool_def)
    )
    assert definition is not None
    return definition


def marginal_tokens(definition: ToolDefinition) -> int:
    return schema_tokens([*tool_definitions(), definition]) - schema_tokens(tool_definitions())


def test_the_workflow_tool_is_not_a_core_tool_and_costs_at_most_200_tokens() -> None:
    """AD-35: `workflow` is offered through `prepare` only in a turn whose pack lists a workflow,
    never among the core tools, so the core schemas stay at 2,000. It adds at most 200."""
    from pa.action_workflows import hooks
    from pa.agents.chat_tools import TOOL_FUNCTIONS

    assert "workflow" not in TOOL_NAMES and set(TOOL_FUNCTIONS) == set(TOOL_NAMES)
    assert [t.name for t in hooks.workflow_tools(edits=True)] == ["workflow"]
    assert hooks.workflow_tools(edits=False) == []
    assert schema_tokens(tool_definitions()) <= SCHEMA_BUDGET
    # The brief asked for 120, which this meter cannot give: a tool with only `name` costs 127.
    assert marginal_tokens(workflow_definition()) <= 200, marginal_tokens(workflow_definition())


def test_with_the_workflow_tool_and_a_full_pack_the_request_still_leaves_room_for_results() -> None:
    """The worst turn: the template, the core tools, the workflow tool and the whole pack."""
    used = (
        estimate_tokens(john_template().body)
        + schema_tokens([*tool_definitions(), workflow_definition()])
        + PACK_BUDGET
    )
    assert CHAT_BUDGET.input_limit - used >= MIN_TOOL_RESULT_ROOM, CHAT_BUDGET.input_limit - used
