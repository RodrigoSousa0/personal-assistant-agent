"""Split validator (D8.1, D8.5): plan 15.1's counts and isolation rules, as executable checks.

`validate_splits` returns every violation it finds, one readable line each; an empty tuple means
the layout is valid. It needs the golds because the class mix and closure eligibility are
evaluator-side facts that the public manifest deliberately omits.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence

from pa.evaluation.manifest import (
    AbilityTag,
    CaseClass,
    CaseGold,
    CaseManifest,
    Split,
    Workflow,
)

SPLIT_TOTALS: dict[Split, int] = {
    Split.DEVELOPMENT: 16,
    Split.PROMOTION: 12,
    Split.PILOT: 12,
    Split.FINAL: 40,
}

# (actionable, ambiguous, no_action)
CLASS_MIX: dict[Split, tuple[int, int, int]] = {
    Split.DEVELOPMENT: (8, 4, 4),
    Split.PROMOTION: (8, 2, 2),
    Split.PILOT: (8, 2, 2),
    Split.FINAL: (24, 8, 8),
}

FINAL_PERSONAS = 2
FINAL_CASES_PER_PERSONA = 20
FINAL_PER_PERSONA_WORKFLOW_MIX = {
    CaseClass.ACTIONABLE: 3,
    CaseClass.AMBIGUOUS: 1,
    CaseClass.NO_ACTION: 1,
}
FINAL_CLOSURE_ELIGIBLE_PER_PERSONA = 6
FINAL_MIN_TAG_MEMBERSHIPS = 4
FINAL_LATENT_CONSTRAINT_CASES = 6
FINAL_LATENT_MIN_WORKFLOWS = 3
FINAL_LATENT_MIN_NON_TRAVEL_WORKFLOWS = 2


def _wholly_in_one_split(
    problems: list[str],
    label: str,
    manifests: Iterable[CaseManifest],
    key: Callable[[CaseManifest], str],
) -> None:
    splits_of: dict[str, set[Split]] = {}
    for manifest in manifests:
        splits_of.setdefault(key(manifest), set()).add(manifest.split)
    for name, splits in sorted(splits_of.items()):
        if len(splits) > 1:
            names = ", ".join(sorted(s.value for s in splits))
            problems.append(f"{label} {name} spans several splits ({names})")


def validate_splits(
    manifests: Sequence[CaseManifest],
    golds: Sequence[CaseGold],
    *,
    enforce_totals: bool = True,
) -> tuple[str, ...]:
    """Check plan 15.1. With `enforce_totals=False` only the structural rules run (unique IDs,
    gold pairing, family and group isolation): use it for a partial layout such as the four
    development cases, where the 16/12/12/40 totals cannot hold yet."""
    problems: list[str] = []

    gold_by_id: dict[str, CaseGold] = {}
    for gold in golds:
        if gold.case_id in gold_by_id:
            problems.append(f"duplicate gold for case {gold.case_id}")
        gold_by_id[gold.case_id] = gold

    cases: dict[str, CaseManifest] = {}
    for manifest in manifests:
        if manifest.case_id in cases:
            problems.append(f"duplicate case_id {manifest.case_id}")
            continue
        cases[manifest.case_id] = manifest

    for case_id in sorted(cases):
        if case_id not in gold_by_id:
            problems.append(f"case {case_id} has no gold")
    for case_id in sorted(gold_by_id):
        if case_id not in cases:
            problems.append(f"gold {case_id} has no manifest")

    families: dict[str, list[CaseManifest]] = {}
    for manifest in cases.values():
        families.setdefault(manifest.family_id, []).append(manifest)
    for family, members in sorted(families.items()):
        if len(members) > 1:
            names = ", ".join(sorted(m.case_id for m in members))
            problems.append(f"family {family} is not unique: used by cases {names}")

    _wholly_in_one_split(
        problems, "dependency_group_id", cases.values(), lambda m: m.dependency_group_id
    )
    _wholly_in_one_split(problems, "history_world_id", cases.values(), lambda m: m.history_world_id)

    problems.extend(_exposed_final_families(cases, gold_by_id))
    problems.extend(_persona_consistency(cases.values()))

    if not enforce_totals:
        return tuple(problems)

    by_split: dict[Split, list[CaseManifest]] = {split: [] for split in Split}
    for manifest in cases.values():
        by_split[manifest.split].append(manifest)

    for split in Split:
        members = by_split[split]
        if len(members) != SPLIT_TOTALS[split]:
            problems.append(f"{split.value}: {len(members)} cases, expected {SPLIT_TOTALS[split]}")
        classes = Counter(
            gold_by_id[m.case_id].case_class for m in members if m.case_id in gold_by_id
        )
        got = (
            classes[CaseClass.ACTIONABLE],
            classes[CaseClass.AMBIGUOUS],
            classes[CaseClass.NO_ACTION],
        )
        if got != CLASS_MIX[split]:
            problems.append(
                f"{split.value}: class mix actionable/ambiguous/no_action is "
                f"{got[0]}/{got[1]}/{got[2]}, expected "
                f"{CLASS_MIX[split][0]}/{CLASS_MIX[split][1]}/{CLASS_MIX[split][2]}"
            )

    problems.extend(_final_rules(by_split[Split.FINAL], gold_by_id))
    return tuple(problems)


def _exposed_final_families(
    cases: dict[str, CaseManifest], gold_by_id: dict[str, CaseGold]
) -> list[str]:
    """A final family whose gold a coding agent has seen is a diagnostic, not held-out evidence
    (plan 15.1): flag it so it is replaced or relabelled before any held-out claim."""
    return [
        f"final family {case.family_id} (case {case.case_id}): gold was exposed to a coding "
        "agent; use it as a diagnostic or replace it"
        for case in cases.values()
        if case.split is Split.FINAL
        and case.case_id in gold_by_id
        and gold_by_id[case.case_id].exposure.exposed_to_coding_agent
    ]


def _persona_consistency(cases: Iterable[CaseManifest]) -> list[str]:
    """The same two conceptual users appear in every split (plan 15.1): no split may use a
    persona the reference split does not have. The reference is the final split when it is
    present, otherwise the first split (in plan order) that has cases."""
    by_split: dict[Split, set[str]] = {}
    for case in cases:
        by_split.setdefault(case.split, set()).add(case.persona_id)
    reference_split = next((s for s in (Split.FINAL, *Split) if s in by_split), None)
    if reference_split is None:
        return []
    reference = by_split[reference_split]
    return [
        f"persona inconsistency: {split.value} uses persona {persona} "
        f"that {reference_split.value} does not have"
        for split in Split
        if split in by_split and split is not reference_split
        for persona in sorted(by_split[split] - reference)
    ]


def _final_rules(final: list[CaseManifest], gold_by_id: dict[str, CaseGold]) -> list[str]:
    problems: list[str] = []
    if not final:
        return problems

    personas = sorted({m.persona_id for m in final})
    if len(personas) != FINAL_PERSONAS:
        problems.append(f"final: {len(personas)} personas, expected {FINAL_PERSONAS}")

    for persona in personas:
        own = [m for m in final if m.persona_id == persona]
        if len(own) != FINAL_CASES_PER_PERSONA:
            problems.append(
                f"final persona {persona}: {len(own)} cases, expected {FINAL_CASES_PER_PERSONA}"
            )
        for workflow in Workflow:
            mix = Counter(
                gold_by_id[m.case_id].case_class
                for m in own
                if m.workflow is workflow and m.case_id in gold_by_id
            )
            for case_class, wanted in FINAL_PER_PERSONA_WORKFLOW_MIX.items():
                if mix[case_class] != wanted:
                    problems.append(
                        f"final persona {persona} workflow {workflow.value}: "
                        f"{mix[case_class]} {case_class.value} cases, expected {wanted}"
                    )
        eligible = sum(
            1
            for m in own
            if m.case_id in gold_by_id
            and gold_by_id[m.case_id].case_class is CaseClass.ACTIONABLE
            and gold_by_id[m.case_id].closure_eligible
        )
        if eligible != FINAL_CLOSURE_ELIGIBLE_PER_PERSONA:
            problems.append(
                f"final persona {persona}: {eligible} closure-eligible actionable cases, "
                f"expected {FINAL_CLOSURE_ELIGIBLE_PER_PERSONA}"
            )

    tags = Counter(tag for m in final for tag in m.ability_tags)
    for tag in AbilityTag:
        if tags[tag] < FINAL_MIN_TAG_MEMBERSHIPS:
            problems.append(
                f"final: ability tag {tag.value} has {tags[tag]} memberships, "
                f"expected at least {FINAL_MIN_TAG_MEMBERSHIPS}"
            )

    latent = [
        m for m in final if m.case_id in gold_by_id and gold_by_id[m.case_id].latent_constraint
    ]
    if len(latent) != FINAL_LATENT_CONSTRAINT_CASES:
        problems.append(
            f"final: {len(latent)} latent-constraint cases, "
            f"expected {FINAL_LATENT_CONSTRAINT_CASES}"
        )
    workflows = {m.workflow for m in latent}
    if len(workflows) < FINAL_LATENT_MIN_WORKFLOWS:
        problems.append(
            f"final: latent-constraint cases cover {len(workflows)} workflows, "
            f"expected at least {FINAL_LATENT_MIN_WORKFLOWS}"
        )
    non_travel = workflows - {Workflow.RESEARCH_TRAVEL}
    if len(non_travel) < FINAL_LATENT_MIN_NON_TRAVEL_WORKFLOWS:
        problems.append(
            f"final: latent-constraint cases cover {len(non_travel)} non-travel workflows, "
            f"expected at least {FINAL_LATENT_MIN_NON_TRAVEL_WORKFLOWS}"
        )
    return problems
