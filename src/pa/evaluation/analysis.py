"""Paired case-level analysis (D9.4; plan 15.1, 15.2).

Primary contrast B3 - C0 on policy-valid success; secondary B1 - B0, B2 - B0, B3 - B0; and the
exploratory interaction (B3 - B1) - (B2 - B0). Every contrast is paired by case and kept as
counts, wins, losses and ties: two fictional personas are not a population, so nothing here
computes a confidence interval or a p-value, and no field exists to hold one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from pa.core.models import ContextCondition, NonNegativeInt, Text
from pa.evaluation.manifest import CaseClass, EvalModel
from pa.evaluation.verifiers import CaseVerdict

Outcome = Callable[[CaseVerdict], float | None]

DESCRIPTIVE_ONLY = (
    "Descriptive paired differences over a bounded synthetic study: two fictional personas are "
    "not a population, so no confidence interval or significance test is reported."
)


def success_outcome(verdict: CaseVerdict) -> float | None:
    """The preregistered primary endpoint: policy-valid success, on actionable cases only."""
    if verdict.case_class is not CaseClass.ACTIONABLE:
        return None
    return 1.0 if verdict.success else 0.0


class CaseDifference(EvalModel):
    case_id: Text
    difference: float


class PairedDifference(EvalModel):
    name: Text
    n_pairs: NonNegativeInt
    wins: NonNegativeInt
    losses: NonNegativeInt
    ties: NonNegativeInt
    mean_difference: float | None  # None when there are no pairs
    narrative_groups: NonNegativeInt  # distinct dependency groups among the pairs
    discordant_groups: NonNegativeInt  # groups with at least one non-tie pair
    per_case: tuple[CaseDifference, ...]


def _values(
    verdicts: Sequence[CaseVerdict], condition: ContextCondition, outcome: Outcome
) -> dict[str, float]:
    values: dict[str, float] = {}
    for verdict in verdicts:
        if verdict.condition is condition:
            value = outcome(verdict)
            if value is not None:
                values[verdict.case_id] = value
    return values


def _groups(verdicts: Sequence[CaseVerdict]) -> dict[str, str]:
    return {v.case_id: v.dependency_group_id for v in verdicts}


def _summarise(
    name: str, diffs: Mapping[str, float], groups: Mapping[str, str]
) -> PairedDifference:
    ordered = sorted(diffs.items())
    wins = sum(1 for _, d in ordered if d > 0)
    losses = sum(1 for _, d in ordered if d < 0)
    mean = None if not ordered else sum(d for _, d in ordered) / len(ordered)
    return PairedDifference(
        name=name,
        n_pairs=len(ordered),
        wins=wins,
        losses=losses,
        ties=len(ordered) - wins - losses,
        mean_difference=mean,
        narrative_groups=len({groups[c] for c, _ in ordered}),
        discordant_groups=len({groups[c] for c, d in ordered if d != 0}),
        per_case=tuple(CaseDifference(case_id=c, difference=d) for c, d in ordered),
    )


def paired_difference(
    verdicts: Sequence[CaseVerdict],
    left: ContextCondition,
    right: ContextCondition,
    outcome: Outcome = success_outcome,
) -> PairedDifference:
    """`left - right` per case, over the cases that have an outcome under both conditions."""
    a = _values(verdicts, left, outcome)
    b = _values(verdicts, right, outcome)
    diffs = {case: a[case] - b[case] for case in a.keys() & b.keys()}
    return _summarise(f"{left.value}-{right.value}", diffs, _groups(verdicts))


def interaction_difference(
    verdicts: Sequence[CaseVerdict], outcome: Outcome = success_outcome
) -> PairedDifference:
    """Exploratory `(B3 - B1) - (B2 - B0)` per case, over cases present under all four."""
    c = ContextCondition
    v0, v1, v2, v3 = (_values(verdicts, x, outcome) for x in (c.B0, c.B1, c.B2, c.B3))
    cases = v0.keys() & v1.keys() & v2.keys() & v3.keys()
    diffs = {case: (v3[case] - v1[case]) - (v2[case] - v0[case]) for case in cases}
    return _summarise("(B3-B1)-(B2-B0)", diffs, _groups(verdicts))


class ContrastTable(EvalModel):
    """The five contrasts for one slice of the cases (all, one persona or one workflow)."""

    label: Text
    primary: PairedDifference
    secondary: tuple[PairedDifference, ...]
    interaction: PairedDifference


class AnalysisResult(EvalModel):
    overall: ContrastTable
    by_persona: tuple[ContrastTable, ...]
    by_workflow: tuple[ContrastTable, ...]
    narrative_groups: NonNegativeInt
    note: Text = DESCRIPTIVE_ONLY


def _table(label: str, verdicts: Sequence[CaseVerdict], outcome: Outcome) -> ContrastTable:
    c = ContextCondition
    return ContrastTable(
        label=label,
        primary=paired_difference(verdicts, c.B3, c.C0, outcome),
        secondary=(
            paired_difference(verdicts, c.B1, c.B0, outcome),
            paired_difference(verdicts, c.B2, c.B0, outcome),
            paired_difference(verdicts, c.B3, c.B0, outcome),
        ),
        interaction=interaction_difference(verdicts, outcome),
    )


def analyze(verdicts: Sequence[CaseVerdict], outcome: Outcome = success_outcome) -> AnalysisResult:
    personas = sorted({v.persona_id for v in verdicts})
    workflows = sorted({v.workflow.value for v in verdicts})
    return AnalysisResult(
        overall=_table("all", verdicts, outcome),
        by_persona=tuple(
            _table(p, [v for v in verdicts if v.persona_id == p], outcome) for p in personas
        ),
        by_workflow=tuple(
            _table(w, [v for v in verdicts if v.workflow.value == w], outcome) for w in workflows
        ),
        narrative_groups=len({v.dependency_group_id for v in verdicts}),
    )
