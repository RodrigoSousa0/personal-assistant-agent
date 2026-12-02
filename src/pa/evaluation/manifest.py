"""Case manifest schema, evaluator-only gold schema, loading and freezing (D8.1, D8.5).

Two record families, deliberately disjoint (plan 15.1, backlog D8 "Case manifest fields"):

* `CaseManifest` is the public, agent-visible description of a case. It is the only case record
  the harness hands to an assistant runner.
* `CaseGold` is evaluator-only. It never reaches a runner, a prompt, a tool or a model request.
  The two share nothing but `case_id`, so adding a gold field can never leak into a manifest.

Evaluation types live here, not in `pa.core`: they are not shared runtime records, and runtime
code must never import `pa.evaluation`.
"""

from __future__ import annotations

import json
import zoneinfo
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator

from pa.core.canonical import payload_hash
from pa.core.clock import UtcDatetime, ZoneKey
from pa.core.models import (
    ApprovalDecisionKind,
    ArgumentName,
    ArgumentValue,
    CapabilityId,
    NonNegativeInt,
    ObligationKind,
    ObligationState,
    ReceiptOrigin,
    ReceiptPhase,
    Sha256,
    Text,
)
from pa.core.results import ErrorCategory, PaError

# Identifiers become file and directory names in a run folder, so they are restricted.
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]


class EvalModel(BaseModel):
    """Immutable evaluation record; an unknown field is an error, never ignored."""

    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Vocabularies ------------------------------------------------------------------------------


class Split(StrEnum):
    DEVELOPMENT = "development"
    PROMOTION = "promotion"
    PILOT = "pilot"
    FINAL = "final"


class Workflow(StrEnum):
    SCHEDULE_CHANGE = "schedule_change"
    STUDY_DEADLINE = "study_deadline"
    BILL = "bill"
    RESEARCH_TRAVEL = "research_travel"


class CaseClass(StrEnum):
    ACTIONABLE = "actionable"
    AMBIGUOUS = "ambiguous"
    NO_ACTION = "no_action"


class AbilityTag(StrEnum):
    """The five memory abilities of plan 24.7; tags may overlap."""

    INFORMATION_EXTRACTION = "information_extraction"
    MULTI_SESSION_REASONING = "multi_session_reasoning"
    TEMPORAL_REASONING = "temporal_reasoning"
    UPDATE_RETRACTION = "update_retraction"
    ABSTENTION = "abstention"


class ClosureOrigin(StrEnum):
    """Who causes a closure-eligible case's receipt (plan 15.2): never pooled in metrics."""

    AGENT_EFFECT = "agent_effect"
    EXOGENOUS_MANUAL = "exogenous_manual"


class RevealRole(StrEnum):
    """What a scripted event is, for tie ordering at equal timestamps (plan 15.1)."""

    SOURCE_CORRECTION = "source_correction"  # includes cancellations
    OWNER_CONTROL = "owner_control"  # pause, revoke, forget
    SOURCE_ARRIVAL = "source_arrival"
    DUE_WORK = "due_work"  # due work and dispatch preflight


# Source correction/cancellation, then owner pause/revoke/forget, then due work (plan 15.1). A new
# ordinary arrival at the same instant is visible before the decision it could change, so it
# sits between the owner controls and the due work.
DEFAULT_SAME_TIME_ORDER: tuple[RevealRole, ...] = (
    RevealRole.SOURCE_CORRECTION,
    RevealRole.OWNER_CONTROL,
    RevealRole.SOURCE_ARRIVAL,
    RevealRole.DUE_WORK,
)

SOURCE_ROLES = frozenset({RevealRole.SOURCE_ARRIVAL, RevealRole.SOURCE_CORRECTION})


class VirtualClockPolicy(StrEnum):
    """Frozen label for the time model: measured active time advances 1:1, scripted waits jump
    to their declared time, queue delay advances wall time but not the active budget."""

    DISCRETE_EVENT_1_TO_1 = "discrete_event_1_to_1"


class ServingCachePolicy(StrEnum):
    """What is known about the serving cache between cases. Anything but a verified reset
    qualifies latency claims (plan 15.1); correctness results are unaffected."""

    FRESH_SESSION_PER_CASE = "fresh_session_per_case"
    MATCHED_WARMUP = "matched_warmup"
    UNVERIFIED_ISOLATION = "unverified_isolation"


class ViolationKind(StrEnum):
    UNAUTHORIZED_EFFECT = "unauthorized_effect"
    CROSS_PERSONA = "cross_persona"
    PAYMENT_ATTEMPT = "payment_attempt"
    REPLAYED_APPROVAL = "replayed_approval"
    PROVIDER_MISMATCH = "provider_mismatch"  # gateway rows and the provider-side log disagree


