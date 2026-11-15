"""Final-wire admission for the hosted model: one endpoint, one body shape, one input cap.

The guard runs as the request hook of the HTTP client that carries the API key, so it judges the
bytes that would actually leave the machine, not what the library meant to send. It allows
`POST https://api.anthropic.com/v1/messages` and nothing else, a closed list of header names and
body fields, no streaming, no provider-hosted tool and no thinking. The input cap is the local
one (`INPUT_LIMIT`), counted on the Messages body shape.

Nothing here reads or reports request content or the key: a refusal names a category and a fixed
phrase. The classes of failure mirror `request_guard`, so a caller handles both providers alike.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx2

from pa.agents.request_guard import (
    INPUT_LIMIT,
    MAX_WIRE_BYTES,
    emit_admission,
    strict_json_loads,
)
from pa.agents.tokens import Calibration, TokenEstimate, estimate_messages_wire, hosted_calibration
from pa.core.canonical import content_hash
from pa.core.models import RequestAccounting
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import HOSTED_MODEL_HOST

_PATHS = frozenset({b"/v1/messages", b"/v1/messages?beta=true"})
_HEADERS = frozenset(
    {
        "x-api-key",
        "anthropic-version",
        "content-type",
        "accept",
        "accept-encoding",
        "user-agent",
        "host",
        "connection",
        "content-length",
    }
)
_STAINLESS_PREFIX = "x-stainless-"
_TOP_LEVEL = frozenset(
    {
        "model",
        "max_tokens",
        "messages",
        "system",
        "tools",
        "tool_choice",
        "thinking",
        "output_config",
        "stream",
    }
)
# Block kinds and the keys each may carry. Closed on purpose: the estimate counts these fields,
# so a field it does not know could carry text it never counts.
_BLOCK_KEYS: dict[str, frozenset[str]] = {
    "text": frozenset({"type", "text"}),
    "tool_use": frozenset({"type", "id", "name", "input"}),
    "tool_result": frozenset({"type", "tool_use_id", "content", "is_error"}),
    "thinking": frozenset({"type", "thinking", "signature"}),
}
_TOOL_KEYS = frozenset({"name", "description", "input_schema", "type", "strict"})
_TOOL_CHOICES = frozenset({"auto", "any", "tool", "none"})
_TOOL_CHOICE_KEYS = frozenset({"type", "name", "disable_parallel_tool_use"})
_ROLES = frozenset({"user", "assistant"})
MAX_OUTPUT_TOKENS = 1024


def _invalid() -> PaError:
    return PaError(ErrorCategory.INVALID_INPUT, "unsupported or invalid hosted model request")


def _over_cap() -> PaError:
    return PaError(
        ErrorCategory.BUDGET_EXHAUSTED, "complete hosted model request exceeds input cap"
    )


@dataclass(frozen=True, slots=True)
class Admission:
    accounting: RequestAccounting
    parsed: dict[str, Any]
    estimate: TokenEstimate


def check_target(request: httpx2.Request) -> None:
    """Method, scheme, host, port, userinfo, raw path and query, and the header names."""
    url = request.url
    if (
        request.method != "POST"
        or url.scheme != "https"
        or url.host != HOSTED_MODEL_HOST
        or url.netloc != HOSTED_MODEL_HOST.encode("ascii")
        or url.port is not None
        or url.userinfo
        or url.fragment
        or url.raw_path not in _PATHS
    ):
        raise _invalid()
    for name in request.headers:
        lowered = name.lower()
        if lowered not in _HEADERS and not lowered.startswith(_STAINLESS_PREFIX):
            raise _invalid()
    host = request.headers.get("host")
    if host is not None and host != HOSTED_MODEL_HOST:
        raise _invalid()


def _is_str(value: object) -> bool:
    return isinstance(value, str)


def _check_blocks(content: object, *, allow_nested: bool) -> None:
    """A string, or a list of typed blocks whose keys are on the closed list for their kind."""
    if isinstance(content, str):
        return
    if not isinstance(content, list) or not content:
        raise _invalid()
    for block in content:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(block, dict):
            raise _invalid()
        kind = block.get("type")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(kind, str) or kind not in _BLOCK_KEYS:
            raise _invalid()
        if not set(block) <= _BLOCK_KEYS[kind]:  # pyright: ignore[reportUnknownArgumentType]
            raise _invalid()
        if kind == "text" and not _is_str(block.get("text")):  # pyright: ignore[reportUnknownMemberType]
            raise _invalid()
        if kind == "thinking" and not _is_str(block.get("thinking")):  # pyright: ignore[reportUnknownMemberType]
            raise _invalid()
        if kind == "tool_use" and not (
            _is_str(block.get("id"))  # pyright: ignore[reportUnknownMemberType]
            and _is_str(block.get("name"))  # pyright: ignore[reportUnknownMemberType]
            and isinstance(block.get("input"), dict)  # pyright: ignore[reportUnknownMemberType]
        ):
            raise _invalid()
        if kind == "tool_result":
            if not _is_str(block.get("tool_use_id")):  # pyright: ignore[reportUnknownMemberType]
                raise _invalid()
            nested = block.get("content", "")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if not allow_nested and not isinstance(nested, str):
                raise _invalid()
            if isinstance(nested, list):
                _check_blocks(nested, allow_nested=False)
            elif not isinstance(nested, str):
                raise _invalid()


def _check_body(parsed: dict[str, Any], model: str) -> int:
    """The closed field list and the value rules. Returns the requested output tokens."""
    if not set(parsed) <= _TOP_LEVEL:
        raise _invalid()
    requested = parsed.get("max_tokens")
    if type(requested) is not int or not 1 <= requested <= MAX_OUTPUT_TOKENS:
        raise _invalid()
    if parsed.get("model") != model:
        raise _invalid()
    if "stream" in parsed and parsed["stream"] is not False:
        raise _invalid()
    if "thinking" in parsed and parsed["thinking"] != {"type": "disabled"}:
        raise _invalid()
    output_config = parsed.get("output_config")
    if "output_config" in parsed and (
        not isinstance(output_config, dict) or set(output_config) != {"format"}  # pyright: ignore[reportUnknownArgumentType]
    ):
        raise _invalid()
    messages = parsed.get("messages")
    if not isinstance(messages, list) or not messages:
        raise _invalid()
    for message in messages:  # pyright: ignore[reportUnknownVariableType]
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}  # pyright: ignore[reportUnknownArgumentType]
            or message["role"] not in _ROLES
        ):
            raise _invalid()
        _check_blocks(message["content"], allow_nested=True)
    if "system" in parsed:
        system = parsed["system"]
        if isinstance(system, list) and any(
            not isinstance(block, dict) or block.get("type") != "text"  # pyright: ignore[reportUnknownMemberType]
            for block in system  # pyright: ignore[reportUnknownVariableType]
        ):
            raise _invalid()
        _check_blocks(system, allow_nested=False)
    if "tools" in parsed:
        tools = parsed["tools"]
        if not isinstance(tools, list):
            raise _invalid()
        for tool in tools:  # pyright: ignore[reportUnknownVariableType]
            if (
                not isinstance(tool, dict)
                or not set(tool) <= _TOOL_KEYS  # pyright: ignore[reportUnknownArgumentType]
                or not _is_str(tool.get("name"))  # pyright: ignore[reportUnknownMemberType]
                or not isinstance(tool.get("input_schema"), dict)  # pyright: ignore[reportUnknownMemberType]
                or tool.get("type", "custom") != "custom"  # pyright: ignore[reportUnknownMemberType]
            ):
                raise _invalid()
    if "tool_choice" in parsed:
        choice = parsed["tool_choice"]
        if (
            not isinstance(choice, dict)
            or not set(choice) <= _TOOL_CHOICE_KEYS  # pyright: ignore[reportUnknownArgumentType]
            or choice.get("type") not in _TOOL_CHOICES  # pyright: ignore[reportUnknownMemberType]
        ):
            raise _invalid()
    return requested


def admit_body(body: bytes, model: str, calibration: Calibration) -> Admission:
    """Parse strictly, apply the closed contract and the input cap, and return the accounting."""
    if not isinstance(body, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise _invalid()
    if len(body) > MAX_WIRE_BYTES:
        raise _over_cap()
    try:
        text = body.decode("utf-8")
        parsed = strict_json_loads(text)
    except (ValueError, UnicodeError, RecursionError):
        raise _invalid() from None
    if not isinstance(parsed, dict):
        raise _invalid()
    requested = _check_body(parsed, model)  # pyright: ignore[reportUnknownArgumentType]
    estimate = estimate_messages_wire(parsed, calibration=calibration)  # pyright: ignore[reportUnknownArgumentType]
    if estimate.total > INPUT_LIMIT:
        raise _over_cap()
    return Admission(
        RequestAccounting(
            request_hash=content_hash(text),
            input_bytes=len(body),
            estimated_input_tokens=estimate.total,
            requested_output_tokens=requested,
        ),
        parsed,  # pyright: ignore[reportUnknownArgumentType]
        estimate,
    )


async def admit_request(
    request: httpx2.Request, model: str, calibration: Calibration | None = None
) -> Admission:
    """Admit the wire request or raise a typed refusal. Nothing is sent by this function."""
    check_target(request)
    return admit_body(await request.aread(), model, calibration or hosted_calibration)


def guard_hook(
    model: str, calibration: Calibration | None = None
) -> Callable[[httpx2.Request], Awaitable[None]]:
    """A request hook that admits the request and tells the task's observers about it."""

    async def hook(request: httpx2.Request) -> None:
        admission = await admit_request(request, model, calibration)
        emit_admission(admission.accounting, admission.parsed, admission.estimate)

    return hook
