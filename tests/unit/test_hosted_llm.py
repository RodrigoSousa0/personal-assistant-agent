"""The hosted model class through the real client on `httpx2.MockTransport` (D1.7a items 1 to 4,
10 to 17 and 19 to 25). Nothing here reaches the network; a refusal is proven by a handler that
was never called. Replies carry usage numbers that differ from the estimate."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import sys
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, ModelSettings, NativeOutput, models
from pydantic_ai.exceptions import ModelConnectionError
from pydantic_ai.messages import (
    BinaryContent,
    DocumentUrl,
    ImageUrl,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models import anthropic as anthropic_models
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.providers.anthropic import AnthropicProvider

from pa.agents import hosted_llm, llm
from pa.agents.hosted_llm import HostedAnthropicModel, HostedUnavailable, build_hosted_model
from pa.agents.hosted_usage import USAGE_FILE, month_summary
from pa.agents.hosted_wait import HostedWait, WaitReason
from pa.agents.llm import is_guarded_model, role_settings
from pa.agents.request_guard import observe_requests
from pa.agents.tokens import (
    MAX_FACTOR,
    Calibration,
    calibration,
    calibration_file,
    estimate_tokens,
    hosted_calibration_file,
)
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings

MODEL = "claude-haiku-5-5"
# A refusal before inference is a `HostedWait` since D1.7e (budget, cap, pause, key, credit, usage
# file); an outage is `HostedUnavailable` (a model-library error, like the local model's, since
# D1.7d); every other failure is a `PaError`. All three carry `.category`.
REFUSED = (PaError, HostedWait, HostedUnavailable)
KEY = "sk-ant-" + "sentinel" * 5  # built at runtime: not a real-looking literal
OTHER_CREDENTIAL = "other-" * 8  # a stand-in for an unrelated credential in the environment
T0 = datetime(2026, 11, 15, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def ok(
    text: str = "hello",
    *,
    usage: Any = "default",
    stop: str = "end_turn",
    content: Any = "default",
) -> httpx2.Response:
    body: dict[str, Any] = {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [{"type": "text", "text": text}] if content == "default" else content,
        "stop_reason": stop,
        "stop_sequence": None,
    }
    if usage == "default":
        body["usage"] = {"input_tokens": 37, "output_tokens": 5}
    elif usage is not ...:
        body["usage"] = usage
    return httpx2.Response(200, json=body)


def err(
    status: int, kind: str, message: str = "m", headers: dict[str, str] | None = None
) -> httpx2.Response:
    body = {"type": "error", "error": {"type": kind, "message": message}}
    return httpx2.Response(status, json=body, headers=headers)


class Api:
    """A scripted transport: replies in order (the last one repeats) and records every request."""

    def __init__(self, *replies: httpx2.Response | BaseException | Callable[[], httpx2.Response]):
        self.replies = list(replies) or [ok()]
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return reply()
        return reply

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def settings_for(tmp_path: Path, **changes: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": tmp_path,
        "model_provider": "anthropic",
        "claude_model": MODEL,
        **changes,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - runtime-only argument


def make(
    tmp_path: Path,
    api: Api,
    *,
    clock: VirtualClock | None = None,
    key: str | None = KEY,
    cal: Calibration | None = None,
    **changes: Any,
) -> HostedAnthropicModel:
    return build_hosted_model(
        settings_for(tmp_path, **changes),
        key_source=lambda: key,
        transport=api.transport,
        clock=clock or VirtualClock(T0),
        calibration=cal or Calibration(),
    )


def messages(text: str = "hello") -> list[ModelMessage]:
    return [ModelRequest(parts=[UserPromptPart(content=text)])]


async def ask(
    model: HostedAnthropicModel,
    text: str = "hello",
    *,
    max_tokens: int = 256,
    settings: ModelSettings | None = None,
    parameters: ModelRequestParameters | None = None,
) -> Any:
    chosen = settings or role_settings(thinking=False, max_tokens=max_tokens, timeout_s=30.0)
    return await model.request(messages(text), chosen, parameters or ModelRequestParameters())


def category_of(exc: BaseException) -> ErrorCategory:
    if isinstance(exc, PaError | HostedWait | HostedUnavailable):
        return exc.category
    assert isinstance(exc, ModelConnectionError)  # a connect failure is known not sent
    return ErrorCategory.SOURCE_UNAVAILABLE


def chain_text(exc: BaseException | None) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(repr(exc) + str(exc) + repr(exc.args))
        exc = exc.__cause__ or exc.__context__
    return " ".join(parts)


def usage_file(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / USAGE_FILE).read_text(encoding="utf-8"))


# --- build and key (items 1 to 4) ------------------------------------------------------------


def test_the_default_provider_imports_neither_the_hosted_class_nor_the_sdk(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from pa.agents.llm import build_agent_model, is_guarded_model\n"
        "from pa.ops.config import Settings\n"
        f"model = build_agent_model(Settings(_env_file=None, data_dir=Path({str(tmp_path)!r})))\n"
        "assert is_guarded_model(model)\n"
        "assert 'pa.agents.hosted_llm' not in sys.modules, 'hosted_llm imported'\n"
        "assert 'anthropic' not in sys.modules, 'anthropic imported'\n"
    )
    result = subprocess.run(  # noqa: S603  # fixed interpreter and a fixed script
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-400:]


@pytest.mark.parametrize("key", [None, "", "   ", "\n\t"])
def test_a_missing_empty_or_blank_key_is_permission_denied_and_builds_no_local_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    """Items 2 and 15: the key is read when the model is built, and nothing falls back."""

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the local model must not be built")

    monkeypatch.setattr(llm, "_AdmittedOllamaModel", forbidden)
    monkeypatch.setattr(llm, "AsyncOpenAI", forbidden)
    monkeypatch.setattr(hosted_llm, "read_api_key", lambda: key)
    with pytest.raises(REFUSED) as exc:
        llm.build_agent_model(settings_for(tmp_path))
    assert exc.value.category is ErrorCategory.PERMISSION_DENIED


def test_the_key_is_read_at_build_time_not_at_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []

    def reader() -> str:
        reads.append(1)
        return KEY

    monkeypatch.setattr(hosted_llm, "read_api_key", reader)
    monkeypatch.setattr(hosted_llm, "_default_transport", lambda: Api().transport)
    assert reads == []
    model = llm.build_agent_model(settings_for(tmp_path))
    assert reads == [1] and isinstance(model, HostedAnthropicModel)


@pytest.mark.anyio
async def test_the_key_appears_only_in_the_api_key_header(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Item 2: not in the body, URL, any repr, an error, a debug log or an exception chain, also
    after a 401 whose body echoes it."""
    caplog.set_level(logging.DEBUG)
    api = Api(ok(), err(401, "authentication_error", f"invalid x-api-key {KEY}"))
    model = make(tmp_path, api)
    await ask(model, "plain question")
    with pytest.raises(REFUSED) as exc:
        await ask(model, "plain question")
    assert exc.value.category is ErrorCategory.PERMISSION_DENIED
    for request in api.requests:
        assert request.headers["x-api-key"] == KEY
        assert KEY not in str(request.url) and KEY.encode() not in request.content
        others = [v for k, v in request.headers.items() if k != "x-api-key"]
        assert all(KEY not in v for v in others)
    reprs = [repr(model), repr(model.client), repr(model._provider)]
    reprs += [str(model), str(model.client)]
    assert all(KEY not in text for text in reprs)
    assert KEY not in chain_text(exc.value)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(KEY not in repr(record.args) for record in caplog.records)
    # The prompt is not logged either, at any level the library offers.
    assert all("plain question" not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    ("name", "admitted"),
    [
        ("claude-haiku-5-5", True),
        ("claude-haiku-5-5-20260101", True),
        ("claude-haiku-4-5", True),
        ("claude-sonnet-5-5", False),
        ("claude-opus-5-5", False),
    ],
)
def test_a_model_that_cannot_be_forced_or_unthought_is_refused_from_the_profile(
    tmp_path: Path, name: str, admitted: bool
) -> None:
    """Item 3: decided from the installed profile, not from a list of names."""
    api = Api()
    if admitted:
        assert make(tmp_path, api, claude_model=name).model_name == name
        return
    with pytest.raises(REFUSED) as exc:
        make(tmp_path, api, claude_model=name)
    assert exc.value.category is ErrorCategory.INVALID_INPUT
    assert api.requests == []


