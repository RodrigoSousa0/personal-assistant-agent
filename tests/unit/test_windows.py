"""D3.2/D4.1 acceptance 10: the pure window policy, with no database and no clock but the one
passed in. Window times come from `observed_at`, never from source timestamps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    ConversationWindow,
    EventKind,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    WindowCloseReason,
    WindowLimits,
    WindowState,
)
from pa.core.results import ErrorCategory, PaError
from pa.ingest.windows import admit, close_deadline, due_to_close, window_id_for

OWNER = OwnerId("owner_fixture")
CONN = ConnectionId("conn_fixture_chat")
T0 = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)
LIMITS = WindowLimits()


def event(
    n: int,
    at: datetime,
    *,
    chat: str = "chat_family_demo",
    text: str = "synthetic",
    sent_at: datetime | None = None,
) -> tuple[SourceEvent, int]:
    ev = SourceEvent(
        event_id=EventId(f"evt_{n}"),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        provider_id=f"msg_{n}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id=chat,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=sent_at or at,
            zone="Europe/Brussels",
        ),
        observed_at=at,
        content_hash=content_hash(text),
    )
    return ev, len(text.encode("utf-8"))


def feed(
    window: ConversationWindow | None, n: int, at: datetime, **kwargs: object
) -> tuple[ConversationWindow, ConversationWindow | None]:
    ev, size = event(n, at, **kwargs)  # pyright: ignore[reportArgumentType] - kwargs forwards typed event fields
    return admit(window, ev, size, LIMITS)


# --- The ordinary conversation -----------------------------------------------------------------


def test_the_first_event_opens_a_window_at_its_observation_time() -> None:
    window, closed = feed(None, 1, T0, text="hello")
    assert closed is None
    assert window.state is WindowState.OPEN
    assert window.event_ids == ("evt_1",)
    assert window.opened_at == window.last_event_at == T0
    assert window.total_bytes == 5
    assert (window.owner_id, window.connection_id, window.resource_id) == (
        OWNER,
        CONN,
        "chat_family_demo",
    )


def test_two_messages_three_minutes_apart_then_sixty_quiet_seconds_close_as_quiet() -> None:
    first, _ = feed(None, 1, T0)
    second, closed = feed(first, 2, T0 + timedelta(minutes=3))
    assert closed is None
    assert second.event_ids == ("evt_1", "evt_2")  # arrival order
    assert second.window_id == first.window_id
    assert second.last_event_at == T0 + timedelta(minutes=3)

    assert due_to_close(second, second.last_event_at + timedelta(seconds=59), LIMITS) is None
    at_sixty = second.last_event_at + timedelta(seconds=60)
    assert due_to_close(second, at_sixty, LIMITS) is WindowCloseReason.QUIET


def test_the_window_id_is_derived_from_its_first_event_so_reruns_agree() -> None:
    a, _ = feed(None, 1, T0)
    b, _ = feed(None, 1, T0)
    other, _ = feed(None, 2, T0)
    assert a.window_id == b.window_id == window_id_for(OWNER, CONN, "chat_family_demo", "evt_1")
    assert a.window_id != other.window_id


def test_window_times_use_observation_not_the_source_timestamp() -> None:
    sent_long_ago = T0 - timedelta(days=3)
    window, _ = feed(None, 1, T0, sent_at=sent_long_ago)
    assert window.opened_at == T0


def test_an_observation_earlier_than_the_last_does_not_move_the_window_backwards() -> None:
    first, _ = feed(None, 1, T0)
    second, _ = feed(first, 2, T0 - timedelta(seconds=5))  # wall clock jumped back
    assert second.last_event_at == T0
    assert second.opened_at == T0


# --- Size limits close the window at once ------------------------------------------------------


def test_the_twentieth_message_closes_the_window_and_the_twenty_first_opens_another() -> None:
    window: ConversationWindow | None = None
    closed_windows: list[ConversationWindow] = []
    for n in range(1, 22):
        window, closed = feed(window, n, T0 + timedelta(seconds=n))
        if closed is not None:
            closed_windows.append(closed)
            window = None  # the caller only passes an open window
    assert len(closed_windows) == 1
    first = closed_windows[0]
    assert first.close_reason is WindowCloseReason.MAX_MESSAGES
    assert first.state is WindowState.CLOSED
    assert len(first.event_ids) == 20
    assert first.event_ids[-1] == "evt_20"
    assert window is not None
    assert window.state is WindowState.OPEN
    assert window.event_ids == ("evt_21",)
    assert window.window_id != first.window_id


def test_a_seventeen_kibibyte_message_closes_its_window_as_max_bytes() -> None:
    window, closed = feed(None, 1, T0, text="x" * (17 * 1024))
    assert closed is not None
    assert closed == window  # the returned window is the closed one
    assert window.state is WindowState.CLOSED
    assert window.close_reason is WindowCloseReason.MAX_BYTES
    assert window.closed_at == T0


def test_bytes_count_utf8_bytes_and_the_limit_is_inclusive() -> None:
    limits = WindowLimits(max_bytes=10)
    ev, _ = event(1, T0, text="ã" * 5)  # 5 characters, 10 bytes
    window, closed = admit(None, ev, 10, limits)
    assert closed is not None
    assert window.close_reason is WindowCloseReason.MAX_BYTES
    ev2, _ = event(2, T0)
    window2, closed2 = admit(None, ev2, 9, limits)
    assert closed2 is None
    assert window2.state is WindowState.OPEN


def test_many_small_messages_add_up_to_max_bytes() -> None:
    limits = WindowLimits(max_bytes=100)
    window: ConversationWindow | None = None
    closed: ConversationWindow | None = None
    for n in range(1, 4):
        ev, _ = event(n, T0 + timedelta(seconds=n))
        window, closed = admit(window, ev, 40, limits)
        if n < 3:
            assert closed is None
    assert closed is not None
    assert window is not None
    assert window.total_bytes == 120
    assert window.close_reason is WindowCloseReason.MAX_BYTES


def test_messages_and_bytes_limits_are_configurable() -> None:
    limits = WindowLimits(max_messages=2)
    first, _ = admit(None, event(1, T0)[0], 3, limits)
    second, closed = admit(first, event(2, T0)[0], 3, limits)
    assert closed is not None
    assert second.close_reason is WindowCloseReason.MAX_MESSAGES


# --- Time limits --------------------------------------------------------------------------------


def test_a_slow_trickle_closes_at_five_minutes_as_max_age_not_quiet() -> None:
    window: ConversationWindow | None = None
    for n in range(10):  # one message every 30 s: 0, 30, ... 270 s
        window, closed = feed(window, n, T0 + timedelta(seconds=30 * n))
        assert closed is None
        assert due_to_close(window, T0 + timedelta(seconds=30 * n), LIMITS) is None
    assert window is not None
    assert due_to_close(window, T0 + timedelta(seconds=299), LIMITS) is None
    assert due_to_close(window, T0 + timedelta(seconds=300), LIMITS) is WindowCloseReason.MAX_AGE


def test_when_both_time_limits_have_passed_the_earlier_deadline_names_the_reason() -> None:
    window, _ = feed(None, 1, T0)
    much_later = T0 + timedelta(hours=1)
    assert due_to_close(window, much_later, LIMITS) is WindowCloseReason.QUIET
    assert close_deadline(window, LIMITS) == (WindowCloseReason.QUIET, T0 + timedelta(seconds=60))

    busy, _ = feed(window, 2, T0 + timedelta(seconds=50))
    busy, _ = feed(busy, 3, T0 + timedelta(seconds=100))
    busy, _ = feed(busy, 4, T0 + timedelta(seconds=150))
    busy, _ = feed(busy, 5, T0 + timedelta(seconds=200))
    busy, _ = feed(busy, 6, T0 + timedelta(seconds=250))
    busy, _ = feed(busy, 7, T0 + timedelta(seconds=290))
    # quiet would be at 350 s, max age at 300 s: age comes first
    assert close_deadline(busy, LIMITS) == (WindowCloseReason.MAX_AGE, T0 + timedelta(seconds=300))
    assert due_to_close(busy, T0 + timedelta(hours=1), LIMITS) is WindowCloseReason.MAX_AGE


def test_a_closed_window_is_never_due() -> None:
    window, closed = feed(None, 1, T0, text="x" * (17 * 1024))
    assert closed is not None
    assert due_to_close(window, T0 + timedelta(days=1), LIMITS) is None


def test_the_quiet_and_age_limits_come_from_the_limits_object() -> None:
    limits = WindowLimits(quiet_ms=5_000, max_age_ms=10_000)
    window, _ = admit(None, event(1, T0)[0], 3, limits)
    assert due_to_close(window, T0 + timedelta(seconds=5), limits) is WindowCloseReason.QUIET
    assert due_to_close(window, T0 + timedelta(seconds=4), limits) is None


# --- Misuse is an error, not a silent change ---------------------------------------------------


def test_admitting_into_a_closed_window_is_invalid_input() -> None:
    window, closed = feed(None, 1, T0, text="x" * (17 * 1024))
    assert closed is not None
    with pytest.raises(PaError) as caught:
        feed(window, 2, T0)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("change", ["chat", "owner", "connection"])
def test_an_event_from_another_chat_owner_or_connection_is_refused(change: str) -> None:
    window, _ = feed(None, 1, T0)
    ev, size = event(2, T0, chat="chat_other" if change == "chat" else "chat_family_demo")
    if change == "owner":
        ev = ev.model_copy(update={"owner_id": OwnerId("owner_other")})
    if change == "connection":
        ev = ev.model_copy(update={"connection_id": ConnectionId("conn_other")})
    with pytest.raises(PaError) as caught:
        admit(window, ev, size, LIMITS)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_admitting_the_same_event_again_changes_nothing() -> None:
    window, _ = feed(None, 1, T0, text="hello")
    ev, size = event(1, T0, text="hello")
    again, closed = admit(window, ev, size, LIMITS)
    assert closed is None
    assert again == window


def test_a_negative_size_is_refused() -> None:
    with pytest.raises(PaError) as caught:
        admit(None, event(1, T0)[0], -1, LIMITS)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
