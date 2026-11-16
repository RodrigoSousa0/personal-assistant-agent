from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import httpx2
import pytest
from openai import APIConnectionError, APIStatusError, DefaultAsyncHttpxClient
from pydantic_ai import ModelSettings, models
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.ollama import OllamaModel

from pa.agents import llm
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings


def body(**changes: Any) -> dict[str, Any]:
    return {
        "model": "pa-qwen3.5-4b:8k",
        "messages": [{"role": "user", "content": "synthetic question"}],
        "max_tokens": 1024,
        "reasoning_effort": "none",
        "stream": False,
        **changes,
    }


def wire(value: dict[str, Any], *, ascii_only: bool = False) -> bytes:
    return json.dumps(value, ensure_ascii=ascii_only, separators=(",", ":")).encode("utf-8")


def at_estimate(target: int, *, max_tokens: int = 1024) -> bytes:
    """The longest single-script body whose estimate is exactly `target` tokens (S0a: the guard
    counts tokens of the decoded text, so the body size no longer decides)."""
    from pa.agents.tokens import estimate_wire

    low, high = 0, 40_000
    while low < high:
        mid = (low + high + 1) // 2
        probe = body(messages=[{"role": "user", "content": "x" * mid}], max_tokens=max_tokens)
        if estimate_wire(probe).total <= target:
            low = mid
        else:
            high = mid - 1
    value = body(messages=[{"role": "user", "content": "x" * low}], max_tokens=max_tokens)
    assert estimate_wire(value).total == target
    return wire(value)


def over_the_limit() -> bytes:
    """A body whose estimate is just above the 6,144-token input cap."""
    return at_estimate(6144).replace(b'"content":"x', b'"content":"xxxxx')


def test_builder_has_complete_safe_defaults() -> None:
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    assert isinstance(model, OllamaModel)
    assert model.settings == {
        "thinking": False,
        "max_tokens": 1024,
        "temperature": 0.0,
        "timeout": 120.0,
        "max_retries": 0,
    }
    assert model.client.max_retries == 0


def test_exact_wire_bytes_are_hashed_even_with_float_controls() -> None:
    from pa.agents.request_guard import account_request

    raw = wire(body(temperature=0.25, messages=[{"role": "user", "content": 'é\\"🙂'}]))
    accounting = account_request(raw)
    assert accounting.request_hash == "sha256:" + hashlib.sha256(raw).hexdigest()
    assert accounting.input_bytes == len(raw)
    from pa.agents.tokens import estimate_wire

    assert accounting.estimated_input_tokens == estimate_wire(json.loads(raw)).total
    assert accounting.estimated_input_tokens < len(raw)  # tokens, not one per byte plus framing
    assert accounting.requested_output_tokens == 1024
    assert accounting.input_limit == 6144
    assert accounting.output_reserve == 1024
    assert accounting.safety_reserve == 1024


