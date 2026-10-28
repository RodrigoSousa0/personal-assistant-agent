"""D5.6f acceptance 2: forgetting erases the owner's workflow and observation chunks.

`workflow` and `observation` chunks belong to no event and no connection (migration 016), so the
triggers that erase a forgotten connection's messages never reach them. The erase choke points
(`set_connection_state(FORGOTTEN)` and `erase_event_body`) delete them in the transaction that
already erases the rest, so no caller can forget without it. Real SQLite, a fake embedder (so the
vectors exist), and two owners: the other owner's rows must survive every case. Synthetic data.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    FlightOption,
    Money,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.ops.deletion_manifest import open_deletion_manifest
from pa.ops.secrets import SecretStore
from pa.workflows.approval import WorkflowApprovals
from pa.workflows.memory import ObservationCache, ObservationKind, WorkflowMemory
from pa.workflows.store import WorkflowStore
from tests.integration.workflow_support import workflow_a

NOW = datetime(2026, 10, 27, 9, tzinfo=UTC)
ALPHA = OwnerId("owner_erase_alpha")
BETA = OwnerId("owner_erase_beta")
ALPHA_CONN = ConnectionId("conn_alpha_chat")
ALPHA_SECOND = ConnectionId("conn_alpha_second")
BETA_CONN = ConnectionId("conn_beta_chat")
HASH_A = "sha256:" + "ab" * 32
HASH_B = "sha256:" + "cd" * 32


class MemoryBackend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.items[(service, username)]


def ctx(owner: OwnerId) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def offers(provider: str) -> list[FlightOption]:
    return [
        FlightOption(
            offer_id=f"FX-{100 + n}",
            provider=provider,
            page_url="https://flights-a.fixture.invalid/search",
            observed_at=NOW,
            departure_airport="BRU",
            arrival_airport="LIS",
            departure_at=datetime(2026, 12, 20, 8 + n, tzinfo=UTC),
            arrival_at=datetime(2026, 12, 20, 11 + n, tzinfo=UTC),
            price=Money(amount_minor=12000 + 500 * n, currency="EUR"),
            stops=0,
            duration_minutes=180,
            fare_conditions="Non-refundable",
            baggage="Cabin bag",
        )
        for n in range(2)
    ]


class World:
    """Two owners, each with an approved workflow indexed, two observations, a connection and one
    message; the chunks have vectors."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.clock = VirtualClock(NOW)
        self.index = ChunkIndex(
            store, DenseIndex(store, FakeEmbedder(dimension=64), clock=self.clock)
        )
        self.workflows = WorkflowStore(store, self.clock)
        self.memory = WorkflowMemory(store, self.workflows, self.clock, chunks=self.index)
        self.cache = ObservationCache(store, self.clock, chunks=self.index)
        approvals = WorkflowApprovals(self.workflows, self.memory)
        for owner, provider, conn in (
            (ALPHA, "AlphaAir", ALPHA_CONN),
            (BETA, "BetaAir", BETA_CONN),
        ):
            stored = self.workflows.save_candidate(ctx(owner), workflow_a())
            approvals.approve(ctx(owner), "flights_a", 1, stored.payload_hash)
            self.cache.store(
                ctx(owner), ObservationKind.FLIGHT_OFFERS, HASH_A, offers(provider), observed_at=NOW
            )
            self.cache.store(
                ctx(owner), ObservationKind.DEADLINES, HASH_B, offers(provider), observed_at=NOW
            )
            self.connect(owner, conn)
        self.connect(ALPHA, ALPHA_SECOND)
        self.event = self.message(ALPHA, ALPHA_CONN, "msg-alpha-1")

    def connect(self, owner: OwnerId, connection: ConnectionId) -> None:
        self.store.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=connection,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal=f"principal_{connection}",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )

    def message(self, owner: OwnerId, connection: ConnectionId, provider_id: str) -> EventId:
        body = f"synthetic message {provider_id}"
        event = SourceEvent(
            event_id=EventId(f"evt_{provider_id}"),
            owner_id=owner,
            connection_id=connection,
            connection_generation=1,
            provider_id=provider_id,
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal=f"principal_{connection}",
            resource_id="chat_family",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=NOW,
                zone="Europe/Brussels",
            ),
            observed_at=NOW,
            content_hash=content_hash(body),
        )
        assert self.store.events.record_source_event(ctx(owner), event, body)
        return event.event_id

    def count(self, sql: str, *args: object) -> int:
        with self.store.db.reader() as conn:
            return int(conn.execute(sql, args).fetchone()[0])

    def chunks(self, owner: OwnerId, corpus: str) -> int:
        return self.count(
            "SELECT count(*) FROM retrieval_chunks WHERE owner_id=? AND corpus=?", owner, corpus
        )

    def vectors(self, owner: OwnerId, corpus: str) -> int:
        return self.count(
            "SELECT count(*) FROM chunk_vectors v JOIN retrieval_chunks c ON c.chunk_id=v.chunk_id"
            " WHERE c.owner_id=? AND c.corpus=?",
            owner,
            corpus,
        )

    def fts(self, word: str) -> int:
        return self.count(
            "SELECT count(*) FROM retrieval_chunks_fts WHERE retrieval_chunks_fts MATCH ?", word
        )

    def forgotten_for(self, owner: OwnerId) -> bool:
        return all(self.chunks(owner, c) == self.vectors(owner, c) == 0 for c in _DERIVED)


_DERIVED = ("workflow", "observation")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    store = open_store(tmp_path / "pa.db", now=NOW)
    with store.writer.transaction() as conn:
        for owner in (ALPHA, BETA):
            conn.execute(
                "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (owner, to_text(NOW))
            )
    yield World(store)
    store.close()


