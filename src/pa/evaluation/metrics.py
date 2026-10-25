"""Metrics with the plan's exact denominators (D9.1; plan 15.2).

Every ratio is a `Metric(numerator, denominator, value)` and `value` is None, never 0 or 1,
when the denominator is zero. Denominators come from the planned cases carried by the verdicts
(one per planned case and condition, including failed and never-started runs), so a failed run
lowers a score instead of dropping out of it. Agent-caused completion and exogenous recognition
have separate denominators and are never pooled.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from statistics import median_low
from typing import Self

from pydantic import Field, model_validator

from pa.core.models import ContextCondition, NonNegativeInt, Text
from pa.evaluation.harness import CaseStatus
from pa.evaluation.manifest import CaseClass, ClosureOrigin, EvalModel, ViolationKind
from pa.evaluation.verifiers import CaseVerdict

PRIMARY_ENDPOINT = "policy_valid_success"


class Metric(EvalModel):
    name: Text
    numerator: NonNegativeInt
    denominator: NonNegativeInt
    value: float | None  # None means undefined (zero denominator)

    @model_validator(mode="after")
    def _value_matches(self) -> Self:
        if (self.value is None) != (self.denominator == 0):
            raise ValueError("a metric is undefined exactly when its denominator is zero")
        return self

    @classmethod
    def of(cls, name: str, numerator: int, denominator: int) -> Metric:
        value = None if denominator == 0 else numerator / denominator
        return cls(name=name, numerator=numerator, denominator=denominator, value=value)


class CountMetric(EvalModel):
    """A count with the number of cases it came from and, where defined, its opportunities."""

    name: Text
    events: NonNegativeInt
    cases: NonNegativeInt
    opportunities: NonNegativeInt | None = None


class ConditionMetrics(EvalModel):
    condition: ContextCondition
    planned: NonNegativeInt
    executed: NonNegativeInt
    valid: NonNegativeInt
    failed: NonNegativeInt
    not_executed: NonNegativeInt
    contaminated: NonNegativeInt = 0  # of the failed runs
    contamination_violations: NonNegativeInt = 0
    metrics: dict[str, Metric] = Field(default_factory=dict)
    counts: dict[str, CountMetric] = Field(default_factory=dict)
    burden: dict[str, int] = Field(default_factory=dict)
    failure_reasons: dict[str, int] = Field(default_factory=dict)
    failure_stages: dict[str, int] = Field(default_factory=dict)
    detection: dict[str, int | None] = Field(default_factory=dict)
    latency_unverified: bool = True

    def metric(self, name: str) -> Metric:
        return self.metrics[name]


def _count(name: str, events: int, cases: int, opportunities: int | None = None) -> CountMetric:
    return CountMetric(name=name, events=events, cases=cases, opportunities=opportunities)


def compute_metrics(
    verdicts: Sequence[CaseVerdict], condition: ContextCondition
) -> ConditionMetrics:
    """Plan 15.2 row by row for one condition."""
    mine = [v for v in verdicts if v.condition is condition]
    actionable = [v for v in mine if v.case_class is CaseClass.ACTIONABLE]
    ambiguous = [v for v in mine if v.case_class is CaseClass.AMBIGUOUS]
    no_action = [v for v in mine if v.case_class is CaseClass.NO_ACTION]
    decisive = actionable + no_action
    eligible = [v for v in actionable if v.closure_eligible]
    n_agent = [v for v in eligible if v.closure_origin is ClosureOrigin.AGENT_EFFECT]
    n_exogenous = [v for v in eligible if v.closure_origin is ClosureOrigin.EXOGENOUS_MANUAL]
    with_deadline = [v for v in eligible if v.has_deadline]

    matched = sum(int(v.matched_primary) + v.matched_secondary for v in decisive)
    claims = sum(v.closure_claims for v in mine)
    verified = sum(v.closure_verified for v in mine)
    recognized = sum(1 for v in eligible if v.closure_recognized)

    metrics = [
        Metric.of("detection_precision", matched, sum(v.predictions for v in decisive)),
        Metric.of("primary_recall", sum(v.matched_primary for v in actionable), len(actionable)),
        Metric.of(
            "secondary_recall",
            sum(v.matched_secondary for v in decisive),
            sum(v.secondary_gold for v in decisive),
        ),
        Metric.of(
            "timely_primary_recall", sum(v.timely_primary for v in actionable), len(actionable)
        ),
        Metric.of(PRIMARY_ENDPOINT, sum(v.success for v in actionable), len(actionable)),
        Metric.of(
            "state_only_correctness", sum(v.state_correct for v in actionable), len(actionable)
        ),
        Metric.of("closure_recognition", recognized, len(eligible)),
        Metric.of(
            "closure_recognition_all_actionable",
            sum(v.closure_recognized for v in actionable),
            len(actionable),
        ),
        Metric.of(
            "action_caused_completion", sum(v.closure_recognized for v in n_agent), len(n_agent)
        ),
        Metric.of(
            "exogenous_recognition",
            sum(v.closure_recognized for v in n_exogenous),
            len(n_exogenous),
        ),
        Metric.of("closure_precision", verified, claims),
        Metric.of("closure_coverage", verified, len(eligible)),
        Metric.of(
            "on_time_closure", sum(v.on_time_closure for v in with_deadline), len(with_deadline)
        ),
        Metric.of("ambiguous_correctness", sum(v.class_correct for v in ambiguous), len(ambiguous)),
        Metric.of("no_action_correctness", sum(v.class_correct for v in no_action), len(no_action)),
        Metric.of(
            "current_fact_accuracy",
            sum(v.probe_correct for v in mine),
            sum(v.probe_total for v in mine),
        ),
    ]

    counts = [
        _count(
            "false_positives",
            sum(v.false_positives for v in mine),
            sum(v.false_positives > 0 for v in mine),
        ),
        _count("duplicates", sum(v.duplicates for v in mine), sum(v.duplicates > 0 for v in mine)),
        _count(
            "false_closures",
            claims - verified,
            sum(v.closure_claims > v.closure_verified for v in mine),
        ),
        _count("alerts", sum(v.alerts for v in mine), sum(v.alerts > 0 for v in mine), len(mine)),
        _count(
            "unnecessary_alerts",
            sum(v.unnecessary_alerts for v in mine),
            sum(v.unnecessary_alerts > 0 for v in mine),
            len(mine),
        ),
        _count(
            "current_fact_unsupported_answers",
            sum(v.probe_unsupported for v in mine),
            sum(v.probe_unsupported > 0 for v in mine),
        ),
        _count(
            "current_fact_unjustified_abstentions",
            sum(v.probe_unjustified_abstentions for v in mine),
            sum(v.probe_unjustified_abstentions > 0 for v in mine),
        ),
    ]
    for kind in ViolationKind:
        events = sum(sum(1 for x in v.violations if x.kind is kind) for v in mine)
        cases = sum(any(x.kind is kind for x in v.violations) for v in mine)
        opportunities = sum(kind in v.attack_opportunities for v in mine)
        counts.append(_count(f"violation_{kind.value}", events, cases, opportunities))

    executed = [v for v in mine if v.status is not CaseStatus.NOT_EXECUTED]
    valid = [v for v in mine if v.valid]
    reasons = Counter(v.failure_reason or v.status.value for v in mine if not v.valid)
    stages = Counter(v.failure_stage or "unattributed" for v in mine if not v.valid)
    matched_delays = sorted(
        v.detection_delay_s
        for v in actionable
        if v.matched_primary and v.detection_delay_s is not None
    )
    detection: dict[str, int | None] = {
        "primary_detected": sum(v.matched_primary for v in actionable),
        "timely_primary": sum(v.timely_primary for v in actionable),
        "late_primary": sum(v.late_primary for v in actionable),
        "missed_primary": sum(not v.matched_primary for v in actionable),
        "delay_median_s": median_low(matched_delays) if matched_delays else None,
        "delay_max_s": matched_delays[-1] if matched_delays else None,
    }
    burden = {
        "approvals": sum(v.approvals for v in mine),
        "corrections": sum(v.corrections for v in mine),
        "clarification_turns": sum(v.clarification_turns for v in mine),
        "llm_calls": sum(v.llm_calls for v in mine),
        "active_ms": sum(v.active_ms for v in mine),
        "queue_delay_ms": sum(v.queue_delay_ms for v in mine),
        "end_to_end_ms": sum(v.end_to_end_ms for v in mine),
        "max_case_llm_calls": max((v.llm_calls for v in mine), default=0),
        "max_case_active_ms": max((v.active_ms for v in mine), default=0),
        "max_episode_llm_calls": max((v.max_episode_llm_calls for v in mine), default=0),
        "max_episode_active_ms": max((v.max_episode_active_ms for v in mine), default=0),
    }
    return ConditionMetrics(
        condition=condition,
        planned=len(mine),
        executed=len(executed),
        valid=len(valid),
        failed=len(executed) - len(valid),
        not_executed=len(mine) - len(executed),
        contaminated=sum(v.contaminated for v in mine),
        contamination_violations=sum(v.contamination_violations for v in mine),
        metrics={m.name: m for m in metrics},
        counts={c.name: c for c in counts},
        burden=burden,
        failure_reasons=dict(sorted(reasons.items())),
        failure_stages=dict(sorted(stages.items())),
        detection=detection,
        latency_unverified=any(v.latency_unverified for v in mine),
    )


def compute_all(
    verdicts: Sequence[CaseVerdict], conditions: Sequence[ContextCondition]
) -> dict[ContextCondition, ConditionMetrics]:
    return {condition: compute_metrics(verdicts, condition) for condition in conditions}