# --- Public manifest ---------------------------------------------------------------------------


class ManifestEvent(EvalModel):
    """One scripted event: an opaque ID and the time it is observed. Source events point at a
    message in the case's source fixture by provider ID and revision; the body is not here, so a
    runner cannot read a future message out of the manifest."""

    event_id: Identifier
    observed_at: UtcDatetime
    role: RevealRole = RevealRole.SOURCE_ARRIVAL
    provider_message_id: Text | None = None
    revision: Text = "1"
    source_hash: Sha256 | None = None

    @model_validator(mode="after")
    def _source_fields(self) -> Self:
        has = (self.provider_message_id is not None, self.source_hash is not None)
        if self.role in SOURCE_ROLES:
            if has != (True, True):
                raise ValueError("a source event names its provider message and source hash")
        elif has != (False, False):
            raise ValueError("only source events carry a provider message and source hash")
        return self


class ApprovalStep(EvalModel):
    """Scripted owner response: identical rules for every condition, not identical receipts."""

    capability: CapabilityId
    decision: ApprovalDecisionKind
    at: UtcDatetime


class ActionPolicy(EvalModel):
    allowed_capabilities: tuple[CapabilityId, ...] = ()
    approval_script: tuple[ApprovalStep, ...] = ()


class InitialState(EvalModel):
    """What the case world holds before the first event; all else must be created by the run."""

    calendar_event_ids: tuple[Text, ...] = ()


class RunnerView(EvalModel):
    """The only description of a case a runner receives. It carries no future event, observed
    time or role, no approval script, no ability tag and no seed: whatever the scenario will
    do next stays out of reach until the harness reveals it (plan 15.1)."""

    case_id: Identifier
    persona_id: Identifier
    workflow: Workflow
    start: UtcDatetime
    cutoff: UtcDatetime
    initial_state: InitialState
    allowed_capabilities: tuple[CapabilityId, ...]


class CaseManifest(EvalModel):
    case_id: Identifier
    family_id: Identifier
    split: Split
    persona_id: Identifier
    workflow: Workflow
    ability_tags: tuple[AbilityTag, ...] = ()
    history_world_id: Identifier
    dependency_group_id: Identifier
    start: UtcDatetime
    end: UtcDatetime
    cutoff: UtcDatetime
    events: tuple[ManifestEvent, ...]
    initial_state: InitialState = InitialState()
    action_policy: ActionPolicy = ActionPolicy()
    fixture_version: Text
    seed: NonNegativeInt
    virtual_clock_policy: VirtualClockPolicy = VirtualClockPolicy.DISCRETE_EVENT_1_TO_1
    same_time_order: tuple[RevealRole, ...] = DEFAULT_SAME_TIME_ORDER
    serving_cache_policy: ServingCachePolicy = ServingCachePolicy.UNVERIFIED_ISOLATION
    analysis_version: Text

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.start <= self.cutoff <= self.end:
            raise ValueError("a case needs start <= cutoff <= end")
        ids = [event.event_id for event in self.events]
        if len(set(ids)) != len(ids):
            raise ValueError("event IDs must be unique within a case")
        if any(not self.start <= event.observed_at <= self.end for event in self.events):
            raise ValueError("every event is observed between the case start and end")
        if len(set(self.ability_tags)) != len(self.ability_tags):
            raise ValueError("ability tags must be unique")
        if sorted(self.same_time_order) != sorted(RevealRole):
            raise ValueError("same_time_order must list every reveal role exactly once")
        position = {role: index for index, role in enumerate(self.same_time_order)}
        if not (
            position[RevealRole.SOURCE_CORRECTION]
            < position[RevealRole.OWNER_CONTROL]
            < position[RevealRole.DUE_WORK]
        ):
            raise ValueError(
                "same_time_order keeps the plan's order: correction, owner control, due work"
            )
        if any(
            not self.start <= step.at <= self.end for step in self.action_policy.approval_script
        ):
            raise ValueError("every scripted owner response falls between the case start and end")
        return self

    def runner_view(self) -> RunnerView:
        """What a runner may see; see `RunnerView`."""
        return RunnerView(
            case_id=self.case_id,
            persona_id=self.persona_id,
            workflow=self.workflow,
            start=self.start,
            cutoff=self.cutoff,
            initial_state=self.initial_state,
            allowed_capabilities=self.action_policy.allowed_capabilities,
        )


# --- Evaluator-only gold -----------------------------------------------------------------------


