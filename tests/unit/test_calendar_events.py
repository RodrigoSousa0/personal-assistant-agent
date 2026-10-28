"""D4.15: the `calendar_create_event` payload is built and re-read by code only. The event ID is
derived (never supplied), the title is one clean line, and untrusted dates are range-checked
before any arithmetic."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from pa.actions.calendar_events import (
    MAX_TITLE_CHARS,
    calendar_create_payload,
    check_window,
    clean_title,
    event_key_for,
    is_event_key,
    parse_create,
)
from pa.core.ids import OwnerId
from pa.core.models import CapabilityId
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_a")
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)  # Friday 15:00 in Brussels (CET)
END = START + timedelta(hours=1)


def test_the_payload_carries_exactly_the_declared_arguments_with_a_derived_event_key() -> None:
    payload = calendar_create_payload(
        OWNER, calendar_id="primary", intent_key="chat:42", title="Dentist", start=START, end=END
    )
    assert payload.capability is CapabilityId.CALENDAR_CREATE_EVENT
    assert payload.target == "primary"
    assert set(payload.arguments) == {"calendar_id", "event_key", "title", "start", "end"}
    assert payload.arguments["start"] == "2026-10-30T14:00:00.000000Z"
    assert payload.arguments["end"] == "2026-10-30T15:00:00.000000Z"
    request = parse_create(payload)
    assert (request.title, request.start, request.end) == ("Dentist", START, END)


def test_the_event_key_is_a_valid_google_id_and_stable_per_intent() -> None:
    key = event_key_for("owner_a", "primary", "chat:42")
    # Google: base32hex lowercase, 5 to 1024 characters.
    assert re.fullmatch(r"[a-v0-9]{5,1024}", key)
    assert is_event_key(key)
    assert key == event_key_for("owner_a", "primary", "chat:42")
    assert key != event_key_for("owner_a", "primary", "chat:43")
    assert key != event_key_for("owner_b", "primary", "chat:42")
    assert key != event_key_for("owner_a", "other", "chat:42")


@pytest.mark.parametrize("bad", ["", "abc", "ABCDE", "has space", "wxyz1", "a" * 1025, None, 5])
def test_a_string_that_is_not_base32hex_is_not_an_event_key(bad: object) -> None:
    assert not is_event_key(bad)


def test_the_same_request_always_yields_the_same_payload() -> None:
    def make() -> object:
        return calendar_create_payload(
            OWNER,
            calendar_id="primary",
            intent_key="chat:42",
            title="Dentist",
            start=START,
            end=END,
        )

    assert make() == make()


def test_a_title_is_one_clean_clipped_line() -> None:
    assert clean_title("  Dentist \n\t at‮ the   clinic\x00 ") == "Dentist at the clinic"
    assert clean_title("a​b") == "a b"  # zero-width space becomes a space
    long = clean_title("x" * 500)
    assert len(long) == MAX_TITLE_CHARS and long.endswith("…")
    assert clean_title(long) == long  # clipping is idempotent


@pytest.mark.parametrize("empty", ["", "   ", "\n\t", "​‮"])
def test_a_title_with_nothing_printable_is_invalid_input(empty: str) -> None:
    with pytest.raises(PaError) as caught:
        clean_title(empty)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_payload_title_is_cleaned_when_it_is_built() -> None:
    payload = calendar_create_payload(
        OWNER, calendar_id="primary", intent_key="k", title="A\nB", start=START, end=END
    )
    assert payload.arguments["title"] == "A B"


@pytest.mark.parametrize(
    ("minutes", "ok"),
    [(0, False), (-30, False), (4, False), (5, True), (60, True), (720, True), (721, False)],
)
def test_the_duration_is_from_five_minutes_to_twelve_hours(minutes: int, ok: bool) -> None:
    end = START + timedelta(minutes=minutes)
    if ok:
        check_window(START, end)
    else:
        with pytest.raises(PaError) as caught:
            check_window(START, end)
        assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize(
    "far",
    [
        datetime(1, 1, 1, tzinfo=UTC),
        datetime(1969, 12, 31, 23, 59, tzinfo=UTC),
        datetime(2201, 1, 1, tzinfo=UTC),
        datetime(9999, 12, 31, 23, 59, tzinfo=UTC),
    ],
)
def test_a_date_outside_the_sane_band_is_refused_before_any_arithmetic(far: datetime) -> None:
    with pytest.raises(PaError) as caught:
        check_window(far, far + timedelta(hours=1) if far.year < 9999 else far)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        check_window(START, far)


def test_a_naive_time_is_refused() -> None:
    with pytest.raises(PaError) as caught:
        check_window(START.replace(tzinfo=None), END)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_times_are_truncated_to_the_minute_so_the_owner_sees_what_google_stores() -> None:
    payload = calendar_create_payload(
        OWNER,
        calendar_id="primary",
        intent_key="k",
        title="Dentist",
        start=START + timedelta(seconds=30, microseconds=5),
        end=END + timedelta(seconds=59),
    )
    request = parse_create(payload)
    assert (request.start, request.end) == (START, END)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("event_key", "NOT-A-KEY"),
        ("event_key", "abc"),
        ("title", "two\nlines"),
        ("title", "x" * 400),
        ("start", "2026-10-30T14:00:00+00:00"),  # not the canonical spelling
        ("start", "2026-10-30T14:00:00.500000Z"),  # sub-minute
        ("start", "2026-10-30T14:00:00"),  # naive
        ("end", "2026-10-30T13:00:00.000000Z"),  # before the start
        ("end", "2026-10-30T14:02:00.000000Z"),  # too short
        ("calendar_id", "somebody_elses"),  # no longer the target
    ],
)
def test_a_payload_code_would_not_have_built_is_refused(name: str, value: str) -> None:
    good = calendar_create_payload(
        OWNER, calendar_id="primary", intent_key="k", title="Dentist", start=START, end=END
    )
    forged = good.model_copy(update={"arguments": {**good.arguments, name: value}})
    with pytest.raises(PaError) as caught:
        parse_create(forged)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_parse_refuses_another_capability() -> None:
    from pa.channel.notifications import notify_owner_payload

    with pytest.raises(PaError):
        parse_create(notify_owner_payload(OWNER, target="chat", text="hello"))