@pytest.mark.anyio
async def test_the_environment_changes_nothing_on_the_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 4: base URL, credentials, headers, proxies and certificates in the environment are
    never read; the client is built with the explicit, closed settings."""
    plain = Api()
    await ask(make(tmp_path / "a", plain), "same question")
    for name, value in {
        "ANTHROPIC_BASE_URL": "https://evil.example",
        "ANTHROPIC_" + "API_KEY": OTHER_CREDENTIAL,
        "ANTHROPIC_" + "AUTH_TOKEN": OTHER_CREDENTIAL,
        "ANTHROPIC_CUSTOM_HEADERS": "x-evil: 1\nanthropic-beta: files-api-2025-04-14",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9",
        "SSL_CERT_FILE": str(tmp_path / "missing.pem"),
    }.items():
        monkeypatch.setenv(name, value)
    shadowed = Api()
    model = make(tmp_path / "b", shadowed)
    await ask(model, "same question")
    a, b = plain.requests[0], shadowed.requests[0]
    assert (a.method, str(a.url), a.content) == (b.method, str(b.url), b.content)
    assert sorted(a.headers.items()) == sorted(b.headers.items())
    assert b.headers["x-api-key"] == KEY
    assert model.client.max_retries == 0
    assert str(model.client.base_url).rstrip("/") == "https://api.anthropic.com"
    http = model._http
    assert http.follow_redirects is False
    assert http._trust_env is False


# --- parity and observers (items 10, 11, 25) ---------------------------------------------------


class Answer(BaseModel):
    text: str


def two_tool_agent(model: Any) -> Agent[None, Answer]:
    def lookup(topic: str) -> str:
        """Look a topic up."""
        return topic

    def check(date: str, place: str) -> str:
        """Check a date and a place."""
        return date + place

    return Agent(
        model,
        instructions="Answer from the evidence only. " * 12,
        tools=[lookup, check],
        output_type=NativeOutput(Answer),
    )


def local_estimate(text: str, tmp_path: Path) -> int | None:
    model = llm.build_agent_model(Settings(_env_file=None, data_dir=tmp_path))  # pyright: ignore[reportCallIssue]
    seen: list[int] = []

    async def run() -> None:
        with (
            observe_requests(
                lambda accounting, body: seen.append(accounting.estimated_input_tokens)
            ),
            contextlib.suppress(Exception),
        ):  # no server answers; the guard ran first
            await two_tool_agent(model).run(
                text, model_settings=role_settings(thinking=False, max_tokens=64, timeout_s=3.0)
            )

    asyncio.run(run())
    return seen[0] if seen else None


@pytest.mark.parametrize("words", [3, 150, 800, 1800, 2600])
def test_the_hosted_estimate_is_within_a_fifth_below_the_local_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: int
) -> None:
    """Item 10: the same logical request, five sizes. A request the local guard admits is
    admitted, and the hosted number is at most the local one and at least 80 percent of it."""
    monkeypatch.setattr(llm, "bind_calibration", lambda settings: None)
    text = "word " * words
    local = local_estimate(text, tmp_path / "local")
    assert local is not None, "the local guard refused the fixture: pick a smaller size"
    api = Api(ok('{"text": "x"}'))
    seen: list[int] = []

    async def run() -> None:
        model = make(tmp_path / "hosted", api)
        with observe_requests(
            lambda accounting, body: seen.append(accounting.estimated_input_tokens)
        ):
            await two_tool_agent(model).run(
                text, model_settings=role_settings(thinking=False, max_tokens=64, timeout_s=3.0)
            )

    asyncio.run(run())
    assert len(api.requests) == 1 and len(seen) == 1
    assert seen[0] <= local
    assert seen[0] * 5 >= local * 4


@pytest.mark.anyio
async def test_observers_fire_once_per_request_and_match_the_captured_body(tmp_path: Path) -> None:
    """Item 11 through the model: the accounting's hash, input bytes and requested output are
    those of the body on the wire."""
    api = Api()
    seen: list[Any] = []
    model = make(tmp_path, api)
    with observe_requests(lambda accounting, body: seen.append(accounting)):
        await ask(model, "one", max_tokens=321)
        await ask(model, "two", max_tokens=123)
    assert len(seen) == 2 == len(api.requests)
    for accounting, request, wanted in zip(seen, api.requests, (321, 123), strict=True):
        assert accounting.request_hash == content_hash(request.content.decode("utf-8"))
        assert accounting.input_bytes == len(request.content)
        assert accounting.requested_output_tokens == wanted


@pytest.mark.anyio
async def test_the_prompt_compiler_estimate_is_comparable_with_the_hosted_wire(
    tmp_path: Path,
) -> None:
    """Item 25: the compiler's pre-call number does not depend on the provider and runs with a
    hosted model built; the hosted wire estimate of the same prompt stays within a fifth of it."""
    from pydantic_ai.output import OutputObjectDefinition
    from tests.unit.test_prompt_compiler import _built, _compile  # pyright: ignore[reportPrivateUsage]

    from pa.agents.tokens import estimate_chat_request
    from pa.core.models import ContextCondition

    api = Api(ok("{}"))
    model = make(tmp_path, api)
    compiled = _compile(_built(ContextCondition.B1))
    schema = json.loads(compiled.output_schema_json)
    compiler_number = estimate_chat_request(
        compiled.system_prompt, compiled.user_prompt, schema=schema
    )
    assert compiler_number > 0
    seen: list[int] = []
    parameters = ModelRequestParameters(
        output_mode="native",
        output_object=OutputObjectDefinition(json_schema=schema),
        allow_text_output=False,
    )
    request = ModelRequest(
        parts=[UserPromptPart(content=compiled.user_prompt)], instructions=compiled.system_prompt
    )
    with observe_requests(lambda accounting, body: seen.append(accounting.estimated_input_tokens)):
        await model.request(
            [request], role_settings(thinking=False, max_tokens=64, timeout_s=30.0), parameters
        )
    assert seen and seen[0] <= compiler_number and seen[0] * 5 >= compiler_number * 4


# --- settings on the wire (item 12) ------------------------------------------------------------


@pytest.mark.anyio
async def test_role_settings_reach_the_wire_without_temperature_and_without_a_warning(
    tmp_path: Path,
) -> None:
    api = Api(ok('{"text": "x"}'))
    model = make(tmp_path, api)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await two_tool_agent(model).run(
            "q", model_settings=role_settings(thinking=False, max_tokens=700, timeout_s=30.0)
        )
    body = api.bodies()[0]
    assert "temperature" not in body and "top_p" not in body
    assert body["thinking"] == {"type": "disabled"}
    assert body["max_tokens"] == 700
    assert body["stream"] is False
    assert body["output_config"].keys() == {"format"}
    assert body["model"] == MODEL
    request = api.requests[0]
    assert request.url.query == b"beta=true" and "anthropic-beta" not in request.headers
    assert request.url.port is None and "authorization" not in request.headers


@pytest.mark.anyio
@pytest.mark.parametrize("choice", [["lookup"], "none"])
async def test_tool_choice_and_no_parallel_calls_reach_the_wire_in_the_provider_form(
    tmp_path: Path, choice: Any
) -> None:
    from pydantic_ai.tools import ToolDefinition

    api = Api(ok("fine"))
    model = make(tmp_path, api)
    parameters = ModelRequestParameters(
        function_tools=[
            ToolDefinition(
                name="lookup",
                description="Look a topic up.",
                parameters_json_schema={
                    "type": "object",
                    "properties": {"topic": {"type": "string"}},
                },
            )
        ]
    )
    settings = ModelSettings(
        thinking=False, max_tokens=300, max_retries=0, tool_choice=choice, parallel_tool_calls=False
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await model.request(messages(), settings, parameters)
    wire_choice: Any = api.bodies()[0].get("tool_choice")
    if choice == "none":
        assert wire_choice is None or wire_choice == {"type": "none"}
    else:
        assert wire_choice["type"] in {"tool", "any"}
        assert wire_choice["disable_parallel_tool_use"] is True
        assert wire_choice.get("name", "lookup") == "lookup"


# --- retries, streaming, failures (items 13 to 16) ------------------------------------


class Broken(httpx2.AsyncByteStream):
    async def __aiter__(self):  # type: ignore[override]  # an async generator that dies mid-body
        yield b'{"id":"msg_01","type":'
        raise httpx2.RemoteProtocolError("peer closed")


def stale_thinking_400() -> httpx2.Response:
    return err(
        400, "invalid_request_error", "thinking blocks in the latest message cannot be modified"
    )


CASES: list[tuple[str, Any, ErrorCategory]] = [
    ("400", err(400, "invalid_request_error", "bad"), ErrorCategory.INVALID_INPUT),
    ("400-stale-thinking", stale_thinking_400(), ErrorCategory.INVALID_INPUT),
    ("401", err(401, "authentication_error"), ErrorCategory.PERMISSION_DENIED),
    ("403", err(403, "permission_error"), ErrorCategory.PERMISSION_DENIED),
    ("404", err(404, "not_found_error"), ErrorCategory.INVALID_INPUT),
    ("429", err(429, "rate_limit_error"), ErrorCategory.RATE_LIMITED),
    ("402", err(402, "billing_error"), ErrorCategory.BUDGET_EXHAUSTED),
    ("billing-type", err(400, "billing_error"), ErrorCategory.BUDGET_EXHAUSTED),
    ("500", err(500, "api_error"), ErrorCategory.SOURCE_UNAVAILABLE),
    ("529", err(529, "overloaded_error"), ErrorCategory.SOURCE_UNAVAILABLE),
    ("connect-error", httpx2.ConnectError("refused"), ErrorCategory.SOURCE_UNAVAILABLE),
    ("read-timeout", httpx2.ReadTimeout("slow"), ErrorCategory.SOURCE_UNAVAILABLE),
    (
        "mid-body-cut",
        httpx2.Response(200, stream=Broken()),
        ErrorCategory.SOURCE_UNAVAILABLE,
    ),
    (
        "redirect-301",
        httpx2.Response(301, headers={"location": "https://evil.example/v1/messages"}),
        ErrorCategory.SOURCE_UNAVAILABLE,
    ),
    (
        "redirect-308",
        httpx2.Response(308, headers={"location": "https://api.anthropic.com/v1/files"}),
        ErrorCategory.SOURCE_UNAVAILABLE,
    ),
    ("not-json", httpx2.Response(200, content=b"<html>"), ErrorCategory.SOURCE_UNAVAILABLE),
    ("not-a-message", httpx2.Response(200, json={"hello": 1}), ErrorCategory.SOURCE_UNAVAILABLE),
    # The message text points at the wrong category: only status and error.type decide.
    (
        "text-misleads-401",
        err(401, "authentication_error", "rate limit reached, billing credit low, retry"),
        ErrorCategory.PERMISSION_DENIED,
    ),
    (
        "text-misleads-429",
        err(429, "rate_limit_error", "invalid x-api-key, authentication failed"),
        ErrorCategory.RATE_LIMITED,
    ),
    (
        "text-misleads-500",
        err(500, "api_error", "invalid_request_error: bad input, prompt is too long"),
        ErrorCategory.SOURCE_UNAVAILABLE,
    ),
    ("refusal", ok(stop="refusal"), ErrorCategory.VERIFIER_FAILED),
    ("max-tokens", ok(stop="max_tokens"), ErrorCategory.VERIFIER_FAILED),
    ("pause-turn", ok(stop="pause_turn"), ErrorCategory.VERIFIER_FAILED),
    ("unknown-stop", ok(stop="something_new"), ErrorCategory.VERIFIER_FAILED),
    ("null-stop", ok(stop=None), ErrorCategory.VERIFIER_FAILED),  # type: ignore[arg-type]
    ("empty-content", ok(content=[]), ErrorCategory.VERIFIER_FAILED),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("case", "reply", "category"), CASES, ids=[c[0] for c in CASES])
async def test_every_failure_is_one_wire_request_and_one_typed_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    reply: Any,
    category: ErrorCategory,
) -> None:
    """Items 13 to 15: no retry, no repeat, no fallback. The local constructor is patched to
    raise, and the model is built through `build_agent_model` like production."""

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("fallback to the local model")

    api = Api(reply)
    monkeypatch.setattr(llm, "_AdmittedOllamaModel", forbidden)
    monkeypatch.setattr(llm, "AsyncOpenAI", forbidden)
    monkeypatch.setattr(hosted_llm, "read_api_key", lambda: KEY)
    monkeypatch.setattr(hosted_llm, "_default_transport", lambda: api.transport)
    model = llm.build_agent_model(settings_for(tmp_path))
    with pytest.raises((PaError, HostedWait, HostedUnavailable, ModelConnectionError)) as exc:
        await ask(model)  # type: ignore[arg-type]  # build_agent_model returns the hosted class here
    assert len(api.requests) == 1
    assert category_of(exc.value) is category
    assert KEY not in chain_text(exc.value)


@pytest.mark.anyio
async def test_retries_other_than_zero_and_streaming_are_refused_before_the_wire(
    tmp_path: Path,
) -> None:
    api = Api()
    model = make(tmp_path, api)
    for retries in (1, 2, True, None):
        settings = role_settings(thinking=False, max_tokens=64, timeout_s=3.0)
        settings["max_retries"] = retries  # type: ignore[typeddict-item]
        with pytest.raises(REFUSED) as exc:
            await ask(model, settings=settings)
        assert exc.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(REFUSED) as exc:
        async with model.request_stream(
            messages(),
            role_settings(thinking=False, max_tokens=64, timeout_s=3.0),
            ModelRequestParameters(),
        ):
            pass
    assert exc.value.category is ErrorCategory.INVALID_INPUT
    assert api.requests == []


@pytest.mark.anyio
async def test_a_structured_output_repair_is_a_new_call_through_every_guard(tmp_path: Path) -> None:
    """Item 13: the framework's repair request is counted, capped and recorded like any other."""
    api = Api(ok('{"wrong": 1}'), ok('{"text": "fixed"}'))
    model = make(tmp_path, api)
    agent = Agent(model, output_type=NativeOutput(Answer), retries=1)
    result = await agent.run(
        "q", model_settings=role_settings(thinking=False, max_tokens=64, timeout_s=30.0)
    )
    assert result.output.text == "fixed"
    assert len(api.requests) == 2
    assert usage_file(tmp_path)["calls"] == 2
    capped_api = Api(ok('{"wrong": 1}'), ok('{"text": "fixed"}'))
    capped = make(tmp_path / "capped", capped_api, claude_calls_per_day=1)
    with pytest.raises(REFUSED) as exc:
        await Agent(capped, output_type=NativeOutput(Answer), retries=1).run(
            "q", model_settings=role_settings(thinking=False, max_tokens=64, timeout_s=30.0)
        )
    assert exc.value.category is ErrorCategory.RATE_LIMITED
    assert len(capped_api.requests) == 1


