"""S0a for D4.17: the request estimate over Pydantic AI messages and tool definitions, and the
chat budget. The estimate and the admission guard must agree on the same request."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    SystemPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters, override_allow_model_requests
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.tools import ToolDefinition

from pa.agents import tokens
from pa.agents.context_budget import CHAT_BUDGET, TRIAGE_BUDGET
from pa.agents.request_guard import CONTEXT_WINDOW, INPUT_LIMIT, observe_requests, request_hook
from pa.agents.tokens import estimate_request, estimate_tokens
from pa.core.models import RequestAccounting
from pa.core.results import ErrorCategory, PaError


def lookup_tool(description: str = "Find calendar events on one day.") -> ToolDefinition:
    return ToolDefinition(
        name="calendar_lookup",
        description=description,
        parameters_json_schema={
            "type": "object",
            "properties": {"day": {"type": "string", "description": "ISO date"}},
            "required": ["day"],
        },
    )


def conversation(filler: str = "") -> list[ModelMessage]:
    return [
        ModelRequest(
            parts=[
                SystemPromptPart("You are John, the owner's assistant."),
                UserPromptPart("What is on tomorrow? " + filler),
            ],
            instructions="Reply in the owner's language.",
        ),
        ModelResponse(
            parts=[
                TextPart("Let me look."),
                ToolCallPart("calendar_lookup", {"day": "2026-11-02"}, "call_1"),
            ]
        ),
        ModelRequest(
            parts=[ToolReturnPart("calendar_lookup", {"events": ["Dentist 15:00"]}, "call_1")]
        ),
        ModelResponse(parts=[ToolCallPart("calendar_lookup", '{"day": "bad"}', "call_2")]),
        ModelRequest(
            parts=[
                RetryPromptPart(
                    "day must be a date", tool_name="calendar_lookup", tool_call_id="call_2"
                )
            ]
        ),
    ]


# --- the public surface ------------------------------------------------------------------------


def test_estimate_tokens_is_the_shared_text_estimate() -> None:
    assert (
        estimate_tokens(("the " * 100).strip()) == 100
    )  # a common word is one token, its space free
    assert estimate_tokens("漢字") == 6  # a short CJK string costs its bytes
    assert tokens.estimate_text is estimate_tokens


def test_the_chat_budget_is_the_guards_budget() -> None:
    assert CHAT_BUDGET.context_window == CONTEXT_WINDOW == 8192
    assert CHAT_BUDGET.input_limit == INPUT_LIMIT == 6144
    assert CHAT_BUDGET.output_tokens == 1024
    assert CHAT_BUDGET.safety_tokens == 1024
    assert CHAT_BUDGET.input_limit + CHAT_BUDGET.output_tokens + CHAT_BUDGET.safety_tokens == 8192
    assert CHAT_BUDGET == TRIAGE_BUDGET  # same measured profile, in real tokens


# --- what the estimate counts ------------------------------------------------------------------


def test_each_part_of_the_request_is_charged() -> None:
    base = estimate_request(conversation(), [lookup_tool()])
    assert base > 0
    assert estimate_request(conversation("word " * 480), [lookup_tool()]) - base >= 400
    assert estimate_request(conversation(), [lookup_tool("long " * 480)]) - base >= 400
    assert (
        estimate_request(conversation(), [lookup_tool()], instructions="rule " * 480) - base >= 400
    )
    assert estimate_request(conversation(), [lookup_tool(), lookup_tool()]) > base + 20

    def with_call_args(args: str) -> list[ModelMessage]:
        messages = conversation()
        messages[3] = ModelResponse(parts=[ToolCallPart("calendar_lookup", args, "call_2")])
        return messages

    assert (
        estimate_request(with_call_args(json.dumps({"day": "x" * 960})), [lookup_tool()]) - base
        >= 350
    )

    def with_return(content: str) -> list[ModelMessage]:
        messages = conversation()
        messages[2] = ModelRequest(parts=[ToolReturnPart("calendar_lookup", content, "call_1")])
        return messages

    assert estimate_request(with_return("event " * 480), [lookup_tool()]) - base >= 400


def test_the_tool_name_and_schema_are_charged() -> None:
    plain = estimate_request(conversation(), [lookup_tool()])
    heavy = ToolDefinition(
        name="calendar_lookup",
        description="Find calendar events on one day.",
        parameters_json_schema={
            "type": "object",
            "properties": {f"field_{n}": {"type": "string"} for n in range(60)},
        },
    )
    assert estimate_request(conversation(), [heavy]) > plain + 150
    renamed = lookup_tool()
    renamed.name = "a_much_longer_tool_name_" * 20
    assert estimate_request(conversation(), [renamed]) > plain + 150


def test_it_is_a_token_count_not_a_byte_count() -> None:
    plain = [ModelRequest(parts=[UserPromptPart("the cat sat on the mat " * 100)])]
    chinese = [ModelRequest(parts=[UserPromptPart("漢" * 2400)])]
    assert estimate_request(plain, []) < 2300 // 2  # not a byte per token
    assert estimate_request(chinese, []) > estimate_request(plain, [])
    assert estimate_request(chinese, []) < 2400 * 3  # a long CJK run is under its bytes


def test_non_text_content_is_refused_by_the_text_profile() -> None:
    from pydantic_ai.messages import BinaryContent

    messages = [
        ModelRequest(
            parts=[UserPromptPart(["look", BinaryContent(data=b"\x89PNG", media_type="image/png")])]
        )
    ]
    with pytest.raises(PaError) as caught:
        estimate_request(messages, [])
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_it_follows_the_shared_calibration() -> None:
    before = estimate_request(conversation(), [lookup_tool()])
    sample = {"messages": [{"role": "user", "content": "word " * 600}]}
    estimate = tokens.estimate_wire(sample)
    tokens.calibration.observe(estimate, estimate.total * 2)
    assert estimate_request(conversation(), [lookup_tool()]) > before


# --- agreement with the wire check -------------------------------------------------------------


async def wire_accounting(
    messages: list[ModelMessage], tools: list[ToolDefinition]
) -> tuple[RequestAccounting, dict[str, Any]]:
    """Send `messages` through Pydantic AI's real chat mapping and the production request hook."""
    seen: list[tuple[RequestAccounting, dict[str, Any]]] = []

    async def transport(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "synthetic_completion",
                "object": "chat.completion",
                "created": 1,
                "model": "pa-qwen3.5-4b:8k",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = AsyncOpenAI(
        api_key="synthetic",  # pragma: allowlist secret  (offline fixture, not a credential)
        base_url="http://127.0.0.1:11434/v1",
        max_retries=0,
        http_client=DefaultAsyncHttpxClient(
            transport=httpx2.MockTransport(transport),
            event_hooks={"request": [request_hook]},
        ),
    )
    provider = OllamaProvider(openai_client=client)
    profile: dict[str, object] = dict(provider.model_profile("pa-qwen3.5-4b:8k") or {})
    profile.update(supports_thinking=True, openai_chat_supports_max_completion_tokens=False)
    model = OllamaModel(
        "pa-qwen3.5-4b:8k",
        provider=provider,
        profile=profile,  # pyright: ignore[reportArgumentType] - TypedDict built from the provider dict
    )
    settings: Any = {"thinking": False, "max_tokens": 256, "max_retries": 0}
    with (
        override_allow_model_requests(True),
        observe_requests(lambda accounting, parsed: seen.append((accounting, parsed))),
    ):
        try:
            await model.request(messages, settings, ModelRequestParameters(function_tools=tools))
        finally:
            await client.close()
    return seen[0]


@pytest.mark.anyio
@pytest.mark.parametrize("filler", ["", "word " * 700, "Привет " * 300, "漢字" * 500])
async def test_the_render_count_equals_the_wire_count(filler: str) -> None:
    messages, tools = conversation(filler), [lookup_tool()]
    accounting, parsed = await wire_accounting(messages, tools)
    assert parsed["tools"], "the tool definitions travel on the wire"
    assert estimate_request(messages, tools) == accounting.estimated_input_tokens


@pytest.mark.anyio
async def test_instructions_count_once_whether_in_the_request_or_given_separately() -> None:
    tools = [lookup_tool()]
    text = "Reply in the owner's language."
    plain = [
        ModelRequest(parts=[UserPromptPart("What is on tomorrow?")]),
        ModelResponse(parts=[ToolCallPart("calendar_lookup", {"day": "2026-11-02"}, "c1")]),
        ModelRequest(parts=[ToolReturnPart("calendar_lookup", "[]", "c1")]),
    ]
    first = plain[0]
    assert isinstance(first, ModelRequest)
    carried = [ModelRequest(parts=first.parts, instructions=text), *plain[1:]]
    both = [
        ModelRequest(parts=first.parts, instructions=text),
        plain[1],
        ModelRequest(parts=[UserPromptPart("and the day after?")], instructions=text),
    ]
    carried_wire, _ = await wire_accounting(carried, tools)
    both_wire, parsed = await wire_accounting(both, tools)
    assert [m["content"] for m in parsed["messages"] if m["role"] == "system"] == [text]
    # a tool-return-only request inherits the earlier request's instructions, as on the wire
    assert estimate_request(carried, tools) == carried_wire.estimated_input_tokens
    assert estimate_request(plain, tools, instructions=text) == carried_wire.estimated_input_tokens
    # instructions repeated on every request are sent, and counted, once
    assert estimate_request(both, tools) == both_wire.estimated_input_tokens


@pytest.mark.anyio
async def test_what_the_estimate_refuses_the_wire_refuses_too() -> None:
    """At the cap the two checks give the same answer: nothing the render admits is refused later
    and nothing it refuses is admitted."""
    tools = [lookup_tool()]
    low, high = 0, 40_000
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_request(conversation("x" * mid), tools) <= INPUT_LIMIT:
            low = mid
        else:
            high = mid - 1
    admitted = conversation("x" * low)
    accounting, _ = await wire_accounting(admitted, tools)
    assert accounting.estimated_input_tokens <= INPUT_LIMIT
    over = conversation("x" * (low + 5))
    assert estimate_request(over, tools) > INPUT_LIMIT
    with pytest.raises(PaError) as caught:
        await wire_accounting(over, tools)
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
