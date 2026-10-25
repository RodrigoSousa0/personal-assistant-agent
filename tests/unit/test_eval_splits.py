"""D8.1/D8.5: the split validator enforces plan 15.1; each rule is broken once and must be named.

The layout is built programmatically from placeholder IDs. It holds no narrative content, and
nothing here is, or resembles, a real promotion, pilot or final case.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from itertools import cycle

from pa.core.canonical import content_hash
from pa.core.models import ObligationKind, ObligationState
from pa.evaluation.manifest import (
    AbilityTag,
    CaseClass,
    CaseGold,
    CaseManifest,
    ClosureOrigin,
    GoldExposure,
    ManifestEvent,
    ObligationMatcher,
    Split,
    Workflow,
)
from pa.evaluation.splits import CLASS_MIX, SPLIT_TOTALS, validate_splits

T0 = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 4, 8, 0, tzinfo=UTC)
PERSONAS = ("persona-a", "persona-b")
Layout = tuple[list[CaseManifest], list[CaseGold]]


def make_case(
    index: int,
    split: Split,
    persona: str,
    workflow: Workflow,
    case_class: CaseClass,
    *,
    eligible: bool = False,
    latent: bool = False,
    tags: tuple[AbilityTag, ...] = (),
) -> tuple[CaseManifest, CaseGold]:
    case_id = f"case-{split.value}-{index:03d}"
    manifest = CaseManifest(
        case_id=case_id,
        family_id=f"fam-{case_id}",
        split=split,
        persona_id=persona,
        workflow=workflow,
        ability_tags=tags,
        history_world_id=f"world-{split.value}-{persona}",
        dependency_group_id=f"grp-{case_id}",
        start=datetime(2026, 11, 1, tzinfo=UTC),
        end=datetime(2026, 11, 30, tzinfo=UTC),
        cutoff=T0,
        events=(
            ManifestEvent(
                event_id="ev-0001",
                observed_at=T0,
                provider_message_id="msg-1",
                source_hash=content_hash(case_id),
            ),
        ),
        fixture_version="fx-1",
        seed=index,
        analysis_version="an-1",
    )
    actionable = case_class is CaseClass.ACTIONABLE
    gold = CaseGold(
        case_id=case_id,
        case_class=case_class,
        primary=(
            ObligationMatcher(
                matcher_id="m-primary", kind=ObligationKind.OTHER, evidence_event_ids=("ev-0001",)
            )
            if actionable
            else None
        ),
        closure_eligible=eligible,
        closure_origin=ClosureOrigin.AGENT_EFFECT if eligible else None,
        allowed_next_states=(ObligationState.ACTIVE,) if actionable else (),
        earliest_detectable_at=T0 if actionable else None,
        latest_useful_detection_at=T1 if actionable else None,
        latent_constraint=latent,
        exposure=GoldExposure(
            exposed_to_coding_agent=False, recorded_on=date(2026, 10, 25), note="placeholder"
        ),
    )
    return manifest, gold


def _small_split(split: Split, start: int) -> Layout:
    """Development, promotion or pilot: the right class mix, spread over both personas."""
    actionable, ambiguous, no_action = CLASS_MIX[split]
    classes = (
        [CaseClass.ACTIONABLE] * actionable
        + [CaseClass.AMBIGUOUS] * ambiguous
        + [CaseClass.NO_ACTION] * no_action
    )
    persona = cycle(PERSONAS)
    workflow = cycle(Workflow)
    built = [
        make_case(start + i, split, next(persona), next(workflow), case_class)
        for i, case_class in enumerate(classes)
    ]
    return [m for m, _ in built], [g for _, g in built]


def _final_split(start: int) -> Layout:
    """40 cases: per persona and workflow 3 actionable, 1 ambiguous, 1 no-action."""
    tags = cycle(AbilityTag)
    manifests: list[CaseManifest] = []
    golds: list[CaseGold] = []
    index = start
    for persona in PERSONAS:
        actionable_count = 0
        latent_workflows: set[Workflow] = set()
        for workflow in Workflow:
            for case_class in (
                CaseClass.ACTIONABLE,
                CaseClass.ACTIONABLE,
                CaseClass.ACTIONABLE,
                CaseClass.AMBIGUOUS,
                CaseClass.NO_ACTION,
            ):
                eligible = False
                latent = False
                if case_class is CaseClass.ACTIONABLE:
                    eligible = actionable_count % 2 == 0  # six of the twelve
                    actionable_count += 1
                    # One latent-constraint case per persona in each of three non-travel
                    # workflows: six in all, over three workflows.
                    if (
                        eligible
                        and workflow is not Workflow.RESEARCH_TRAVEL
                        and workflow not in latent_workflows
                    ):
                        latent = True
                        latent_workflows.add(workflow)
                manifest, gold = make_case(
                    index,
                    Split.FINAL,
                    persona,
                    workflow,
                    case_class,
                    eligible=eligible,
                    latent=latent,
                    tags=(next(tags),),
                )
                manifests.append(manifest)
                golds.append(gold)
                index += 1
    return manifests, golds


def valid_layout() -> Layout:
    manifests: list[CaseManifest] = []
    golds: list[CaseGold] = []
    start = 1
    for split in (Split.DEVELOPMENT, Split.PROMOTION, Split.PILOT):
        m, g = _small_split(split, start)
        manifests += m
        golds += g
        start += 100
    m, g = _final_split(start)
    return manifests + m, golds + g


def problems(mutate: Callable[[list[CaseManifest], list[CaseGold]], None]) -> tuple[str, ...]:
    manifests, golds = valid_layout()
    mutate(manifests, golds)
    return validate_splits(manifests, golds)


def replace_case(manifests: list[CaseManifest], position: int, **update: object) -> None:
    manifests[position] = manifests[position].model_copy(update=update)


def replace_gold(golds: list[CaseGold], position: int, **update: object) -> None:
    golds[position] = golds[position].model_copy(update=update)


def first_index(manifests: list[CaseManifest], split: Split) -> int:
    return next(i for i, m in enumerate(manifests) if m.split is split)


def has(found: tuple[str, ...], fragment: str) -> bool:
    return any(fragment in line for line in found)


def test_the_valid_layout_has_the_planned_totals_and_passes() -> None:
    manifests, golds = valid_layout()
    for split, total in SPLIT_TOTALS.items():
        assert sum(1 for m in manifests if m.split is split) == total
    assert sum(SPLIT_TOTALS.values()) == 80
    assert validate_splits(manifests, golds) == ()


def test_a_missing_case_breaks_the_split_total() -> None:
    def drop(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = first_index(manifests, Split.DEVELOPMENT)
        del manifests[position]
        del golds[position]

    assert has(problems(drop), "development: 15 cases, expected 16")


def test_a_wrong_class_mix_is_named() -> None:
    def flip(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = first_index(manifests, Split.PROMOTION)
        replace_gold(golds, position, case_class=CaseClass.NO_ACTION)

    expected = "promotion: class mix actionable/ambiguous/no_action is 7/2/3, expected 8/2/2"
    assert has(problems(flip), expected)


def test_final_persona_count_and_workflow_mix_are_enforced() -> None:
    def move_case(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = next(
            i
            for i, m in enumerate(manifests)
            if m.split is Split.FINAL and m.persona_id == "persona-a"
        )
        replace_case(manifests, position, persona_id="persona-b")

    found = problems(move_case)
    assert has(found, "final persona persona-a: 19 cases, expected 20")
    assert has(found, "final persona persona-b: 21 cases, expected 20")
    assert has(found, "workflow schedule_change")

    def swap_workflow(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = next(
            i
            for i, m in enumerate(manifests)
            if m.split is Split.FINAL and m.workflow is Workflow.BILL
        )
        replace_case(manifests, position, workflow=Workflow.RESEARCH_TRAVEL)

    found = problems(swap_workflow)
    assert has(found, "workflow bill: 2 actionable cases, expected 3")


def test_six_closure_eligible_actionable_cases_per_final_persona() -> None:
    def unmark(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = next(
            i
            for i, g in enumerate(golds)
            if g.closure_eligible and manifests[i].persona_id == "persona-a"
        )
        replace_gold(golds, position, closure_eligible=False, closure_origin=None)

    assert has(problems(unmark), "final persona persona-a: 5 closure-eligible actionable cases")


def test_a_family_may_not_appear_twice_even_across_splits() -> None:
    def reuse(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        borrowed = manifests[first_index(manifests, Split.DEVELOPMENT)].family_id
        replace_case(manifests, first_index(manifests, Split.PROMOTION), family_id=borrowed)

    assert has(problems(reuse), "is not unique")


def test_a_dependency_group_or_history_world_may_not_span_splits() -> None:
    def share_group(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        borrowed = manifests[first_index(manifests, Split.DEVELOPMENT)].dependency_group_id
        replace_case(manifests, first_index(manifests, Split.PILOT), dependency_group_id=borrowed)

    found = problems(share_group)
    assert has(found, "dependency_group_id")
    assert has(found, "spans several splits (development, pilot)")

    def share_world(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        borrowed = manifests[first_index(manifests, Split.FINAL)].history_world_id
        replace_case(manifests, first_index(manifests, Split.PILOT), history_world_id=borrowed)

    assert has(problems(share_world), "history_world_id")


def test_every_ability_tag_needs_four_final_memberships() -> None:
    def thin(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        kept = 0
        for position, manifest in enumerate(manifests):
            if manifest.split is Split.FINAL and AbilityTag.ABSTENTION in manifest.ability_tags:
                kept += 1
                if kept > 3:
                    replace_case(manifests, position, ability_tags=())

    assert has(problems(thin), "ability tag abstention has 3 memberships, expected at least 4")


def test_six_latent_constraint_cases_across_three_workflows_two_non_travel() -> None:
    def drop_one(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        position = next(i for i, g in enumerate(golds) if g.latent_constraint)
        replace_gold(golds, position, latent_constraint=False)

    assert has(problems(drop_one), "5 latent-constraint cases, expected 6")

    def only_travel(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        for position, gold in enumerate(golds):
            if gold.latent_constraint:
                replace_case(manifests, position, workflow=Workflow.RESEARCH_TRAVEL)

    found = problems(only_travel)
    assert has(found, "cover 1 workflows, expected at least 3")
    assert has(found, "cover 0 non-travel workflows, expected at least 2")


def test_gold_and_manifest_must_pair_and_ids_must_be_unique() -> None:
    def lose_gold(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        golds.pop(0)

    assert has(problems(lose_gold), "has no gold")

    def duplicate_case(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        manifests.append(manifests[0])

    assert has(problems(duplicate_case), "duplicate case_id")


def test_a_partial_layout_passes_the_structural_rules_when_totals_are_not_enforced() -> None:
    manifests, golds = _small_split(Split.DEVELOPMENT, 1)
    assert validate_splits(manifests[:4], golds[:4], enforce_totals=False) == ()
    assert has(validate_splits(manifests[:4], golds[:4]), "development: 4 cases, expected 16")


def test_a_final_family_whose_gold_a_coding_agent_saw_is_flagged() -> None:
    manifests, golds = valid_layout()
    position = first_index(manifests, Split.FINAL)
    family = manifests[position].family_id
    seen = golds[position].exposure.model_copy(update={"exposed_to_coding_agent": True})
    replace_gold(golds, position, exposure=seen)
    found = validate_splits(manifests, golds)
    assert has(found, f"final family {family}")
    assert has(found, "gold was exposed to a coding agent")

    # Development gold is visible to both partners by design, so exposure there is no finding.
    manifests, golds = valid_layout()
    position = first_index(manifests, Split.DEVELOPMENT)
    seen = golds[position].exposure.model_copy(update={"exposed_to_coding_agent": True})
    replace_gold(golds, position, exposure=seen)
    assert validate_splits(manifests, golds) == ()


def test_every_split_must_use_the_same_conceptual_users_as_the_final_split() -> None:
    def stray(manifests: list[CaseManifest], golds: list[CaseGold]) -> None:
        replace_case(manifests, first_index(manifests, Split.PILOT), persona_id="persona-c")

    found = problems(stray)
    assert has(found, "persona inconsistency: pilot uses persona persona-c that final does not")


def test_persona_consistency_also_applies_to_a_partial_layout() -> None:
    manifests, golds = _small_split(Split.DEVELOPMENT, 1)
    other, other_golds = _small_split(Split.PROMOTION, 101)
    other = [m.model_copy(update={"persona_id": "persona-z"}) for m in other]
    found = validate_splits(manifests + other, golds + other_golds, enforce_totals=False)
    assert has(found, "persona inconsistency")
