"""H5b items 30 to 32: the chat `memory` tool's forget points at the owner's own message the note
came from, without changing what the model reads, and refuses when the deletion record could not be
opened. A tainted turn still holds the forget for a tap (`test_chat_edits.py`, unchanged). Scripted
model, real store, notes and gateway. Synthetic data only."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from pa.agents.chat_state import TurnState
from pa.agents.chat_tools import ChatEnv, core_tools, touch_notes
from pa.core.ids import EventId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.memory.note_refs import short_id
from pa.memory.notes import OwnerNotes
from pa.ops.deletion_manifest import open_deletion_manifest
from pa.ops.memory_view import MemoryView
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER
from tests.integration.telegram_support import memory_secrets

pytestmark = pytest.mark.anyio

# The `memory` tool as `core_tools` built it before H5b (name, description and JSON schema, hashed):
# the slice must not change what the model reads (8 Nov lesson: no local-model run is needed then).
# pragma: allowlist nextline secret (a pinned test descriptor hash, not a secret)
BASELINE_MEMORY_TOOL_SHA256 = "e220d4b436e9404fa15d469efb75c9f0f0d2d3d02b18e82adb72406e4546ddf8"
STILL_STORED = "⏳ Still stored: the message it came from · /memory forget #"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def owner_turn(rig: ChatRig, text: str = "I take my tea without sugar") -> EventId:
    """A real owner chat turn from the paired chat: what a note from chat rests on."""
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id=f"pm_{rig.counter}_{len(text)}",
        text=text,
    )
    assert turn.event_id is not None
    return turn.event_id


def forget_call(note: str = "N1") -> Script:
    return Script([Call("memory", {"action": "forget", "note": note}), "ok"])


def event_state(rig: ChatRig, event_id: EventId) -> str:
    (row,) = rig.rows("SELECT retention FROM source_events WHERE event_id = ?", event_id)
    return str(row["retention"])


def history_ops(rig: ChatRig) -> list[str]:
    return [r["op"] for r in rig.rows("SELECT op FROM owner_note_history ORDER BY seq")]


# 30 -----------------------------------------------------------------------------------------------


async def test_the_chat_forget_points_at_the_message_and_the_model_reads_nothing_new(
    rig: ChatRig,
) -> None:
    source = owner_turn(rig)
    note_id = rig.seed_note("Owner takes tea without sugar", source)
    script = forget_call()
    result = await rig.turn(script, "forget that", message_event=source)
    assert rig.notes.list(owner_ctx()) == ()  # forgotten at once, as before
    assert "ok: forgotten" in script.shown[1]
    lines = result.text.splitlines()
    forgot = [
        i for i, line in enumerate(lines) if line.endswith("Forgot: Owner takes tea without sugar")
    ]
    assert forgot, result.text
    assert lines[forgot[0] + 1] == f"{STILL_STORED}{short_id(note_id)} messages"
    assert event_state(rig, source) == "retained"  # the tool never erases a message
    # nothing the model sees names the new line or the command
    assert (
        "Still stored" not in script.shown[1]
        and "messages" not in script.shown[1].split("ok: forgotten")[1]
    )
    # the command in the line works now that the note is gone
    view = MemoryView(rig.world.store, rig.clock)
    reply = view.handle(rig.ctx, "forget_sources", short_id(note_id))
    assert not reply.refused
    assert reply.text.startswith(
        "This erases the 1 message of yours that a forgotten note came from."
    )


async def test_no_record_line_for_a_note_without_a_message_of_the_owner(rig: ChatRig) -> None:
    plain = rig.message("owner_plain", "remember this")  # a source event, not an owner chat turn
    rig.seed_note("Owner takes tea without sugar", plain)
    result = await rig.turn(forget_call(), "forget that", message_event=plain)
    assert "Still stored" not in result.text and "Forgot: Owner takes" in result.text


async def test_the_memory_tool_is_byte_identical_and_the_budget_test_still_binds() -> None:
    (memory,) = [t.tool_def for t in core_tools(edits=True) if t.name == "memory"]
    blob = json.dumps(
        {
            "name": memory.name,
            "description": memory.description,
            "schema": memory.parameters_json_schema,
        },
        sort_keys=True,
    )
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == BASELINE_MEMORY_TOOL_SHA256


# 31 -----------------------------------------------------------------------------------------------


async def test_in_a_telegram_turn_with_the_record_attached_the_forget_is_recorded(
    rig: ChatRig, tmp_path: Path
) -> None:
    secrets = memory_secrets()
    rig.world.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", secrets)
    source = owner_turn(rig)
    note_id = rig.seed_note("Owner takes tea without sugar", source)
    await rig.turn(forget_call(), "forget that", message_event=source)
    assert open_deletion_manifest(tmp_path / "m.jsonl", secrets).is_note_forgotten(OWNER, note_id)


async def test_without_the_record_a_personal_mode_chat_forget_refuses_and_changes_nothing(
    rig: ChatRig,
) -> None:
    source = owner_turn(rig)
    note_id = rig.seed_note("Owner takes tea without sugar", source)
    before = history_ops(rig)
    with patch.object(OwnerNotes, "records_forgets", lambda _self, _ctx: False):
        script = forget_call()
        result = await rig.turn(script, "forget that", message_event=source)
    assert [n.note_id for n in rig.notes.list(owner_ctx())] == [note_id]  # the note stays
    assert history_ops(rig) == before
    assert "Forgot:" not in result.text and "Still stored" not in result.text
    assert "error: source_unavailable" in script.shown[1]
    assert "run john doctor to see why" in script.shown[1]  # a way out of the refusal
    assert "❌ Not done:" in result.text
    assert event_state(rig, source) == "retained"


def test_records_forgets_follows_the_mode_and_the_attached_record(
    rig: ChatRig, tmp_path: Path
) -> None:
    personal = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
    assert rig.notes.records_forgets(owner_ctx())  # fixture mode: nothing to record
    assert not rig.notes.records_forgets(personal)  # personal, no record attached
    assert rig.world.store.deletion_manifest is None  # and asking attached nothing
    rig.world.store.deletion_manifest = open_deletion_manifest(
        tmp_path / "m.jsonl", memory_secrets()
    )
    assert rig.notes.records_forgets(personal)


# 32 -----------------------------------------------------------------------------------------------


def _dump(rig: ChatRig) -> list[tuple[object, ...]]:
    out: list[tuple[object, ...]] = []
    with rig.world.store.db.reader() as conn:
        conn.row_factory = None
        for table in ("owner_notes", "owner_note_history", "owner_note_derivations"):
            out.extend((table, *r) for r in conn.execute(f"SELECT * FROM {table}"))  # noqa: S608
    return out


async def test_the_end_of_turn_touch_of_a_forgotten_note_changes_nothing(rig: ChatRig) -> None:
    source = owner_turn(rig)
    note_id = rig.seed_note("Owner takes tea without sugar", source)
    rig.notes.forget(owner_ctx(), note_id, turn_id="turn_x")
    before = _dump(rig)
    writes = SimpleNamespace(limits=SimpleNamespace(writes=True))
    await touch_notes(rig.env, rig.ctx, cast("TurnState", writes), [note_id])
    assert _dump(rig) == before  # recreates nothing, writes no history
    assert rig.notes.list(owner_ctx()) == ()


async def test_a_lan_turn_still_writes_nothing(rig: ChatRig) -> None:
    source = owner_turn(rig)
    note_id = rig.seed_note("Owner takes tea without sugar", source)
    before = _dump(rig)
    read_only = SimpleNamespace(limits=SimpleNamespace(writes=False))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a read-only turn wrote")

    with patch.object(OwnerNotes, "touch", forbidden):
        await touch_notes(rig.env, rig.ctx, cast("TurnState", read_only), [note_id])
    assert _dump(rig) == before
    assert isinstance(rig.env, ChatEnv)
