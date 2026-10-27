"""Synthetic world for the personal-procedure tests: two personas in one migrated store.

Nothing here touches a real model, account or chat. Models are `FunctionModel` scripts; the
personas and their preferences come from `sim/skills/development/personas.json`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, ObligationId, OwnerId, new_id
from pa.core.models import (
    ActivationReceipt,
    AnchorProvenance,
    CapabilityId,
    ClosurePredicate,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FeedbackCommand,
    FeedbackKind,
    FeedbackReceipt,
    Obligation,
    ObligationKind,
    ObligationState,
    PreconditionField,
    RevisionAuthority,
    RuntimeMode,
    ScheduleRepairRequest,
    ScheduleWindow,
    SkillManifest,
    SkillOrigin,
    SkillParameter,
    SkillPersonalization,
    SkillPrecondition,
    SkillProvenance,
    SkillVersion,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    ValidationCaseResult,
    ValidationReport,
    issue_trusted_context,
)
from pa.db.runs import EpisodeRepository
from pa.db.store import Store, open_store
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.skills.learning import LearningService
from pa.skills.registry import LearningMode, SkillRegistry
from pa.skills.validation import DevelopmentCase, DevelopmentValidator

NOW = datetime(2026, 10, 25, 9, 0, tzinfo=UTC)
SIM = Path(__file__).resolve().parents[2] / "sim" / "skills" / "development"
PERSONAS: list[dict[str, str]] = json.loads((SIM / "personas.json").read_text(encoding="utf-8"))[
    "personas"
]
OWNER_A = OwnerId(PERSONAS[0]["owner_id"])
OWNER_B = OwnerId(PERSONAS[1]["owner_id"])
FAMILY = "task-slot-preparation"
SKILL = "task-slot-preparation"
DESCRIPTION = "Prepare a study slot before a dated deadline for this owner."
BASE_BODY = (
    "# Prepare a task slot\n\nSteps:\n- Read the deadline and the calendar\n"
    "- Propose the earliest legal slot\n\nStop when:\n- No legal slot exists\n"
)


def fixture_ctx(owner: OwnerId) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def worker_ctx(owner: OwnerId) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.WORKER, RuntimeMode.FIXTURE)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """A UTC instant in October 2026."""
    return datetime(2026, 10, day, hour, minute, tzinfo=UTC)


def draft_json(
    steps: Sequence[str] = (
        "Read the deadline and the calendar",
        "Propose the earliest legal slot in the preferred part of the day",
    ),
    stops: Sequence[str] = ("No legal slot exists",),
    cited: Sequence[str] = (),
    goal: str = "Prepare study slots in the preferred part of the day",
) -> str:
    return json.dumps(
        dict(
            goal=goal,
            steps=list(steps),
            stop_conditions=list(stops),
            rationale="The owner corrected when to study",
            cited_preference_ids=list(cited),
        )
    )


class Script:
    """A scripted FunctionModel that records every request it receives."""

    def __init__(
        self, responses: Sequence[str | Exception], during: Callable[[], None] | None = None
    ) -> None:
        self.responses = responses
        self.during = during
        self.calls: list[Any] = []

    @property
    def model(self) -> FunctionModel:
        async def fn(messages: Any, info: Any) -> ModelResponse:
            self.calls.append((messages, info))
            if self.during is not None:
                self.during()
            value = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
            if isinstance(value, Exception):
                raise value
            return ModelResponse(
                parts=[TextPart(value)], usage=RequestUsage(input_tokens=300, output_tokens=60)
            )

        return FunctionModel(
            fn,
            model_name="synthetic-learning",
            profile={"supports_thinking": True, "supports_json_schema_output": True},
        )

    @property
    def transcript(self) -> str:
        return repr([messages for messages, _ in self.calls])


@dataclass(frozen=True)
class Correction:
    receipt: FeedbackReceipt
    event_id: EventId


class World:
    def __init__(self, store: Store, clock: VirtualClock) -> None:
        self.store = store
        self.clock = clock
        self.registry = SkillRegistry(store, clock)
        self.learning = LearningService(store, clock)
        self.feedback = FeedbackService(store, clock, self.learning)
        self.plain_feedback = FeedbackService(store, clock)
        self.validator = DevelopmentValidator(self.registry)
        self.subjects: dict[OwnerId, EntityId] = {}

    # --- sources and facts -------------------------------------------------------------------

    def add_owner(self, owner: OwnerId) -> None:
        ctx = fixture_ctx(owner)
        self.store.connections.register_connection(
            ctx,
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
        self.subjects[owner] = (
            IdentityService(self.store, self.clock).create_entity(ctx, "Synthetic Person").entity_id
        )

    def event(self, owner: OwnerId, key: str, body: str | None = None) -> EvidenceRef:
        text = body if body is not None else f"Synthetic evidence {key}"
        event = SourceEvent(
            event_id=EventId(f"evt_{owner}_{key}"),
            owner_id=owner,
            connection_id=ConnectionId(f"conn_{owner}"),
            connection_generation=1,
            provider_id=f"synthetic_{key}",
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
            content_hash=content_hash(text),
        )
        self.store.events.record_source_event(fixture_ctx(owner), event, text)
        return EvidenceRef(
            source_event_id=event.event_id,
            provider_id=event.provider_id,
            revision="1",
            span_start=0,
            span_end=9,
            observed_at=NOW,
        )

    def retract(self, owner: OwnerId, event_id: EventId) -> None:
        """The provider deletes the object `event_id` is a revision of (a retraction)."""
        ctx = fixture_ctx(owner)
        original = self.store.events.get_event(ctx, event_id)
        assert original is not None
        self.store.events.record_source_event(
            ctx,
            original.model_copy(
                update=dict(
                    event_id=EventId(f"{event_id}_deleted"),
                    revision="deleted",
                    event_kind=EventKind.DELETE,
                    content_hash=content_hash(""),
                    observed_at=NOW,
                )
            ),
            "",
        )

    def correction(
        self,
        owner: OwnerId,
        key: str,
        predicate: str,
        value: str,
        kind: FeedbackKind,
        *,
        service: FeedbackService | None = None,
    ) -> Correction:
        ref = self.event(owner, key)
        delta = FactDelta(
            mutation_key=f"mutation_{key}",
            subject_id=self.subjects[owner],
            predicate=predicate,
            operation=FactOperation.ASSERT,
            value=value,
            effective=TimeWindow(start=NOW, uncertain=False),
            observed_at=NOW,
            evidence=(ref,),
            authority=FactAuthority.OWNER,
            expected_revision=0,
        )
        command = FeedbackCommand(feedback_key=f"feedback_{key}", kind=kind, delta=delta)
        receipt = (service or self.feedback).apply(fixture_ctx(owner), command)
        return Correction(receipt, ref.source_event_id)

    # --- versions, validation, activation ----------------------------------------------------

    def enable(
        self, owner: OwnerId, mode: LearningMode = LearningMode.DEVELOPMENT, auto: bool = False
    ) -> None:
        self.registry.set_learning_policy(fixture_ctx(owner), mode, auto_activate_non_effect=auto)

    def manifest(
        self,
        owner: OwnerId,
        *,
        body: str = BASE_BODY,
        name: str = SKILL,
        version: str = "1",
        origin: SkillOrigin = SkillOrigin.AUTHORED,
        parent: str | None = None,
        capabilities: tuple[CapabilityId, ...] = (),
        parameters: tuple[SkillParameter, ...] = (),
        description: str = DESCRIPTION,
        preconditions: tuple[SkillPrecondition, ...] | None = None,
        trace: tuple[EventId, ...] = (),
    ) -> SkillManifest:
        return SkillManifest(
            owner_id=owner,
            name=name,
            version=version,
            family=FAMILY,
            description=description,
            preconditions=preconditions
            or (
                SkillPrecondition(field=PreconditionField.OBLIGATION_KIND, allowed=("deadline",)),
                SkillPrecondition(field=PreconditionField.TENTATIVE, allowed=("false",)),
            ),
            stop_conditions=("No legal slot exists",),
            required_capabilities=capabilities,
            parameters=parameters,
            body_sha256=sha(body),
            personalization=SkillPersonalization(
                goal="Prepare study slots", rationale="Owner authored", trace_event_ids=trace
            ),
            provenance=SkillProvenance(origin=origin, parent_version=parent),
        )

    def add_version(
        self,
        owner: OwnerId,
        *,
        body: str = BASE_BODY,
        name: str = SKILL,
        version: str = "1",
        origin: SkillOrigin = SkillOrigin.AUTHORED,
        parent: str | None = None,
        capabilities: tuple[CapabilityId, ...] = (),
        parameters: tuple[SkillParameter, ...] = (),
        description: str = DESCRIPTION,
        preconditions: tuple[SkillPrecondition, ...] | None = None,
    ) -> SkillVersion:
        ref = self.event(owner, f"trace_{name}_{version}")
        manifest = self.manifest(
            owner,
            body=body,
            name=name,
            version=version,
            origin=origin,
            parent=parent,
            capabilities=capabilities,
            parameters=parameters,
            description=description,
            preconditions=preconditions,
            trace=(ref.source_event_id,),
        )
        return self.registry.store_version(
            fixture_ctx(owner), manifest, body, support_event_ids=(ref.source_event_id,)
        )

    def report(
        self, owner: OwnerId, version: SkillVersion, *, passed: bool = True
    ) -> ValidationReport:
        return ValidationReport(
            report_id=new_id("report"),
            owner_id=owner,
            name=version.manifest.name,
            version=version.manifest.version,
            content_hash=version.content_hash,
            suite_id="dev-synthetic",
            development_only=True,
            cases=(ValidationCaseResult(case_id="dev-1", passed=passed, reason="synthetic"),),
            policy_ok=True,
            isolation_ok=True,
            leakage_ok=True,
            passed=passed,
            created_at=NOW,
        )

    def validate(
        self, owner: OwnerId, version: SkillVersion, *, passed: bool = True
    ) -> ValidationReport:
        return self.registry.record_validation(
            fixture_ctx(owner), self.report(owner, version, passed=passed)
        )

    def activate(
        self, owner: OwnerId, version: SkillVersion, report: ValidationReport
    ) -> ActivationReceipt:
        ctx = fixture_ctx(owner)
        name = version.manifest.name
        return self.registry.activate(
            ctx,
            name,
            version.manifest.version,
            report_id=report.report_id,
            expected_active_version=self.registry.active_version(ctx, name),
            expected_catalog_revision=self.registry.catalog_revision(ctx),
            reason="synthetic activation",
        )

    def install(self, owner: OwnerId, **changes: Any) -> SkillVersion:
        """Store, validate (hand-built passing report) and activate one version."""
        version = self.add_version(owner, **changes)
        self.activate(owner, version, self.validate(owner, version))
        return version

    # --- episodes, obligations, schedules ----------------------------------------------------

    def episode(self, owner: OwnerId, key: str) -> str:
        """A real episode: a source event, its job, and the persisted episode budget."""
        ref = self.event(owner, f"episode_{key}")
        ctx = fixture_ctx(owner)
        jobs = self.store.jobs.materialize_jobs(ctx, NOW)
        job = next(j for j in jobs if j.source_event_id == ref.source_event_id)
        return str(EpisodeRepository(self.store.db).get_or_create(ctx, job.job_id, NOW).episode_id)

    def obligation(
        self,
        owner: OwnerId,
        *,
        kind: ObligationKind = ObligationKind.DEADLINE,
        tentative: bool = False,
        due: TimeWindow | None = None,
    ) -> Obligation:
        ref = EvidenceRef(
            source_event_id=EventId(f"evt_{owner}_obligation"),
            provider_id="synthetic_obligation",
            revision="1",
            span_start=0,
            span_end=9,
            observed_at=NOW,
        )
        return Obligation(
            obligation_id=ObligationId(f"obl_{owner}"),
            owner_id=owner,
            creation_key=f"creation_{owner}",
            kind=kind,
            title="Synthetic report",
            state=ObligationState.ACTIVE,
            due=due or TimeWindow(end=at(28, 17), uncertain=False),
            tentative=tentative,
            evidence=(ref,),
            revision=1,
            closure=ClosurePredicate.SUBMISSION_RECEIPT,
            created_at=NOW,
            updated_at=NOW,
        )

    def schedule(self, owner: OwnerId) -> ScheduleRepairRequest:
        """Monday 26 Oct 2026 (CET): working 06:00-23:00 local, current block at 13:00 local."""
        return schedule_request(owner)

    def cases(self, owner: OwnerId) -> list[DevelopmentCase]:
        return [DevelopmentCase("dev-morning-or-evening", self.schedule(owner))]


def schedule_request(owner: OwnerId, **changes: Any) -> ScheduleRepairRequest:
    fields: dict[str, Any] = dict(
        owner_id=owner,
        owner_epoch=1,
        block_id="block_study",
        obligation_id=ObligationId("obl_study"),
        obligation_revision=1,
        calendar_id="synthetic_calendar",
        provider_event_id="synthetic_block",
        expected_provider_revision="etag_fixture",
        current=ScheduleWindow(start=at(26, 12), end=at(26, 13)),
        duration_minutes=60,
        working_windows=(ScheduleWindow(start=at(26, 5), end=at(26, 22)),),
        not_before=at(26, 5),
        due_at=at(28, 17),
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_synthetic_schedule"),
                provider_id="synthetic_schedule",
                revision="1",
                span_start=0,
                span_end=9,
                observed_at=NOW,
            ),
        ),
    )
    fields.update(changes)
    return ScheduleRepairRequest(**fields)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "skills.db") as store:
        built = World(store, VirtualClock(NOW))
        built.add_owner(OWNER_A)
        built.add_owner(OWNER_B)
        yield built
