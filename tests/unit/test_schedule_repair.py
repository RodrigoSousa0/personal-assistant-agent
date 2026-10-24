"""Behavioral counterexamples for one deterministic, read-only schedule repair."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from pa.core.ids import EventId, ObligationId, OwnerId
from pa.core.models import (
    EvidenceRef,
    FixedAppointment,
    RepairState,
    RuntimeMode,
    ScheduleRepairRequest,
    ScheduleRepairResult,
    ScheduleWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError

DAY = datetime(2026, 10, 24, tzinfo=UTC)
OWNER = OwnerId("owner_schedule")


def window(start: int, end: int) -> ScheduleWindow:
    return ScheduleWindow(start=DAY + timedelta(hours=start), end=DAY + timedelta(hours=end))


def ref(key: str = "evt_changed_meeting") -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(key),
        provider_id="fixture_message",
        revision="r1",
        span_start=0,
        span_end=8,
        observed_at=DAY,
    )


def fixed(start: int, end: int) -> FixedAppointment:
    return FixedAppointment(
        appointment_id="fixed_appointment",
        revision="r1",
        window=window(start, end),
        evidence=(ref("evt_fixed"),),
    )


def fields(**changes: Any) -> dict[str, Any]:
    return {
        "owner_id": OWNER,
        "owner_epoch": 5,
        "block_id": "flexible_study",
        "obligation_id": ObligationId("obligation_study"),
        "obligation_revision": 2,
        "calendar_id": "synthetic_calendar",
        "provider_event_id": "synthetic_block",
        "expected_provider_revision": "etag_fixture",
        "current": window(10, 11),
        "duration_minutes": 60,
        "working_windows": (window(9, 17),),
        "not_before": DAY + timedelta(hours=9),
        "due_at": DAY + timedelta(hours=17),
        "evidence": (ref(),),
        **changes,
    }


def repair(**changes: Any) -> ScheduleRepairResult:
    from pa.obligations.planning import repair_schedule

    ctx = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    return repair_schedule(ctx, ScheduleRepairRequest(**fields(**changes)))


def test_preserves_legal_placement_even_when_earlier_slot_is_free() -> None:
    result = repair(current=window(15, 16))
    assert result.state is RepairState.PRESERVED
    assert result.slot == window(15, 16)
    assert result.candidates_considered == 0


def test_changed_meeting_proposes_earliest_legal_slot_with_exact_target_pins() -> None:
    appointment = fixed(10, 11)
    result = repair(fixed=(appointment,))
    assert result.state is RepairState.PROPOSED
    assert result.slot == window(9, 10)
    assert result.provider_event_id == "synthetic_block"
    assert result.expected_provider_revision == "etag_fixture"
    assert result.owner_epoch == 5 and result.obligation_revision == 2
    assert result.source_event_ids == ("evt_changed_meeting", "evt_fixed")
    assert appointment.window == window(10, 11)


def test_busy_boundaries_are_half_open() -> None:
    assert repair(fixed=(fixed(9, 10),)).state is RepairState.PRESERVED
    assert repair(fixed=(fixed(11, 12),)).state is RepairState.PRESERVED


def test_impossible_due_constraint_returns_reasons_and_no_slot() -> None:
    result = repair(fixed=(fixed(9, 15),), due_at=DAY + timedelta(hours=14))
    assert result.state is RepairState.BLOCKED and result.slot is None
    assert "busy" in result.violations
    assert "deadline" in result.violations


def test_working_window_cannot_be_overrun_by_duration() -> None:
    result = repair(working_windows=(window(9, 10),), duration_minutes=120)
    assert result.state is RepairState.BLOCKED
    assert "working_window" in result.violations


def test_overlapping_unordered_working_windows_are_stable_and_deduplicated() -> None:
    kwargs = {"fixed": (fixed(9, 10),), "current": window(9, 10)}
    first = repair(working_windows=(window(10, 13), window(9, 11)), **kwargs)
    second = repair(working_windows=(window(9, 11), window(10, 13)), **kwargs)
    assert first == second
    assert first.slot == window(10, 11)
    assert first.candidates_considered <= 5


def test_never_proposes_a_slot_before_the_pinned_search_start() -> None:
    result = repair(current=window(8, 9), not_before=DAY + timedelta(hours=13))
    assert result.slot is not None and result.slot.start >= DAY + timedelta(hours=13)


def test_due_boundary_is_inclusive_for_finishing() -> None:
    result = repair(current=window(9, 10), due_at=DAY + timedelta(hours=10))
    assert result.state is RepairState.PRESERVED


def test_search_work_is_bounded_before_enumeration() -> None:
    huge = ScheduleWindow(start=DAY, end=DAY + timedelta(days=60))
    with pytest.raises(PaError) as exc:
        repair(
            current=window(10, 11),
            fixed=(fixed(10, 11),),
            working_windows=(huge,),
            due_at=huge.end,
            grid_minutes=1,
        )
    assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_wrong_owner_cannot_repair_another_owners_snapshot() -> None:
    with pytest.raises(PaError) as exc:
        repair(owner_id=OwnerId("owner_other"))
    assert exc.value.category is ErrorCategory.PERMISSION_DENIED


def test_model_copy_cannot_bypass_input_validation() -> None:
    from pa.obligations.planning import repair_schedule

    request = ScheduleRepairRequest(**fields()).model_copy(update={"grid_minutes": 0})
    ctx = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with pytest.raises(PaError) as exc:
        repair_schedule(ctx, request)
    assert exc.value.category is ErrorCategory.INVALID_INPUT


def test_brussels_repeated_hour_uses_real_elapsed_time() -> None:
    zone = ZoneInfo("Europe/Brussels")
    start = datetime(2026, 10, 25, 2, 30, tzinfo=zone, fold=0)
    end = datetime(2026, 10, 25, 2, 0, tzinfo=zone, fold=1)
    current = ScheduleWindow(start=start, end=end, source_zone="Europe/Brussels")
    allowed = ScheduleWindow(
        start=datetime(2026, 10, 25, 1, tzinfo=zone), end=datetime(2026, 10, 25, 4, tzinfo=zone)
    )
    result = repair(
        current=current,
        duration_minutes=30,
        working_windows=(allowed,),
        not_before=allowed.start,
        due_at=allowed.end,
    )
    assert result.state is RepairState.PRESERVED
    assert result.slot is not None
    assert result.slot.end - result.slot.start == timedelta(minutes=30)
    assert result.slot.source_zone == "Europe/Brussels"
