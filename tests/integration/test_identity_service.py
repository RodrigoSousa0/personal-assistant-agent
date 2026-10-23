"""Identity confirmation exercises retained provider evidence, never display-name matching."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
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

T0 = datetime(2026, 10, 23, 10, tzinfo=UTC)


def context(channel: TrustedChannel = TrustedChannel.CLI) -> TrustedContext:
    return issue_trusted_context(OwnerId("owner_a"), channel, RuntimeMode.FIXTURE)


def support(
    store: Store, connection: str = "conn_a", key: str = "one", generation: int = 1
) -> EvidenceRef:
    ctx = context()
    cid = ConnectionId(connection)
    if store.connections.get_connection(ctx, cid) is None:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=cid,
                owner_id=ctx.owner_id,
                provider="synthetic",
                provider_principal="principal_a",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    body = "Synthetic retained identity evidence"
    event = SourceEvent(
        event_id=EventId(f"evt_{connection}_{key}"),
        owner_id=ctx.owner_id,
        connection_id=cid,
        connection_generation=generation,
        provider_id=f"message_{key}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_a",
        resource_id="synthetic_chat",
        author_handle="handle_a",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=T0,
            zone="Europe/Brussels",
        ),
        observed_at=T0,
        content_hash=content_hash(body),
    )
    store.events.record_source_event(ctx, event, body)
    return EvidenceRef(
        source_event_id=event.event_id,
        provider_id=event.provider_id,
        revision=event.revision,
        observed_at=event.observed_at,
        span_start=0,
        span_end=9,
    )


def test_same_names_have_distinct_persistent_owner_scoped_entities(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    owner = issue_trusted_context(OwnerId("owner_a"), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    other = issue_trusted_context(OwnerId("owner_b"), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    path = tmp_path / "identity.db"
    with open_store(path) as store:
        identity = IdentityService(store, VirtualClock(T0))
        first = identity.create_entity(owner, "Synthetic Person")
        second = identity.create_entity(owner, "Synthetic Person")
        assert first.entity_id != second.entity_id
        assert identity.get_entity(other, first.entity_id) is None
    with open_store(path) as store:
        assert IdentityService(store, VirtualClock(T0)).get_entity(owner, first.entity_id) == first


def test_exact_handle_confirmation_collision_namespace_and_erasure(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        first = identity.create_entity(context(), "Synthetic Person")
        second = identity.create_entity(context(), "Synthetic Person")
        ref = support(store)
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None
        assert (
            identity.confirm_alias(
                context(), first.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
            == first
        )
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), second.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.AMBIGUOUS
        second_ref = support(store, "conn_b")
        identity.confirm_alias(
            context(), second.entity_id, ConnectionId("conn_b"), "handle_a", second_ref
        )
        assert identity.resolve_handle(context(), ConnectionId("conn_b"), "handle_a") == second
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "HANDLE_A") is None
        erase_event_body(store, context(), ref.source_event_id)
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None
        assert identity.resolve_handle(context(), ConnectionId("conn_b"), "handle_a") == second
        with store.db.reader() as db:
            assert db.execute("SELECT COUNT(*) FROM alias_sources").fetchone()[0] == 1


@pytest.mark.parametrize("bad", ["handle_b", " handle_a", "HANDLE_A"])
def test_alias_rejects_names_or_normalized_handle_guesses(tmp_path: Path, bad: str) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), bad)
        ref = support(store)
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(context(), entity.entity_id, ConnectionId("conn_a"), bad, ref)
        assert exc.value.category is ErrorCategory.INVALID_INPUT


def test_alias_keeps_all_declared_source_support_and_denies_foreign_target(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), "Synthetic Person")
        first = support(store)
        second = support(store, key="two")
        for ref in (first, second):
            identity.confirm_alias(
                context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
        with store.db.reader() as db:
            assert db.execute("SELECT COUNT(*) FROM alias_sources").fetchone()[0] == 2
        other = issue_trusted_context(OwnerId("owner_b"), TrustedChannel.CLI, RuntimeMode.FIXTURE)
        assert identity.resolve_handle(other, ConnectionId("conn_a"), "handle_a") is None
        foreign = identity.create_entity(other, "Synthetic Person")
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), foreign.entity_id, ConnectionId("conn_a"), "handle_a", first
            )
        assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        erase_event_body(store, context(), first.source_event_id)
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None


def test_paused_alias_is_not_resolved_or_confirmed(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), "Synthetic Person")
        ref = support(store)
        identity.confirm_alias(context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", ref)
        store.connections.set_connection_state(
            context(), ConnectionId("conn_a"), ConnectionState.PAUSED, T0
        )
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.STALE_REVISION


def test_current_owner_confirmation_refreshes_stale_same_entity_alias(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), "Synthetic Person")
        old_ref = support(store)
        identity.confirm_alias(
            context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", old_ref
        )
        store.connections.set_connection_state(
            context(), ConnectionId("conn_a"), ConnectionState.PAUSED, T0
        )
        store.connections.set_connection_state(
            context(), ConnectionId("conn_a"), ConnectionState.ACTIVE, T0
        )
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None
        current = support(store, key="current", generation=3)
        identity.confirm_alias(
            context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", current
        )
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") == entity
        erase_event_body(store, context(), old_ref.source_event_id)
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") == entity


@pytest.mark.parametrize(
    "fields",
    [
        {"revision": "forged"},
        {"provider_id": "forged"},
        {"span_end": 10000},
    ],
)
def test_alias_confirmation_validates_exact_source_fields(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), "Synthetic Person")
        ref = support(store).model_copy(update=fields)
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        assert identity.resolve_handle(context(), ConnectionId("conn_a"), "handle_a") is None


def test_alias_cannot_use_different_connection_or_erased_evidence(tmp_path: Path) -> None:
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "identity.db") as store:
        identity = IdentityService(store, VirtualClock(T0))
        entity = identity.create_entity(context(), "Synthetic Person")
        ref = support(store)
        support(store, "conn_b")
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), entity.entity_id, ConnectionId("conn_b"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        erase_event_body(store, context(), ref.source_event_id)
        with pytest.raises(PaError) as exc:
            identity.confirm_alias(
                context(), entity.entity_id, ConnectionId("conn_a"), "handle_a", ref
            )
        assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE
