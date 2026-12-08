"""A chat reply never shows the owner a tool-call alias (`T1`): code writes the task's handle
(`#859af5`) for each task alias this turn issued. Synthetic IDs only."""

from __future__ import annotations

from datetime import UTC, datetime

from pa.agents.chat_state import TurnState

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def _state() -> TurnState:
    state = TurnState("turn_x", "msg_x", NOW)
    state.alias_for("obligation:obl_859af5aa000000000000000000000000", "Book the flight")
    state.alias_for("obligation:obl_12ab34cd000000000000000000000000", "Pay the rent")
    state.alias_for("event:evt_1", "Dentist")
    return state


def test_an_issued_task_alias_becomes_the_task_handle() -> None:
    text = _state().with_task_handles("Done: T1 is due Friday, and T2 too.")
    assert text == "Done: #859af5 is due Friday, and #12ab34 too."


def test_other_words_event_aliases_and_unissued_aliases_are_left_alone() -> None:
    text = "T10 and T3 are not issued; E1 is an event; aT1, T1x and #T1 are other words."
    assert _state().with_task_handles(text) == text


def test_a_turn_without_task_aliases_returns_the_text_unchanged() -> None:
    state = TurnState("turn_x", "msg_x", NOW)
    assert state.with_task_handles("T1 stays") == "T1 stays"
