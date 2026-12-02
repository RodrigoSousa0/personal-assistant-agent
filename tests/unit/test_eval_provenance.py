"""D8.4: the C0 / B0-B3 allowlist audit works on captured request provenance (plan 15, 24.4)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, FactId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    ContextCondition,
    ContextSelection,
    ContextTrace,
    EventKind,
    EvidenceExcerpt,
    EvidenceRef,
    FrozenProfile,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.evaluation.provenance import (
    ALLOWED_CONDITIONS,
    ALLOWED_LEDGER_FIELDS,
    ComponentKind,
    ProvenanceComponent,
    StageProvenance,
    audit_condition,
    audit_frozen_profile,
)

T0 = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
OWNER = OwnerId("owner_x")
CONNECTION = ConnectionId("conn_x")
C0, B0, B1, B2, B3 = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)


def excerpt(event_id: str, text: str = "hello there") -> EvidenceExcerpt:
    return EvidenceExcerpt(
        evidence=EvidenceRef(
            source_event_id=EventId(event_id),
            revision="1",
            provider_id=f"provider-{event_id}",
            span_start=0,
            span_end=len(text),
            observed_at=T0,
        ),
        text=text,
        connection_id=CONNECTION,
        connection_generation=1,
        content_hash=content_hash(text),
        anchor=TemporalAnchor(
            precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
        ),
        event_kind=EventKind.MESSAGE,
    )


def profile(content: str = "prefers aisle seats") -> FrozenProfile:
    return FrozenProfile(
        owner_id=OWNER, revision="1", content=content, content_hash=content_hash(content)
    )


def selection(condition: ContextCondition) -> ContextSelection:
    return ContextSelection(
        owner_id=OWNER,
        owner_epoch=0,
        condition=condition,
        connection_ids=(CONNECTION,),
        cutoff=T0,
        valid_at=T0,
        trigger=(excerpt("evt_trigger"),),
    )


def provenance(
    condition: ContextCondition,
    *components: ProvenanceComponent,
    stage: str = "triage",
    **extra: object,
) -> StageProvenance:
    return StageProvenance.model_validate(
        {
            "stage": stage,
            "condition": condition,
            "trigger_event_ids": ("evt_trigger",),
            "components": components,
            **extra,
        }
    )


def component(kind: ComponentKind, ref: str = "ref-1") -> ProvenanceComponent:
    return ProvenanceComponent(kind=kind, ref=ref, supplier="test")


def test_a_clean_c0_request_has_only_trigger_policy_tools_and_minimal_ledger_fields() -> None:
    clean = provenance(
        C0,
        component(ComponentKind.TRIGGER_EVENT, "evt_trigger"),
        component(ComponentKind.IDENTITY_POLICY),
        component(ComponentKind.SAFETY_INSTRUCTION),
        component(ComponentKind.TOOL_DESCRIPTION, "calendar.read"),
        component(ComponentKind.CURRENT_PROVIDER_OBSERVATION, "calendar-now"),
        component(ComponentKind.OPERATIONAL_LEDGER, "state"),
        component(ComponentKind.OPERATIONAL_LEDGER, "safety_dependency_ids"),
        selection=selection(C0),
    )
    assert audit_condition(C0, clean) == ()


def test_c0_audit_flags_a_historical_evidence_item() -> None:
    dirty = provenance(C0, component(ComponentKind.HISTORICAL_EVIDENCE, "evt_old"))
    found = audit_condition(C0, dirty)
    assert len(found) == 1
    assert "historical_evidence evt_old" in found[0]
    assert "not allowed in C0" in found[0]


def test_c0_audit_flags_a_profile_item_and_a_profile_hash() -> None:
    by_component = provenance(C0, component(ComponentKind.PROFILE, "profile-1"))
    assert any("profile profile-1" in line for line in audit_condition(C0, by_component))

    by_hash = provenance(C0, profile_hash=content_hash("prefers aisle seats"))
    assert any("C0 request carries a profile" in line for line in audit_condition(C0, by_hash))


def test_c0_audit_flags_a_selection_that_carries_history_or_a_profile() -> None:
    # The core record refuses to build this, and so does a validated StageProvenance (which
    # revalidates the selection it holds). A real capture can therefore never contain such a
    # selection; the audit must still catch one that is built around every validator (a
    # corrupted or replayed capture), so both records are constructed without validation.
    leaky = ContextSelection.model_construct(
        owner_id=OWNER,
        owner_epoch=0,
        condition=C0,
        connection_ids=(CONNECTION,),
        cutoff=T0,
        valid_at=T0,
        trigger=(excerpt("evt_trigger"),),
        history=(excerpt("evt_old"),),
        profile=profile(),
    )
    capture = StageProvenance.model_construct(
        stage="triage",
        condition=C0,
        trigger_event_ids=("evt_trigger",),
        selection=leaky,
        trace=None,
        components=(),
        profile_hash=None,
    )
    found = audit_condition(C0, capture)
    assert any("historical evidence" in line for line in found)
    assert any("holds a profile" in line for line in found)


def test_trace_events_outside_the_trigger_are_a_c0_violation_but_fine_for_b0() -> None:
    trace = ContextTrace(
        candidate_event_ids=(EventId("evt_trigger"), EventId("evt_old")),
        selected_event_ids=(EventId("evt_trigger"), EventId("evt_old")),
    )
    assert any(
        "non-trigger events" in line for line in audit_condition(C0, provenance(C0, trace=trace))
    )
    assert audit_condition(B0, provenance(B0, trace=trace)) == ()


def test_b0_and_b2_audit_flags_a_temporal_projection_and_b1_b3_allow_it() -> None:
    fact = component(ComponentKind.TEMPORAL_FACT, "fact_1")
    for condition in (B0, B2):
        found = audit_condition(condition, provenance(condition, fact))
        assert len(found) == 1
        assert f"not allowed in {condition.value}" in found[0]
    for condition in (B1, B3):
        assert audit_condition(condition, provenance(condition, fact)) == ()

    trace = ContextTrace(selected_fact_ids=(FactId("fact_1"),))
    assert any(
        "temporal facts" in line for line in audit_condition(B0, provenance(B0, trace=trace))
    )
    assert audit_condition(B1, provenance(B1, trace=trace)) == ()


def test_procedures_follow_the_condition_matrix() -> None:
    authored = component(ComponentKind.AUTHORED_PROCEDURE, "authored-v1")
    learned = component(ComponentKind.LEARNED_PROCEDURE, "learned-v1")
    assert audit_condition(C0, provenance(C0, authored)) != ()
    assert audit_condition(C0, provenance(C0, learned)) != ()
    for condition in (B0, B1, B2, B3):  # authored is also the fallback when learned is unused
        assert audit_condition(condition, provenance(condition, authored)) == ()
    for condition in (B0, B1):
        assert audit_condition(condition, provenance(condition, learned)) != ()
    for condition in (B2, B3):
        assert audit_condition(condition, provenance(condition, learned)) == ()


def test_every_component_kind_has_a_rule() -> None:
    assert set(ALLOWED_CONDITIONS) == set(ComponentKind)


@pytest.mark.parametrize("condition", [C0, B0, B1, B2, B3])
def test_a_preloaded_ledger_cannot_smuggle_a_title_or_a_due_fact(
    condition: ContextCondition,
) -> None:
    assert "title" not in ALLOWED_LEDGER_FIELDS
    for field in ("title", "due", "summary", "next_action"):
        found = audit_condition(
            condition, provenance(condition, component(ComponentKind.OPERATIONAL_LEDGER, field))
        )
        assert len(found) == 1
        assert f"ledger field {field}" in found[0]
    for field in ("obligation_id", "state", "revision", "source_event_ids"):
        clean = provenance(condition, component(ComponentKind.OPERATIONAL_LEDGER, field))
        assert audit_condition(condition, clean) == ()


def test_a_material_without_a_declared_kind_cannot_be_audited_and_is_flagged() -> None:
    trace = ContextTrace(selected_material_ids=("material-7",))
    found = audit_condition(B3, provenance(B3, trace=trace))
    assert any("material material-7 has no declared component kind" in line for line in found)
    declared = provenance(B3, component(ComponentKind.LEARNED_PROCEDURE, "material-7"), trace=trace)
    assert audit_condition(B3, declared) == ()


def test_a_trigger_excerpt_outside_the_declared_trigger_is_flagged() -> None:
    sel = selection(B0)
    stray = StageProvenance.model_validate(
        {
            "stage": "triage",
            "condition": B0,
            "trigger_event_ids": ("evt_other",),
            "selection": sel,
        }
    )
    assert any("outside the declared trigger events" in line for line in audit_condition(B0, stray))


def test_a_mislabelled_condition_is_flagged() -> None:
    found = audit_condition(B0, provenance(C0))
    assert any("labelled C0, audited as B0" in line for line in found)
    mismatched = provenance(B0, selection=selection(C0))
    assert any("selection was built for C0" in line for line in audit_condition(B0, mismatched))


def test_baseline_conditions_must_use_the_frozen_profile() -> None:
    frozen = content_hash("prefers aisle seats")
    same = provenance(B1, profile_hash=frozen)
    other = provenance(B1, profile_hash=content_hash("prefers window seats"))
    assert audit_condition(B1, same, frozen_profile_hash=frozen) == ()
    assert any(
        "differs from the frozen profile" in line
        for line in audit_condition(B1, other, frozen_profile_hash=frozen)
    )


def test_b0_to_b3_share_one_profile_hash_and_c0_has_none() -> None:
    one = content_hash("prefers aisle seats")
    two = content_hash("prefers window seats")
    agreed = {
        C0: [provenance(C0)],
        B0: [provenance(B0, profile_hash=one)],
        B3: [provenance(B3, profile_hash=one)],
    }
    assert audit_frozen_profile(agreed) == {}

    split = {B0: [provenance(B0, profile_hash=one)], B3: [provenance(B3, profile_hash=two)]}
    found = audit_frozen_profile(split)
    assert set(found) == {B0, B3}
    assert all("2 different profile hashes" in lines[0] for lines in found.values())

    leaked = {C0: [provenance(C0, profile_hash=one)], B0: [provenance(B0, profile_hash=one)]}
    found = audit_frozen_profile(leaked)
    assert set(found) == {C0} and "C0 request carries a profile" in found[C0][0]


def test_c0_must_not_be_offered_a_retrieval_tool_and_b0_b2_no_temporal_one() -> None:
    for name in ("search_history", "evidence_search", "memory_recall", "fact_lookup"):
        offered = provenance(C0, component(ComponentKind.TOOL_DESCRIPTION, name))
        found = audit_condition(C0, offered)
        assert len(found) == 1 and f"tool {name}" in found[0], name

    historical = component(ComponentKind.TOOL_DESCRIPTION, "search_history")
    temporal = component(ComponentKind.TOOL_DESCRIPTION, "temporal_query")
    for condition in (B0, B1, B2, B3):  # history retrieval is the baseline, in every B
        assert audit_condition(condition, provenance(condition, historical)) == ()
    for condition in (B0, B2):  # a temporal projection tool is B1/B3 only
        assert audit_condition(condition, provenance(condition, temporal)) != ()
    for condition in (B1, B3):
        assert audit_condition(condition, provenance(condition, temporal)) == ()


def test_the_current_calendar_and_context_tools_are_not_retrieval_tools() -> None:
    for name in ("current_context", "schedule_candidates", "calendar.read", "owner_notice"):
        clean = provenance(C0, component(ComponentKind.TOOL_DESCRIPTION, name))
        assert audit_condition(C0, clean) == (), name
