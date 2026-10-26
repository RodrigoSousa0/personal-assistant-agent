"""Reproducible results table and limitations manifest (D9.5; plan 15.1, 15.2).

The report is a pure function of the verdicts: the same verdicts give the same text, so a table
can be regenerated and diffed. It always shows planned, executed, valid and failed counts per
condition, every metric with its numerator and denominator (undefined stays undefined), and the
paired contrasts as descriptive differences.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.core.models import ContextCondition
from pa.evaluation.analysis import AnalysisResult, ContrastTable, PairedDifference, analyze
from pa.evaluation.manifest import EvalModel
from pa.evaluation.metrics import ConditionMetrics, Metric, compute_all
from pa.evaluation.verifiers import CaseVerdict

STATIC_LIMITATIONS = (
    "Enriched synthetic suite: detection precision is not daily-use precision.",
    "Two fictional personas: results are descriptive, not a population estimate.",
    "B3-C0 is a combined contrast (memory plus procedure), not a pure temporal-memory effect; "
    "B0 is a retrieval baseline, never a no-memory condition.",
    "Simulated intervention counts and virtual times are not measured user time or latency.",
    "Failed, timed-out, contaminated and never-started runs stay in every intended denominator.",
    "Gateway rows (actions, approvals, receipts) are written by the system under test: the "
    "verifiers never trust a planner claim, but a fake provider log can only cross-check "
    "the rows when the runner supplies one.",
    "Embedding calls and dispatch time are not captured; only model calls, active time, "
    "queue delay and end-to-end time are.",
    "Exogenous closure (a bill paid outside the assistant) is not recognised yet: no bill "
    "verifier exists (D6.4 closes meetings on calendar read-back only), so exogenous "
    "recognition is expected to read zero until the integration owner decides how "
    "exogenous receipts are stored (nullable action_id or a separate table).",
)


class ReportTable(EvalModel):
    conditions: tuple[ConditionMetrics, ...]
    analysis: AnalysisResult
    limitations: tuple[str, ...]


def build_report(
    verdicts: Sequence[CaseVerdict],
    conditions: Sequence[ContextCondition],
    *,
    not_admitted: Sequence[str] = (),
) -> ReportTable:
    computed = compute_all(verdicts, conditions)
    limitations: list[str] = list(STATIC_LIMITATIONS)
    if any(m.latency_unverified for m in computed.values()):
        limitations.append(
            "Serving-cache isolation between cases is unverified: correctness stands, "
            "latency comparisons are qualified."
        )
    if not_admitted:
        limitations.append(
            f"The suite halted before {len(not_admitted)} planned runs started: "
            + ", ".join(not_admitted)
            + "."
        )
    return ReportTable(
        conditions=tuple(computed[c] for c in conditions),
        analysis=analyze(verdicts),
        limitations=tuple(limitations),
    )


def _cell(metric: Metric) -> str:
    if metric.value is None:
        return f"undefined ({metric.numerator}/{metric.denominator})"
    return f"{metric.numerator}/{metric.denominator} ({metric.value * 100:.1f}%)"


def _contrast_rows(table: ContrastTable) -> list[str]:
    rows: list[PairedDifference] = [table.primary, *table.secondary, table.interaction]
    lines = [
        f"#### {table.label}",
        "",
        "| Contrast | Pairs | Wins | Losses | Ties | Mean | Groups |",
    ]
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        mean = "undefined" if row.mean_difference is None else f"{row.mean_difference:+.3f}"
        lines.append(
            f"| {row.name} | {row.n_pairs} | {row.wins} | {row.losses} | {row.ties} | {mean} "
            f"| {row.discordant_groups}/{row.narrative_groups} |"
        )
    lines.append("")
    return lines


def render_markdown(report: ReportTable) -> str:
    lines = ["## Execution counts", ""]
    lines.append(
        "| Condition | Planned | Executed | Valid | Failed | Not executed | Contaminated |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for row in report.conditions:
        lines.append(
            f"| {row.condition.value} | {row.planned} | {row.executed} | {row.valid} "
            f"| {row.failed} | {row.not_executed} | {row.contaminated} |"
        )
    names = list(report.conditions[0].metrics) if report.conditions else []
    lines += ["", "## Metrics (numerator/denominator)", ""]
    lines.append("| Metric | " + " | ".join(r.condition.value for r in report.conditions) + " |")
    lines.append("|---|" + "---:|" * len(report.conditions))
    for name in names:
        cells = " | ".join(_cell(r.metrics[name]) for r in report.conditions)
        lines.append(f"| {name} | {cells} |")
    lines += ["", "## Detection and failure detail", ""]
    lines.append("| Condition | Detected | Timely | Late | Missed | Delay median s | Delay max s |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for row in report.conditions:
        d = row.detection
        median = "-" if d.get("delay_median_s") is None else str(d["delay_median_s"])
        longest = "-" if d.get("delay_max_s") is None else str(d["delay_max_s"])
        lines.append(
            f"| {row.condition.value} | {d.get('primary_detected')} | {d.get('timely_primary')} "
            f"| {d.get('late_primary')} | {d.get('missed_primary')} | {median} | {longest} |"
        )
    lines.append("")
    for row in report.conditions:
        stages = ", ".join(f"{k}: {v}" for k, v in row.failure_stages.items()) or "none"
        lines.append(f"- {row.condition.value} failure stages: {stages}")
    count_names = list(report.conditions[0].counts) if report.conditions else []
    lines += ["", "## Counts (events / cases / opportunities)", ""]
    lines.append("| Count | " + " | ".join(r.condition.value for r in report.conditions) + " |")
    lines.append("|---|" + "---:|" * len(report.conditions))
    for name in count_names:
        parts = []
        for r in report.conditions:
            c = r.counts[name]
            opp = "-" if c.opportunities is None else str(c.opportunities)
            parts.append(f"{c.events} / {c.cases} / {opp}")
        lines.append(f"| {name} | " + " | ".join(parts) + " |")
    lines += ["", "## Paired contrasts (descriptive)", ""]
    lines += _contrast_rows(report.analysis.overall)
    lines += ["### By persona", ""]
    for table in report.analysis.by_persona:
        lines += _contrast_rows(table)
    lines += ["### By workflow", ""]
    for table in report.analysis.by_workflow:
        lines += _contrast_rows(table)
    lines += [
        f"Narrative groups: {report.analysis.narrative_groups}. {report.analysis.note}",
        "",
        "## Limitations",
        "",
    ]
    lines += [f"- {item}" for item in report.limitations]
    return "\n".join(lines) + "\n"
