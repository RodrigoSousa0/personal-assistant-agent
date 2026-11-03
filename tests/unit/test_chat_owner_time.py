"""D4.17e: the owner's own words set the time (`owner_time`, `parse_when(sent_at=...)`, a task's
due in words). Pure logic over the real D4.10 resolver; no model, no network, no store.

Every test here fails when the change it names is reverted. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import _due_at, _task_due, owner_time, parse_when
from pa.core.results import ErrorCategory, PaError

MON_2_NOV = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)  # 11:00 in Brussels (CET)
TUE_20_OCT = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)  # 12:00 in Brussels (CEST)


def deps_for(message: str, sent_at: datetime = MON_2_NOV) -> Any:
    """`owner_time` reads only the message and the turn state, so that is all the stand-in has."""
    return SimpleNamespace(message=message, state=TurnState("turn_1", "msg_1", sent_at))


def category_of(call: Any) -> ErrorCategory:
    with pytest.raises(PaError) as caught:
        call()
    return caught.value.category


# --- 1. owner_time -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    ["add dentist Friday 3pm", "dentista sexta às 15h"],
    ids=["english", "portuguese"],
)
def test_owner_time_resolves_one_certain_time_from_the_message_own_time(message: str) -> None:
    assert owner_time(deps_for(message)) == datetime(2026, 11, 6, 14, 0, tzinfo=UTC)


def test_owner_time_uses_the_offset_in_force_on_the_named_day_not_on_the_sent_day() -> None:
    """Sent in summer time (+02:00), naming Sunday 25 October after the clocks went back: the
    offset is +01:00, so 15:00 is 14:00 UTC. The day before the change is still +02:00."""
    assert owner_time(deps_for("dentist Sunday 3pm", TUE_20_OCT)) == datetime(
        2026, 10, 25, 14, 0, tzinfo=UTC
    )
    assert owner_time(deps_for("dentist Friday 3pm", TUE_20_OCT)) == datetime(
        2026, 10, 23, 13, 0, tzinfo=UTC
    )


def test_owner_time_is_none_for_two_times_and_for_no_time() -> None:
    assert owner_time(deps_for("dentist Friday 3pm and gym Saturday 10am")) is None
    assert owner_time(deps_for("add a dentist appointment")) is None


def test_owner_time_asks_when_the_owners_words_are_uncertain_and_never_guesses() -> None:
    """2am on 25 October is the hour that happens twice, so the resolver is unsure. Falling back
    to the model's own date arithmetic there was the wrong-Friday bug."""
    deps = deps_for("dentist 25 October 2am", TUE_20_OCT)
    assert category_of(lambda: owner_time(deps)) is ErrorCategory.AMBIGUOUS


def test_owner_time_is_spent_once_per_turn() -> None:
    deps = deps_for("add dentist Friday 3pm")
    assert owner_time(deps) is not None
    assert "start" in deps.state.owner_time_used
    assert owner_time(deps) is None


def test_the_owners_time_is_spent_once_for_an_event_and_once_for_a_task_due() -> None:
    """One single-time message may drive a calendar create and a task: the two are separate."""
    deps = deps_for("Friday 3pm dentist, and a to-do to bring the forms by then")
    assert owner_time(deps, "start") is not None
    assert owner_time(deps, "start") is None
    assert owner_time(deps, "due") == datetime(2026, 11, 6, 14, 0, tzinfo=UTC)
    assert owner_time(deps, "due") is None


# --- 1b. 24-hour times and lengths in the owner's message -------------------------------------


@pytest.mark.parametrize("message", ["dentist Friday 10:00", "dentist Friday at 10:00"])
def test_a_24_hour_time_in_the_owners_message_is_certain(message: str) -> None:
    assert owner_time(deps_for(message)) == datetime(2026, 11, 6, 9, 0, tzinfo=UTC)


def test_a_one_digit_colon_hour_with_no_marker_still_asks() -> None:
    assert category_of(lambda: owner_time(deps_for("dentist Friday 3:00"))) is (
        ErrorCategory.AMBIGUOUS
    )


@pytest.mark.parametrize(
    "message",
    [
        "add dentist Friday 3pm for 1 hour",
        "dentist Friday 3pm for 90 minutes",
        "dentista sexta às 15h por 2 horas",
    ],
)
def test_a_length_in_the_message_is_not_a_second_time(message: str) -> None:
    assert owner_time(deps_for(message)) == datetime(2026, 11, 6, 14, 0, tzinfo=UTC)


