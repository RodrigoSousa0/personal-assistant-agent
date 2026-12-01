"""Typed memory as a retrieval source (D4.14b, owner decision of 28 October 2026).

Facts, obligations and the owner's profile lines are found by the same search that finds messages,
but a hit is an identity: the text the model sees is rendered from the live row after the owner,
validity, retraction and erasure checks. These tests prove selection (a paraphrase finds the
dentist), and the part that keeps the guarantees: a superseded, erased, retracted, out-of-scope or
not-yet-valid record is never served, even from a stale index entry. Every fixture is synthetic.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.models import FactAuthority
from pa.db.retention import erase_event_body
from pa.memory.chunk_index import MemoryEntry
from pa.memory.memory_index import MemoryIndex, MemoryKind, MemoryRecord
from pa.memory.owner_profile import OwnerProfile
from tests.integration.memory_support import (
    CONTROL_CONN,
    OTHER,
    SRC,
    T0,
    MemWorld,
    build_mem_world,
)

NOW = T0 + timedelta(days=2)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path)
    yield world
    world.store.close()


def plant(w: MemWorld, ref: str, text: str) -> None:
    """An index entry written behind the writer's back: what a missed trigger or an old race
    would leave. `index_memory` itself refuses to write a record it can see is dead."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
            " chunker_version, created_at) VALUES (?, ?, 'memory', 'fact', ?, 0, 0, ?,"
            " '[memory | fact]', ?, ?, 4, 1, ?)",
            (
                "chk_planted_" + ref.replace(":", "_"),
                w.ctx.owner_id,
                ref,
                len(text),
                text,
                content_hash(text),
                "2026-10-27T09:00:00.000000Z",
            ),
        )


def find(w: MemWorld, question: str, **kwargs: object) -> tuple[MemoryRecord, ...]:
    options: dict[str, object] = {"valid_at": NOW, "connection_ids": w.scope, "known_at": NOW}
    options.update(kwargs)
    return w.memory.search(w.ctx, question, **options)  # type: ignore[arg-type]  # test forwards keywords


def dentist(w: MemWorld) -> tuple[str, str]:
    """Dr Silva is the owner's dentist (a source-stated fact); returns (fact id, message id)."""
    message = w.message("Reminder: the dentist is Dr Silva at Rua Synthetic 12", key="dent")
    subject = w.entity("Dentist Silva")
    fact = w.fact(subject, "location", "Rua Synthetic 12", message)
    w.memory.sync(w.ctx)
    return str(fact), str(message)


# --- selection ----------------------------------------------------------------------------------


def test_a_paraphrased_question_finds_the_dentist_through_the_dense_lane(w: MemWorld) -> None:
    fact, _ = dentist(w)
    w.message("Unrelated: the car needs new tyres", key="car")
    w.fact(w.entity("Garage"), "location", "Rua Synthetic 99", w.message("Garage address", key="g"))
    w.memory.sync(w.ctx)

    found = find(w, "who looks after my teeth?")

    assert [r.ref for r in found][:1] == [f"fact:{fact}"]
    assert found[0].kind is MemoryKind.FACT
    assert found[0].label == "Dentist Silva" and found[0].text == "Rua Synthetic 12"
    assert found[0].predicate == "location"


def test_without_a_dense_lane_the_same_question_finds_nothing_but_the_words_do(
    tmp_path: Path,
) -> None:
    (tmp_path / "lex").mkdir()
    lexical = build_mem_world(tmp_path / "lex", dense=False)
    try:
        message = lexical.message("Reminder: the dentist is Dr Silva", key="dent")
        lexical.fact(lexical.entity("Dr Silva"), "location", "Rua Synthetic 12 dentist", message)
        lexical.memory.sync(lexical.ctx)

        assert find(lexical, "who looks after my teeth?") == ()
        assert [r.label for r in find(lexical, "where is the dentist")] == ["Dr Silva"]
    finally:
        lexical.store.close()


def test_an_obligation_is_found_by_its_title(w: MemWorld) -> None:
    message = w.message("Family: flights home for Christmas, please book", key="xmas")
    obligation = w.obligation("Book flights home for Christmas", message, key="xmas")
    w.memory.sync(w.ctx)

    found = find(w, "did anyone ask me to book a plane ticket?")

    assert [r.ref for r in found] == [f"obligation:{obligation}"]
    assert found[0].kind is MemoryKind.OBLIGATION
    assert found[0].obligation is not None and found[0].obligation.title.startswith("Book")
    assert found[0].supports == (message,)


