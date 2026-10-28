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

from pa.core.models import FactAuthority
from pa.db.retention import erase_event_body
from pa.memory.chunk_index import MemoryEntry
from pa.memory.memory_index import MemoryKind, MemoryRecord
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

    assert [r.ref for r in found] == ["profile:people"]
    assert found[0].kind is MemoryKind.PROFILE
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
    w.chunks.index_memory(
        w.ctx,
        [
            MemoryEntry(f"fact:{old}", "fact", ("Dentist Silva location Rua Synthetic 12",), T0),
            MemoryEntry(f"fact:{gone}", "fact", ("Physio Costa location Praca Synthetic 3",), T0),
        ],
    )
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
