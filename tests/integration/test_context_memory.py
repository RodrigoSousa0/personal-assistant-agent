"""The context builder reads the fact slots a question points at (D4.14b).

The memory index chooses which slots to read; the slots are read, scoped and checked exactly like
the request's own (`FactService` and the support checks), so retrieval adds what the handoff did
not name and decides nothing about what a fact says. Every fixture is synthetic."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.agents.context_builder import MAX_FACT_SLOTS, ContextBuilder
from pa.core.models import ContextCondition, ContextRequest, FactQuery, FactQueryStatus
from pa.db.retention import erase_event_body
from tests.integration.memory_support import SRC, MemWorld, build_mem_world


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path)
    world.chat.clock.advance(timedelta(days=3))
    yield world
    world.store.close()


def request(w: MemWorld, trigger, query: str, *, fact_queries=()) -> ContextRequest:  # type: ignore[no-untyped-def]  # test helper
    return ContextRequest(
        condition=ContextCondition.B3,
        connection_ids=(SRC,),
        trigger_event_ids=(trigger,),
        cutoff=w.chat.clock.now(),
        valid_at=w.chat.clock.now(),
        history_query=query,
        fact_queries=fact_queries,
    )


def facts_of(w: MemWorld, req: ContextRequest, *, memory: bool = True):  # type: ignore[no-untyped-def]  # test helper
    builder = ContextBuilder(w.store, w.chat.clock, memory=w.memory if memory else None)
    return builder.build(w.ctx, req).facts


def seed(w: MemWorld):  # type: ignore[no-untyped-def]  # test helper
    note = w.message("Dentist Silva is at Rua Synthetic 12", key="dent")
    fact = w.fact(w.entity("Dentist Silva"), "location", "Rua Synthetic 12", note)
    trigger = w.message("Can you check the appointment?", key="trigger")
    w.memory.sync(w.ctx)
    return note, fact, trigger


def test_a_question_adds_the_slot_the_handoff_did_not_name(w: MemWorld) -> None:
    _, fact, trigger = seed(w)
    req = request(w, trigger, "who looks after my teeth?")

    with_memory = facts_of(w, req)
    without = facts_of(w, req, memory=False)

    assert without == ()
    assert [f.predicate for f in with_memory] == ["location"]
    assert with_memory[0].status is FactQueryStatus.SUPPORTED
    assert [a.fact_id for a in with_memory[0].assertions] == [fact]
    assert with_memory[0].assertions[0].value == "Rua Synthetic 12"


def test_a_slot_the_request_already_names_is_not_read_twice(w: MemWorld) -> None:
    _, fact, trigger = seed(w)
    with w.store.db.reader() as conn:
        row = conn.execute("SELECT subject_id FROM fact_changes WHERE fact_id=?", (fact,))
        subject_id = row.fetchone()[0]
    req = request(
        w,
        trigger,
        "who looks after my teeth?",
        fact_queries=(FactQuery(subject_id=subject_id, predicate="location"),),
    )

    assert [(f.subject_id, f.predicate) for f in facts_of(w, req)] == [(subject_id, "location")]


def test_an_erased_fact_adds_no_slot(w: MemWorld) -> None:
    note, _, trigger = seed(w)
    erase_event_body(w.store, w.ctx, note)

    assert facts_of(w, request(w, trigger, "who looks after my teeth?")) == ()


def test_the_added_slots_stay_inside_the_slot_limit(w: MemWorld) -> None:
    trigger = w.message("Can you check the appointment?", key="trigger")
    for n in range(MAX_FACT_SLOTS + 4):
        note = w.message(f"Dentist number {n} is at Rua Synthetic {n}", key=f"d{n}")
        w.fact(w.entity(f"Dentist {n}"), "location", f"Rua Synthetic {n}", note)
    w.memory.sync(w.ctx)

    found = facts_of(w, request(w, trigger, "dentist location"))

    assert 0 < len(found) <= MAX_FACT_SLOTS
