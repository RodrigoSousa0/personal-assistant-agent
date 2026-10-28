"""The dense lane at scale (D4.14b, audit item 5): ids before blobs, the time range pushed into
the chunk index, a per-generation vector cache intersected with the SQL scope on every query.

The chunks are written straight into the tables (events, bodies, chunks, vectors) because chunking
fifty thousand messages through the public intake takes minutes; the queries under test are the
real `hybrid_search`. Every fixture is synthetic."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from pa.memory import chunk_index, dense
from pa.memory.chunk_index import ChunkIndex, ChunkQuery, DegradedReason, _scope_sql
from pa.memory.chunks import CHUNKER_VERSION, Corpus
from pa.memory.dense import DenseIndex, FakeEmbedder, VectorCache
from tests.integration.test_dense_lane import (
    CHAT,
    LATER,
    OTHER_CHAT,
    OWNER,
    T0,
    World,
    ctx,
)

DIMENSION = 768
QUESTION = "who looks after my teeth"
PLANTED_TEXT = "synthetic planted note without the question words"
_ISO = "%Y-%m-%dT%H:%M:%S.%fZ"


def make_world(tmp_path: Path) -> World:
    store = open_store(tmp_path / "scale.db")
    embedder = FakeEmbedder(dimension=DIMENSION)
    dense_index = DenseIndex(store, embedder)
    world = World(store, ChunkIndex(store, dense_index, embed_on_index=False), dense_index)
    world.connection(CHAT)
    world.connection(OTHER_CHAT)
    return world


def seed(
    world: World,
    count: int,
    *,
    planted: int | None = 0,
    connection: ConnectionId = CHAT,
    first: int = 0,
) -> list[str]:
    """`count` personal chunks, one per message, one second apart from T0, each with a random unit
    vector; the chunk at position `planted` has exactly the vector of QUESTION. Returns the
    chunk IDs in position order."""
    embedder = world.dense.embedder
    assert isinstance(embedder, FakeEmbedder)
    identity = embedder.identity()
    question = embedder.embed_query(QUESTION)
    question = question / np.linalg.norm(question)
    rng = np.random.default_rng(7 + first)
    vectors = rng.standard_normal((count, DIMENSION)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    if planted is not None:
        vectors[planted] = question
    ids: list[str] = []
    bodies, events, chunks, stored = [], [], [], []
    for n in range(first, first + count):
        at = (T0 + timedelta(seconds=n)).strftime(_ISO)
        text = (
            f"{PLANTED_TEXT} {first}"
            if n - first == planted
            else f"synthetic message {n} about topic{n % 40}"
        )
        digest = content_hash(text)
        event_id = f"event_scale_{n:06d}"
        chunk_id = f"chk_scale_{n:06d}"
        ids.append(chunk_id)
        bodies.append((OWNER, digest, text))
        anchor = (
            '{"precision":"instant","provenance":"provider_timestamp",'
            f'"at":"{at}","zone":"Europe/Brussels"}}'
        )
        events.append(
            (
                event_id,
                OWNER,
                connection,
                1,
                f"object_scale_{n:06d}",
                "r1",
                "provider_ordered",
                "message",
                "synthetic_principal",
                "synthetic_thread",
                anchor,
                at,
                digest,
                "retained",
            )
        )
        chunks.append(
            (
                chunk_id,
                OWNER,
                "personal",
                "whatsapp",
                event_id,
                event_id,
                connection,
                1,
                0,
                0,
                len(text),
                "chat 00000000 | synthetic",
                text,
                content_hash(text),
                8,
                "[]",
                CHUNKER_VERSION,
                at,
            )
        )
    with world.store.writer.transaction() as conn:
        generation = conn.execute(
            "SELECT generation_id FROM vector_generations WHERE owner_id=?", (OWNER,)
        ).fetchone()
        if generation is None:
            generation_id = conn.execute(
                "INSERT INTO vector_generations (owner_id, model, model_digest, dimension, "
                "prefix_scheme, chunker_version, state, created_at, completed_at) "
                "VALUES (?,?,?,?,?,?,'complete',?,?)",
                (
                    OWNER,
                    identity.model,
                    identity.digest,
                    identity.dimension,
                    identity.prefix_scheme,
                    CHUNKER_VERSION,
                    "2026-10-23T10:00:00.000000Z",
                    "2026-10-23T10:00:00.000000Z",
                ),
            ).lastrowid
        else:
            generation_id = generation[0]
        conn.executemany(
            "INSERT OR IGNORE INTO source_bodies (owner_id, content_hash, body) VALUES (?,?,?)",
            bodies,
        )
        conn.executemany(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation, "
            "provider_id, revision, revision_authority, event_kind, provider_principal, "
            "resource_id, anchor_json, observed_at, content_hash, retention) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            events,
        )
        conn.executemany(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref, "
            "event_id, connection_id, connection_generation, ordinal, span_start, span_end, "
            "header, text, content_hash, lexical_length, scan_flags, chunker_version, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            chunks,
        )
        for position, chunk in enumerate(chunks):
            stored.append(
                (
                    generation_id,
                    chunk[0],
                    OWNER,
                    chunk[13],
                    vectors[position].astype("<f4").tobytes(),
                )
            )
        conn.executemany(
            "INSERT INTO chunk_vectors (generation_id, chunk_id, owner_id, content_hash, vector) "
            "VALUES (?,?,?,?,?)",
            stored,
        )
    return ids


@pytest.fixture
def small(tmp_path: Path) -> Iterator[World]:
    world = make_world(tmp_path)
    yield world
    world.store.close()


def test_the_oldest_of_fifty_thousand_chunks_is_a_dense_hit_without_a_cap_in_bounded_time(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    try:
        ids = seed(world, 50_000, planted=0)

        started = time.perf_counter()
        cold = world.search(QUESTION)
        cold_seconds = time.perf_counter() - started
        started = time.perf_counter()
        warm = world.search(QUESTION)
        warm_seconds = time.perf_counter() - started

        for result in (cold, warm):
            assert result.dense_chunk_ids[0] == ids[0]
            assert DegradedReason.DENSE_SCAN_CAPPED not in result.degraded_reasons
            assert DegradedReason.MISSING_VECTORS not in result.degraded_reasons
            assert result.scoped_chunks == 50_000
        assert warm.dense_chunk_ids == cold.dense_chunk_ids
        # Generous: a laptop does the warm query in well under a second; a shared CI core in
        # a few. Before the cache a query scanned the newest 8,192 and spent seconds in SQL.
        assert cold_seconds < 60
        assert warm_seconds < 5
    finally:
        world.store.close()


def test_the_second_query_reads_no_vector_from_the_database(
    small: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(small, 300)
    loads: list[int] = []
    original = VectorCache._load

    def counting(conn, owner_id, generation, dimension, entry, chunk_ids, wanted):  # type: ignore[no-untyped-def]  # wraps a staticmethod of the code under test
        loads.append(len(chunk_ids))
        return original(conn, owner_id, generation, dimension, entry, chunk_ids, wanted)

    monkeypatch.setattr(VectorCache, "_load", staticmethod(counting))

    small.search(QUESTION)
    assert sum(loads) == 300
    loads.clear()
    small.search(QUESTION)

    assert loads == []


def test_only_the_new_chunks_are_loaded_when_more_arrive(
    small: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(small, 100, planted=None)
    small.search(QUESTION)
    seed(small, 5, planted=0, first=1000)
    loads: list[int] = []
    original = VectorCache._load

    def counting(conn, owner_id, generation, dimension, entry, chunk_ids, wanted):  # type: ignore[no-untyped-def]  # wraps a staticmethod of the code under test
        loads.append(len(chunk_ids))
        return original(conn, owner_id, generation, dimension, entry, chunk_ids, wanted)

    monkeypatch.setattr(VectorCache, "_load", staticmethod(counting))

    result = small.search(QUESTION)

    assert loads == [5]
    assert result.dense_chunk_ids[0] == "chk_scale_001000"


def test_an_erased_chunk_is_gone_from_the_hits_at_once_and_from_the_cache(small: World) -> None:
    ids = seed(small, 200, planted=3)
    warm = small.search(QUESTION)
    assert warm.dense_chunk_ids[0] == ids[3]
    generation = warm.generation_id
    assert generation is not None
    assert small.dense.vectors.cached(OWNER, generation) == 200

    erase_event_body(small.store, ctx(), "event_scale_000003")  # type: ignore[arg-type]  # synthetic event ID literal

    after = small.search(QUESTION)
    assert ids[3] not in after.dense_chunk_ids
    assert ids[3] not in [hit.chunk_id for hit in after.hits]
    assert small.dense.vectors.cached(OWNER, generation) == 199


def test_a_retracted_chunk_is_gone_from_the_hits_at_once(small: World) -> None:
    ids = seed(small, 120, planted=5)
    assert small.search(QUESTION).dense_chunk_ids[0] == ids[5]

    with small.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id, "
            "retracted_at) VALUES (?,?,?,?)",
            (OWNER, "event_scale_000005", "event_scale_000006", "2026-10-23T11:00:00.000000Z"),
        )

    assert ids[5] not in small.search(QUESTION).dense_chunk_ids


def test_a_warm_cache_never_widens_the_scope(small: World) -> None:
    ids = seed(small, 100, planted=2)
    elsewhere = seed(small, 3, planted=0, connection=OTHER_CHAT, first=5000)
    everything = small.search(QUESTION)
    assert {ids[2], elsewhere[0]} <= set(everything.dense_chunk_ids[:2])

    narrowed = small.search(QUESTION, connection_ids=(CHAT,))
    assert elsewhere[0] not in narrowed.dense_chunk_ids
    assert narrowed.dense_chunk_ids[0] == ids[2]

    early = small.search(QUESTION, cutoff=T0 + timedelta(seconds=1), now=LATER)
    assert ids[2] not in early.dense_chunk_ids

    late = small.search(QUESTION, since=T0 + timedelta(seconds=50), cutoff=LATER)
    assert ids[2] not in late.dense_chunk_ids
    assert set(late.dense_chunk_ids) <= {*ids[50:], *elsewhere}


def test_the_time_range_prunes_by_the_created_at_index(small: World) -> None:
    seed(small, 400, planted=None)
    scope, params = _scope_sql(
        ctx(),
        ChunkQuery(
            corpora=(Corpus.PERSONAL,),
            query="synthetic",
            cutoff=T0 + timedelta(seconds=300),
            now=LATER,
            since=T0 + timedelta(seconds=200),
        ),
    )
    assert "c.created_at<=?" in scope
    assert "c.created_at>=?" in scope
    with small.store.db.reader() as conn:
        plan = " ".join(
            row[3]
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT c.chunk_id FROM retrieval_chunks c "  # noqa: S608 - test: code-owned scope text
                "LEFT JOIN source_events e ON e.owner_id=c.owner_id AND e.event_id=c.event_id "
                "LEFT JOIN connections k ON k.owner_id=c.owner_id "
                f"AND k.connection_id=c.connection_id {scope}",
                params,
            )
        )
    assert "retrieval_chunks_scope" in plan
    assert "created_at" in plan


def test_a_vector_of_older_text_is_not_used_after_the_cache_is_warm(small: World) -> None:
    ids = seed(small, 50, planted=1)
    assert small.search(QUESTION).dense_chunk_ids[0] == ids[1]
    with small.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER retrieval_chunks_fts_update")
        conn.execute(
            "UPDATE retrieval_chunks SET content_hash=? WHERE chunk_id=?",
            (content_hash("edited later"), ids[1]),
        )

    result = small.search(QUESTION)

    assert ids[1] not in result.dense_chunk_ids
    assert DegradedReason.MISSING_VECTORS in result.degraded_reasons


def test_more_eligible_chunks_than_the_limit_are_scored_newest_first_and_reported(
    small: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = seed(small, 40, planted=0)
    monkeypatch.setattr(chunk_index, "DENSE_SCAN_LIMIT", 10)

    result = small.search(QUESTION)

    assert DegradedReason.DENSE_SCAN_CAPPED in result.degraded_reasons
    assert ids[0] not in result.dense_chunk_ids  # the oldest is the one a cap leaves out
    assert set(result.dense_chunk_ids) <= set(ids[30:])


def test_a_changed_embedder_starts_a_new_cache_entry(small: World) -> None:
    seed(small, 30)
    first = small.search(QUESTION)
    assert first.generation_id is not None
    assert small.dense.vectors.cached(OWNER, first.generation_id) == 30
    small.dense.vectors.clear()
    assert small.dense.vectors.cached(OWNER, first.generation_id) == 0
    again = small.search(QUESTION)
    assert again.dense_chunk_ids == first.dense_chunk_ids


def test_the_cache_holds_at_least_the_audit_scale() -> None:
    assert dense.MAX_CACHED_VECTORS >= 50_000
