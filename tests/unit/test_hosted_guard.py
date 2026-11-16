"""The hosted final-wire guard (D1.7a items 5 to 9 and 11).

Every case goes through a real `httpx2.AsyncClient` with the guard installed as its request hook
and an `httpx2.MockTransport` behind it. A refusal is proven by a transport handler that was
never called, and no assertion reads message text."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from pa.agents.hosted_guard import guard_hook
from pa.agents.request_guard import (
    INPUT_LIMIT,
    MAX_WIRE_BYTES,
    observe_requests,
    track_estimates,
)
from pa.agents.tokens import Calibration
from pa.core.canonical import content_hash
from pa.core.results import ErrorCategory, PaError

MODEL = "claude-haiku-5-5"
URL = "https://api.anthropic.com/v1/messages?beta=true"
KEY = "sk-ant-" + "sentinel" * 5  # built at runtime: not a real-looking literal
GOOD_HEADERS = {
    "x-api-key": KEY,
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}


def valid(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": MODEL,
        "max_tokens": 1024,
        "stream": False,
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hello there"}]}],
    }
    body.update(changes)
    return {k: v for k, v in body.items() if v is not ...}


class Wire:
    """A guarded client over a transport that counts what reaches it."""

    def __init__(
        self, *, follow: bool = False, redirect_to: str | None = None, status: int = 302
    ) -> None:
        self.calls: list[httpx2.Request] = []
        self._redirect_to = redirect_to
        self._status = status

        def handler(request: httpx2.Request) -> httpx2.Response:
            self.calls.append(request)
            if self._redirect_to is not None and len(self.calls) == 1:
                return httpx2.Response(self._status, headers={"location": self._redirect_to})
            return httpx2.Response(200, json={"ok": True})

        self.client = httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler),
            event_hooks={"request": [guard_hook(MODEL, Calibration())]},
            follow_redirects=follow,
            trust_env=False,
        )

    async def post(
        self,
        *,
        url: str = URL,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        body: Any = None,
        raw: bytes | None = None,
    ) -> httpx2.Response:
        content = (
            raw if raw is not None else json.dumps(body if body is not None else valid()).encode()
        )
        return await self.client.request(
            method, url, headers=GOOD_HEADERS if headers is None else headers, content=content
        )


async def refused(wire: Wire, category: ErrorCategory, **kwargs: Any) -> None:
    with pytest.raises(PaError) as exc:
        await wire.post(**kwargs)
    assert exc.value.category is category
    assert wire.calls == []
    assert KEY not in repr(exc.value) and KEY not in str(exc.value)


@pytest.mark.anyio
async def test_a_valid_request_reaches_the_transport_once() -> None:
    wire = Wire()
    assert (await wire.post()).status_code == 200
    assert len(wire.calls) == 1
    assert wire.calls[0].headers["x-api-key"] == KEY


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("case", "kwargs"),
    [
        ("method-get", {"method": "GET"}),
        ("method-put", {"method": "PUT"}),
        ("scheme-http", {"url": "http://api.anthropic.com/v1/messages"}),
        ("host-trailing-dot", {"url": "https://api.anthropic.com./v1/messages"}),
        ("host-suffix-lookalike", {"url": "https://api.anthropic.com.evil.example/v1/messages"}),
        ("host-prefix-lookalike", {"url": "https://evilapi.anthropic.com/v1/messages"}),
        ("host-other-subdomain", {"url": "https://console.anthropic.com/v1/messages"}),
        ("port", {"url": "https://api.anthropic.com:8443/v1/messages"}),
        ("userinfo", {"url": "https://" + "user" + ":" + "x" + "@api.anthropic.com/v1/messages"}),
        ("path-trailing-slash", {"url": "https://api.anthropic.com/v1/messages/"}),
        ("path-double-slash", {"url": "https://api.anthropic.com//v1/messages"}),
        ("path-percent-encoded", {"url": "https://api.anthropic.com/v1/%6Dessages"}),
        ("path-batches", {"url": "https://api.anthropic.com/v1/messages/batches"}),
        ("path-count-tokens", {"url": "https://api.anthropic.com/v1/messages/count_tokens"}),
        ("path-files", {"url": "https://api.anthropic.com/v1/files"}),
        ("path-models", {"url": "https://api.anthropic.com/v1/models"}),
        ("query-extra", {"url": "https://api.anthropic.com/v1/messages?beta=true&x=1"}),
        ("query-other", {"url": "https://api.anthropic.com/v1/messages?beta=false"}),
        ("query-empty-marker", {"url": "https://api.anthropic.com/v1/messages?"}),
    ],
)
async def test_the_url_and_method_are_exactly_the_messages_endpoint(
    case: str, kwargs: dict[str, Any]
) -> None:
    del case  # the parametrize id is the case ID
    await refused(Wire(), ErrorCategory.INVALID_INPUT, **kwargs)


@pytest.mark.anyio
@pytest.mark.parametrize("url", ["https://api.anthropic.com/v1/messages", URL])
async def test_the_query_is_empty_or_exactly_beta_true(url: str) -> None:
    wire = Wire()
    await wire.post(url=url)
    assert len(wire.calls) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "extra",
    [
        {"authorization": "Bearer " + KEY},
        {"anthropic-beta": "files-api-2025-04-14"},
        {"x-forwarded-for": "10.0.0.1"},
        {"cookie": "a=b"},
        {"proxy-authorization": "Basic abc"},
        {"anthropic-dangerous-direct-browser-access": "true"},
    ],
)
async def test_a_header_off_the_allowlist_is_refused(extra: dict[str, str]) -> None:
    await refused(Wire(), ErrorCategory.INVALID_INPUT, headers={**GOOD_HEADERS, **extra})


@pytest.mark.anyio
async def test_allowlisted_and_stainless_headers_pass() -> None:
    wire = Wire()
    headers = {
        **GOOD_HEADERS,
        "accept": "application/json",
        "accept-encoding": "gzip",
        "user-agent": "x",
        "x-stainless-lang": "python",
        "X-Stainless-Retry-Count": "0",
    }
    await wire.post(headers=headers)
    assert len(wire.calls) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("status", [301, 302, 307, 308])
@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/v1/messages?beta=true",
        "http://api.anthropic.com/v1/messages?beta=true",
        "https://api.anthropic.com:8443/v1/messages?beta=true",
        "https://api.anthropic.com/v1/files",
        "https://api.anthropic.com/v1/messages/batches",
    ],
)
async def test_a_redirect_is_never_followed_with_the_key(status: int, location: str) -> None:
    """Item 7, the guard's half: even a client that follows redirects makes one wire request."""
    wire = Wire(follow=True, redirect_to=location, status=status)
    with pytest.raises(PaError) as exc:
        await wire.post()
    assert exc.value.category is ErrorCategory.INVALID_INPUT
    assert len(wire.calls) == 1
    assert [str(call.url.host) for call in wire.calls] == ["api.anthropic.com"]


