"""D5.8: the Tavily client over `httpx.MockTransport` (no socket, no live call).

What is proved: the request has the shape of the documented `POST /search` (one fixed host, bearer
key, `include_answer` false, basic depth, at most five results); the answer is read into typed
hits; and every failure (401, 429, 5xx, timeout, network, oversize body, malformed JSON) is its own
typed reason, is sent exactly once (no retry), and carries neither the key nor the query."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from pa.connectors.tavily import (
    ENDPOINT,
    HOST,
    MAX_RESPONSE_BYTES,
    MAX_RESULTS,
    TavilyClient,
    TavilyError,
    TavilyFailure,
)
from pa.core.results import ErrorCategory

pytestmark = pytest.mark.anyio

KEY = "tvly-synthetic-key-0123456789"
QUERY = "train Brussels Lisbon"
GOOD = {
    "query": QUERY,
    "results": [
        {
            "title": "Trains",
            "url": "https://rail.example.org/a",
            "content": "Snippet A",
            "score": 1,
        },
        {
            "title": "Fares",
            "url": "https://fares.example.net/b",
            "content": "Snippet B",
            "score": 0.5,
        },
    ],
    "response_time": 0.9,
}


class _Raw(httpx.AsyncByteStream):
    """A body still unread when the client gets it, like a socket (`httpx.Response(content=...)` is
    read at construction and cannot be streamed with a byte limit)."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self._data), 50_000):
            yield self._data[start : start + 50_000]


