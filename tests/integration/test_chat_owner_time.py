"""D4.17e: what the real-model tuning changed in the chat tools, driven through the chat agent.

The model is a scripted `FunctionModel`; the store, the gateway and the fake calendar are the real
ones. Every test fails when the change it names is reverted. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.db.obligations import ObligationRepository
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx

pytestmark = pytest.mark.anyio

MON_2_NOV = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)  # 11:00 in Brussels (CET)
TUE_20_OCT = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)  # 12:00 in Brussels (CEST)
MON_26_OCT = datetime(2026, 10, 26, 10, 0, tzinfo=UTC)  # 11:00 in Brussels (CET)
DASH = chr(0x2013)  # the dash between the start and the end of an event line
BLOCKED = "error: blocked - not again this turn; tell the owner what happened and ask"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def alias_of(shown: str, needle: str) -> str:
    for line in shown.splitlines():
        head = line.split(" ", 1)[0]
        if needle in line and len(head) >= 2 and head[0] in "ETN" and head[1:].isdigit():
            return head
    raise AssertionError(f"no aliased line holds {needle!r}")


def create(title: str, start: str, **more: Any) -> Call:
    return Call("calendar_create", {"title": title, "start": start, **more})


def last_line(text: str) -> str:
    return text.splitlines()[-1]


def no_calendar_write(rig: ChatRig) -> bool:
    calendar = rig.world.calendar
    return calendar.creates == 0 and calendar.moves == 0 and calendar.deletes == 0


def dentist(rig: ChatRig, day: str = "2026-10-30") -> None:
    rig.event("evt_dentist", "Dentist", f"{day}T15:00:00+01:00", f"{day}T16:00:00+01:00")


def move_dentist(start: str) -> Any:
    return lambda shown: Call(
        "calendar_move", {"event": alias_of(shown, "Dentist"), "start": start}
    )


# --- 1. owner_time in calendar_create ----------------------------------------------------------


async def test_the_owners_one_time_is_the_start_even_when_the_model_passes_another(
    rig: ChatRig,
) -> None:
    """The model took the second Friday of the date table (13 Nov); the owner said Friday."""
    script = Script([create("Dentist", "2026-11-13T15:00"), "ok"])
    result = await rig.turn(script, "add dentist Friday 3pm", sent_at=MON_2_NOV)
    assert last_line(result.text) == (f"\u2705 Added: Dentist · 2026-11-06 15:00{DASH}16:00")
    assert rig.world.calendar.creates == 1


async def test_a_portuguese_message_sets_the_start_too(rig: ChatRig) -> None:
    script = Script([create("Dentista", "2026-11-13T15:00"), "ok"])
    result = await rig.turn(script, "dentista sexta às 15h", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith("\u2705 Added: Dentista · 2026-11-06 15:00")


async def test_a_message_with_two_times_leaves_the_models_start(rig: ChatRig) -> None:
    script = Script([create("Dentist", "2026-11-07T09:30"), "ok"])
    message = "dentist Friday 3pm and gym Saturday 10am"
    result = await rig.turn(script, message, sent_at=MON_2_NOV)
    assert last_line(result.text).startswith("\u2705 Added: Dentist · 2026-11-07 09:30")


async def test_a_message_with_no_time_uses_the_models_start(rig: ChatRig) -> None:
    script = Script([create("Dentist", "2026-11-09T08:15"), "ok"])
    result = await rig.turn(script, "add a dentist appointment", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith("\u2705 Added: Dentist · 2026-11-09 08:15")


async def test_a_time_after_the_clocks_go_back_gets_the_winter_offset(rig: ChatRig) -> None:
    """Sent on 20 October (+02:00), naming Sunday 25 October (+01:00): 15:00 local, 14:00 UTC."""
    script = Script([create("Dentist", "2026-11-01T15:00"), "ok"])
    result = await rig.turn(script, "dentist Sunday 3pm", sent_at=TUE_20_OCT)
    assert last_line(result.text).startswith("\u2705 Added: Dentist · 2026-10-25 15:00")
    stored = rig.rows("SELECT payload_json FROM actions")
    assert "2026-10-25T14:00:00.000000Z" in str(stored[0]["payload_json"])


async def test_an_unclear_message_makes_the_tool_ask_and_sends_nothing(rig: ChatRig) -> None:
    """The hour that happens twice: the resolver is unsure, so the model's own arithmetic is not
    used in its place. The tool answers `ambiguous` and the calendar is never called."""
    script = Script([create("Dentist", "2026-10-25T03:00"), "ok"])
    result = await rig.turn(script, "dentist on 25 October at 2am", sent_at=TUE_20_OCT)
    assert "error: ambiguous" in script.shown[1]
    assert no_calendar_write(rig) and rig.rows("SELECT * FROM actions") == []
    assert last_line(result.text) == "\u274c Not done: more than one thing matches"


async def test_only_the_first_create_of_a_turn_uses_the_owners_time(rig: ChatRig) -> None:
    """One message with one time asks for two events: the second keeps the model's own start."""
    script = Script(
        [create("Dentist", "2026-11-13T15:00"), create("Gym", "2026-11-07T10:00"), "ok"]
    )
    result = await rig.turn(script, "add dentist Friday 3pm and a gym session", sent_at=MON_2_NOV)
    assert "\u2705 Added: Dentist · 2026-11-06 15:00" in result.text
    assert "\u2705 Added: Gym · 2026-11-07 10:00" in result.text
    assert rig.world.calendar.creates == 2


