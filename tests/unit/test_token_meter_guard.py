"""S0a: the admission guard counts tokens, and calibrates against the provider's own count."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from openai import DefaultAsyncHttpxClient
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters, override_allow_model_requests

from pa.agents import llm, request_guard, tokens
from pa.agents.request_guard import (
    INPUT_LIMIT,
    account_request,
    over_budget_count,
    request_hook,
    usage_health,
)
from pa.agents.tokens import Script, estimate_wire
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.probes import filler


def body(content: str, *, max_tokens: int = 1024, **extra: Any) -> dict[str, Any]:
    return {
        "model": "pa-qwen3.5-4b:8k",
        "messages": [{"role": "user", "content": content}],
        "max_tokens": max_tokens,
        "reasoning_effort": "none",
        "stream": False,
        **extra,
    }


def wire(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def english_of(size_bytes: int) -> str:
    """Plain synthetic English of about `size_bytes` bytes (the probe's own filler sentences)."""
    text = filler(size_bytes // 50 + 1, seed=11)
    return text[:size_bytes]


# --- the guard counts tokens, not bytes --------------------------------------------------------


def test_a_ten_kilobyte_english_prompt_is_admitted() -> None:
    """The old guard charged a byte per token and refused anything above 5,888 bytes."""
    text = english_of(10_000)
    raw = wire(body(text))
    assert len(raw) > 9_900
    accounting = account_request(raw)
    assert accounting.input_bytes == len(raw)
    assert accounting.estimated_input_tokens < INPUT_LIMIT
    assert accounting.estimated_input_tokens == estimate_wire(body(text)).total


def test_the_estimate_is_not_the_byte_count_plus_framing() -> None:
    raw = wire(body("hello world " * 100))
    assert account_request(raw).estimated_input_tokens < len(raw) // 2


def _grow_to(target: int, *, max_tokens: int = 1024) -> dict[str, Any]:
    """The longest single-script body whose estimate is exactly `target` tokens."""
    low, high = 0, 40_000
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_wire(body("x" * mid, max_tokens=max_tokens)).total <= target:
            low = mid
        else:
            high = mid - 1
    value = body("x" * low, max_tokens=max_tokens)
    assert estimate_wire(value).total == target
    return value


@pytest.mark.parametrize("max_tokens", [1, 1024])
def test_the_input_limit_is_exact_and_refuses_before_transport(max_tokens: int) -> None:
    at_limit = _grow_to(INPUT_LIMIT, max_tokens=max_tokens)
    assert account_request(wire(at_limit)).estimated_input_tokens == INPUT_LIMIT
    over = {
        **at_limit,
        "messages": [{"role": "user", "content": at_limit["messages"][0]["content"] + "xxx"}],
    }
    assert estimate_wire(over).total > INPUT_LIMIT
    with pytest.raises(PaError) as caught:
        account_request(wire(over))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert "xxx" not in str(caught.value)


@pytest.mark.anyio
async def test_a_request_over_the_limit_never_reaches_the_transport() -> None:
    reached: list[httpx2.Request] = []

    async def transport(request: httpx2.Request) -> httpx2.Response:
        reached.append(request)
        return httpx2.Response(500)

    over = body("x" * 16_000)
    assert estimate_wire(over).total > INPUT_LIMIT
    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    )
    with pytest.raises(PaError) as caught:
        await client.post("http://127.0.0.1:11434/v1/chat/completions", content=wire(over))
    await client.aclose()
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert reached == []


def test_prompt_plus_output_must_stay_inside_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window rule is enforced on its own, not only through the input cap and the reserves:
    here the window is narrowed so that a request inside the cap no longer leaves room to answer."""
    monkeypatch.setattr(request_guard, "CONTEXT_WINDOW", 6_500)
    value = _grow_to(6_000, max_tokens=1024)
    assert INPUT_LIMIT > 6_000 and 6_000 + 1024 > 6_500
    with pytest.raises(PaError) as caught:
        account_request(wire(value))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    small = body(value["messages"][0]["content"], max_tokens=1)
    assert account_request(wire(small)).requested_output_tokens == 1  # 6,000 + 1 <= 6,500


def test_a_script_mix_is_charged_by_its_decoded_text_not_its_escaped_size() -> None:
    escaped = json.dumps(body("é" * 4000), ensure_ascii=True).encode("ascii")
    loose = wire(body("é" * 4000))
    assert len(escaped) > 5 * 4000 and len(loose) < 3 * 4000
    assert (
        account_request(escaped).estimated_input_tokens
        == account_request(loose).estimated_input_tokens
    )


def test_the_tool_schema_is_charged_by_the_guard() -> None:
    tool = {
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "w " * 9000,
            "parameters": {"type": "object"},
        },
    }
    with pytest.raises(PaError) as caught:
        account_request(wire(body("hi", tools=[tool])))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_a_huge_body_is_refused_without_parsing_it() -> None:
    with pytest.raises(PaError) as caught:
        account_request(b"{" + b" " * 3_000_000 + b"}")
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


# --- calibration after each call ----------------------------------------------------------------


def _reply(prompt_tokens: int, completion_tokens: int = 10) -> dict[str, Any]:
    return {
        "id": "fixture",
        "created": 0,
        "model": "pa-qwen3.5-4b:8k",
        "object": "chat.completion",
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _model(monkeypatch: pytest.MonkeyPatch, answer: Callable[[int], int]) -> Any:
    """A guarded model whose fake provider reports `answer(estimate)` prompt tokens."""
    seen: list[int] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        seen.append(estimate_wire(json.loads(request.content)).total)
        return httpx2.Response(200, json=_reply(answer(seen[-1])))

    def client_factory(**kwargs: Any) -> DefaultAsyncHttpxClient:
        return DefaultAsyncHttpxClient(transport=httpx2.MockTransport(transport), **kwargs)

    monkeypatch.setattr(llm, "DefaultAsyncHttpxClient", client_factory)
    return llm.build_agent_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


async def _call(model: Any, text: str) -> int:
    request = [ModelRequest(parts=[UserPromptPart(text)])]
    with override_allow_model_requests(True):
        response = await model.request(
            request,
            llm.role_settings(thinking=False, max_tokens=64, timeout_s=30.0),
            ModelRequestParameters(),
        )
    return response.usage.input_tokens


@pytest.mark.anyio
async def test_a_count_above_the_estimate_raises_the_factor_for_the_next_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Привет, это проверка. " * 30
    before = tokens.calibration.factor(Script.OTHER)
    assert before == 1.0
    model = _model(monkeypatch, lambda estimate: estimate + 700)
    try:
        first_estimate = estimate_wire(body(text)).total
        await _call(model, text)
        assert tokens.calibration.factor(Script.OTHER) > before
        later = estimate_wire(body(text)).total
        assert later >= first_estimate + 700
    finally:
        await model.client.close()


@pytest.mark.anyio
async def test_a_count_at_or_below_the_estimate_leaves_the_factors_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _model(monkeypatch, lambda estimate: estimate // 2)
    try:
        await _call(model, "Привет, это проверка. " * 30)
    finally:
        await model.client.close()
    assert tokens.calibration.snapshot() == {script.value: 1.0 for script in Script}


@pytest.mark.anyio
async def test_the_raised_factor_applies_to_the_guard_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a reply showed a script costs more than estimated, the same prompt is charged more
    by the admission guard, and a prompt that now estimates above the cap is refused."""
    text = "漢字" * 1500  # 3,000 tokens by default
    model = _model(monkeypatch, lambda estimate: estimate * 2 - 100)
    try:
        await _call(model, text)
    finally:
        await model.client.close()
    assert estimate_wire(body(text)).total > INPUT_LIMIT - 200
    with pytest.raises(PaError) as caught:
        account_request(wire(body(text + "漢" * 500)))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.anyio
async def test_a_reply_over_the_budget_is_flagged_and_never_passes_silently(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    private_text = "Geheimer Inhalt 8472 " * 20
    model = _model(monkeypatch, lambda estimate: INPUT_LIMIT + 50)
    before = over_budget_count()
    try:
        with caplog.at_level("INFO", logger="pa.tokens"), pytest.raises(PaError) as caught:
            await _call(model, private_text)
    finally:
        await model.client.close()
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert over_budget_count() == before + 1
    assert usage_health()["over_budget"] == before + 1
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "Geheimer" not in logged and "8472" not in logged
    # The factor was still raised from the over-budget reply: that is when it matters most.
    assert tokens.calibration.factor(Script.LATIN) > 1.0


@pytest.mark.anyio
async def test_a_reply_inside_the_budget_is_not_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _model(monkeypatch, lambda estimate: estimate)
    before = over_budget_count()
    try:
        await _call(model, "hello there " * 10)
    finally:
        await model.client.close()
    assert over_budget_count() == before


def test_health_reports_counts_and_factors_only() -> None:
    health = usage_health()
    assert set(health) >= {"over_budget", "usage_unverified", "underestimates", "factors"}
    assert json.dumps(health)  # plain data, no text


def test_building_the_model_binds_calibration_under_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm, "bind_calibration", REAL_BIND)
    settings = Settings(_env_file=None, data_dir=tmp_path)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    llm.build_agent_model(settings)
    assert tokens.calibration.path == tokens.calibration_file(tmp_path)
    assert tokens.calibration.path is not None and tokens.calibration.path.parent == tmp_path


@pytest.mark.anyio
async def test_the_agent_runs_through_a_guarded_model_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The estimate recorded by the guard is the one the post-call check calibrates."""
    model = _model(monkeypatch, lambda estimate: estimate + 5)
    try:
        agent = Agent(model, retries=0)
        with override_allow_model_requests(True):
            await agent.run(
                "hello there",
                model_settings=llm.role_settings(thinking=False, max_tokens=64, timeout_s=30.0),
            )
    finally:
        await model.client.close()
    assert usage_health()["underestimates"] >= 1


REAL_BIND = llm.bind_calibration
