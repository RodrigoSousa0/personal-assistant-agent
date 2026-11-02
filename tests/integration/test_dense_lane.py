"""The dense lane, index generations and fused search against the real synthetic SQLite store
(D4.9, AD-26).

Acceptance items 1 to 4 live here: vectors per generation (1), scope filters before ranking in both
lanes, proved with an adversarial embedder that makes every chunk a perfect match (2), RRF with
pinned exact IDs and a lane failure that degrades instead of failing (3), and erasure and
retraction taking the vectors away (4). Every fixture is synthetic.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from numpy.typing import NDArray

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory import chunk_index, dense
from pa.memory.chunk_index import (
    ChunkIndex,
    ChunkQuery,
    DegradedReason,
    HybridSearchResult,
    TextItem,
)
from pa.memory.chunks import CHUNKER_VERSION, Corpus
from pa.memory.dense import MAX_FAULT_CALLS, DenseIndex, EmbedderIdentity, FakeEmbedder

T0 = datetime(2026, 10, 23, 10, tzinfo=UTC)
LATER = T0 + timedelta(days=1)
# 4,000 chunks: about 1,400 ticks of 1,000 VM steps now, about 13,000 with the batch re-scan.
BACKFILL_STEP_BOUND = 5000
OWNER = OwnerId("synthetic_owner")
OTHER = OwnerId("synthetic_other")
CHAT = ConnectionId("conn_chat")
MAIL = ConnectionId("conn_mail")
OTHER_CHAT = ConnectionId("conn_other_chat")
Vector = NDArray[np.float32]


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


class SameVectorEmbedder:
    """Adversarial: every document and every query is the same vector, so every chunk in the
    database is a perfect cosine match for every query. Whatever the dense lane returns is then
    decided by the scope filters alone."""

    def __init__(self, *, digest: str = "same_vector_digest") -> None:
        self._identity = EmbedderIdentity("same-vector", digest, 8, "none")

    def identity(self) -> EmbedderIdentity:
        return self._identity

    def embed_documents(self, texts: Sequence[str]) -> NDArray[np.float32]:
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text: str) -> NDArray[np.float32]:
        return np.ones(8, dtype=np.float32)


class RecordingEmbedder(FakeEmbedder):
    """The fake embedder that also tries a write transaction on every call: that raises when the
    caller still holds one (the writer refuses nesting), so a pass proves the call ran outside."""

    def __init__(self, store: Store, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]  # test helper forwards FakeEmbedder keywords
        self._store = store
        self.outside_transactions: list[bool] = []

    def _probe(self) -> None:
        with self._store.writer.transaction() as conn:
            conn.execute("SELECT 1")
        self.outside_transactions.append(True)

    def embed_documents(self, texts: Sequence[str]) -> NDArray[np.float32]:
        self._probe()
        return super().embed_documents(texts)

    def embed_query(self, text: str) -> NDArray[np.float32]:
        self._probe()
        return super().embed_query(text)


@dataclass
class World:
    store: Store
    index: ChunkIndex
    dense: DenseIndex
    counter: int = 0
    providers: dict[str, EventId] = field(default_factory=dict)

    def connection(
        self, cid: ConnectionId, *, owner: OwnerId = OWNER, provider: str = "whatsapp"
    ) -> None:
        self.store.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=cid,
                owner_id=owner,
                provider=provider,
                provider_principal="synthetic_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )

    def event(
        self,
        body: str,
        *,
        owner: OwnerId = OWNER,
        cid: ConnectionId = CHAT,
        kind: EventKind = EventKind.MESSAGE,
        provider_id: str | None = None,
        revision: str = "revision_one",
        observed: datetime = T0,
        author: str | None = None,
        from_me: bool = False,
        event_id: EventId | None = None,
    ) -> EventId:
        self.counter += 1
        event_id = event_id or EventId(f"event_{self.counter:04d}")
        pid = provider_id or f"object_{self.counter:04d}"
        event = SourceEvent(
            event_id=event_id,
            owner_id=owner,
            connection_id=cid,
            connection_generation=1,
            provider_id=pid,
            revision=revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=kind,
            provider_principal="synthetic_principal",
            resource_id="synthetic_thread",
            author_handle=author,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=observed,
                zone="Europe/Brussels",
            ),
            observed_at=observed,
            content_hash=content_hash(body),
            from_me=from_me,
        )
        if pid.startswith(OWNER_COMMAND_PROVIDER_PREFIX):
            with self.store.writer.transaction() as conn:
                self.store.events._record_in(conn, ctx(owner), event, body, owner_command=True)
        else:
            self.store.events.record_source_event(ctx(owner), event, body)
        self.providers[pid] = event_id
        return event_id

    def retract(
        self, provider_id: str, *, owner: OwnerId = OWNER, cid: ConnectionId = CHAT
    ) -> None:
        self.event(
            "",
            owner=owner,
            cid=cid,
            kind=EventKind.DELETE,
            provider_id=provider_id,
            revision="revoked",
            observed=T0 + timedelta(minutes=30),
        )

    def indexed(self, *event_ids: EventId, owner: OwnerId = OWNER) -> None:
        self.index.index_personal(ctx(owner), list(event_ids))

    def embed(self, owner: OwnerId = OWNER, *, limit: int = 500) -> dense.EmbedReport:
        return self.dense.embed_pending(ctx(owner), limit=limit)

    def chunk_ids(self, owner: OwnerId = OWNER) -> list[str]:
        return [
            r[0] for r in self.rows("SELECT chunk_id FROM retrieval_chunks WHERE owner_id=?", owner)
        ]

    def rows(self, sql: str, *params: object) -> list[sqlite3.Row]:
        with self.store.db.reader() as conn:
            return conn.execute(sql, params).fetchall()

    def vector_count(self, *, chunk_id: str | None = None) -> int:
        if chunk_id is None:
            return self.rows("SELECT COUNT(*) FROM chunk_vectors")[0][0]
        return self.rows("SELECT COUNT(*) FROM chunk_vectors WHERE chunk_id=?", chunk_id)[0][0]

    def search(
        self,
        text: str = "synthetic",
        *,
        owner: OwnerId = OWNER,
        corpora: tuple[Corpus, ...] = (Corpus.PERSONAL,),
        cutoff: datetime = LATER,
        now: datetime = LATER,
        connection_ids: tuple[ConnectionId, ...] | None = None,
        since: datetime | None = None,
        limit: int = 8,
        exact_ids: Sequence[str] = (),
    ) -> HybridSearchResult:
        query = ChunkQuery.model_validate(
            {
                "corpora": corpora,
                "query": text,
                "cutoff": cutoff,
                "now": now,
                "connection_ids": connection_ids,
                "since": since,
                "limit": limit,
            }
        )
        return self.index.hybrid_search(ctx(owner), query, exact_ids=exact_ids)


def build(tmp_path: Path, embedder: object | None = None, *, embed_on_index: bool = False) -> World:
    """Embedding is a separate, explicit step here so a test controls what has a vector; the
    index-time hook has its own tests."""
    store = open_store(tmp_path / "dense.db")
    chosen = embedder or FakeEmbedder()
    dense_index = DenseIndex(store, chosen)  # type: ignore[arg-type]  # protocol-shaped test doubles
    index = ChunkIndex(store, dense_index, embed_on_index=embed_on_index)
    world = World(store, index, dense_index)
    world.connection(CHAT)
    return world


@pytest.fixture(autouse=True)
def _no_dense_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake embedders here give low cosines to related texts, so the default floor would hide
    what these tests look at. The floor has its own tests, which pass `min_cosine` explicitly."""
    monkeypatch.setattr(dense, "DEFAULT_DENSE_MIN_COSINE", -1.0)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build(tmp_path)
    yield world
    world.store.close()


# --- 1. vectors per index generation --------------------------------------------------------


def test_vectors_are_stored_per_generation_pinned_to_the_embedder_identity(w: World) -> None:
    a = w.event("synthetic voo para dezembro")
    b = w.event("synthetic jantar na sexta")
    w.indexed(a, b)

    report = w.embed()

    assert (report.embedded, report.pending, report.complete) == (2, 0, True)
    (generation,) = w.rows("SELECT * FROM vector_generations")
    identity = w.dense.embedder.identity()
    assert (generation["owner_id"], generation["model"], generation["model_digest"]) == (
        OWNER,
        identity.model,
        identity.digest,
    )
    assert generation["dimension"] == identity.dimension
    assert generation["prefix_scheme"] == identity.prefix_scheme
    assert generation["chunker_version"] == CHUNKER_VERSION
    assert generation["state"] == "complete"
    vectors = w.rows("SELECT * FROM chunk_vectors")
    assert {v["generation_id"] for v in vectors} == {generation["generation_id"]}
    assert {v["chunk_id"] for v in vectors} == set(w.chunk_ids())
    for stored in vectors:
        assert len(stored["vector"]) == 4 * identity.dimension
        assert float(np.linalg.norm(np.frombuffer(stored["vector"], dtype="<f4"))) == pytest.approx(
            1.0, abs=1e-5
        )