def test_the_owner_profile_is_found_as_a_typed_profile_record(w: MemWorld) -> None:
    profile = OwnerProfile(
        w.store,
        w.chat.clock,
        w.chat.log,
        control_connection_id=CONTROL_CONN,
        owner_entity=w.chat.owner_entity,
    )
    turn = w.chat.say("my dentist is Dr Costa and my mother is called Ana")
    profile.record(
        w.ctx,
        turn.event_id,  # type: ignore[arg-type]  # the chat world returns the event id as text
        [("people", "dentist", "Dr Costa"), ("people", "mother", "Ana")],
    )
    w.memory.sync(w.ctx)

    found = find(w, "who looks after my teeth?", valid_at=w.chat.clock.now())

    assert len(found) == 1 and found[0].kind is MemoryKind.PROFILE
    assert found[0].ref.startswith("fact:")  # cited by the head fact that states the section
    assert found[0].label == "people"
    assert found[0].lines[0] == "dentist=Dr Costa"
    assert found[0].supports == (turn.event_id,)


# --- what is never served ------------------------------------------------------------------------


def test_a_superseded_fact_and_an_erased_fact_are_both_gone_at_once(w: MemWorld) -> None:
    old_message = w.message("Dentist Silva is at Rua Synthetic 12", key="old")
    new_message = w.message("Dentist Silva moved to Avenida Synthetic 7", key="new")
    erased_message = w.message("Physio Costa is at Praca Synthetic 3", key="erased")
    silva, costa = w.entity("Dentist Silva"), w.entity("Physio Costa")
    old = w.fact(silva, "location", "Rua Synthetic 12", old_message)
    w.fact(costa, "location", "Praca Synthetic 3", erased_message)
    w.memory.sync(w.ctx)
    assert {r.text for r in find(w, "where is the dentist")} >= {"Rua Synthetic 12"}

    w.fact(silva, "location", "Avenida Synthetic 7", new_message, supersedes=(old,), revision=1)
    erase_event_body(w.store, w.ctx, erased_message)

    # No sync in between: the triggers and the live checks alone must hide both.
    assert find(w, "where is the dentist") == ()
    assert find(w, "where is the physio") == ()
    texts = " ".join(text for _, text in w.memory_rows())
    assert "Rua Synthetic 12" not in texts and "Praca Synthetic 3" not in texts
    # The new value is found once the next sync has indexed it.
    w.memory.sync(w.ctx)
    assert [r.text for r in find(w, "where is the dentist")] == ["Avenida Synthetic 7"]


def test_a_stale_index_entry_cannot_serve_an_erased_or_superseded_value(w: MemWorld) -> None:
    old_message = w.message("Dentist Silva is at Rua Synthetic 12", key="old")
    erased_message = w.message("Physio Costa is at Praca Synthetic 3", key="erased")
    silva, costa = w.entity("Dentist Silva"), w.entity("Physio Costa")
    old = w.fact(silva, "location", "Rua Synthetic 12", old_message)
    gone = w.fact(costa, "location", "Praca Synthetic 3", erased_message)
    new = w.fact(
        silva,
        "location",
        "Avenida Synthetic 7",
        w.message("Dentist Silva moved to Avenida Synthetic 7", key="new"),
        supersedes=(old,),
        revision=1,
    )
    erase_event_body(w.store, w.ctx, erased_message)
    # An index that missed every trigger: put the dead entries back by hand.
    plant(w, f"fact:{old}", "Dentist Silva location Rua Synthetic 12")
    plant(w, f"fact:{gone}", "Physio Costa location Praca Synthetic 3")
    assert len(w.memory_rows()) == 2

    assert find(w, "where is the dentist Silva") == ()
    assert find(w, "where is the physio Costa") == ()
    # And the live fact is found once it is indexed.
    w.memory.sync(w.ctx)
    assert [r.ref for r in find(w, "where is the dentist Silva")] == [f"fact:{new}"]


def test_a_retracted_source_takes_its_fact_out_of_the_index_and_the_results(w: MemWorld) -> None:
    message = w.message("Dentist Silva is at Rua Synthetic 12", key="retract")
    w.fact(w.entity("Dentist Silva"), "location", "Rua Synthetic 12", message)
    w.memory.sync(w.ctx)
    assert find(w, "where is the dentist")

    w.retract(message)

    assert find(w, "where is the dentist") == ()
    assert w.memory_rows() == []  # the trigger removed the derived words with the retraction


