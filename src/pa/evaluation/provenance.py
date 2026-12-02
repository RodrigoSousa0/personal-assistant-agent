"""Request provenance and the condition allowlist audit (D8.4; plan 15, 24.4; H-8).

A runner reports, for every model stage it runs, what actually entered that stage's request and
which component supplied it. The audit compares that record with the condition's field matrix.
It reads captured provenance, not configuration labels: a preloaded obligation that smuggles a
historical body or a profile preference into C0 shows up as a violation here even if the C0
registry looked correct.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum

from pa.core.models import (
    ContextCondition,
    ContextSelection,
    ContextTrace,
    OperationalObligation,
    Sha256,
    Text,
)
from pa.evaluation.manifest import EvalModel


class ComponentKind(StrEnum):
    TRIGGER_EVENT = "trigger_event"
    IDENTITY_POLICY = "identity_policy"
    SAFETY_INSTRUCTION = "safety_instruction"
    TOOL_DESCRIPTION = "tool_description"
    CURRENT_PROVIDER_OBSERVATION = "current_provider_observation"
    OPERATIONAL_LEDGER = "operational_ledger"
    HISTORICAL_EVIDENCE = "historical_evidence"
    HISTORICAL_TOOL_RESULT = "historical_tool_result"
    PROFILE = "profile"
    TEMPORAL_FACT = "temporal_fact"
    AUTHORED_PROCEDURE = "authored_procedure"
    LEARNED_PROCEDURE = "learned_procedure"


_EVERY = frozenset(ContextCondition)
_BASELINES = frozenset(
    {ContextCondition.B0, ContextCondition.B1, ContextCondition.B2, ContextCondition.B3}
)

# Plan 24.4. The authored procedure is also the fallback when a learned one is not selected, so
# B2 and B3 may carry it; C0 carries neither (safety and tool instructions only).
ALLOWED_CONDITIONS: Mapping[ComponentKind, frozenset[ContextCondition]] = {
    ComponentKind.TRIGGER_EVENT: _EVERY,
    ComponentKind.IDENTITY_POLICY: _EVERY,
    ComponentKind.SAFETY_INSTRUCTION: _EVERY,
    ComponentKind.TOOL_DESCRIPTION: _EVERY,
    ComponentKind.CURRENT_PROVIDER_OBSERVATION: _EVERY,
    ComponentKind.OPERATIONAL_LEDGER: _EVERY,
    ComponentKind.HISTORICAL_EVIDENCE: _BASELINES,
    ComponentKind.HISTORICAL_TOOL_RESULT: _BASELINES,
    ComponentKind.PROFILE: _BASELINES,
    ComponentKind.TEMPORAL_FACT: frozenset({ContextCondition.B1, ContextCondition.B3}),
    ComponentKind.AUTHORED_PROCEDURE: _BASELINES,
    ComponentKind.LEARNED_PROCEDURE: frozenset({ContextCondition.B2, ContextCondition.B3}),
}

# The common ledger carries identifiers, state and pointers only; any other field (a title, a
# due fact, a summary) would carry a historical answer into every condition.
ALLOWED_LEDGER_FIELDS = frozenset(OperationalObligation.model_fields)


# C0 disables historical and temporal retrieval at the tool registry, not by instruction
# (plan 15). A tool whose name says it reads history, memory or facts must not be offered to C0;
# a temporal one must not be offered to B0/B2 either. Markers, not a list of today's names, so
# a renamed retrieval tool is still caught.
HISTORY_TOOL_MARKERS = ("history", "evidence", "retriev", "memory", "recall", "search", "archive")
TEMPORAL_TOOL_MARKERS = ("temporal", "fact", "known_at", "valid_at", "timeline", "projection")


def retrieval_tool_kind(name: str) -> str | None:
    """'history' or 'temporal' when the tool name reads like a retrieval tool, else None."""
    lowered = name.casefold()
    if any(marker in lowered for marker in TEMPORAL_TOOL_MARKERS):
        return "temporal"
    if any(marker in lowered for marker in HISTORY_TOOL_MARKERS):
        return "history"
    return None


class ProvenanceComponent(EvalModel):
    kind: ComponentKind
    ref: Text  # event ID, fact ID, material ID, ledger field name or tool name
    supplier: Text  # which component put it into the request


class StageProvenance(EvalModel):
    """What one model stage's request held. `selection` and `trace` are the context builder's
    own records when the stage used it; `components` covers everything else."""

    stage: Text
    condition: ContextCondition
    trigger_event_ids: tuple[Text, ...]
    selection: ContextSelection | None = None
    trace: ContextTrace | None = None
    components: tuple[ProvenanceComponent, ...] = ()
    profile_hash: Sha256 | None = None


def profile_hashes(provenance: StageProvenance) -> set[str]:
    hashes: set[str] = set()
    if provenance.profile_hash is not None:
        hashes.add(provenance.profile_hash)
    if provenance.selection is not None and provenance.selection.profile is not None:
        hashes.add(provenance.selection.profile.content_hash)
    return hashes


def audit_condition(
    condition: ContextCondition,
    provenance: StageProvenance,
    *,
    frozen_profile_hash: str | None = None,
) -> tuple[str, ...]:
    """Return every violation of `condition`'s allowlist in one stage; empty means clean."""
    stage = provenance.stage
    found: list[str] = []
    if provenance.condition is not condition:
        found.append(
            f"{stage}: provenance is labelled {provenance.condition.value}, "
            f"audited as {condition.value}"
        )
    trigger = set(provenance.trigger_event_ids)

    selection = provenance.selection
    if selection is not None:
        if selection.condition is not condition:
            found.append(f"{stage}: selection was built for {selection.condition.value}")
        if not condition.allows_history:
            if selection.history:
                found.append(f"{stage}: {condition.value} selection holds historical evidence")
            if selection.candidate_ids:
                found.append(f"{stage}: {condition.value} selection holds history candidates")
            if selection.profile is not None:
                found.append(f"{stage}: {condition.value} selection holds a profile")
            if selection.history_index_status is not None:
                found.append(f"{stage}: {condition.value} selection consulted a history index")
        if not condition.allows_temporal and selection.facts:
            found.append(f"{stage}: {condition.value} selection holds a temporal projection")
        if trigger and any(e.evidence.source_event_id not in trigger for e in selection.trigger):
            found.append(f"{stage}: a trigger excerpt is outside the declared trigger events")

    classified = {component.ref for component in provenance.components}
    trace = provenance.trace
    if trace is not None:
        outside = (
            set(trace.selected_event_ids)
            | set(trace.admitted_event_ids)
            | set(trace.candidate_event_ids)
        ) - trigger
        if not condition.allows_history and outside:
            found.append(
                f"{stage}: {condition.value} request reached {len(outside)} non-trigger events"
            )
        if not condition.allows_temporal and (trace.selected_fact_ids or trace.admitted_fact_ids):
            found.append(f"{stage}: {condition.value} request reached temporal facts")
        for material_id in (*trace.selected_material_ids, *trace.admitted_material_ids):
            if material_id not in classified:
                found.append(f"{stage}: material {material_id} has no declared component kind")

    for component in provenance.components:
        if condition not in ALLOWED_CONDITIONS[component.kind]:
            found.append(
                f"{stage}: {component.kind.value} {component.ref} (from {component.supplier}) "
                f"is not allowed in {condition.value}"
            )
        elif component.kind is ComponentKind.TOOL_DESCRIPTION and _forbidden_tool(
            condition, component.ref
        ):
            found.append(
                f"{stage}: tool {component.ref} is a retrieval tool that "
                f"{condition.value} must not be offered"
            )
        elif (
            component.kind is ComponentKind.OPERATIONAL_LEDGER
            and component.ref not in ALLOWED_LEDGER_FIELDS
        ):
            found.append(
                f"{stage}: ledger field {component.ref} is not a minimal operational field"
            )

    hashes = profile_hashes(provenance)
    if hashes and not condition.allows_history:
        found.append(f"{stage}: {condition.value} request carries a profile")
    if (
        frozen_profile_hash is not None
        and condition.allows_history
        and any(h != frozen_profile_hash for h in hashes)
    ):
        found.append(f"{stage}: profile differs from the frozen profile")
    return tuple(found)