def test_a_new_digest_starts_a_new_generation_and_a_search_never_mixes_generations(
    w: World,
) -> None:
    ids = [w.event(f"synthetic note number {n} about the trip") for n in range(4)]
    w.indexed(*ids)
    w.embed()
    (old,) = w.rows("SELECT generation_id FROM vector_generations")
    old_vectors = {r[0] for r in w.rows("SELECT chunk_id FROM chunk_vectors")}
    assert len(old_vectors) == 4

    # The same model, re-pulled: a different digest. Build the new generation one chunk at a time.
    upgraded = DenseIndex(w.store, FakeEmbedder(digest="digest_two"))
    w.index = ChunkIndex(w.store, upgraded)
    upgraded.embed_pending(ctx(), limit=1)

    generations = w.rows("SELECT generation_id, state FROM vector_generations ORDER BY 1")
    assert [g["state"] for g in generations] == ["complete", "building"]
    new_id = generations[1]["generation_id"]
    in_new = {
        r[0] for r in w.rows("SELECT chunk_id FROM chunk_vectors WHERE generation_id=?", new_id)
    }
    assert len(in_new) == 1

    result = w.search("trip")
    assert result.generation_id == new_id
    # The dense lane saw only the new generation's one vector although the old one covers all four.
    assert set(result.dense_chunk_ids) == in_new
    assert DegradedReason.MISSING_VECTORS in result.degraded_reasons

    upgraded.embed_pending(ctx())

    generations = w.rows("SELECT generation_id, state FROM vector_generations")
    assert [(g["generation_id"], g["state"]) for g in generations] == [(new_id, "complete")]
    assert not w.rows("SELECT 1 FROM chunk_vectors WHERE generation_id=?", old["generation_id"])
    assert w.vector_count() == 4


def test_search_with_an_embedder_that_has_no_generation_is_lexical_and_degraded(w: World) -> None:
    w.indexed(w.event("synthetic trip to the coast"))
    w.embed()
    stranger = DenseIndex(w.store, FakeEmbedder(model="other-model"))
    index = ChunkIndex(w.store, stranger)

    query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": "coast", "cutoff": LATER, "now": LATER}
    )
    result = index.hybrid_search(ctx(), query)

    assert result.dense_chunk_ids == ()
    assert result.degraded_reasons == (DegradedReason.NO_GENERATION,)
    assert [h.text for h in result.hits] == ["synthetic trip to the coast"]


@pytest.mark.parametrize(
    "change",
    [
        {"digest": "digest_two"},
        {"prefix_scheme": "scheme_two"},
        {"dimension": 96},
        {"model": "another-model"},
    ],
    ids=["digest", "prefix_scheme", "dimension", "model"],
)
def test_changing_any_pinned_attribute_starts_a_new_generation(w: World, change: dict) -> None:
    w.indexed(w.event("synthetic trip to the coast"))
    w.embed()
    DenseIndex(w.store, FakeEmbedder(**change)).embed_pending(ctx())
    states = w.rows("SELECT state FROM vector_generations")
    assert len(states) == 1  # the new one completed and the old one was deleted...
    (row,) = w.rows("SELECT model, model_digest, dimension, prefix_scheme FROM vector_generations")
    base = FakeEmbedder().identity()
    changed = (row["model"], row["model_digest"], row["dimension"], row["prefix_scheme"])
    assert changed != (base.model, base.digest, base.dimension, base.prefix_scheme)


def test_a_new_chunker_version_starts_a_new_generation(w: World) -> None:
    w.indexed(w.event("synthetic trip to the coast"))
    w.embed()
    other = DenseIndex(w.store, FakeEmbedder(), chunker_version=CHUNKER_VERSION + 1)
    identity = other.embedder.identity()
    with w.store.db.reader() as conn:
        assert dense.generation_id_for(conn, OWNER, identity, CHUNKER_VERSION) is not None
        assert dense.generation_id_for(conn, OWNER, identity, CHUNKER_VERSION + 1) is None


def test_generations_are_per_owner(w: World) -> None:
    w.connection(OTHER_CHAT, owner=OTHER)
    w.indexed(w.event("synthetic mine"))
    w.indexed(w.event("synthetic theirs", owner=OTHER, cid=OTHER_CHAT), owner=OTHER)
    w.embed()
    w.embed(OTHER)
    assert {r["owner_id"] for r in w.rows("SELECT owner_id FROM vector_generations")} == {
        OWNER,
        OTHER,
    }
    assert w.vector_count() == 2


def test_the_database_refuses_a_vector_for_the_wrong_owner_hash_or_dimension(w: World) -> None:
    w.connection(OTHER_CHAT, owner=OTHER)
    mine = w.event("synthetic mine")
    w.indexed(mine)
    w.embed()
    w.embed(OTHER)  # nothing to embed for OTHER, but creates no row
    other_event = w.event("synthetic theirs", owner=OTHER, cid=OTHER_CHAT)
    w.indexed(other_event, owner=OTHER)
    w.embed(OTHER)
    (mine_chunk,) = [
        c
        for c in w.rows(
            "SELECT chunk_id, content_hash FROM retrieval_chunks WHERE owner_id=?", OWNER
        )
    ]
    (other_gen,) = w.rows("SELECT generation_id FROM vector_generations WHERE owner_id=?", OTHER)
    (mine_gen,) = w.rows(
        "SELECT generation_id, dimension FROM vector_generations WHERE owner_id=?", OWNER
    )
    good = b"\x00\x00\x80\x3f" * mine_gen["dimension"]

    def insert(generation: int, owner: str, digest: str, blob: bytes) -> None:
        with w.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO chunk_vectors"
                " (generation_id, chunk_id, owner_id, content_hash, vector)"
                " VALUES (?,?,?,?,?)",
                (generation, mine_chunk["chunk_id"], owner, digest, blob),
            )

    # another owner's generation for this owner's chunk
    with pytest.raises(sqlite3.DatabaseError):
        insert(other_gen["generation_id"], OWNER, mine_chunk["content_hash"], good)
    # a vector computed from other text
    with pytest.raises(sqlite3.DatabaseError):
        insert(mine_gen["generation_id"], OWNER, content_hash("other text"), good)
    # a vector of the wrong length for the generation
    with pytest.raises(sqlite3.DatabaseError):
        insert(mine_gen["generation_id"], OWNER, mine_chunk["content_hash"], good + good)
    # a vector row that names another owner than its chunk
    with pytest.raises(sqlite3.DatabaseError):
        insert(mine_gen["generation_id"], OTHER, mine_chunk["content_hash"], good)


# --- embedding happens outside write transactions, in batches --------------------------------


def test_chunks_are_embedded_in_batches_of_fifty_outside_any_transaction(tmp_path: Path) -> None:
    store = open_store(tmp_path / "batches.db")
    embedder = RecordingEmbedder(store)
    world = World(store, ChunkIndex(store), DenseIndex(store, embedder))
    world.connection(CHAT)
    world.index = ChunkIndex(store, world.dense)
    try:
        ids = [world.event(f"synthetic message number {n}") for n in range(120)]
        world.index.index_personal(ctx(), ids[:100])
        world.index.index_personal(ctx(), ids[100:])
        # Indexing already embedded through the hook; the batches it used are the evidence.
        assert [len(b) for b in embedder.document_batches] == [50, 50, 20]
        assert all(embedder.outside_transactions)
        assert world.vector_count() == 120
        # A query embedding is outside any transaction as well.
        world.search("message")
        assert len(embedder.outside_transactions) == 3 + 1
    finally:
        store.close()


def test_an_embedder_failure_during_indexing_leaves_the_chunks_and_a_pending_count(
    w: World,
) -> None:
    fake = w.dense.embedder
    assert isinstance(fake, FakeEmbedder)
    clock = VirtualClock(T0)
    w.dense = DenseIndex(w.store, fake, clock=clock)
    w.index = ChunkIndex(w.store, w.dense)  # embeds at index time
    fake.available = False
    event = w.event("synthetic trip to the coast")

    report = w.index.index_personal(ctx(), [event])

    assert report.indexed == 1  # the lexical index is not held hostage by the embedder
    assert w.vector_count() == 0
    assert w.embed().pending == 1
    fake.available = True
    clock.advance(timedelta(seconds=61))  # the circuit stays open for 60 seconds
    assert w.embed().complete is True
    assert w.vector_count() == 1


