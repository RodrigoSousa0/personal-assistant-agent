"""D4.15: the closed list of chat tools is data the model cannot extend (AD-28)."""

from __future__ import annotations

import pytest

from pa.agents.chat_slots import (
    CHAT_SKILL_FAMILY,
    CHAT_TOOLS,
    MAX_PHRASE_CHARS,
    ToolCatalog,
    slot_fields,
    tool_for_skill,
)
from pa.agents.tool_slots import checked_phrase
from pa.core.models import CapabilityId


def test_the_list_holds_exactly_the_five_tools_and_each_is_keyed_by_its_skill_name() -> None:
    assert set(CHAT_TOOLS) == {
        "calendar-create-event",
        "calendar-move-event",
        "agenda-lookup",
        "task-list",
        "flight-search",
    }
    assert all(tool.skill == name for name, tool in CHAT_TOOLS.items())
    assert CHAT_SKILL_FAMILY == "chat-tools"


def test_only_the_two_calendar_writers_are_effects_and_each_names_its_capability() -> None:
    effects = {name: tool.capability for name, tool in CHAT_TOOLS.items() if tool.effect}
    assert effects == {
        "calendar-create-event": CapabilityId.CALENDAR_CREATE_EVENT,
        "calendar-move-event": CapabilityId.CALENDAR_MOVE_EVENT,
    }
    assert all(tool.capability is None for tool in CHAT_TOOLS.values() if not tool.effect)


@pytest.mark.parametrize("name", sorted(CHAT_TOOLS))
def test_every_tool_asks_the_model_for_short_text_slots_and_an_ambiguity_flag_only(
    name: str,
) -> None:
    tool = CHAT_TOOLS[name]
    assert "ambiguous" in slot_fields(tool)
    schema = tool.slots.model_json_schema()
    for field, spec in schema["properties"].items():
        if field == "ambiguous":
            assert spec["type"] == "boolean"
            continue
        parts = spec.get("anyOf", [spec])
        assert {part.get("type") for part in parts} <= {"string", "null"}, (name, field)
        limits = [part["maxLength"] for part in parts if "maxLength" in part]
        assert limits and max(limits) <= 120, (name, field)
    assert MAX_PHRASE_CHARS <= 120


@pytest.mark.parametrize("name", sorted(CHAT_TOOLS))
def test_no_slot_can_carry_a_resolved_value(name: str) -> None:
    forbidden = {"calendar_id", "connection_id", "event_id", "start", "end", "recipient", "url"}
    assert forbidden.isdisjoint(slot_fields(CHAT_TOOLS[name]))


def test_a_name_outside_the_list_is_no_tool() -> None:
    assert tool_for_skill("calendar-delete-event") is None
    assert tool_for_skill("") is None
    assert tool_for_skill("Calendar-Create-Event") is None


def test_the_catalog_offers_only_what_it_was_given_and_unknown_names_add_no_cues() -> None:
    catalog = ToolCatalog((("task-list", "List your open tasks"), ("not-a-tool", "x")))
    assert catalog.names == {"task-list", "not-a-tool"}
    assert catalog.lines == ("task-list: List your open tasks", "not-a-tool: x")
    assert catalog.cues == CHAT_TOOLS["task-list"].cues
    assert not ToolCatalog(())
    assert ToolCatalog(()).cues == frozenset()


# --- a slot phrase must be words of the owner's message (N5) --------------------------------------


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("d", "add dentist Friday at 3pm"),  # a one-letter fragment
        ("a", "add a meeting"),  # one letter, even though it is a whole word
        ("dent", "add dentist Friday at 3pm"),  # inside a word
        ("day at", "add dentist Friday at 3pm"),  # starts and ends inside words
        ("tist fri", "add dentist Friday at 3pm"),
        ("3p", "add dentist Friday at 3pm"),
        ("", "add dentist"),
        (None, "add dentist"),
    ],
)
def test_a_fragment_of_a_word_or_one_letter_is_not_a_phrase_of_the_message(
    value: str | None, message: str
) -> None:
    assert checked_phrase(value, message) is None


@pytest.mark.parametrize(
    ("value", "message", "expected"),
    [
        ("dentist", "add dentist Friday at 3pm", "dentist"),
        ("Friday at 3pm", "add dentist friday at 3pm", "Friday at 3pm"),
        ("amanhã às 15h", "marca dentista amanha as 15h", "amanhã às 15h"),
        ("lunch, with Ana", "put lunch with Ana tomorrow", "lunch, with Ana"),
        ("3pm", "move my 3pm to 4pm", "3pm"),
    ],
)
def test_whole_words_of_the_message_are_kept_even_with_other_case_accents_and_punctuation(
    value: str, message: str, expected: str
) -> None:
    assert checked_phrase(value, message) == expected