def test_an_erased_message_removes_the_profile_line_and_the_obligation_words(w: MemWorld) -> None:
    profile = OwnerProfile(
        w.store,
        w.chat.clock,
        w.chat.log,
        control_connection_id=CONTROL_CONN,
        owner_entity=w.chat.owner_entity,
    )
    turn = w.chat.say("my dentist is Dr Costa")
    profile.record(w.ctx, turn.event_id, [("people", "dentist", "Dr Costa")])  # type: ignore[arg-type]
    source = w.message("Family: please book flights home for Christmas", key="xmas")
    w.obligation("Book flights home for Christmas", source, key="xmas")
    w.memory.sync(w.ctx)
    assert find(w, "dentist", valid_at=w.chat.clock.now())
    assert find(w, "flights home")

    erase_event_body(w.store, w.ctx, source)
    erase_event_body(w.store, w.ctx, turn.event_id)  # type: ignore[arg-type]

    assert find(w, "dentist", valid_at=w.chat.clock.now()) == ()
    assert find(w, "flights home") == ()
    texts = " ".join(text for _, text in w.memory_rows())
    assert "Dr Costa" not in texts and "flights" not in texts


def test_a_fact_is_served_only_while_it_is_valid(w: MemWorld) -> None:
    message = w.message("Dentist Silva is at Rua Synthetic 12 until March", key="window")
    w.fact(
        w.entity("Dentist Silva"),
        "location",
        "Rua Synthetic 12",
        message,
        start=T0 + timedelta(days=10),
        end=T0 + timedelta(days=20),
    )
    w.memory.sync(w.ctx)

    assert find(w, "where is the dentist", valid_at=T0 + timedelta(days=1)) == ()
    assert find(w, "where is the dentist", valid_at=T0 + timedelta(days=12))
    assert find(w, "where is the dentist", valid_at=T0 + timedelta(days=30)) == ()


def test_a_record_that_became_known_after_the_cutoff_is_not_served(w: MemWorld) -> None:
    w.chat.clock.advance(timedelta(days=1))
    message = w.message("Dentist Silva is at Rua Synthetic 12", key="late")
    w.fact(w.entity("Dentist Silva"), "location", "Rua Synthetic 12", message)
    w.memory.sync(w.ctx)

    assert find(w, "where is the dentist", known_at=T0) == ()
    assert find(w, "where is the dentist", known_at=T0 + timedelta(days=2))


def test_another_owners_records_are_never_found(w: MemWorld) -> None:
    other_message = w.message("Dentist Silva is at Rua Other 1", key="other", owner=OTHER)
    w.fact(
        w.entity("Dentist Silva", owner=OTHER),
        "location",
        "Rua Other 1",
        other_message,
        owner=OTHER,
    )
    w.memory.sync(w.chat.other_ctx)

    assert find(w, "where is the dentist") == ()
    mine, _ = dentist(w)
    assert [r.ref for r in find(w, "where is the dentist")] == [f"fact:{mine}"]
    assert all("Other" not in text for _, text in w.memory_rows())


def test_the_scope_of_connections_applies_to_a_fact_s_support(w: MemWorld) -> None:
    dentist(w)

    assert find(w, "where is the dentist", connection_ids=(CONTROL_CONN,)) == ()
    assert find(w, "where is the dentist", connection_ids=(SRC,))


def test_a_candidate_fact_is_not_indexed(w: MemWorld) -> None:
    message = w.message("Maybe the dentist is Dr Silva", key="maybe")
    w.fact(
        w.entity("Dr Silva"), "location", "Rua Synthetic 12", message,
        authority=FactAuthority.CANDIDATE,
    )  # fmt: skip

    report = w.memory.sync(w.ctx)

    assert report.indexed == 0 and w.memory_rows() == []


def test_johns_replies_are_never_indexed(w: MemWorld) -> None:
    turn = w.chat.say("where is my dentist")
    w.chat.log.record_reply(w.ctx, turn, "Your dentist is Dr Zorro at Rua Reply 1")
    dentist(w)

    assert all("Zorro" not in text and "Reply" not in text for _, text in w.memory_rows())
    assert all(ref.startswith(("fact:", "obligation:")) for ref, _ in w.memory_rows())