@pytest.mark.anyio
async def test_a_duplicate_json_key_is_refused() -> None:
    raw = (
        b'{"model":"%s","max_tokens":10,"max_tokens":20,"messages":[{"role":"user","content":"x"}]}'
    )
    await refused(Wire(), ErrorCategory.INVALID_INPUT, raw=raw % MODEL.encode())


@pytest.mark.anyio
@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
async def test_a_non_finite_number_is_refused(constant: bytes) -> None:
    raw = (
        b'{"model":"' + MODEL.encode() + b'","max_tokens":10,"messages":'
        b'[{"role":"user","content":"x"}],"x":' + constant + b"}"
    )
    await refused(Wire(), ErrorCategory.INVALID_INPUT, raw=raw)


@pytest.mark.anyio
async def test_a_body_over_the_wire_limit_is_refused_as_over_the_cap() -> None:
    raw = json.dumps(valid(messages=[{"role": "user", "content": "x" * MAX_WIRE_BYTES}])).encode()
    await refused(Wire(), ErrorCategory.BUDGET_EXHAUSTED, raw=raw)


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["mcp_servers", "container", "metadata", "service_tier", "speed"])
async def test_a_field_off_the_closed_list_is_refused(field: str) -> None:
    await refused(Wire(), ErrorCategory.INVALID_INPUT, body=valid(**{field: {"x": 1}}))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "changes",
    [
        {"model": "claude-opus-5-5"},
        {"model": MODEL + " "},
        {"model": ...},
        {"stream": True},
        {"stream": 0},
        {"max_tokens": 1025},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": True},
        {"max_tokens": 1024.0},
        {"max_tokens": "1024"},
        {"max_tokens": ...},
        {"thinking": {"type": "enabled", "budget_tokens": 1024}},
        {"thinking": {"type": "adaptive"}},
        {"thinking": {"type": "disabled", "budget_tokens": 5}},
        {"output_config": {"effort": "high"}},
        {"output_config": {"format": {"type": "json_schema", "schema": {}}, "effort": "low"}},
        {"messages": []},
        {"messages": ...},
        {"messages": "hello"},
        {"messages": ["hello"]},
        {"messages": [{"role": "user", "content": [{"type": "image", "source": {}}]}]},
        {"messages": [{"role": "user", "content": [{"type": "document", "source": {}}]}]},
        {"messages": [{"role": "user", "content": [{"type": "server_tool_use", "id": "a"}]}]},
        {"messages": [{"role": "user", "content": [{"type": "mcp_tool_use", "id": "a"}]}]},
        {"messages": [{"role": "user", "content": [{"type": "redacted_thinking", "data": "a"}]}]},
        {"tools": [{"type": "web_search_20250305", "name": "web_search"}]},
        {"tools": [{"type": "bash_20250124", "name": "bash"}]},
        {"tools": ["not-a-tool"]},
    ],
)
async def test_body_fields_outside_the_contract_are_refused(changes: dict[str, Any]) -> None:
    await refused(Wire(), ErrorCategory.INVALID_INPUT, body=valid(**changes))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"stream": ...},
        {"thinking": ...},
        {"max_tokens": 1},
        {"system": "You are careful."},
        {"system": [{"type": "text", "text": "You are careful."}]},
        {"tools": [{"name": "lookup", "description": "d", "input_schema": {"type": "object"}}]},
        {"tools": [{"type": "custom", "name": "lookup", "input_schema": {"type": "object"}}]},
        {"output_config": {"format": {"type": "json_schema", "schema": {"type": "object"}}}},
        {"tool_choice": {"type": "any", "disable_parallel_tool_use": True}},
        {"tool_choice": {"type": "none"}},
        {"messages": [{"role": "user", "content": "plain string content"}]},
        {
            "messages": [
                {"role": "user", "content": "q"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "t", "signature": "s"},
                        {"type": "tool_use", "id": "t1", "name": "lookup", "input": {"a": 1}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": [{"type": "text", "text": "r"}],
                        }
                    ],
                },
            ]
        },
    ],
)
async def test_the_shapes_the_library_sends_are_admitted(changes: dict[str, Any]) -> None:
    wire = Wire()
    await wire.post(body=valid(**changes))
    assert len(wire.calls) == 1