@pytest.mark.parametrize("max_tokens", [1, 1024])
def test_input_boundary_preserves_full_output_and_safety_reserves(max_tokens: int) -> None:
    from pa.agents.request_guard import account_request

    assert account_request(at_estimate(6144, max_tokens=max_tokens)).estimated_input_tokens == 6144
    over = (
        over_the_limit()
        if max_tokens == 1024
        else (
            at_estimate(6144, max_tokens=max_tokens).replace(b'"content":"x', b'"content":"xxxxx')
        )
    )
    with pytest.raises(PaError) as caught:
        account_request(over)
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.parametrize("ascii_only", [False, True])
def test_serialized_unicode_and_escaping_are_charged(ascii_only: bool) -> None:
    from pa.agents.request_guard import account_request

    value = body(messages=[{"role": "user", "content": '🙂é\\"\n' * 1700}])
    raw = wire(value, ascii_only=ascii_only)
    assert len(raw) > 5888
    with pytest.raises(PaError) as caught:
        account_request(raw)
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.parametrize(
    "kind",
    [
        "system",
        "native_schema",
        "tool_schema",
        "mcp_schema",
        "catalog",
        "procedure",
        "history",
        "tool_result",
        "repair",
    ],
)
def test_every_wire_component_counts_toward_the_limit(kind: str) -> None:
    from pa.agents.request_guard import account_request

    value = body()
    huge = "synthetic material " * 1100  # about 21,000 characters: above the 6,144-token cap
    if kind == "native_schema":
        value["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "Draft", "schema": {"type": "object", "description": huge}},
        }
    elif kind in {"tool_schema", "mcp_schema"}:
        value["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "fixture_read",
                    "description": huge,
                    "parameters": {"type": "object"},
                },
            }
        ]
    else:
        role = {
            "system": "system",
            "history": "assistant",
            "tool_result": "tool",
            "repair": "user",
        }.get(kind, "user")
        message: dict[str, Any] = {"role": role, "content": huge}
        if kind == "tool_result":
            message["tool_call_id"] = "fixture-call"
        value["messages"].append(message)
    with pytest.raises(PaError) as caught:
        account_request(wire(value))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert huge not in str(caught.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_tokens": 0},
        {"max_tokens": 1025},
        {"max_tokens": True},
        {"max_tokens": 1.0},
        {"max_tokens": "10"},
        {"max_tokens": None},
        {"stream": True},
        {"stream": 0},
        {"stream": None},
        {"reasoning_effort": None},
        {"reasoning_effort": "implicit"},
        {"model": "another-model"},
        {"max_completion_tokens": 1024},
    ],
)
def test_unsafe_or_ambiguous_controls_fail_closed(changes: dict[str, Any]) -> None:
    from pa.agents.request_guard import account_request

    with pytest.raises(PaError) as caught:
        account_request(wire(body(**changes)))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "missing", ["max_tokens", "stream", "reasoning_effort", "model", "messages"]
)
def test_required_wire_controls_cannot_be_omitted(missing: str) -> None:
    from pa.agents.request_guard import account_request

    value = body()
    del value[missing]
    with pytest.raises(PaError) as caught:
        account_request(wire(value))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "raw",
    [
        b"not-json",
        b"[]",
        b"null",
        b"\xff",
        b'{"max_tokens":1,"max_tokens":2}',
        b'{"temperature":NaN}',
    ],
)
def test_unreadable_or_ambiguous_wire_is_a_typed_failure(raw: bytes) -> None:
    from pa.agents.request_guard import account_request

    with pytest.raises(PaError) as caught:
        account_request(raw)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_explicit_sdk_reasoning_efforts_are_admitted(effort: str) -> None:
    from pa.agents.request_guard import account_request

    assert account_request(wire(body(reasoning_effort=effort))).requested_output_tokens == 1024


@pytest.mark.anyio
async def test_observer_is_context_local_nested_and_runs_before_transport() -> None:
    from pa.agents.request_guard import observe_requests, request_hook

    order: list[str] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        order.append("transport")
        return httpx2.Response(200, json={})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    ) as client:

        async def send() -> None:
            await client.post("http://127.0.0.1:11434/v1/chat/completions", content=wire(body()))

        def outer(accounting: Any, parsed: dict[str, Any]) -> None:
            assert accounting.input_bytes == len(wire(parsed))
            order.append("outer")

        with observe_requests(outer):
            await send()
            with observe_requests(lambda accounting, parsed: order.append("inner")):
                await send()
            await send()
        await send()
        assert order == [
            "outer",
            "transport",
            "inner",
            "transport",
            "outer",
            "transport",
            "transport",
        ]

        async def task(label: str) -> None:
            with observe_requests(lambda accounting, parsed: order.append(label)):
                await asyncio.sleep(0)
                await send()

        order.clear()
        await asyncio.gather(task("first"), task("second"))
        assert order == ["first", "transport", "second", "transport"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url,method",
    [
        ("https://remote.invalid/v1/chat/completions", "POST"),
        ("http://127.0.0.1:11434/v1/embeddings", "POST"),
        ("http://127.0.0.1:11434/v1/chat/completions", "GET"),
        ("http://127.0.0.1:11434/v1/chat/completions?altered=true", "POST"),
    ],
)
async def test_wrong_endpoint_never_reaches_observer_or_transport(url: str, method: str) -> None:
    from pa.agents.request_guard import observe_requests, request_hook

    calls: list[str] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append("transport")
        return httpx2.Response(200, json={})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    ) as client:
        with (
            observe_requests(lambda accounting, parsed: calls.append("observer")),
            pytest.raises(PaError),
        ):
            await client.request(method, url, content=wire(body()))
    assert calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("observing", [False, True])