# --- keeping the index in step -------------------------------------------------------------------


def test_sync_is_idempotent_and_drops_what_is_no_longer_current(w: MemWorld) -> None:
    dentist(w)
    again = w.memory.sync(w.ctx)
    assert (again.indexed, again.unchanged, again.removed) == (0, 1, 0)

    # An entry for a record that does not exist: no trigger ever heard of it.
    w.chunks.index_memory(
        w.ctx, [MemoryEntry("fact:fact_ghost", "fact", ("ghost words",), T0)], complete=False
    )
    assert len(w.memory_rows()) == 2

    swept = w.memory.sync(w.ctx)
    assert swept.removed == 1 and len(w.memory_rows()) == 1


def test_a_malformed_reference_is_refused(w: MemWorld) -> None:
    from pa.core.results import PaError

    with pytest.raises(PaError):
        w.chunks.index_memory(w.ctx, [MemoryEntry("event:evt_1", "fact", ("words",), T0)])


def test_the_fact_slots_for_the_context_builder_are_the_fact_hits(w: MemWorld) -> None:
    dentist(w)
    other = w.message("Garage is at Rua Synthetic 99", key="garage")
    w.fact(w.entity("Garage"), "location", "Rua Synthetic 99", other)
    w.memory.sync(w.ctx)

    slots = w.memory.fact_slots(
        w.ctx, "who looks after my teeth?", valid_at=NOW, connection_ids=w.scope, known_at=NOW
    )

    assert [s.predicate for s in slots] == ["location"]
    assert slots[0].subject_id is not None


def test_an_empty_memory_index_costs_no_embedding_call(w: MemWorld) -> None:
    before = len(w.embedder.query_texts)

    assert find(w, "who looks after my teeth?") == ()

    assert len(w.embedder.query_texts) == before


def test_forgetting_the_connection_removes_the_words_of_what_it_supported(w: MemWorld) -> None:
    note = w.message("Dentist Silva is at Rua Synthetic 12", key="dent")
    w.fact(w.entity("Dentist Silva"), "location", "Rua Synthetic 12", note)
    flights = w.message("Family: please book flights home for Christmas", key="xmas")
    w.obligation("Book flights home for Christmas", flights, key="xmas")
    w.memory.sync(w.ctx)
    assert len(w.memory_rows()) == 2

    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state='forgotten' WHERE owner_id=? AND connection_id=?",
            (w.ctx.owner_id, SRC),
        )

    assert w.memory_rows() == []
    assert find(w, "dentist") == () and find(w, "flights home") == ()


def test_a_few_hundred_records_are_searched_quickly_and_the_right_one_is_found(
    tmp_path: Path,
) -> None:
    import time

    (tmp_path / "scale").mkdir()
    w = build_mem_world(tmp_path / "scale", dimension=2048)  # few hash collisions among fillers

    note = w.message("Records for the scale check", key="scale")
    for n in range(300):
        w.fact(w.entity(f"Place {n}"), "location", f"Street number {n}", note, key=f"scale-{n}")
    target = w.message("Dentist Silva is at Rua Synthetic 12", key="dent")
    wanted = w.fact(w.entity("Dentist Silva"), "location", "Rua Synthetic 12", target)
    report = w.memory.sync(w.ctx)
    assert report.indexed == 301

    started = time.perf_counter()
    found = find(w, "who looks after my teeth?")
    elapsed = time.perf_counter() - started

    assert f"fact:{wanted}" in [r.ref for r in found]  # among the leaders of 301 records
    assert elapsed < 3.0
    w.store.close()


# --- the sync/erase race, scope and support (D4.14b security review) -----------------------------


def derived_copies(w: MemWorld, word: str) -> tuple[int, int, int]:
    """(chunks, full-text hits, vectors) still holding `word` in the memory corpus."""
    with w.store.db.reader() as conn:
        chunks = conn.execute(
            "SELECT count(*) FROM retrieval_chunks WHERE corpus='memory' AND text LIKE ?",
            (f"%{word}%",),
        ).fetchone()[0]
        fts = conn.execute(
            "SELECT count(*) FROM retrieval_chunks_fts WHERE retrieval_chunks_fts MATCH ?",
            (word,),
        ).fetchone()[0]
        vectors = conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0]
    return chunks, fts, vectors


