"""Audit 2 findings in the chat agent (aliases, record lines, idempotency, budget)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.agents.chat_context import fenced
from pa.agents.tokens import estimate_tokens
from pa.channel.result_lines import unknown_line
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
