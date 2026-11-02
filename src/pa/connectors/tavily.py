"""The Tavily search client: one fixed endpoint, one read-only call (D5.8, AD-30 6).

Request and response shape checked against the Tavily REST reference (docs.tavily.com, `POST
/search`, read through context7 on 2 Nov 2026; the page carries no version number):

* `POST https://api.tavily.com/search`, `Authorization: Bearer <key>`, JSON body;
* body fields used: `query`, `search_depth` ("basic"), `max_results`, `include_answer` (false:
  the answer is written by a hosted model, which the project does not allow in an answer path),
  `include_raw_content`, `include_images` (both false);
* response: `results` is a list of objects with `title`, `url`, `content` (the snippet) and
  `score`. Anything else in the body is ignored.
* statuses: 400 (bad request), 401 (bad key), 429 (rate limit), 432 and 433 (plan or pay-as-you-go
  limit), 5xx.

**One host.** `HOST` is a constant; no argument, setting or model text can change where the key
and the query go. Nothing is read from the environment (`trust_env=False`: a proxy variable
cannot reroute the call), redirects are not followed, and no cookie is kept.

**No retries.** There is no retry here, in httpx (the default transport has none) or in the caller:
a failure is returned once, with its own reason. A hidden retry of a paid call that the owner's key
pays for is the thing the budget rules forbid.

**The key** is read through `key()` at the moment of the call and goes only into the
`Authorization` header. It is not in `repr`, in an exception message, in a log line or in a result.
Failure messages are fixed text: they hold no query, no body and no header.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import anyio
import httpx

from pa.core.results import ErrorCategory, PaError

HOST = "api.tavily.com"
ENDPOINT = f"https://{HOST}/search"
TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 262_144
MAX_RESULTS = 5
MAX_RAW_RESULTS = 20  # what is read from the body; the caller keeps at most MAX_RESULTS
SEARCH_DEPTH = "basic"
USER_AGENT = "JohnAI-search/1.0 (personal assistant; read-only)"


class TavilyFailure(StrEnum):
    """Why a call produced no results. One reason per row of the failure table."""

    NO_KEY = "no_key"
    UNAUTHORIZED = "unauthorized"  # 401, 403
    RATE_LIMITED = "rate_limited"  # 429, 432, 433
    SERVER = "server"  # 5xx
    REJECTED = "rejected"  # 400 and any other status
    TIMEOUT = "timeout"
    NETWORK = "network"
    ENCODING = "encoding"
    OVERSIZE = "oversize"
    MALFORMED = "malformed"


_CATEGORY: dict[TavilyFailure, ErrorCategory] = {
    TavilyFailure.NO_KEY: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.UNAUTHORIZED: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.RATE_LIMITED: ErrorCategory.RATE_LIMITED,
    TavilyFailure.SERVER: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.REJECTED: ErrorCategory.INVALID_INPUT,
    TavilyFailure.TIMEOUT: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.NETWORK: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.ENCODING: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.OVERSIZE: ErrorCategory.SOURCE_UNAVAILABLE,
    TavilyFailure.MALFORMED: ErrorCategory.SOURCE_UNAVAILABLE,
}
_MESSAGE: dict[TavilyFailure, str] = {
    TavilyFailure.NO_KEY: "web search is not set up (no Tavily key)",
    TavilyFailure.UNAUTHORIZED: "Tavily did not accept the stored key",
    TavilyFailure.RATE_LIMITED: "Tavily is rate limiting this key or its plan is used up",
    TavilyFailure.SERVER: "Tavily had a server error",
    TavilyFailure.REJECTED: "Tavily refused the request",
    TavilyFailure.TIMEOUT: "Tavily did not answer in time",
    TavilyFailure.NETWORK: "Tavily could not be reached",
    TavilyFailure.ENCODING: "Tavily answered with a content coding that was not asked for",
    TavilyFailure.OVERSIZE: "Tavily's answer was larger than the limit",
    TavilyFailure.MALFORMED: "Tavily's answer was not the expected JSON",
}


class TavilyError(PaError):
    """A call that returned no results. The message is fixed text with no query or key."""

    def __init__(self, failure: TavilyFailure) -> None:
        super().__init__(_CATEGORY[failure], _MESSAGE[failure])
        self.reason = failure


@dataclass(frozen=True, slots=True)
class RawHit:
    """One result as Tavily wrote it. Every field is untrusted third-party text."""

    title: str
    url: str
    content: str


def _status_failure(status: int) -> TavilyFailure:
    if status in (401, 403):
        return TavilyFailure.UNAUTHORIZED
    if status in (429, 432, 433):
        return TavilyFailure.RATE_LIMITED
    if status >= 500:
        return TavilyFailure.SERVER
    return TavilyFailure.REJECTED


def _hits(body: object) -> tuple[RawHit, ...]:
    if not isinstance(body, dict):
        raise TavilyError(TavilyFailure.MALFORMED)
    results = body.get("results")
    if not isinstance(results, list):
        raise TavilyError(TavilyFailure.MALFORMED)
    found: list[RawHit] = []
    for item in results[:MAX_RAW_RESULTS]:
        if not isinstance(item, dict):
            raise TavilyError(TavilyFailure.MALFORMED)
        title, url, content = item.get("title"), item.get("url"), item.get("content")
        if not isinstance(url, str) or not isinstance(title, str) or not isinstance(content, str):
            raise TavilyError(TavilyFailure.MALFORMED)
        found.append(RawHit(title, url, content))
    return tuple(found)


class TavilyClient:
    """`key` returns the stored API key or None. `transport` is for tests only."""

    def __init__(
        self,
        key: Callable[[], str | None],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        self._key = key
        self._transport = transport
        self._timeout_s = timeout_s

    def __repr__(self) -> str:
        return f"TavilyClient(host={HOST!r})"

    async def search(self, query: str, *, max_results: int = MAX_RESULTS) -> tuple[RawHit, ...]:
        """Results for `query`, or `TavilyError`. At most one request, never retried."""
        key = self._key()
        if not key:
            raise TavilyError(TavilyFailure.NO_KEY)
        payload = {
            "query": query,
            "search_depth": SEARCH_DEPTH,
            "max_results": max(1, min(max_results, MAX_RESULTS)),
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        try:
            with anyio.fail_after(self._timeout_s):
                async with httpx.AsyncClient(
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=self._timeout_s,
                ) as client:
                    request = client.build_request(
                        "POST",
                        ENDPOINT,
                        content=json.dumps(payload).encode(),
                        headers={
                            "Authorization": f"Bearer {key}",
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                            "User-Agent": USER_AGENT,
                        },
                    )
                    response = await client.send(request, stream=True)
                    try:
                        raw = await self._read(response)
                    finally:
                        await response.aclose()
        except TimeoutError:
            raise TavilyError(TavilyFailure.TIMEOUT) from None
        except httpx.TimeoutException:
            raise TavilyError(TavilyFailure.TIMEOUT) from None
        except httpx.HTTPError:
            raise TavilyError(TavilyFailure.NETWORK) from None
        return raw

    async def _read(self, response: httpx.Response) -> tuple[RawHit, ...]:
        if response.status_code != 200:
            raise TavilyError(_status_failure(response.status_code))
        coding = response.headers.get("content-encoding", "identity").strip().lower()
        if coding not in ("", "identity"):
            raise TavilyError(TavilyFailure.ENCODING)
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
            raise TavilyError(TavilyFailure.OVERSIZE)
        body = bytearray()
        async for chunk in response.aiter_raw():
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise TavilyError(TavilyFailure.OVERSIZE)
        try:
            decoded = json.loads(bytes(body))
        except (ValueError, RecursionError):  # bad UTF-8 or JSON, or nesting past the stack
            raise TavilyError(TavilyFailure.MALFORMED) from None
        return _hits(decoded)


__all__ = [
    "ENDPOINT",
    "HOST",
    "MAX_RESULTS",
    "RawHit",
    "TavilyClient",
    "TavilyError",
    "TavilyFailure",
]
