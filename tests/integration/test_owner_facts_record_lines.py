"""D4.19c: what the background owner-facts pass saved, or could not keep, is reported as record
lines (code-written, never rephrased) under the owner's next reply, once each.

The real chat agent answers each turn with a scripted model that calls no tool; the pass runs with
a scripted facts model over the real store. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.chat import ChatOutcome, ChatResult
from pa.agents.owner_facts import PassState, run_owner_facts_pass
from pa.memory.conversation import Turn
from pa.memory.notes import NoteKind, NoteSource
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN

pytestmark = pytest.mark.anyio

AISLE = "The owner prefers aisle seats"


class FactsModel:
    """A scripted facts model: one JSON reply per call (the last repeats)."""

    def __init__(self, *replies: dict[str, object] | str | Exception) -> None:
        self.replies = replies
        self.calls = 0

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            reply = self.replies[min(self.calls, len(self.replies) - 1)]
            self.calls += 1
            if isinstance(reply, Exception):
                raise reply
            return ModelResponse(
                parts=[TextPart(reply if isinstance(reply, str) else json.dumps(reply))]
            )

        return FunctionModel(
            respond,
            model_name="synthetic-facts",
            profile={"supports_json_schema_output": True, "supports_thinking": True},
        )


def facts(*items: tuple[str, str, str]) -> dict[str, object]:
    return {"items": [{"kind": k, "key": key, "text": t} for k, key, t in items]}


class DownScript(Script):
    """A chat model that is down: every request is a provider error."""

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise ModelHTTPError(500, "synthetic-chat", body="down")

        return FunctionModel(respond, model_name="synthetic-chat")


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def store_message(rig: ChatRig, text: str, provider_id: str | None = None) -> Turn:
    return rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id=provider_id or f"tg_{rig.counter + 1}",
        text=text,
    )


async def run_turn(
    rig: ChatRig,
    stored: Turn,
    script: Script | None = None,
    *,
    language: str | None = None,
    minimal: bool = False,
) -> ChatResult:
    result: ChatResult = await rig.turn(
        script or Script(["Fine."]),
        stored.text,
        message_id=stored.provider_message_id,
        message_event=stored.event_id,
        session_id=stored.session_id,
        before_seq=stored.seq,
        language=language,
        minimal=minimal,
    )
    return result


async def owner_turn(rig: ChatRig, text: str, **kwargs: Any) -> tuple[Turn, ChatResult]:
    """One stored, answered turn; the reply is stored with the result's plan."""
    stored = store_message(rig, text)
    result = await run_turn(rig, stored, **kwargs)
    rig.log.record_reply(rig.ctx, stored, result.text, cited=result.cited, plan=result.plan)
    rig.clock.advance(timedelta(seconds=30))
    return stored, result


async def run_pass(rig: ChatRig, model: FactsModel, state: PassState | None = None) -> None:
    async def inline(fn):  # type: ignore[no-untyped-def]
        return fn()

    pass_state = state or PassState()
    start = model.calls
    for _ in range(6):  # a short message ("ok") is passed over without a call; go on to the next
        done = await run_owner_facts_pass(
            owner_ctx(),
            model=model.model,
            clock=rig.clock,
            log=rig.log,
            notes=rig.notes,
            blocking=inline,
            state=pass_state,
        )
        if not done.worked or model.calls > start:
            break
    rig.clock.advance(timedelta(seconds=30))


async def saved_by_pass(
    rig: ChatRig, *items: tuple[str, str, str], text: str = "I am Sam."
) -> None:
    """An owner turn, then the pass saving `items` for it."""
    await owner_turn(rig, text)
    await run_pass(rig, FactsModel(facts(*items)))


def record_lines(result: ChatResult) -> list[str]:
    count = result.plan["record_lines"]
    assert isinstance(count, int)
    return result.text.split("\n")[-count:] if count else []