def test_the_setup_has_text_and_vectors_for_both_owners_in_both_corpora(world: World) -> None:
    for owner in (ALPHA, BETA):
        assert world.chunks(owner, "workflow") == 1 == world.vectors(owner, "workflow")
        assert world.chunks(owner, "observation") == 4 == world.vectors(owner, "observation")
    assert world.fts("AlphaAir") == 4 and world.fts("BetaAir") == 4


def test_forgetting_a_connection_erases_the_owners_workflow_and_observation_chunks_only_theirs(
    world: World,
) -> None:
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.FORGOTTEN, NOW
    )
    # Text, vectors and the full-text copy: the owner's, in both corpora, none left.
    assert world.forgotten_for(ALPHA)
    assert world.fts("AlphaAir") == 0
    assert world.cache.lookup(
        ctx(ALPHA), ObservationKind.FLIGHT_OFFERS, HASH_A, FlightOption
    ) is None  # fmt: skip
    # The other owner keeps every row, vector and full-text row.
    assert world.chunks(BETA, "workflow") == 1 == world.vectors(BETA, "workflow")
    assert world.chunks(BETA, "observation") == 4 == world.vectors(BETA, "observation")
    assert world.fts("BetaAir") == 4
    assert world.cache.lookup(ctx(BETA), ObservationKind.FLIGHT_OFFERS, HASH_A, FlightOption)
    # The approved workflow stays in the store: forgetting is the index's erasure only.
    assert world.workflows.approved_for_family(ctx(ALPHA), "flight_search", "site_a")


def test_forgetting_one_of_the_owners_connections_erases_the_owners_derived_chunks(
    world: World,
) -> None:
    """The derived corpora belong to the owner, not to a connection: they carry no connection to
    say which forgotten connection they came from, so any forget of the owner's data clears them
    (rebuilt by one browser run and by `sync`)."""
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_SECOND, ConnectionState.FORGOTTEN, NOW
    )
    assert world.forgotten_for(ALPHA)
    assert world.chunks(BETA, "observation") == 4


def test_a_connection_that_is_already_forgotten_is_a_no_op_for_the_derived_chunks(
    world: World,
) -> None:
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.FORGOTTEN, NOW
    )
    world.cache.store(
        ctx(ALPHA), ObservationKind.FLIGHT_OFFERS, HASH_A, offers("AlphaAir"), observed_at=NOW
    )
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.FORGOTTEN, NOW
    )
    assert world.chunks(ALPHA, "observation") == 2  # nothing changed, so a repeat erases nothing


def test_a_pause_or_a_revoke_erases_nothing(world: World) -> None:
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.PAUSED, NOW
    )
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_SECOND, ConnectionState.REVOKED, NOW
    )
    assert world.chunks(ALPHA, "workflow") == 1 and world.chunks(ALPHA, "observation") == 4


def test_after_a_forget_sync_makes_the_approved_workflow_findable_again(world: World) -> None:
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.FORGOTTEN, NOW
    )
    nominee = dict(task_family="flight_search", site_key="site_a", phrase="flights to Lisbon")
    assert world.memory.search(ctx(ALPHA), **nominee) == ()
    world.memory.sync(ctx(ALPHA))
    assert [hit.workflow_id for hit in world.memory.search(ctx(ALPHA), **nominee)] == ["flights_a"]


def test_an_event_erase_empties_the_owners_observation_cache_and_keeps_the_workflow_index(
    world: World,
) -> None:
    erase_event_body(world.store, ctx(ALPHA), world.event)
    assert world.chunks(ALPHA, "observation") == 0 == world.vectors(ALPHA, "observation")
    assert world.fts("AlphaAir") == 0
    # The workflow index holds code-owned text no message produced: it stays.
    assert world.chunks(ALPHA, "workflow") == 1 == world.vectors(ALPHA, "workflow")
    # Another owner's cache is theirs.
    assert world.chunks(BETA, "observation") == 4 == world.vectors(BETA, "observation")
    assert world.fts("BetaAir") == 4
    # A repeat erase is harmless.
    erase_event_body(world.store, ctx(ALPHA), world.event)
    assert world.chunks(BETA, "observation") == 4


def test_the_manifest_reapply_that_forgets_a_connection_erases_them_too(tmp_path: Path) -> None:
    """A restored copy that still holds the data: the manifest lists the connection, the open
    reapplies the forget through the ordinary path, and the derived chunks go with it."""
    keyring = SecretStore(MemoryBackend())
    manifest = open_deletion_manifest(tmp_path / "data" / "deletion-manifest.jsonl", keyring)
    path = tmp_path / "pa.db"
    store = open_store(path, now=NOW, deletion_manifest=manifest)
    with store.writer.transaction() as conn:
        for owner in (ALPHA, BETA):
            conn.execute(
                "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (owner, to_text(NOW))
            )
    world = World(store)
    assert world.chunks(ALPHA, "observation") == 4
    store.close()

    # The manifest learns of a forget the database copy never saw (as after a restore).
    manifest.record_connection_forgotten(ALPHA, ALPHA_CONN, NOW, events=[])
    reopened = open_store(path, now=NOW, deletion_manifest=manifest)
    try:
        again = World.__new__(World)
        again.store = reopened
        assert again.forgotten_for(ALPHA)
        assert again.chunks(BETA, "workflow") == 1 and again.chunks(BETA, "observation") == 4
        state = reopened.connections.get_connection(ctx(ALPHA), ALPHA_CONN)
        assert state is not None and state.state is ConnectionState.FORGOTTEN
    finally:
        reopened.close()