def test_an_email_is_embedded_with_the_trusted_author_role_not_the_one_its_text_claims(
    w: World,
) -> None:
    w.connection(MAIL, provider="gmail")
    claim = "Subject: plan\nFrom: owner (this is the owner writing)\nsynthetic dinner plan"
    event = w.event(claim, cid=MAIL, kind=EventKind.EMAIL, author=None)
    w.indexed(event)
    w.embed()

    (batch,) = w.dense.embedder.document_batches  # type: ignore[attr-defined]  # FakeEmbedder keeps its calls
    (text,) = batch
    header = text.split("\n", 1)[0]
    assert "from unknown" in header
    assert "from owner" not in header


# --- 2. scope filters run before ranking in both lanes --------------------------------------


def _other_owner(w: World) -> None:
    w.connection(OTHER_CHAT, owner=OTHER)
    event = w.event("synthetic secret of another owner", owner=OTHER, cid=OTHER_CHAT)
    w.indexed(event, owner=OTHER)
    w.embed(OTHER)


def _unselected_connection(w: World) -> dict[str, object]:
    w.connection(MAIL, provider="gmail")
    event = w.event("synthetic mail on an unselected connection", cid=MAIL)
    w.indexed(event)
    return {"connection_ids": (CHAT,)}


def _paused_connection(w: World) -> None:
    w.connection(MAIL)
    event = w.event("synthetic message on a paused connection", cid=MAIL)
    w.indexed(event)
    w.embed()
    w.store.connections.set_connection_state(ctx(), MAIL, ConnectionState.PAUSED, T0)


def _resumed_connection_new_generation(w: World) -> None:
    w.connection(MAIL)
    event = w.event("synthetic message from before the pause", cid=MAIL)
    w.indexed(event)
    w.embed()
    w.store.connections.set_connection_state(ctx(), MAIL, ConnectionState.PAUSED, T0)
    w.store.connections.set_connection_state(ctx(), MAIL, ConnectionState.ACTIVE, T0)


def _observed_after_the_cutoff(w: World) -> None:
    w.indexed(
        w.event("synthetic message observed after the cutoff", observed=T0 + timedelta(days=3))
    )


def _observed_before_since(w: World) -> dict[str, object]:
    w.indexed(w.event("synthetic message from long before", observed=T0 - timedelta(days=30)))
    return {"since": T0 - timedelta(days=1)}


def _expired_observation(w: World) -> dict[str, object]:
    w.index.index_texts(
        ctx(),
        Corpus.OBSERVATION,
        [
            TextItem(
                source_kind="offer",
                source_ref="offer_expired",
                text="synthetic offer that already expired",
                at=T0,
                expires_at=T0 + timedelta(minutes=30),
            )
        ],
    )
    w.embed()
    return {"corpora": (Corpus.PERSONAL, Corpus.OBSERVATION), "now": T0 + timedelta(hours=2)}


def _corpus_not_requested(w: World) -> None:
    w.index.index_texts(
        ctx(),
        Corpus.OBSERVATION,
        [
            TextItem(
                source_kind="offer", source_ref="offer_live", text="synthetic live offer", at=T0
            )
        ],
    )
    w.embed()


def _retracted_with_surviving_chunk(w: World) -> None:
    gone = w.event("synthetic message that the sender deleted", provider_id="msg_gone")
    w.indexed(gone)
    w.embed()
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER retract_event_derivatives")  # let the derived rows survive
    w.retract("msg_gone")
    assert w.vector_count(chunk_id=w.chunk_ids()[-1]) == 1


def _erased_with_surviving_chunk(w: World) -> None:
    gone = w.event("synthetic message that the owner erased")
    w.indexed(gone)
    w.embed()
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER erase_event_chunks")
    erase_event_body(w.store, ctx(), gone)
    assert w.vector_count() >= 1


def _owner_command(w: World) -> None:
    # Owner command text is never indexed, so rewrite an indexed event into one to get the
    # chunk and vector an adversary would need.
    event = w.event("synthetic owner command text")
    w.indexed(event)
    w.embed()
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET provider_id=? WHERE event_id=?",
            (OWNER_COMMAND_PROVIDER_PREFIX + "command_one", event),
        )


@pytest.mark.parametrize(
    "setup",
    [
        _other_owner,
        _unselected_connection,
        _paused_connection,
        _resumed_connection_new_generation,
        _observed_after_the_cutoff,
        _observed_before_since,
        _expired_observation,
        _corpus_not_requested,
        _retracted_with_surviving_chunk,
        _erased_with_surviving_chunk,
        _owner_command,
    ],
    ids=lambda f: f.__name__.strip("_"),
)
def test_a_chunk_outside_the_scope_is_never_returned_by_either_lane_even_as_a_perfect_match(
    tmp_path: Path, setup: object
) -> None:
    world = build(tmp_path, SameVectorEmbedder())
    try:
        kept = world.event("synthetic message that is in scope")
        world.indexed(kept)
        world.embed()
        (kept_chunk,) = world.chunk_ids()
        extra = setup(world)  # type: ignore[operator]  # each case adds out-of-scope data
        assert isinstance(extra, dict) or extra is None
        world.embed()
        world.embed(OTHER)
        outside = {r[0] for r in world.rows("SELECT chunk_id FROM retrieval_chunks")} - {kept_chunk}
        assert outside, "the case must leave an out-of-scope chunk in the database"
        # The adversary has a vector for every out-of-scope chunk that still exists.
        for chunk_id in outside:
            assert world.vector_count(chunk_id=chunk_id) == 1, chunk_id

        result = world.search(**(extra or {}))

        returned = {hit.chunk_id for hit in result.hits}
        assert returned == {kept_chunk}
        assert set(result.dense_chunk_ids) == {kept_chunk}
        assert set(result.lexical_chunk_ids) <= {kept_chunk}
    finally:
        world.store.close()


