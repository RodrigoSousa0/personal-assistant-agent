"""Final-wire admission for the fixed local 8k text profile.

The complete SDK body is charged conservatively as UTF-8 bytes plus framing, rather than
estimating only selected message text. This deliberately overcounts ordinary text; it is
not a Qwen tokenizer. No request or source content is included in failures or telemetry.
"""

from __future__ import annotations

import ipaddress
import json
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx2

from pa.core.canonical import content_hash
from pa.core.models import RequestAccounting
from pa.core.results import ErrorCategory, PaError

# Public: callers that pre-check a request against this guard (D7b) use the same numbers.
INPUT_LIMIT = 6144
FRAMING_RESERVE = 256
_MODEL = "pa-qwen3.5-4b:8k"
_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})

RequestObserver = Callable[[RequestAccounting, dict[str, Any]], None]
_observer: ContextVar[RequestObserver | None] = ContextVar(
    "request_admission_observer", default=None
)


def _invalid() -> PaError:
    return PaError(ErrorCategory.INVALID_INPUT, "unsupported or invalid local model request")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _reject_constant(value: str) -> None:
    raise ValueError("non-finite JSON number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def _account(body: bytes) -> tuple[RequestAccounting, dict[str, Any]]:
    if not isinstance(body, bytes):
        raise _invalid()
    estimate = len(body) + FRAMING_RESERVE
    # A smaller requested output never borrows from the full output/safety reserves.
    if estimate > INPUT_LIMIT:
        raise PaError(
            ErrorCategory.BUDGET_EXHAUSTED, "complete local model request exceeds input cap"
        )
    try:
        text = body.decode("utf-8")
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (ValueError, UnicodeError, RecursionError):
        raise _invalid() from None
    if not isinstance(parsed, dict):
        raise _invalid()
    requested = parsed.get("max_tokens")
    if type(requested) is not int or not 1 <= requested <= 1024:
        raise _invalid()
    if (
        parsed.get("model") != _MODEL
        or parsed.get("stream") is not False
        or not isinstance(parsed.get("reasoning_effort"), str)
        or parsed["reasoning_effort"] not in _REASONING_EFFORTS
        or "max_completion_tokens" in parsed
        or not isinstance(parsed.get("messages"), list)
        or not parsed["messages"]
        or any(not isinstance(message, dict) for message in parsed["messages"])
    ):
        raise _invalid()
    return (
        RequestAccounting(
            request_hash=content_hash(text),
            input_bytes=len(body),
            estimated_input_tokens=estimate,
            requested_output_tokens=requested,
        ),
        parsed,
    )


def account_request(body: bytes) -> RequestAccounting:
    """Admit a complete serialized SDK JSON body and return content-free accounting."""
    return _account(body)[0]


@contextmanager
def observe_requests(callback: RequestObserver) -> Iterator[None]:
    """Bind a synchronous observer to this task; nested bindings restore their predecessor."""
    token = _observer.set(callback)
    try:
        yield
    finally:
        _observer.reset(token)


def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def request_hook(request: httpx2.Request) -> None:
    """Validate the actual SDK wire request before its HTTP transport can run."""
    if (
        request.method != "POST"
        or request.url.scheme not in {"http", "https"}
        or not _loopback(request.url.host)
        or request.url.path != "/v1/chat/completions"
        or request.url.query
        or request.url.userinfo
    ):
        raise _invalid()
    accounting, parsed = _account(await request.aread())
    callback = _observer.get()
    if callback is not None:
        callback(accounting, parsed)
