"""D11.9c seam b: the chat agent's activity callback carries a tool name and a result category,
never an argument, a result or a word of text.

The session turns the pair into a catalogued, code-written line. If the callback ever carried more,
a title, a quote or a recipient could reach the terminal beside model text, so this is a policy
test and not a feature test: it feeds secrets through the real tool guard and reads what comes out.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import anyio

from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import guarded
from pa.core.results import ErrorCategory, PaError

PLANTED = "PLANTED-quarterly-review-title-with-Mark"
NOW = datetime(2026, 10, 28, 13, 32, tzinfo=UTC)


def _state(callback: Any = None) -> TurnState:
    return TurnState(turn_id="t1", message_id="m1", sent_at=NOW, on_activity=callback)


def _run(state: TurnState, tool: str, body: Any, **kw: Any) -> str:
    ctx = cast(Any, SimpleNamespace(deps=SimpleNamespace(state=state)))

    async def go() -> str:
        return await guarded(ctx, tool, {"title": PLANTED, "recipient": PLANTED}, body, **kw)

    return anyio.run(go)


def test_the_callback_gets_the_tool_name_and_nothing_else_on_success() -> None:
    calls: list[tuple[object, ...]] = []
    state = _state(lambda *args: calls.append(args))

    async def body() -> str:
        return f"result text {PLANTED}"

    assert PLANTED in _run(state, "calendar_read", body)
    assert calls == [("calendar_read", None)]
    assert PLANTED not in repr(calls)


def test_the_callback_gets_the_error_category_not_the_error_message() -> None:
    calls: list[tuple[object, ...]] = []
    state = _state(lambda *args: calls.append(args))

    async def body() -> str:
        raise PaError(ErrorCategory.KNOWN_NOT_SENT, f"the calendar said {PLANTED}")

    _run(state, "calendar_create", body, effect=True)
    assert calls == [("calendar_create", ErrorCategory.KNOWN_NOT_SENT.value)]
    assert PLANTED not in repr(calls)


def test_a_blocked_tool_is_reported_as_blocked_only() -> None:
    calls: list[tuple[object, ...]] = []
    state = _state(lambda *args: calls.append(args))
    state.blocked.add("web_search")

    async def body() -> str:  # pragma: no cover - never reached: the tool is blocked
        return PLANTED

    _run(state, "web_search", body)
    assert calls == [("web_search", "blocked")]


def test_every_call_has_exactly_two_string_fields() -> None:
    seen: list[tuple[object, ...]] = []
    state = _state(lambda *args: seen.append(args))
    for tool in ("calendar_read", "task_create", "memory"):

        async def body() -> str:
            return PLANTED

        _run(state, tool, body)
    assert len(seen) == 3
    assert all(len(args) == 2 and isinstance(args[0], str) for args in seen)
    assert all(args[1] is None or isinstance(args[1], str) for args in seen)


def test_a_failing_callback_never_changes_the_turn() -> None:
    def broken(tool: str, category: str | None) -> None:
        raise RuntimeError(f"display fault {PLANTED}")

    state = _state(broken)

    async def body() -> str:
        return "the tool's own result"

    assert _run(state, "calendar_read", body) == "the tool's own result"
    assert state.tool_trace == [("calendar_read", None)]
    assert state.on_activity is None  # a faulty display is dropped, not retried


def test_without_a_callback_nothing_changes() -> None:
    state = _state(None)

    async def body() -> str:
        return "ok"

    assert _run(state, "calendar_read", body) == "ok"
    assert state.tool_trace == [("calendar_read", None)]