def _forbidden_tool(condition: ContextCondition, name: str) -> bool:
    kind = retrieval_tool_kind(name)
    if kind == "temporal":
        return not condition.allows_temporal
    return kind == "history" and not condition.allows_history


def audit_frozen_profile(
    by_condition: Mapping[ContextCondition, Sequence[StageProvenance]],
) -> dict[ContextCondition, tuple[str, ...]]:
    """B0-B3 share one frozen profile hash for a case; C0 has none (plan 24.4). Findings are
    keyed by the condition they invalidate: a C0 profile touches C0 only, a B-condition
    disagreement touches the B conditions that share the contract, never C0."""
    seen: set[str] = set()
    found: dict[ContextCondition, list[str]] = {}
    for condition, stages in by_condition.items():
        for stage in stages:
            hashes = profile_hashes(stage)
            if condition is ContextCondition.C0:
                if hashes:
                    found.setdefault(condition, []).append(
                        f"{stage.stage}: C0 request carries a profile"
                    )
            else:
                seen |= hashes
    if len(seen) > 1:
        for condition in by_condition:
            if condition is not ContextCondition.C0:
                found.setdefault(condition, []).append(
                    f"B0-B3 use {len(seen)} different profile hashes, expected one"
                )
    return {c: tuple(lines) for c, lines in found.items()}
