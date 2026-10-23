"""The default builder exercises real SQLite retrieval and temporal services together."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQuery,
    FactQueryStatus,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService

NOW = datetime(2026, 10, 23, 12, tzinfo=UTC)


@pytest.mark.parametrize("condition", list(ContextCondition))
@pytest.mark.parametrize("unavailable_history_source", [False, True])
def test_default_context_builder_composes_sqlite_retrieval_and_facts(
    tmp_path: Path,
    condition: ContextCondition,
    unavailable_history_source: bool,
) -> None:
    from pa.agents.context_builder import ContextBuilder

    ctx = issue_trusted_context(
        OwnerId("synthetic_owner"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE
    )
    connection_id = ConnectionId("synthetic_connection")
    clock = VirtualClock(NOW)
    with open_store(tmp_path / "composed.db") as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=connection_id,
                owner_id=ctx.owner_id,
                provider="fixture",
                provider_principal="synthetic_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        events = []
        for name, body in (
            ("trigger", "Where is the synthetic appointment?"),
            ("history", "Synthetic appointment location is north."),
        ):
            event = SourceEvent(
                event_id=EventId(f"synthetic_{name}"),
                owner_id=ctx.owner_id,
                connection_id=connection_id,
                connection_generation=1,
                provider_id=name,
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="synthetic_principal",
                resource_id="synthetic_thread",
                observed_at=NOW,
                content_hash=content_hash(body),
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=NOW,
                    zone="Europe/Brussels",
                ),
            )
            store.events.record_source_event(ctx, event, body)
            events.append(event)
        subject = IdentityService(store, clock).create_entity(ctx, "Synthetic Person").entity_id
        FactService(store, clock).apply(
            ctx,
            FactDelta(
                mutation_key="synthetic_location",
                subject_id=subject,
                predicate="location",
                operation=FactOperation.ASSERT,
                value="north",
                authority=FactAuthority.SOURCE,
                effective=TimeWindow(start=NOW, uncertain=False),
                observed_at=NOW,
                expected_revision=0,
                evidence=(
                    EvidenceRef(
                        source_event_id=events[1].event_id,
                        provider_id=events[1].provider_id,
                        revision="1",
                        observed_at=NOW,
                        span_start=0,
                        span_end=9,
                    ),
                ),
            ),
        )
        selected = ContextBuilder(store, clock).build(
            ctx,
            ContextRequest(
                condition=condition,
                connection_ids=(
                    (connection_id, ConnectionId("synthetic_unavailable"))
                    if unavailable_history_source
                    else (connection_id,)
                ),
                trigger_event_ids=(events[0].event_id,),
                cutoff=NOW,
                valid_at=NOW,
                history_query="appointment",
                history_exact_ids=(events[1].event_id,),
                fact_queries=(FactQuery(subject_id=subject, predicate="location"),),
            ),
        )
        assert selected.owner_id == ctx.owner_id
        assert selected.trigger[0].text == "Where is the synthetic appointment?"
        assert len(canonical_json(selected)) <= 6144
        if condition.allows_history:
            assert tuple(e.evidence.source_event_id for e in selected.history) == (
                events[1].event_id,
            )
            assert selected.history[0].text == "Synthetic appointment location is north."
            assert set(e.evidence.source_event_id for e in selected.history) <= set(
                selected.candidate_ids
            )
        else:
            assert selected.history == ()
        if condition.allows_temporal:
            assert selected.facts[0].status is FactQueryStatus.SUPPORTED
            assert selected.facts[0].assertions[0].value == "north"
        else:
            assert selected.facts == ()
