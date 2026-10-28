"""Bounded interval arithmetic for one flexible block, and a per-day availability check from the
calendar projection; never dispatches Calendar changes."""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum

from pydantic import ValidationError

from pa.core.models import (
    Record,
    RepairState,
    ScheduleRepairRequest,
    ScheduleRepairResult,
    ScheduleWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory.calendar_projection import CalendarProjection, Coverage, SlotKind, local_day_start

MAX_CANDIDATES = 4096
# A run of local days fits the projection's 31-day window even across a 25-hour day.
MAX_TRAVEL_DAYS = 30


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


class DayState(StrEnum):
    FREE = "free"
    TENTATIVE = "tentative"
    BUSY = "busy"


class CalendarDay(Record):
    day: date
    state: DayState


class TravelWindowCheck(Record):
    """The owner's local days (Europe/Brussels) in a trip window, each free, tentative or busy.

    `coverage` says what the projection could not see (an excluded connection, a pending update,
    recurring series that are not expanded), so a free day is a lower bound on what is free.
    """

    days: tuple[CalendarDay, ...]
    coverage: Coverage


def check_travel_window(
    ctx: TrustedContext, calendar: CalendarProjection, first_day: date, last_day: date
) -> TravelWindowCheck:
    """Classify each local day from `first_day` to `last_day` (inclusive) from the projection.

    A day is busy when a busy slot touches any part of it, tentative when only tentative slots do.
    The calendar read is one query for the whole window, with no model call and no event text.
    """
    if not isinstance(ctx, TrustedContext):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "trusted owner context is required")
    count = (last_day - first_day).days + 1
    if not 1 <= count <= MAX_TRAVEL_DAYS:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"a travel window is 1 to {MAX_TRAVEL_DAYS} days"
        )
    try:
        window_end = last_day + timedelta(1)
    except OverflowError:
        raise PaError(ErrorCategory.INVALID_INPUT, "date is outside the supported range") from None
    report = calendar.busy(ctx, local_day_start(first_day), local_day_start(window_end))
    days: list[CalendarDay] = []
    for offset in range(count):
        day = first_day + timedelta(offset)
        start, end = local_day_start(day), local_day_start(day + timedelta(1))
        kinds = {slot.kind for slot in report.slots if slot.start < end and slot.end > start}
        state = (
            DayState.BUSY
            if SlotKind.BUSY in kinds
            else DayState.TENTATIVE
            if kinds
            else DayState.FREE
        )
        days.append(CalendarDay(day=day, state=state))
    return TravelWindowCheck(days=tuple(days), coverage=report.coverage)


class FreeRun(Record):
    """A run of local days with no known busy day, and what the calendar could not see.

    `confirmed` is true only when the projection's coverage is complete. A run that is not
    confirmed means "no busy slot is known", never "the owner is free".
    """

    first_day: date
    last_day: date
    coverage: Coverage

    @property
    def confirmed(self) -> bool:
        return self.coverage.complete


def earliest_free_run(
    check: TravelWindowCheck,
    length: int,
    *,
    tentative_blocks: bool = True,
    allow_incomplete: bool = False,
) -> FreeRun | None:
    """The first run of `length` consecutive local days with no busy day (and no tentative day,
    unless `tentative_blocks` is false), or None when the window has none.

    When the calendar coverage is incomplete (a paused connection, a pending update, a series
    beyond its horizon) a run is not proof that the owner is free: it is refused with `ambiguous`
    unless the caller passes `allow_incomplete=True` and reads `FreeRun.confirmed`.
    """
    if length < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "a run is at least one day")
    blocked = {DayState.BUSY} | ({DayState.TENTATIVE} if tentative_blocks else set())
    run: list[date] = []
    for item in check.days:
        if item.state in blocked:
            run = []
            continue
        run.append(item.day)
        if len(run) == length:
            if not check.coverage.complete and not allow_incomplete:
                raise PaError(
                    ErrorCategory.AMBIGUOUS,
                    "calendar coverage is incomplete, so a free run cannot be confirmed",
                )
            return FreeRun(first_day=run[0], last_day=run[-1], coverage=check.coverage)
    return None