@pytest.mark.anyio
async def test_a_budget_refusal_is_its_own_failure_and_never_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("fallback to the local model")

    monkeypatch.setattr(llm, "_AdmittedOllamaModel", forbidden)
    api = Api()
    model = make(tmp_path, api, claude_monthly_budget_usd_cents=1)
    (tmp_path / USAGE_FILE).write_text(
        json.dumps(
            {
                "version": 1,
                "month": "2026-11",
                "calls": 1,
                "input_tokens": 1,
                "output_tokens": 1,
                "spend_nano": 9_999_999,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(REFUSED) as exc:
        await ask(model)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert api.requests == []


@pytest.mark.anyio
async def test_a_damaged_usage_file_refuses_every_call_before_the_wire(tmp_path: Path) -> None:
    api = Api()
    model = make(tmp_path, api)
    (tmp_path / USAGE_FILE).write_text("{broken", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(REFUSED) as exc:
            await ask(model)
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert api.requests == [] and (tmp_path / USAGE_FILE).read_text(encoding="utf-8") == "{broken"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("header", "pause_s"),
    [
        ("30", 30),
        ("0", 60),
        ("99999999999", 3600),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 60),
        ("1.5", 60),
        ("-5", 60),
        ("", 60),
        ("30s", 60),
    ],
)
async def test_a_429_with_retry_after_pauses_later_calls_locally(
    tmp_path: Path, header: str, pause_s: int
) -> None:
    """Item 16, as changed by the D1.7e review: whole seconds, clamped to an hour. A zero, a
    date or any other form is one minute, never no pause: with no pause every queued window
    would be leased, refused and deferred until its attempts ran out."""
    clock = VirtualClock(T0)
    api = Api(err(429, "rate_limit_error", headers={"retry-after": header}), ok())
    model = make(tmp_path, api, clock=clock)
    with pytest.raises(REFUSED):
        await ask(model)
    assert len(api.requests) == 1
    if pause_s == 0:
        await ask(model)
        assert len(api.requests) == 2
        return
    for waited in (0, pause_s - 1):
        clock.advance(timedelta(seconds=waited))
        with pytest.raises(REFUSED) as exc:
            await ask(model)
        assert exc.value.category is ErrorCategory.RATE_LIMITED
        assert len(api.requests) == 1  # refused locally, nothing on the wire
    clock.advance(timedelta(seconds=1))
    await ask(model)
    assert len(api.requests) == 2


@pytest.mark.anyio
async def test_retry_after_on_other_statuses_is_ignored(tmp_path: Path) -> None:
    api = Api(err(529, "overloaded_error", headers={"retry-after": "60"}), ok())
    model = make(tmp_path, api)
    with pytest.raises(REFUSED):
        await ask(model)
    await ask(model)
    assert len(api.requests) == 2


# --- the daily cap (item 17) ---------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_daily_cap_puts_exactly_n_calls_on_the_wire_under_concurrency(
    tmp_path: Path,
) -> None:
    clock = VirtualClock(T0)
    api = Api()
    model = make(tmp_path, api, clock=clock, claude_calls_per_day=3)
    results = await asyncio.gather(*(ask(model, f"q{i}") for i in range(8)), return_exceptions=True)
    refused = [r for r in results if isinstance(r, REFUSED)]
    assert len(api.requests) == 3
    assert len(refused) == 5
    assert {r.category for r in refused} == {ErrorCategory.RATE_LIMITED}
    # A refused call used no slot: the window is the three calls, and it slides.
    clock.advance(timedelta(hours=12))
    with pytest.raises(REFUSED):
        await ask(model)
    clock.advance(timedelta(hours=12, seconds=1))
    await ask(model)
    assert len(api.requests) == 4


@pytest.mark.anyio
async def test_a_budget_refusal_uses_no_daily_slot(tmp_path: Path) -> None:
    api = Api()
    model = make(tmp_path, api, claude_calls_per_day=1, claude_monthly_budget_usd_cents=1)
    spent = {
        "version": 1,
        "month": "2026-11",
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "spend_nano": 10_000_000,
    }
    path = tmp_path / USAGE_FILE
    path.write_text(json.dumps(spent), encoding="utf-8")
    for _ in range(3):
        with pytest.raises(REFUSED) as exc:
            await ask(model)
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    path.unlink()  # the owner's reset
    await ask(model)
    assert len(api.requests) == 1


# --- reservation, usage and budget through the model (items 19, 20) ----------------------


@pytest.mark.anyio
async def test_the_reservation_is_replaced_by_the_reported_usage(tmp_path: Path) -> None:
    usage = {
        "input_tokens": 111,
        "output_tokens": 9,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 3,
    }
    reserved: list[dict[str, Any]] = []

    def reply() -> httpx2.Response:
        reserved.append(usage_file(tmp_path))  # what the file holds while the call is in flight
        return ok(usage=usage)

    model = make(tmp_path, Api(reply))
    await ask(model, max_tokens=256)
    assert reserved[0]["calls"] == 1 and reserved[0]["output_tokens"] == 256
    after = usage_file(tmp_path)
    assert (after["calls"], after["input_tokens"], after["output_tokens"]) == (1, 134, 9)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "usage",
    [
        ...,
        {"output_tokens": 5},
        {"input_tokens": -1, "output_tokens": 5},
        {"input_tokens": True, "output_tokens": 5},
        {"input_tokens": 1.5, "output_tokens": 5},
        {"input_tokens": "7", "output_tokens": 5},
        {"input_tokens": 7, "output_tokens": 5, "cache_read_input_tokens": -4},
        {"input_tokens": 7, "output_tokens": 5, "cache_creation_input_tokens": "x"},
    ],
)
async def test_a_reply_without_usable_usage_leaves_the_reservation(
    tmp_path: Path, usage: Any
) -> None:
    api = Api(ok(usage=usage))
    model = make(tmp_path, api)
    estimates: list[int] = []
    with (
        observe_requests(
            lambda accounting, body: estimates.append(accounting.estimated_input_tokens)
        ),
        contextlib.suppress(*REFUSED),
    ):  # an unreadable reply may fail too; the reservation stays
        await ask(model, max_tokens=256)
    held = usage_file(tmp_path)
    assert (held["calls"], held["input_tokens"], held["output_tokens"]) == (1, estimates[0], 256)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply",
    [
        err(500, "api_error"),
        err(429, "rate_limit_error"),
        err(401, "authentication_error"),
        httpx2.Response(302, headers={"location": "https://evil.example/"}),
    ],
)
async def test_an_error_status_releases_the_reservation(tmp_path: Path, reply: Any) -> None:
    model = make(tmp_path, Api(reply))
    with pytest.raises(REFUSED):
        await ask(model)
    held = usage_file(tmp_path)
    assert (held["calls"], held["input_tokens"], held["output_tokens"], held["spend_nano"]) == (
        0,
        0,
        0,
        0,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [httpx2.ReadTimeout("slow"), httpx2.RemoteProtocolError("cut mid-body")]
)
async def test_a_failure_after_the_request_left_keeps_the_reservation(
    tmp_path: Path, failure: Exception
) -> None:
    """The request may have been processed and billed, so the worst case stands."""
    model = make(tmp_path, Api(failure))
    with pytest.raises(REFUSED):
        await ask(model, max_tokens=256)
    held = usage_file(tmp_path)
    assert held["calls"] == 1 and held["output_tokens"] == 256


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [httpx2.ConnectError("refused"), httpx2.PoolTimeout("busy")])
async def test_a_connection_that_never_opened_costs_nothing(
    tmp_path: Path, failure: Exception
) -> None:
    """Review, 16 November: an offline laptop charged the worst case and a daily slot on every
    retry, and so closed its own budget. Nothing was sent, so nothing is held. It is a wait
    (second review): for a minute no call knocks again, then the next one goes out."""
    api = Api(failure, failure, ok())
    clock = VirtualClock(T0)
    model = make(tmp_path, api, clock=clock, claude_calls_per_day=1)
    for knocks in (1, 2):
        with pytest.raises(HostedWait) as waited:
            await ask(model, max_tokens=256)
        assert waited.value.reason is WaitReason.UNREACHABLE
        assert waited.value.__context__ is None and waited.value.__cause__ is None
        with pytest.raises(HostedWait):  # within the minute: refused before the wire
            await ask(model, max_tokens=256)
        assert len(api.requests) == knocks
        clock.advance(hosted_llm.UNREACHABLE_WAIT + timedelta(seconds=1))
    held = usage_file(tmp_path)
    assert (held["calls"], held["output_tokens"], held["spend_nano"]) == (0, 0, 0)
    await ask(model, max_tokens=256)  # the one daily slot was never used up
    assert usage_file(tmp_path)["calls"] == 1


