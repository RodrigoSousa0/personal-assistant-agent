"""Final-wire admission for the fixed local 8k text profile.

The complete SDK body is parsed and its message contents, tool definitions and output schema are
counted in tokens by the shared estimator (`pa.agents.tokens`), on the decoded text and not on the
escaped JSON bytes, plus the template overhead. The estimator is conservative per script and is
calibrated against the provider's own count after each call; it is still not a Qwen tokenizer.
No request or source content is included in failures or telemetry.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx2

from pa.agents.tokens import TokenEstimate, calibration, estimate_wire
from pa.core.canonical import content_hash
from pa.core.models import RequestAccounting
from pa.core.results import ErrorCategory, PaError

logger = logging.getLogger("pa.tokens")

# Public: callers that pre-check a request against this guard (D7b) use the same numbers.
INPUT_LIMIT = 6144
# The byte allowance of the older estimate. The guard no longer uses it; the specialist's
# procedure pre-check (`agents/runtime.py`) and its tests still count bytes with it, because that
# pre-check is on the evaluation path and its selection is frozen (AD-30 section 8).
FRAMING_RESERVE = 256
# No legitimate request is this large: even one token per byte would be 170 times the cap.
# Refusing before the parse keeps a hostile body from costing a JSON decode.
MAX_WIRE_BYTES = 1_048_576
_MODEL = "pa-qwen3.5-4b:8k"
_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})

# The post-call tripwire (below) judges what the provider evaluated against what the guard
# admitted. `CONTEXT_WINDOW` is the Modelfile's `num_ctx` for the fixed 8k profile.
CONTEXT_WINDOW = 8192
# Measured (docs/probes/results.md): above the window Ollama answers HTTP 200 having evaluated only
# `num_ctx / 2 + 2` tokens, the start of the prompt gone. Real usage near this count is the
# signature of that cut, whatever the admitted estimate was: an estimate far below 4,098 means it
# was far too low, which is the worse case, not an excuse.
SILENT_CUT_PROMPT_TOKENS = CONTEXT_WINDOW // 2 + 2
_SILENT_CUT_TOLERANCE = 8

RequestObserver = Callable[[RequestAccounting, dict[str, Any]], None]
_observer: ContextVar[RequestObserver | None] = ContextVar(
    "request_admission_observer", default=None
)
# A sink for the estimates of requests admitted in this task. Separate from the observer
# because observers replace one another, while the tripwire must see every request.
_estimates: ContextVar[list[TokenEstimate] | None] = ContextVar(
    "request_estimate_sink", default=None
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


def strict_json_loads(text: str) -> Any:
    """Parse JSON that must be unambiguous: no duplicate keys, no NaN or infinity. Raises
    `ValueError` (`RecursionError` is left to the caller). Shared with the hosted guard so both
    providers read a body the same way."""
    return json.loads(
        text,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
    )


def emit_admission(
    accounting: RequestAccounting, parsed: dict[str, Any], estimate: TokenEstimate
) -> None:
    """Hand an admitted request to the observer and the estimate sink bound in this task."""
    callback = _observer.get()
    if callback is not None:
        callback(accounting, parsed)
    sink = _estimates.get()
    if sink is not None:
        sink.append(estimate)


def _account(body: bytes) -> tuple[RequestAccounting, dict[str, Any], TokenEstimate]:
    if not isinstance(body, bytes):
        raise _invalid()
    if len(body) > MAX_WIRE_BYTES:
        raise PaError(
            ErrorCategory.BUDGET_EXHAUSTED, "complete local model request exceeds input cap"
        )
    try:
        text = body.decode("utf-8")
        parsed = strict_json_loads(text)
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
    estimate = estimate_wire(parsed)
    # A smaller requested output never borrows from the full output/safety reserves. The window
    # rule is checked on its own as well: the cap and the 1,024-token output ceiling imply it
    # today, but a loosened cap must not silently allow prompt plus output above `num_ctx`.
    if estimate.total > INPUT_LIMIT or estimate.total + requested > CONTEXT_WINDOW:
        raise PaError(
            ErrorCategory.BUDGET_EXHAUSTED, "complete local model request exceeds input cap"
        )
    return (
        RequestAccounting(
            request_hash=content_hash(text),
            input_bytes=len(body),
            estimated_input_tokens=estimate.total,
            requested_output_tokens=requested,
        ),
        parsed,
        estimate,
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


@contextmanager
def track_estimates() -> Iterator[list[TokenEstimate]]:
    """Collect the admitted input estimate of each wire request made while the block runs."""
    sink: list[TokenEstimate] = []
    token = _estimates.set(sink)
    try:
        yield sink
    finally:
        _estimates.reset(token)


_usage_unverified = 0
_over_budget = 0
_suspected_cuts = 0


def usage_unverified_count() -> int:
    """Replies accepted since start whose prompt usage was missing or zero: a content-free health
    counter (`usage_unverified`)."""
    return _usage_unverified


def over_budget_count() -> int:
    """Replies since start whose provider-reported prompt exceeded the input cap or, with the
    output, the window. Each was refused; the counter is the health flag that says it happened."""
    return _over_budget


def usage_health() -> dict[str, Any]:
    """Counts and factors only, for the health view: nothing here can carry text."""
    return {
        "over_budget": _over_budget,
        "suspected_cuts": _suspected_cuts,
        "usage_unverified": _usage_unverified,
        "underestimates": calibration.underestimates,
        "max_ratio": round(calibration.max_ratio, 3),
        "factors": calibration.snapshot(),
    }


def check_response_usage(
    estimated_input_tokens: int | TokenEstimate | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    """Refuse a model result whose provider-reported usage shows a breached context (D4.14a).

    Admission counts before the call and stays the final authority. The estimate is conservative
    per script but not a tokenizer, so this is where it is checked: the reported prompt tokens are
    compared with the estimate (`Calibration.observe` raises a per-script factor when the estimate
    was low, before anything is refused, because an over-budget reply is when it matters most),
    and must be within the input cap, within the window together with the output, and not at the
    silent-cut count (a prompt above the window is answered after evaluating only its last
    `num_ctx / 2 + 2` = 4,098 tokens, and a smaller `num_ctx` cuts to its own half). That count is
    refused *whatever the estimate was*: a request estimated at 2,000 tokens that was evaluated
    at 4,098 was cut, which means the estimate was far too low, and its reply was written without
    the start of the prompt. A refused result is never used: the caller gets a typed failure and
    no content, and `over_budget_count` or `usage_health()["suspected_cuts"]` records it. A
    genuine prompt of about 4,098 tokens is refused as well, which costs a retry, never a wrong
    answer.

    A missing or zero prompt count is *unverified*, not refused, and counted
    (`usage_unverified_count`). Ollama 0.40 reports the full prompt count on a cache hit, with the
    reused part in `prompt_tokens_details.cached_tokens` (probed 1 Dec 2026: 4,911 both times,
    4,907 cached), so a cache hit cannot land in the cut band.
    """
    global _usage_unverified, _over_budget, _suspected_cuts
    prompt = input_tokens or 0
    if prompt <= 0:
        _usage_unverified += 1
    cut = abs(prompt - SILENT_CUT_PROMPT_TOKENS) <= _SILENT_CUT_TOLERANCE
    if isinstance(estimated_input_tokens, TokenEstimate):
        if cut:
            # Ollama evaluated only the tail of a prompt above the window, so the request cost
            # more than the window whatever we estimated: a calibration event, whose lower bound
            # is the first count past the window.
            calibration.observe(estimated_input_tokens, CONTEXT_WINDOW + 1, lower_bound=True)
        elif prompt > 0:
            calibration.observe(estimated_input_tokens, prompt)
    if cut:
        _suspected_cuts += 1
        calibration.suspected_cuts += 1
        logger.warning("model reply shows a silently cut prompt: reported=%d", prompt)
        raise PaError(ErrorCategory.VERIFIER_FAILED, "model reply shows a silently cut prompt")
    if prompt > INPUT_LIMIT:
        _over_budget += 1
        logger.warning("model prompt over the input cap: actual=%d cap=%d", prompt, INPUT_LIMIT)
        raise PaError(ErrorCategory.VERIFIER_FAILED, "model evaluated more than the input cap")
    if prompt + max(output_tokens or 0, 0) > CONTEXT_WINDOW:
        _over_budget += 1
        logger.warning("model prompt and output over the window: actual=%d", prompt)
        raise PaError(ErrorCategory.VERIFIER_FAILED, "model prompt and output exceed the window")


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
    accounting, parsed, estimate = _account(await request.aread())
    emit_admission(accounting, parsed, estimate)