async def test_global_budget_rejects_before_any_observer_or_http_transport(observing: bool) -> None:
    from contextlib import nullcontext

    from pa.agents.request_guard import observe_requests, request_hook

    calls: list[str] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append("transport")
        return httpx2.Response(200, json={})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    ) as client:
        observing_context = (
            observe_requests(lambda accounting, parsed: calls.append("observer"))
            if observing
            else nullcontext()
        )
        with observing_context, pytest.raises(PaError) as caught:
            await client.post(
                "http://127.0.0.1:11434/v1/chat/completions", content=over_the_limit()
            )
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert calls == []


@pytest.mark.anyio
async def test_observer_failure_is_preserved_without_transport() -> None:
    from pa.agents.request_guard import observe_requests, request_hook

    calls: list[str] = []
    stale = PaError(ErrorCategory.STALE_REVISION, "fixture ticket is stale")

    def reject(accounting: Any, parsed: dict[str, Any]) -> None:
        raise stale

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append("transport")
        return httpx2.Response(200, json={})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    ) as client:
        with observe_requests(reject), pytest.raises(PaError) as caught:
            await client.post("http://127.0.0.1:11434/v1/chat/completions", content=wire(body()))
    assert caught.value is stale
    assert calls == []


@pytest.mark.anyio
async def test_builder_installs_guard_on_actual_sdk_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://remote.invalid:9999")
    monkeypatch.setenv("NO_PROXY", "")
    calls: list[bytes] = []
    clients: list[DefaultAsyncHttpxClient] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.content)
        return httpx2.Response(
            200,
            json={
                "id": "fixture",
                "created": 0,
                "model": "pa-qwen3.5-4b:8k",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "fixture"},
                    }
                ],
            },
        )

    def client_factory(**kwargs: Any) -> DefaultAsyncHttpxClient:
        client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(transport), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "DefaultAsyncHttpxClient", client_factory)
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    from pa.agents.request_guard import observe_requests

    seen: list[Any] = []
    try:
        assert clients[0].trust_env is False
        with observe_requests(lambda accounting, parsed: seen.append((accounting, parsed))):
            await model.client.chat.completions.create(**body())
        assert len(calls) == len(seen) == 1
        assert seen[0][0].request_hash == "sha256:" + hashlib.sha256(calls[0]).hexdigest()
        assert seen[0][1] == json.loads(calls[0])
        with pytest.raises(PaError) as caught:
            await model.client.chat.completions.create(
                **body(messages=[{"role": "user", "content": "x" * 16000}])
            )
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert len(calls) == 1
    finally:
        await model.client.close()


