"""D4.15: `calendar.readback_created` counts a create as done only when reading the event ID back
shows the approved title and times. A conflict, a missing event and an adapter that cannot read
back are all `verifier_failed`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.actions.adapters import (
    AdapterAck,
    CalendarEvent,
    EffectAdapter,
    FakeCalendar,
    FakeOwnerChannel,
)
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.receipts import verify
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, OwnerId
from pa.core.models import ActionPayload, CapabilityId, ReceiptOrigin, ReceiptPhase
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)
END = START + timedelta(hours=1)


def payload() -> ActionPayload:
    return calendar_create_payload(
        OWNER,
        calendar_id="primary",
        intent_key="chat:1",
        title="Dentist",
        start=START,
        end=END,
    )


def fake() -> FakeCalendar:
    return FakeCalendar(VirtualClock(NOW), "conn_cal")


def test_a_verified_create_is_a_domain_completed_receipt_for_the_create_capability() -> None:
    calendar, action = fake(), payload()
    ack = calendar.execute(action, "act_1")
    receipt = verify(action, ack, calendar, action_id=ActionId("act_1"))
    assert receipt.capability is CapabilityId.CALENDAR_CREATE_EVENT
    assert receipt.phase is ReceiptPhase.DOMAIN_COMPLETED
    assert receipt.origin is ReceiptOrigin.ACTION_CAUSED
    assert receipt.verifier == "calendar.readback_created"
    assert receipt.provider_reference == ack.provider_reference


def expect_failure(action: ActionPayload, ack: AdapterAck, adapter: EffectAdapter) -> None:
    with pytest.raises(PaError) as caught:
        verify(action, ack, adapter, action_id=ActionId("act_1"))
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_an_event_that_is_not_there_does_not_verify() -> None:
    calendar, action = fake(), payload()
    ack = calendar.execute(action, "act_1")
    other = fake()  # a calendar that holds nothing
    expect_failure(action, ack, other)


def test_a_different_event_under_that_id_does_not_verify() -> None:
    calendar, action = fake(), payload()
    ack = calendar.execute(action, "act_1")
    calendar.add_event(str(action.arguments["event_key"]), START, END, summary="Another event")
    expect_failure(action, ack, calendar)


def test_an_event_moved_by_somebody_else_does_not_verify() -> None:
    calendar, action = fake(), payload()
    ack = calendar.execute(action, "act_1")
    calendar.change_externally(str(action.arguments["event_key"]), START + timedelta(days=1), END)
    expect_failure(action, ack, calendar)


def test_an_adapter_that_cannot_report_the_title_does_not_verify() -> None:
    calendar, action = fake(), payload()
    ack = calendar.execute(action, "act_1")
    calendar.add_event(str(action.arguments["event_key"]), START, END, summary=None)
    expect_failure(action, ack, calendar)


def test_an_adapter_without_readback_does_not_verify() -> None:
    action = payload()
    channel = FakeOwnerChannel("conn_c", "chat_c", VirtualClock(NOW))
    ack = AdapterAck(provider_reference="ref", content_hash="sha256:" + "0" * 64, observed_at=NOW)
    expect_failure(action, ack, channel)


def test_a_failing_readback_does_not_verify() -> None:
    class Broken(FakeCalendar):
        def readback(self, event_id: str) -> CalendarEvent | None:
            raise OSError("down")

    calendar = Broken(VirtualClock(NOW), "conn_cal")
    action = payload()
    ack = AdapterAck(provider_reference="ref", content_hash="sha256:" + "0" * 64, observed_at=NOW)
    expect_failure(action, ack, calendar)
