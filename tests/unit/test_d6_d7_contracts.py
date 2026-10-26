"""Contract v1.5: effects gateway and personal procedure records (D6/D7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from pa.core.canonical import payload_hash
from pa.core.ids import ActionId, EventId, FactId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionProposal,
    ApprovalDecision,
    ApprovalDecisionKind,
    CapabilityId,
    DispatchOutcome,
    DispatchResult,
    LearningEvent,
    LearningEventKind,
    OwnerCommand,
    OwnerCommandKind,
    PreconditionField,
    SkillCandidateDraft,
    SkillManifest,
    SkillOrigin,
    SkillParameter,
    SkillParameterName,
    SkillPersonalization,
    SkillPrecondition,
    SkillProvenance,
    SkillVersion,
    SkillVersionState,
    TrustedChannel,
    ValidationCaseResult,
    ValidationReport,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, Failure, PaError

NOW = datetime(2026, 10, 25, 9, 0, tzinfo=UTC)
OWNER = OwnerId("owner_a")
HASH = "sha256:" + "a" * 64


def payload(**changes: object) -> ActionPayload:
    fields: dict[str, object] = {
        "owner_id": OWNER,
        "capability": CapabilityId.NOTIFY_OWNER,
        "capability_version": 1,
        "payload_schema_version": 1,
        "target": "owner-channel",
        "arguments": {"template": "reminder", "count": 1, "urgent": False, "note": None},
        "obligation_id": ObligationId("obl_1"),
        "obligation_revision": 2,
        "policy_revision": 1,
    }
    fields.update(changes)
    return ActionPayload.model_validate(fields)


def proposal(p: ActionPayload | None = None, **changes: object) -> ActionProposal:
    p = p or payload()
    fields: dict[str, object] = {
        "action_id": ActionId("act_1"),
        "owner_id": OWNER,
        "payload": p,
        "payload_hash": payload_hash(p),
        "logical_effect_key": logical_effect_key(p, "reminder:2026-10-26"),
        "preview": "Reminder: trip",
        "created_at": NOW,
        "expires_at": NOW + timedelta(minutes=10),
    }
    fields.update(changes)
    return ActionProposal.model_validate(fields)


def test_payload_hash_is_stable_across_argument_order() -> None:
    a = payload(arguments={"a": "1", "b": 2})
    b = payload(arguments={"b": 2, "a": "1"})
    assert payload_hash(a) == payload_hash(b)
    assert payload_hash(a) != payload_hash(payload(arguments={"a": "1", "b": 3}))


def test_payload_rejects_float_and_half_pinned_obligation() -> None:
    with pytest.raises(ValidationError):
        payload(arguments={"amount": 1.5})
    with pytest.raises(ValidationError):
        payload(obligation_revision=None)
    with pytest.raises(ValidationError):
        payload(arguments={"Bad-Key": "x"})


def test_proposal_binds_its_exact_payload_and_owner() -> None:
    p = payload()
    assert proposal(p).payload_hash == payload_hash(p)
    with pytest.raises(ValidationError):
        proposal(p, payload_hash=HASH)
    with pytest.raises(ValidationError):
        proposal(p, owner_id=OwnerId("owner_b"))
    with pytest.raises(ValidationError):
        proposal(p, expires_at=NOW)


def test_effect_key_ignores_action_id_but_not_occurrence() -> None:
    p = payload()
    assert logical_effect_key(p, "evt-1") == logical_effect_key(p, "evt-1")
    assert logical_effect_key(p, "evt-1") != logical_effect_key(p, "evt-2")
    with pytest.raises(ValueError, match="intent key"):
        logical_effect_key(p, "")


def test_approval_decision_comes_only_from_an_exact_command() -> None:
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.APPROVE,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="m1",
        received_at=NOW,
        action_id=ActionId("act_1"),
        payload_hash=HASH,
        nonce="nonce12345",
    )
    decision = ApprovalDecision.from_command(command)
    assert decision.decision is ApprovalDecisionKind.APPROVE
    assert (decision.payload_hash, decision.nonce) == (HASH, "nonce12345")
    status = command.model_copy(update={"kind": OwnerCommandKind.STATUS})
    with pytest.raises(PaError) as caught:
        ApprovalDecision.from_command(status)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(ValidationError):
        ApprovalDecision(
            owner_id=OWNER,
            channel=TrustedChannel.OWNER_CHAT,
            provider_message_id="m2",
            action_id=ActionId("act_1"),
            decision=ApprovalDecisionKind.APPROVE,
            received_at=NOW,
        )


def test_dispatch_result_outcomes_carry_their_evidence() -> None:
    ok = DispatchResult(
        action_id=ActionId("act_1"),
        attempt=1,
        outcome=DispatchOutcome.CONFIRMED,
        provider_reference="msg_9",
        observed_at=NOW,
    )
    assert ok.failure is None
    with pytest.raises(ValidationError):
        DispatchResult(
            action_id=ActionId("act_1"),
            attempt=1,
            outcome=DispatchOutcome.CONFIRMED,
            observed_at=NOW,
        )
    unknown = Failure(category=ErrorCategory.UNKNOWN_AFTER_DISPATCH, message="timeout")
    DispatchResult(
        action_id=ActionId("act_1"),
        attempt=1,
        outcome=DispatchOutcome.UNKNOWN,
        failure=unknown,
        observed_at=NOW,
    )
    with pytest.raises(ValidationError):
        # unknown can never be relabelled known_not_sent
        DispatchResult(
            action_id=ActionId("act_1"),
            attempt=1,
            outcome=DispatchOutcome.KNOWN_NOT_SENT,
            failure=unknown,
            observed_at=NOW,
        )


def manifest(**changes: object) -> SkillManifest:
    fields: dict[str, object] = {
        "owner_id": OWNER,
        "name": "slot-prep",
        "version": "2",
        "family": "task-slot-preparation",
        "description": "Prepare a study slot before a dated deadline for this owner.",
        "preconditions": (
            SkillPrecondition(field=PreconditionField.OBLIGATION_KIND, allowed=("deadline",)),
        ),
        "stop_conditions": ("no legal slot",),
        "body_sha256": "b" * 64,
        "personalization": SkillPersonalization(
            goal="morning study blocks", rationale="owner corrected timing twice"
        ),
        "provenance": SkillProvenance(origin=SkillOrigin.LEARNED, parent_version="1"),
    }
    fields.update(changes)
    return SkillManifest.model_validate(fields)


def test_preconditions_are_structured_and_closed() -> None:
    with pytest.raises(ValidationError):
        SkillPrecondition(field=PreconditionField.OBLIGATION_KIND, allowed=("holiday",))
    with pytest.raises(ValidationError):
        manifest(
            preconditions=(
                SkillPrecondition(field=PreconditionField.TENTATIVE, allowed=("true",)),
                SkillPrecondition(field=PreconditionField.TENTATIVE, allowed=("false",)),
            )
        )


def test_personal_versions_need_personalization_and_learned_ones_a_parent() -> None:
    with pytest.raises(ValidationError):
        manifest(personalization=None)
    with pytest.raises(ValidationError):
        SkillProvenance(origin=SkillOrigin.LEARNED)
    with pytest.raises(ValidationError):
        SkillProvenance(origin=SkillOrigin.IMPORTED, source_url="https://example.invalid/x")
    imported = manifest(
        personalization=None,
        provenance=SkillProvenance(
            origin=SkillOrigin.IMPORTED,
            source_url="https://example.invalid/skills",
            source_commit="c" * 40,
            license="MIT",
        ),
    )
    assert imported.personalization is None


def test_skill_version_hash_and_erasure_shape() -> None:
    m = manifest()
    version = SkillVersion(
        manifest=m,
        body="1. Read the deadline.",
        state=SkillVersionState.CANDIDATE,
        content_hash=payload_hash(m),
        created_at=NOW,
    )
    assert version.body
    with pytest.raises(ValidationError):
        SkillVersion(
            manifest=m,
            body=None,
            state=SkillVersionState.CANDIDATE,
            content_hash=payload_hash(m),
            created_at=NOW,
        )
    erased = SkillVersion(
        manifest=m,
        body=None,
        state=SkillVersionState.ERASED,
        content_hash=payload_hash(m),
        created_at=NOW,
    )
    assert erased.body is None
    with pytest.raises(ValidationError):
        SkillVersion(
            manifest=m,
            body="x",
            state=SkillVersionState.CANDIDATE,
            content_hash=HASH,
            created_at=NOW,
        )


def test_validation_report_verdict_must_match_its_cases() -> None:
    case = ValidationCaseResult(case_id="dev-1", passed=False, reason="slot overlaps")
    fields: dict[str, object] = {
        "report_id": "rep_1",
        "owner_id": OWNER,
        "name": "slot-prep",
        "version": "2",
        "content_hash": HASH,
        "suite_id": "dev-synthetic",
        "development_only": True,
        "cases": (case,),
        "policy_ok": True,
        "isolation_ok": True,
        "leakage_ok": True,
        "passed": True,
        "created_at": NOW,
    }
    with pytest.raises(ValidationError):
        ValidationReport.model_validate(fields)
    fields["passed"] = False
    assert not ValidationReport.model_validate(fields).passed


def test_learning_event_correction_names_feedback() -> None:
    with pytest.raises(ValidationError):
        LearningEvent(
            learning_event_id="le_1",
            owner_id=OWNER,
            family="task-slot-preparation",
            kind=LearningEventKind.OWNER_CORRECTION,
            trace_event_ids=(EventId("evt_1"),),
            recorded_at=NOW,
        )


def test_candidate_draft_cannot_carry_authority() -> None:
    with pytest.raises(ValidationError):
        SkillCandidateDraft.model_validate(
            {
                "goal": "g",
                "steps": ["s"],
                "stop_conditions": ["x"],
                "rationale": "r",
                "required_capabilities": ["notify_owner"],
            }
        )


def test_parameters_are_typed_windows_from_owner_facts() -> None:
    window = SkillParameter(
        name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
        value="07:00-12:00",
        source_fact_id=FactId("fact_1"),
    )
    assert manifest(parameters=(window,)).parameters == (window,)
    for bad in ("12:00-07:00", "7:00-12:00", "07:00-24:00", "morning"):
        with pytest.raises(ValidationError):
            SkillParameter(
                name=SkillParameterName.PREFERRED_LOCAL_WINDOW,
                value=bad,
                source_fact_id=FactId("fact_1"),
            )
    with pytest.raises(ValidationError):
        manifest(parameters=(window, window))