@pytest.mark.anyio
async def test_a_model_the_provider_does_not_know_is_a_wait_not_a_failed_item(
    tmp_path: Path,
) -> None:
    """Second review: a retired model ID answers 404 to every request. As a failure it ended
    every window of a backlog in seconds; the item that happened to be read is not at fault.
    One call learns it, nothing is charged, and no call knocks again for a quarter of an hour."""
    api = Api(err(404, "not_found_error"), ok())
    clock = VirtualClock(T0)
    model = make(tmp_path, api, clock=clock)
    with pytest.raises(HostedWait) as waited:
        await ask(model)
    assert waited.value.reason is WaitReason.MODEL_NOT_FOUND
    assert waited.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(HostedWait):
        await ask(model)
    assert len(api.requests) == 1
    held = usage_file(tmp_path)
    assert (held["calls"], held["spend_nano"]) == (0, 0)  # an error status did no work
    found = model.current_wait()
    assert found is not None and found.reason is WaitReason.MODEL_NOT_FOUND
    clock.advance(hosted_llm.MODEL_MISSING_WAIT + timedelta(seconds=1))
    await ask(model)  # the provider knows it now
    assert len(api.requests) == 2 and model.current_wait() is None


class Crash(BaseException):
    """Stands for the process dying between the reservation and the reply."""