@pytest.mark.parametrize("message", ["dentist Friday 3pm room 5", "dentist Friday 3pm 2 people"])
def test_a_number_that_is_not_a_length_still_asks(message: str) -> None:
    """The resolver cannot say what the number means, so the tool asks the owner."""
    assert category_of(lambda: owner_time(deps_for(message))) is ErrorCategory.AMBIGUOUS


# --- 2. parse_when with sent_at ---------------------------------------------------------------


def test_a_value_in_the_owners_words_is_resolved_from_the_message_time() -> None:
    assert parse_when("Friday 15:00", sent_at=MON_2_NOV) == datetime(2026, 11, 6, 14, 0, tzinfo=UTC)


def test_a_24_hour_value_in_words_is_resolved_without_asking() -> None:
    assert parse_when("Saturday 10:00", sent_at=MON_2_NOV) == datetime(
        2026, 11, 7, 9, 0, tzinfo=UTC
    )
    assert category_of(lambda: parse_when("Saturday 3:00", sent_at=MON_2_NOV)) is (
        ErrorCategory.AMBIGUOUS
    )


def test_iso_is_read_as_iso_even_with_sent_at() -> None:
    assert parse_when("2026-11-07T15:00", sent_at=MON_2_NOV) == datetime(
        2026, 11, 7, 14, 0, tzinfo=UTC
    )


def test_an_uncertain_instant_is_ambiguous() -> None:
    assert (
        category_of(lambda: parse_when("25 October 2am", sent_at=TUE_20_OCT))
        is ErrorCategory.AMBIGUOUS
    )


def test_a_day_with_no_time_needs_a_time_of_day() -> None:
    with pytest.raises(PaError) as caught:
        parse_when("Friday", sent_at=MON_2_NOV)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "time of day" in caught.value.failure.message


def test_words_that_resolve_to_nothing_are_invalid_and_name_both_forms() -> None:
    with pytest.raises(PaError) as caught:
        parse_when("sometime soon", sent_at=MON_2_NOV)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "2026-11-07T15:00" in caught.value.failure.message


def test_without_sent_at_the_old_error_stays() -> None:
    with pytest.raises(PaError) as caught:
        parse_when("Friday 15:00")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert caught.value.failure.message == "the time must look like 2026-11-07T15:00"


# --- 4. a task's due --------------------------------------------------------------------------


def test_an_iso_date_due_is_a_date_only_day() -> None:
    window = _task_due("2026-11-13")
    assert window.end is None and window.end_day == date(2026, 11, 13)
    assert window.zone == "Europe/Brussels" and window.uncertain is False


def test_an_iso_date_time_due_is_that_instant() -> None:
    window = _task_due("2026-11-13T09:00")
    assert window.end == datetime(2026, 11, 13, 8, 0, tzinfo=UTC)
    assert window.zone == "Europe/Brussels" and window.uncertain is False


def test_a_due_in_words_is_validated_like_any_other() -> None:
    """A day with no time, and a value that is neither ISO nor a day and time, are refused."""
    assert category_of(lambda: _task_due("whenever", MON_2_NOV)) is ErrorCategory.INVALID_INPUT
    window = _task_due("Friday 15:00", MON_2_NOV)
    assert window.end == datetime(2026, 11, 6, 14, 0, tzinfo=UTC) and window.uncertain is False


@pytest.mark.parametrize("words", ["Friday", "tomorrow", "amanhã"])
def test_a_due_day_in_words_is_date_only_and_resolved_from_the_message_time(words: str) -> None:
    window = _task_due(words, MON_2_NOV)
    expected = date(2026, 11, 6) if words == "Friday" else date(2026, 11, 3)
    assert window.end is None and window.end_day == expected and window.uncertain is False


def test_the_owner_due_goes_through_the_same_range_check() -> None:
    assert _due_at(datetime(2026, 11, 6, 14, 0, tzinfo=UTC)).end == datetime(
        2026, 11, 6, 14, 0, tzinfo=UTC
    )
    assert (
        category_of(lambda: _due_at(datetime(2300, 1, 1, 12, 0, tzinfo=UTC)))
        is ErrorCategory.INVALID_INPUT
    )