def test_an_erase_between_the_read_and_the_write_leaves_no_text_behind(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = w.message("Physio Costa is at Praca Synthetic 3", key="race")
    w.fact(w.entity("Physio Costa"), "location", "Praca Synthetic 3", note)
    real = w.memory._fact_entries  # pyright: ignore[reportPrivateUsage]

    def read_then_erase(ctx):  # type: ignore[no-untyped-def]  # wraps a private reader
        entries = real(ctx)  # sync has read the fact ...
        erase_event_body(w.store, w.ctx, note)  # ... the erase fires (its trigger finds no chunk)
        return entries

    monkeypatch.setattr(w.memory, "_fact_entries", read_then_erase)

    w.memory.sync(w.ctx)

    assert derived_copies(w, "Praca") == (0, 0, 0)
    assert w.memory_rows() == []


def test_a_supersession_between_the_read_and_the_write_leaves_no_text_behind(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_note = w.message("Dentist Silva is at Rua Synthetic 12", key="old")
    new_note = w.message("Dentist Silva moved to Avenida Synthetic 7", key="new")
    subject = w.entity("Dentist Silva")
    old = w.fact(subject, "location", "Rua Synthetic 12", old_note)
    real = w.memory._fact_entries  # pyright: ignore[reportPrivateUsage]

    def read_then_supersede(ctx):  # type: ignore[no-untyped-def]  # wraps a private reader
        entries = real(ctx)
        w.fact(subject, "location", "Avenida Synthetic 7", new_note, supersedes=(old,), revision=1)
        return entries

    monkeypatch.setattr(w.memory, "_fact_entries", read_then_supersede)

    w.memory.sync(w.ctx)

    assert derived_copies(w, "Rua")[:2] == (0, 0)


def test_a_redacted_obligation_between_the_read_and_the_write_leaves_no_text_behind(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = w.message("Family: please book flights home for Christmas", key="xmas")
    w.obligation("Book flights home for Christmas", source, key="xmas")
    real = w.memory._obligation_entries  # pyright: ignore[reportPrivateUsage]

    def read_then_erase(ctx):  # type: ignore[no-untyped-def]  # wraps a private reader
        entries = real(ctx)
        erase_event_body(w.store, w.ctx, source)
        return entries

    monkeypatch.setattr(w.memory, "_obligation_entries", read_then_erase)

    w.memory.sync(w.ctx)

    assert derived_copies(w, "flights")[:2] == (0, 0)


def test_the_sweep_checkpoints_when_it_removed_something(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = w.message("Physio Costa is at Praca Synthetic 3", key="swept")
    fact = w.fact(w.entity("Physio Costa"), "location", "Praca Synthetic 3", note)
    erase_event_body(w.store, w.ctx, note)
    plant(w, f"fact:{fact}", "Physio Costa location Praca Synthetic 3")  # a racing write's residue
    calls: list[int] = []
    original = w.store.writer.checkpoint
    monkeypatch.setattr(w.store.writer, "checkpoint", lambda: calls.append(1) or original())

    report = w.chunks.index_memory(w.ctx, [])  # not even a complete sync: the sweep runs anyway

    assert report.removed == 1 and w.memory_rows() == []
    assert calls
    assert derived_copies(w, "Praca") == (0, 0, 0)


def test_a_dead_record_is_not_written_at_all(w: MemWorld) -> None:
    note = w.message("Physio Costa is at Praca Synthetic 3", key="dead")
    fact = w.fact(w.entity("Physio Costa"), "location", "Praca Synthetic 3", note)
    erase_event_body(w.store, w.ctx, note)

    report = w.chunks.index_memory(
        w.ctx, [MemoryEntry(f"fact:{fact}", "fact", ("Physio Costa Praca",), T0)]
    )

    assert report.indexed == 0 and w.memory_rows() == []


def test_an_obligation_hit_respects_the_connection_scope(w: MemWorld) -> None:
    source = w.message("Family: please book flights home for Christmas", key="xmas")
    w.obligation("Book flights home for Christmas", source, key="xmas")
    w.memory.sync(w.ctx)

    assert find(w, "flights home", connection_ids=(SRC,))
    assert find(w, "flights home", connection_ids=(CONTROL_CONN,)) == ()


def test_a_profile_line_needs_the_owners_own_chat_message_as_support(w: MemWorld) -> None:
    third_party = w.message("Dr Zorro", key="zorro")
    # A profile-shaped owner fact whose support is a third party's message, not the owner's chat.
    w.fact(
        w.chat.owner_entity,
        "preference.profile.people",
        "dentist=Dr Zorro",
        third_party,
        authority=FactAuthority.OWNER,
    )

    report = w.memory.sync(w.ctx)

    assert report.indexed == 0 and w.memory_rows() == []
    # Even an entry that reached the index is not served as "you told me".
    w.chunks.index_memory(
        w.ctx,
        [MemoryEntry("fact:fact_unknown", "profile", ("people dentist Dr Zorro",), T0)],
    )
    assert find(w, "dentist") == ()


def test_a_profile_line_about_another_subject_is_refused_when_the_owner_entity_is_known(
    w: MemWorld,
) -> None:
    profile = OwnerProfile(
        w.store,
        w.chat.clock,
        w.chat.log,
        control_connection_id=CONTROL_CONN,
        owner_entity=w.chat.owner_entity,
    )
    turn = w.chat.say("my dentist is Dr Costa")
    profile.record(w.ctx, turn.event_id, [("people", "dentist", "Dr Costa")])  # type: ignore[arg-type]
    stranger = w.entity("Somebody Else")

    strict = MemoryIndex(w.store, w.chunks, w.chat.clock, owner_entity=stranger)
    right = MemoryIndex(w.store, w.chunks, w.chat.clock, owner_entity=w.chat.owner_entity)

    assert strict.sync(w.ctx).indexed == 0
    assert right.sync(w.ctx).indexed == 1
    now = w.chat.clock.now()
    assert strict.search(w.ctx, "dentist", valid_at=now, connection_ids=w.scope) == ()
    assert right.search(w.ctx, "dentist", valid_at=now, connection_ids=w.scope)


# --- DR1d: candidate rows cannot push a confirmed fact out of the index -------------------------


def test_thousands_of_newer_candidates_do_not_push_out_a_confirmed_preference(
    w: MemWorld,
) -> None:
    message = w.message("I prefer the window seat on every flight", key="pref")
    preference = w.fact(w.entity("Owner seat"), "location", "window seat on every flight", message)
    # 3,500 candidate rows, all newer than the preference, spread over slots (a slot holds at
    # most 256 mutation rows).
    support = w.message("Maybe the bill is due on the fifth", key="cand")
    for slot in range(14):
        subject = w.entity(f"Candidate subject {slot}")
        for n in range(250):
            w.fact(
                subject,
                "location",
                f"dia {n}",
                support,
                authority=FactAuthority.CANDIDATE,
                revision=n,
            )

    report = w.memory.sync(w.ctx)

    assert (f"fact:{preference}") in {ref for ref, _ in w.memory_rows()}
    assert report.indexed == 1
    assert [r.ref for r in find(w, "window seat")] == [f"fact:{preference}"]


def test_a_malformed_fact_payload_does_not_fail_the_sync(w: MemWorld) -> None:
    fact, _ = dentist(w)
    other = w.message("Garage is at Rua Synthetic 99", key="garage")
    w.fact(w.entity("Garage"), "location", "Rua Synthetic 99", other)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE fact_changes SET payload_json='{not json' WHERE predicate='location'"
            " AND fact_id<>?",
            (fact,),
        )

    report = w.memory.sync(w.ctx)

    assert report.indexed == 0 and f"fact:{fact}" in {ref for ref, _ in w.memory_rows()}


def _reader_opens_during_sync(w: MemWorld, monkeypatch: pytest.MonkeyPatch) -> int:
    opened = 0
    real = w.store.db.reader

    def counting():  # type: ignore[no-untyped-def]  # wraps a context manager factory
        nonlocal opened
        opened += 1
        return real()

    monkeypatch.setattr(w.store.db, "reader", counting)
    w.memory.sync(w.ctx)
    return opened


def test_the_sync_opens_a_constant_number_of_readers_however_many_records_it_indexes(
    w: MemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(first: int, last: int) -> None:
        for i in range(first, last):
            m = w.message(f"Note {i} about garage {i}", key=f"g{i}")
            w.fact(w.entity(f"Garage {i}"), "location", f"Rua Synthetic {i}", m)
            w.obligation(f"Book thing {i}", m, key=f"o{i}")

    add(0, 1)
    few = _reader_opens_during_sync(w, monkeypatch)
    add(1, 7)
    many = _reader_opens_during_sync(w, monkeypatch)

    assert many == few  # the count no longer grows with the entries
