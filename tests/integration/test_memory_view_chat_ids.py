"""D11.12: the short ID `/memory` shows is the ID the chat `memory` tool accepts, for this owner's
notes only (D4.19d resolves a stored ID the same way), so "forget 3fa2c1d0" works in chat."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import TrustedChannel
from pa.memory.note_refs import short_id
from pa.memory.notes import NoteKind, NoteSource
from tests.integration.chat_support import Call, ChatRig, Script, ctx, make_rig, owner_ctx
from tests.integration.d6_support import OTHER as OTHER_OWNER

pytestmark = pytest.mark.anyio


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def seed(rig: ChatRig, text: str, key: str) -> str:
    return rig.seed_note(text, rig.message(key, f"I said: {text}"))


async def test_the_model_forgets_a_note_by_the_short_id_the_view_shows(rig: ChatRig) -> None:
    hidden = seed(rig, "Hidden oldest note " + "h" * 250, "owner_hidden")
    for i in range(7):  # newer notes fill the pack's notes share: the oldest is not shown
        rig.clock.advance(timedelta(seconds=1))
        seed(rig, f"{i:02d} filler " + "f" * 255, f"owner_f{i}")
    asked = rig.message("owner_forget", "forget 3fa2c1d0")
    script = Script([Call("memory", {"action": "forget", "note": short_id(hidden)}), "Forgotten."])
    result = await rig.turn(script, "forget it", message_event=asked)
    assert "Hidden oldest note" not in script.shown[0]  # the premise: the pack did not show it
    assert "ok: forgotten" in script.shown[1]
    assert hidden not in {n.note_id for n in rig.notes.list(owner_ctx())}
    assert "Forgot: Hidden oldest note" in result.text


async def test_a_foreign_or_ambiguous_short_id_is_refused(rig: ChatRig) -> None:
    seed(rig, "Prefers aisle seats", "owner_x")
    other = ctx(OTHER_OWNER, TrustedChannel.OWNER_CHAT)
    theirs = rig.notes.save(
        other, kind=NoteKind.NOTE, text="Not yours", source=NoteSource.OWNER_STATED, turn_id="t"
    ).note
    asked = rig.message("owner_y", "forget it")
    script = Script([Call("memory", {"action": "forget", "note": short_id(theirs.note_id)}), "ok"])
    await rig.turn(script, "forget it", message_event=asked)
    assert "error: invalid_input" in script.shown[1]
    assert [n.text for n in rig.notes.list(other)] == ["Not yours"]
    assert len(rig.notes.list(owner_ctx())) == 1


async def test_the_chat_tool_does_not_accept_a_shorter_prefix_than_the_view_shows(
    rig: ChatRig,
) -> None:
    note = seed(rig, "Prefers aisle seats", "owner_short")
    asked = rig.message("owner_z", "forget it")
    script = Script([Call("memory", {"action": "forget", "note": short_id(note)[:4]}), "ok"])
    await rig.turn(script, "forget it", message_event=asked)
    assert "error: invalid_input" in script.shown[1]
    assert [n.note_id for n in rig.notes.list(owner_ctx())] == [note]
