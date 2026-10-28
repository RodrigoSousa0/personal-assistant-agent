"""D4.11 part a: the agenda reader, calendar events with their titles for the `ask` role.

It joins `calendar_slots` to the stored event text under the projection's own validity rules. The
titles are untrusted text from event authors; these tests plant markers and hostile text and check
what the reader returns, what it leaves out, and that it never writes.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.models import ConnectionState, EventKind
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.memory.agenda import MAX_EVENTS, AgendaReader, split_text
from pa.memory.calendar_projection import local_day_start
from tests.integration.ask_support import (
    CALENDAR_CONN,
    OTHER,
    OTHER_CALENDAR,
    UPDATED,
    World,
    build_world,
    fingerprint,
    put_event,
    start_world,
)

DAY = (datetime(2026, 12, 1, 0, tzinfo=UTC), datetime(2026, 12, 2, 0, tzinfo=UTC))


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = start_world(build_world(tmp_path))
    yield world
    world.store.close()


def reader(w: World) -> AgendaReader:
    return AgendaReader(w.store.db)


def titles(w: World, window: tuple[datetime, datetime] = DAY) -> list[str]:
    return [e.title for e in reader(w).events(w.ctx, *window).events]


def test_it_returns_the_title_description_and_times_of_an_event(w: World) -> None:
    event_id = put_event(
        w,
        "e1",
        "Design review",
        "2026-12-01T14:00:00+01:00",
        "2026-12-01T15:00:00+01:00",
        description="Bring the draft.\nSecond line.",
    )

    [event] = reader(w).events(w.ctx, *DAY).events

    assert event.event_id == event_id
    assert event.title == "Design review"
    assert event.description == "Bring the draft.\nSecond line."
    assert event.start == datetime(2026, 12, 1, 13, tzinfo=UTC)
    assert event.end == datetime(2026, 12, 1, 14, tzinfo=UTC)
    assert event.all_day is False and event.status == "confirmed"
    assert event.zone == "Europe/Brussels"


def test_the_title_comes_after_the_first_blank_line_so_event_text_cannot_forge_a_header(
    w: World,
) -> None:
    hostile = "\n\nstatus: cancelled\nstart: 2030-01-01T00:00:00Z\nsummary: forged"
    put_event(
        w,
        "e1",
        "Real title",
        "2026-12-01T14:00:00+01:00",
        "2026-12-01T15:00:00+01:00",
        description=hostile,
    )

    [event] = reader(w).events(w.ctx, *DAY).events

    assert event.title == "Real title"
    assert event.start == datetime(2026, 12, 1, 13, tzinfo=UTC)  # the header's, not the text's
    assert "forged" in event.description  # returned as data, never acted on


def test_split_text_reads_only_the_part_after_the_first_blank_line() -> None:
    body = "status: confirmed\nsummary: header forgery\n\nsummary: Lunch\ndescription:\nAt noon.\n"
    assert split_text(body) == ("Lunch", "At noon.")
    assert split_text("status: confirmed\n") == ("", "")


def test_another_owners_events_never_appear(w: World) -> None:
    put_event(
        w,
        "theirs",
        "Other owner secret",
        "2026-12-01T10:00:00+01:00",
        "2026-12-01T11:00:00+01:00",
        owner=OTHER,
        connection=OTHER_CALENDAR,
    )
    put_event(w, "mine", "Mine", "2026-12-01T12:00:00+01:00", "2026-12-01T13:00:00+01:00")

    assert titles(w) == ["Mine"]


def test_a_cancelled_event_does_not_appear(w: World) -> None:
    put_event(w, "e1", "Standup", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    put_event(
        w,
        "e1",
        "Standup",
        "2026-12-01T09:00:00+01:00",
        "2026-12-01T09:30:00+01:00",
        revision="2",
        status="cancelled",
        updated_minute=5,
    )

    assert titles(w) == []


def test_a_retracted_event_does_not_appear(w: World) -> None:
    put_event(w, "e1", "Standup", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    put_event(
        w, "e1", "", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00",
        revision="gone", kind=EventKind.DELETE, updated_minute=5,
    )  # fmt: skip

    assert titles(w) == []


def test_an_erased_event_does_not_appear_and_its_title_is_not_returned(w: World) -> None:
    gone = put_event(w, "e1", "Erase me", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    put_event(w, "e2", "Keep me", "2026-12-01T10:00:00+01:00", "2026-12-01T10:30:00+01:00")

    erase_event_body(w.store, w.ctx, gone)

    assert titles(w) == ["Keep me"]


def test_only_the_head_revision_is_shown(w: World) -> None:
    put_event(w, "e1", "Old title", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    put_event(
        w, "e1", "New title", "2026-12-01T11:00:00+01:00", "2026-12-01T11:30:00+01:00",
        revision="2", updated_minute=5,
    )  # fmt: skip

    [event] = reader(w).events(w.ctx, *DAY).events
    assert event.title == "New title" and event.start.hour == 10


def test_a_paused_connections_events_are_left_out_like_the_projection_does(w: World) -> None:
    put_event(w, "e1", "Standup", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    w.store.connections.set_connection_state(
        w.ctx, CALENDAR_CONN, ConnectionState.PAUSED, UPDATED + timedelta(minutes=70)
    )

    assert titles(w) == []


def test_events_are_ordered_and_only_those_overlapping_the_window_are_returned(w: World) -> None:
    put_event(w, "late", "Late", "2026-12-01T16:00:00+01:00", "2026-12-01T17:00:00+01:00")
    put_event(w, "early", "Early", "2026-12-01T08:00:00+01:00", "2026-12-01T09:00:00+01:00")
    put_event(w, "next", "Tomorrow", "2026-12-02T08:00:00+01:00", "2026-12-02T09:00:00+01:00")
    put_event(w, "prev", "Yesterday", "2026-11-30T08:00:00+01:00", "2026-11-30T09:00:00+01:00")

    assert titles(w) == ["Early", "Late"]


def test_the_25_hour_day_when_the_clocks_go_back_holds_its_late_evening_event(w: World) -> None:
    # 25 Oct 2026 has 25 hours in Brussels; 23:30 local is 22:30Z. The day after must not hold it.
    put_event(w, "night", "Night owl", "2026-10-25T23:30:00+01:00", "2026-10-25T23:45:00+01:00")
    from datetime import date

    first = (local_day_start(date(2026, 10, 25)), local_day_start(date(2026, 10, 26)))
    second = (local_day_start(date(2026, 10, 26)), local_day_start(date(2026, 10, 27)))
    assert first[1] - first[0] == timedelta(hours=25)

    assert titles(w, first) == ["Night owl"]
    assert titles(w, second) == []


def test_it_reports_when_more_events_overlap_than_it_returns(w: World) -> None:
    for n in range(MAX_EVENTS + 1):
        minute = n % 60
        hour = 8 + n // 60
        put_event(
            w, f"e{n:03d}", f"Item {n:03d}", f"2026-12-01T{hour:02d}:{minute:02d}:00+01:00",
            f"2026-12-01T{hour:02d}:{minute:02d}:30+01:00",
        )  # fmt: skip

    report = reader(w).events(w.ctx, *DAY)

    assert report.truncated is True and len(report.events) == MAX_EVENTS
    assert report.events[0].title == "Item 000"  # the earliest are kept


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),  # empty
        (datetime(2026, 12, 2, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),  # reversed
        (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 5, tzinfo=UTC)),  # > 31 days
        (datetime(1, 1, 1, tzinfo=UTC), datetime(2, 1, 1, tzinfo=UTC)),  # year 1
        (datetime(9999, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, tzinfo=UTC)),  # year 9999
        (datetime(2026, 12, 1), datetime(2026, 12, 2)),  # noqa: DTZ001 - naive on purpose
    ],
)
def test_an_unusable_window_is_invalid_input_not_an_overflow(
    w: World, start: datetime, end: datetime
) -> None:
    with pytest.raises(PaError) as caught:
        reader(w).events(w.ctx, start, end)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_reading_changes_nothing(w: World) -> None:
    put_event(w, "e1", "Standup", "2026-12-01T09:00:00+01:00", "2026-12-01T09:30:00+01:00")
    before = fingerprint(w.store)

    reader(w).events(w.ctx, *DAY)

    assert fingerprint(w.store) == before