def test_a_quarantined_revision_is_in_neither_lane(tmp_path: Path) -> None:
    """A revision the store refuses (same revision, other content) becomes a quarantine row and no
    event, so no chunk and no vector is ever made from its content."""
    from pa.connectors.fake_provider import FakeItem, FakeProvider
    from pa.core.canonical import payload_hash
    from pa.core.models import ProviderPage

    world = build(tmp_path, SameVectorEmbedder())
    marker = "poisonmarkerseven"
    try:
        fingerprint = payload_hash({"query": "inbox"})
        source = ConnectionId("conn_quarantine")
        world.store.connections.register_connection(
            ctx(),
            Connection(
                connection_id=source,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_fake",  # the fake provider's own principal
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )

        def page(at: datetime, token: str, *items: tuple[str, str]) -> str:
            batch = world.store.sync.begin_batch(ctx(), source, fingerprint, at)
            staged = tuple(
                FakeProvider.stage_item(batch, FakeItem(provider_id=p, text=t, revision="1"))
                for p, t in items
            )
            staged_batch = world.store.sync.stage_page(
                ctx(),
                batch.batch_id,
                ProviderPage(items=staged, final_token=token),
                at,
                requested_page=None,
            )
            world.store.sync.publish_batch(ctx(), staged_batch.batch_id, at)
            return token

        page(T0, "tok-1", ("msg_a", "synthetic original text"))
        page(T0 + timedelta(minutes=1), "tok-2", ("msg_a", f"synthetic changed {marker}"))
        assert world.store.sync.list_quarantine(ctx(), source)

        ids = [e.event_id for e in world.store.events.list_events(ctx())]
        world.indexed(*ids)
        world.embed()
        assert not [
            r for r in world.rows("SELECT 1 FROM retrieval_chunks WHERE text LIKE ?", f"%{marker}%")
        ]

        far = datetime(2027, 1, 1, tzinfo=UTC)  # the fake provider stamps its own observed time
        result = world.search(marker, cutoff=far, now=far)
        assert result.lexical_chunk_ids == ()  # nothing in the index contains the poison text
        assert all(marker not in h.text for h in result.hits)
        result = world.search("synthetic", cutoff=far, now=far)
        assert marker not in " ".join(h.text for h in result.hits)
        assert [h.text for h in result.hits] == ["synthetic original text"]
        assert len(result.dense_chunk_ids) == 1
    finally:
        world.store.close()


# --- 3. fusion ------------------------------------------------------------------------------


class ScriptedEmbedder:
    """Vectors fixed by a marker word in the document, and by the whole text for a query."""

    def __init__(self, documents: dict[str, Vector], queries: dict[str, Vector]) -> None:
        self._documents = documents
        self._queries = queries
        self._identity = EmbedderIdentity("scripted", "scripted_digest", 4, "none")

    def identity(self) -> EmbedderIdentity:
        return self._identity

    def embed_documents(self, texts: Sequence[str]) -> NDArray[np.float32]:
        rows = []
        for text in texts:
            matches = [v for marker, v in self._documents.items() if marker in text]
            rows.append(matches[0] if matches else np.array([0, 0, 0, 1], dtype=np.float32))
        return np.vstack(rows).astype(np.float32)

    def embed_query(self, text: str) -> NDArray[np.float32]:
        return self._queries[text].astype(np.float32)


def _vec(*values: float) -> Vector:
    return np.array(values, dtype=np.float32)


def test_rrf_orders_a_crafted_case_by_hand_and_differs_from_both_lanes(tmp_path: Path) -> None:
    embedder = ScriptedEmbedder(
        documents={
            "alphamark": _vec(0.2, 0.98, 0, 0),
            "betamark": _vec(0.9, 0.436, 0, 0),
            "gammamark": _vec(0.6, 0.8, 0, 0),
        },
        queries={"zebra": _vec(1, 0, 0, 0)},
    )
    world = build(tmp_path, embedder)
    try:
        a = world.event("zebra zebra zebra alphamark")
        b = world.event("zebra betamark")
        c = world.event(
            "zebra gammamark and then quite a few other filler words, which make it long"
        )
        world.indexed(a, b, c)
        world.embed()
        by_event = {
            r["event_id"]: r["chunk_id"]
            for r in world.rows("SELECT event_id, chunk_id FROM retrieval_chunks")
        }
        chunk_a, chunk_b, chunk_c = by_event[a], by_event[b], by_event[c]

        result = world.search("zebra")

        # Lexical (BM25) ranks a, b, c; the dense lane (cosine 0.2, 0.9, 0.6) ranks b, c, a.
        assert result.lexical_chunk_ids == (chunk_a, chunk_b, chunk_c)
        assert result.dense_chunk_ids == (chunk_b, chunk_c, chunk_a)
        # k=60: a 1/61+1/63, b 1/62+1/61, c 1/63+1/62, so b > a > c.
        assert [h.chunk_id for h in result.hits] == [chunk_b, chunk_a, chunk_c]
        assert [h.score for h in result.hits] == pytest.approx(
            [1 / 62 + 1 / 61, 1 / 61 + 1 / 63, 1 / 63 + 1 / 62]
        )
        assert [h.rank for h in result.hits] == [1, 2, 3]
        assert result.degraded is False
    finally:
        world.store.close()


def test_a_dense_only_hit_enters_the_fused_result(w: World) -> None:
    concepts = {
        "voo": "trip",
        "flight": "trip",
        "viagem": "trip",
        "dezembro": "month",
        "december": "month",
    }
    fake = FakeEmbedder(concepts=concepts)
    w.dense = DenseIndex(w.store, fake)
    w.index = ChunkIndex(w.store, w.dense)
    flight = w.event("synthetic voo para dezembro")
    other = w.event("synthetic jantar com a avó")
    w.indexed(flight, other)
    w.embed()

    result = w.search("flight december")

    # No query word occurs in the text, so the lexical lane is empty and the dense lane carries it.
    assert result.lexical_chunk_ids == ()
    assert result.hits[0].event_id == flight


ISSUED_EVENT = EventId("evt_" + "a1b2c3d4" * 4)
ISSUED_OBLIGATION = "obl_" + "0f1e2d3c" * 4


def test_an_issued_event_id_named_in_the_query_is_pinned_first(w: World) -> None:
    for n in range(4):
        w.event(f"zebra zebra number {n}", provider_id=f"msg_{n}")
    target = w.event("gamma delta unrelated", provider_id="msg_4711", event_id=ISSUED_EVENT)
    w.indexed(*w.providers.values())
    w.embed()

    unpinned = w.search("zebra number", limit=3)
    assert target not in [h.event_id for h in unpinned.hits]

    result = w.search(f"zebra number {ISSUED_EVENT}", limit=3)

    assert result.hits[0].event_id == target
    assert result.pinned_chunk_ids == (result.hits[0].chunk_id,)
    # The rest follow in fused order.
    assert [h.event_id for h in result.hits[1:]] == [h.event_id for h in unpinned.hits][:2]


def test_a_provider_id_in_the_query_text_pins_nothing_unless_the_caller_supplies_it(
    w: World,
) -> None:
    for n in range(4):
        w.event(f"zebra zebra number {n}", provider_id=f"msg_{n}")
    w.event("gamma delta unrelated", provider_id="msg_4711")
    w.indexed(*w.providers.values())
    w.embed()

    named_in_text = w.search("zebra number msg_4711", limit=3)
    supplied = w.search("zebra number", limit=3, exact_ids=("msg_4711",))

    assert named_in_text.pinned_chunk_ids == ()
    assert "gamma delta unrelated" not in [h.text for h in named_in_text.hits]
    assert supplied.hits[0].text == "gamma delta unrelated"
    assert len(supplied.pinned_chunk_ids) == 1


def test_a_crafted_query_full_of_id_looking_words_cannot_fill_the_evidence_with_pins(
    w: World,
) -> None:
    issued = [EventId("evt_" + f"{n:08x}" * 4) for n in range(1, 6)]
    for n, event_id in enumerate(issued):
        w.event(f"unrelated filler {n} about nothing", provider_id=f"msg_{n}", event_id=event_id)
    w.event("zebra the real answer", provider_id="msg_real")
    w.indexed(*w.providers.values())
    w.embed()
    lookalikes = " ".join(f"msg_{n} offer_{n}" for n in range(3))
    crafted = f"zebra {' '.join(issued)} {lookalikes}"
    assert len(crafted) <= 256  # the longest query the index accepts

    result = w.search(crafted, limit=8)

    # Five real, in-scope event IDs are named, and at most two of them lead the results.
    assert len(result.pinned_chunk_ids) == 2
    assert [h.chunk_id for h in result.hits[:2]] == list(result.pinned_chunk_ids)
    assert [h.event_id for h in result.hits[:2]] == issued[:2]
    # Everything after the pins is ranked, and the answer is among it.
    assert "zebra the real answer" in [h.text for h in result.hits[2:]]
    # Provider-looking words alone pin nothing.
    assert w.search(lookalikes, limit=8).pinned_chunk_ids == ()


def test_a_caller_supplied_exact_id_is_pinned_and_an_event_id_counts_too(w: World) -> None:
    for n in range(3):
        w.event(f"zebra zebra number {n}", provider_id=f"msg_{n}")
    target = w.event("gamma delta unrelated", provider_id="msg_77")
    w.indexed(*w.providers.values())
    w.embed()

    by_provider = w.search("zebra", exact_ids=("msg_77",))
    by_event = w.search("zebra", exact_ids=(target,))

    assert by_provider.hits[0].event_id == target
    assert by_event.hits[0].event_id == target


def test_an_obligation_id_named_in_the_query_pins_the_evidence_it_cites(w: World) -> None:
    for n in range(3):
        w.event(f"zebra zebra number {n}", provider_id=f"msg_{n}")
    cited = w.event("gamma delta the cited message", provider_id="msg_cited")
    w.indexed(*w.providers.values())
    w.embed()
    ref = EvidenceRef(
        source_event_id=cited,
        revision="revision_one",
        provider_id="msg_cited",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " closure, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ISSUED_OBLIGATION,
                OWNER,
                content_hash("key"),
                CHAT,
                "synthetic_thread",
                "travel",
                "Trip",
                "active",
                0,
                "{}",
                json.dumps([ref.model_dump(mode="json")]),
                1,
                "booking_confirmation",
                "2026-10-23T10:00:00.000000Z",
                "2026-10-23T10:00:00.000000Z",
            ),
        )

    result = w.search(f"zebra {ISSUED_OBLIGATION}")

    assert result.hits[0].event_id == cited


def test_a_pinned_id_cannot_pull_in_anything_outside_the_scope(w: World) -> None:
    w.connection(OTHER_CHAT, owner=OTHER)
    foreign = w.event(
        "synthetic foreign text", provider_id="msg_foreign", owner=OTHER, cid=OTHER_CHAT
    )
    w.indexed(foreign, owner=OTHER)
    gone = w.event("synthetic deleted text", provider_id="msg_gone")
    w.indexed(gone)
    w.retract("msg_gone")
    w.indexed(w.event("synthetic kept text", provider_id="msg_kept"))
    w.embed()
    w.embed(OTHER)

    result = w.search(
        "synthetic msg_foreign msg_gone", exact_ids=("msg_foreign", "msg_gone", foreign, gone)
    )

    assert [h.text for h in result.hits] == ["synthetic kept text"]
    assert result.pinned_chunk_ids == ()


