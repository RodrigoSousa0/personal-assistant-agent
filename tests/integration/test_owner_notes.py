"""S0b acceptance (AD-30 5.1): the owner notes store — caps, eviction order, history, erasure
through derivations, and the whole-entries-with-coverage rendering. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.core.tokens import estimate_tokens
from pa.db.codec import to_text
from pa.memory.notes import (
    CAPS,
    MAX_ENTRY_CHARS,
    NoteKind,
    NoteSource,
    OwnerNotes,
    render_entries,
)
from tests.integration.conversation_support import ChatWorld, build_chat_world, owner_ctx
from tests.integration.d6_support import OTHER as OTHER_OWNER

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


def source_of(cw: ChatWorld, text: str = "I prefer aisle seats") -> str:
    """The owner message a model-written note is derived from."""
    return f"event:{cw.say(text, advance=timedelta(seconds=1)).event_id}"


def save_model(notes: OwnerNotes, cw: ChatWorld, text: str, *, kind: NoteKind = NoteKind.NOTE):
    return notes.save(
        cw.ctx,
        kind=kind,
        text=text,
        source=MODEL,
        turn_id="turn_1",
        derived_from=(source_of(cw, f"said: {text}"[:80]),),
    )


def statement(i: int, width: int = 270) -> str:
    return f"{i:02d} " + "x" * (width - 3)


# --- save, list, history -------------------------------------------------------------------------


def test_save_lists_the_entry_and_writes_a_history_row_with_its_source(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw)
    change = notes.save(
        cw.ctx,
        kind=NoteKind.PROFILE,
        text="Prefers aisle seats",
        source=MODEL,
        turn_id="turn_7",
        key="seat_preference",
        derived_from=(ref,),
    )
    assert change.evicted == () and change.unchanged is False
    entry = change.note
    assert (entry.kind, entry.key, entry.text, entry.source) == (
        NoteKind.PROFILE,
        "seat_preference",
        "Prefers aisle seats",
        MODEL,
    )
    assert notes.list(cw.ctx) == (entry,)
    assert notes.list(cw.ctx, NoteKind.NOTE) == ()
    assert notes.sources_of(cw.ctx, entry.note_id) == (ref,)
    (row,) = notes.history(cw.ctx)
    assert (row.op, row.before_text, row.after_text, row.turn_id) == (
        "save",
        None,
        "Prefers aisle seats",
        "turn_7",
    )


def test_saving_the_same_statement_again_changes_nothing(cw: ChatWorld, notes: OwnerNotes) -> None:
    first = save_model(notes, cw, "Lives in Ghent")
    again = notes.save(
        cw.ctx,
        kind=NoteKind.NOTE,
        text="  Lives in Ghent ",
        source=STATED,
        turn_id="turn_2",
    )
    assert again.unchanged is True and again.note.note_id == first.note.note_id
    assert len(notes.list(cw.ctx)) == 1 and len(notes.history(cw.ctx)) == 1


def test_a_note_the_model_wrote_must_name_a_message_that_exists(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    def attempt(**changes: object) -> PaError:
        kwargs: dict[str, object] = {
            "kind": NoteKind.NOTE,
            "text": "Likes tea",
            "source": MODEL,
            "turn_id": "turn_1",
        }
        kwargs.update(changes)
        with pytest.raises(PaError) as caught:
            notes.save(cw.ctx, **kwargs)  # type: ignore[arg-type]  # a deliberately loose dict
        return caught.value

    assert attempt().category is ErrorCategory.INVALID_INPUT  # no source at all
    assert attempt(derived_from=("fact:abc",)).category is ErrorCategory.INVALID_INPUT
    assert attempt(derived_from=("event:",)).category is ErrorCategory.INVALID_INPUT
    assert attempt(derived_from=("event:evt_missing",)).category is ErrorCategory.SOURCE_UNAVAILABLE
    too_many = tuple(f"event:evt_{i}" for i in range(6))
    assert attempt(derived_from=too_many).category is ErrorCategory.INVALID_INPUT
    assert notes.list(cw.ctx) == ()


def test_a_source_of_another_owner_is_unavailable(cw: ChatWorld, notes: OwnerNotes) -> None:
    ref = source_of(cw)
    stranger = owner_ctx(OTHER_OWNER)
    with pytest.raises(PaError) as caught:
        OwnerNotes(cw.store, cw.clock).save(
            stranger, kind=NoteKind.NOTE, text="x", source=MODEL, turn_id="t", derived_from=(ref,)
        )
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert notes.list(cw.ctx) == ()


@pytest.mark.parametrize(
    "text",
    ["", "   ", "two\nlines", "carriage\rreturn", "nul\x00", "bidi ‮ override", "x" * 301],
)
def test_an_entry_is_one_printable_statement_of_bounded_length(
    cw: ChatWorld, notes: OwnerNotes, text: str
) -> None:
    with pytest.raises(PaError) as caught:
        notes.save(cw.ctx, kind=NoteKind.NOTE, text=text, source=STATED, turn_id="t")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert notes.list(cw.ctx) == ()


def test_the_longest_entry_is_300_characters(cw: ChatWorld, notes: OwnerNotes) -> None:
    ok = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="é" * MAX_ENTRY_CHARS, source=STATED, turn_id="t"
    )
    assert len(ok.note.text) == MAX_ENTRY_CHARS


def test_a_key_is_lowercase_ascii_and_unique_per_list(cw: ChatWorld, notes: OwnerNotes) -> None:
    for bad in ("", "Upper", "has space", "é", "x" * 65, "semi;colon"):
        with pytest.raises(PaError):
            notes.save(cw.ctx, kind=NoteKind.NOTE, text="a", source=STATED, turn_id="t", key=bad)
    notes.save(cw.ctx, kind=NoteKind.NOTE, text="first", source=STATED, turn_id="t", key="seat")
    with pytest.raises(PaError) as caught:
        notes.save(
            cw.ctx, kind=NoteKind.NOTE, text="second", source=STATED, turn_id="t", key="seat"
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    # The same key in the other list is another entry.
    notes.save(cw.ctx, kind=NoteKind.PROFILE, text="third", source=STATED, turn_id="t", key="seat")


def test_only_the_owners_own_channel_may_write(cw: ChatWorld, notes: OwnerNotes) -> None:
    from pa.core.models import RuntimeMode, issue_trusted_context

    worker = issue_trusted_context(cw.ctx.owner_id, TrustedChannel.WORKER, RuntimeMode.PERSONAL)
    with pytest.raises(PaError) as caught:
        notes.save(worker, kind=NoteKind.NOTE, text="x", source=STATED, turn_id="t")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- caps and eviction ---------------------------------------------------------------------------


def total(notes: OwnerNotes, cw: ChatWorld, kind: NoteKind) -> int:
    return sum(len(n.text) for n in notes.list(cw.ctx, kind))


def test_the_caps_are_the_hermes_numbers_and_hold_per_list(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    assert (CAPS[NoteKind.NOTE], CAPS[NoteKind.PROFILE]) == (2_200, 1_375)
    for i in range(30):
        save_model(notes, cw, statement(i, 200), kind=NoteKind.NOTE)
        save_model(notes, cw, statement(i, 200), kind=NoteKind.PROFILE)
        assert total(notes, cw, NoteKind.NOTE) <= 2_200
        assert total(notes, cw, NoteKind.PROFILE) <= 1_375


def test_a_full_list_evicts_the_least_recently_used_model_entries_first_and_says_which(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    saved = [save_model(notes, cw, statement(i)).note for i in range(8)]  # 8 x 270 = 2,160
    assert total(notes, cw, NoteKind.NOTE) == 2_160
    cw.clock.advance(timedelta(minutes=1))
    notes.touch(cw.ctx, [saved[0].note_id])  # entry 0 was just used: entry 1 is now the oldest use
    change = save_model(notes, cw, statement(99))
    assert [e.note_id for e in change.evicted] == [saved[1].note_id]
    assert saved[0].note_id in {n.note_id for n in notes.list(cw.ctx)}
    assert saved[1].note_id not in {n.note_id for n in notes.list(cw.ctx)}
    # A longer entry can need two out.
    big = save_model(notes, cw, "y" * 290)
    assert [e.note_id for e in big.evicted] == [saved[2].note_id, saved[3].note_id][
        : len(big.evicted)
    ]
    assert 1 <= len(big.evicted) <= 2
    assert total(notes, cw, NoteKind.NOTE) <= 2_200


def test_an_owner_stated_entry_is_never_evicted(cw: ChatWorld, notes: OwnerNotes) -> None:
    stated = [
        notes.save(cw.ctx, kind=NoteKind.NOTE, text=statement(i), source=STATED, turn_id="t").note
        for i in range(4)
    ]
    for i in range(10, 22):
        save_model(notes, cw, statement(i))
        cw.clock.advance(timedelta(seconds=1))
    kept = {n.note_id for n in notes.list(cw.ctx)}
    assert {s.note_id for s in stated} <= kept
    assert total(notes, cw, NoteKind.NOTE) <= 2_200


def test_a_list_full_of_owner_stated_entries_refuses_and_evicts_nothing(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    for i in range(8):
        notes.save(cw.ctx, kind=NoteKind.NOTE, text=statement(i), source=STATED, turn_id="t")
    before = notes.list(cw.ctx)
    with pytest.raises(PaError) as caught:
        save_model(notes, cw, statement(50))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    with pytest.raises(PaError):
        notes.save(cw.ctx, kind=NoteKind.NOTE, text=statement(51), source=STATED, turn_id="t")
    assert notes.list(cw.ctx) == before
    assert [h.op for h in notes.history(cw.ctx)] == ["save"] * 8


def test_a_refused_save_does_not_evict_what_it_had_already_picked(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    for i in range(7):  # 7 x 300 = 2,100 the owner stated
        notes.save(cw.ctx, kind=NoteKind.NOTE, text=statement(i, 300), source=STATED, turn_id="t")
    model = save_model(notes, cw, statement(8, 90)).note  # fits: 2,190 of 2,200
    with pytest.raises(PaError) as caught:
        # Evicting the one model entry frees 90 characters, but 300 more needs 290 freed.
        save_model(notes, cw, statement(9, 300))
    assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert model.note_id in {n.note_id for n in notes.list(cw.ctx)}
    assert [h.op for h in notes.history(cw.ctx)].count("evict") == 0


def test_evict_scrubs_text(cw: ChatWorld, notes: OwnerNotes) -> None:
    """OD-3: eviction keeps who, when and the operation in history, never the text."""
    first = save_model(notes, cw, statement(0)).note
    for i in range(1, 9):
        save_model(notes, cw, statement(i))
    evictions = [h for h in notes.history(cw.ctx) if h.op == "evict"]
    assert [h.note_id for h in evictions] == [first.note_id]
    assert evictions[0].before_text is None and evictions[0].after_text is None
    assert evictions[0].turn_id == "turn_1"
    assert all(
        h.before_text is None and h.after_text is None for h in notes.history(cw.ctx, first.note_id)
    )


def test_forgotten_and_evicted_history_has_no_text(cw: ChatWorld, notes: OwnerNotes) -> None:
    gone = save_model(notes, cw, "Forgetword " + "f" * 250).note
    evicted = save_model(notes, cw, "Evictword " + "e" * 250).note
    notes.forget(cw.ctx, gone.note_id, turn_id="t_forget")
    for i in range(1, 9):
        save_model(notes, cw, statement(i))
    ops = {(h.note_id, h.op) for h in notes.history(cw.ctx)}
    assert (gone.note_id, "forget") in ops and (evicted.note_id, "evict") in ops
    blob = history_blob(cw)
    assert "forgetword" not in blob and "evictword" not in blob
    for note_id in (gone.note_id, evicted.note_id):
        assert all(
            h.before_text is None and h.after_text is None for h in notes.history(cw.ctx, note_id)
        )


# --- update, forget --------------------------------------------------------------------------


def test_update_replaces_the_text_adds_sources_and_records_before_and_after(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "Prefers a window seat").note
    cw.clock.advance(timedelta(hours=1))
    newer = source_of(cw, "actually the aisle")
    change = notes.update(
        cw.ctx,
        entry.note_id,
        text="Prefers an aisle seat",
        turn_id="turn_9",
        source=MODEL,
        derived_from=(newer,),
    )
    assert change.note.text == "Prefers an aisle seat"
    assert change.note.created_at == entry.created_at and change.note.updated_at > entry.updated_at
    assert len(notes.sources_of(cw.ctx, entry.note_id)) == 2  # the old source stays
    last = notes.history(cw.ctx, entry.note_id)[-1]
    assert (last.op, last.before_text, last.after_text, last.turn_id) == (
        "update",
        "Prefers a window seat",
        "Prefers an aisle seat",
        "turn_9",
    )
    again = notes.update(
        cw.ctx,
        entry.note_id,
        text="Prefers an aisle seat",
        turn_id="t",
        source=MODEL,
        derived_from=(newer,),
    )
    assert again.unchanged


def test_an_update_that_grows_an_entry_evicts_others_but_never_itself(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    kept = [save_model(notes, cw, statement(i)).note for i in range(8)]
    cw.clock.advance(timedelta(minutes=1))
    change = notes.update(
        cw.ctx,
        kept[7].note_id,
        text="w" * 300,
        turn_id="t",
        source=MODEL,
        derived_from=(source_of(cw, "grow it"),),
    )
    assert kept[7].note_id in {n.note_id for n in notes.list(cw.ctx)}
    assert kept[7].note_id not in {e.note_id for e in change.evicted}
    assert total(notes, cw, NoteKind.NOTE) <= 2_200


def test_update_and_forget_refuse_an_unknown_or_foreign_entry(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "Mine").note
    stranger = owner_ctx(OTHER_OWNER)
    for call in (
        lambda: notes.update(cw.ctx, "note_missing", text="x", turn_id="t", source=STATED),
        lambda: notes.forget(cw.ctx, "note_missing", turn_id="t"),
        lambda: notes.update(stranger, entry.note_id, text="x", turn_id="t", source=STATED),
        lambda: notes.forget(stranger, entry.note_id, turn_id="t"),
    ):
        with pytest.raises(PaError) as caught:
            call()
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert [n.text for n in notes.list(cw.ctx)] == ["Mine"]


def test_forget_removes_the_entry_and_its_sources_and_scrubs_the_history_text(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "Allergic to peanuts").note
    gone = notes.forget(cw.ctx, entry.note_id, turn_id="turn_5")
    assert gone.note_id == entry.note_id and notes.list(cw.ctx) == ()
    assert len(notes.sources_of(cw.ctx, entry.note_id)) == 1
    ops = [(h.op, h.before_text, h.after_text) for h in notes.history(cw.ctx, entry.note_id)]
    assert ops == [("save", None, None), ("forget", None, None)]
    with cw.store.db.reader() as conn:
        held = conn.execute(
            "SELECT count(*) FROM owner_note_history WHERE before_text LIKE '%peanuts%'"
            " OR after_text LIKE '%peanuts%'"
        ).fetchone()[0]
    assert held == 0


def test_every_call_that_changes_something_writes_one_history_row(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "one").note
    notes.update(cw.ctx, entry.note_id, text="two", turn_id="t", source=STATED)
    notes.touch(cw.ctx, [entry.note_id])
    notes.list(cw.ctx)
    notes.forget(cw.ctx, entry.note_id, turn_id="t")
    assert [h.op for h in notes.history(cw.ctx)] == ["save", "update", "forget"]


# --- erasure through the derivations ---------------------------------------------------------


def erase(cw: ChatWorld, ref: str) -> None:
    with cw.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (cw.ctx.owner_id, ref.removeprefix("event:")),
        )


def test_erasing_the_source_message_deletes_the_note_and_scrubs_its_history(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw, "I am vegetarian")
    entry = notes.save(
        cw.ctx,
        kind=NoteKind.PROFILE,
        text="Vegetarian",
        source=MODEL,
        turn_id="t",
        derived_from=(ref,),
    ).note
    notes.update(cw.ctx, entry.note_id, text="Strictly vegetarian", turn_id="t2", source=STATED)
    keep = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Owner wrote this", source=STATED, turn_id="t"
    ).note
    other = save_model(notes, cw, "Derived from another message").note

    erase(cw, ref)

    assert {n.note_id for n in notes.list(cw.ctx)} == {keep.note_id, other.note_id}
    history = notes.history(cw.ctx, entry.note_id)
    assert [h.op for h in history] == ["save", "update", "erase"]
    assert all(h.before_text is None and h.after_text is None for h in history)
    with cw.store.db.reader() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM owner_note_derivations WHERE note_id = ?", (entry.note_id,)
            ).fetchone()[0]
            == 0
        )
        blob = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM owner_note_history"))
    assert "vegetarian" not in blob.lower()


def test_a_note_with_two_sources_goes_when_either_is_erased(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    first, second = source_of(cw, "one"), source_of(cw, "two")
    entry = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Derived twice", source=MODEL, turn_id="t",
        derived_from=(first, second),
    ).note  # fmt: skip
    erase(cw, second)
    assert notes.list(cw.ctx) == ()
    assert notes.history(cw.ctx, entry.note_id)[-1].op == "erase"


def test_retracting_the_source_deletes_the_note_too(cw: ChatWorld, notes: OwnerNotes) -> None:
    ref = source_of(cw, "retract me")
    by = source_of(cw, "the delete")
    entry = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="From a deleted message", source=MODEL, turn_id="t",
        derived_from=(ref,),
    ).note  # fmt: skip
    with cw.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at)"
            " VALUES (?, ?, ?, ?)",
            (
                cw.ctx.owner_id,
                ref.removeprefix("event:"),
                by.removeprefix("event:"),
                to_text(cw.clock.now()),
            ),
        )
    assert notes.list(cw.ctx) == ()
    assert [h.op for h in notes.history(cw.ctx, entry.note_id)] == ["save", "erase"]
    assert notes.history(cw.ctx, entry.note_id)[0].after_text is None


def test_a_note_cannot_be_derived_from_a_source_that_is_already_erased(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw)
    erase(cw, ref)
    with pytest.raises(PaError) as caught:
        notes.save(
            cw.ctx, kind=NoteKind.NOTE, text="late", source=MODEL, turn_id="t", derived_from=(ref,)
        )
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_erasing_one_owners_source_leaves_another_owners_notes(
    cw: ChatWorld, tmp_path: Path
) -> None:
    notes = OwnerNotes(cw.store, cw.clock)
    mine = save_model(notes, cw, "Mine").note
    other_ctx = cw.other_ctx
    other_ref = f"event:{cw.say('theirs', ctx=other_ctx).event_id}"
    theirs = notes.save(
        other_ctx,
        kind=NoteKind.NOTE,
        text="Theirs",
        source=MODEL,
        turn_id="t",
        derived_from=(other_ref,),
    ).note
    erase_other = other_ref.removeprefix("event:")
    with cw.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (erase_other,)
        )
    assert [n.note_id for n in notes.list(cw.ctx)] == [mine.note_id]
    assert notes.list(other_ctx) == () and theirs.note_id


# --- rendering ------------------------------------------------------------------------------


def test_render_gives_profile_first_then_notes_whole_entries_and_a_coverage_line(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    notes.save(cw.ctx, kind=NoteKind.NOTE, text="Dentist is on Fridays", source=STATED, turn_id="t")
    notes.save(
        cw.ctx, kind=NoteKind.PROFILE, text="Prefers aisle seats", source=STATED, turn_id="t"
    )
    notes.save(cw.ctx, kind=NoteKind.PROFILE, text="Lives in Ghent", source=STATED, turn_id="t")
    rendered = notes.render_notes(cw.ctx, 2_000)
    assert rendered.text.splitlines() == [
        "Owner profile:",
        "- Lives in Ghent",  # most recently used first
        "- Prefers aisle seats",
        "Owner notes:",
        "- Dentist is on Fridays",
        "Coverage: profile 2/2, notes 1/1",
    ]
    assert rendered.complete is True


def test_render_drops_whole_entries_when_the_budget_is_short_and_says_how_many(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    for i in range(5):
        notes.save(
            cw.ctx,
            kind=NoteKind.NOTE,
            text=f"Entry number {i} " + "w" * 40,
            source=STATED,
            turn_id="t",
        )
        cw.clock.advance(timedelta(seconds=1))
    full = notes.render_notes(cw.ctx, 10_000)
    assert full.shown_notes == 5
    entry_cost = estimate_tokens("- Entry number 0 " + "w" * 40 + "\n")
    budget = (
        estimate_tokens("Owner notes:\n")
        + 3 * entry_cost
        + estimate_tokens("Coverage: profile 0/0, notes 5/5 (0 not shown)\n")
    )
    part = notes.render_notes(cw.ctx, budget)
    assert (part.shown_notes, part.total_notes) == (3, 5)
    lines = part.text.splitlines()
    assert lines[-1] == "Coverage: profile 0/0, notes 3/5 (2 not shown)"
    assert all(line.startswith(("- Entry number", "Owner notes:", "Coverage:")) for line in lines)
    assert all(line.endswith("w" * 40) for line in lines if line.startswith("- "))  # never cut
    assert "Entry number 4" in part.text and "Entry number 0" not in part.text  # newest kept
    assert part.complete is False


def test_a_budget_too_small_for_even_the_coverage_line_gives_nothing() -> None:
    rendered = render_entries([("a", STATED)], [("b", STATED)], 5)
    assert rendered.text == "" and (rendered.shown_profile, rendered.shown_notes) == (0, 0)
    assert (rendered.total_profile, rendered.total_notes) == (1, 1)


def test_an_entry_that_does_not_fit_stops_its_list_so_a_shorter_one_cannot_jump_the_queue() -> None:
    entries = [(text, STATED) for text in ("short one", "x" * 200, "tiny")]
    rendered = render_entries([], entries, 120)
    assert rendered.shown_notes == 1
    assert "tiny" not in rendered.text and "x" * 200 not in rendered.text


def test_an_empty_store_still_states_its_coverage(cw: ChatWorld, notes: OwnerNotes) -> None:
    assert notes.render_notes(cw.ctx, 500).text == "Coverage: profile 0/0, notes 0/0"


def test_the_token_counter_is_injectable(cw: ChatWorld, notes: OwnerNotes) -> None:
    notes.save(cw.ctx, kind=NoteKind.NOTE, text="Counted", source=STATED, turn_id="t")
    cheap = notes.render_notes(cw.ctx, 12, count_tokens=lambda text: text.count("\n") + 1)
    assert cheap.shown_notes == 1
    dear = notes.render_notes(cw.ctx, 12, count_tokens=lambda text: 100)
    assert dear.text == ""


def test_touching_a_note_moves_it_to_the_front_of_the_rendering(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    old = notes.save(cw.ctx, kind=NoteKind.NOTE, text="Older", source=STATED, turn_id="t").note
    cw.clock.advance(timedelta(minutes=1))
    notes.save(cw.ctx, kind=NoteKind.NOTE, text="Newer", source=STATED, turn_id="t")
    assert notes.render_notes(cw.ctx, 500).text.splitlines()[1] == "- Newer"
    cw.clock.advance(timedelta(minutes=1))
    notes.touch(cw.ctx, [old.note_id])
    assert notes.render_notes(cw.ctx, 500).text.splitlines()[1] == "- Older"


# --- a reply that cited a note ----------------------------------------------------------------


def test_a_reply_that_cited_a_note_is_not_replayed_once_the_note_is_forgotten_or_erased(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "Prefers aisle seats").note
    ref = f"note:{entry.note_id}"
    assert cw.log.live_cited(cw.ctx, (ref,)) is True
    turn = cw.say("Which seat do I like?")
    reply = cw.log.record_reply(cw.ctx, turn, "You prefer aisle seats.", cited=(ref,))
    assert reply is not None

    notes.forget(cw.ctx, entry.note_id, turn_id="turn_x")

    assert cw.log.live_cited(cw.ctx, (ref,)) is False
    with cw.store.db.reader() as conn:
        row = conn.execute(
            "SELECT text, cited_json, plan_json FROM conversation_turns WHERE role = 'assistant'"
        ).fetchone()
    assert (row["text"], row["cited_json"]) == ("[erased]", "[]")  # the sentence is gone too
    assert "aisle" not in row["text"]


def test_a_note_erased_with_its_source_takes_the_reply_that_cited_it(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw, "I am left-handed")
    entry = notes.save(
        cw.ctx,
        kind=NoteKind.NOTE,
        text="Left-handed",
        source=MODEL,
        turn_id="t",
        derived_from=(ref,),
    ).note
    turn = cw.say("Which hand?")
    cw.log.record_reply(cw.ctx, turn, "Left.", cited=(f"note:{entry.note_id}",))
    erase(cw, ref)
    assert cw.log.live_cited(cw.ctx, (f"note:{entry.note_id}",)) is False
    with cw.store.db.reader() as conn:
        text = conn.execute(
            "SELECT text FROM conversation_turns WHERE role = 'assistant'"
        ).fetchone()["text"]
    assert text == "[erased]"


def test_a_reference_of_a_kind_this_code_does_not_know_fails_closed(cw: ChatWorld) -> None:
    """A kind `live_cited` cannot check is not live (the old meaning), and no writer may store
    one, so only a row written by other code can ever reach that branch."""
    assert cw.log.live_cited(cw.ctx, ("widget:123",)) is False
    assert cw.log.live_cited(cw.ctx, ("no-colon",)) is False
    turn = cw.say("Anything?")
    for bad in ("widget:123", "no-colon", "Event:evt_1", ":x"):
        with pytest.raises(PaError) as caught:
            cw.log.record_reply(cw.ctx, turn, "A reply.", cited=(bad,))
        assert caught.value.category is ErrorCategory.INVALID_INPUT, bad
    assert count_replies(cw) == 0
    ok = cw.log.record_reply(
        cw.ctx,
        turn,
        "A reply.",
        cited=("event:evt_x", "obligation:o", "fact:f", "note:n", "reference:host.example/page"),
    )
    assert ok is not None and count_replies(cw) == 1


def count_replies(cw: ChatWorld) -> int:
    with cw.store.db.reader() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM conversation_turns WHERE role = 'assistant'"
        ).fetchone()[0]


def test_the_exchange_writer_refuses_an_unknown_kind_too(cw: ChatWorld) -> None:
    import inspect

    from pa.memory.conversation import CITED_KINDS

    assert {"event", "obligation", "fact", "note", "reference", "mcp_call"} == CITED_KINDS
    writers = [
        name
        for name, member in inspect.getmembers(type(cw.log), inspect.isfunction)
        if "cited" in inspect.signature(member).parameters
    ]
    # Audit4-20 removed the exchange recorder; any writer added later must share the check too.
    assert "record_reply" in writers
    for name in writers:
        source = inspect.getsource(getattr(type(cw.log), name))
        assert "check_cited(" in source, name


# --- fix round: B1, S3, S4 and bounded history ------------------------------------------------


def history_blob(cw: ChatWorld) -> str:
    with cw.store.db.reader() as conn:
        return " ".join(
            str(tuple(r)) for r in conn.execute("SELECT * FROM owner_note_history")
        ).lower()


def derivation_rows(cw: ChatWorld) -> int:
    with cw.store.db.reader() as conn:
        return conn.execute("SELECT COUNT(*) FROM owner_note_derivations").fetchone()[0]


def test_forgetting_a_note_and_then_erasing_its_source_leaves_no_text_in_the_history(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw, "I take warfarin")
    entry = notes.save(
        cw.ctx, kind=NoteKind.PROFILE, text="Takes warfarin", source=MODEL, turn_id="t",
        derived_from=(ref,),
    ).note  # fmt: skip
    notes.update(
        cw.ctx, entry.note_id, text="Takes warfarin daily", turn_id="t2", source=MODEL,
        derived_from=(ref,),
    )  # fmt: skip
    notes.forget(cw.ctx, entry.note_id, turn_id="t3")  # the owner took it back first
    assert "warfarin" not in history_blob(cw)  # forgetting scrubs the text at once
    assert notes.list(cw.ctx) == () and derivation_rows(cw) == 1  # and the source link survived

    erase(cw, ref)

    assert "warfarin" not in history_blob(cw)
    assert [h.op for h in notes.history(cw.ctx, entry.note_id)] == ["save", "update", "forget"]
    assert all(h.before_text is None and h.after_text is None for h in notes.history(cw.ctx))
    assert derivation_rows(cw) == 0


def test_an_evicted_note_loses_its_history_text_when_its_source_is_erased(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref = source_of(cw, "my pin code is the secret")
    victim = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Secretword " + "v" * 250, source=MODEL, turn_id="t",
        derived_from=(ref,),
    ).note  # fmt: skip
    for i in range(1, 9):  # fills the list; the oldest model entry (the victim) is evicted
        cw.clock.advance(timedelta(seconds=1))
        save_model(notes, cw, statement(i))
    assert victim.note_id not in {n.note_id for n in notes.list(cw.ctx)}
    assert "secretword" not in history_blob(cw)  # eviction already scrubbed it (D4.19e)

    erase(cw, ref)

    assert "secretword" not in history_blob(cw)
    assert [h.op for h in notes.history(cw.ctx, victim.note_id)] == ["save", "evict"]
    assert notes.history(cw.ctx, victim.note_id)[-1].before_text is None


def test_retracting_the_source_of_a_forgotten_note_scrubs_it_too(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    ref, by = source_of(cw, "old news"), source_of(cw, "the delete")
    entry = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Quietword fact", source=MODEL, turn_id="t",
        derived_from=(ref,),
    ).note  # fmt: skip
    notes.forget(cw.ctx, entry.note_id, turn_id="t2")
    with cw.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (cw.ctx.owner_id, ref.removeprefix("event:"), by.removeprefix("event:"),
             to_text(cw.clock.now())),
        )  # fmt: skip
    assert "quietword" not in history_blob(cw) and derivation_rows(cw) == 0


def test_erasing_one_of_two_sources_scrubs_the_forgotten_note_and_both_derivation_rows(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    first, second = source_of(cw, "one"), source_of(cw, "two")
    entry = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Twinword fact", source=MODEL, turn_id="t",
        derived_from=(first, second),
    ).note  # fmt: skip
    notes.forget(cw.ctx, entry.note_id, turn_id="t2")
    erase(cw, second)
    assert "twinword" not in history_blob(cw) and derivation_rows(cw) == 0


def test_a_note_still_alive_keeps_its_derivations_when_another_note_is_pruned(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    keep = save_model(notes, cw, "Stays alive").note
    gone = save_model(notes, cw, "Goes away").note
    notes.forget(cw.ctx, gone.note_id, turn_id="t")
    assert len(notes.sources_of(cw.ctx, keep.note_id)) == 1
    assert len(notes.sources_of(cw.ctx, gone.note_id)) == 1


def test_history_is_bounded_per_note_and_the_oldest_text_goes(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    from pa.memory.notes import HISTORY_PER_NOTE

    entry = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="version 0 first", source=STATED, turn_id="t"
    ).note
    for i in range(1, HISTORY_PER_NOTE + 6):
        notes.update(cw.ctx, entry.note_id, text=f"version {i}", turn_id="t", source=STATED)
    rows_ = notes.history(cw.ctx, entry.note_id)
    assert len(rows_) == HISTORY_PER_NOTE
    assert rows_[-1].after_text == f"version {HISTORY_PER_NOTE + 5}"
    assert "version 0 first" not in history_blob(cw)


def test_history_is_bounded_per_owner_and_orphan_derivations_go_with_it(
    cw: ChatWorld, notes: OwnerNotes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.memory.notes as notes_module

    monkeypatch.setattr(notes_module, "HISTORY_PER_OWNER", 5)
    first = save_model(notes, cw, "Forgotten early").note
    notes.forget(cw.ctx, first.note_id, turn_id="t")
    assert len(notes.sources_of(cw.ctx, first.note_id)) == 1
    for i in range(6):  # churn pushes the early rows out
        entry = notes.save(
            cw.ctx, kind=NoteKind.NOTE, text=f"churn {i}", source=STATED, turn_id="t"
        ).note
        notes.forget(cw.ctx, entry.note_id, turn_id="t")
    assert len(notes.history(cw.ctx)) == 5
    assert notes.history(cw.ctx, first.note_id) == ()
    assert notes.sources_of(cw.ctx, first.note_id) == ()  # nothing left to scrub: row gone too


def test_a_model_update_keeps_an_owner_stated_note_pinned_and_needs_its_source(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    """D4.19d: John may correct a pinned note when the owner says so; the pin stays."""
    stated = notes.save(
        cw.ctx, kind=NoteKind.NOTE, text="Owner wrote this", source=STATED, turn_id="t"
    ).note
    with pytest.raises(PaError) as caught:  # a model edit with no message behind it
        notes.update(cw.ctx, stated.note_id, text="Model wrote this", turn_id="t2", source=MODEL)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert notes.list(cw.ctx)[0].text == "Owner wrote this"

    notes.update(
        cw.ctx, stated.note_id, text="Model wrote this", turn_id="t2", source=MODEL,
        derived_from=(source_of(cw, "change it"),),
    )  # fmt: skip
    kept = notes.list(cw.ctx)[0]
    assert kept.source is STATED and kept.text == "Model wrote this"

    for i in range(1, 12):  # still never evicted
        cw.clock.advance(timedelta(seconds=1))
        save_model(notes, cw, statement(i))
    assert stated.note_id in {n.note_id for n in notes.list(cw.ctx)}


def test_an_owner_update_promotes_a_note_so_eviction_spares_it(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    entry = save_model(notes, cw, "Model wrote this").note
    notes.update(cw.ctx, entry.note_id, text="Owner confirmed this", turn_id="t2", source=STATED)
    assert notes.list(cw.ctx)[0].source is STATED
    for i in range(1, 12):
        cw.clock.advance(timedelta(seconds=1))
        save_model(notes, cw, statement(i))
    assert entry.note_id in {n.note_id for n in notes.list(cw.ctx)}


def test_render_says_whether_any_shown_entry_was_written_by_the_model(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    notes.save(cw.ctx, kind=NoteKind.PROFILE, text="Owner stated", source=STATED, turn_id="t")
    clean = notes.render_notes(cw.ctx, 2_000)
    assert clean.has_model_written is False and clean.complete
    cw.clock.advance(timedelta(seconds=5))
    save_model(notes, cw, "Model wrote this")
    tainted = notes.render_notes(cw.ctx, 2_000)
    assert tainted.has_model_written is True
    # An entry that is not shown does not taint the turn that did not show it.
    only_the_profile = notes.render_notes(cw.ctx, 60)
    assert only_the_profile.shown_notes == 0 and only_the_profile.has_model_written is False


# --- the chat digest lines (D3.21, kind `info`) -------------------------------------------------


def digest_line(cw: ChatWorld, notes: OwnerNotes, text: str, *, key: str | None = None):
    return notes.save(
        cw.ctx,
        kind=NoteKind.INFO,
        text=text,
        source=NoteSource.CHAT_DIGEST,
        turn_id="digest:w1",
        key=key,
        derived_from=(source_of(cw, f"said: {text}"[:80]),),
    )


def test_digest_lines_are_not_the_owners_lists_and_never_reach_a_prompt(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    digest_line(cw, notes, "person|Ana|family||")
    notes.save(cw.ctx, kind=NoteKind.NOTE, text="Likes tea", source=STATED, turn_id="t1")

    assert [n.text for n in notes.list(cw.ctx)] == ["Likes tea"]  # the default view
    assert [n.text for n in notes.list(cw.ctx, NoteKind.INFO)] == ["person|Ana|family||"]
    rendered = notes.render_notes(cw.ctx, 500)
    assert "Ana" not in rendered.text and rendered.total_notes == 1


def test_a_digest_line_needs_a_source_and_only_a_worker_or_owner_context_writes_one(
    cw: ChatWorld, notes: OwnerNotes
) -> None:
    with pytest.raises(PaError) as caught:
        notes.save(cw.ctx, kind=NoteKind.INFO, text="x", source=NoteSource.CHAT_DIGEST, turn_id="d")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    bad = issue_trusted_context(cw.ctx.owner_id, TrustedChannel.FIXTURE, RuntimeMode.PERSONAL)
    with pytest.raises(PaError) as refused:
        notes.save(
            bad,
            kind=NoteKind.INFO,
            text="x",
            source=NoteSource.CHAT_DIGEST,
            turn_id="d",
            derived_from=(source_of(cw),),
        )
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_full_digest_makes_room_with_its_own_oldest_lines_and_never_touches_the_notes(
    cw: ChatWorld, notes: OwnerNotes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CAPS, NoteKind.INFO, 600)
    kept = notes.save(cw.ctx, kind=NoteKind.NOTE, text=statement(0), source=STATED, turn_id="t1")
    first = digest_line(cw, notes, statement(1))
    cw.clock.advance(timedelta(seconds=5))
    digest_line(cw, notes, statement(2))
    cw.clock.advance(timedelta(seconds=5))

    change = digest_line(cw, notes, statement(3))  # 3 x 270 > 600: the oldest line goes

    assert [n.note_id for n in change.evicted] == [first.note.note_id]
    assert [n.note_id for n in notes.list(cw.ctx)] == [kept.note.note_id]
