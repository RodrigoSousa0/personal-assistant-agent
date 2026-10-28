"""D4.13 review: the candidate cap never lets an out-of-scope chunk take a slot.

The lexical lanes now pick their candidates per query word. These tests seed more common-word
matches than the cap, all newer than one in-scope chunk holding the rare word, and make every one
of them out of scope in one of four ways (retracted, erased, observed before `since`, on another
connection). The rare chunk must come back from each lane: the chunk index's lexical lane, the
hybrid search's lexical lane and the legacy whole-message OR fallback. The caps are lowered (20)
so the noise is 30 events instead of 600; the logic under test is the same. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.ids import EventId
from pa.core.models import RetrievalQuery
from pa.db.retention import erase_event_body
from pa.memory import dense, retrieval
from pa.memory.chunk_index import ChunkQuery
from pa.memory.chunks import Corpus
from pa.memory.retrieval import EvidenceRetriever
from tests.integration.test_dense_lane import (
    CHAT,
    LATER,
    MAIL,
    T0,
    World,
    build,
    ctx,
)

CAP = 20
NOISE = 30  # more than the cap
SINCE = T0 + timedelta(hours=1)
QUERY = "zebrafishneedle meeting"


@pytest.fixture(autouse=True)
def _small_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dense, "DEFAULT_DENSE_MIN_COSINE", -1.0)
    monkeypatch.setattr("pa.memory.chunk_index.SCAN_LIMIT", CAP)
    monkeypatch.setattr(retrieval, "CANDIDATE_LIMIT", CAP)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build(tmp_path)
    world.connection(MAIL)
    yield world
    world.store.close()


def seed(w: World, how: str) -> EventId:
    """One in-scope rare chunk, then NOISE newer chunks that are out of scope in way `how`."""
    rare = w.event("zebrafishneedle was agreed", observed=T0 + timedelta(hours=2))
    noise: list[EventId] = []
    for n in range(NOISE):
        noise.append(
            w.event(
                f"meeting number {n} about the garden",
                provider_id=f"noise_{n}",
                cid=MAIL if how == "other_connection" else CHAT,
                observed=T0 if how == "before_since" else T0 + timedelta(hours=3, minutes=n),
            )
        )
    if how == "retracted":
        for n in range(NOISE):
            w.retract(f"noise_{n}")
    elif how == "erased":
        for event_id in noise:
            assert erase_event_body(w.store, ctx(), event_id)
    w.indexed(rare, *noise)
    w.embed()
    return rare


def chunk_lane(w: World) -> list[EventId]:
    query = ChunkQuery.model_validate(
        {
            "corpora": (Corpus.PERSONAL,),
            "query": QUERY,
            "cutoff": LATER,
            "now": LATER,
            "connection_ids": (CHAT,),
            "since": SINCE,
        }
    )
    return [h.event_id for h in w.index.search(ctx(), query).hits if h.event_id]


def hybrid_lane(w: World) -> list[EventId]:
    found = w.search(QUERY, connection_ids=(CHAT,), since=SINCE)
    return [h.event_id for h in found.hits if h.event_id]


def legacy_lane(w: World) -> list[EventId]:
    found = EvidenceRetriever(w.store).search(
        ctx(),
        RetrievalQuery.model_validate(
            {"connection_ids": (CHAT,), "cutoff": LATER, "since": SINCE, "query": QUERY}
        ),
    )
    return [e.evidence.source_event_id for e in found.excerpts]


LANES: dict[str, Callable[[World], list[EventId]]] = {
    "chunk": chunk_lane,
    "hybrid": hybrid_lane,
    "legacy": legacy_lane,
}


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("how", ["retracted", "erased", "before_since", "other_connection"])
def test_out_of_scope_matches_never_take_a_candidate_slot(w: World, lane: str, how: str) -> None:
    rare = seed(w, how)

    assert LANES[lane](w) == [rare]


@pytest.mark.parametrize("lane", LANES)
def test_the_control_in_scope_noise_does_fill_the_cap(w: World, lane: str) -> None:
    """Without anything out of scope the same data has more matches than the cap (so the tests
    above are meaningful), and the rare chunk is still first."""
    rare = w.event("zebrafishneedle was agreed", observed=T0 + timedelta(hours=2))
    noise = [
        w.event(
            f"meeting number {n} about the garden",
            observed=T0 + timedelta(hours=3, minutes=n),
        )
        for n in range(NOISE)
    ]
    w.indexed(rare, *noise)
    w.embed()

    found = LANES[lane](w)

    assert found[0] == rare and len(found) > 1
