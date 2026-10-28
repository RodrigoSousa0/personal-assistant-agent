"""A synthetic world for the typed-memory retrieval tests (D4.14b): the conversation-memory world
(an owner, a control chat, the owner's entity) plus a third-party chat connection that facts and
obligations rest on, a chunk index with a dense lane (a deterministic fake embedder that knows a
few synonyms) and the memory index over it. Names and texts are synthetic."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EntityId, EventId, FactId, ObligationId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    normalise_when,
)
from pa.db.codec import to_text
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService
from pa.memory.memory_index import MemoryIndex
from pa.obligations.service import ObligationService
from tests.integration.conversation_support import (
    CONTROL_CONN,
    OTHER,
    OWNER,
    T0,
    ChatWorld,
    build_chat_world,
    owner_ctx,
)

__all__ = ["CONTROL_CONN", "OTHER", "OWNER", "SRC", "T0", "MemWorld", "build_mem_world"]

SRC = ConnectionId("conn_mem_third_party_chat")
OTHER_SRC = ConnectionId("conn_mem_other_owner_chat")
CONCEPTS = {
    "teeth": "dental",
    "dentist": "dental",
    "dental": "dental",
    "flight": "air",
    "plane": "air",
}


@dataclass
class MemWorld:
    chat: ChatWorld
    chunks: ChunkIndex
    dense: DenseIndex
    memory: MemoryIndex
    embedder: FakeEmbedder
    counter: int = 0
    bodies: dict[str, str] = field(default_factory=dict)
    providers: dict[str, str] = field(default_factory=dict)

    @property
    def store(self):  # type: ignore[no-untyped-def]  # a thin alias used by the tests
        return self.chat.store

    @property
    def ctx(self):  # type: ignore[no-untyped-def]  # a thin alias used by the tests
        return self.chat.ctx

    @property
    def scope(self) -> tuple[ConnectionId, ...]:
        return (SRC, CONTROL_CONN)

    def message(
        self,
        body: str,
        *,
        owner: OwnerId = OWNER,
        at: datetime = T0,
        key: str | None = None,
        ingested: datetime | None = None,
    ) -> EventId:
        """A third-party chat message sent at `at` (its anchor) and ingested at `ingested`
        (default: the same instant)."""
        self.counter += 1
        name = key or f"m{self.counter}"
        event_id = EventId(f"evt_mem_{owner}_{name}")
        connection = OTHER_SRC if owner == OTHER else SRC
        self.chat.store.events.record_source_event(
            owner_ctx(owner),
            SourceEvent(
                event_id=event_id,
                owner_id=owner,
                connection_id=connection,
                connection_generation=1,
                provider_id=f"msg_{name}",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="principal_third_party",
                resource_id="chat_third_party",
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=at,
                    zone="Europe/Brussels",
                ),
                observed_at=ingested or at,
                content_hash=content_hash(body),
            ),
            body,
        )
        self.bodies[str(event_id)] = body
        self.providers[str(event_id)] = f"msg_{name}"
        return event_id

    def retract(self, event_id: EventId) -> None:
        """The provider deletes the message: a later delete revision of the same object."""
        self.chat.store.events.record_source_event(
            self.ctx,
            SourceEvent(
                event_id=EventId(f"{event_id}_del"),
                owner_id=OWNER,
                connection_id=SRC,
                connection_generation=1,
                provider_id=self.providers[str(event_id)],
                revision="2",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.DELETE,
                provider_principal="principal_third_party",
                resource_id="chat_third_party",
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=T0 + timedelta(minutes=5),
                    zone="Europe/Brussels",
                ),
                observed_at=T0 + timedelta(minutes=5),
                content_hash=content_hash(""),
            ),
            "",
        )

    def entity(self, name: str, *, owner: OwnerId = OWNER) -> EntityId:
        return (
            IdentityService(self.store, self.chat.clock)
            .create_entity(owner_ctx(owner), name)
            .entity_id
        )

    def fact(
        self,
        subject: EntityId,
        predicate: str,
        value: str,
        support: EventId,
        *,
        authority: FactAuthority = FactAuthority.SOURCE,
        supersedes: tuple[FactId, ...] = (),
        key: str | None = None,
        start: datetime = T0,
        end: datetime | None = None,
        owner: OwnerId = OWNER,
        revision: int = 0,
    ) -> FactId:
        self.counter += 1
        body = self.bodies[str(support)]
        slot_revision = revision
        delta = FactDelta(
            mutation_key=key or f"fact-{self.counter}",
            subject_id=subject,
            predicate=predicate,
            operation=FactOperation.ASSERT,
            value=value,
            effective=TimeWindow(start=start, end=end, uncertain=False),
            observed_at=T0,
            evidence=(
                EvidenceRef(
                    source_event_id=support,
                    revision="1",
                    provider_id=self.providers[str(support)],
                    span_start=0,
                    span_end=min(len(body), 12),
                    observed_at=T0,
                ),
            ),
            authority=authority,
            supersedes=supersedes,
            expected_revision=slot_revision,
        )
        return FactService(self.store, self.chat.clock).apply(owner_ctx(owner), delta).fact_id

    def obligation(self, title: str, support: EventId, *, key: str) -> ObligationId:
        window = f"win_{key}"
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_windows (window_id, owner_id, connection_id,"
                " resource_id, state, opened_at, last_event_at, total_bytes, closed_at,"
                " close_reason) VALUES (?, ?, ?, 'chat_third_party', 'closed', ?, ?, 10, ?,"
                " 'quiet')",
                (window, OWNER, SRC, to_text(T0), to_text(T0), to_text(T0)),
            )
        body = self.bodies[str(support)]
        result = ObligationService(self.store).create_or_link(
            self.ctx,
            ObligationLinkCommand(
                owner_id=OWNER,
                connection_id=SRC,
                resource_id="chat_third_party",
                window_id=window,
                intent=LinkIntent.UPSERT,
                kind=ObligationKind.TRAVEL,
                state=ObligationState.ACTIVE,
                tentative=False,
                title=title,
                due=TimeWindow(start=T0 + timedelta(days=60), uncertain=False),
                when_key=normalise_when(key),
                evidence=(
                    EvidenceRef(
                        source_event_id=support,
                        revision="1",
                        provider_id=self.providers[str(support)],
                        span_start=0,
                        span_end=min(len(body), 12),
                        observed_at=T0,
                    ),
                ),
                requested_at=T0,
            ),
        )
        assert result.obligation_id is not None
        return result.obligation_id

    def memory_rows(self, owner: OwnerId = OWNER) -> list[tuple[str, str]]:
        with self.store.db.reader() as conn:
            return [
                (r[0], r[1])
                for r in conn.execute(
                    "SELECT source_ref, text FROM retrieval_chunks"
                    " WHERE owner_id=? AND corpus='memory' ORDER BY seq",
                    (owner,),
                )
            ]


def build_mem_world(tmp_path: Path, *, dense: bool = True, dimension: int = 128) -> MemWorld:
    chat = build_chat_world(tmp_path)
    for owner, conn_id in ((OWNER, SRC), (OTHER, OTHER_SRC)):
        chat.store.connections.register_connection(
            owner_ctx(owner),
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_third_party",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    embedder = FakeEmbedder(concepts=CONCEPTS, dimension=dimension)
    dense_index = DenseIndex(chat.store, embedder, min_cosine=0.05)
    chunks = ChunkIndex(chat.store, dense_index if dense else None)
    return MemWorld(
        chat=chat,
        chunks=chunks,
        dense=dense_index,
        memory=MemoryIndex(chat.store, chunks, chat.clock),
        embedder=embedder,
    )