def sized(system: Any = None, tail_text: str = "", **extra: Any) -> dict[str, Any]:
    return valid(
        system=system if system is not None else ...,
        messages=[{"role": "user", "content": [{"type": "text", "text": tail_text or "q"}]}],
        **extra,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "where",
    [
        "user_text",
        "system_string",
        "system_blocks",
        "tool_use_input",
        "tool_result_nested",
        "tool_schema",
        "output_format",
    ],
)
async def test_the_input_cap_counts_every_place_text_can_hide(where: str) -> None:
    """Item 9: the same large text, put in each field, passes small and is refused large."""

    def build(text: str) -> dict[str, Any]:
        base = valid()
        if where == "user_text":
            base["messages"] = [{"role": "user", "content": [{"type": "text", "text": text}]}]
        elif where == "system_string":
            base["system"] = text
        elif where == "system_blocks":
            base["system"] = [{"type": "text", "text": text}]
        elif where == "tool_use_input":
            base["messages"] = [
                {"role": "user", "content": "q"},
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "a", "name": "n", "input": {"k": text}}],
                },
            ]
        elif where == "tool_result_nested":
            base["messages"] = [
                {"role": "user", "content": "q"},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "a",
                            "content": [{"type": "text", "text": text}],
                        }
                    ],
                },
            ]
        elif where == "tool_schema":
            base["tools"] = [{"name": "n", "description": text, "input_schema": {"type": "object"}}]
        else:
            base["output_config"] = {
                "format": {"type": "json_schema", "schema": {"description": text}}
            }
        return base

    wire = Wire()
    await wire.post(body=build("word " * 200))
    assert len(wire.calls) == 1
    await refused(Wire(), ErrorCategory.BUDGET_EXHAUSTED, body=build("word " * (INPUT_LIMIT * 2)))


