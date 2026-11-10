"""Audit, November 2026: what a chat turn may act on, and what its stored reply can be erased by.

Two rules that a read of the whole chat path found unguarded:

- A tool lists what it found and then clips the text to its token room. A reference on a line
  that was cut was still accepted afterwards, so the model could act on an event it was never
  shown (a `calendar_delete` of a guessed alias went through without a confirmation).
- A reply stores the references it was built from, so that forgetting one of them erases the
  reply. The list was capped at 32 and dropped the pack's references first, so a forgotten note
  stayed in John's stored reply and was replayed into the next prompt.

Each test fails without the change it names. The model is a scripted `FunctionModel`; the store,
the gateway and the fake calendar are the real ones. Synthetic data only."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import RESULT_ROOM_NOTE
from pa.core.models import TimeWindow
from pa.memory import conversation
from tests.integration.ask_support import add_task
from tests.integration.chat_support import Call, ChatRig, Script, make_rig
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN

pytestmark = pytest.mark.anyio

MONTH_START = date(2026, 10, 26)
MONTH = Call("calendar_read", {"day": MONTH_START.isoformat(), "days": 31})
NOTE_TEXT = "Dentist is Dr Synthetic Silva"
ANSWER = "Your dentist is Dr Synthetic Silva. This month starts with Synthetic block 00."


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def busy_month(rig: ChatRig, events: int = 40) -> None:
    """Two owner-organized events a day, with no guests: more lines than one result can show."""
    for n in range(events):
        day = MONTH_START + timedelta(days=n // 2)
        hour = 9 if n % 2 == 0 else 14
        rig.event(
            f"evt_{n:02d}",
            f"Synthetic block {n:02d}",
            f"{day.isoformat()}T{hour:02d}:00:00+01:00",
            f"{day.isoformat()}T{hour + 1:02d}:00:00+01:00",
        )


def shown_events(script_text: str) -> list[int]:
    """The numbers of the event aliases in the calendar result the model was given."""
    result = script_text.split("[tool call calendar_read", 1)[1]
    return sorted({int(number) for number in re.findall(r"\bE(\d+)\b", result)})


# --- a reference on a line the result cut ---------------------------------------------------


async def test_an_event_on_a_line_the_result_cut_cannot_be_acted_on(rig: ChatRig) -> None:
    busy_month(rig)
    guessed: list[str] = []

    def delete_unseen(shown: str) -> Call:
        alias = f"E{max(shown_events(shown)) + 5}"
        assert alias not in shown  # never in any text the model received
        guessed.append(alias)
        return Call("calendar_delete", {"event": alias})

    script = Script([MONTH, delete_unseen, "Done."])
    result = await rig.turn(script, "What is on my calendar this month?")

    assert RESULT_ROOM_NOTE[:-1] in script.shown[1]  # the result really was cut
    assert guessed and "error: invalid_input" in script.shown[2]
    assert rig.world.calendar.deletes == 0
    assert not any("Deleted" in line for line in result.state.effects)


async def test_an_event_the_cut_result_still_shows_can_be_acted_on(rig: ChatRig) -> None:
    busy_month(rig)

    def delete_last_shown(shown: str) -> Call:
        return Call("calendar_delete", {"event": f"E{max(shown_events(shown))}"})

    script = Script([MONTH, delete_last_shown, "Done."])
    await rig.turn(script, "What is on my calendar this month?")

    assert RESULT_ROOM_NOTE[:-1] in script.shown[1]
    assert rig.world.calendar.deletes == 1


async def test_a_cut_result_supplies_only_the_references_it_shows(rig: ChatRig) -> None:
    """The same rule for the task list and for the stored sources of the reply: a line that was
    cut gives the turn nothing."""
    busy_month(rig)
    due = TimeWindow(
        end=rig.clock.now() + timedelta(days=2), zone="Europe/Brussels", uncertain=False
    )
    for n in range(20):
        add_task(
            rig.world,
            f"Synthetic errand {n:02d} " + "with a long description " * 4,
            due,
            key=f"t{n}",
        )

    script = Script([MONTH, Call("search", {"q": "tasks", "scope": "tasks"}), "Listed."])
    result = await rig.turn(script, "What is on, and what is open?")

    events_shown = len(shown_events(script.shown[1]))
    tasks_result = script.shown[2].split("[tool call search", 1)[1]
    tasks_shown = len(set(re.findall(r"\bT\d+\b", tasks_result)))
    supplied = list(result.state.supplied)
    assert RESULT_ROOM_NOTE[:-1] in tasks_result and 0 < tasks_shown < 20
    assert sum(ref.startswith("event:evt_") for ref in supplied) == events_shown < 40
    assert sum(ref.startswith("obligation:") for ref in supplied) == tasks_shown


# --- a forgotten source and the reply that used it ---------------------------------------------


async def answered_with_a_note_and_a_busy_month(rig: ChatRig) -> tuple[str, object, object]:
    """One stored exchange whose reply states a note, in a turn that also read a busy month.
    Returns the note's ID, the owner's turn and the chat result."""
    busy_month(rig)
    told = rig.log.record_owner_message(
        rig.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="pm0",
        text="synthetic earlier message",
    )
    rig.log.record_reply(rig.ctx, told, "Noted.", plan={"outcome": "answered", "tainted": False})
    assert told.event_id is not None
    note_id = rig.seed_note(NOTE_TEXT, told.event_id)
    rig.clock.advance(timedelta(minutes=5))
    asked = rig.log.record_owner_message(
        rig.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="pm1",
        text="Who is my dentist, and what is on this month?",
    )
    result = await rig.turn(
        Script([MONTH, ANSWER]),
        asked.text,
        message_id="pm1",
        message_event=asked.event_id,
        session_id=asked.session_id,
        before_seq=asked.seq,
    )
    rig.log.record_reply(rig.ctx, asked, result.text, cited=result.cited, plan=result.plan)
    return note_id, asked, result


def stored_reply(rig: ChatRig, asked: object) -> str:
    rows = rig.rows(
        "SELECT text FROM conversation_turns WHERE role='assistant' AND reply_to_seq=?",
        asked.seq,  # type: ignore[attr-defined]  # a `Turn`; typed loosely to keep the helper small
    )
    return str(rows[0]["text"])


def next_pack(rig: ChatRig, asked: object) -> str:
    state = TurnState(turn_id="turn_next", message_id="pm_next", sent_at=rig.clock.now())
    session = asked.session_id  # type: ignore[attr-defined]  # as above
    return rig.context.build(rig.ctx, state, "ok thanks", session_id=session, before_seq=None).text


async def test_forgetting_a_note_erases_the_reply_of_a_turn_that_also_read_a_busy_month(
    rig: ChatRig,
) -> None:
    note_id, asked, result = await answered_with_a_note_and_a_busy_month(rig)
    assert f"note:{note_id}" in result.cited  # type: ignore[attr-defined]  # a `ChatResult`
    assert "Synthetic Silva" in stored_reply(rig, asked)

    rig.clock.advance(timedelta(minutes=5))
    rig.notes.forget(rig.ctx, note_id, turn_id="turn_forget")

    assert stored_reply(rig, asked) == conversation.ERASED_TEXT
    assert "Synthetic Silva" not in next_pack(rig, asked)


async def test_a_reply_with_more_sources_than_the_log_lists_is_not_kept(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backstop for a turn that still exceeds the cap: the owner gets the answer, but the
    stored copy is the erased placeholder, so no later forget can miss it and it is never
    replayed to the model."""
    monkeypatch.setattr(conversation, "MAX_CITED", 8)
    _, asked, result = await answered_with_a_note_and_a_busy_month(rig)

    assert result.text.startswith("Your dentist is Dr Synthetic Silva")  # type: ignore[attr-defined]  # a `ChatResult`
    assert len(result.cited) == 8 and result.plan[conversation.CITED_TRUNCATED] is True  # type: ignore[attr-defined]  # a `ChatResult`
    assert stored_reply(rig, asked) == conversation.ERASED_TEXT
    # The note itself is still the owner's and still listed; John's reply is what is not replayed.
    assert "This month starts with" not in next_pack(rig, asked)