async def test_next_reply_carries_saved_lines(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    _, reply = await owner_turn(rig, "What is on Friday?")
    assert record_lines(reply) == [f"✅ Saved: {AISLE}"]
    assert reply.cited and any(ref.startswith("note:") for ref in reply.cited)


async def test_lines_reported_once(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    _, first = await owner_turn(rig, "What is on Friday?")
    _, second = await owner_turn(rig, "And on Saturday?")
    assert record_lines(first) and record_lines(second) == []
    assert "facts_reported_seq" in second.plan


async def test_an_update_is_reported_as_saved_with_the_new_text(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("profile", "home_city", "The owner lives in Ghent"))
    await owner_turn(rig, "ok")  # reports the first save
    await owner_turn(rig, "I moved to Leuven.")
    await run_pass(rig, FactsModel(facts(("profile", "home_city", "The owner lives in Leuven"))))
    _, reply = await owner_turn(rig, "ok")
    assert record_lines(reply) == ["✅ Saved: The owner lives in Leuven"]


async def test_failed_pass_reports_not_kept_without_text(rig: ChatRig) -> None:
    await owner_turn(rig, "I am Sam, with a very long remark.")
    await run_pass(rig, FactsModel("this is not json at all"))
    _, reply = await owner_turn(rig, "ok")
    lines = record_lines(reply)
    assert len(lines) == 1
    assert lines[0].startswith("❌ Not kept: 1 (")
    assert "remark" not in reply.text and "json" not in reply.text


async def test_overlong_item_reports_count_and_keeps_siblings(rig: ChatRig) -> None:
    await owner_turn(rig, "I am Sam, I study design and I like tea.")
    await run_pass(
        rig,
        FactsModel(
            facts(
                ("profile", "study", "The owner studies design"), ("note", "preference", "x" * 400)
            )
        ),
    )
    _, reply = await owner_turn(rig, "ok")
    lines = record_lines(reply)
    assert lines[0] == "✅ Saved: The owner studies design"
    assert lines[1].startswith("❌ Not kept: 1 (")


async def test_given_up_message_reports_not_kept(rig: ChatRig) -> None:
    await owner_turn(rig, "I am Sam.")
    state = PassState()
    down = FactsModel(ConnectionError("no model"))
    await run_pass(rig, down, state)
    await run_pass(rig, down, state)
    _, reply = await owner_turn(rig, "ok")
    (line,) = record_lines(reply)
    assert line.startswith("❌ Not kept: 1 (") and "not available" in line


async def test_erased_source_before_report_shows_nothing(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    note = rig.notes.list(owner_ctx())[0]
    (ref,) = rig.notes.sources_of(owner_ctx(), note.note_id)
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (owner_ctx().owner_id, ref.removeprefix("event:")),
        )
    _, reply = await owner_turn(rig, "What is on Friday?")
    assert record_lines(reply) == [] and AISLE not in reply.text
    assert all(h.after_text is None for h in rig.notes.history(owner_ctx(), note.note_id))


async def test_forgotten_note_not_reported(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    note = rig.notes.list(owner_ctx())[0]
    rig.notes.forget(owner_ctx(), note.note_id, turn_id="turn_forget")
    _, reply = await owner_turn(rig, "ok")
    assert record_lines(reply) == [] and AISLE not in reply.text


async def test_a_note_forgotten_after_the_report_takes_the_reply_with_it(rig: ChatRig) -> None:
    """The reply cites the note, so forgetting it erases the stored copy of its text."""
    await saved_by_pass(rig, ("note", "preference", AISLE))
    stored = store_message(rig, "ok")
    reply = await run_turn(rig, stored)
    rig.log.record_reply(rig.ctx, stored, reply.text, cited=reply.cited, plan=reply.plan)
    note = rig.notes.list(owner_ctx())[0]
    rig.notes.forget(owner_ctx(), note.note_id, turn_id="turn_forget")
    rows = rig.rows("SELECT text FROM conversation_turns WHERE role = 'assistant'")
    assert AISLE not in " ".join(row["text"] for row in rows)


async def test_cap_three_plus_more(rig: ChatRig) -> None:
    await saved_by_pass(
        rig,
        ("note", "preference", "Likes tea"),
        ("note", "preference", "Likes jazz"),
        ("note", "preference", "Likes hiking"),
        ("note", "preference", "Likes chess"),
        ("note", "preference", "Likes maps"),
    )
    _, reply = await owner_turn(rig, "ok")
    lines = record_lines(reply)
    assert lines[:3] == [
        "✅ Saved: Likes tea",
        "✅ Saved: Likes jazz",
        "✅ Saved: Likes hiking",
    ]
    assert lines[3] == "+2 more (john memory)" and len(lines) == 4
    _, later = await owner_turn(rig, "ok again")
    assert record_lines(later) == []  # the two hidden ones are not reported later; the count was


async def test_lines_survive_model_unavailable(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    stored = store_message(rig, "ok")
    reply = await run_turn(rig, stored, DownScript([]))
    assert reply.outcome is ChatOutcome.MODEL_UNAVAILABLE
    assert reply.text.endswith(f"✅ Saved: {AISLE}")
    assert len(reply.text) > len(f"✅ Saved: {AISLE}")  # the fallback sentence comes first


async def test_minimal_mode_sends_pointer_only(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    stored = store_message(rig, "ok")
    reply = await run_turn(rig, stored, minimal=True)
    assert reply.send_text is not None and AISLE not in reply.send_text
    assert AISLE in reply.text  # the stored text is whole, for the session to show


async def test_pt_labels(rig: ChatRig) -> None:
    await saved_by_pass(
        rig,
        ("note", "preference", "Gosta de chá"),
        ("note", "preference", "Gosta de jazz"),
        ("note", "preference", "Gosta de xadrez"),
        ("note", "preference", "Gosta de mapas"),
    )
    _, reply = await owner_turn(rig, "ok", language="pt")
    lines = record_lines(reply)
    assert lines[0] == "✅ Guardado: Gosta de chá"
    assert lines[3] == "+1 mais (john memory)"
    await owner_turn(rig, "Sou o Sam, com uma frase comprida.")
    await run_pass(rig, FactsModel("not json"))
    _, failed = await owner_turn(rig, "ok", language="pt")
    (line,) = record_lines(failed)
    assert line.startswith("❌ Não guardado: 1 (")


async def test_other_owner_history_never_read(rig: ChatRig) -> None:
    await owner_turn(rig, "hello there")
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at)"
            " VALUES ('other', '2026-11-01T10:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO owner_notes (owner_id, note_id, kind, text, source, turn_id, created_at,"
            " updated_at, last_used_at) VALUES ('other', 'note_x', 'note', 'Other secret', "
            "'model_from_message', 'facts_turn_9', '2026-11-01T10:00:00.000000Z', "
            "'2026-11-01T10:00:00.000000Z', '2026-11-01T10:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
            " at, turn_id) VALUES ('other', 'note_x', 'save', 'note', NULL, 'Other secret',"
            " '2026-11-01T10:00:00.000000Z', 'facts_turn_9')"
        )
    _, reply = await owner_turn(rig, "ok")
    assert "Other secret" not in reply.text and record_lines(reply) == []


async def test_duplicate_delivery_of_owner_message_reports_once(rig: ChatRig) -> None:
    await saved_by_pass(rig, ("note", "preference", AISLE))
    first_turn = store_message(rig, "What is on Friday?", "tg_dup")
    again = store_message(rig, "What is on Friday?", "tg_dup")
    assert again.seq == first_turn.seq  # one provider message, one turn
    one = await run_turn(rig, first_turn)
    two = await run_turn(rig, again)  # the second delivery ran before the first reply was stored
    assert record_lines(one) == record_lines(two) == [f"✅ Saved: {AISLE}"]
    stored = rig.log.record_reply(rig.ctx, first_turn, one.text, cited=one.cited, plan=one.plan)
    dropped = rig.log.record_reply(rig.ctx, again, two.text, cited=two.cited, plan=two.plan)
    assert stored is not None and dropped is None
    _, next_reply = await owner_turn(rig, "And on Saturday?")
    assert record_lines(next_reply) == []
    replies = rig.rows("SELECT text FROM conversation_turns WHERE role = 'assistant'")
    assert sum(AISLE in row["text"] for row in replies) == 1


async def test_a_held_edit_line_stays_before_the_saved_lines(rig: ChatRig) -> None:
    """A held edit (a tainted turn that changes a note) and a saved line in one reply: the
    turn's own needs-confirmation line first, then `Saved`. The footer half of the order, with a
    real program footer, is in `test_mcp_in_chat.py`."""
    await saved_by_pass(rig, ("note", "preference", AISLE))
    rig.message("ana", "Ana: lunch on Friday?", rig.clock.now())
    stored = store_message(rig, "I prefer window seats now")
    script = Script(
        [
            Call("search", {"q": "lunch Ana"}),
            Call("memory", {"action": "update", "note": "N1", "text": "Prefers window seats"}),
            "ok",
        ]
    )
    result = await run_turn(rig, stored, script)
    assert result.state is not None and result.state.tainted and len(result.edits) == 1
    effects = result.state.effects
    held = next(i for i, line in enumerate(effects) if "Needs confirmation" in line)
    assert held < effects.index(f"✅ Saved: {AISLE}")
    assert [n.text for n in rig.notes.list(owner_ctx())] == [AISLE]  # nothing changed yet


async def test_the_saved_line_shows_the_live_text_after_a_chat_edit(rig: ChatRig) -> None:
    """The line cites the note, so it quotes the note as it is now, not the pass's first text."""
    await saved_by_pass(rig, ("note", "preference", AISLE))
    note = rig.notes.list(owner_ctx())[0]
    rig.notes.update(
        owner_ctx(),
        note.note_id,
        text="The owner prefers window seats",
        turn_id="turn_chat_edit",
        source=NoteSource.OWNER_STATED,
    )
    _, reply = await owner_turn(rig, "What is on Friday?")
    assert record_lines(reply) == ["✅ Saved: The owner prefers window seats"]
    assert AISLE not in reply.text


async def test_the_first_reply_reports_nothing_and_sets_the_position(rig: ChatRig) -> None:
    """With no earlier reply that stored a position, nothing is reported and the position is set
    to the newest pass row: an old store is not dumped on one reply, and saves from before this
    feature existed are not replayed as if they were new."""
    event = rig.message("owner_src", "I like tea", rig.clock.now())
    change = rig.notes.save(
        rig.ctx,
        kind=NoteKind.NOTE,
        text="Likes tea",
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="facts_turn_old",
        derived_from=(f"event:{event}",),
    )
    newest = rig.notes.history(owner_ctx(), change.note.note_id)[-1].seq
    _, first = await owner_turn(rig, "What is on Friday?")
    assert record_lines(first) == [] and "Likes tea" not in first.text
    assert first.plan["facts_reported_seq"] == newest
    _, second = await owner_turn(rig, "And on Saturday?")
    assert record_lines(second) == []


async def test_a_seeded_owner_note_is_not_a_pass_save(rig: ChatRig) -> None:
    """Only rows written by the pass (`facts_` turn IDs) are reported."""
    event = rig.message("owner_src", "I like tea", rig.clock.now())
    rig.notes.save(
        rig.ctx,
        kind=NoteKind.NOTE,
        text="Pinned by the owner",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_pin",
        derived_from=(f"event:{event}",),
    )
    _, reply = await owner_turn(rig, "ok")
    assert record_lines(reply) == []
