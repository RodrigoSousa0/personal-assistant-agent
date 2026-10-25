"""Synthetic development validation and the learning path's auto-activation (D7.3, D7.4).

Reports here are `development_only`: they come from synthetic cases the developer supplies and
cannot stand in for D8's independent promotion suite. Validation never calls a model. It checks
that a version is plain, owner-isolated and free of copied private text, then runs the typed
behaviour on synthetic schedule requests and requires a legal slot inside the preferred window.
Activation stays the registry's compare-and-swap; the learning path may call it only for a
passed, non-effect version when the owner's standing policy allows it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from pa.actions.policy import is_effect_bearing
from pa.core.clock import ensure_utc
from pa.core.ids import new_id
from pa.core.models import (
    ActivationReceipt,
    RepairState,
    ScheduleRepairRequest,
    ScheduleWindow,
    SkillVersion,
    SkillVersionState,
    TrustedContext,
    ValidationCaseResult,
    ValidationReport,
)
from pa.core.results import ErrorCategory, PaError
from pa.obligations.planning import repair_schedule
from pa.skills.registry import LearningMode, SkillRegistry, require_trusted
from pa.skills.selection import BRUSSELS, apply_procedure, preferred_window
from pa.skills.skillmd import body_problems

SUITE_ID = "dev-synthetic"
MAX_CASES = 64
QUOTE_LIMIT = 20  # a copied run longer than this many characters counts as a quote

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b")
_TIME = re.compile(r"\b\d{1,2}:\d{2}\b|\b\d{1,2}\s?(?:am|pm|h)\b|\b\d{1,2}h\d{2}\b", re.IGNORECASE)
_MONTH_DAY = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"[€$£]\s?\d|\d\s?[€$£]|\b\d+(?:[.,]\d+)?\s?(?:eur|euros?|usd|gbp|chf|dollars?|pounds?)\b",
    re.IGNORECASE,
)
# Snake_case tokens are how this codebase spells owner, event, fact and case identifiers.
_IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DevelopmentCase:
    """One synthetic schedule request the version must handle legally and in its window."""

    case_id: str
    request: ScheduleRepairRequest


def leakage_problems(body: str, trace_bodies: Collection[str]) -> tuple[str, ...]:
    """Stable reasons the body carries facts that belong in runtime inputs, not a procedure."""
    problems: list[str] = []
    if _DATE.search(body) or _MONTH_DAY.search(body):
        problems.append("a date")
    if _TIME.search(body):
        problems.append("a time")
    if _AMOUNT.search(body):
        problems.append("an amount")
    if _IDENTIFIER.search(body):
        problems.append("an identifier")
    shingles = _shingles(body)
    if any(_shingles(text) & shingles for text in trace_bodies):
        problems.append("a quotation copied from a source")
    return tuple(problems)


def _shingles(text: str) -> set[str]:
    flat = " ".join(text.casefold().split())
    size = QUOTE_LIMIT + 1
    return {flat[i : i + size] for i in range(max(0, len(flat) - size + 1))}


def _slot_problems(request: ScheduleRepairRequest, slot: ScheduleWindow) -> list[str]:
    """Legality against the original, un-narrowed request."""
    reasons: list[str] = []
    if int((slot.end - slot.start).total_seconds() // 60) != request.duration_minutes:
        reasons.append("duration")
    if slot.start < request.not_before or slot.end > request.due_at:
        reasons.append("outside the allowed period")
    if not any(w.start <= slot.start and slot.end <= w.end for w in request.working_windows):
        reasons.append("outside the working windows")
    if any(slot.start < f.window.end and f.window.start < slot.end for f in request.fixed):
        reasons.append("overlaps a fixed appointment")
    return reasons


def _inside_preferred(value: str, slot: ScheduleWindow) -> bool:
    start_text, end_text = value.split("-")
    start, end = slot.start.astimezone(BRUSSELS), slot.end.astimezone(BRUSSELS)
    return (
        start.date() == end.date()
        and start.strftime("%H:%M") >= start_text
        and end.strftime("%H:%M") <= end_text
    )


def run_case(
    ctx: TrustedContext, version: SkillVersion, case: DevelopmentCase
) -> ValidationCaseResult:
    """The behavioural check: apply the procedure, repair the schedule, inspect the slot."""

    def outcome(passed: bool, reason: str) -> ValidationCaseResult:
        return ValidationCaseResult(case_id=case.case_id, passed=passed, reason=reason[:200])

    applied = apply_procedure(version, case.request)
    try:
        result = repair_schedule(ctx, applied)
    except PaError as exc:
        return outcome(False, f"repair refused: {exc.category.value}")
    if result.state is RepairState.BLOCKED or result.slot is None:
        return outcome(False, "no legal slot: " + ",".join(result.violations))
    problems = _slot_problems(case.request, result.slot)
    if problems:
        return outcome(False, "illegal slot: " + ", ".join(problems))
    parameter = preferred_window(version.manifest)
    if parameter is not None:
        if applied is case.request:
            return outcome(False, "preference cannot be met")
        if not _inside_preferred(parameter.value, result.slot):
            return outcome(False, "slot is outside the preferred window")
    return outcome(True, "legal slot inside the preferred window")


class DevelopmentValidator:
    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    def validate_development(
        self,
        ctx: TrustedContext,
        name: str,
        version: str,
        cases: Sequence[DevelopmentCase],
        *,
        foreign_identifiers: Collection[str] = (),
    ) -> ValidationReport:
        """Validate one stored candidate and record the report (version -> validated/rejected).

        `foreign_identifiers` are other personas' fixture identifiers the body must not carry;
        the caller supplies them, so validation never reads another owner's data.
        """
        require_trusted(ctx)
        if not 1 <= len(cases) <= MAX_CASES:
            raise PaError(ErrorCategory.INVALID_INPUT, "validation needs 1-64 cases")
        if len({case.case_id for case in cases}) != len(cases):
            raise PaError(ErrorCategory.INVALID_INPUT, "each validation case appears once")
        stored = self._registry.get_version(ctx, name, version)
        if stored is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the skill version is unavailable")
        if stored.state is not SkillVersionState.CANDIDATE or stored.body is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "only a candidate version is validated")
        body = stored.body
        manifest = stored.manifest
        policy_ok = (
            not manifest.required_capabilities
            and not body_problems(body)
            and hashlib.sha256(body.encode("utf-8")).hexdigest() == manifest.body_sha256
        )
        isolation_ok = self._isolated(ctx, stored, foreign_identifiers)
        leakage_ok = not leakage_problems(body, self._trace_bodies(ctx, stored))
        results = tuple(run_case(ctx, stored, case) for case in cases)
        report = ValidationReport(
            report_id=new_id("report"),
            owner_id=ctx.owner_id,
            name=manifest.name,
            version=manifest.version,
            content_hash=stored.content_hash,
            suite_id=SUITE_ID,
            development_only=True,
            cases=results,
            policy_ok=policy_ok,
            isolation_ok=isolation_ok,
            leakage_ok=leakage_ok,
            passed=all(r.passed for r in results) and policy_ok and isolation_ok and leakage_ok,
            created_at=ensure_utc(self._registry.clock.now()),
        )
        return self._registry.record_validation(ctx, report)

    def validate_and_activate(
        self,
        ctx: TrustedContext,
        name: str,
        version: str,
        cases: Sequence[DevelopmentCase],
        *,
        foreign_identifiers: Collection[str] = (),
    ) -> tuple[ValidationReport, ActivationReceipt | None]:
        """The learning path: validate, then activate only a passed non-effect version when the
        owner's policy asks for it, against the head revision read now. A lost race or a
        policy change leaves the validated version inactive; it is never forced."""
        report = self.validate_development(
            ctx, name, version, cases, foreign_identifiers=foreign_identifiers
        )
        policy = self._registry.learning_policy(ctx)
        stored = self._registry.get_version(ctx, name, version)
        current = self._registry.active_version(ctx, name)
        if (
            not report.passed
            or stored is None
            # Only a direct successor of what is active now: a disabled skill stays off, and an
            # owner's newer choice (rollback, another activation) is never overridden.
            or current is None
            or stored.manifest.provenance.parent_version != current
            or policy is None
            or policy.mode is not LearningMode.DEVELOPMENT
            or not policy.auto_activate_non_effect
            or is_effect_bearing(stored.manifest.required_capabilities)
        ):
            return report, None
        try:
            receipt = self._registry.activate(
                ctx,
                name,
                version,
                report_id=report.report_id,
                expected_active_version=current,
                expected_catalog_revision=self._registry.catalog_revision(ctx),
                reason="auto: passed synthetic development validation",
            )
        except PaError as exc:
            if exc.category in (ErrorCategory.STALE_REVISION, ErrorCategory.PERMISSION_DENIED):
                return report, None
            raise
        return report, receipt

    def _isolated(
        self, ctx: TrustedContext, stored: SkillVersion, foreign_identifiers: Collection[str]
    ) -> bool:
        manifest = stored.manifest
        body = stored.body or ""
        if manifest.owner_id != ctx.owner_id:
            return False
        if any(identifier and identifier in body for identifier in foreign_identifiers):
            return False
        personalization = manifest.personalization
        fact_ids = {p.source_fact_id for p in manifest.parameters}
        trace_ids: set[str] = set()
        feedback_keys: set[str] = set()
        if personalization is not None:
            fact_ids |= set(personalization.preference_fact_ids)
            trace_ids = set(personalization.trace_event_ids)
            feedback_keys = set(personalization.feedback_keys)
        with self._registry.store.db.reader() as conn:
            return (
                all(
                    conn.execute(
                        "SELECT 1 FROM fact_changes WHERE owner_id = ? AND fact_id = ?",
                        (ctx.owner_id, fact_id),
                    ).fetchone()
                    is not None
                    for fact_id in fact_ids
                )
                and all(
                    conn.execute(
                        "SELECT 1 FROM source_events WHERE owner_id = ? AND event_id = ?",
                        (ctx.owner_id, event_id),
                    ).fetchone()
                    is not None
                    for event_id in trace_ids
                )
                and all(
                    conn.execute(
                        "SELECT 1 FROM feedback_receipts WHERE owner_id = ? AND feedback_key = ?",
                        (ctx.owner_id, key),
                    ).fetchone()
                    is not None
                    for key in feedback_keys
                )
            )

    def _trace_bodies(self, ctx: TrustedContext, stored: SkillVersion) -> list[str]:
        personalization = stored.manifest.personalization
        if personalization is None:
            return []
        bodies = (
            self._registry.store.events.get_body(ctx, event_id)
            for event_id in personalization.trace_event_ids
        )
        return [text for text in bodies if text]
