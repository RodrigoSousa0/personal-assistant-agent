"""D4.14a: the post-call tripwire on provider-reported usage (audit item 11, second half)."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest
from openai import DefaultAsyncHttpxClient
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import ModelRequestParameters, override_allow_model_requests
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage

from pa.agents import llm
from pa.agents.request_guard import check_response_usage, usage_unverified_count
from pa.agents.roles import ROLE_CARDS
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings

# About 11 kB of request: its admitted estimate (about 4,800 tokens) is above the silent-cut count
# of 4,098 and still inside the 6,144-token input cap.
LARGE_PROMPT = "synthetic question " * 600


@pytest.mark.parametrize(
    ("estimate", "prompt", "output", "refused"),
    [
        (500, 480, 40, False),
        (6000, 6144, 1024, False),  # the input cap itself; 6,144 + 1,024 fits the window
        (6200, 6145, 10, True),  # above the input cap
        (
            6000,
            6144,
            2049,
            True,
        ),  # prompt plus output above 8,192 (a backstop: the caps allow 7,168)
        (6000, 4098, 20, True),  # the silent-cut count while the estimate was larger
        (6000, 4103, 20, True),  # near it
        (2095, 4098, 20, True),  # and when the estimate was far below it: the worse case (S0a)
        (4098, 4098, 20, True),  # an estimate that agrees is no excuse: a cut prompt looks so
        (None, 4098, 20, True),  # nor is having no estimate to compare
        (100, 4090, 20, True),  # the edge of the tolerance, 8 below
        (100, 4106, 20, True),  # and 8 above
        (6000, 4107, 20, False),  # one past it
        (6000, 4089, 20, False),
        (6000, 4000, 20, False),
    ],
)
def test_tripwire_judges_the_providers_own_counts(
    estimate: int | None, prompt: int | None, output: int | None, refused: bool
) -> None:
    if not refused:
        check_response_usage(estimate, prompt, output)
        return
    with pytest.raises(PaError) as caught:
        check_response_usage(estimate, prompt, output)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def _reply(usage: dict[str, int] | None) -> dict[str, Any]:
    reply: dict[str, Any] = {
        "id": "fixture",
        "created": 0,
        "model": "pa-qwen3.5-4b:8k",
        "object": "chat.completion",
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}
        ],
    }
    if usage is not None:
        reply["usage"] = {**usage, "total_tokens": sum(usage.values())}
    return reply


def _guarded_model(monkeypatch: pytest.MonkeyPatch, usage: dict[str, int] | None) -> Any:
    def transport(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_reply(usage))

    def client_factory(**kwargs: Any) -> DefaultAsyncHttpxClient:
        return DefaultAsyncHttpxClient(transport=httpx2.MockTransport(transport), **kwargs)

    monkeypatch.setattr(llm, "DefaultAsyncHttpxClient", client_factory)
    return llm.build_agent_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


async def _ask(model: Any, text: str) -> ModelResponse:
    with override_allow_model_requests(True):
        return await model.request(
            [ModelRequest(parts=[UserPromptPart(text)])],
            llm.role_settings(thinking=False, max_tokens=512, timeout_s=30.0),
            ModelRequestParameters(),
        )


@pytest.mark.anyio
async def test_a_reply_with_honest_usage_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _guarded_model(monkeypatch, {"prompt_tokens": 480, "completion_tokens": 40})
    try:
        response = await _ask(model, "synthetic question")
    finally:
        await model.client.close()
    assert response.usage.input_tokens == 480


@pytest.mark.anyio
@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 6145, "completion_tokens": 10},
        {"prompt_tokens": 6144, "completion_tokens": 2049},
        {"prompt_tokens": 4098, "completion_tokens": 20},
    ],
)
async def test_the_guarded_model_never_returns_a_reply_the_tripwire_refuses(
    monkeypatch: pytest.MonkeyPatch, usage: dict[str, int] | None
) -> None:
    model = _guarded_model(monkeypatch, usage)
    try:
        with pytest.raises(PaError) as caught:
            await _ask(model, LARGE_PROMPT)
    finally:
        await model.client.close()
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


@pytest.mark.parametrize(("prompt", "output"), [(None, 40), (0, 0), (0, 40)])
def test_missing_or_zero_prompt_usage_is_accepted_and_counted(
    prompt: int | None, output: int | None
) -> None:
    """A prompt-cache hit can report a small or zero count, so this is unverified, not refused."""
    before = usage_unverified_count()
    check_response_usage(500, prompt, output)
    assert usage_unverified_count() == before + 1


def test_verified_usage_is_not_counted_as_unverified() -> None:
    before = usage_unverified_count()
    check_response_usage(500, 480, 40)
    assert usage_unverified_count() == before


@pytest.mark.anyio
@pytest.mark.parametrize("usage", [None, {"prompt_tokens": 0, "completion_tokens": 0}])
async def test_a_reply_without_prompt_usage_is_returned_and_counted(
    monkeypatch: pytest.MonkeyPatch, usage: dict[str, int] | None
) -> None:
    model = _guarded_model(monkeypatch, usage)
    before = usage_unverified_count()
    try:
        response = await _ask(model, LARGE_PROMPT)
    finally:
        await model.client.close()
    assert response.parts
    assert usage_unverified_count() == before + 1


@pytest.mark.anyio
async def test_a_short_request_reported_at_the_cut_count_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S0a security review: the old rule needed the estimate to exceed 4,106, so a request
    estimated at 2,000 tokens that Ollama reported at 4,098 (its prompt had been cut, and the reply
    was written without the start of it) was used. The cut count is refused whatever it was."""
    model = _guarded_model(monkeypatch, {"prompt_tokens": 4098, "completion_tokens": 20})
    try:
        with pytest.raises(PaError) as caught:
            await _ask(model, "synthetic question")
    finally:
        await model.client.close()
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


@pytest.mark.anyio
async def test_every_role_runs_behind_the_tripwire(monkeypatch: pytest.MonkeyPatch) -> None:
    """All roles run on this model class, so the check in it covers each of them."""
    model = _guarded_model(monkeypatch, {"prompt_tokens": 7000, "completion_tokens": 9})
    try:
        for card in ROLE_CARDS.values():
            agent = Agent(model, retries=0)
            with override_allow_model_requests(True), pytest.raises(PaError) as caught:
                await agent.run("synthetic question", model_settings=card.settings(timeout_s=30.0))
            assert caught.value.category is ErrorCategory.VERIFIER_FAILED, card.role
    finally:
        await model.client.close()


@pytest.mark.anyio
async def test_offline_models_with_synthetic_usage_are_not_judged() -> None:
    """FunctionModel and TestModel report invented usage (here zero); the tripwire belongs to the
    class that talks to Ollama, so every offline test keeps passing."""

    async def reply(messages: Any, info: Any) -> ModelResponse:
        return ModelResponse(parts=[TextPart("ok")], usage=RequestUsage(input_tokens=0))

    assert (await Agent(FunctionModel(reply)).run("ping")).output == "ok"
    assert (await Agent(TestModel()).run("ping")).output
