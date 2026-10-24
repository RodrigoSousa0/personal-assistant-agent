"""Actual SDK serialization and durable local publication against synthetic sources."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from pa.agents.context_builder import ContextBuilder
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    BuiltContext,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextDraft,
    ContextRequest,
    DraftStatus,
    EventKind,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQuery,
    ObligationState,
    OperationalObligation,
    PreparedContext,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService

NOW = datetime(2026, 10, 24, 9, tzinfo=UTC)
OWNER = OwnerId("owner_gate")
CID = ConnectionId("conn_gate")
EVENT = EventId("evt_gate")


@dataclass
class World:
    store: Store
    clock: VirtualClock
    ctx: TrustedContext
    built: BuiltContext

    def erase(self) -> None:
        with self.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE source_events SET retention='erased' WHERE owner_id=? AND event_id=?",
                (OWNER, EVENT),
            )


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    ctx = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    clock = VirtualClock(NOW)
    with open_store(tmp_path / "gate.db") as store:
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=CID,
                owner_id=OWNER,
                provider="synthetic",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        body = "Synthetic trigger private-marker"
        store.events.record_source_event(
            ctx,
            SourceEvent(
                event_id=EVENT,
                owner_id=OWNER,
                connection_id=CID,
                connection_generation=1,
                provider_id="synthetic_message",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="synthetic",
                resource_id="synthetic_chat",
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=NOW,
                    zone="Europe/Brussels",
                ),
                observed_at=NOW,
                content_hash=content_hash(body),
            ),
            body,
        )
        built = ContextBuilder(store, clock).build_with_trace(
            ctx,
            ContextRequest(
                condition=ContextCondition.C0,
                connection_ids=(CID,),
                trigger_event_ids=(EVENT,),
                cutoff=NOW,
                valid_at=NOW,
            ),
        )
        yield World(store, clock, ctx, built)


def gate_for(world: World) -> Any:
    from pa.agents.output_gate import OutputGate

    return OutputGate(world.store, world.clock)


async def admit(gate: Any, world: World, prepared: PreparedContext, **changes: Any) -> int:
    from pa.agents.request_guard import request_hook

    count = 0

    async def transport(request: httpx2.Request) -> httpx2.Response:
        nonlocal count
        count += 1
        if changes.pop("erase_in_flight", False):
            world.erase()
        return httpx2.Response(
            200,
            json={
                "id": "synthetic_completion",
                "object": "chat.completion",
                "created": 1,
                "model": "pa-qwen3.5-4b:8k",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "{}"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    kwargs: dict[str, Any] = {
        "model": "pa-qwen3.5-4b:8k",
        "messages": [
            {"role": "system", "content": prepared.prompt.system_prompt},
            {"role": "user", "content": prepared.prompt.user_prompt},
        ],
        "max_tokens": 1024,
        "reasoning_effort": "none",
        "stream": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "ContextDraft",
                "schema": json.loads(prepared.prompt.output_schema_json),
            },
        },
    }
    kwargs.update({k: v for k, v in changes.items() if k != "erase_in_flight"})
    async with AsyncOpenAI(
        api_key="synthetic",  # pragma: allowlist secret  (offline fixture, not a credential)
        base_url="http://127.0.0.1:11434/v1",
        max_retries=0,
        http_client=DefaultAsyncHttpxClient(
            transport=httpx2.MockTransport(transport),
            event_hooks={"request": [request_hook]},
        ),
    ) as client:
        with gate.observe(world.ctx, prepared):
            await client.chat.completions.create(**kwargs)
    return count


def draft() -> ContextDraft:
    return ContextDraft(
        status=DraftStatus.SUPPORTED, text="Synthetic buffered output", cited_event_ids=(EVENT,)
    )


def test_prepare_revalidates_canonical_excerpt(world: World) -> None:
    gate = gate_for(world)
    selection = world.built.selection
    bad_excerpt = selection.trigger[0].model_copy(update={"text": "forged source"})
    forged = world.built.model_copy(
        update={"selection": selection.model_copy(update={"trigger": (bad_excerpt,)})}
    )
    with pytest.raises(PaError, match="invalid_input"):
        gate.prepare(world.ctx, forged)


def test_prepare_rejects_missing_operational_ledger(world: World) -> None:
    gate = gate_for(world)
    item = OperationalObligation(
        obligation_id=ObligationId("obligation_missing"), state=ObligationState.ACTIVE, revision=1
    )
    built = world.built.model_copy(
        update={"selection": world.built.selection.model_copy(update={"operational": (item,)})}
    )
    with pytest.raises(PaError, match="stale_revision"):
        gate.prepare(world.ctx, built)


@pytest.mark.anyio
async def test_fact_projection_is_canonical_and_mutation_invalidates_ready(world: World) -> None:
    subject = (
        IdentityService(world.store, world.clock)
        .create_entity(world.ctx, "Synthetic gate subject")
        .entity_id
    )
    facts = FactService(world.store, world.clock)
    command = FactDelta(
        mutation_key="gate_fact",
        subject_id=subject,
        predicate="destination",
        operation=FactOperation.ASSERT,
        value="north",
        effective=TimeWindow(start=NOW, uncertain=False),
        observed_at=NOW,
        evidence=(world.built.selection.trigger[0].evidence,),
        authority=FactAuthority.SOURCE,
        expected_revision=0,
    )
    facts.apply(world.ctx, command)
    built = ContextBuilder(world.store, world.clock).build_with_trace(
        world.ctx,
        ContextRequest(
            condition=ContextCondition.B1,
            connection_ids=(CID,),
            trigger_event_ids=(EVENT,),
            cutoff=NOW,
            valid_at=NOW,
            fact_queries=(FactQuery(subject_id=subject, predicate="destination"),),
        ),
    )
    gate = gate_for(world)
    slot = built.selection.facts[0]
    forged_slot = slot.model_copy(
        update={"assertions": (slot.assertions[0].model_copy(update={"value": "forged"}),)}
    )
    forged = built.model_copy(
        update={"selection": built.selection.model_copy(update={"facts": (forged_slot,)})}
    )
    with pytest.raises(PaError, match="stale_revision"):
        gate.prepare(world.ctx, forged)
    prepared = gate.prepare(world.ctx, built)
    await admit(gate, world, prepared)
    gate.publish(world.ctx, prepared.ticket, draft())
    facts.apply(
        world.ctx,
        command.model_copy(
            update={"mutation_key": "changed_fact", "expected_revision": 1, "value": "south"}
        ),
    )
    with pytest.raises(PaError, match="stale_revision"):
        gate.take(world.ctx, prepared.ticket)


@pytest.mark.anyio
async def test_actual_request_admits_then_local_handoff_consumes_once(world: World) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    assert gate.trace(world.ctx, prepared.ticket).admitted_event_ids == ()
    with pytest.raises(PaError, match="permission_denied"):
        gate.publish(world.ctx, prepared.ticket, draft())
    assert await admit(gate, world, prepared) == 1
    trace = gate.trace(world.ctx, prepared.ticket)
    assert trace.admitted_event_ids == (EVENT,)
    assert trace.accounting is not None
    assert trace.accounting.input_bytes > len(prepared.prompt.user_prompt.encode())
    gate.publish(world.ctx, prepared.ticket, draft())
    assert gate.take(world.ctx, prepared.ticket) == draft()
    assert gate.take(world.ctx, prepared.ticket) is None
    with world.store.db.reader() as conn:
        row = conn.execute("SELECT * FROM context_buffers").fetchone()
        assert row["output_json"] is None
        assert "private-marker" not in row["trace_json"] + row["manifest_json"]


@pytest.mark.anyio
@pytest.mark.parametrize("point", ("before", "during", "ready"))
async def test_erasure_invalidates_pending_and_ready_output(world: World, point: str) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    if point == "before":
        world.erase()
    if point in {"before", "during"}:
        with pytest.raises(PaError) as exc:
            await admit(gate, world, prepared, erase_in_flight=point == "during")
        assert exc.value.category is ErrorCategory.STALE_REVISION
    else:
        await admit(gate, world, prepared)
        gate.publish(world.ctx, prepared.ticket, draft())
        world.erase()
    with pytest.raises(PaError, match="stale_revision"):
        gate.take(world.ctx, prepared.ticket)
    with world.store.db.reader() as conn:
        row = conn.execute("SELECT state, output_json FROM context_buffers").fetchone()
        assert tuple(row) == ("invalidated", None)


@pytest.mark.anyio
async def test_ticket_cannot_be_replayed_or_modified(world: World) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    forged = prepared.model_copy(
        update={"prompt": prepared.prompt.model_copy(update={"user_prompt": "forged"})}
    )
    with pytest.raises(PaError, match="permission_denied"):
        await admit(gate, world, forged)
    await admit(gate, world, prepared)
    with pytest.raises(PaError, match="permission_denied"):
        await admit(gate, world, prepared)
    wrong = prepared.ticket.model_copy(update={"nonce": "wrong"})
    with pytest.raises(PaError, match="permission_denied"):
        gate.publish(world.ctx, wrong, draft())


@pytest.mark.anyio
async def test_foreign_owner_and_unsupported_citation_are_denied(world: World) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    other = issue_trusted_context(
        OwnerId("owner_other"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE
    )
    with pytest.raises(PaError, match="permission_denied"):
        gate.take(other, prepared.ticket)
    await admit(gate, world, prepared)
    with pytest.raises(PaError, match="invalid_input"):
        gate.publish(
            world.ctx,
            prepared.ticket,
            draft().model_copy(update={"cited_event_ids": (EventId("evt_unknown"),)}),
        )


@pytest.mark.anyio
async def test_rollback_restores_ready_payload_and_restart_can_consume(world: World) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    await admit(gate, world, prepared)
    gate.publish(world.ctx, prepared.ticket, draft())
    with (
        pytest.raises(RuntimeError, match="rollback"),
        world.store.writer.transaction() as conn,
    ):
        conn.execute("UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=?", (OWNER,))
        assert conn.execute("SELECT output_json FROM context_buffers").fetchone()[0] is None
        raise RuntimeError("rollback")
    assert gate_for(world).take(world.ctx, prepared.ticket) == draft()


@pytest.mark.anyio
async def test_ready_buffer_survives_database_close_and_reopen(
    world: World, tmp_path: Path
) -> None:
    from pa.agents.output_gate import OutputGate

    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    await admit(gate, world, prepared)
    gate.publish(world.ctx, prepared.ticket, draft())
    world.store.close()
    with open_store(tmp_path / "gate.db") as reopened:
        restarted = OutputGate(reopened, world.clock)
        assert restarted.take(world.ctx, prepared.ticket) == draft()
        assert restarted.take(world.ctx, prepared.ticket) is None


@pytest.mark.anyio
@pytest.mark.parametrize("change", ("messages", "response_format", "extra_body"))
async def test_rejects_changed_or_oversized_wire_request(world: World, change: str) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    fields = {
        "messages": [{"role": "user", "content": "injected"}],
        "response_format": {"type": "json_object"},
        "extra_body": {"unexpected": "x" * 7000},
    }
    with pytest.raises(PaError):
        await admit(gate, world, prepared, **{change: fields[change]})
    assert gate.trace(world.ctx, prepared.ticket).admitted_event_ids == ()


@pytest.mark.anyio
async def test_native_description_relocation_is_bound_without_weakening_schema(
    world: World,
) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    schema = json.loads(prepared.prompt.output_schema_json)
    description = schema.pop("description")
    native = {
        "type": "json_schema",
        "json_schema": {
            "name": "ContextDraft",
            "description": description,
            "schema": schema,
        },
    }
    assert await admit(gate, world, prepared, response_format=native) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("mutation", ("body", "connection", "ledger"))
async def test_source_or_ledger_mutation_discards_ready(world: World, mutation: str) -> None:
    gate = gate_for(world)
    prepared = gate.prepare(world.ctx, world.built)
    await admit(gate, world, prepared)
    gate.publish(world.ctx, prepared.ticket, draft())
    with world.store.writer.transaction() as conn:
        if mutation == "body":
            conn.execute("UPDATE source_bodies SET body='changed synthetic source'")
        elif mutation == "connection":
            conn.execute("UPDATE connections SET state='paused',generation=generation+1")
        else:
            conn.execute(
                "INSERT INTO obligations (obligation_id,owner_id,creation_key,connection_id,"
                "resource_id,kind,title,state,tentative,due_json,evidence_json,revision,closure,"
                "created_at,updated_at) VALUES ('obligation_gate',?,?,?,'chat','other','Synthetic',"
                "'active',0,'{}','[]',1,'owner_verified',?,?)",
                (
                    OWNER,
                    content_hash("synthetic ledger"),
                    CID,
                    "2026-10-24T09:00:00.000000Z",
                    "2026-10-24T09:00:00.000000Z",
                ),
            )
        row = conn.execute("SELECT state,output_json FROM context_buffers").fetchone()
        assert tuple(row) == ("invalidated", None)
    with pytest.raises(PaError, match="stale_revision"):
        gate.take(world.ctx, prepared.ticket)