async def test_a_failed_first_create_leaves_the_owners_time_for_the_retry(rig: ChatRig) -> None:
    """A bad end is refused before anything is sent; the retry still gets the owner's start."""
    script = Script(
        [
            create("Dentist", "2026-11-13T15:00", end="2026-11-13T14:00"),
            create("Dentist", "2026-11-13T15:00"),
            "ok",
        ]
    )
    result = await rig.turn(script, "add dentist Friday 3pm", sent_at=MON_2_NOV)
    assert "error: invalid_input" in script.shown[1]
    assert "\u2705 Added: Dentist · 2026-11-06 15:00" in result.text
    assert "Not done" not in result.text  # only the final outcome is on the record


async def test_a_24_hour_time_in_the_owners_message_creates_without_asking(rig: ChatRig) -> None:
    script = Script([create("Dentist", "2026-11-13T15:00"), "ok"])
    result = await rig.turn(script, "dentist Friday 10:00", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith("\u2705 Added: Dentist · 2026-11-06 10:00")
    assert "2026-11-06T09:00:00.000000Z" in str(rig.rows("SELECT payload_json FROM actions")[0][0])


async def test_a_length_in_the_message_does_not_make_the_create_ask(rig: ChatRig) -> None:
    script = Script([create("Dentist", "2026-11-13T15:00"), "ok"])
    result = await rig.turn(script, "add dentist Friday 3pm for 1 hour", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith("\u2705 Added: Dentist · 2026-11-06 15:00")


async def test_a_model_end_keeps_its_length_when_the_owners_start_replaces_the_start(
    rig: ChatRig,
) -> None:
    """The model wrote Friday-week-2 15:00 to 16:00; the owner said Friday: this Friday 15:00 to
    16:00, not a 169-hour event."""
    script = Script([create("Dentist", "2026-11-13T15:00", end="2026-11-13T16:00"), "ok"])
    result = await rig.turn(script, "add dentist Friday 3pm", sent_at=MON_2_NOV)
    assert last_line(result.text) == (f"\u2705 Added: Dentist · 2026-11-06 15:00{DASH}16:00")


async def test_a_model_end_with_an_unreadable_start_is_kept_if_it_fits_the_new_start(
    rig: ChatRig,
) -> None:
    script = Script([create("Dentist", "sometime", end="2026-11-06T17:30"), "ok"])
    result = await rig.turn(script, "add dentist Friday 3pm", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith(f"\u2705 Added: Dentist · 2026-11-06 15:00{DASH}17:30")


async def test_a_model_end_that_does_not_fit_the_owners_start_gives_the_default_length(
    rig: ChatRig,
) -> None:
    script = Script([create("Dentist", "sometime", end="2026-11-13T16:00"), "ok"])
    result = await rig.turn(script, "add dentist Friday 3pm", sent_at=MON_2_NOV)
    assert last_line(result.text).startswith(f"\u2705 Added: Dentist · 2026-11-06 15:00{DASH}16:00")


async def test_one_single_time_message_can_date_an_event_and_a_task(rig: ChatRig) -> None:
    script = Script(
        [
            create("Dentist", "2026-11-13T15:00"),
            Call("task_create", {"title": "Bring the forms", "due": "then"}),
            "ok",
        ]
    )
    message = "Friday 3pm dentist, and add a to-do to bring the forms by then"
    result = await rig.turn(script, message, sent_at=MON_2_NOV)
    assert "\u2705 Added: Dentist · 2026-11-06 15:00" in result.text
    assert "Task added: Bring the forms · due 2026-11-06 15:00" in result.text


# --- 2. calendar_move reads words ---------------------------------------------------------------


async def test_calendar_move_resolves_the_owners_words(rig: ChatRig) -> None:
    dentist(rig)
    script = Script([move_dentist("Saturday 10am"), "ok"])
    result = await rig.turn(script, "move the dentist to Saturday 10am", sent_at=MON_26_OCT)
    assert last_line(result.text).startswith("\u2705 Moved: Dentist · 2026-10-31 10:00")
    assert rig.world.calendar.moves == 1


async def test_calendar_move_takes_a_24_hour_time_without_asking(rig: ChatRig) -> None:
    dentist(rig)
    script = Script([move_dentist("Saturday 10:00"), "ok"])
    result = await rig.turn(script, "move the dentist to Saturday 10:00", sent_at=MON_26_OCT)
    assert last_line(result.text).startswith("\u2705 Moved: Dentist · 2026-10-31 10:00")


async def test_calendar_move_asks_when_the_words_are_unclear_or_have_no_time(rig: ChatRig) -> None:
    dentist(rig, "2026-10-22")  # in the agenda of the day the message was sent
    script = Script([move_dentist("25 October 2am"), move_dentist("Saturday"), "ok"])
    await rig.turn(script, "move the dentist", sent_at=TUE_20_OCT)
    assert "error: ambiguous" in script.shown[1]
    assert "error: invalid_input - the start needs a time of day" in script.shown[2]
    assert rig.world.calendar.moves == 0


# --- 3. known_not_sent blocks the calendar writes ----------------------------------------------


async def test_after_a_refused_write_every_calendar_write_is_blocked_and_a_read_is_not(
    rig: ChatRig,
) -> None:
    dentist(rig)
    rig.world.calendar.refuse_next()
    script = Script(
        [
            create("Lunch", "2026-11-04T13:00"),
            create("Lunch", "2026-11-04T13:00"),
            move_dentist("2026-10-31T10:00"),
            lambda shown: Call("calendar_delete", {"event": alias_of(shown, "Dentist")}),
            Call("calendar_read", {"day": "2026-10-30"}),
            "I could not add it.",
        ]
    )
    result = await rig.turn(script, "add lunch on 4 November at 1pm")
    assert "error: known_not_sent" in script.shown[1]
    for seen in script.shown[2:5]:
        assert seen.endswith(BLOCKED)
    assert "error" not in script.shown[5].rsplit("\n", 1)[-1] and "Dentist" in script.shown[5]
    assert no_calendar_write(rig) and rig.world.calendar.event_count == 2
    assert len(rig.rows("SELECT * FROM actions")) == 1  # the refused one; no second attempt
    assert last_line(result.text) == "\u274c Not done: not sent — nothing changed"
    assert result.state is not None
    assert {"calendar_create", "calendar_move", "calendar_delete"} <= result.state.blocked
    assert "calendar_read" not in result.state.blocked


async def test_another_failure_does_not_block_the_next_write(rig: ChatRig) -> None:
    """The block is for a write the calendar refused, not for any error: a time in the past is
    refused by code before anything is sent, and the corrected create goes through."""
    script = Script(
        [create("Lunch", "2020-01-01T13:00"), create("Lunch", "2026-11-04T13:00"), "ok"]
    )
    result = await rig.turn(script, "add lunch")
    assert "error: invalid_input" in script.shown[1]
    assert "\u2705 Added: Lunch" in result.text and rig.world.calendar.creates == 1


async def test_an_unknown_outcome_still_blocks_even_the_read(rig: ChatRig) -> None:
    rig.world.calendar.timeout_next()
    script = Script(
        [create("Lunch", "2026-11-04T13:00"), Call("calendar_read", {"day": "2026-11-04"}), "ok"]
    )
    result = await rig.turn(script, "add lunch")
    assert script.shown[2].endswith(BLOCKED)
    assert result.state is not None and "calendar_read" in result.state.blocked


# --- 4. task_create due -------------------------------------------------------------------------


def stored_due(rig: ChatRig) -> list[tuple[str | None, str | None, bool]]:
    found = ObligationRepository(rig.world.store.db).list_obligations(owner_ctx())
    return sorted(
        (
            o.due.end.isoformat()
            if o.due.end
            else (o.due.end_day.isoformat() if o.due.end_day else None),
            o.due.zone,
            o.due.uncertain,
        )
        for o in found
        if o.title in {"Pay the invoice", "A", "B", "Pay", "Pay rent"}
    )


async def test_a_due_in_words_takes_the_owners_time(rig: ChatRig) -> None:
    script = Script([Call("task_create", {"title": "Pay the invoice", "due": "next friday"}), "ok"])
    result = await rig.turn(script, "remind me to pay the invoice Friday 3pm", sent_at=MON_2_NOV)
    assert "Task added: Pay the invoice · due 2026-11-06 15:00" in result.text
    assert stored_due(rig) == [("2026-11-06T14:00:00+00:00", "Europe/Brussels", False)]


async def test_an_iso_due_is_unchanged_by_the_owners_words(rig: ChatRig) -> None:
    date_only = Script([Call("task_create", {"title": "A", "due": "2026-11-13"}), "ok"])
    await rig.turn(date_only, "pay A Friday 3pm", sent_at=MON_2_NOV, message_id="m1")
    timed = Script([Call("task_create", {"title": "B", "due": "2026-11-13T09:00"}), "ok"])
    await rig.turn(timed, "pay B Friday 3pm", sent_at=MON_2_NOV, message_id="m2")
    assert stored_due(rig) == [
        ("2026-11-13", "Europe/Brussels", False),
        ("2026-11-13T08:00:00+00:00", "Europe/Brussels", False),
    ]


async def test_a_task_due_friday_is_date_only_and_shows_no_clock_time(rig: ChatRig) -> None:
    script = Script([Call("task_create", {"title": "Pay rent", "due": "Friday"}), "ok"])
    result = await rig.turn(script, "I must pay rent Friday", sent_at=MON_2_NOV, message_id="m1")
    assert "Task added: Pay rent · due 2026-11-06" in result.text
    assert "2026-11-06 " not in last_line(result.text)
    assert stored_due(rig) == [("2026-11-06", "Europe/Brussels", False)]


async def test_a_due_in_words_with_an_unclear_owner_message_asks(rig: ChatRig) -> None:
    script = Script([Call("task_create", {"title": "Pay", "due": "25 October 3am"}), "ok"])
    result = await rig.turn(script, "pay it on 25 October at 2am", sent_at=TUE_20_OCT)
    assert "error: ambiguous" in script.shown[1]
    assert (
        stored_due(rig) == []
        and last_line(result.text) == "\u274c Not done: more than one thing matches"
    )


async def test_a_due_in_words_with_no_owner_time_is_read_from_the_models_words(
    rig: ChatRig,
) -> None:
    script = Script([Call("task_create", {"title": "Pay", "due": "Friday 16:00"}), "ok"])
    await rig.turn(script, "add a task to pay", sent_at=MON_2_NOV)
    assert stored_due(rig) == [("2026-11-06T15:00:00+00:00", "Europe/Brussels", False)]