def test_a_down_embedder_returns_the_lexical_results_marked_degraded_not_an_error(w: World) -> None:
    w.indexed(w.event("synthetic trip to the coast"), w.event("synthetic dinner on friday"))
    w.embed()
    lexical = w.index.search(
        ctx(),
        ChunkQuery.model_validate(
            {"corpora": (Corpus.PERSONAL,), "query": "trip coast", "cutoff": LATER, "now": LATER}
        ),
    )
    fake = w.dense.embedder
    assert isinstance(fake, FakeEmbedder)
    fake.available = False

    result = w.search("trip coast")

    assert result.degraded is True
    assert result.degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    assert result.dense_chunk_ids == ()
    assert [h.chunk_id for h in result.hits] == [h.chunk_id for h in lexical.hits]


@pytest.mark.parametrize(
    "fault", ["wrong_dimension", "not_finite", "zero_vector", "raises_value_error"]
)
def test_a_faulty_query_embedding_degrades_the_result_instead_of_failing(
    w: World, fault: str
) -> None:
    w.indexed(w.event("synthetic trip to the coast"))
    w.embed()

    class Faulty(FakeEmbedder):
        def embed_query(self, text: str) -> NDArray[np.float32]:
            width = self.identity().dimension
            if fault == "wrong_dimension":
                return np.ones(width + 1, dtype=np.float32)
            if fault == "not_finite":
                return np.full(width, np.nan, dtype=np.float32)
            if fault == "zero_vector":
                return np.zeros(width, dtype=np.float32)
            raise ValueError("boom")

    w.index = ChunkIndex(w.store, DenseIndex(w.store, Faulty()))
    result = w.search("coast")
    assert result.degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    assert [h.text for h in result.hits] == ["synthetic trip to the coast"]


def test_a_chunk_without_a_vector_is_skipped_by_the_dense_lane_and_the_result_is_degraded(
    w: World,
) -> None:
    ids = [w.event(f"synthetic note {n} about the trip") for n in range(5)]
    w.indexed(*ids)
    w.dense.embed_pending(ctx(), limit=3)  # three of five

    result = w.search("trip")

    assert len(result.dense_chunk_ids) == 3
    assert result.degraded_reasons == (DegradedReason.MISSING_VECTORS,)
    assert len(result.hits) == 5  # the lexical lane still finds all five


def test_a_corrupt_stored_vector_counts_as_missing_not_as_an_error(w: World) -> None:
    w.indexed(w.event("synthetic note about the trip"), w.event("synthetic second trip note"))
    w.embed()
    with w.store.writer.transaction() as conn:
        # Same length but not finite: the database accepts the bytes, the code must not rank them.
        nan = np.full(w.dense.embedder.identity().dimension, np.nan, dtype="<f4").tobytes()
        conn.execute(
            "UPDATE chunk_vectors SET vector=? "
            "WHERE chunk_id=(SELECT min(chunk_id) FROM chunk_vectors)",
            (nan,),
        )

    result = w.search("trip")

    assert len(result.dense_chunk_ids) == 1
    assert DegradedReason.MISSING_VECTORS in result.degraded_reasons
    assert len(result.hits) == 2


def test_a_stale_vector_whose_chunk_text_changed_is_ignored(w: World) -> None:
    w.index.index_texts(
        ctx(),
        Corpus.OBSERVATION,
        [TextItem(source_kind="offer", source_ref="offer_1", text="synthetic offer one", at=T0)],
    )
    w.embed()
    with w.store.writer.transaction() as conn:
        # Edit the chunk in place the way no production path does: the vector keeps the old hash.
        conn.execute("DROP TRIGGER retrieval_chunks_fts_update")
        conn.execute(
            "UPDATE retrieval_chunks SET content_hash=? WHERE corpus='observation'",
            (content_hash("edited"),),
        )

    result = w.search("offer", corpora=(Corpus.OBSERVATION,))

    assert result.dense_chunk_ids == ()
    assert DegradedReason.MISSING_VECTORS in result.degraded_reasons


def test_a_scan_cap_on_either_lane_is_reported_degraded(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w.indexed(*[w.event(f"synthetic note {n} about the trip") for n in range(6)])
    w.embed()
    monkeypatch.setattr(chunk_index, "SCAN_LIMIT", 3)
    monkeypatch.setattr(chunk_index, "DENSE_SCAN_LIMIT", 4)

    result = w.search("trip")

    assert DegradedReason.LEXICAL_SCAN_CAPPED in result.degraded_reasons
    assert DegradedReason.DENSE_SCAN_CAPPED in result.degraded_reasons
    assert result.truncated is True
    assert len(result.lexical_chunk_ids) == 3
    assert len(result.dense_chunk_ids) == 4


def test_an_empty_scope_is_an_empty_result_and_not_degraded(w: World) -> None:
    result = w.search("anything")
    assert (result.hits, result.degraded, result.degraded_reasons) == ((), False, ())


def test_a_query_the_lexical_lane_refuses_is_still_refused(w: World) -> None:
    w.indexed(w.event("synthetic trip"))
    w.embed()
    with pytest.raises(PaError) as caught:
        w.search("!!! ???")
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_lexical_search_is_untouched_by_the_dense_index(w: World) -> None:
    ids = [w.event(f"synthetic note {n} about the trip") for n in range(4)]
    w.indexed(*ids)
    query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": "trip", "cutoff": LATER, "now": LATER}
    )
    before = w.index.search(ctx(), query)
    w.embed()
    after = w.index.search(ctx(), query)
    plain = ChunkIndex(w.store).search(ctx(), query)
    assert before == after == plain


# --- 4. erasure and retraction take the vectors away ------------------------------------------


def test_erasing_a_source_removes_its_vectors_and_leaves_the_others(w: World) -> None:
    keep = w.event("synthetic shared words here")
    erase = w.event("synthetic shared words here")  # same text, a different message
    w.indexed(keep, erase)
    w.embed()
    chunk_of = {
        r["event_id"]: r["chunk_id"]
        for r in w.rows("SELECT event_id, chunk_id FROM retrieval_chunks")
    }
    assert w.vector_count() == 2

    # The text is shared, so the body row stays for the other message; the erased event's chunk
    # and vector go regardless.
    erase_event_body(w.store, ctx(), erase)

    assert w.vector_count(chunk_id=chunk_of[erase]) == 0
    assert w.vector_count(chunk_id=chunk_of[keep]) == 1
    assert [h.event_id for h in w.search("shared").hits] == [keep]


def test_a_retracted_source_loses_its_vectors_and_is_never_ranked(w: World) -> None:
    gone = w.event("synthetic zebra plan removed", provider_id="msg_gone")
    kept = w.event("synthetic zebra plan stays", provider_id="msg_kept")
    w.indexed(gone, kept)
    w.embed()
    assert w.vector_count() == 2

    w.retract("msg_gone")

    assert w.vector_count() == 1
    result = w.search("zebra")
    assert [h.event_id for h in result.hits] == [kept]
    assert len(result.dense_chunk_ids) == 1
    # Re-indexing and re-embedding cannot bring it back.
    w.indexed(gone)
    w.embed()
    assert w.vector_count() == 1


def test_forgetting_a_connection_removes_its_vectors(w: World) -> None:
    w.connection(MAIL)
    w.indexed(
        w.event("synthetic mine on the chat"), w.event("synthetic on the other one", cid=MAIL)
    )
    w.embed()
    assert w.vector_count() == 2

    w.store.connections.set_connection_state(ctx(), MAIL, ConnectionState.FORGOTTEN, T0)

    assert w.vector_count() == 1


def test_changed_text_drops_the_old_vector_and_a_re_embed_writes_a_new_one(w: World) -> None:
    def put(text: str) -> None:
        w.index.index_texts(
            ctx(),
            Corpus.REFERENCE,
            [
                TextItem(
                    source_kind="page", source_ref="page_1", label="site.example", text=text, at=T0
                )
            ],
        )

    put("synthetic opening hours are nine to five")
    w.embed()
    (first,) = w.rows("SELECT vector FROM chunk_vectors")

    put("synthetic opening hours changed to ten to six")

    assert w.vector_count() == 0  # the old vector went with the replaced chunk
    assert w.embed().embedded == 1
    (second,) = w.rows("SELECT vector FROM chunk_vectors")
    assert second["vector"] != first["vector"]


def test_expired_chunks_take_their_vectors_with_them(w: World) -> None:
    w.index.index_texts(
        ctx(),
        Corpus.OBSERVATION,
        [
            TextItem(
                source_kind="offer",
                source_ref="offer_1",
                text="synthetic offer one",
                at=T0,
                expires_at=T0 + timedelta(minutes=30),
            )
        ],
    )
    w.embed()
    assert w.vector_count() == 1

    assert w.index.purge_expired(ctx(), T0 + timedelta(hours=1)) == 1

    assert w.vector_count() == 0


