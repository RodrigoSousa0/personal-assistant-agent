"""A scripted provider for the D1.7d role-parity tests: the real hosted model class, the real wire
guard, usage file and settings mapping, on one `httpx2.MockTransport` that plays replies in order
and records every request. Nothing here reaches a network.

A reply is a ready `httpx2.Response` (`text`, `tool_use`, `err`), or a function of the request so
far (the specialist's last answer cites ids it was only shown in a tool result), or an exception.
The last reply repeats. `Wire.modes()` reads what each request asked for, so a test can state the
output mode that went over the wire.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2

from pa.agents.hosted_llm import HostedAnthropicModel, build_hosted_model
from pa.agents.tokens import Calibration
from pa.core.clock import VirtualClock
from tests.unit.test_hosted_llm import T0, err, ok, settings_for

__all__ = [
    "HOST",
    "Wire",
    "err",
    "hosted",
    "ok",
    "reply_json",
    "reply_text",
    "reply_tool",
    "request_text",
    "user_text",
]

HOST = "api.anthropic.com"
Reply = httpx2.Response | BaseException | Callable[[httpx2.Request], httpx2.Response]


def reply_text(text: str, *, input_tokens: int = 200, output_tokens: int = 40) -> httpx2.Response:
    """A finished text answer; for a structured role the text is the JSON of the answer."""
    return ok(text, usage={"input_tokens": input_tokens, "output_tokens": output_tokens})


def reply_json(value: Any, **usage: int) -> httpx2.Response:
    return reply_text(json.dumps(value), **usage)


def reply_tool(
    name: str, arguments: dict[str, Any] | None = None, *, call_id: str = "toolu_01"
) -> httpx2.Response:
    block = {"type": "tool_use", "id": call_id, "name": name, "input": arguments or {}}
    return ok(
        content=[block],
        stop="tool_use",
        usage={"input_tokens": 200, "output_tokens": 30},
    )


def request_text(request: httpx2.Request) -> str:
    """Every string the request carries (system, messages, tool results), for a content check."""
    return request.content.decode("utf-8")


class Wire:
    """Replies in order (the last repeats); every request recorded as it reached the transport."""

    def __init__(self, *replies: Reply) -> None:
        self.replies: list[Reply] = list(replies) or [reply_text("ok")]
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return reply(request)
        return reply

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    def modes(self) -> list[str]:
        """One word per request: how its answer was asked for. `schema` is a request with
        `output_config.format`; `forced:<tool>` and `forced:any` force a tool call; `none` closes
        tool use; `auto` leaves it open. A schema request also names its tool choice."""
        out: list[str] = []
        for body in self.bodies():
            choice = (body.get("tool_choice") or {}).get("type")
            name = (body.get("tool_choice") or {}).get("name")
            label = {"tool": f"forced:{name}", "any": "forced:any", None: "auto"}.get(
                choice, choice or "auto"
            )
            out.append(f"schema+{label}" if "output_config" in body else f"text+{label}")
        return out


def hosted(
    tmp_path: Path,
    wire: Wire,
    *,
    clock: VirtualClock | None = None,
    key: str | None = "sk-ant-" + "sentinel" * 5,
    **changes: Any,
) -> HostedAnthropicModel:
    """The real hosted model on the scripted transport, with a calibration of its own."""
    return build_hosted_model(
        settings_for(tmp_path, **changes),
        key_source=lambda: key,
        transport=wire.transport,
        clock=clock or VirtualClock(T0),
        calibration=Calibration(),
    )


def user_text(request: httpx2.Request) -> str:
    """The text of the user turns of one request (the prompt a role built), blocks joined."""
    out: list[str] = []
    for message in json.loads(request.content)["messages"]:
        if message["role"] != "user":
            continue
        content = message["content"]
        if isinstance(content, str):
            out.append(content)
        else:
            out.extend(b["text"] for b in content if b.get("type") == "text")
    return "\n".join(out)
