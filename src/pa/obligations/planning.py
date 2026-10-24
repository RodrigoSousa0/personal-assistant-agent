"""Bounded interval arithmetic for one flexible block; never dispatches Calendar changes."""

from __future__ import annotations

from datetime import timedelta

from pydantic import ValidationError

from pa.core.models import (
    RepairState,
    ScheduleRepairRequest,
    ScheduleRepairResult,
    ScheduleWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError

MAX_CANDIDATES = 4096


def _working_union(windows: tuple[ScheduleWindow, ...]) -> tuple[ScheduleWindow, ...]:
    merged: list[ScheduleWindow] = []
    for item in sorted(windows, key=lambda w: (w.start, w.end)):
        if not merged or item.start > merged[-1].end:
            merged.append(item)
            continue
        previous = merged[-1]
        merged[-1] = ScheduleWindow(
            start=previous.start,
            end=max(previous.end, item.end),
            source_zone=previous.source_zone if previous.source_zone == item.source_zone else None,
        )
    return tuple(merged)


def repair_schedule(ctx: TrustedContext, request: ScheduleRepairRequest) -> ScheduleRepairResult:
    """Preserve a legal placement; otherwise propose the earliest legal grid slot.

    Inputs are pinned code-owned schedule data. UTC arithmetic distinguishes the two
    Brussels 02:30 instants during DST. D6 must refresh coverage and target revisions
    before presenting/applying any resulting Calendar action.
    """
    if not isinstance(ctx, TrustedContext):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "trusted owner context is required")
    try:
        request = ScheduleRepairRequest.model_validate(request.model_dump())
    except (ValidationError, AttributeError, TypeError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid repair snapshot") from exc
    if request.owner_id != ctx.owner_id:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "schedule snapshot belongs to another owner")
    if len({f.appointment_id for f in request.fixed}) != len(request.fixed):
        raise PaError(ErrorCategory.INVALID_INPUT, "fixed appointment identities must be unique")
    sources = tuple(
        dict.fromkeys(
            ref.source_event_id
            for ref in (*request.evidence, *(ref for f in request.fixed for ref in f.evidence))
        )
    )
    if len(sources) > 128:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "repair support exceeds its source limit")
    duration = timedelta(minutes=request.duration_minutes)
    step = timedelta(minutes=request.grid_minutes)
    windows = _working_union(request.working_windows)

    def violations(slot: ScheduleWindow) -> tuple[str, ...]:
        reasons: list[str] = []
        if slot.end - slot.start != duration:
            reasons.append("duration")
        if slot.start < request.not_before:
            reasons.append("search_start")
        if slot.end > request.due_at:
            reasons.append("deadline")
        if not any(w.start <= slot.start and slot.end <= w.end for w in windows):
            reasons.append("working_window")
        if any(slot.start < f.window.end and f.window.start < slot.end for f in request.fixed):
            reasons.append("busy")
        return tuple(reasons)

    def result(
        state: RepairState,
        slot: ScheduleWindow | None,
        count: int,
        reasons: tuple[str, ...] = (),
    ) -> ScheduleRepairResult:
        return ScheduleRepairResult(
            owner_id=ctx.owner_id,
            owner_epoch=request.owner_epoch,
            block_id=request.block_id,
            obligation_id=request.obligation_id,
            obligation_revision=request.obligation_revision,
            calendar_id=request.calendar_id,
            provider_event_id=request.provider_event_id,
            expected_provider_revision=request.expected_provider_revision,
            state=state,
            slot=slot,
            candidates_considered=count,
            violations=reasons,
            source_event_ids=sources,
        )

    initial = violations(request.current)
    if not initial:
        return result(RepairState.PRESERVED, request.current, 0)

    # Compute the full search bound before enumeration. Overlapping windows have
    # already merged, so the same grid position cannot consume work twice.
    searches: list[tuple[ScheduleWindow, int]] = []
    total = 0
    for window in windows:
        start = max(window.start, request.not_before)
        last = min(window.end, request.due_at) - duration
        count = 0 if last < start else (last - start) // step + 1
        total += count
        if total > MAX_CANDIDATES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "repair grid exceeds candidate limit")
        if count:
            searches.append(
                (ScheduleWindow(start=start, end=window.end, source_zone=window.source_zone), count)
            )

    considered = 0
    all_reasons = set(initial)
    if any(window.end > request.due_at for window in windows):
        all_reasons.add("deadline")
    for window, count in searches:
        for offset in range(count):
            start = window.start + step * offset
            slot = ScheduleWindow(start=start, end=start + duration, source_zone=window.source_zone)
            considered += 1
            reasons = violations(slot)
            if not reasons:
                return result(RepairState.PROPOSED, slot, considered)
            all_reasons.update(reasons)
    if not searches:
        all_reasons.add("working_window")
    # Stable public reason codes are data, never instructions or inferred permission.
    return result(RepairState.BLOCKED, None, considered, tuple(sorted(all_reasons)))