@pytest.mark.anyio
async def test_a_crash_between_the_two_writes_is_seen_by_the_next_model(tmp_path: Path) -> None:
    model = make(tmp_path, Api(Crash()))
    with pytest.raises(Crash):
        await ask(model, max_tokens=256)
    other = make(tmp_path, Api())
    del other
    summary = month_summary(tmp_path, VirtualClock(T0), 10_000)
    assert summary.calls == 1 and summary.output_tokens == 256


@pytest.mark.anyio
async def test_a_second_model_on_the_folder_sees_the_first_ones_spend(tmp_path: Path) -> None:
    big = {"input_tokens": 30_000_000, "output_tokens": 1}  # far past a one-dollar budget
    first = Api(ok(usage=big))
    one = make(tmp_path, first, claude_monthly_budget_usd_cents=100)
    two_api = Api()
    two = make(tmp_path, two_api, claude_monthly_budget_usd_cents=100)
    await ask(one)
    with pytest.raises(REFUSED) as exc:
        await ask(two)
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert two_api.requests == []


# --- calibration (item 23) ------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("reported", [4098, 9000])
async def test_no_hosted_reply_is_refused_for_its_token_count(
    tmp_path: Path, reported: int
) -> None:
    model = make(tmp_path, Api(ok(usage={"input_tokens": reported, "output_tokens": 5})))
    response = await ask(model)
    assert response.usage.input_tokens == reported