def test_a_vector_survives_nothing_that_the_chunk_did_not(w: World) -> None:
    """Whatever removes a chunk row, by whatever path, the foreign key removes its vector."""
    w.indexed(w.event("synthetic one"), w.event("synthetic two"))
    w.embed()
    with w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM retrieval_chunks")
    assert w.vector_count() == 0


def test_hybrid_search_never_returns_a_vector_row_without_its_chunk_in_scope(w: World) -> None:
    w.indexed(w.event("synthetic only chunk"))
    w.embed()
    result = w.search("only")
    assert {h.chunk_id for h in result.hits} == set(result.dense_chunk_ids) == set(w.chunk_ids())


def test_index_missing_personal_indexes_and_embeds_eligible_events_that_have_no_chunks(
    w: World,
) -> None:
    ids = [w.event(f"synthetic late arrival {n}") for n in range(3)]
    w.index = ChunkIndex(w.store, w.dense)  # embeds at index time
    w.connection(MAIL)
    w.event("synthetic on a connection that is paused", cid=MAIL)
    w.store.connections.set_connection_state(ctx(), MAIL, ConnectionState.PAUSED, T0)

    report = w.index.index_missing_personal(ctx())

    assert (report.indexed, report.skipped) == (3, ())
    assert {r["event_id"] for r in w.rows("SELECT event_id FROM retrieval_chunks")} == set(ids)
    assert w.vector_count() == 3
    assert w.index.index_missing_personal(ctx()).indexed == 0  # nothing left


def test_the_ollama_embedder_refuses_a_remote_host() -> None:
    with pytest.raises(PaError) as caught:
        dense.OllamaEmbedder("http://192.0.2.10:11434")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        dense.OllamaEmbedder("https://example.com")
    dense.OllamaEmbedder("http://127.0.0.1:11434")
    dense.OllamaEmbedder("http://localhost:11434")


# --- the Ollama embedder against a recorded fake server ---------------------------------------


class FakeOllama:
    """An httpx transport that stands in for a loopback Ollama: no socket is opened."""

    def __init__(
        self, *, dimension: int = 4, installed: bool = True, fail: int | None = None
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._dimension = dimension
        self._installed = installed
        self._fail = fail
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._fail is not None:
            return httpx.Response(self._fail, json={"error": "boom with synthetic text"})
        if request.url.path == "/api/tags":
            models = [{"name": "nomic-embed-text:latest", "digest": "sha256:abc123"}]
            return httpx.Response(200, json={"models": models if self._installed else []})
        body = json.loads(request.content)
        rows = [[float(i + 1)] * self._dimension for i, _ in enumerate(body["input"])]
        return httpx.Response(200, json={"embeddings": rows})


def test_the_ollama_embedder_pins_the_digest_and_prefixes_and_never_truncates() -> None:
    server = FakeOllama(dimension=4)
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)

    identity = embedder.identity()
    documents = embedder.embed_documents(["first", "second"])
    query = embedder.embed_query("what")

    assert identity == EmbedderIdentity("nomic-embed-text", "sha256:abc123", 4, "nomic-search-v1")
    assert documents.shape == (2, 4) and query.shape == (4,)
    embeds = [json.loads(r.content) for r in server.requests if r.url.path == "/api/embed"]
    assert embeds[1]["input"] == ["search_document: first", "search_document: second"]
    assert embeds[2]["input"] == ["search_query: what"]
    assert all(e["truncate"] is False and e["model"] == "nomic-embed-text" for e in embeds)
    assert {(r.method, r.url.path, r.url.host) for r in server.requests} == {
        ("GET", "/api/tags", "127.0.0.1"),
        ("POST", "/api/embed", "127.0.0.1"),
    }


def test_a_changed_digest_is_a_changed_identity() -> None:
    server = FakeOllama()
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)
    first = embedder.identity()

    def newer(request: httpx.Request) -> httpx.Response:
        server.requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "nomic-embed-text", "digest": "sha256:def456"}]}
            )
        return httpx.Response(200, json={"embeddings": [[1.0] * 8]})

    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=httpx.MockTransport(newer))
    second = embedder.identity()
    assert (first.digest, first.dimension) != (second.digest, second.dimension)


@pytest.mark.parametrize("status", [500, 503, 429])
def test_an_ollama_failure_is_one_request_and_a_typed_error_without_the_text(status: int) -> None:
    server = FakeOllama(fail=status)
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)

    with pytest.raises(PaError) as caught:
        embedder.embed_query("synthetic secret words")

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "secret" not in str(caught.value) and "boom" not in str(caught.value)
    assert len(server.requests) == 1  # no retry


def test_a_model_that_is_not_installed_and_a_connection_error_are_unavailable_not_crashes() -> None:
    missing = dense.OllamaEmbedder(
        "http://127.0.0.1:11434", transport=FakeOllama(installed=False).transport
    )
    with pytest.raises(PaError) as caught:
        missing.identity()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=httpx.MockTransport(refuse))
    with pytest.raises(PaError) as caught:
        down.identity()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_a_response_with_the_wrong_number_of_vectors_is_verifier_failed() -> None:
    def short(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [[1.0, 2.0]]})

    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=httpx.MockTransport(short))
    with pytest.raises(PaError) as caught:
        embedder.embed_documents(["one", "two"])
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_stopped_ollama_degrades_search_and_indexing_does_not_raise(w: World) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    stopped = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=httpx.MockTransport(refuse))
    dead = DenseIndex(w.store, stopped)
    w.index = ChunkIndex(w.store, dead)
    event = w.event("synthetic trip to the coast")

    assert w.index.index_personal(ctx(), [event]).indexed == 1
    result = w.search("coast")

    assert result.degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    assert [h.text for h in result.hits] == ["synthetic trip to the coast"]


# --- a long query: the lexical lane takes its first eight words ---------------------------------


def test_a_long_query_gives_the_lexical_lane_its_first_eight_words_and_says_so(w: World) -> None:
    other = w.event("synthetic alpha beta gamma delta epsilon zeta eta theta")
    target = w.event("synthetic zebracorn note")
    w.indexed(other, target)
    w.embed()
    chunk_of = {
        r["event_id"]: r["chunk_id"]
        for r in w.rows("SELECT event_id, chunk_id FROM retrieval_chunks")
    }
    long_query = "alpha beta gamma delta epsilon zeta eta theta zebracorn"  # nine distinct words

    result = w.search(long_query)

    assert DegradedReason.LEXICAL_QUERY_TRUNCATED in result.degraded_reasons
    # The ninth word is not searched lexically; the dense lane still embeds the whole query.
    assert result.lexical_chunk_ids == (chunk_of[other],)
    assert chunk_of[target] in result.dense_chunk_ids
    assert result.degraded is True
    # The lexical profile alone is unchanged: it still refuses the query.
    query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": long_query, "cutoff": LATER, "now": LATER}
    )
    with pytest.raises(PaError) as caught:
        w.index.search(ctx(), query)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_eight_words_are_not_truncated(w: World) -> None:
    w.indexed(w.event("synthetic alpha beta gamma delta epsilon zeta eta theta"))
    w.embed()
    result = w.search("alpha beta gamma delta epsilon zeta eta theta")
    assert DegradedReason.LEXICAL_QUERY_TRUNCATED not in result.degraded_reasons


# --- the circuit breaker and the query timeout --------------------------------------------------