def reply(
    status: int = 200, content: bytes = b"{}", headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(status, headers=headers, stream=_Raw(content))


def answer(body: object) -> httpx.Response:
    return reply(200, json.dumps(body).encode(), {"content-type": "application/json"})


class Wire:
    """A fake Tavily: records every request, answers with `respond`."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)

    def client(self, key: str | None = KEY) -> TavilyClient:
        return TavilyClient(lambda: key, transport=self.transport)


def ok(body: object = GOOD) -> Wire:
    return Wire(lambda request: answer(body))


async def test_the_request_is_the_documented_post_to_the_one_fixed_host() -> None:
    wire = ok()
    await wire.client().search(QUERY)
    (request,) = wire.requests
    assert (request.method, str(request.url)) == ("POST", ENDPOINT)
    assert request.url.host == HOST == "api.tavily.com"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    assert body == {
        "query": QUERY,
        "search_depth": "basic",
        "max_results": 5,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
    }


async def test_include_answer_is_false_whatever_the_caller_asks() -> None:
    """The answer is written by a hosted model; the project allows none in an answer path."""
    wire = ok()
    await wire.client().search(QUERY, max_results=50)
    body = json.loads(wire.requests[0].content)
    assert body["include_answer"] is False and body["max_results"] == MAX_RESULTS


async def test_the_answer_is_read_into_typed_hits_and_extra_fields_are_ignored() -> None:
    hits = await ok({**GOOD, "answer": "A hosted model wrote this"}).client().search(QUERY)
    assert [(h.title, h.url, h.content) for h in hits] == [
        ("Trains", "https://rail.example.org/a", "Snippet A"),
        ("Fares", "https://fares.example.net/b", "Snippet B"),
    ]


async def test_an_empty_result_list_is_an_empty_tuple_not_an_error() -> None:
    assert await ok({"query": QUERY, "results": []}).client().search(QUERY) == ()


async def test_no_key_means_no_request() -> None:
    wire = ok()
    with pytest.raises(TavilyError) as caught:
        await wire.client(None).search(QUERY)
    assert caught.value.reason is TavilyFailure.NO_KEY and wire.requests == []


@pytest.mark.parametrize(
    ("status", "reason", "category"),
    [
        (401, TavilyFailure.UNAUTHORIZED, ErrorCategory.SOURCE_UNAVAILABLE),
        (403, TavilyFailure.UNAUTHORIZED, ErrorCategory.SOURCE_UNAVAILABLE),
        (429, TavilyFailure.RATE_LIMITED, ErrorCategory.RATE_LIMITED),
        (432, TavilyFailure.RATE_LIMITED, ErrorCategory.RATE_LIMITED),
        (433, TavilyFailure.RATE_LIMITED, ErrorCategory.RATE_LIMITED),
        (500, TavilyFailure.SERVER, ErrorCategory.SOURCE_UNAVAILABLE),
        (503, TavilyFailure.SERVER, ErrorCategory.SOURCE_UNAVAILABLE),
        (400, TavilyFailure.REJECTED, ErrorCategory.INVALID_INPUT),
    ],
)
async def test_each_status_is_its_own_typed_reason_and_is_sent_once(
    status: int, reason: TavilyFailure, category: ErrorCategory
) -> None:
    wire = Wire(lambda request: reply(status, f"echo {KEY} {QUERY}".encode()))
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert (caught.value.reason, caught.value.category) == (reason, category)
    assert len(wire.requests) == 1  # no retry, not even for 429 or 5xx
    text = str(caught.value) + repr(caught.value)
    assert KEY not in text and QUERY not in text  # nothing from the body or the request


async def test_a_timeout_is_typed_and_sent_once() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    wire = Wire(respond)
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.TIMEOUT and len(wire.requests) == 1


async def test_a_network_failure_is_typed_and_sent_once() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    wire = Wire(respond)
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.NETWORK and len(wire.requests) == 1


async def test_an_oversize_body_is_refused_by_declared_length_and_while_streaming() -> None:
    big = b"{" + b" " * (MAX_RESPONSE_BYTES + 10) + b"}"
    declared = Wire(lambda r: reply(200, big, {"content-length": "999999"}))
    with pytest.raises(TavilyError) as one:
        await declared.client().search(QUERY)
    assert one.value.reason is TavilyFailure.OVERSIZE

    undeclared = Wire(lambda r: reply(200, big))
    with pytest.raises(TavilyError) as two:
        await undeclared.client().search(QUERY)
    assert two.value.reason is TavilyFailure.OVERSIZE
    assert len(declared.requests) == len(undeclared.requests) == 1


@pytest.mark.parametrize(
    "content",
    [b"not json", b"\xff\xfe", b'{"results": 3}', b"[1, 2]", b'{"results": [1]}'],
    ids=["text", "bad-utf8", "results-not-list", "not-object", "hit-not-object"],
)
async def test_a_malformed_answer_is_typed_and_sent_once(content: bytes) -> None:
    wire = Wire(lambda request: reply(200, content))
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.MALFORMED and len(wire.requests) == 1


async def test_a_deeply_nested_body_under_the_cap_is_malformed_not_a_crash() -> None:
    nested = b"[" * 100_000 + b"]" * 100_000  # 200 KB, under the 256 KiB cap
    wire = Wire(lambda request: reply(200, nested))
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.MALFORMED and len(wire.requests) == 1


async def test_a_hit_without_a_text_url_is_malformed() -> None:
    bad = {"results": [{"title": "T", "url": None, "content": "C"}]}
    with pytest.raises(TavilyError) as caught:
        await ok(bad).client().search(QUERY)
    assert caught.value.reason is TavilyFailure.MALFORMED


async def test_a_content_coding_that_was_not_asked_for_is_refused() -> None:
    wire = Wire(lambda request: reply(200, b"{}", {"content-encoding": "gzip"}))
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.ENCODING


async def test_a_redirect_is_not_followed_and_sends_no_second_request() -> None:
    wire = Wire(lambda request: reply(302, b"", {"location": "https://other.test/x"}))
    with pytest.raises(TavilyError) as caught:
        await wire.client().search(QUERY)
    assert caught.value.reason is TavilyFailure.REJECTED and len(wire.requests) == 1


async def test_the_key_is_in_no_repr_no_log_and_no_result(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    wire = ok()
    client = wire.client()
    hits = await client.search(QUERY)
    assert KEY not in repr(client) and KEY not in repr(hits)
    assert KEY not in caplog.text and QUERY not in caplog.text


async def test_the_key_is_read_at_the_moment_of_the_call() -> None:
    """A key stored while the process runs counts at once; one removed stops the next call."""
    holder: list[str | None] = [None]
    wire = ok()
    client = TavilyClient(lambda: holder[0], transport=wire.transport)
    with pytest.raises(TavilyError):
        await client.search(QUERY)
    holder[0] = KEY
    assert await client.search(QUERY)
    assert len(wire.requests) == 1
