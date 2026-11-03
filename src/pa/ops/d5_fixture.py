"""Synthetic D5 acceptance and a reusable seed for the integration owner's model check."""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.runtime import NextStepService
from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, JobId
from pa.core.models import (
    AnchorProvenance,
    Commitment,
    ContextCondition,
    ContextRequest,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQuery,
    FixedAppointment,
    ObligationKind,
    RevisionAuthority,
    RuntimeMode,
    ScheduleRepairRequest,
    ScheduleWindow,
    SourceEvent,
    SpecialistDomain,
    SpecialistDraft,
    SpecialistHandoff,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TriageExtraction,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService
from pa.obligations.preparations import PreparationService
from pa.obligations.service import ObligationService

FIXTURE_NOW = datetime(2026, 10, 24, 9, tzinfo=UTC)
STUDY_FIXTURE = Path(__file__).resolve().parents[3] / "sim/fixtures/chat/d4-study.json"


def fixture_role_model() -> FunctionModel:
    """Deterministic model responses, while real Agent handoffs and MCP execute normally."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if "ask_specialist" in names:
            if any(p.tool_name == "ask_specialist" for p in returns):
                return ModelResponse(parts=[TextPart("Preparation delegated.")])
            return ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "handoff")])
        if not returns:
            return ModelResponse(parts=[ToolCallPart(name, {}, name) for name in sorted(names)])
        content: Any = next(p.content for p in returns if p.tool_name == "current_context")
        if isinstance(content, dict):
            content = content.get("result", content)
        data = json.loads(content) if isinstance(content, str) else content
        draft = SpecialistDraft(
            next_step="Review the sourced preparation; execution remains open.",
            source_event_ids=tuple(EventId(s["id"]) for s in data["sources"]),
        )
        return ModelResponse(parts=[TextPart(draft.model_dump_json())])

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


def _triage_model(kind: ObligationKind) -> FunctionModel:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(
            p.content
            for m in reversed(messages)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        cancelled = "Cancel the synthetic study report" in prompt.split("NEW messages:")[-1]
        value = TriageExtraction(
            kind=kind,
            commitment=Commitment.CANCELLED if cancelled else Commitment.CONFIRMED,
            owner_must_act=True,
            when_quote="2026-10-26" if kind is ObligationKind.DEADLINE else "2026-10-25",
            destination_quote=None,
            origin_airport_quote=None,
            title="Synthetic preparation",
        )
        return ModelResponse(parts=[TextPart(value.model_dump_json())])

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


def _epoch(store: Store, ctx: TrustedContext) -> int:
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()[0]


def stage_d5_source(
    store: Store, ctx: TrustedContext, connection: ConnectionId, key: str, body: str
) -> EvidenceRef:
    """Stage one bounded synthetic observation, never private runtime or live provider data."""
    record = store.connections.get_connection(ctx, connection)
    if record is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "synthetic source connection missing")
    event = SourceEvent(
        event_id=EventId(f"evt_d5_{key}"),
        owner_id=ctx.owner_id,
        connection_id=connection,
        connection_generation=1,
        provider_id=f"d5_{key}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal=record.provider_principal,
        resource_id="fixture_schedule"
        if connection == ConnectionId("conn_d5_schedule")
        else "fixture_study",
        author_handle=record.provider_principal,
        observed_at=FIXTURE_NOW,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=FIXTURE_NOW,
            zone="Europe/Brussels",
        ),
        content_hash=content_hash(body),
    )
    store.events.record_source_event(ctx, event, body)
    return EvidenceRef(
        source_event_id=event.event_id,
        provider_id=event.provider_id,
        revision=event.revision,
        observed_at=event.observed_at,
        span_start=0,
        span_end=len(body),
    )


async def seed_d5_workflow(
    path: Path,
    domain: SpecialistDomain = SpecialistDomain.DEADLINE,
    *,
    calendar_busy: bool = False,
) -> SpecialistHandoff:
    """Source intake/triage is scripted; a caller can inject a real model only for D5 itself.

    `calendar_busy` adds the read-only `calendar_busy` tool (D3.15) to the handoff's tool scope.
    The runtime binds that tool to the handoff's own owner, so planning can read the owner's busy
    time (and run `check_travel_window` over the same projection) but never another owner's, and
    nothing it returns carries a title. Off by default: the existing replays keep their scope."""
    from pa.app import FIXTURE_OWNER, run_fixture_triage

    fixture_path = STUDY_FIXTURE
    kind = ObligationKind.DEADLINE
    cid = ConnectionId("conn_d4_study_chat")
    if domain is SpecialistDomain.SCHEDULE:
        kind, cid = ObligationKind.MEETING, ConnectionId("conn_d5_schedule")
        fixture = json.loads(STUDY_FIXTURE.read_text(encoding="utf-8"))
        fixture["connection_id"] = cid
        fixture["chats"][0]["chat_id"] = "fixture_schedule"
        fixture["chats"][0]["messages"][0].update(
            provider_message_id="d5_meeting_001",
            text="I will move my synthetic study block after the meeting changed on 2026-10-25.",
        )
        fixture_path = path.with_suffix(".schedule.json")
        fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    if not await run_fixture_triage(path, _triage_model(kind), fixture_path=fixture_path):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "D5 synthetic source triage failed")
    ctx = issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    clock = VirtualClock(FIXTURE_NOW)
    with open_store(path) as store:
        obligation = next(
            o for o in ObligationService(store).list_obligations(ctx) if o.kind is kind
        )
        with store.db.reader() as conn:
            job_id = JobId(
                conn.execute(
                    "SELECT job_id FROM jobs WHERE owner_id=?"
                    " AND connection_id=? AND kind='triage_window' ORDER BY created_at LIMIT 1",
                    (ctx.owner_id, cid),
                ).fetchone()[0]
            )
        query: tuple[FactQuery, ...] = ()
        history = ()
        schedule = None
        if domain is SpecialistDomain.SCHEDULE:
            subject = IdentityService(store, clock).resolve_handle(ctx, cid, "fixture_owner_handle")
            if subject is None:
                raise PaError(ErrorCategory.VERIFIER_FAILED, "synthetic owner identity missing")
            meeting = stage_d5_source(
                store,
                ctx,
                cid,
                "meeting",
                "Synthetic fixed meeting 11:00-12:00 UTC, 25 October 2026.",
            )
            slot = ScheduleWindow(
                start=FIXTURE_NOW + timedelta(days=1, hours=2),
                end=FIXTURE_NOW + timedelta(days=1, hours=3),
            )
            FactService(store, clock).apply(
                ctx,
                FactDelta(
                    mutation_key="d5_fixed_meeting",
                    subject_id=subject.entity_id,
                    predicate="calendar.meeting",
                    operation=FactOperation.ASSERT,
                    value=TimeWindow(start=slot.start, end=slot.end, uncertain=False),
                    effective=TimeWindow(start=FIXTURE_NOW, uncertain=False),
                    observed_at=FIXTURE_NOW,
                    evidence=(meeting,),
                    authority=FactAuthority.SOURCE,
                    expected_revision=0,
                ),
            )
            schedule = ScheduleRepairRequest(
                owner_id=ctx.owner_id,
                owner_epoch=_epoch(store, ctx),
                block_id="study-block",
                obligation_id=obligation.obligation_id,
                obligation_revision=obligation.revision,
                calendar_id="fixture_calendar",
                provider_event_id="fixture_study_block",
                expected_provider_revision="1",
                current=slot,
                duration_minutes=60,
                working_windows=(
                    ScheduleWindow(
                        start=FIXTURE_NOW + timedelta(days=1),
                        end=FIXTURE_NOW + timedelta(days=1, hours=8),
                    ),
                ),
                fixed=(
                    FixedAppointment(
                        appointment_id=meeting.provider_id,
                        revision=meeting.revision,
                        window=slot,
                        evidence=(meeting,),
                    ),
                ),
                not_before=FIXTURE_NOW + timedelta(days=1),
                due_at=FIXTURE_NOW + timedelta(days=1, hours=8),
                evidence=(meeting,),
            )
            policy = canonical_json(
                schedule.model_dump(
                    mode="json",
                    exclude={
                        "owner_id",
                        "owner_epoch",
                        "block_id",
                        "obligation_id",
                        "obligation_revision",
                        "evidence",
                        "fixed",
                    },
                )
            ).decode()
            ref = stage_d5_source(store, ctx, cid, "policy", policy)
            schedule = schedule.model_copy(
                update={"evidence": (ref,), "owner_epoch": _epoch(store, ctx)}
            )
            history = (ref.source_event_id,)
            query = (FactQuery(subject_id=subject.entity_id, predicate="calendar.meeting"),)
        return SpecialistHandoff(
            request_key=f"d5-{domain.value}",
            owner_id=ctx.owner_id,
            job_id=job_id,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            owner_epoch=_epoch(store, ctx),
            domain=domain,
            allowed_tool_ids=(
                *(("current_context", "schedule_candidates") if schedule else ("current_context",)),
                *(("calendar_busy",) if calendar_busy else ()),
            ),
            schedule=schedule,
            context=ContextRequest(
                condition=ContextCondition.B1,
                connection_ids=(cid,),
                trigger_event_ids=(obligation.evidence[0].source_event_id,),
                cutoff=FIXTURE_NOW,
                valid_at=FIXTURE_NOW,
                fact_queries=query,
                history_exact_ids=history,
            ),
        )


async def cancel_d5_deadline(path: Path) -> None:
    from pa.app import run_fixture_triage

    fixture = json.loads(STUDY_FIXTURE.read_text(encoding="utf-8"))
    fixture["chats"][0]["messages"].append(
        {
            "provider_message_id": "d5_cancel_001",
            "sender_handle": "fixture_owner_handle",
            "sent_at": "2026-10-24T08:05:00Z",
            "sender_zone": "Europe/Brussels",
            "text": "Cancel the synthetic study report for 2026-10-26.",
        }
    )
    fixture_path = path.with_suffix(".cancel.json")
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    if not await run_fixture_triage(
        path, _triage_model(ObligationKind.DEADLINE), fixture_path=fixture_path
    ):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "synthetic cancellation failed")


async def run_d5_demo(path: Path | None = None, model: Model | None = None) -> dict[str, Any]:
    """Run both D5 workflows; injected models are reserved for the owner's serialized check."""
    from pa.app import FIXTURE_OWNER

    path = path or Path(tempfile.mkdtemp(prefix="pa-d5-")) / "demo.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb"):
            pass
    except FileExistsError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "D5 demonstration needs a new database") from exc
    deadline = await seed_d5_workflow(path)
    schedule = await seed_d5_workflow(path, SpecialistDomain.SCHEDULE)
    ctx = issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(path) as store:
        epoch = _epoch(store, ctx)
        deadline = deadline.model_copy(update={"owner_epoch": epoch})
        service = NextStepService(store, VirtualClock(FIXTURE_NOW), model or fixture_role_model())
        first = await service.prepare(ctx, deadline)
        second = await service.prepare(ctx, schedule)
        replay = await service.prepare(ctx, schedule)
        result: dict[str, Any] = {
            "fixture_only": True,
            "effects_dispatched": 0,
            "deadline_status": first.result.status,
            "schedule_status": second.result.status,
            "repair_state": second.result.repair.state.value if second.result.repair else None,
            "mcp_protocol": second.trace.protocol_version,
            "mcp_calls": second.trace.called_tools,
            "separate_specialist": second.trace.specialist_calls > 0
            and second.trace.orchestrator_calls > 0,
            "replay_no_new_inference": replay == second,
            "episode_calls": [first.trace.budget.calls_used, second.trace.budget.calls_used],
        }
        # A new explicit correction source invalidates prior output before another inference.
        correction = stage_d5_source(
            store,
            ctx,
            schedule.context.connection_ids[0],
            "correction",
            "Owner correction: the meeting is now 12:00-13:00 UTC.",
        )
        subject = schedule.context.fact_queries[0].subject_id
        old = second.preparation.request.fact_pins[0]
        FactService(store, VirtualClock(FIXTURE_NOW)).apply(
            ctx,
            FactDelta(
                mutation_key="d5_meeting_correction",
                subject_id=subject,
                predicate="calendar.meeting",
                operation=FactOperation.ASSERT,
                value=TimeWindow(
                    start=FIXTURE_NOW + timedelta(days=1, hours=3),
                    end=FIXTURE_NOW + timedelta(days=1, hours=4),
                    uncertain=False,
                ),
                effective=TimeWindow(start=FIXTURE_NOW, uncertain=False),
                observed_at=FIXTURE_NOW,
                evidence=(correction,),
                authority=FactAuthority.OWNER,
                supersedes=(old.fact_id,),
                expected_revision=1,
            ),
        )
        result["correction_invalidates_preparation"] = (
            PreparationService(store, VirtualClock(FIXTURE_NOW)).get(
                ctx, second.preparation.proposal_id
            )
            is None
        )
        with store.db.reader() as conn:
            result["correction_purges_output"] = (
                conn.execute(
                    "SELECT output_json FROM specialist_runs WHERE owner_id=? AND request_key=?",
                    (ctx.owner_id, schedule.request_key),
                ).fetchone()[0]
                is None
            )
    await cancel_d5_deadline(path)
    with open_store(path) as store:
        obligation = ObligationService(store).get_obligation(ctx, deadline.obligation_id)
        result["cancellation_retires_obligation"] = (
            obligation is not None and obligation.state.value == "cancelled"
        )
        with store.db.reader() as conn:
            result["cancellation_retires_reminder"] = (
                conn.execute(
                    "SELECT count(*) FROM jobs"
                    " WHERE owner_id=? AND obligation_id=? AND state IN ('pending','leased')",
                    (ctx.owner_id, deadline.obligation_id),
                ).fetchone()[0]
                == 0
            )
        scheduled = ObligationService(store).get_obligation(ctx, schedule.obligation_id)
        result["schedule_obligation_remains_open"] = (
            scheduled is not None and scheduled.state.value == "active"
        )
    checks = (
        result["deadline_status"] == "needs_context",
        result["schedule_status"] == "proposed",
        result["repair_state"] == "proposed",
        result["separate_specialist"],
        result["replay_no_new_inference"],
        result["correction_invalidates_preparation"],
        result["correction_purges_output"],
        result["cancellation_retires_obligation"],
        result["cancellation_retires_reminder"],
        result["schedule_obligation_remains_open"],
    )
    if not all(checks):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "D5 demonstration acceptance failed")
    return result