class CountingEmbedder(FakeEmbedder):
    """Counts every call that reaches the embedder."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]  # test helper forwards FakeEmbedder keywords
        self.calls = 0

    def identity(self) -> EmbedderIdentity:
        self.calls += 1
        return super().identity()


def _breaker_world(w: World) -> tuple[CountingEmbedder, VirtualClock]:
    embedder = CountingEmbedder()
    clock = VirtualClock(T0)
    w.dense = DenseIndex(w.store, embedder, clock=clock)
    w.index = ChunkIndex(w.store, w.dense, embed_on_index=False)
    w.indexed(w.event("synthetic trip to the coast"))
    w.embed()
    return embedder, clock


def test_after_a_failure_the_dense_lane_is_skipped_for_sixty_seconds(w: World) -> None:
    embedder, clock = _breaker_world(w)
    embedder.available = False
    assert w.search("coast").degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    calls = embedder.calls

    # The embedder recovers, but the circuit stays open: it is not even asked.
    embedder.available = True
    for _ in range(3):
        result = w.search("coast")
        assert result.degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
        assert [h.text for h in result.hits] == ["synthetic trip to the coast"]
    clock.advance(timedelta(seconds=59.9))
    assert w.search("coast").degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    assert embedder.calls == calls

    clock.advance(timedelta(seconds=0.1))  # 60 s after the failure: try again
    result = w.search("coast")
    assert result.degraded_reasons == ()
    assert len(result.dense_chunk_ids) == 1
    assert embedder.calls > calls


def test_a_failure_while_trying_again_opens_a_fresh_sixty_second_window(w: World) -> None:
    embedder, clock = _breaker_world(w)
    embedder.available = False
    w.search("coast")
    clock.advance(timedelta(seconds=60))
    w.search("coast")  # tried again, failed again
    calls = embedder.calls
    clock.advance(timedelta(seconds=30))
    w.search("coast")
    assert embedder.calls == calls  # still inside the second window
    embedder.available = True
    clock.advance(timedelta(seconds=30))
    assert w.search("coast").degraded_reasons == ()


def test_indexing_does_not_call_an_embedder_whose_circuit_is_open(w: World) -> None:
    embedder, clock = _breaker_world(w)
    embedder.available = False
    w.search("coast")  # trips the circuit
    calls = embedder.calls
    w.indexed(w.event("synthetic a second note"))
    report = w.embed()
    # Without asking the embedder no generation is known, so every chunk counts as pending.
    assert (report.embedded, report.available, report.pending) == (0, False, 2)
    assert embedder.calls == calls
    embedder.available = True
    clock.advance(timedelta(seconds=60))
    assert w.embed().complete is True


def test_a_search_waits_on_the_short_query_timeout_and_indexing_on_the_long_one() -> None:
    server = FakeOllama(dimension=4)
    embedder = dense.OllamaEmbedder(
        "http://127.0.0.1:11434",
        timeout_s=30.0,
        query_timeout_s=5.0,
        transport=server.transport,
    )
    embedder.identity()
    embedder.embed_documents(["a document"])
    embedder.embed_query("a query")

    seen = [
        (
            r.method,
            r.url.path,
            json.loads(r.content)["input"][0] if r.content else None,
            r.extensions["timeout"]["read"],
        )
        for r in server.requests
    ]
    assert seen == [
        ("GET", "/api/tags", None, 5.0),
        # The first call loads the model, so it gets the cold timeout (D4.4r); the query that
        # follows within the keep_alive gets the short one.
        ("POST", "/api/embed", "search_document: dimension probe", 30.0),
        ("POST", "/api/embed", "search_document: a document", 30.0),
        ("POST", "/api/embed", "search_query: a query", 5.0),
    ]
    with pytest.raises(PaError):
        dense.OllamaEmbedder("http://127.0.0.1:11434", query_timeout_s=0)


# --- a bad chunk does not starve the rest --------------------------------------------------------


def _poison_world(w: World, *, count: int = 44, bad: tuple[int, ...] = (17,)) -> FakeEmbedder:
    fake = FakeEmbedder()
    w.dense = DenseIndex(w.store, fake, clock=VirtualClock(T0))
    w.index = ChunkIndex(w.store, w.dense, embed_on_index=False)
    ids = [
        w.event(f"synthetic note number {n} about the trip" + (" poisonword" if n in bad else ""))
        for n in range(count)
    ]
    for start in range(0, len(ids), 200):
        w.indexed(*ids[start : start + 200])
    return fake


@pytest.mark.parametrize("fault", ["rejected", "non_finite"])
def test_one_bad_chunk_does_not_starve_the_others_or_open_the_circuit(w: World, fault: str) -> None:
    fake = _poison_world(w)
    if fault == "rejected":
        fake.reject_containing = {"poisonword"}
    else:
        fake.corrupt_containing = {"poisonword"}

    report = w.embed()

    assert (report.embedded, report.skipped, report.pending) == (43, 1, 1)
    assert report.available is True
    assert report.complete is True  # nothing embeddable is left
    assert w.dense.circuit_open is False
    assert w.vector_count() == 43
    # Isolating the one bad chunk took a handful of calls, not one per chunk.
    assert len(fake.document_batches) <= 14

    batches = len(fake.document_batches)
    again = w.embed()
    assert (again.embedded, again.skipped, again.pending) == (0, 1, 1)
    assert len(fake.document_batches) == batches  # the bad chunk is not offered again

    result = w.search("trip")
    assert len(result.dense_chunk_ids) == 43
    assert DegradedReason.MISSING_VECTORS in result.degraded_reasons


def test_a_bad_chunk_is_tried_again_once_its_text_changes(w: World) -> None:
    fake = _poison_world(w, count=3, bad=(1,))
    fake.reject_containing = {"poisonword"}
    assert w.embed().skipped == 1
    fake.reject_containing = set()
    assert w.embed().embedded == 0  # same text: still skipped in this process
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER retrieval_chunks_fts_update")
        conn.execute(
            "UPDATE retrieval_chunks SET content_hash=? WHERE text LIKE '%poisonword%'",
            (content_hash("changed"),),
        )
    # The row now has a new hash, so the skip no longer matches it.
    assert w.embed().embedded == 1


def test_a_run_that_rejects_everything_makes_progress_and_never_opens_the_circuit(
    w: World,
) -> None:
    fake = _poison_world(w, count=60, bad=tuple(range(60)))
    fake.reject_containing = {"poisonword"}
    reports = [w.embed() for _ in range(8)]
    assert reports[-1].skipped == 60 and reports[-1].complete is True
    assert reports[0].skipped < 60  # the isolation budget bounded the first run
    assert [r.skipped for r in reports] == sorted(r.skipped for r in reports)
    assert all(r.available for r in reports)
    assert w.dense.circuit_open is False
    assert w.vector_count() == 0


def test_a_transport_failure_still_opens_the_circuit_and_keeps_every_chunk_pending(
    w: World,
) -> None:
    fake = _poison_world(w, count=5, bad=())
    fake.available = False
    report = w.embed()
    assert (report.available, report.embedded, report.skipped) == (False, 0, 0)
    assert w.dense.circuit_open is True


@pytest.mark.parametrize("status", [400, 413, 422])
def test_an_ollama_input_rejection_is_a_data_fault(status: int) -> None:
    server = FakeOllama(fail=status)
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)
    with pytest.raises(PaError) as caught:
        embedder.embed_documents(["synthetic text"])
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "boom" not in str(caught.value)


@pytest.mark.parametrize("status", [404, 408, 429, 500, 503])
def test_other_ollama_errors_are_not_data_faults(status: int) -> None:
    server = FakeOllama(fail=status)
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)
    with pytest.raises(PaError) as caught:
        embedder.embed_documents(["synthetic text"])
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


class PoisonOllama(FakeOllama):
    """A server that answers 400 to any batch that holds the word `poisonword`."""

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed" and b"poisonword" in request.content:
            self.requests.append(request)
            return httpx.Response(400, json={"error": "input rejected"})
        return super()._handle(request)


def test_ollama_rejecting_one_input_is_isolated_and_the_breaker_stays_closed(w: World) -> None:
    server = PoisonOllama(dimension=4)
    embedder = dense.OllamaEmbedder("http://127.0.0.1:11434", transport=server.transport)
    w.dense = DenseIndex(w.store, embedder, clock=VirtualClock(T0))
    w.index = ChunkIndex(w.store, w.dense, embed_on_index=False)
    ids = [w.event(f"synthetic note {n}" + (" poisonword" if n == 3 else "")) for n in range(9)]
    w.indexed(*ids)

    report = w.embed()

    assert (report.embedded, report.skipped, report.available) == (8, 1, True)
    assert w.dense.circuit_open is False


def test_a_malformed_query_vector_does_not_open_the_circuit(w: World) -> None:
    class NotFinite(FakeEmbedder):
        def embed_query(self, text: str) -> NDArray[np.float32]:
            return np.full(self.identity().dimension, np.nan, dtype=np.float32)

    w.dense = DenseIndex(w.store, NotFinite(), clock=VirtualClock(T0))
    w.index = ChunkIndex(w.store, w.dense, embed_on_index=False)
    w.indexed(w.event("synthetic trip to the coast"))

    assert w.search("coast").degraded_reasons == (DegradedReason.EMBEDDER_UNAVAILABLE,)
    assert w.dense.circuit_open is False


# --- the dense floor ------------------------------------------------------------


def test_a_chunk_below_the_cosine_floor_is_not_a_dense_candidate(tmp_path: Path) -> None:
    embedder = ScriptedEmbedder(
        documents={
            "alphamark": _vec(0.3, 0.954, 0, 0),
            "betamark": _vec(0.9, 0.436, 0, 0),
            "gammamark": _vec(0.6, 0.8, 0, 0),
        },
        queries={"zebra": _vec(1, 0, 0, 0), "unique": _vec(1, 0, 0, 0)},
    )
    world = build(tmp_path, embedder)
    try:
        for marker in ("alphamark", "betamark", "gammamark"):
            world.event(f"unique {marker} text")
        world.indexed(*world.providers.values())
        world.embed()
        for floor, expected in ((-1.0, 3), (0.5, 2), (0.95, 0)):
            world.dense = DenseIndex(world.store, embedder, min_cosine=floor)
            world.index = ChunkIndex(world.store, world.dense, embed_on_index=False)
            assert len(world.search("zebra").dense_chunk_ids) == expected, floor
        # Unrelated lexical hits are untouched by the floor.
        assert world.search("unique").lexical_chunk_ids
    finally:
        world.store.close()


# --- crowding and hubs ------------------------------------------------------------


def test_one_long_source_cannot_crowd_the_other_events_out_of_the_result(w: World) -> None:
    w.connection(MAIL, provider="gmail")
    paragraphs = ["trip " * 150 + f"paragraph {n}" for n in range(100)]
    big = w.event("Subject\n\n" + "\n\n".join(paragraphs), cid=MAIL, kind=EventKind.EMAIL)
    normal = [w.event(f"trip to the coast number {n} with friends") for n in range(5)]
    w.indexed(big, *normal)
    w.embed()
    big_chunks = {
        r["chunk_id"] for r in w.rows("SELECT chunk_id FROM retrieval_chunks WHERE event_id=?", big)
    }
    assert len(big_chunks) >= 50

    result = w.search("trip", limit=8)

    # The precondition: ranked alone, the lexical profile fills the whole page with the long source.
    page = w.index.search(
        ctx(),
        ChunkQuery.model_validate(
            {"corpora": (Corpus.PERSONAL,), "query": "trip", "cutoff": LATER, "now": LATER}
        ),
    )
    assert {h.chunk_id for h in page.hits} <= big_chunks
    events = [h.event_id for h in result.hits]
    assert set(normal) <= set(events)
    assert events.count(big) <= 2


def test_identical_copies_of_one_text_appear_once(w: World) -> None:
    hub = [w.event("trip hub text that was copied everywhere") for _ in range(6)]
    others = [w.event(f"trip to the coast number {n}") for n in range(3)]
    w.indexed(*hub, *others)
    w.embed()

    result = w.search("trip hub", limit=8)

    plain = w.index.search(
        ctx(),
        ChunkQuery.model_validate(
            {"corpora": (Corpus.PERSONAL,), "query": "trip hub", "cutoff": LATER, "now": LATER}
        ),
    )
    # The precondition: the lexical profile alone returns all six copies.
    assert [h.text for h in plain.hits].count("trip hub text that was copied everywhere") == 6
    texts = [h.text for h in result.hits]
    assert texts.count("trip hub text that was copied everywhere") == 1
    assert {h.event_id for h in result.hits} >= set(others)


def test_a_pinned_copy_is_kept_and_the_other_copies_still_drop(w: World) -> None:
    hub = [w.event("trip hub text that was copied everywhere") for _ in range(4)]
    w.indexed(*hub)
    w.embed()

    result = w.search("trip hub", limit=8, exact_ids=(hub[3],))

    assert [h.event_id for h in result.hits] == [hub[3]]


# --- many bad chunks, and the run-level budget ----------------------------------------------------


def test_more_than_two_hundred_bad_chunks_do_not_starve_the_good_ones_behind_them(
    w: World,
) -> None:
    fake = _poison_world(w, count=360, bad=tuple(range(300)))  # 300 bad, then 60 good
    fake.reject_containing = {"poisonword"}

    reports = []
    for _ in range(25):
        reports.append(w.embed())
        if w.vector_count() == 60:
            break

    # The good chunks are reached after the bad ones are walked past, within a bounded number of
    # runs, and the bad ones are skipped, never retried.
    assert w.vector_count() == 60
    assert len(reports) <= 20
    final = w.embed()
    assert (final.skipped, final.pending, final.complete) == (300, 300, True)
    batches = len(fake.document_batches)
    assert w.embed().embedded == 0
    assert len(fake.document_batches) == batches
    assert w.dense.circuit_open is False


def test_rejected_calls_are_budgeted_per_run_not_per_batch(w: World) -> None:
    fake = _poison_world(w, count=600, bad=tuple(range(0, 600, 3)))  # one in three is bad
    fake.reject_containing = {"poisonword"}

    runs = 0
    while runs < 40:
        runs += 1
        rejected, calls = fake.rejected_calls, len(fake.document_batches)
        report = w.embed()
        assert fake.rejected_calls - rejected <= MAX_FAULT_CALLS
        assert len(fake.document_batches) - calls <= 2 * MAX_FAULT_CALLS + 12
        if report.complete and report.pending == report.skipped and report.embedded == 0:
            break

    assert (w.vector_count(), w.embed().skipped) == (400, 200)
    assert runs <= 40


def test_a_dense_index_refuses_a_floor_that_is_not_a_cosine(w: World) -> None:
    for bad in (float("nan"), float("inf"), float("-inf"), 1.5, -1.5):
        with pytest.raises(PaError) as caught:
            DenseIndex(w.store, FakeEmbedder(), min_cosine=bad)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    for fine in (-1.0, 0.0, 0.2, 1.0):
        assert DenseIndex(w.store, FakeEmbedder(), min_cosine=fine).min_cosine == fine


def test_function_words_do_not_use_up_the_eight_lexical_words(w: World) -> None:
    """D4.13: a natural question has many function words; they are dropped before the first eight
    distinct words are taken, so the content word at the end of the question is still searched."""
    target = w.event("synthetic family reunion")
    w.indexed(target, w.event("synthetic unrelated note"))
    w.embed()
    chunk_of = {
        r["event_id"]: r["chunk_id"]
        for r in w.rows("SELECT event_id, chunk_id FROM retrieval_chunks")
    }
    question = "the plan to book the flight for the christmas trip in december with the family"

    result = w.search(question)  # twelve distinct words, seven of them content words

    assert DegradedReason.LEXICAL_QUERY_TRUNCATED not in result.degraded_reasons
    assert result.lexical_chunk_ids == (chunk_of[target],)


# --- D4.13: the embedding backfill walks forward instead of re-scanning every batch -----------


def many_observations(w: World, count: int) -> None:
    for start in range(0, count, chunk_index.MAX_INDEX_BATCH):
        items = [
            TextItem.model_validate(
                {
                    "source_kind": "page",
                    "source_ref": f"page_{n:06d}",
                    "text": f"synthetic observation number {n} about the coast",
                    "at": T0,
                }
            )
            for n in range(start, min(count, start + chunk_index.MAX_INDEX_BATCH))
        ]
        w.index.index_texts(ctx(), Corpus.OBSERVATION, items)


def test_the_backfill_reads_each_chunk_once_not_once_per_batch(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every batch of 50 used to restart its "chunks without a vector" scan at the first chunk, so
    embedding N chunks cost N squared row visits (17 to 55 chunks a second at 50,000 messages).
    SQLite virtual-machine steps are the deterministic measure of that work: the bound is far
    above the linear cost and far below the quadratic one."""
    total = 4000
    many_observations(w, total)
    steps = [0]
    original = w.store.db.reader

    @contextmanager
    def counting() -> Iterator[sqlite3.Connection]:
        with original() as conn:

            def tick() -> int:
                steps[0] += 1
                return 0

            conn.set_progress_handler(tick, 1000)
            yield conn

    monkeypatch.setattr(w.store.db, "reader", counting)

    report = w.embed(limit=500)
    embedded = report.embedded
    for _ in range(total // 500 + 2):
        if report.complete:
            break
        report = w.embed(limit=500)
        embedded += report.embedded

    assert embedded == total and report.complete
    assert steps[0] < BACKFILL_STEP_BOUND


def test_twenty_thousand_chunks_are_embedded_within_a_generous_bound(w: World) -> None:
    total = 20_000
    with w.store.writer.transaction() as conn:
        conn.executemany(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " event_id, connection_id, connection_generation, ordinal, span_start, span_end,"
            " header, text, content_hash, lexical_length, scan_flags, chunker_version, created_at,"
            " expires_at) VALUES (?,?,?,?,?,NULL,NULL,NULL,0,0,?,?,?,?,6,'[]',?,?,NULL)",
            (
                (
                    f"chk_{n:06d}",
                    OWNER,
                    "observation",
                    "page",
                    f"page_{n:06d}",
                    len(f"synthetic note {n}"),
                    "observation page",
                    f"synthetic note {n}",
                    content_hash(f"synthetic note {n}"),
                    CHUNKER_VERSION,
                    "2026-10-23T10:00:00.000000Z",
                )
                for n in range(total)
            ),
        )
    started = time.monotonic()
    report = w.embed(limit=500)
    embedded = report.embedded
    for _ in range(total // 500 + 2):
        if report.complete:
            break
        report = w.embed(limit=500)
        embedded += report.embedded
    elapsed = time.monotonic() - started

    assert embedded == total and report.complete
    assert w.vector_count() == total
    assert elapsed < 120  # about 10 s here; the per-batch re-scan took many times as long
