"""D4.17a: the lines code writes about what an effect did are language-neutral, built from the
stored payload and the dispatch outcome, and honest about `unknown`. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.actions.calendar_events import calendar_create_payload, calendar_delete_payload
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.channel.notifications import notify_owner_payload
from pa.channel.result_lines import (
    EN_DASH,
    UNKNOWN_LINE,
    effect_line,
    event_span,
    not_done,
    refusal_line,
)
from pa.core.ids import OwnerId
from pa.core.models import ActionPayload, CapabilityId, DispatchOutcome
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
DOT = "·"
FRIDAY = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # 15:00 in Brussels (CET)


def create(start: datetime, end: datetime, title: str = "Dentist") -> ActionPayload:
    return calendar_create_payload(
        OWNER, calendar_id="cal_primary", intent_key="chat:1", title=title, start=start, end=end
    )


def test_a_confirmed_create_is_added_with_a_compact_local_window() -> None:
    line = effect_line(create(FRIDAY, FRIDAY + timedelta(hours=1)), DispatchOutcome.CONFIRMED)

    assert line == f"Added: Dentist {DOT} 2026-10-30 15:00{EN_DASH}16:00 (Europe/Brussels)"


def test_summer_and_winter_time_are_both_shown_in_brussels_wall_time() -> None:
    summer = datetime(2026, 7, 1, 7, 0, tzinfo=UTC)  # 09:00 CEST
    assert event_span(summer, summer + timedelta(hours=2)) == (
        f"2026-07-01 09:00{EN_DASH}11:00 (Europe/Brussels)"
    )


def test_a_window_over_midnight_is_written_in_full_for_both_ends() -> None:
    start = datetime(2026, 10, 30, 22, 30, tzinfo=UTC)  # 23:30 CET
    span = event_span(start, start + timedelta(hours=2))
    assert span == (
        f"2026-10-30 23:30 (Europe/Brussels) {EN_DASH} 2026-10-31 01:30 (Europe/Brussels)"
    )


def test_the_hour_that_happens_twice_names_its_zone_on_both_ends() -> None:
    # 25 Oct 2026: 02:30 occurs as CEST (00:30Z) and again as CET (01:30Z).
    start = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert event_span(start, start + timedelta(hours=1)) == (
        f"2026-10-25 02:30 CEST (Europe/Brussels) {EN_DASH} 2026-10-25 02:30 CET (Europe/Brussels)"
    )


def test_a_confirmed_delete_uses_the_receipt_line_of_the_payload() -> None:
    payload = calendar_delete_payload(
        OWNER,
        calendar_id="cal_primary",
        event_key="evt_dinner",
        etag='"etag-1"',
        title="Dentist",
        start=FRIDAY,
    )
    assert effect_line(payload, DispatchOutcome.CONFIRMED) == (
        f"Deleted: Dentist {DOT} 2026-10-30 15:00 (Europe/Brussels)"
    )


def test_a_confirmed_move_names_the_new_window_and_no_title() -> None:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    payload = ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="cal_primary",
        arguments={
            "calendar_id": "cal_primary",
            "event_id": "evt_dinner",
            "etag": '"etag-1"',
            "start": "2026-12-26T18:00:00.000000Z",
            "end": "2026-12-26T20:00:00.000000Z",
        },
        policy_revision=POLICY_REVISION,
    )
    assert effect_line(payload, DispatchOutcome.CONFIRMED) == (
        f"Moved: 2026-12-26 19:00{EN_DASH}21:00 (Europe/Brussels)"
    )


@pytest.mark.parametrize(
    ("outcome", "line"),
    [
        (DispatchOutcome.UNKNOWN, UNKNOWN_LINE),
        (DispatchOutcome.KNOWN_NOT_SENT, "Not done: known_not_sent"),
    ],
)
def test_an_effect_that_is_not_confirmed_never_says_it_happened(
    outcome: DispatchOutcome, line: str
) -> None:
    text = effect_line(create(FRIDAY, FRIDAY + timedelta(hours=1)), outcome)

    assert text == line and "Added" not in text
    assert UNKNOWN_LINE == "Unknown: check Google Calendar · not retried"


def test_a_payload_that_is_no_calendar_effect_has_no_line() -> None:
    notice = notify_owner_payload(OWNER, target="chat", text="hi")
    with pytest.raises(PaError) as caught:
        effect_line(notice, DispatchOutcome.CONFIRMED)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_not_done_lines_carry_a_typed_reason_only() -> None:
    assert not_done("needs confirmation") == "Not done: needs confirmation"
    assert refusal_line(ErrorCategory.RATE_LIMITED) == "Not done: rate_limited"
