"""Executable synthetic D4 acceptance, using the same services as normal fixture intake.

The scripted model supplies one typed extraction. Everything after that is code-owned;
there is no Ollama client, external effect, personal account or private runtime directory.
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId
from pa.core.models import (
    AnchorProvenance,
    Commitment,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQueryStatus,
    FactReceipt,
    FeedbackCommand,
    FeedbackKind,
    FixedAppointment,
    ObligationKind,
    PreparationRequest,
    ProjectionRequest,
    RevisionAuthority,
    RuntimeMode,
    ScheduleRepairRequest,
    ScheduleWindow,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TriageExtraction,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.core_projection import ProjectionService
from pa.memory.facts import FactService
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.obligations.planning import repair_schedule
from pa.obligations.preparations import PreparationService
from pa.obligations.service import ObligationService

CID = ConnectionId("conn_d4_study_chat")
T0 = datetime(2026, 10, 24, 9, tzinfo=UTC)
STUDY_FIXTURE = Path(__file__).resolve().parents[3] / "sim/fixtures/chat/d4-study.json"


def _require(value: bool, name: str) -> bool:
    if not value:
        raise PaError(ErrorCategory.VERIFIER_FAILED, f"D4 fixture failed: {name}")
    return True


def _epoch(store: Store, ctx: TrustedContext) -> int:
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()[0]


def _source(store: Store, ctx: TrustedContext, key: str, text: str) -> EvidenceRef:
    event = SourceEvent(
        event_id=EventId(f"evt_d4_{key}"),
        owner_id=ctx.owner_id,
        connection_id=CID,
        connection_generation=1,
        provider_id=f"d4_{key}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.CALENDAR_CHANGE if key == "meeting" else EventKind.MESSAGE,
        provider_principal="fixture_owner_handle",
        resource_id="fixture_study",
        author_handle="fixture_owner_handle",
        observed_at=T0,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=T0,
            zone="Europe/Brussels",
        ),
        content_hash=content_hash(text),
    )
    store.events.record_source_event(ctx, event, text)
    return EvidenceRef(
        source_event_id=event.event_id,
        provider_id=event.provider_id,
        revision="1",
        observed_at=T0,
        span_start=0,
        span_end=len(text),
    )


def _delta(
    subject: EntityId,
    key: str,
    ref: EvidenceRef,
    value: TimeWindow | str,
    *,
    predicate: str = "calendar.meeting",
    revision: int = 0,
    supersedes: tuple[FactReceipt, ...] = (),
) -> FactDelta:
    return FactDelta(
        mutation_key=f"d4_{key}",
        subject_id=subject,
        predicate=predicate,
        operation=FactOperation.ASSERT,
        value=value,
        effective=TimeWindow(start=T0, uncertain=False),
        observed_at=T0,
        evidence=(ref,),
        authority=FactAuthority.OWNER,
        expected_revision=revision,
        supersedes=tuple(pin.fact_id for pin in supersedes),
    )


async def run_d4_demo(db_path: Path | None = None) -> dict[str, object]:
    """Create one fresh synthetic database and verify the complete local D4 spine."""
    # Lazy import avoids making the CLI's fixture branch initialize itself recursively.
    from pa.app import FIXTURE_OWNER, run_fixture_triage

    path = db_path or Path(tempfile.mkdtemp(prefix="pa-d4-")) / "demo.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exclusive creation closes the exists()/open race and never overwrites a prior DB.
        with path.open("xb"):
            pass
    except FileExistsError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "D4 demonstration needs a new database") from exc
    calls = 0

    def extraction(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        result = TriageExtraction(
            kind=ObligationKind.DEADLINE,
            commitment=Commitment.CONFIRMED,
            owner_must_act=True,
            when_quote="2026-10-26",
            destination_quote=None,
            origin_airport_quote=None,
            title="Prepare synthetic study report",
        )
        return ModelResponse(parts=[TextPart(result.model_dump_json())])

    model = FunctionModel(
        extraction, profile={"supports_thinking": True, "supports_json_schema_output": True}
    )
    _require(
        await run_fixture_triage(path, model, fixture_path=STUDY_FIXTURE), "source publication"
    )
    before = calls
    _require(await run_fixture_triage(path, model, fixture_path=STUDY_FIXTURE), "durable replay")
    report: dict[str, object] = {
        "fixture_only": True,
        "model_calls": calls,
        "replay_no_new_inference": _require(calls == before == 1, "unchanged replay"),
        "effects_dispatched": 0,
    }
    ctx = issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    clock = VirtualClock(T0)
    # Reopening here proves that intake results, identities and facts survive a DB restart.
    with open_store(path) as store:
        subject = IdentityService(store, clock).resolve_handle(ctx, CID, "fixture_owner_handle")
        if subject is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "fixture identity is unavailable")
        obligations = ObligationService(store).list_obligations(ctx)
        _require(len(obligations) == 1, "one open obligation")
        obligation = obligations[0]
        # D4.10: the quoted date is resolved in code, so the deadline is a date-only end of day.
        _require(
            not obligation.due.uncertain
            and obligation.due.start is None
            and obligation.due.end == datetime(2026, 10, 26, 22, 59, 59, tzinfo=UTC)
            and obligation.due.label == "2026-10-26",
            "quoted deadline resolves to its end of day",
        )
        candidate = FactService(store, clock).query(
            ctx,
            subject.entity_id,
            "obligation.deadline.when",
            valid_at=T0,
            known_at=clock.now(),
            connection_ids=(CID,),
        )
        report["source_fact_task_joined"] = _require(
            candidate.status is FactQueryStatus.UNCERTAIN
            and len(candidate.assertions) == 1
            and candidate.assertions[0].authority is FactAuthority.CANDIDATE
            and all(ref in obligation.evidence for ref in candidate.assertions[0].evidence),
            "source, candidate fact and task share canonical evidence",
        )
        # Admit all correction evidence before the reviewed preview. Source arrivals also
        # invalidate old context, so an edit cannot bind a preview from before its evidence.
        initial = _source(store, ctx, "meeting", "Synthetic meeting: 25 October, 10:00-11:00 UTC.")
        changed = _source(store, ctx, "changed", "Correction: meeting is 11:00-12:00 UTC.")
        style_ref = _source(store, ctx, "style", "Use concise preparation summaries.")
        horizon = _source(store, ctx, "horizon", "Planning horizon: 25 October 09:00-17:00 UTC.")
        old_window = TimeWindow(
            start=T0 + timedelta(days=1, hours=1),
            end=T0 + timedelta(days=1, hours=2),
            uncertain=False,
        )
        changed_slot = ScheduleWindow(
            start=T0 + timedelta(days=1, hours=2),
            end=T0 + timedelta(days=1, hours=3),
        )
        new_window = TimeWindow(start=changed_slot.start, end=changed_slot.end, uncertain=False)
        facts = FactService(store, clock)
        original = facts.apply(ctx, _delta(subject.entity_id, "original", initial, old_window))
        historical = clock.now()
        pages = ProjectionService(store, clock)
        pages.publish(
            ctx,
            ProjectionRequest(
                page_id="meeting-only",
                subject_id=subject.entity_id,
                connection_ids=(CID,),
                predicates=("calendar.meeting",),
                valid_at=T0,
            ),
        )
        page = pages.publish(
            ctx,
            ProjectionRequest(
                page_id="owner-context",
                subject_id=subject.entity_id,
                connection_ids=(CID,),
                predicates=("calendar.meeting", "style.response"),
                valid_at=T0,
            ),
        )
        preps = PreparationService(store, clock)

        def prepare(
            key: str, content: str, pins: tuple[FactReceipt, ...], refs: tuple[EvidenceRef, ...]
        ) -> str:
            proposal = preps.prepare(
                ctx,
                PreparationRequest(
                    request_key=key,
                    owner_epoch=_epoch(store, ctx),
                    obligation_id=obligation.obligation_id,
                    expected_obligation_revision=obligation.revision,
                    content=content,
                    evidence=(*obligation.evidence, *refs),
                    fact_pins=pins,
                ),
            )
            return proposal.proposal_id

        draft = prepare("initial", "Detailed next-step preparation.", (original,), (initial,))
        clock.advance(timedelta(seconds=1))
        command = FeedbackCommand(
            feedback_key="d4_meeting_correction",
            kind=FeedbackKind.FACT,
            delta=_delta(
                subject.entity_id,
                "changed",
                changed,
                new_window,
                revision=1,
                supersedes=(original,),
            ),
        )
        correction = pages.submit_edit(ctx, page.page_id, page.content_hash, command)
        current = facts.query(
            ctx,
            subject.entity_id,
            "calendar.meeting",
            valid_at=T0,
            known_at=clock.now(),
            connection_ids=(CID,),
        )
        earlier = facts.query(
            ctx,
            subject.entity_id,
            "calendar.meeting",
            valid_at=T0,
            known_at=historical,
            connection_ids=(CID,),
        )
        report["correction_changes_current_answer"] = _require(
            len(current.assertions) == 1 and current.assertions[0].value == new_window,
            "correction changes current answer",
        )
        report["earlier_known_answer_preserved"] = _require(
            len(earlier.assertions) == 1 and earlier.assertions[0].value == old_window,
            "earlier knowledge answer",
        )
        report["stale_preparation_invalidated"] = _require(
            preps.get(ctx, draft) is None, "stale preparation"
        )
        pages.refresh(ctx, "meeting-only")
        pages.refresh(ctx, "owner-context")
        stale_rejected = False
        try:
            pages.submit_edit(
                ctx,
                page.page_id,
                page.content_hash,
                command.model_copy(update={"feedback_key": "d4_stale_edit"}),
            )
        except PaError as exc:
            stale_rejected = exc.category is ErrorCategory.STALE_REVISION
        report["stale_edit_rejected"] = _require(stale_rejected, "stale page edit")
        default_text = "Detailed next-step preparation."
        prepare("before-style", default_text, (correction.fact,), (changed,))
        clock.advance(timedelta(seconds=1))
        style = FeedbackService(store, clock).apply(
            ctx,
            FeedbackCommand(
                feedback_key="d4_style",
                kind=FeedbackKind.STYLE,
                delta=_delta(
                    subject.entity_id, "style", style_ref, "concise", predicate="style.response"
                ),
            ),
        )
        style_answer = facts.query(
            ctx,
            subject.entity_id,
            "style.response",
            valid_at=T0,
            known_at=clock.now(),
            connection_ids=(CID,),
        )
        concise = (
            len(style_answer.assertions) == 1 and style_answer.assertions[0].value == "concise"
        )
        next_text = "Next: prepare the study report." if concise else default_text
        next_id = prepare(
            "after-style", next_text, (correction.fact, style.fact), (changed, style_ref)
        )
        next_draft = preps.get(ctx, next_id)
        report["preference_changes_next_preparation"] = _require(
            next_draft is not None and next_draft.request.content != default_text,
            "style affects next preparation",
        )
        # The explicit horizon is fixture policy; it is not inferred from the date-only task.
        fixed = (
            FixedAppointment(
                appointment_id="fixture-meeting",
                revision="changed-1",
                window=changed_slot,
                evidence=(changed,),
            ),
        )
        repair_request = ScheduleRepairRequest(
            owner_id=ctx.owner_id,
            owner_epoch=_epoch(store, ctx),
            block_id="study-block",
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            calendar_id="fixture-calendar",
            provider_event_id="fixture-study-block",
            expected_provider_revision="block-1",
            current=fixed[0].window,
            duration_minutes=60,
            fixed=fixed,
            working_windows=(
                ScheduleWindow(start=T0 + timedelta(days=1), end=T0 + timedelta(days=1, hours=8)),
            ),
            not_before=T0 + timedelta(days=1),
            due_at=T0 + timedelta(days=1, hours=8),
            evidence=(*obligation.evidence, horizon),
        )
        repaired = repair_schedule(ctx, repair_request)
        report["repair_state"] = repaired.state.value
        _require(
            repaired.state.value == "proposed" and repaired.slot is not None,
            "legal changed-meeting repair",
        )
        report["fixed_appointments_unchanged"] = _require(
            repair_request.fixed == fixed, "fixed appointments unchanged"
        )
        pages.refresh(ctx, "owner-context")
        pages.refresh(ctx, "meeting-only")
        _require(erase_event_body(store, ctx, changed.source_event_id), "source erasure")
        mixed = pages.refresh(ctx, "owner-context")
        report["mixed_page_refreshed"] = _require(
            mixed is not None
            and mixed.fact_pins == (style.fact,)
            and changed.source_event_id not in mixed.source_event_ids,
            "mixed page keeps only retained support",
        )
        report["sole_page_erased"] = _require(
            pages.get(ctx, "meeting-only") is None and pages.refresh(ctx, "meeting-only") is None,
            "sole-support page erased",
        )
        _require(preps.get(ctx, next_id) is None, "erasure invalidates buffered preparation")
        remaining = facts.query(
            ctx,
            subject.entity_id,
            "calendar.meeting",
            valid_at=T0,
            known_at=clock.now(),
            connection_ids=(CID,),
        )
        _require(not remaining.assertions, "erasure cannot resurrect superseded meeting")
    return report