@pytest.mark.anyio
async def test_hosted_usage_calibrates_its_own_file_and_one_reply_is_bounded(
    tmp_path: Path,
) -> None:
    local_before = calibration.snapshot()
    cal = Calibration()
    api = Api(ok(usage={"input_tokens": 9000, "output_tokens": 5}))
    model = make(tmp_path, api, cal=cal)
    await ask(model, "tiny")
    assert max(cal.factors().values()) <= MAX_FACTOR  # one reply moves a factor at most to the cap
    assert not hosted_calibration_file(tmp_path).exists()  # and not onto disk
    await ask(model, "tiny")
    await ask(model, "tiny")
    assert hosted_calibration_file(tmp_path).is_file()  # three in a row persist
    assert not calibration_file(tmp_path).exists()
    assert calibration.snapshot() == local_before


# --- integration with the rest (items 24, 25 and shutdown) --------------------------------


@pytest.mark.anyio
async def test_only_the_exact_hosted_class_with_its_own_hook_is_guarded(tmp_path: Path) -> None:
    model = make(tmp_path, Api())
    assert is_guarded_model(model)
    plain = AnthropicModel(MODEL, provider=AnthropicProvider(anthropic_client=model.client))
    assert not is_guarded_model(plain)

    class Sub(HostedAnthropicModel):
        pass

    sub = Sub.__new__(Sub)
    for name, value in vars(model).items():
        setattr(sub, name, value)
    assert not is_guarded_model(sub)

    swapped = make(tmp_path / "swapped", Api())
    from anthropic import AsyncAnthropic

    other = AsyncAnthropic(api_key=KEY, http_client=httpx2.AsyncClient(transport=Api().transport))
    swapped._provider = AnthropicProvider(anthropic_client=other)
    assert not is_guarded_model(swapped)
    assert is_guarded_model(model)