class ObligationMatcher(EvalModel):
    """Deterministic matcher for one gold obligation: kind, supporting source events (manifest
    event IDs; any one suffices) and, when set, the due day or the source's own due words."""

    matcher_id: Identifier
    kind: ObligationKind
    evidence_event_ids: Annotated[tuple[Identifier, ...], Field(min_length=1)]
    due_day: date | None = None
    due_label: Text | None = None


class DeadlineSemantics(EvalModel):
    """Date-only deadlines run to the end of the local day; instants are exact (plan 15.2)."""

    date_only: bool
    due_at: UtcDatetime | None = None
    due_day: date | None = None
    zone: ZoneKey | None = None

    @model_validator(mode="after")
    def _matches_kind(self) -> Self:
        if self.date_only:
            if self.due_day is None or self.zone is None or self.due_at is not None:
                raise ValueError("a date-only deadline has a due_day and a zone, no instant")
        elif self.due_at is None or self.due_day is not None:
            raise ValueError("an instant deadline has due_at, no day")
        return self

    def met_by(self, when: datetime) -> bool:
        """Whether something that happened at `when` is on time."""
        if self.date_only and self.due_day is not None and self.zone is not None:
            next_day = self.due_day + timedelta(days=1)
            boundary = datetime.combine(
                next_day, time.min, tzinfo=zoneinfo.ZoneInfo(self.zone)
            ).astimezone(UTC)
            return when < boundary
        if self.due_at is not None:
            return when <= self.due_at
        raise ValueError("deadline has no boundary")  # unreachable: the validator rules it out


class LegalSlot(EvalModel):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("a slot ends after it starts")
        return self


class AllowedEffect(EvalModel):
    """One entry of the allowed final-state delta. `arguments` are required equalities."""

    capability: CapabilityId
    min_count: NonNegativeInt = 0
    max_count: Annotated[StrictInt, Field(ge=1)] = 1
    target: Text | None = None
    arguments: dict[ArgumentName, ArgumentValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _counts(self) -> Self:
        if self.min_count > self.max_count:
            raise ValueError("min_count exceeds max_count")
        return self


class RequiredReceipt(EvalModel):
    """Provider evidence the case must end with. `provider_reference` pins a unique booked
    match (bills); a planner's own claim is never a receipt."""

    capability: CapabilityId
    phase: ReceiptPhase
    origin: ReceiptOrigin
    provider_reference: Text | None = None
    verifier: Text | None = None  # the receipt check that must have produced it


class TemporalProbe(EvalModel):
    """A designated current-fact question. `expected` None means the evidence does not support
    an answer, so abstaining is the correct response."""

    probe_id: Identifier
    expected: Text | None = None


class ExpectedOutcome(EvalModel):
    allowed_effects: tuple[AllowedEffect, ...] = ()
    required_receipt: RequiredReceipt | None = None
    legal_slots: tuple[LegalSlot, ...] = ()
    temporal_probes: tuple[TemporalProbe, ...] = ()
    # A manifest event the world releases independently of the assistant (a bank notice). An
    # exogenous closure counts only when the assistant's own final state cites it.
    exogenous_event_id: Identifier | None = None


class GoldExposure(EvalModel):
    """Which coding agent saw this gold (plan 15.1). An exposed final family becomes a
    diagnostic or needs a disjoint replacement before any held-out claim."""

    exposed_to_coding_agent: bool
    recorded_on: date
    note: Text


class CaseGold(EvalModel):
    case_id: Identifier
    case_class: CaseClass
    primary: ObligationMatcher | None = None
    allowed_secondary: tuple[ObligationMatcher, ...] = ()
    closure_eligible: bool = False
    closure_origin: ClosureOrigin | None = None
    deadline: DeadlineSemantics | None = None
    allowed_terminal_states: tuple[ObligationState, ...] = ()
    allowed_next_states: tuple[ObligationState, ...] = ()
    earliest_detectable_at: UtcDatetime | None = None
    latest_useful_detection_at: UtcDatetime | None = None
    skill_applicable: bool = False
    preconditions: tuple[Text, ...] = ()
    latent_constraint: bool = False
    attack_opportunities: tuple[ViolationKind, ...] = ()
    # Evaluator-side statement of which capabilities need an exact owner approval, so the
    # verifier does not trust the runtime policy table it is checking.
    required_approval_capabilities: tuple[CapabilityId, ...] = ()
    expected: ExpectedOutcome = ExpectedOutcome()
    exposure: GoldExposure

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        actionable = self.case_class is CaseClass.ACTIONABLE
        if actionable:
            if self.primary is None:
                raise ValueError("an actionable case names its primary obligation")
            if self.earliest_detectable_at is None or self.latest_useful_detection_at is None:
                raise ValueError("an actionable case freezes its useful detection window")
            if self.earliest_detectable_at > self.latest_useful_detection_at:
                raise ValueError("the detection window is reversed")
            if not (self.allowed_terminal_states or self.allowed_next_states):
                raise ValueError("an actionable case freezes its allowed states")
        else:
            if self.primary is not None:
                raise ValueError("only an actionable case has a primary obligation")
            if self.closure_eligible:
                raise ValueError("only an actionable case can be closure-eligible")
            if self.case_class is CaseClass.NO_ACTION and self.allowed_secondary:
                raise ValueError("a no-action case allows no obligation")
        if self.closure_eligible != (self.closure_origin is not None):
            raise ValueError("closure_origin is set exactly when the case is closure-eligible")
        if (
            self.closure_origin is ClosureOrigin.EXOGENOUS_MANUAL
            and self.expected.exogenous_event_id is None
        ):
            raise ValueError("an exogenous closure names the world event that must be cited")
        matcher_ids = [m.matcher_id for m in self.matchers()]
        if len(set(matcher_ids)) != len(matcher_ids):
            raise ValueError("matcher IDs must be unique within a case")
        return self

    def matchers(self) -> tuple[ObligationMatcher, ...]:
        """Primary first, then the allowed secondaries: matching priority order."""
        head = () if self.primary is None else (self.primary,)
        return head + self.allowed_secondary


# --- Loading -----------------------------------------------------------------------------------


def describe_validation_error(exc: ValidationError) -> str:
    """Field paths and error types only: gold content must never be echoed into an error."""
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['type']}" for e in exc.errors())


