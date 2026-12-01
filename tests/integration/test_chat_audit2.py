"""Audit 2 findings in the chat agent (aliases, record lines, idempotency, budget)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.agents.chat_context import fenced
from pa.agents.tokens import estimate_tokens
from pa.channel.result_lines import not_done, unknown_line
from pa.core.models import TimeWindow
from tests.integration.chat_support import (
    Call,
    ChatRig,
    Script,
    ask,
    build_pack,
    make_rig,
    reader_with,
)
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def _shrink_so_recent_drops(rig: ChatRig, session_id: str, text: str) -> None:
    pack, _ = build_pack(rig, text, session_id=session_id)
    names = [s.name for s in pack.sections]
    assert "recent" in names, names
    before = sum(s.tokens for s in pack.sections[: names.index("recent")])
    frame = estimate_tokens(fenced("abcd1234", "context", []) + "\n")
    rig.env.context = reader_with(rig, budget=before + frame + 2)


# --- Audit2-1: adopted aliases a kept section still shows -----------------------------------


async def test_pack_alias_survives_recent_drop(rig: ChatRig) -> None:
    rig.event("evt_x", "Dentist", "2026-10-30T15:00:00+01:00", "2026-10-30T16:00:00+01:00")
    first = await ask(rig, Script(["Your week has the dentist on Friday."]), "what is on this week")
    text = "delete the dentist please"
    _shrink_so_recent_drops(rig, first.turn.session_id, text)
    script = Script([Call("calendar_delete", {"event": "E1"}), "done"])
    second = await ask(rig, script, text)
    assert "E1 2026-10-30" in script.shown[0]
    assert "recent" in second.result.plan["dropped"]
    assert second.result.plan["tool_trace"][0][1] != "invalid_input"
    assert rig.world.calendar.is_gone("evt_x")


async def test_later_read_never_reuses_a_shown_alias(rig: ChatRig) -> None:
    rig.event("evt_x", "Dentist", "2026-10-30T15:00:00+01:00", "2026-10-30T16:00:00+01:00")
    rig.event("evt_z", "Gym", "2026-11-10T18:00:00+01:00", "2026-11-10T19:00:00+01:00")
    first = await ask(rig, Script(["Dentist on Friday."]), "what is on this week")
    text = "what is on 10 November, and delete the dentist"
    _shrink_so_recent_drops(rig, first.turn.session_id, text)
    script = Script(
        [
            Call("calendar_read", {"day": "2026-11-10", "days": 1}),
            Call("calendar_delete", {"event": "E1"}),
            "done",
        ]
    )
    await ask(rig, script, text)
    assert "E1 2026-10-30" in script.shown[0]
    assert rig.world.calendar.is_gone("evt_x")
    assert not rig.world.calendar.is_gone("evt_z")


async def test_task_alias_survives_recent_drop(rig: ChatRig) -> None:
    rig.env.obligations.create_owner_authored(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        message_id="t1",
        title="Renew the passport",
        due=TimeWindow(uncertain=True),
        at=rig.clock.now(),
        now=rig.clock.now(),
    )
    first = await ask(rig, Script(["You have one task."]), "what are my tasks")
    text = "add a task to call the plumber"
    _shrink_so_recent_drops(rig, first.turn.session_id, text)
    script = Script([Call("task_create", {"title": "Call the plumber"}), "ok"])
    second = await ask(rig, script, text)
    assert "recent" in second.result.plan["dropped"]
    assert "T1 " in script.shown[0] and "Renew the passport" in script.shown[0]
    aliases = second.result.plan["aliases"]
    assert aliases["T1"] != aliases.get("T2")
    assert "T2" in aliases


# --- Audit2-3: a repeat delete after an unknown one, in another turn --------------------------


async def test_cross_turn_unknown_delete_shows_the_unknown_line(rig: ChatRig) -> None:
    rig.event("evt_x", "Dentist", "2026-10-30T15:00:00+01:00", "2026-10-30T16:00:00+01:00")
    rig.world.calendar.timeout_next()
    first = await rig.turn(Script([Call("calendar_delete", {"event": "E1"}), "hm"]), "delete it")
    assert unknown_line() in first.text
    again = Script([Call("calendar_delete", {"event": "E1"}), "Deleted it."])
    second = await rig.turn(again, "delete the dentist")
    assert unknown_line() in second.text


# --- Audit2-4: identical creates are one effect, different ones are two ----------------------


async def test_identical_creates_in_one_turn_make_one_event_and_one_task(rig: ChatRig) -> None:
    event = Call("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"})
    await rig.turn(Script([event, event, "Added it."]), "add the dentist on 2026-10-30 at 15:00")
    assert rig.world.calendar.creates == 1
    task = Call("task_create", {"title": "Call the plumber"})
    await rig.turn(Script([task, task, "Added it."]), "remind me to call the plumber")
    rows = rig.rows("SELECT COUNT(*) AS n FROM obligations WHERE title = 'Call the plumber'")
    assert rows[0]["n"] == 1


async def test_different_creates_in_one_turn_make_two_each(rig: ChatRig) -> None:
    script = Script(
        [
            Call("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"}),
            Call("calendar_create", {"title": "Gym", "start": "2026-10-31T10:00"}),
            Call("task_create", {"title": "Call the plumber"}),
            Call("task_create", {"title": "Book the car service"}),
            "Added.",
        ]
    )
    await rig.turn(script, "add both events and both tasks")
    assert rig.world.calendar.creates == 2
    rows = rig.rows(
        "SELECT COUNT(*) AS n FROM obligations"
        " WHERE title IN ('Call the plumber', 'Book the car service')"
    )
    assert rows[0]["n"] == 2


async def test_a_redelivered_message_replays_the_same_create(rig: ChatRig) -> None:
    create = Call("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"})
    for _ in range(2):
        await rig.turn(Script([create, "Added it."]), "add the dentist", message_id="same_msg")
    assert rig.world.calendar.creates == 1


# --- Audit2-5: a refusal is not erased by a success on another target ------------------------


async def test_a_refused_create_survives_a_later_create_of_another_title(rig: ChatRig) -> None:
    script = Script(
        [
            Call("calendar_create", {"title": "Dentist", "start": "2026-10-20T15:00"}),  # past
            Call("calendar_create", {"title": "Gym", "start": "2026-10-31T10:00"}),
            "Both are in your calendar.",
        ]
    )
    result = await rig.turn(script, "add the dentist on the 20th and the gym on the 31st")
    assert rig.world.calendar.creates == 1
    assert not_done("invalid_input") in result.text
    assert "Gym" in result.text


async def test_a_refused_create_is_replaced_by_a_retry_of_the_same_title(rig: ChatRig) -> None:
    script = Script(
        [
            Call("calendar_create", {"title": "Dentist", "start": "2026-10-20T15:00"}),  # past
            Call("calendar_create", {"title": "Dentist", "start": "2026-10-31T15:00"}),
            "Added it.",
        ]
    )
    result = await rig.turn(script, "add the dentist")
    assert not_done("invalid_input") not in result.text
    assert "Dentist" in result.text
