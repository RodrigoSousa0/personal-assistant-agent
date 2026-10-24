"""One serialized real-model draft through the complete local admission boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai import Agent, models
from pydantic_ai.output import NativeOutput

from pa.agents.context_builder import ContextBuilder
from pa.agents.llm import build_agent_model
from pa.agents.output_gate import OutputGate
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextDraft,
    ContextRequest,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]


async def test_real_native_draft_is_admitted_and_consumed_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    now = datetime(2026, 10, 24, 9, tzinfo=UTC)
    clock = VirtualClock(now)
    owner, cid, eid = OwnerId("owner_live_fixture"), ConnectionId("conn_fixture"), EventId("evt_7")
    ctx = issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(tmp_path / "fixture.db") as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=cid,
                owner_id=owner,
                provider="fixture",
                provider_principal="fixture",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            now,
        )
        body = "Synthetic: the dentist appointment moved to Friday 10:00."
        store.events.record_source_event(
            ctx,
            SourceEvent(
                event_id=eid,
                owner_id=owner,
                connection_id=cid,
                connection_generation=1,
                provider_id="fixture_7",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="fixture",
                resource_id="fixture",
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=now,
                    zone="Europe/Brussels",
                ),
                observed_at=now,
                content_hash=content_hash(body),
            ),
            body,
        )
        built = ContextBuilder(store, clock).build_with_trace(
            ctx,
            ContextRequest(
                condition=ContextCondition.C0,
                connection_ids=(cid,),
                trigger_event_ids=(eid,),
                cutoff=now,
                valid_at=now,
                question="State the appointment time and cite its source event ID.",
            ),
        )
        gate = OutputGate(store, clock)
        prepared = gate.prepare(ctx, built)
        model = build_agent_model(Settings())
        try:
            agent = Agent(
                model,
                output_type=NativeOutput(ContextDraft),
                system_prompt=prepared.prompt.system_prompt,
                retries=0,
            )
            with gate.observe(ctx, prepared):
                result = await agent.run(prepared.prompt.user_prompt)
            gate.publish(ctx, prepared.ticket, result.output)
            assert gate.take(ctx, prepared.ticket) == result.output
            assert gate.take(ctx, prepared.ticket) is None
            trace = gate.trace(ctx, prepared.ticket)
            assert trace.admitted_event_ids == (eid,)
            assert trace.accounting is not None
            assert trace.accounting.estimated_input_tokens <= 6144
        finally:
            await model.client.close()