@pytest.mark.anyio
async def test_the_observers_fire_once_per_wire_request_with_matching_accounting() -> None:
    """Item 11: `RequestAccounting` carries the hash, input bytes and requested output of the
    captured body, and the estimate sink receives the admitted estimate."""
    seen: list[tuple[Any, dict[str, Any]]] = []
    wire = Wire()
    body = valid(max_tokens=300, system="Be brief.")
    with (
        observe_requests(lambda accounting, parsed: seen.append((accounting, parsed))),
        track_estimates() as estimates,
    ):
        await wire.post(body=body)
        await wire.post(body=body)
    assert len(seen) == 2 and len(estimates) == 2 and len(wire.calls) == 2
    accounting, parsed = seen[0]
    captured = wire.calls[0].content
    assert accounting.request_hash == content_hash(captured.decode("utf-8"))
    assert accounting.input_bytes == len(captured)
    assert accounting.requested_output_tokens == 300
    assert accounting.estimated_input_tokens == estimates[0].total
    assert parsed["max_tokens"] == 300


@pytest.mark.anyio
async def test_an_observer_that_raises_does_not_put_the_body_or_the_key_in_the_error() -> None:
    def failing(accounting: Any, parsed: dict[str, Any]) -> None:
        raise RuntimeError("observer failed")

    wire = Wire()
    with observe_requests(failing), pytest.raises(RuntimeError) as exc:
        await wire.post(body=valid(system="private words " + KEY))
    chain: list[BaseException | None] = [exc.value]
    while chain[-1] is not None and (chain[-1].__cause__ or chain[-1].__context__):
        chain.append(chain[-1].__cause__ or chain[-1].__context__)
    text = " ".join(repr(e) + str(e) for e in chain if e is not None)
    assert KEY not in text and "private words" not in text
    assert wire.calls == []


@pytest.mark.parametrize(
    ("block", "extra_key"),
    [
        ({"type": "thinking", "thinking": "t"}, "signature"),
        ({"type": "text", "text": "t"}, "citations"),
        ({"type": "tool_result", "tool_use_id": "a", "content": "r"}, "note"),
        ({"type": "tool_use", "id": "a", "name": "n", "input": {}}, "caller"),
    ],
)
def test_the_estimate_charges_every_string_in_a_block(
    block: dict[str, Any], extra_key: str
) -> None:
    """Item 9 (amended): a field the estimate has never heard of still costs what it weighs."""
    from pa.agents.tokens import estimate_messages_wire

    def estimate(value: dict[str, Any]) -> int:
        body = {"messages": [{"role": "user", "content": [value]}]}
        return estimate_messages_wire(body, calibration=Calibration()).total

    base = estimate(block)
    small = estimate({**block, extra_key: "word " * 50})
    large = estimate({**block, extra_key: "word " * 500})
    assert base < small < large
    assert large - small >= 300  # 450 more words are not free


def _block_estimate(value: dict[str, Any]) -> int:
    from pa.agents.tokens import estimate_messages_wire

    body = {"messages": [{"role": "user", "content": [value]}]}
    return estimate_messages_wire(body, calibration=Calibration()).total


def test_object_keys_inside_a_block_are_not_free() -> None:
    """Item 9 (amended again): a nested object with a long key and a tiny value costs the key."""
    block = {"type": "text", "text": "t"}
    base = _block_estimate(block)
    keyed = _block_estimate({**block, "meta": {"k" * 400: 1}})
    assert keyed - base >= 100  # 400 key characters are not free
    deep = _block_estimate({**block, "meta": [{"a": {"k" * 400: 1}}]})
    assert deep - base >= 100


def test_a_tool_result_with_nested_text_blocks_costs_the_same_text_in_a_text_block() -> None:
    """Item 9 (amended again): nested blocks are walked as blocks, with the per-block accounting."""
    text = "the same sentence about a date and a place " * 20
    nested = _block_estimate(
        {"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": text}]}
    )
    plain = _block_estimate({"type": "text", "text": text})
    overhead = _block_estimate({"type": "tool_result", "tool_use_id": "a", "content": ""})
    empty_text = _block_estimate({"type": "text", "text": ""})
    # Same text, same cost beyond what each wrapper costs on its own.
    assert abs((nested - overhead) - (plain - empty_text)) <= 8
    assert nested - overhead >= (plain - empty_text) - 8
