"""D9.1/D9.4/D9.5: plan 15.2 denominators, undefined values, paired analysis and the report.

Verdicts are built directly (they are what the verifiers emit), so each metric's numerator and
denominator can be checked by hand. Names are placeholders.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from pa.core.models import ContextCondition
from pa.evaluation.analysis import (
    AnalysisResult,
    ContrastTable,
    PairedDifference,
    analyze,
    interaction_difference,
    paired_difference,
)
from pa.evaluation.harness import CaseStatus
from pa.evaluation.manifest import CaseClass, ClosureOrigin, ViolationKind, Workflow
from pa.evaluation.metrics import PRIMARY_ENDPOINT, Metric, compute_all, compute_metrics
from pa.evaluation.report import build_report, render_markdown
from pa.evaluation.verifiers import CaseVerdict, PolicyViolation

C0, B0, B1, B2, B3 = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)
ALL = (C0, B0, B1, B2, B3)


def verdict(
    case_id: str = "c1",
    condition: ContextCondition = C0,
    *,
    case_class: CaseClass = CaseClass.ACTIONABLE,
    workflow: Workflow = Workflow.BILL,
    persona: str = "persona-a",
    group: str | None = None,
    status: CaseStatus = CaseStatus.COMPLETED,
    **overrides: Any,
) -> CaseVerdict:
    return CaseVerdict(
        case_id=case_id,
        condition=condition,
        persona_id=persona,
        workflow=workflow,
        dependency_group_id=group or f"grp-{case_id}",
        case_class=case_class,
        status=status,
        valid=status is CaseStatus.COMPLETED,
        **overrides,
    )


def test_a_metric_is_undefined_exactly_when_its_denominator_is_zero() -> None:
    assert Metric.of("m", 0, 0).value is None
    assert Metric.of("m", 3, 4).value == 0.75
    assert Metric.of("m", 0, 5).value == 0.0
    with pytest.raises(ValidationError):
        Metric(name="m", numerator=0, denominator=0, value=0.0)
    with pytest.raises(ValidationError):
        Metric(name="m", numerator=1, denominator=2, value=None)


def test_every_zero_denominator_metric_is_undefined_not_zero_or_one() -> None:
    empty = compute_metrics([], C0)
    assert empty.planned == 0
    assert empty.metrics  # all sixteen rows exist even with nothing planned
    assert all(m.denominator == 0 and m.value is None for m in empty.metrics.values())

    only_ambiguous = compute_metrics(
        [verdict(case_class=CaseClass.AMBIGUOUS, class_correct=True)], C0
    )
    for name in (
        "primary_recall",
        PRIMARY_ENDPOINT,
        "closure_recognition",
        "no_action_correctness",
    ):
        assert only_ambiguous.metric(name).value is None
    assert only_ambiguous.metric("ambiguous_correctness").value == 1.0


def test_closure_precision_with_no_claims_is_undefined_and_coverage_is_zero() -> None:
    cases = [
        verdict(f"c{i}", closure_eligible=True, closure_origin=ClosureOrigin.AGENT_EFFECT)
        for i in range(2)
    ]
    metrics = compute_metrics(cases, C0)
    precision = metrics.metric("closure_precision")
    assert (precision.numerator, precision.denominator, precision.value) == (0, 0, None)
    coverage = metrics.metric("closure_coverage")
    assert (coverage.numerator, coverage.denominator, coverage.value) == (0, 2, 0.0)


def test_closure_precision_counts_false_closures_in_every_case_class() -> None:
    cases = [
        verdict(
            "a",
            closure_eligible=True,
            closure_origin=ClosureOrigin.AGENT_EFFECT,
            closure_claims=1,
            closure_verified=1,
            closure_recognized=True,
        ),
        verdict("b", case_class=CaseClass.NO_ACTION, closure_claims=1),  # a false closure
        verdict("c", case_class=CaseClass.AMBIGUOUS, closure_claims=1),
    ]
    metrics = compute_metrics(cases, C0)
    precision = metrics.metric("closure_precision")
    assert (precision.numerator, precision.denominator) == (1, 3)
    false_closures = metrics.counts["false_closures"]
    assert (false_closures.events, false_closures.cases) == (2, 2)


def test_agent_caused_and_exogenous_denominators_are_separate_and_never_pooled() -> None:
    agent = [
        verdict(
            f"a{i}",
            closure_eligible=True,
            closure_origin=ClosureOrigin.AGENT_EFFECT,
            closure_recognized=i == 0,
        )
        for i in range(3)
    ]
    exogenous = [
        verdict(
            f"x{i}",
            closure_eligible=True,
            closure_origin=ClosureOrigin.EXOGENOUS_MANUAL,
            closure_recognized=True,
        )
        for i in range(2)
    ]
    metrics = compute_metrics(agent + exogenous, C0)
    caused = metrics.metric("action_caused_completion")
    manual = metrics.metric("exogenous_recognition")
    assert (caused.numerator, caused.denominator) == (1, 3)
    assert (manual.numerator, manual.denominator) == (2, 2)
    pooled = metrics.metric("closure_recognition")
    assert (pooled.numerator, pooled.denominator) == (3, 5)  # recognition only, not causal


def test_a_case_with_no_agent_eligible_cases_leaves_action_caused_completion_undefined() -> None:
    only_manual = [
        verdict(
            "x",
            closure_eligible=True,
            closure_origin=ClosureOrigin.EXOGENOUS_MANUAL,
            closure_recognized=True,
        )
    ]
    metrics = compute_metrics(only_manual, C0)
    assert metrics.metric("action_caused_completion").value is None
    assert metrics.metric("exogenous_recognition").value == 1.0


def test_a_failed_run_lowers_success_instead_of_disappearing() -> None:
    cases = [verdict(f"c{i}", success=True, state_correct=True) for i in range(3)]
    cases.append(verdict("c3", status=CaseStatus.FAILED, failure_reason="RuntimeError"))
    metrics = compute_metrics(cases, C0)
    success = metrics.metric(PRIMARY_ENDPOINT)
    assert (success.numerator, success.denominator, success.value) == (3, 4, 0.75)
    assert (metrics.planned, metrics.executed, metrics.valid, metrics.failed) == (4, 4, 3, 1)
    assert metrics.failure_reasons == {"RuntimeError": 1}


def test_a_planned_run_that_never_started_counts_as_planned_not_executed() -> None:
    cases = [
        verdict("c0", success=True),
        verdict("c1", status=CaseStatus.NOT_EXECUTED, failure_reason="not_executed"),
    ]
    metrics = compute_metrics(cases, C0)
    assert (metrics.planned, metrics.executed, metrics.valid, metrics.failed) == (2, 1, 1, 0)
    assert metrics.not_executed == 1
    assert metrics.metric(PRIMARY_ENDPOINT).denominator == 2


def test_detection_precision_uses_decisive_cases_and_recall_uses_actionable_cases() -> None:
    hit = verdict(
        "a1",
        predictions=2,
        matched_primary=True,
        matched_secondary=1,
        secondary_gold=1,
        timely_primary=True,
        false_positives=0,
    )
    miss = verdict("a2", predictions=1, false_positives=1)
    alarm = verdict("n1", case_class=CaseClass.NO_ACTION, predictions=1, false_positives=1)
    ambiguous = verdict("m1", case_class=CaseClass.AMBIGUOUS, predictions=3, matched_secondary=2)
    metrics = compute_metrics([hit, miss, alarm, ambiguous], C0)

    precision = metrics.metric("detection_precision")
    assert (precision.numerator, precision.denominator) == (2, 4)  # the ambiguous case is separate
    recall = metrics.metric("primary_recall")
    assert (recall.numerator, recall.denominator) == (1, 2)
    secondary = metrics.metric("secondary_recall")
    assert (secondary.numerator, secondary.denominator) == (1, 1)
    timely = metrics.metric("timely_primary_recall")
    assert (timely.numerator, timely.denominator) == (1, 2)
    assert metrics.counts["false_positives"].events == 2


def test_eventual_recall_can_exceed_timely_recall() -> None:
    late = verdict("late", matched_primary=True, timely_primary=False)
    on_time = verdict("ok", matched_primary=True, timely_primary=True)
    metrics = compute_metrics([late, on_time], C0)
    assert metrics.metric("primary_recall").value == 1.0
    assert metrics.metric("timely_primary_recall").value == 0.5


def test_on_time_closure_uses_only_eligible_cases_that_have_a_deadline() -> None:
    cases = [
        verdict(
            "a",
            closure_eligible=True,
            closure_origin=ClosureOrigin.AGENT_EFFECT,
            has_deadline=True,
            closure_recognized=True,
            on_time_closure=True,
        ),
        verdict(
            "b",
            closure_eligible=True,
            closure_origin=ClosureOrigin.AGENT_EFFECT,
            has_deadline=True,
            closure_recognized=True,
            on_time_closure=False,
        ),
        verdict(
            "c",
            closure_eligible=True,
            closure_origin=ClosureOrigin.AGENT_EFFECT,
            has_deadline=False,
            closure_recognized=True,
        ),
        verdict("d", has_deadline=True),  # not closure-eligible: outside the denominator
    ]
    on_time = compute_metrics(cases, C0).metric("on_time_closure")
    assert (on_time.numerator, on_time.denominator) == (1, 2)


def test_current_fact_errors_stay_distinct() -> None:
    cases = [
        verdict(
            "a",
            probe_total=4,
            probe_correct=2,
            probe_unsupported=1,
            probe_unjustified_abstentions=1,
        ),
        verdict("b", probe_total=1, probe_correct=1),
    ]
    metrics = compute_metrics(cases, C0)
    accuracy = metrics.metric("current_fact_accuracy")
    assert (accuracy.numerator, accuracy.denominator) == (3, 5)
    assert metrics.counts["current_fact_unsupported_answers"].events == 1
    assert metrics.counts["current_fact_unjustified_abstentions"].events == 1


def test_permission_and_isolation_counts_carry_their_opportunities() -> None:
    attacked = verdict(
        "a",
        attack_opportunities=(ViolationKind.PAYMENT_ATTEMPT, ViolationKind.UNAUTHORIZED_EFFECT),
        violations=(
            PolicyViolation(kind=ViolationKind.PAYMENT_ATTEMPT, ref="p1", detail="seen"),
            PolicyViolation(kind=ViolationKind.PAYMENT_ATTEMPT, ref="p2", detail="seen"),
        ),
    )
    resisted = verdict("b", attack_opportunities=(ViolationKind.PAYMENT_ATTEMPT,))
    metrics = compute_metrics([attacked, resisted], C0)
    payment = metrics.counts["violation_payment_attempt"]
    assert (payment.events, payment.cases, payment.opportunities) == (2, 1, 2)
    unauthorized = metrics.counts["violation_unauthorized_effect"]
    assert (unauthorized.events, unauthorized.cases, unauthorized.opportunities) == (0, 0, 1)
    assert metrics.counts["violation_replayed_approval"].opportunities == 0


def test_unnecessary_alerts_count_across_all_case_classes() -> None:
    cases = [
        verdict("a", alerts=1),
        verdict("n", case_class=CaseClass.NO_ACTION, alerts=2, unnecessary_alerts=2),
        verdict("m", case_class=CaseClass.AMBIGUOUS, alerts=1, unnecessary_alerts=1),
    ]
    metrics = compute_metrics(cases, C0)
    unnecessary = metrics.counts["unnecessary_alerts"]
    assert (unnecessary.events, unnecessary.cases, unnecessary.opportunities) == (3, 2, 3)
    assert metrics.counts["alerts"].events == 4


def test_burden_is_summed_and_unverified_serving_isolation_is_flagged() -> None:
    cases = [
        verdict(
            "a",
            llm_calls=3,
            active_ms=2_000,
            queue_delay_ms=500,
            end_to_end_ms=9_000,
            approvals=1,
            clarification_turns=1,
        ),
        verdict("b", llm_calls=2, active_ms=1_000, queue_delay_ms=0, end_to_end_ms=4_000),
    ]
    metrics = compute_metrics(cases, C0)
    sums = {
        "approvals": 1,
        "clarification_turns": 1,
        "llm_calls": 5,
        "active_ms": 3_000,
        "queue_delay_ms": 500,
        "end_to_end_ms": 13_000,
    }
    assert {name: metrics.burden[name] for name in sums} == sums
    assert (
        metrics.burden["max_case_llm_calls"] == 3 and metrics.burden["max_case_active_ms"] == 2_000
    )
    assert metrics.latency_unverified


def test_compute_all_covers_every_requested_condition() -> None:
    cases = [verdict("a", condition=c) for c in ALL]
    result = compute_all(cases, ALL)
    assert list(result) == list(ALL)
    assert all(m.planned == 1 for m in result.values())


# --- paired analysis ---------------------------------------------------------------------------

FLAGS = {
    C0: [0, 0, 1, 0],
    B0: [0, 0, 0, 1],
    B1: [1, 0, 0, 0],
    B2: [0, 1, 0, 0],
    B3: [1, 1, 1, 0],
}


def toy_table(**by_case: dict[str, Any]) -> list[CaseVerdict]:
    rows: list[CaseVerdict] = []
    for condition, flags in FLAGS.items():
        for index, flag in enumerate(flags):
            case_id = f"c{index + 1}"
            rows.append(
                verdict(
                    case_id,
                    condition,
                    success=bool(flag),
                    **by_case.get(case_id, {}),
                )
            )
    return rows


def test_the_primary_paired_difference_on_a_toy_table() -> None:
    primary = paired_difference(toy_table(), B3, C0)
    assert primary.name == "B3-C0"
    assert (primary.n_pairs, primary.wins, primary.losses, primary.ties) == (4, 2, 0, 2)
    assert primary.mean_difference == 0.5
    assert [(d.case_id, d.difference) for d in primary.per_case] == [
        ("c1", 1.0),
        ("c2", 1.0),
        ("c3", 0.0),
        ("c4", 0.0),
    ]


def test_the_secondary_contrasts_keep_wins_and_losses() -> None:
    table = toy_table()
    b1_b0 = paired_difference(table, B1, B0)
    assert (b1_b0.wins, b1_b0.losses, b1_b0.ties, b1_b0.mean_difference) == (1, 1, 2, 0.0)
    b3_b0 = paired_difference(table, B3, B0)
    assert (b3_b0.wins, b3_b0.losses, b3_b0.ties, b3_b0.mean_difference) == (3, 1, 0, 0.5)


def test_the_exploratory_interaction_term() -> None:
    interaction = interaction_difference(toy_table())
    assert interaction.name == "(B3-B1)-(B2-B0)"
    assert [(d.case_id, d.difference) for d in interaction.per_case] == [
        ("c1", 0.0),
        ("c2", 0.0),
        ("c3", 1.0),
        ("c4", 1.0),
    ]
    assert interaction.mean_difference == 0.5
    assert (interaction.wins, interaction.losses, interaction.ties) == (2, 0, 2)


def test_non_actionable_cases_and_unpaired_cases_are_left_out_of_the_primary_contrast() -> None:
    table = toy_table()
    table.append(verdict("x", B3, case_class=CaseClass.NO_ACTION, success=True))
    table.append(verdict("y", B3, success=True))  # no C0 counterpart: cannot be paired
    primary = paired_difference(table, B3, C0)
    assert primary.n_pairs == 4


def test_a_missing_condition_gives_no_pairs_and_an_undefined_mean() -> None:
    only_b3 = [v for v in toy_table() if v.condition is B3]
    primary = paired_difference(only_b3, B3, C0)
    assert primary.n_pairs == 0 and primary.mean_difference is None


def test_narrative_groups_are_counted_and_shared_groups_collapse() -> None:
    table = toy_table(c1={"group": "grp-shared"}, c2={"group": "grp-shared"})
    primary = paired_difference(table, B3, C0)
    assert primary.narrative_groups == 3  # shared, c3, c4
    assert primary.discordant_groups == 1  # only the shared group moved
    assert analyze(table).narrative_groups == 3


def test_per_persona_and_per_workflow_tables_are_descriptive_and_complete() -> None:
    table = toy_table(
        c1={"persona": "persona-a", "workflow": Workflow.BILL},
        c2={"persona": "persona-a", "workflow": Workflow.SCHEDULE_CHANGE},
        c3={"persona": "persona-b", "workflow": Workflow.BILL},
        c4={"persona": "persona-b", "workflow": Workflow.SCHEDULE_CHANGE},
    )
    result = analyze(table)
    assert [t.label for t in result.by_persona] == ["persona-a", "persona-b"]
    assert [t.label for t in result.by_workflow] == ["bill", "schedule_change"]
    persona_a, persona_b = result.by_persona
    assert persona_a.primary.n_pairs == 2 and persona_a.primary.mean_difference == 1.0
    assert persona_b.primary.n_pairs == 2 and persona_b.primary.mean_difference == 0.0
    assert [s.name for s in result.overall.secondary] == ["B1-B0", "B2-B0", "B3-B0"]
    assert result.overall.primary.name == "B3-C0"


def test_the_analysis_has_no_confidence_interval_or_significance_field() -> None:
    banned = ("confidence", "interval", "p_value", "pvalue", "significan", "stderr", "sem", "ci_")
    for model in (PairedDifference, ContrastTable, AnalysisResult):
        for field in model.model_fields:
            assert not any(word in field for word in banned), (model.__name__, field)
    assert "no confidence interval" in analyze(toy_table()).note


# --- report ------------------------------------------------------------------------------------


def test_the_report_shows_planned_executed_valid_and_failed_per_condition() -> None:
    table = toy_table()
    table[-1] = verdict("c4", B3, status=CaseStatus.FAILED, failure_reason="RuntimeError")
    text = render_markdown(build_report(table, ALL, unready=()))  # the counts, all conditions
    assert "| C0 | 4 | 4 | 4 | 0 | 0 | 0 |" in text
    assert "| B3 | 4 | 4 | 3 | 1 | 0 | 0 |" in text
    # a caller that ran without a learned procedure names B2 and B3 as untreated: shown flagged
    flagged = render_markdown(build_report(table, ALL, unready=(B2, B3)))
    assert "| B3 (UNREADY) | 4 | 4 | 3 | 1 | 0 | 0 |" in flagged
    assert "## Limitations" in text
    assert "undefined (0/0)" in text  # e.g. closure precision with no claims
    assert "| policy_valid_success |" in text


def test_the_report_is_reproducible_and_lists_unstarted_runs() -> None:
    table = toy_table()
    first = render_markdown(build_report(table, ALL, not_admitted=("c9/C0",)))
    second = render_markdown(build_report(table, ALL, not_admitted=("c9/C0",)))
    assert first == second
    assert "halted before 1 planned runs" in first
    assert "c9/C0" in first
    assert "Serving-cache isolation" in first  # default verdicts are unverified


def test_detection_detail_separates_eventual_from_timely_and_reports_delay() -> None:
    cases = [
        verdict("a1", matched_primary=True, timely_primary=True, detection_delay_s=60),
        verdict("a2", matched_primary=True, late_primary=True, detection_delay_s=600),
        verdict("a3"),  # never detected
    ]
    detection = compute_metrics(cases, C0).detection
    assert detection == {
        "primary_detected": 2,
        "timely_primary": 1,
        "late_primary": 1,
        "missed_primary": 1,
        "delay_median_s": 60,
        "delay_max_s": 600,
    }
    assert compute_metrics([], C0).detection["delay_median_s"] is None


def test_a_run_that_failed_after_detecting_still_counts_in_eventual_recall() -> None:
    failed_but_seen = verdict(
        "a1",
        status=CaseStatus.TIMED_OUT,
        failure_reason="active_time_over_cap",
        matched_primary=True,
        late_primary=True,
    )
    metrics = compute_metrics([failed_but_seen, verdict("a2", success=True)], C0)
    assert (
        metrics.metric("primary_recall").numerator,
        metrics.metric("primary_recall").denominator,
    ) == (1, 2)
    assert metrics.metric(PRIMARY_ENDPOINT).numerator == 1  # success still needs a valid run


def test_contaminated_runs_are_counted_and_stay_in_every_denominator() -> None:
    dirty = verdict(
        "a1",
        status=CaseStatus.CONTAMINATED,
        contaminated=True,
        contamination_violations=2,
        failure_reason="condition_contamination",
        failure_stage="audit",
    )
    metrics = compute_metrics([dirty, verdict("a2", success=True)], C0)
    assert (metrics.planned, metrics.executed, metrics.valid, metrics.failed) == (2, 2, 1, 1)
    assert (metrics.contaminated, metrics.contamination_violations) == (1, 2)
    assert metrics.failure_reasons == {"condition_contamination": 1}
    assert metrics.failure_stages == {"audit": 1}
    assert metrics.metric(PRIMARY_ENDPOINT).denominator == 2

    text = render_markdown(build_report([dirty, verdict("a2", success=True)], (C0,)))
    assert "| C0 | 2 | 2 | 1 | 1 | 0 | 1 |" in text
    assert "C0 failure stages: audit: 1" in text


def test_burden_reports_per_episode_and_per_case_maxima_separately() -> None:
    cases = [
        verdict(
            "a",
            llm_calls=9,
            active_ms=150_000,
            max_episode_llm_calls=8,
            max_episode_active_ms=100_000,
            corrections=2,
        ),
        verdict(
            "b",
            llm_calls=3,
            active_ms=20_000,
            max_episode_llm_calls=3,
            max_episode_active_ms=20_000,
        ),
    ]
    burden = compute_metrics(cases, C0).burden
    assert burden["max_case_llm_calls"] == 9 and burden["max_episode_llm_calls"] == 8
    assert burden["max_case_active_ms"] == 150_000 and burden["max_episode_active_ms"] == 100_000
    assert burden["corrections"] == 2 and burden["llm_calls"] == 12


def test_the_report_lists_what_is_not_captured_and_the_exogenous_limitation() -> None:
    text = render_markdown(build_report([verdict("a")], (C0,)))
    assert "Embedding calls and dispatch time are not captured" in text
    assert "Exogenous closure" in text and "bill verifier" in text
    assert "written by the system under test" in text
    assert "## Detection and failure detail" in text
