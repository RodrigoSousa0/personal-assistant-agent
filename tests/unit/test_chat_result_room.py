"""Audit 4 item 9: a tool result is clipped to the room still free for results this turn, not to a
flat 600 tokens each. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import MAX_RESULT_TOKENS, clip_shown, data_block, result_cap
from pa.agents.tokens import estimate_tokens


def big_rows() -> list[tuple[str, tuple[str, ...]]]:
    return [(f"row {i} " + "word " * 20, ()) for i in range(200)]


def test_two_large_results_in_one_turn_stay_within_the_room() -> None:
    state = TurnState("t", "m", datetime(2026, 11, 2, tzinfo=UTC))
    state.result_room = 900  # less than two flat clips
    deps: Any = SimpleNamespace(state=state)
    used = 0
    for _ in range(2):
        used += estimate_tokens(data_block(deps, "tasks", clip_shown(state, big_rows())))
    assert used <= state.result_room
    assert result_cap(state) < MAX_RESULT_TOKENS


def test_the_cap_is_the_smaller_of_600_and_the_free_room() -> None:
    state = TurnState("t", "m", datetime(2026, 11, 2, tzinfo=UTC))
    state.result_room = 5_000
    assert result_cap(state) == MAX_RESULT_TOKENS
    state.result_room = 300
    assert 0 < result_cap(state) < 300
    state.result_room = 100
    state.mcp_schema_tokens = 400
    assert result_cap(state) == 0
