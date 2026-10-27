"""The fake adapters behave like providers: they log real effects, echo sent messages, enforce
ETag preconditions and fail in the three shapes the gateway must survive."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pa.actions.adapters import (
    FakeCalendar,
    FakeOwnerChannel,
    KnownNotSent,
    ReadbackAdapter,
    effect_content_hash,
)
from pa.actions.policy import POLICY_REVISION
from pa.channel.notifications import notify_owner_payload
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.models import ActionPayload, CapabilityId

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)
START = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
END = datetime(2026, 12, 24, 20, 0, tzinfo=UTC)
NEW_START = "2026-12-26T18:00:00.000000Z"
NEW_END = "2026-12-26T20:00:00.000000Z"


def notice(text: str = "Synthetic notice", target: str = "chat_control") -> ActionPayload:
    return notify_owner_payload(OWNER, target=target, text=text)


def move(etag: str = "etag-1") -> ActionPayload:
    return ActionPayload(
        owner_id=OWNER,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=1,
        payload_schema_version=1,
        target="cal_primary",
        arguments={
            "calendar_id": "cal_primary",
            "event_id": "evt_dinner",
            "etag": etag,
            "start": NEW_START,
            "end": NEW_END,
        },
        policy_revision=POLICY_REVISION,
    )


def channel() -> FakeOwnerChannel:
    return FakeOwnerChannel(
        "conn_control", "chat_control", VirtualClock(NOW), owner_handle="+00 000 000 002"
    )


def calendar() -> FakeCalendar:
    fake = FakeCalendar(VirtualClock(NOW), "conn_unit_calendar")
    fake.add_event("evt_dinner", START, END)
    return fake


def test_a_sent_notice_is_logged_with_a_provider_id_and_found_by_correlation() -> None:
    fake = channel()
    ack = fake.execute(notice(), "act_1")
    assert ack.provider_reference == "fake_msg_1"
    assert (ack.connection_id, ack.chat_id) == ("conn_control", "chat_control")
    assert [r.text for r in fake.log] == ["Synthetic notice"]
    assert fake.lookup("act_1") == (ack,)
    assert fake.lookup("act_other") == ()


def test_the_echo_of_a_sent_notice_is_from_me_on_the_same_chat_and_id() -> None:
    fake = channel()
    fake.execute(notice(), "act_1")
    (echo,) = fake.inbound_echoes()
    assert (echo.connection_id, echo.chat_id, echo.provider_message_id) == (
        "conn_control",
        "chat_control",
        "fake_msg_1",
    )
    assert echo.from_me is True
    assert echo.sender_handle == "+00 000 000 002"
    assert echo.text == "Synthetic notice"


def test_a_notice_for_another_destination_is_refused_before_anything_is_logged() -> None:
    fake = channel()
    with pytest.raises(KnownNotSent):
        fake.execute(notice(target="chat_somebody_else"), "act_1")
    assert fake.log == []


def test_refuse_next_is_known_not_sent_and_single_shot() -> None:
    fake = channel()
    fake.refuse_next()
    with pytest.raises(KnownNotSent) as caught:
        fake.execute(notice(), "act_1")
    assert caught.value.stale is False
    assert fake.log == []
    fake.execute(notice(), "act_1")  # the next call is normal again
    assert len(fake.log) == 1


def test_crash_after_accept_logs_the_message_then_raises() -> None:
    fake = channel()
    fake.crash_after_accept_next()
    with pytest.raises(RuntimeError):
        fake.execute(notice(), "act_1")
    assert len(fake.log) == 1
    assert len(fake.lookup("act_1")) == 1


def test_timeout_leaves_no_trace() -> None:
    fake = channel()
    fake.timeout_next()
    with pytest.raises(TimeoutError):
        fake.execute(notice(), "act_1")
    assert fake.log == []
    assert fake.lookup("act_1") == ()


def test_a_calendar_move_needs_the_current_etag_and_bumps_it() -> None:
    fake = calendar()
    ack = fake.execute(move("etag-1"), "act_1")
    moved = fake.readback("evt_dinner")
    assert moved is not None
    assert moved.start == datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
    assert moved.end == datetime(2026, 12, 26, 20, 0, tzinfo=UTC)
    assert moved.etag != "etag-1"
    assert ack.provider_reference.startswith("evt_dinner:")
    assert fake.moves == 1


def test_a_stale_etag_is_known_not_sent_with_the_stale_marker_and_changes_nothing() -> None:
    fake = calendar()
    fake.change_externally("evt_dinner", START, END)
    with pytest.raises(KnownNotSent) as caught:
        fake.execute(move("etag-1"), "act_1")
    assert caught.value.stale is True
    unchanged = fake.readback("evt_dinner")
    assert unchanged is not None and unchanged.start == START
    assert fake.moves == 0


def test_a_move_for_a_missing_event_is_known_not_sent() -> None:
    fake = FakeCalendar(VirtualClock(NOW), "conn_unit_calendar")
    with pytest.raises(KnownNotSent):
        fake.execute(move(), "act_1")


def test_calendar_crash_after_accept_has_moved_the_event() -> None:
    fake = calendar()
    fake.crash_after_accept_next()
    with pytest.raises(RuntimeError):
        fake.execute(move(), "act_1")
    assert fake.moves == 1
    assert len(fake.lookup("act_1")) == 1


def test_the_calendar_supports_readback_and_the_owner_channel_does_not() -> None:
    assert isinstance(calendar(), ReadbackAdapter)
    assert not isinstance(channel(), ReadbackAdapter)


def test_the_content_hash_ignores_what_a_provider_does_not_see() -> None:
    assert effect_content_hash(move("etag-1")) == effect_content_hash(move("etag-9"))
    base = notice("same text")
    other_template = notify_owner_payload(
        OWNER, target="chat_control", text="same text", template="x"
    )
    assert effect_content_hash(base) == effect_content_hash(other_template)
    assert effect_content_hash(notice("one text")) != effect_content_hash(notice("another text"))