@pytest.mark.anyio
@pytest.mark.parametrize("framework_wrap", (False, True))
async def test_public_model_request_restores_wrapped_typed_failure(
    monkeypatch: pytest.MonkeyPatch,
    framework_wrap: bool,
) -> None:
    stale = PaError(ErrorCategory.STALE_REVISION, "fixture ticket is stale")

    async def failed_request(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            try:
                raise stale
            except PaError as exc:
                raise APIConnectionError(
                    request=httpx2.Request("POST", "http://127.0.0.1:11434/v1/chat/completions")
                ) from exc
        except APIConnectionError as exc:
            if framework_wrap:
                raise ModelAPIError("synthetic", "synthetic wrapped failure") from exc
            raise

    monkeypatch.setattr(OllamaModel, "request", failed_request)
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    try:
        with pytest.raises(PaError) as caught:
            await model.request([], None, ModelRequestParameters())
        assert caught.value is stale
        assert models.ALLOW_MODEL_REQUESTS is False
    finally:
        await model.client.close()


@pytest.mark.anyio
async def test_runtime_retry_override_is_rejected_before_sdk() -> None:
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    try:
        with pytest.raises(PaError) as caught:
            await model.request([], ModelSettings(max_retries=1), ModelRequestParameters())
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    finally:
        await model.client.close()


@pytest.mark.anyio
async def test_streaming_is_rejected_at_public_model_boundary() -> None:
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    try:
        with pytest.raises(PaError) as caught:
            async with model.request_stream([], None, ModelRequestParameters()):
                pytest.fail("stream must never open")
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert models.ALLOW_MODEL_REQUESTS is False
    finally:
        await model.client.close()


@pytest.mark.anyio
async def test_sdk_does_not_repeat_retryable_transport_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pa.agents.request_guard import observe_requests

    attempts: list[str] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        attempts.append("transport")
        return httpx2.Response(
            503, json={"error": {"message": "fixture unavailable", "type": "server_error"}}
        )

    def client_factory(**kwargs: Any) -> DefaultAsyncHttpxClient:
        return DefaultAsyncHttpxClient(transport=httpx2.MockTransport(transport), **kwargs)

    monkeypatch.setattr(llm, "DefaultAsyncHttpxClient", client_factory)
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    try:
        with (
            observe_requests(lambda accounting, parsed: attempts.append("observer")),
            pytest.raises(APIStatusError),
        ):
            await model.client.chat.completions.create(**body())
        assert attempts == ["observer", "transport"]
    finally:
        await model.client.close()


def test_safe_runtime_settings_override_defaults_without_losing_retry_guard() -> None:
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    selected, parameters = model.prepare_request(
        ModelSettings(thinking=True, max_tokens=256, timeout=7.0), ModelRequestParameters()
    )
    assert selected is not None
    assert selected.get("max_tokens") == 256
    assert selected.get("timeout") == 7.0
    assert selected.get("max_retries") == 0
    assert parameters.thinking is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid", [wire(body(stream=True)), wire(body(max_tokens=True)), b"invalid-json"]
)
async def test_invalid_request_skips_observer_and_transport(invalid: bytes) -> None:
    from pa.agents.request_guard import observe_requests, request_hook

    calls: list[str] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append("transport")
        return httpx2.Response(200, json={})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport), event_hooks={"request": [request_hook]}
    ) as client:
        with (
            observe_requests(lambda accounting, parsed: calls.append("observer")),
            pytest.raises(PaError) as caught,
        ):
            await client.post("http://127.0.0.1:11434/v1/chat/completions", content=invalid)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert calls == []


def test_overflowed_json_float_is_rejected_without_source_content() -> None:
    from pa.agents.request_guard import account_request

    raw = wire(body(temperature=0)).replace(b'"temperature":0', b'"temperature":1e999')
    with pytest.raises(PaError) as caught:
        account_request(raw)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.anyio
@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:9/v1/chat/completions",  # another listener on this computer
        "http://localhost:11435/v1/chat/completions",
        "https://collector.example/v1/chat/completions",
    ],
)
async def test_a_redirect_from_the_local_server_is_never_followed(
    monkeypatch: pytest.MonkeyPatch, location: str
) -> None:
    """16 November review: the SDK client follows redirects by default. The wire guard refused a
    hop to another host, but it accepts any loopback port, so a 307 from whatever answers on the
    Ollama port re-sent the whole prompt to another local listener. The client now follows none:
    one request leaves, whatever the reply says."""
    calls: list[str] = []
    clients: list[DefaultAsyncHttpxClient] = []

    def transport(request: httpx2.Request) -> httpx2.Response:
        calls.append(f"{request.url.host}:{request.url.port}")
        return httpx2.Response(307, headers={"Location": location})

    def client_factory(**kwargs: Any) -> DefaultAsyncHttpxClient:
        client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(transport), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "DefaultAsyncHttpxClient", client_factory)
    model = llm.build_local_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    try:
        assert clients[0].follow_redirects is False
        with pytest.raises(Exception):  # noqa: B017 - the SDK decides the class of a 3xx failure
            await model.client.chat.completions.create(**body())
        assert calls == ["127.0.0.1:11434"]
    finally:
        await model.client.close()