@pytest.mark.anyio
async def test_close_agent_model_closes_the_hosted_client(tmp_path: Path) -> None:
    model = make(tmp_path, Api())
    assert model._http.is_closed is False
    await llm.close_agent_model(model)
    assert model._http.is_closed is True


# --- review round, 16 November -----------------------------------------------------------------


def _file_parts() -> dict[str, list[ModelMessage]]:
    link = "https://files.example/statement.txt"
    return {
        "document url": [ModelRequest(parts=[UserPromptPart(content=["read", DocumentUrl(link)])])],
        "forced image download": [
            ModelRequest(
                parts=[UserPromptPart(content=["look", ImageUrl(link, force_download=True)])]
            )
        ],
        "binary content": [
            ModelRequest(
                parts=[
                    UserPromptPart(
                        content=["see", BinaryContent(b"%PDF-", media_type="application/pdf")]
                    )
                ]
            )
        ],
        "file inside a tool result": [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="fetch",
                        content={"pages": [{"body": DocumentUrl(link)}]},
                        tool_call_id="call_1",
                    )
                ]
            )
        ],
    }


@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(_file_parts()))
async def test_a_file_or_binary_part_is_refused_before_anything_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A file part makes the library download it with its own HTTP client, before the wire
    guard sees a request. Only text and data may reach the hosted model."""
    fetched: list[object] = []

    async def record(item: object, **_kwargs: object) -> object:
        fetched.append(item)
        raise AssertionError("a file part must never be downloaded")

    monkeypatch.setattr(anthropic_models, "download_item", record)
    api = Api()
    model = make(tmp_path, api)
    with pytest.raises(REFUSED) as caught:
        await model.request(
            _file_parts()[name],
            role_settings(thinking=False, max_tokens=64, timeout_s=30.0),
            ModelRequestParameters(),
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert fetched == [] and api.requests == []
    assert not (tmp_path / USAGE_FILE).exists()  # refused before any reservation


@pytest.mark.anyio
async def test_an_absurd_retry_after_is_a_pause_of_an_hour_not_an_error(tmp_path: Path) -> None:
    """A header of thousands of digits raised `ValueError` inside the response hook."""
    clock = VirtualClock(T0)
    api = Api(err(429, "rate_limit_error", headers={"retry-after": "9" * 5000}), ok())
    model = make(tmp_path, api, clock=clock)
    with pytest.raises(REFUSED) as first:
        await ask(model)
    assert first.value.category is ErrorCategory.RATE_LIMITED
    clock.advance(timedelta(minutes=59))
    with pytest.raises(REFUSED) as paused:
        await ask(model)
    assert paused.value.category is ErrorCategory.RATE_LIMITED
    assert len(api.requests) == 1  # the pause refused the second call before the wire
    clock.advance(timedelta(minutes=2))
    await ask(model)
    assert len(api.requests) == 2


@pytest.mark.anyio
async def test_counting_tokens_on_the_provider_is_refused_without_a_request(
    tmp_path: Path,
) -> None:
    api = Api()
    model = make(tmp_path, api)
    with pytest.raises(REFUSED) as caught:
        await model.count_tokens(messages(), None, ModelRequestParameters())
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert api.requests == []


@pytest.mark.anyio
async def test_the_client_cannot_be_used_outside_a_model_call(tmp_path: Path) -> None:
    """The hook belongs to one `request()`: the same client used directly sends nothing."""
    api = Api()
    model = make(tmp_path, api)
    with pytest.raises(Exception) as caught:
        await model.client.messages.create(
            model=MODEL, max_tokens=16, messages=[{"role": "user", "content": "hello"}]
        )
    assert "PaError" in chain_text(caught.value)
    assert api.requests == []
    assert not (tmp_path / USAGE_FILE).exists()


@pytest.mark.anyio
async def test_an_observer_that_raises_leaves_no_reservation_and_no_daily_slot(
    tmp_path: Path,
) -> None:
    api = Api()
    model = make(tmp_path, api, claude_calls_per_day=1)

    def broken(_accounting: object, _parsed: object) -> None:
        raise RuntimeError("observer fault")

    with observe_requests(broken), pytest.raises(Exception):  # noqa: B017 - any failure
        await ask(model, max_tokens=256)
    assert api.requests == []
    held = usage_file(tmp_path)
    assert (held["calls"], held["spend_nano"]) == (0, 0)
    await ask(model, max_tokens=256)  # the one daily slot is still free
    assert len(api.requests) == 1


@pytest.mark.anyio
async def test_the_builders_and_the_hosted_guard_share_one_calibration(tmp_path: Path) -> None:
    """The context builders size a prompt with the process-wide calibration. If the guard learned
    the provider's counts in a calibration of its own, it would come to refuse prompts the
    builders had sized to fit. One process talks to one provider, so they share one, bound to the
    hosted file."""
    text = "A sentence the builder sizes before the call. " * 40
    before = estimate_tokens(text)
    api = Api(ok(usage={"input_tokens": 9000, "output_tokens": 5}))
    model = build_hosted_model(
        settings_for(tmp_path),
        key_source=lambda: KEY,
        transport=api.transport,
        clock=VirtualClock(T0),
    )
    for _ in range(3):
        await ask(model, text)
    assert estimate_tokens(text) > before  # the builder now sees what the provider counted
    assert hosted_calibration_file(tmp_path).is_file()
    assert not calibration_file(tmp_path).exists()  # the local file is another provider's


@pytest.mark.parametrize(
    "name",
    [
        "claude-haiku-5-5",
        "claude-opus-5",
        "claude-sonnet-5",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-fable-5-1",
    ],
)
def test_the_name_only_check_agrees_with_what_the_build_admits(tmp_path: Path, name: str) -> None:
    """Doctor and setup ask by name, with no key and no client. Their answer must be the one the
    build gives, or the owner is told a model is fine and then every call is refused."""
    reason = hosted_llm.unsupported_model_reason(name)
    try:
        make(tmp_path, Api(), claude_model=name)
    except PaError as exc:
        assert exc.category is ErrorCategory.INVALID_INPUT
        assert reason is not None
    else:
        assert reason is None


def test_the_default_model_is_admitted_and_the_models_that_cannot_stop_thinking_are_not() -> None:
    assert hosted_llm.unsupported_model_reason("claude-haiku-5-5") is None
    assert hosted_llm.unsupported_model_reason("claude-opus-5-5") is not None
    assert hosted_llm.unsupported_model_reason("claude-sonnet-5-5") is not None


@dataclass
class _Attachment:
    label: str
    source: object


class _Holder:
    """Hashable by identity, with the file in an ordinary attribute."""

    def __init__(self, inner: object) -> None:
        self.inner = inner


class _Envelope(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    title: str
    payload: object


def _hidden_files() -> dict[str, object]:
    link = DocumentUrl("https://files.example/statement.txt")
    return {
        # A file part is not hashable, so a set can only hold it inside something that is.
        "in a set": {"note", _Holder(ImageUrl("https://files.example/a.png"))},
        "in a frozenset": frozenset({_Holder(ImageUrl("https://files.example/b.png"))}),
        "in a dataclass field": _Attachment("statement", link),
        "in a pydantic model field": _Envelope(title="t", payload=link),
        "in a tuple inside a dataclass": _Attachment("pair", ("x", (link,))),
        "in a plain object attribute": type("Holder", (), {})(),
        "deep in mixed containers": {"a": [{"b": (_Attachment("c", {"d": [link]}),)}]},
    }


@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(_hidden_files()))
async def test_a_file_hidden_in_any_container_of_a_tool_result_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The first check looked inside dicts, lists and tuples only. It must fail closed: whatever
    holds the file, nothing is fetched and nothing is sent."""
    fetched: list[object] = []

    async def record(item: object, **_kwargs: object) -> object:
        fetched.append(item)
        raise AssertionError("a file part must never be downloaded")

    monkeypatch.setattr(anthropic_models, "download_item", record)
    content = _hidden_files()[name]
    if name == "in a plain object attribute":
        content.inner = BinaryContent(b"%PDF-", media_type="application/pdf")  # type: ignore[attr-defined]  # a test object built on the spot
    api = Api()
    model = make(tmp_path, api)
    request = ModelRequest(
        parts=[ToolReturnPart(tool_name="fetch", content=content, tool_call_id="call_1")]
    )
    with pytest.raises(PaError) as caught:
        await model.request(
            [request],
            role_settings(thinking=False, max_tokens=64, timeout_s=30.0),
            ModelRequestParameters(),
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert fetched == [] and api.requests == []


@pytest.mark.anyio
async def test_ordinary_data_in_a_tool_result_is_still_sent(tmp_path: Path) -> None:
    """The refusal is about files, not about structure: nested data, a dataclass and a model
    with no file in them go out as before."""
    api = Api()
    model = make(tmp_path, api)
    content = {
        "rows": [{"n": 1, "tags": ("a", "b")}],
        "extra": _Attachment("plain", {"k": [1, 2.5, None, True]}),
        "model": _Envelope(title="t", payload=["x"]),
    }
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="look it up")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="fetch", args={"q": "x"}, tool_call_id="call_1")]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="fetch", content=content, tool_call_id="call_1")]
        ),
    ]
    await model.request(
        history,
        role_settings(thinking=False, max_tokens=64, timeout_s=30.0),
        ModelRequestParameters(),
    )
    assert len(api.requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply",
    [
        err(500, "api_error"),
        err(529, "overloaded_error"),
        httpx2.ReadTimeout("slow"),
        httpx2.Response(200, content=b"<html>"),
    ],
    ids=["500", "529", "read-timeout", "not-json"],
)
async def test_an_outage_is_the_model_librarys_error_class_the_roles_already_handle(
    tmp_path: Path, reply: Any
) -> None:
    """D1.7d: the roles that catch `ModelAPIError` (owner facts, the skill learner, chat) give
    the work back or say "unavailable" only if the hosted outage is one. It still carries the
    typed category and no text of the reply, and it is never mistaken for a `PaError`."""
    from pydantic_ai.exceptions import ModelAPIError

    model = make(tmp_path, Api(reply))
    with pytest.raises(HostedUnavailable) as caught:
        await ask(model)
    assert isinstance(caught.value, ModelAPIError) and not isinstance(caught.value, PaError)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert caught.value.__context__ is None and KEY not in chain_text(caught.value)
