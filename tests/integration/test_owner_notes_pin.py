"""D4.19d: the owner makes a note permanent, and John may change any note by its ID when the owner
asks or contradicts it (a pinned one too, which stays pinned). Store rules first, then the chat
`memory` tool in a clean turn and in a turn that read third-party text (held for the owner's tap,
D4.20). Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.edit_confirm import ChatEdits, EditKind
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.memory.notes import CAPS, NoteKind, NoteSource, OwnerNotes
from tests.integration.chat_support import Call, ChatRig, Script, ctx, make_rig, owner_ctx
from tests.integration.conversation_support import ChatWorld, build_chat_world
from tests.integration.d6_support import OTHER as OTHER_OWNER
from tests.integration.test_chat_agent import alias_of

pytestmark = pytest.mark.anyio

MODEL = NoteSource.MODEL_FROM_MESSAGE
STATED = NoteSource.OWNER_STATED


@pytest.fixture
def cw(tmp_path: Path) -> Iterator[ChatWorld]:
    world = build_chat_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def notes(cw: ChatWorld) -> OwnerNotes:
    return OwnerNotes(cw.store, cw.clock)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def model_note(notes: OwnerNotes, cw: ChatWorld, text: str, kind: NoteKind = NoteKind.NOTE):
    ref = f"event:{cw.say(f'said {text}'[:80], advance=timedelta(seconds=1)).event_id}"
    return notes.save(
        cw.ctx, kind=kind, text=text, source=MODEL, turn_id="turn_1", derived_from=(ref,)
    ).note


# --- the store ----------------------------------------------------------------------------------


def test_pin_makes_owner_stated(cw: ChatWorld, notes: OwnerNotes) -> None:
    entry = model_note(notes, cw, "Prefers aisle seats")
    before = notes.sources_of(cw.ctx, entry.note_id)
    pinned = notes.pin(cw.ctx, entry.note_id, turn_id="turn_pin")
    assert pinned.note.source is STATED and pinned.note.text == "Prefers aisle seats"
    assert notes.sources_of(cw.ctx, entry.note_id) == before  # every derivation is kept
    last = notes.history(cw.ctx, entry.note_id)[-1]
    assert last.op == "update" and last.before_text == last.after_text == "Prefers aisle seats"
    assert notes.pin(cw.ctx, entry.note_id, turn_id="turn_pin2").unchanged  # a replay is quiet


def test_unpin_makes_the_note_ordinary_again(cw: ChatWorld, notes: OwnerNotes) -> None:
    entry = model_note(notes, cw, "Prefers aisle seats")
    notes.pin(cw.ctx, entry.note_id, turn_id="t1")
    unpinned = notes.unpin(cw.ctx, entry.note_id, turn_id="t2")
    assert unpinned.note.source is MODEL
    for i in range(12):  # evictable like any model note
        cw.clock.advance(timedelta(seconds=1))
        model_note(notes, cw, f"{i:02d} " + "x" * 270)
    assert entry.note_id not in {n.note_id for n in notes.list(cw.ctx)}


def test_pinned_never_evicted_full_list_refuses_with_forget_hint(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    for i in range(8):  # 8 x 270 = 2,160 of the 2,200-character notes cap
        notes.save(
            cw.ctx, kind=NoteKind.NOTE, text=f"{i:02d} " + "p" * 267, source=STATED, turn_id="t"
        )
    assert sum(len(n.text) for n in notes.list(cw.ctx)) <= CAPS[NoteKind.NOTE]
    with pytest.raises(PaError) as caught:
        model_note(notes, cw, "A new line that does not fit " + "y" * 100)
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert "forget one first" in str(caught.value)
    assert len(notes.list(cw.ctx)) == 8  # nothing was evicted


def test_pinned_note_still_erased_with_its_source(cw: ChatWorld, notes: OwnerNotes) -> None:
    ref_event = cw.say("I only fly aisle", advance=timedelta(seconds=1)).event_id
    entry = notes.save(
        cw.ctx,
        kind=NoteKind.NOTE,
        text="Only flies aisle",
        source=MODEL,
        turn_id="t",
        derived_from=(f"event:{ref_event}",),
    ).note
    notes.pin(cw.ctx, entry.note_id, turn_id="t2")
    with cw.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (cw.ctx.owner_id, ref_event),
        )
    assert notes.list(cw.ctx) == ()
    assert all(h.before_text is None and h.after_text is None for h in notes.history(cw.ctx))


def test_pin_foreign_note_unknown(cw: ChatWorld, notes: OwnerNotes) -> None:
    theirs = notes.save(
        cw.other_ctx, kind=NoteKind.NOTE, text="Not yours", source=STATED, turn_id="t"
    ).note
    for act in (notes.pin, notes.unpin):
        with pytest.raises(PaError) as caught:
            act(cw.ctx, theirs.note_id, turn_id="t")
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert notes.list(cw.other_ctx)[0].source is STATED


def test_pin_requires_owner_channel(cw: ChatWorld, notes: OwnerNotes) -> None:
    entry = model_note(notes, cw, "Prefers aisle seats")
    worker = issue_trusted_context(cw.ctx.owner_id, TrustedChannel.WORKER, RuntimeMode.PERSONAL)
    for act in (notes.pin, notes.unpin):
        with pytest.raises(PaError) as caught:
            act(worker, entry.note_id, turn_id="t")
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert notes.list(cw.ctx)[0].source is MODEL


def test_a_digest_line_cannot_be_pinned(cw: ChatWorld, notes: OwnerNotes) -> None:
    ref = f"event:{cw.say('a chat').event_id}"
    line = notes.save(
        cw.ctx,
        kind=NoteKind.INFO,
        text="Someone says lunch is on",
        source=NoteSource.CHAT_DIGEST,
        turn_id="t",
        derived_from=(ref,),
    ).note
    with pytest.raises(PaError) as caught:
        notes.pin(cw.ctx, line.note_id, turn_id="t")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- the chat tool ------------------------------------------------------------------------------


def seed(rig: ChatRig, text: str, source_key: str = "owner_pin") -> str:
    return rig.seed_note(text, rig.message(source_key, f"I said: {text}"))


async def test_owner_turn_pins_a_note(rig: ChatRig) -> None:
    note_id = seed(rig, "Prefers aisle seats")
    asked = rig.message("owner_keep", "keep that for good")
    script = Script(
        [
            lambda shown: Call("memory", {"action": "pin", "note": alias_of(shown, "aisle")}),
            "Done.",
        ]
    )
    result = await rig.turn(script, "keep that for good", message_event=asked)
    assert result.state is not None and not result.state.tainted and result.edits == ()
    (note,) = rig.notes.list(owner_ctx())
    assert note.note_id == note_id and note.source is STATED
    assert "ok: pinned" in script.shown[1]
    assert "Prefers aisle seats" in result.text  # the code-written record line
    assert f"event:{asked}" not in rig.notes.sources_of(owner_ctx(), note_id)  # no new source

    undo = Script(
        [lambda shown: Call("memory", {"action": "unpin", "note": alias_of(shown, "aisle")}), "ok"]
    )
    await rig.turn(undo, "no need to keep it", message_event=asked)
    assert rig.notes.list(owner_ctx())[0].source is MODEL


async def test_tainted_turn_pin_is_held_for_tap(rig: ChatRig) -> None:
    rig.message("ana", "Ana: lunch on Friday?")
    note_id = seed(rig, "Prefers aisle seats")
    asked = rig.message("owner_keep", "keep that for good")
    script = Script(
        [
            Call("search", {"q": "lunch Ana"}),
            Call("memory", {"action": "pin", "note": "N1"}),
            "ok",
        ]
    )
    result = await rig.turn(script, "keep that for good", message_event=asked)
    assert result.state is not None and result.state.tainted
    assert "needs_confirmation" in script.shown[2]
    assert rig.notes.list(owner_ctx())[0].source is MODEL  # nothing changed yet
    (edit,) = result.edits
    assert edit.kind is EditKind.NOTE_PIN and edit.target == note_id
    assert edit.derived_from == (f"event:{asked}",)

    edits = ChatEdits(rig.clock)
    code = edits.hold(rig.binding(), edit)
    done = edits.confirm(owner_ctx(), rig.world.store, rig.clock, rig.binding(), code)
    assert done.applied
    assert rig.notes.list(owner_ctx())[0].source is STATED
    again = edits.confirm(owner_ctx(), rig.world.store, rig.clock, rig.binding(), code)
    assert not again.applied  # one use


async def test_tainted_pin_is_stale_when_the_note_changed_before_the_tap(rig: ChatRig) -> None:
    rig.message("ana", "Ana: lunch on Friday?")
    note_id = seed(rig, "Prefers aisle seats")
    asked = rig.message("owner_keep", "keep that for good")
    script = Script(
        [Call("search", {"q": "lunch Ana"}), Call("memory", {"action": "pin", "note": "N1"}), "ok"]
    )
    (edit,) = (await rig.turn(script, "keep that", message_event=asked)).edits
    edits = ChatEdits(rig.clock)
    code = edits.hold(rig.binding(), edit)
    rig.clock.advance(timedelta(minutes=1))
    rig.notes.update(
        owner_ctx(),
        note_id,
        text="Prefers window seats",
        turn_id="turn_other",
        source=MODEL,
        derived_from=(f"event:{asked}",),
    )
    stale = edits.confirm(owner_ctx(), rig.world.store, rig.clock, rig.binding(), code)
    assert not stale.applied
    assert rig.notes.list(owner_ctx())[0].source is MODEL


async def test_model_corrects_pinned_note_and_it_stays_pinned(rig: ChatRig) -> None:
    note_id = seed(rig, "Prefers aisle seats")
    rig.notes.pin(owner_ctx(), note_id, turn_id="turn_pin")
    asked = rig.message("owner_fix", "actually I prefer window seats")
    script = Script(
        [
            lambda shown: Call(
                "memory",
                {
                    "action": "update",
                    "note": alias_of(shown, "aisle"),
                    "text": "Prefers window seats",
                },
            ),
            "ok",
        ]
    )
    await rig.turn(script, "actually I prefer window seats", message_event=asked)
    (note,) = rig.notes.list(owner_ctx())
    assert note.text == "Prefers window seats" and note.source is STATED
    last = rig.notes.history(owner_ctx(), note_id)[-1]
    assert (last.before_text, last.after_text) == ("Prefers aisle seats", "Prefers window seats")


async def test_a_held_correction_of_a_pinned_note_keeps_the_pin(rig: ChatRig) -> None:
    rig.message("ana", "Ana: lunch on Friday?")
    note_id = seed(rig, "Prefers aisle seats")
    rig.notes.pin(owner_ctx(), note_id, turn_id="turn_pin")
    asked = rig.message("owner_fix", "actually window seats")
    script = Script(
        [
            Call("search", {"q": "lunch Ana"}),
            Call("memory", {"action": "update", "note": "N1", "text": "Prefers window seats"}),
            "ok",
        ]
    )
    (edit,) = (await rig.turn(script, "actually window seats", message_event=asked)).edits
    edits = ChatEdits(rig.clock)
    code = edits.hold(rig.binding(), edit)
    assert edits.confirm(owner_ctx(), rig.world.store, rig.clock, rig.binding(), code).applied
    (note,) = rig.notes.list(owner_ctx())
    assert note.text == "Prefers window seats" and note.source is STATED


async def test_model_forgets_note_not_shown_this_turn_by_id(rig: ChatRig) -> None:
    hidden = seed(rig, "Hidden oldest note " + "h" * 250, "owner_hidden")
    for i in range(7):  # newer notes fill the notes share of the pack, the oldest does not fit
        rig.clock.advance(timedelta(seconds=1))
        seed(rig, f"{i:02d} filler " + "f" * 255, f"owner_f{i}")
    rig.notes.pin(owner_ctx(), hidden, turn_id="turn_pin")  # a pinned one, too
    asked = rig.message("owner_forget", "forget the hidden note")
    script = Script([Call("memory", {"action": "forget", "note": hidden}), "Forgotten."])
    result = await rig.turn(script, "forget the hidden note", message_event=asked)
    assert "Hidden oldest note" not in script.shown[0]  # the premise: it was not in the pack
    assert "ok: forgotten" in script.shown[1]
    assert hidden not in {n.note_id for n in rig.notes.list(owner_ctx())}
    assert "Forgot: Hidden oldest note" in result.text


async def test_wrong_owner_note_id_unknown(rig: ChatRig) -> None:
    seed(rig, "Prefers aisle seats")  # a note in view, so the tool is offered
    theirs = rig.notes.save(
        issue_other(), kind=NoteKind.NOTE, text="Not yours", source=STATED, turn_id="t"
    ).note
    asked = rig.message("owner_x", "forget it")
    for action in ("forget", "pin", "update"):
        script = Script(
            [Call("memory", {"action": action, "note": theirs.note_id, "text": "mine now"}), "ok"]
        )
        result = await rig.turn(script, "forget it", message_event=asked)
        assert "error: invalid_input" in script.shown[1], action
        assert result.state is not None and all("Not done" in e for e in result.state.effects)
        assert f"note:{theirs.note_id}" not in result.cited
    kept = rig.notes.list(issue_other())
    assert [(n.text, n.source) for n in kept] == [("Not yours", STATED)]
    made_up = Script([Call("memory", {"action": "forget", "note": "note_does_not_exist"}), "ok"])
    await rig.turn(made_up, "forget it", message_event=asked)
    assert "error: invalid_input" in made_up.shown[1]
    assert len(rig.notes.list(owner_ctx())) == 1


def erase_event(rig: ChatRig, event: object) -> None:
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (owner_ctx().owner_id, str(event)),
        )


@pytest.mark.parametrize(
    ("language", "pin_word", "unpin_word"),
    [(None, "Pinned", "Unpinned"), ("pt", "Fixado", "Desafixado")],
)
async def test_direct_and_held_pin_lines_say_what_they_do(
    rig: ChatRig, language: str | None, pin_word: str, unpin_word: str
) -> None:
    seed(rig, "Prefers aisle seats")
    asked = rig.message("owner_keep", "keep that")
    pin = Script([Call("memory", {"action": "pin", "note": "N1"}), "ok"])
    result = await rig.turn(pin, "keep that", message_event=asked, language=language)
    assert result.text.endswith(f"{pin_word}: Prefers aisle seats")
    unpin = Script([Call("memory", {"action": "unpin", "note": "N1"}), "ok"])
    result = await rig.turn(unpin, "no need", message_event=asked, language=language)
    assert result.text.endswith(f"{unpin_word}: Prefers aisle seats")

    rig.message("ana", "Ana: lunch on Friday?")
    held_pin = Script(
        [Call("search", {"q": "lunch Ana"}), Call("memory", {"action": "pin", "note": "N1"}), "ok"]
    )
    (edit,) = (await rig.turn(held_pin, "keep", message_event=asked, language=language)).edits
    assert edit.preview.startswith(f"{pin_word}: ") and edit.kind is EditKind.NOTE_PIN
    rig.notes.pin(owner_ctx(), rig.notes.list(owner_ctx())[0].note_id, turn_id="t")
    held_unpin = Script(
        [
            Call("search", {"q": "lunch Ana"}),
            Call("memory", {"action": "unpin", "note": "N1"}),
            "ok",
        ]
    )
    (edit,) = (await rig.turn(held_unpin, "stop", message_event=asked, language=language)).edits
    assert edit.preview.startswith(f"{unpin_word}: ") and edit.kind is EditKind.NOTE_UNPIN
    edits = ChatEdits(rig.clock)
    done = edits.confirm(
        owner_ctx(),
        rig.world.store,
        rig.clock,
        rig.binding(),
        edits.hold(rig.binding(), edit),
        language=language,
    )
    assert done.applied and unpin_word in done.line


async def test_erasing_the_pinning_message_keeps_the_pinned_note(rig: ChatRig) -> None:
    note_id = seed(rig, "Prefers aisle seats")
    asked = rig.message("owner_keep", "keep that for good")
    script = Script([Call("memory", {"action": "pin", "note": "N1"}), "ok"])
    await rig.turn(script, "keep that for good", message_event=asked)
    erase_event(rig, asked)
    (note,) = rig.notes.list(owner_ctx())
    assert note.note_id == note_id and note.source is STATED


def test_unpin_of_a_note_with_no_source_message_is_refused(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    saved = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Typed in the terminal", source=STATED, turn_id="t"
    ).note
    with pytest.raises(PaError) as caught:
        notes.unpin(cw.ctx, saved.note_id, turn_id="t2")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "forget it instead" in str(caught.value)
    assert notes.list(cw.ctx)[0].source is STATED


async def test_chat_unpin_of_a_note_with_no_source_message_is_refused(rig: ChatRig) -> None:
    rig.notes.save(
        owner_ctx(), kind=NoteKind.NOTE, text="Typed in the terminal", source=STATED, turn_id="t"
    )
    asked = rig.message("owner_x", "unpin it")
    script = Script([Call("memory", {"action": "unpin", "note": "N1"}), "ok"])
    await rig.turn(script, "unpin it", message_event=asked)
    assert "error: invalid_input" in script.shown[1]
    assert rig.notes.list(owner_ctx())[0].source is STATED


def issue_other():
    return ctx(OTHER_OWNER, TrustedChannel.OWNER_CHAT)
