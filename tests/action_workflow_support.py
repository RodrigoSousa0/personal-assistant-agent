"""Synthetic action workflows and a migrated store for the AD-35 tests. No real data."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.action_workflows.traces import SqliteActionTraceStore
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionTrace,
    ActionWorkflow,
    BindingClass,
    ConstValue,
    EffectClass,
    InputRef,
    InputSlot,
    PickedRef,
    PickSpec,
    ResultKind,
    SlotType,
    StepTool,
    TracedArg,
    TracedCall,
    payload_hash_of,
    shape_hash,
    shape_of_calls,
)
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    OwnerInterface,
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
from pa.db.store import Store, open_store

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
OWNER = OwnerId("owner_awf_a")
OTHER = OwnerId("owner_awf_b")


def ctx_of(
    owner: OwnerId = OWNER, channel: TrustedChannel = TrustedChannel.OWNER_CHAT
) -> TrustedContext:
    return issue_trusted_context(owner, channel, RuntimeMode.FIXTURE)


def _hash(seed: str) -> str:
    return shape_hash(
        shape_of_calls(
            [
                TracedCall(
                    index=0,
                    tool="calendar_read",
                    args=(TracedArg(name=seed, binding_class=BindingClass.CONST),),
                    result_kind=ResultKind.ITEMS,
                )
            ]
        )
    )


def reads_workflow(
    workflow_id: str = "aw_one", trace_id: str = "atr_one", shape: str = "a"
) -> ActionWorkflow:
    return ActionWorkflow(
        workflow_id=workflow_id,
        version=1,
        name="what-is-on",
        use_when="the owner asks what is on a day",
        inputs=(InputSlot(name="day", type=SlotType.DATE),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": InputRef(name="day")},
            ),
        ),
        effect_class=EffectClass.READS,
        shape_hash=_hash(shape),
        source_trace_id=trace_id,
    )


def changes_workflow(
    workflow_id: str = "aw_two", trace_id: str = "atr_two", shape: str = "b"
) -> ActionWorkflow:
    return ActionWorkflow(
        workflow_id=workflow_id,
        version=1,
        name="move-the-event",
        use_when="the owner asks to move an event",
        inputs=(InputSlot(name="when", type=SlotType.DATETIME),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": ConstValue(value="2026-11-30")},
            ),
            ActionStep(index=1, kind=ActionStepKind.PICK, pick=PickSpec(from_step=0)),
            ActionStep(
                index=2,
                kind=ActionStepKind.CHANGE,
                tool=StepTool.CALENDAR_MOVE,
                args={"event": PickedRef(step=1), "start": InputRef(name="when")},
            ),
        ),
        effect_class=EffectClass.CHANGES,
        shape_hash=_hash(shape),
        source_trace_id=trace_id,
    )


def trace_of(trace_id: str = "atr_one", turn: str = "turn_1", event: str = "evt_1") -> ActionTrace:
    return ActionTrace(
        trace_id=trace_id,
        turn_id=turn,
        message_event=event,
        interface=OwnerInterface.TELEGRAM,
        resource_id="chat_1",
        at=NOW,
        answered=True,
        calls=(TracedCall(index=0, tool="calendar_read", result_kind=ResultKind.ITEMS),),
    )


class _SeedingTraces(SqliteActionTraceStore):
    """The real trace store, over a world that first stores the trace's source message for the
    context's owner, as the chat path does before any tool call (the store refuses a source that
    does not exist)."""

    def __init__(self, world: World) -> None:
        super().__init__(world.store, world.clock)
        self._world = world

    def record(
        self, ctx: TrustedContext, trace: ActionTrace, extra_sources: Sequence[str] = ()
    ) -> bool:
        self._world.event(ctx.owner_id, trace.message_event)
        return super().record(ctx, trace, extra_sources)


class World:
    """One migrated store with two owners and the SQLite stores over it."""

    def __init__(self, folder: Path) -> None:
        self.clock = VirtualClock(NOW)
        self.store: Store = open_store(folder / "awf.db")
        with self.store.writer.transaction() as conn:
            for owner in (OWNER, OTHER):
                conn.execute(
                    "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)",
                    (owner, to_text(NOW)),
                )
        for owner in (OWNER, OTHER):
            self.store.connections.register_connection(
                ctx_of(owner),
                Connection(
                    connection_id=ConnectionId(f"conn_{owner}"),
                    owner_id=owner,
                    provider="synthetic",
                    provider_principal="synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                NOW,
            )
        self.workflows = SqliteActionWorkflowStore(self.store, self.clock)
        self.traces = _SeedingTraces(self)
        self.ctx = ctx_of()

    def event(self, owner: OwnerId, event_id: str, body: str = "a synthetic message") -> str:
        """Store a real source event of `owner` under `event_id` (once) and return the ID."""
        event = SourceEvent(
            event_id=EventId(event_id),
            owner_id=owner,
            connection_id=ConnectionId(f"conn_{owner}"),
            connection_generation=1,
            provider_id=f"synthetic_{event_id}",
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
        )
        self.store.events.record_source_event(ctx_of(owner), event, body)
        return event_id

    def hash_of(self, workflow: ActionWorkflow) -> str:
        return payload_hash_of(workflow)

    def draft(self, workflow: ActionWorkflow, event: str = "evt_1"):
        self.event(self.ctx.owner_id, event)
        return self.workflows.create_draft(
            self.ctx, workflow, workflow.source_trace_id, [f"event:{event}"]
        )