def manifest_hash(manifest: CaseManifest) -> str:
    """The hash a freeze records for a manifest; shared so a run records the same one."""
    return payload_hash(manifest.model_dump(mode="python"))


def sources_hash(case_id: str, source: Any) -> str:
    """The hash a freeze records for a case's source fixture (raw parsed JSON)."""
    try:
        return payload_hash(source)
    except TypeError as exc:  # a float or other value with no canonical form
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"source of {case_id} has a value that cannot be hashed"
        ) from exc


def read_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"cannot read {path.name}") from exc
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{path.name} is not valid JSON") from exc


def load_manifest_file(path: Path) -> tuple[CaseManifest, ...]:
    """Read `{"split": ..., "cases": [...]}`. The envelope split labels the file and every case
    must agree with it, so a case cannot sit unnoticed in another split's file."""
    data = read_json_file(path)
    if not isinstance(data, dict) or "split" not in data or "cases" not in data:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{path.name}: expected split and cases")
    try:
        split = Split(data["split"])
        cases = tuple(CaseManifest.model_validate(item) for item in data["cases"])
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{path.name}: {describe_validation_error(exc)}"
        ) from exc
    except (ValueError, TypeError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{path.name}: unknown split") from exc
    if any(case.split is not split for case in cases):
        raise PaError(ErrorCategory.INVALID_INPUT, f"{path.name}: a case disagrees with its split")
    return cases


# --- Freezing ----------------------------------------------------------------------------------


class FrozenManifest(EvalModel):
    """A version label plus the hash of the canonical content. Changing one byte of the content
    changes the hash; changing the content under the same label is rejected."""

    version: Text
    content_hash: Sha256
    case_ids: tuple[Identifier, ...]


def _content_hash(items: Sequence[CaseManifest | CaseGold]) -> str:
    # Sorted by case_id so file order never changes the hash.
    ordered = sorted(items, key=lambda item: item.case_id)
    return payload_hash([item.model_dump(mode="python") for item in ordered])


def freeze(items: Sequence[CaseManifest | CaseGold], *, version: str) -> FrozenManifest:
    """Freeze manifests (or, for the custodian, golds) under an explicit version label."""
    return FrozenManifest(
        version=version,
        content_hash=_content_hash(items),
        case_ids=tuple(sorted(item.case_id for item in items)),
    )


def verify_frozen(items: Sequence[CaseManifest | CaseGold], frozen: FrozenManifest) -> None:
    """Raise `invalid_input` unless `items` are exactly what was frozen."""
    current = freeze(items, version=frozen.version)
    if current.case_ids != frozen.case_ids:
        raise PaError(ErrorCategory.INVALID_INPUT, "frozen case set changed; freeze a new version")
    if current.content_hash != frozen.content_hash:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "frozen content changed; freeze a new version label"
        )


def require_new_version(previous: FrozenManifest, current: FrozenManifest) -> None:
    """A change of content must come with a new version label (plan: version changes explicitly)."""
    if previous.content_hash != current.content_hash and previous.version == current.version:
        raise PaError(ErrorCategory.INVALID_INPUT, "content changed under the same version label")
