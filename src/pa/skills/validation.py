"""Synthetic development validation of a drafted candidate (D7.3, AD-33 part 2).

Reports here are `development_only`: they come from synthetic cases the code owns and cannot
stand in for D8's independent promotion suite. Validation never calls a model, a provider or a
tool. It checks that a version is plain, owner-isolated and free of copied private text, then runs
the typed behaviour on a synthetic schedule request and requires a legal slot inside the owner's
own preferred window (a parameter copied from the owner's preference fact).

A passed report makes the candidate VALIDATED and nothing more. Switching it on is the owner's
one tap (`pa.channel.workflow_switch`); this module has no way to do it and never will (the
8 Nov owner decision overrides the backlog's standing-policy auto-activation).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pa.core.clock import ensure_utc
from pa.core.ids import EventId, ObligationId, OwnerId, new_id
from pa.core.models import (
    EvidenceRef,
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
from pa.skills.registry import SkillRegistry, require_trusted
from pa.skills.selection import BRUSSELS, preferred_window, repair_with_procedure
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


def development_cases(owner_id: OwnerId) -> tuple[DevelopmentCase, ...]:
    """The code-owned fixture: one Monday (26 Oct 2026, right after the clock change), working
    06:00-23:00 local, a one-hour block sitting at 13:00 local, due on Wednesday evening. The
    owner's own preference arrives through the version's parameter, so a window the owner chose
    is what the slot is checked against; nothing in the case is read from the owner's data."""
    observed = datetime(2026, 10, 25, 9, 0, tzinfo=UTC)

    def at(day: int, hour: int) -> datetime:
        return datetime(2026, 10, day, hour, 0, tzinfo=UTC)

    request = ScheduleRepairRequest(
        owner_id=owner_id,
        owner_epoch=1,
        block_id="block_development",
        obligation_id=ObligationId("obl_development"),
        obligation_revision=1,
        calendar_id="synthetic_calendar",
        provider_event_id="synthetic_block",
        expected_provider_revision="etag_synthetic",
        current=ScheduleWindow(start=at(26, 12), end=at(26, 13)),
        duration_minutes=60,
        working_windows=(ScheduleWindow(start=at(26, 5), end=at(26, 22)),),
        not_before=at(26, 5),
        due_at=at(28, 17),
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_synthetic_schedule"),
                provider_id="synthetic_schedule",
                revision="1",
                span_start=0,
                span_end=9,
                observed_at=observed,
            ),
        ),
    )
    return (DevelopmentCase("dev-morning-or-evening", request),)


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
    """Runs of `QUOTE_LIMIT + 1` characters after NFKC (fullwidth and decomposed forms), casefold
    and dropping everything that is not a letter or digit, so spacing and punctuation cannot hide a
    copied run."""
    flat = "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())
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

    try:
        repaired = repair_with_procedure(ctx, version, case.request)
    except PaError as exc:
        return outcome(False, f"repair refused: {exc.category.value}")
    result = repaired.result
    if result.state is RepairState.BLOCKED or result.slot is None:
        return outcome(False, "no legal slot: " + ",".join(result.violations))
    problems = _slot_problems(case.request, result.slot)
    if problems:
        return outcome(False, "illegal slot: " + ", ".join(problems))
    parameter = preferred_window(version.manifest)
    if parameter is not None:
        if repaired.preference_not_met:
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
        leakage_ok = not leakage_problems(body, self._private_texts(ctx, stored))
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

    def record_failure(
        self, ctx: TrustedContext, name: str, version: str, reason: str
    ) -> ValidationReport | None:
        """A failed report for a candidate whose validation could not run, so it is rejected and
        never tried again. None when even that cannot be stored (the caller remembers it)."""
        require_trusted(ctx)
        stored = self._registry.get_version(ctx, name, version)
        if stored is None or stored.state is not SkillVersionState.CANDIDATE:
            return None
        report = ValidationReport(
            report_id=new_id("report"),
            owner_id=ctx.owner_id,
            name=stored.manifest.name,
            version=stored.manifest.version,
            content_hash=stored.content_hash,
            suite_id=SUITE_ID,
            development_only=True,
            cases=(ValidationCaseResult(case_id="validation-error", passed=False, reason=reason),),
            policy_ok=False,
            isolation_ok=False,
            leakage_ok=False,
            passed=False,
            created_at=ensure_utc(self._registry.clock.now()),
        )
        try:
            return self._registry.record_validation(ctx, report)
        except PaError:
            return None

    def _isolated(
        self, ctx: TrustedContext, stored: SkillVersion, foreign_identifiers: Collection[str]
    ) -> bool:
        manifest = stored.manifest
        body = stored.body or ""
        if manifest.owner_id != ctx.owner_id:
            return False
        if not self._registry.support_intact(ctx, manifest.name, manifest.version):
            return False  # evidence retracted or erased since the draft was written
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

    def _private_texts(self, ctx: TrustedContext, stored: SkillVersion) -> list[str]:
        """What the body must not quote: every source body the version rests on (its support
        rows, so the evidence of the facts and of the parent too) and the values of the owner's
        timing and style facts, which are what the generator was shown."""
        texts: list[str] = []
        with self._registry.store.db.reader() as conn:
            event_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT source_event_id FROM skill_version_support"
                    " WHERE owner_id = ? AND name = ? AND version = ?",
                    (ctx.owner_id, stored.manifest.name, stored.manifest.version),
                )
            ]
            payloads = [
                row[0]
                for row in conn.execute(
                    "SELECT payload_json FROM fact_changes WHERE owner_id = ? AND erased = 0"
                    " AND (predicate LIKE 'timing.%' OR predicate LIKE 'style.%')",
                    (ctx.owner_id,),
                )
            ]
        for event_id in event_ids:
            text = self._registry.store.events.get_body(ctx, EventId(event_id))
            if text:
                texts.append(text)
        for payload in payloads:
            try:
                texts.extend(_strings(json.loads(payload)))
            except ValueError:
                continue
        return texts


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for item in value.values() for t in _strings(item)]
    if isinstance(value, list):
        return [t for item in value for t in _strings(item)]
    return []
