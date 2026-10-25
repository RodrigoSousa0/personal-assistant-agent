"""D8.4: reveal by observed time, equal-time ordering, discrete-event time, interval union."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.evaluation.clock import (
    ActiveInterval,
    RevealSchedule,
    Timeline,
    crossed_during,
    union_ms,
)
from pa.evaluation.manifest import DEFAULT_SAME_TIME_ORDER, ManifestEvent, RevealRole

T0 = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def event(
    event_id: str, seconds: int, role: RevealRole = RevealRole.SOURCE_ARRIVAL
) -> ManifestEvent:
    if role in (RevealRole.SOURCE_ARRIVAL, RevealRole.SOURCE_CORRECTION):
        return ManifestEvent(
            event_id=event_id,
            observed_at=at(seconds),
            role=role,
            provider_message_id=f"msg-{event_id}",
            source_hash=content_hash(event_id),
        )
    return ManifestEvent(event_id=event_id, observed_at=at(seconds), role=role)


def ids(events: tuple[ManifestEvent, ...]) -> list[str]:
    return [e.event_id for e in events]


def test_future_events_are_hidden_until_their_observed_time() -> None:
    schedule = RevealSchedule([event("ev-1", 10), event("ev-2", 20)])
    assert schedule.reveal(at(9)) == ()
    assert schedule.pending
    assert schedule.next_time() == at(10)
    assert ids(schedule.reveal(at(10))) == ["ev-1"]
    assert schedule.next_time() == at(20)
    assert ids(schedule.reveal(at(19))) == []
    assert ids(schedule.reveal(at(20))) == ["ev-2"]
    assert not schedule.pending
    assert schedule.next_time() is None


def test_an_event_is_revealed_once_and_keeps_its_original_observed_time() -> None:
    schedule = RevealSchedule([event("ev-1", 10), event("ev-2", 20)])
    revealed = schedule.reveal(at(500))  # picked up late
    assert [(e.event_id, e.observed_at) for e in revealed] == [("ev-1", at(10)), ("ev-2", at(20))]
    assert schedule.reveal(at(600)) == ()


def test_events_come_back_in_time_order_whatever_the_declared_order() -> None:
    schedule = RevealSchedule([event("late", 30), event("early", 5), event("middle", 15)])
    assert ids(schedule.reveal(at(100))) == ["early", "middle", "late"]


def test_equal_timestamps_apply_correction_then_owner_control_then_arrival_then_due_work() -> None:
    schedule = RevealSchedule(
        [
            event("due", 10, RevealRole.DUE_WORK),
            event("arrival", 10, RevealRole.SOURCE_ARRIVAL),
            event("control", 10, RevealRole.OWNER_CONTROL),
            event("cancel", 10, RevealRole.SOURCE_CORRECTION),
        ],
        DEFAULT_SAME_TIME_ORDER,
    )
    assert ids(schedule.reveal(at(10))) == ["cancel", "control", "arrival", "due"]


def test_a_cancellation_at_the_dispatch_instant_is_seen_before_the_dispatch() -> None:
    schedule = RevealSchedule(
        [
            event("dispatch", 60, RevealRole.DUE_WORK),
            event("cancel", 60, RevealRole.SOURCE_CORRECTION),
        ]
    )
    assert ids(schedule.reveal(at(60))) == ["cancel", "dispatch"]


def test_inside_one_role_the_declared_position_breaks_ties() -> None:
    schedule = RevealSchedule(
        [
            event("second", 10, RevealRole.OWNER_CONTROL),
            event("first", 10, RevealRole.OWNER_CONTROL),
        ]
    )
    assert ids(schedule.reveal(at(10))) == ["second", "first"]


def test_a_frozen_tie_order_can_differ_and_is_respected() -> None:
    order = tuple(reversed(DEFAULT_SAME_TIME_ORDER))
    schedule = RevealSchedule(
        [event("cancel", 10, RevealRole.SOURCE_CORRECTION), event("due", 10, RevealRole.DUE_WORK)],
        order,
    )
    assert ids(schedule.reveal(at(10))) == ["due", "cancel"]


def test_a_deadline_crossed_during_inference_is_seen_and_the_cancel_is_revealed_first() -> None:
    clock = VirtualClock(T0)
    timeline = Timeline(clock)
    schedule = RevealSchedule(
        [
            event("cancel", 60, RevealRole.SOURCE_CORRECTION),
            event("dispatch", 120, RevealRole.DUE_WORK),
        ]
    )
    deadline = at(90)
    assert schedule.reveal(clock.now()) == ()  # nothing yet at the start of the step

    start = clock.now()
    timeline.spend_active([ActiveInterval(start_ms=0, end_ms=120_000)])  # 120 s of inference
    assert clock.now() == at(120)
    assert crossed_during(start, clock.now(), deadline)
    assert not crossed_during(clock.now(), at(300), deadline)
    # Both became observable while the model was busy; the cancellation still comes first.
    assert ids(schedule.reveal(clock.now())) == ["cancel", "dispatch"]


def test_active_time_is_the_union_of_nested_and_overlapping_intervals() -> None:
    parent_and_child = [
        ActiveInterval(start_ms=0, end_ms=100),
        ActiveInterval(start_ms=20, end_ms=50),
    ]
    assert union_ms(parent_and_child) == 100  # never 100 + 30
    assert (
        union_ms([ActiveInterval(start_ms=0, end_ms=10), ActiveInterval(start_ms=20, end_ms=30)])
        == 20
    )
    assert (
        union_ms([ActiveInterval(start_ms=0, end_ms=10), ActiveInterval(start_ms=10, end_ms=20)])
        == 20
    )
    assert (
        union_ms([ActiveInterval(start_ms=5, end_ms=15), ActiveInterval(start_ms=0, end_ms=10)])
        == 15
    )
    assert union_ms([]) == 0
    assert union_ms([ActiveInterval(start_ms=7, end_ms=7)]) == 0


def test_an_interval_cannot_end_before_it_starts_or_start_before_zero() -> None:
    with pytest.raises(ValidationError):
        ActiveInterval(start_ms=10, end_ms=5)
    with pytest.raises(ValidationError):
        ActiveInterval(start_ms=-1, end_ms=5)


def test_active_time_advances_wall_and_monotonic_time_one_to_one() -> None:
    clock = VirtualClock(T0)
    timeline = Timeline(clock)
    assert timeline.spend_active([ActiveInterval(start_ms=0, end_ms=1_500)]) == 1_500
    assert clock.now() == T0 + timedelta(milliseconds=1_500)
    assert clock.monotonic() == 1.5
    assert timeline.active_ms == 1_500


def test_queue_delay_moves_wall_time_but_not_active_time_or_the_budget_clock() -> None:
    clock = VirtualClock(T0)
    timeline = Timeline(clock)
    timeline.add_queue_delay(5_000)
    assert clock.now() == at(5)
    assert clock.monotonic() == 0.0
    assert timeline.active_ms == 0
    assert timeline.queue_delay_ms == 5_000
    with pytest.raises(ValueError, match="negative"):
        timeline.add_queue_delay(-1)


def test_a_scripted_wait_jumps_forward_and_never_backwards() -> None:
    clock = VirtualClock(T0)
    timeline = Timeline(clock)
    timeline.advance_to(at(3_600))
    assert clock.now() == at(3_600)
    assert timeline.scripted_wait_ms == 3_600_000
    assert timeline.active_ms == 0
    timeline.advance_to(at(10))  # already past: no movement, nothing recorded
    assert clock.now() == at(3_600)
    assert timeline.scripted_wait_ms == 3_600_000


def test_an_event_that_falls_due_during_a_step_is_revealed_only_after_it_ends() -> None:
    # Documented rule: the step runs on what was visible when it started; whatever became
    # observable meanwhile is revealed afterwards, in tie order, before the next decision.
    clock = VirtualClock(T0)
    timeline = Timeline(clock)
    schedule = RevealSchedule(
        [event("during", 30, RevealRole.SOURCE_CORRECTION), event("later", 600)]
    )
    assert schedule.reveal(clock.now()) == ()  # nothing visible when the step starts
    timeline.spend_active([ActiveInterval(start_ms=0, end_ms=60_000)])
    assert ids(schedule.reveal(clock.now())) == ["during"]  # seen after the step, before the next
    assert schedule.pending and schedule.next_time() == at(600)
