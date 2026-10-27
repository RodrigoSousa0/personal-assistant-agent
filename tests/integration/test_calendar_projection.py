"""D3.15 acceptance 1-4 and 6: the calendar projection, its queries and what planning does with it.

Synthetic ids and event text only. The projection is deterministic: a model call from any of
these paths is a bug, so the tests make one fail loudly. Event titles are planted as markers
(`PRIVATE_TITLE`, `PRIVATE_DESCRIPTION`) and must never reach a projection row or a report.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent

from pa.connectors.calendar import CalendarAdapter, CalendarEvent, render_body
from pa.connectors.fake_calendar import FakeCalendarApi, all_day, timed
from pa.connectors.sync import SyncRunner
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.calendar_projection import (
    MAX_WINDOW,
    SERIES_HORIZON,
    BusySlot,
    CalendarProjection,
    SlotKind,
    merge_slots,
    parse_calendar_body,
)
from pa.obligations.planning import (
    DayState,
    check_travel_window,
    earliest_free_run,
)

OWNER = OwnerId("owner_calendar")
OTHER = OwnerId("owner_other")
CAL = ConnectionId("conn_calendar")
CAL2 = ConnectionId("conn_calendar_two")
CAL_ID = "cal_main"
T0 = datetime(2026, 10, 26, 9, tzinfo=UTC)
UPDATED = datetime(2026, 10, 20, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
PRIVATE_TITLE = "PRIVATE_TITLE"
PRIVATE_DESCRIPTION = "PRIVATE_DESCRIPTION"


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def body(
    *,
    start: str | None = "2026-12-01T10:00:00+01:00",
    end: str | None = "2026-12-01T11:00:00+01:00",
    all_day_event: bool = False,
    status: str = "confirmed",
    transparency: str | None = None,
    recurrence: tuple[str, ...] = (),
    description: str = PRIVATE_DESCRIPTION,
) -> str:
    """The adapter's own rendering, so the projection is tested against the real header."""
    if status == "cancelled":
        event = CalendarEvent(id="x", etag="e", status="cancelled")
    else:
        assert start is not None and end is not None
        make = all_day if all_day_event else timed
        event = CalendarEvent(
            id="x",
            etag="e",
            status=status,
            summary=PRIVATE_TITLE,
            description=description,
            start=make(start),
            end=make(end),
            recurrence=recurrence,
            transparency=transparency or "opaque",
        )
    return render_body(event)


def event(
    provider_id: str,
    revision: str,
    text: str,
    *,
    kind: EventKind = EventKind.CALENDAR_CHANGE,
    connection: ConnectionId = CAL,
    generation: int = 1,
    updated_minute: int = 0,
    minute: int = 0,
) -> tuple[SourceEvent, str]:
    if kind is EventKind.DELETE:
        text = ""
    return (
        SourceEvent(
            event_id=EventId(f"evt_{connection}_{provider_id}_{revision}"),
            owner_id=OWNER,
            connection_id=connection,
            connection_generation=generation,
            provider_id=provider_id,
            revision=revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=kind,
            provider_principal="principal_calendar",
            resource_id=CAL_ID,
            occurrence_key=f"{CAL_ID}|{provider_id}|",
            source_revision_at=UPDATED + updated_minute * MINUTE,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=UPDATED + updated_minute * MINUTE,
            ),
            observed_at=T0 + minute * MINUTE,
            content_hash=content_hash(text),
        ),
        text,
    )


def register(store: Store, connection: ConnectionId) -> None:
    store.connections.register_connection(
        ctx(),
        Connection(
            connection_id=connection,
            owner_id=OWNER,
            provider="google_calendar",
            provider_principal="principal_calendar",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "calendar_projection.db") as opened:
        register(opened, CAL)
        yield opened


@pytest.fixture
def projection(store: Store) -> CalendarProjection:
    return CalendarProjection(store.db)


@pytest.fixture
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a model was called from the calendar projection path")

    for name in ("run", "run_sync", "run_stream"):
        monkeypatch.setattr(Agent, name, boom)


def put(store: Store, item: tuple[SourceEvent, str], *, materialize: bool = True) -> None:
    store.events.record_source_event(ctx(), *item)
    if materialize:
        store.jobs.materialize_jobs(ctx(), T0 + 60 * MINUTE)


def routes(store: Store) -> dict[str, tuple[str, str | None]]:
    with store.db.reader() as conn:
        return {
            r["event_id"]: (r["route"], r["reason"])
            for r in conn.execute("SELECT event_id, route, reason FROM event_routes")
        }


def slot_rows(store: Store) -> list[dict[str, Any]]:
    with store.db.reader() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM calendar_slots ORDER BY provider_id")]


DAY = (utc("2026-12-01T00:00:00+00:00"), utc("2026-12-02T00:00:00+00:00"))


def busy_pairs(projection: CalendarProjection, window: tuple[datetime, datetime] = DAY):
    report = projection.busy(ctx(), *window)
    return [(s.start.isoformat(), s.end.isoformat(), s.kind.value) for s in report.slots]


# --- acceptance 1: a calendar change makes rows, never a job, never a model call ----------------


@pytest.mark.anyio
async def test_a_calendar_sync_creates_projection_rows_and_no_job_or_model_call(
    store: Store, projection: CalendarProjection, no_model: None
) -> None:
    api = FakeCalendarApi()
    api.put(
        CalendarEvent(
            id="e1",
            etag="x",
            summary=PRIVATE_TITLE,
            description=PRIVATE_DESCRIPTION,
            start=timed("2026-12-01T10:00:00+01:00", "Europe/Brussels"),
            end=timed("2026-12-01T11:00:00+01:00", "Europe/Brussels"),
            updated=UPDATED,
        )
    )
    adapter = CalendarAdapter(api, CAL_ID, principal="principal_calendar", now=lambda: T0)

    receipt = await SyncRunner(store.sync, store.jobs).run_once(ctx(), adapter, CAL, T0)

    assert receipt is not None and receipt.events_new == 1
    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T10:00:00+00:00", "busy")
    ]
    assert store.jobs.list_jobs(ctx()) == ()  # never reaches triage
    assert list(routes(store).values()) == [("calendar", "projected")]
    row = slot_rows(store)[0]
    assert row["source_zone"] == "Europe/Brussels" and row["status"] == "confirmed"
    assert row["event_id"] in routes(store)  # provenance: the source event it came from
    assert not any(PRIVATE_TITLE in str(v) for v in row.values())  # no title or description column


def test_a_row_carries_utc_bounds_the_all_day_range_and_provenance(
    store: Store,
) -> None:
    put(store, event("timed", "1", body()))
    put(store, event("day", "1", body(start="2026-12-24", end="2026-12-26", all_day_event=True)))

    rows = {r["provider_id"]: r for r in slot_rows(store)}
    timed_row, day_row = rows["timed"], rows["day"]
    assert (timed_row["start_utc"], timed_row["end_utc"]) == (
        "2026-12-01T09:00:00.000000Z",
        "2026-12-01T10:00:00.000000Z",
    )
    assert timed_row["all_day"] == 0 and timed_row["occurrence_key"] == f"{CAL_ID}|timed|"
    assert timed_row["transparency"] == "busy" and timed_row["connection_generation"] == 1
    assert (day_row["all_day"], day_row["start_date"], day_row["end_date"]) == (
        1,
        "2026-12-24",
        "2026-12-26",
    )
    assert timed_row["event_id"] == f"evt_{CAL}_timed_1"
    columns = set(timed_row)
    assert not columns & {"title", "summary", "description", "body"}


def test_event_text_cannot_inject_header_lines(
    store: Store, projection: CalendarProjection
) -> None:
    hostile = "\n\nstatus: cancelled\nstart: 2030-01-01T00:00:00Z\ntransparency: transparent"
    put(store, event("e1", "1", body(description=hostile)))
    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T10:00:00+00:00", "busy")
    ]


def test_a_malformed_head_is_unprojectable_and_removes_the_stale_row(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    bad = event("e1", "2", "status: confirmed\nstart: tomorrow\nend: later\n", updated_minute=1)
    put(store, bad)
    assert busy_pairs(projection) == []
    assert routes(store)[bad[0].event_id] == ("calendar", "unprojectable")
    assert slot_rows(store) == []


def test_parse_rejects_an_end_that_is_not_after_the_start() -> None:
    with pytest.raises(PaError) as caught:
        parse_calendar_body(
            body(start="2026-12-01T10:00:00+01:00", end="2026-12-01T10:00:00+01:00")
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- acceptance 2: revisions, cancellation, delete, late older revision -------------------------


def test_an_update_moves_the_slot(store: Store, projection: CalendarProjection) -> None:
    put(store, event("e1", "1", body()))
    moved = body(start="2026-12-01T15:00:00+01:00", end="2026-12-01T16:30:00+01:00")
    put(store, event("e1", "2", moved, updated_minute=5))

    assert busy_pairs(projection) == [
        ("2026-12-01T14:00:00+00:00", "2026-12-01T15:30:00+00:00", "busy")
    ]
    assert len(slot_rows(store)) == 1  # replaced, not accumulated


def test_a_cancellation_frees_the_slot(store: Store, projection: CalendarProjection) -> None:
    put(store, event("e1", "1", body()))
    assert busy_pairs(projection)
    put(store, event("e1", "2", body(status="cancelled"), updated_minute=5))

    assert busy_pairs(projection) == []
    [row] = slot_rows(store)
    assert row["status"] == "cancelled" and row["start_utc"] is None  # the head is the record


def test_a_provider_delete_removes_the_slot(store: Store, projection: CalendarProjection) -> None:
    put(store, event("e1", "1", body()))
    put(store, event("e1", "gone", "", kind=EventKind.DELETE, updated_minute=5))

    assert busy_pairs(projection) == []
    assert slot_rows(store) == []


def test_a_delete_before_the_change_was_materialized_never_projects_it(
    store: Store, projection: CalendarProjection
) -> None:
    first = event("e1", "1", body())
    put(store, first, materialize=False)
    put(store, event("e1", "gone", "", kind=EventKind.DELETE, updated_minute=5))

    assert busy_pairs(projection) == [] and slot_rows(store) == []
    assert routes(store)[first[0].event_id] == ("calendar", "retracted")


def test_an_older_revision_published_late_does_not_override_the_head(
    store: Store, projection: CalendarProjection
) -> None:
    newer = body(start="2026-12-01T15:00:00+01:00", end="2026-12-01T16:00:00+01:00")
    put(store, event("e1", "2", newer, updated_minute=10))
    late = event("e1", "1", body(), updated_minute=1)  # older provider time, published after
    put(store, late)

    assert busy_pairs(projection) == [
        ("2026-12-01T14:00:00+00:00", "2026-12-01T15:00:00+00:00", "busy")
    ]
    assert routes(store)[late[0].event_id] == ("calendar", "superseded_by_head")
    assert slot_rows(store)[0]["event_id"] == f"evt_{CAL}_e1_2"


def test_a_slot_whose_head_moved_is_not_reported_until_the_new_head_is_projected(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    put(
        store,
        event(
            "e1",
            "2",
            body(start="2026-12-01T15:00:00+01:00", end="2026-12-01T16:00:00+01:00"),
            updated_minute=5,
        ),
        materialize=False,
    )

    report = projection.busy(ctx(), *DAY)
    assert report.slots == () and report.coverage.pending_updates == 1
    assert not report.coverage.complete
    store.jobs.materialize_jobs(ctx(), T0 + 61 * MINUTE)
    assert projection.busy(ctx(), *DAY).coverage.pending_updates == 0
    assert len(projection.busy(ctx(), *DAY).slots) == 1


# --- acceptance 3: busy, free, merging, tentative, transparent, all-day and DST -----------------


def test_overlapping_and_touching_events_merge(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("a", "1", body(start="2026-12-01T10:00:00+01:00", end="2026-12-01T11:00:00+01:00")),
    )
    put(
        store,
        event("b", "1", body(start="2026-12-01T10:30:00+01:00", end="2026-12-01T12:00:00+01:00")),
    )
    put(
        store,
        event("c", "1", body(start="2026-12-01T12:00:00+01:00", end="2026-12-01T12:30:00+01:00")),
    )
    put(
        store,
        event("d", "1", body(start="2026-12-01T14:00:00+01:00", end="2026-12-01T15:00:00+01:00")),
    )

    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T11:30:00+00:00", "busy"),
        ("2026-12-01T13:00:00+00:00", "2026-12-01T14:00:00+00:00", "busy"),
    ]


def test_a_tentative_event_is_reported_as_tentative_and_busy_wins_an_overlap(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("t", "1", body(status="tentative")))  # 10:00-11:00 local
    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T10:00:00+00:00", "tentative")
    ]
    put(
        store,
        event("b", "1", body(start="2026-12-01T10:30:00+01:00", end="2026-12-01T11:30:00+01:00")),
    )
    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T09:30:00+00:00", "tentative"),
        ("2026-12-01T09:30:00+00:00", "2026-12-01T10:30:00+00:00", "busy"),
    ]


def test_a_transparent_event_does_not_block(store: Store, projection: CalendarProjection) -> None:
    put(store, event("free", "1", body(transparency="transparent")))
    put(
        store,
        event(
            "opaque",
            "1",
            body(
                start="2026-12-01T14:00:00+01:00",
                end="2026-12-01T15:00:00+01:00",
                transparency="opaque",
            ),
        ),
    )

    assert busy_pairs(projection) == [
        ("2026-12-01T13:00:00+00:00", "2026-12-01T14:00:00+00:00", "busy")
    ]
    free = {r["provider_id"]: r["transparency"] for r in slot_rows(store)}
    assert free == {"free": "free", "opaque": "busy"}  # kept for provenance, ignored by queries


def test_free_returns_gaps_of_at_least_the_minimum(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("a", "1", body(start="2026-12-01T10:00:00+01:00", end="2026-12-01T11:00:00+01:00")),
    )
    put(
        store,
        event("b", "1", body(start="2026-12-01T11:20:00+01:00", end="2026-12-01T12:00:00+01:00")),
    )
    window = (utc("2026-12-01T08:00:00+00:00"), utc("2026-12-01T12:00:00+00:00"))

    report = projection.free(ctx(), *window, min_minutes=30)

    assert [(g.start.isoformat(), g.end.isoformat()) for g in report.gaps] == [
        ("2026-12-01T08:00:00+00:00", "2026-12-01T09:00:00+00:00"),
        ("2026-12-01T11:00:00+00:00", "2026-12-01T12:00:00+00:00"),
    ]
    short = projection.free(ctx(), *window, min_minutes=15)
    assert len(short.gaps) == 3  # the 20-minute gap at 10:00Z counts at 15, not at 30


def test_a_tentative_event_blocks_free_time_unless_the_caller_says_otherwise(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("t", "1", body(status="tentative")))
    window = (utc("2026-12-01T09:00:00+00:00"), utc("2026-12-01T10:00:00+00:00"))
    assert projection.free(ctx(), *window).gaps == ()
    relaxed = projection.free(ctx(), *window, tentative_blocks=False)
    assert [(g.start, g.end) for g in relaxed.gaps] == [window]


def test_the_window_is_half_open_and_slots_are_clipped_to_it(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("a", "1", body()))  # 09:00-10:00Z
    assert (
        busy_pairs(projection, (utc("2026-12-01T10:00:00+00:00"), utc("2026-12-01T11:00:00+00:00")))
        == []
    )
    assert busy_pairs(
        projection, (utc("2026-12-01T09:30:00+00:00"), utc("2026-12-01T12:00:00+00:00"))
    ) == [("2026-12-01T09:30:00+00:00", "2026-12-01T10:00:00+00:00", "busy")]


def test_an_all_day_event_blocks_the_whole_brussels_day(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("xmas", "1", body(start="2026-12-25", end="2026-12-26", all_day_event=True)))

    assert busy_pairs(
        projection, (utc("2026-12-24T00:00:00+00:00"), utc("2026-12-27T00:00:00+00:00"))
    ) == [("2026-12-24T23:00:00+00:00", "2026-12-25T23:00:00+00:00", "busy")]
    report = projection.busy(
        ctx(), utc("2026-12-24T00:00:00+00:00"), utc("2026-12-27T00:00:00+00:00")
    )
    assert report.slots[0].all_day is True


def test_an_all_day_event_on_25_october_2026_blocks_25_hours_across_the_clock_change(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("fallback", "1", body(start="2026-10-25", end="2026-10-26", all_day_event=True)),
    )
    window = (utc("2026-10-24T00:00:00+00:00"), utc("2026-10-26T00:00:00+00:00"))

    [slot] = projection.busy(ctx(), *window).slots

    assert (slot.start, slot.end) == (
        utc("2026-10-24T22:00:00+00:00"),
        utc("2026-10-25T23:00:00+00:00"),
    )
    assert slot.end - slot.start == timedelta(hours=25)
    free = projection.free(ctx(), *window, min_minutes=30)
    assert [(g.start, g.end) for g in free.gaps] == [
        (window[0], slot.start),
        (slot.end, window[1]),
    ]


def test_an_all_day_event_on_29_march_2026_blocks_23_hours(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("spring", "1", body(start="2026-03-29", end="2026-03-30", all_day_event=True)))
    [slot] = projection.busy(
        ctx(), utc("2026-03-28T00:00:00+00:00"), utc("2026-03-31T00:00:00+00:00")
    ).slots
    assert (slot.start, slot.end) == (
        utc("2026-03-28T23:00:00+00:00"),
        utc("2026-03-29T22:00:00+00:00"),
    )
    assert slot.end - slot.start == timedelta(hours=23)


def test_the_repeated_hour_of_25_october_is_two_distinct_utc_hours(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event(
            "first", "1", body(start="2026-10-25T02:30:00+02:00", end="2026-10-25T03:00:00+02:00")
        ),
    )
    put(
        store,
        event(
            "second", "1", body(start="2026-10-25T02:30:00+01:00", end="2026-10-25T03:00:00+01:00")
        ),
    )
    window = (utc("2026-10-25T00:00:00+00:00"), utc("2026-10-25T03:00:00+00:00"))

    report = projection.busy(ctx(), *window)

    assert [(s.start.isoformat(), s.end.isoformat()) for s in report.slots] == [
        ("2026-10-25T00:30:00+00:00", "2026-10-25T01:00:00+00:00"),
        ("2026-10-25T01:30:00+00:00", "2026-10-25T02:00:00+00:00"),
    ]  # the same wall time twice is not one overlapping block
    gaps = projection.free(ctx(), *window, min_minutes=30).gaps
    assert (gaps[1].start, gaps[1].end) == (
        utc("2026-10-25T01:00:00+00:00"),
        utc("2026-10-25T01:30:00+00:00"),
    )


def test_an_event_across_the_spring_gap_lasts_one_real_hour(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("gap", "1", body(start="2026-03-29T01:30:00+01:00", end="2026-03-29T03:30:00+02:00")),
    )
    [slot] = projection.busy(
        ctx(), utc("2026-03-29T00:00:00+00:00"), utc("2026-03-29T04:00:00+00:00")
    ).slots
    assert slot.end - slot.start == timedelta(hours=1)  # 02:00-03:00 local does not exist


def test_events_in_other_source_zones_compare_by_instant(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("ny", "1", body(start="2026-12-01T04:00:00-05:00", end="2026-12-01T05:00:00-05:00")),
    )
    put(
        store,
        event("be", "1", body(start="2026-12-01T10:30:00+01:00", end="2026-12-01T11:00:00+01:00")),
    )
    assert busy_pairs(projection) == [
        ("2026-12-01T09:00:00+00:00", "2026-12-01T10:00:00+00:00", "busy")
    ]  # 04:00 in New York and 10:30 in Brussels read as unrelated wall times but overlap


def test_a_recurring_master_is_one_slot_and_coverage_says_the_series_is_not_expanded(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("series", "1", body(recurrence=("RRULE:FREQ=WEEKLY;COUNT=10",))))

    report = projection.busy(ctx(), *DAY)
    assert len(report.slots) == 1
    assert report.coverage.recurring_series == 1 and not report.coverage.complete
    later = projection.busy(
        ctx(), utc("2026-12-15T00:00:00+00:00"), utc("2026-12-16T00:00:00+00:00")
    )
    assert later.slots == () and later.coverage.recurring_series == 1  # a lower bound, not "free"


def test_merge_slots_is_deterministic_for_unordered_input() -> None:
    a = (utc("2026-12-01T10:00:00+00:00"), utc("2026-12-01T11:00:00+00:00"), SlotKind.BUSY, False)
    b = (utc("2026-12-01T10:30:00+00:00"), utc("2026-12-01T12:00:00+00:00"), SlotKind.BUSY, True)
    merged = merge_slots([b, a])
    assert merged == (
        BusySlot(start=a[0], end=b[1], kind=SlotKind.BUSY, all_day=False),
    )  # one timed part means the merged slot is not an all-day block
    assert merge_slots([a, b]) == merged


@pytest.mark.parametrize(
    ("start", "end", "category"),
    [
        (
            datetime.fromisoformat("2026-12-01T00:00:00"),  # naive: no offset
            datetime.fromisoformat("2026-12-02T00:00:00"),
            ErrorCategory.INVALID_INPUT,
        ),
        (DAY[1], DAY[0], ErrorCategory.INVALID_INPUT),  # ends before it starts
        (DAY[0], DAY[0], ErrorCategory.INVALID_INPUT),  # empty
        (DAY[0], DAY[0] + MAX_WINDOW + MINUTE, ErrorCategory.INVALID_INPUT),  # too long
    ],
)
def test_a_bad_window_is_refused(
    projection: CalendarProjection, start: datetime, end: datetime, category: ErrorCategory
) -> None:
    with pytest.raises(PaError) as caught:
        projection.busy(ctx(), start, end)
    assert caught.value.category is category


def test_a_window_of_exactly_31_days_is_allowed(projection: CalendarProjection) -> None:
    assert projection.busy(ctx(), DAY[0], DAY[0] + MAX_WINDOW).slots == ()


# --- acceptance 4: scope, exclusions and erasure ------------------------------------------------


def test_only_the_owners_own_slots_count(store: Store, projection: CalendarProjection) -> None:
    put(store, event("e1", "1", body()))
    assert len(projection.busy(ctx(), *DAY).slots) == 1
    other = projection.busy(ctx(OTHER), *DAY)
    assert other.slots == () and other.coverage.excluded_connections == 0


def test_a_paused_connection_is_excluded_and_a_resume_is_excluded_until_rebuilt(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 70 * MINUTE)

    paused = projection.busy(ctx(), *DAY)
    assert paused.slots == () and paused.coverage.excluded_connections == 1

    # A resume moves the generation: until the projection is rebuilt from the heads, the rows
    # (stamped with the old one) stay excluded rather than being trusted blindly.
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.ACTIVE, T0 + 71 * MINUTE)
    resumed = projection.busy(ctx(), *DAY)
    assert resumed.slots == () and resumed.coverage.excluded_connections == 1


def test_a_resume_rebuilds_the_slots_from_the_heads_without_duplicates(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    put(
        store,
        event(
            "moved",
            "1",
            body(start="2026-12-01T14:00:00+01:00", end="2026-12-01T15:00:00+01:00"),
        ),
    )
    put(
        store,
        event(
            "moved",
            "2",
            body(start="2026-12-01T16:00:00+01:00", end="2026-12-01T17:00:00+01:00"),
            updated_minute=5,
        ),
    )
    put(
        store,
        event(
            "gone",
            "1",
            body(start="2026-12-01T18:00:00+01:00", end="2026-12-01T19:00:00+01:00"),
        ),
    )
    put(store, event("gone", "x", "", kind=EventKind.DELETE, updated_minute=5))
    before = busy_pairs(projection)

    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 70 * MINUTE)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.ACTIVE, T0 + 71 * MINUTE)
    assert projection.busy(ctx(), *DAY).slots == ()  # still the old generation

    store.jobs.materialize_jobs(ctx(), T0 + 72 * MINUTE)  # the next sync's job pass

    after = projection.busy(ctx(), *DAY)
    assert [(s.start.isoformat(), s.end.isoformat(), s.kind.value) for s in after.slots] == before
    assert after.coverage.excluded_connections == 0 and after.coverage.pending_updates == 0
    rows = slot_rows(store)
    assert sorted(r["provider_id"] for r in rows) == ["e1", "moved"]  # no duplicate, none revived
    assert {r["connection_generation"] for r in rows} == {3}
    assert next(r for r in rows if r["provider_id"] == "moved")["event_id"] == f"evt_{CAL}_moved_2"
    # Idempotent: another pass changes nothing.
    store.jobs.materialize_jobs(ctx(), T0 + 73 * MINUTE)
    assert slot_rows(store) == rows


def test_an_event_skipped_while_paused_is_projected_after_the_resume(
    store: Store, projection: CalendarProjection
) -> None:
    waiting = event("e1", "1", body())
    put(store, waiting, materialize=False)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 5 * MINUTE)
    store.jobs.materialize_jobs(ctx(), T0 + 6 * MINUTE)
    assert routes(store)[waiting[0].event_id] == ("calendar", "connection_moved_on")

    store.connections.set_connection_state(ctx(), CAL, ConnectionState.ACTIVE, T0 + 7 * MINUTE)
    store.jobs.materialize_jobs(ctx(), T0 + 8 * MINUTE)

    assert len(projection.busy(ctx(), *DAY).slots) == 1
    assert routes(store)[waiting[0].event_id] == ("calendar", "projected")


def test_a_rebuild_does_not_trust_a_connection_that_changed_account(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 70 * MINUTE)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.ACTIVE, T0 + 71 * MINUTE)
    with store.writer.transaction() as conn:  # re-authorized as someone else
        conn.execute(
            "UPDATE connections SET provider_principal = 'principal_other' WHERE connection_id = ?",
            (CAL,),
        )

    store.jobs.materialize_jobs(ctx(), T0 + 72 * MINUTE)

    report = projection.busy(ctx(), *DAY)
    assert report.slots == () and report.coverage.excluded_connections == 1


def test_a_rebuild_leaves_an_erased_head_out(store: Store, projection: CalendarProjection) -> None:
    keep = event("keep", "1", body())
    erased = event(
        "erased", "1", body(start="2026-12-01T14:00:00+01:00", end="2026-12-01T15:00:00+01:00")
    )
    put(store, keep)
    put(store, erased)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 70 * MINUTE)
    erase_event_body(store, ctx(), erased[0].event_id)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.ACTIVE, T0 + 71 * MINUTE)

    store.jobs.materialize_jobs(ctx(), T0 + 72 * MINUTE)

    assert [r["provider_id"] for r in slot_rows(store)] == ["keep"]


def test_a_revoked_connection_is_excluded(store: Store, projection: CalendarProjection) -> None:
    put(store, event("e1", "1", body()))
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.REVOKED, T0 + 70 * MINUTE)
    report = projection.busy(ctx(), *DAY)
    assert report.slots == () and report.coverage.excluded_connections == 1
    assert projection.free(ctx(), *DAY, min_minutes=60).gaps[0].start == DAY[0]


def test_the_connection_state_excludes_slots_even_when_the_generation_did_not_move(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    with store.writer.transaction() as conn:  # a state change that bypassed the repository
        conn.execute("UPDATE connections SET state = 'revoked' WHERE connection_id = ?", (CAL,))
    assert projection.busy(ctx(), *DAY).slots == ()


def test_only_the_excluded_connection_drops_out(
    store: Store, projection: CalendarProjection
) -> None:
    register(store, CAL2)
    put(store, event("e1", "1", body(), connection=CAL))
    put(
        store,
        event(
            "e2",
            "1",
            body(start="2026-12-01T14:00:00+01:00", end="2026-12-01T15:00:00+01:00"),
            connection=CAL2,
        ),
    )
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 70 * MINUTE)
    assert busy_pairs(projection) == [
        ("2026-12-01T13:00:00+00:00", "2026-12-01T14:00:00+00:00", "busy")
    ]


def test_a_forgotten_connection_loses_its_rows(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    assert len(slot_rows(store)) == 1
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.FORGOTTEN, T0 + 70 * MINUTE)
    assert slot_rows(store) == []  # erased with its sources, not merely hidden
    assert projection.busy(ctx(), *DAY).slots == ()


def test_erasing_the_head_event_removes_the_row(
    store: Store, projection: CalendarProjection
) -> None:
    first = event("e1", "1", body())
    other = event(
        "e2", "1", body(start="2026-12-01T14:00:00+01:00", end="2026-12-01T15:00:00+01:00")
    )
    put(store, first)
    put(store, other)

    erase_event_body(store, ctx(), first[0].event_id)

    assert [r["provider_id"] for r in slot_rows(store)] == ["e2"]  # by event identity, not text
    assert len(projection.busy(ctx(), *DAY).slots) == 1


def test_a_revision_published_after_a_delete_is_not_projected(
    store: Store, projection: CalendarProjection
) -> None:
    put(store, event("e1", "1", body()))
    put(store, event("e1", "gone", "", kind=EventKind.DELETE, updated_minute=5))
    late = event("e1", "2", body(), updated_minute=9)
    put(store, late)
    assert slot_rows(store) == []
    assert routes(store)[late[0].event_id][0] == "calendar"


def test_an_event_of_a_connection_that_moved_on_is_not_projected(
    store: Store, projection: CalendarProjection
) -> None:
    stale = event("e1", "1", body())
    put(store, stale, materialize=False)
    store.connections.set_connection_state(ctx(), CAL, ConnectionState.PAUSED, T0 + 5 * MINUTE)
    store.jobs.materialize_jobs(ctx(), T0 + 6 * MINUTE)
    assert slot_rows(store) == []
    assert routes(store)[stale[0].event_id] == ("calendar", "connection_moved_on")


# --- acceptance 6: planning sees the owner's busy days ------------------------------------------


@pytest.mark.anyio
async def test_a_travel_plan_at_christmas_sees_the_owners_busy_days(
    store: Store, projection: CalendarProjection, no_model: None
) -> None:
    api = FakeCalendarApi()
    api.put_all(
        [
            CalendarEvent(
                id="offsite",
                etag="x",
                summary=PRIVATE_TITLE,
                start=timed("2026-12-22T09:00:00+01:00", "Europe/Brussels"),
                end=timed("2026-12-22T17:00:00+01:00", "Europe/Brussels"),
                updated=UPDATED,
            ),
            CalendarEvent(
                id="family",
                etag="x",
                summary=PRIVATE_TITLE,
                start=all_day("2026-12-25"),
                end=all_day("2026-12-26"),
                updated=UPDATED,
            ),
            CalendarEvent(
                id="maybe",
                etag="x",
                status="tentative",
                summary=PRIVATE_TITLE,
                start=timed("2026-12-27T10:00:00+01:00", "Europe/Brussels"),
                end=timed("2026-12-27T12:00:00+01:00", "Europe/Brussels"),
                updated=UPDATED,
            ),
        ]
    )
    adapter = CalendarAdapter(api, CAL_ID, principal="principal_calendar", now=lambda: T0)
    await SyncRunner(store.sync, store.jobs).run_once(ctx(), adapter, CAL, T0)

    check = check_travel_window(ctx(), projection, date(2026, 12, 21), date(2026, 12, 31))

    states = {d.day.isoformat(): d.state for d in check.days}
    assert states["2026-12-22"] is DayState.BUSY
    assert states["2026-12-25"] is DayState.BUSY  # the all-day event takes the local day
    assert states["2026-12-27"] is DayState.TENTATIVE
    assert states["2026-12-21"] is states["2026-12-23"] is DayState.FREE
    assert earliest_free_run(check, 2) == (date(2026, 12, 23), date(2026, 12, 24))
    assert earliest_free_run(check, 3) == (date(2026, 12, 28), date(2026, 12, 30))
    assert earliest_free_run(check, 3, tentative_blocks=False) == (
        date(2026, 12, 26),
        date(2026, 12, 28),
    )
    assert earliest_free_run(check, 12) is None
    assert PRIVATE_TITLE not in check.model_dump_json()
    assert store.jobs.list_jobs(ctx()) == ()


def test_planning_refuses_a_window_longer_than_the_projection_allows(
    projection: CalendarProjection,
) -> None:
    with pytest.raises(PaError) as caught:
        check_travel_window(ctx(), projection, date(2026, 12, 1), date(2027, 1, 15))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_travel_window_over_the_clock_change_counts_local_days(
    store: Store, projection: CalendarProjection
) -> None:
    put(
        store,
        event("fallback", "1", body(start="2026-10-25", end="2026-10-26", all_day_event=True)),
    )
    check = check_travel_window(ctx(), projection, date(2026, 10, 24), date(2026, 10, 26))
    assert [d.state for d in check.days] == [DayState.FREE, DayState.BUSY, DayState.FREE]


# --- the provider's transparency and expanded series, through the real adapter --------------------

SERIES_START = "2026-12-01T10:00:00+01:00"  # a Tuesday
SERIES_END = "2026-12-01T11:00:00+01:00"


def adapter_over(api: FakeCalendarApi) -> CalendarAdapter:
    return CalendarAdapter(api, CAL_ID, principal="principal_calendar", now=lambda: T0)


async def sync(store: Store, api: FakeCalendarApi) -> None:
    await SyncRunner(store.sync, store.jobs).run_once(ctx(), adapter_over(api), CAL, T0)


@pytest.mark.anyio
async def test_a_transparent_event_from_the_provider_does_not_block(
    store: Store, projection: CalendarProjection
) -> None:
    api = FakeCalendarApi()
    api.put(
        CalendarEvent(
            id="free",
            etag="x",
            summary=PRIVATE_TITLE,
            transparency="transparent",
            start=timed(SERIES_START),
            end=timed(SERIES_END),
            updated=UPDATED,
        )
    )
    api.put(
        CalendarEvent(
            id="opaque",
            etag="x",
            summary=PRIVATE_TITLE,
            start=timed("2026-12-01T14:00:00+01:00"),
            end=timed("2026-12-01T15:00:00+01:00"),
            updated=UPDATED,
        )
    )
    await sync(store, api)

    assert busy_pairs(projection) == [
        ("2026-12-01T13:00:00+00:00", "2026-12-01T14:00:00+00:00", "busy")
    ]
    assert {r["provider_id"]: r["transparency"] for r in slot_rows(store)} == {
        "free": "free",
        "opaque": "busy",
    }


def weekly_master(count: int | None = 4) -> CalendarEvent:
    rule = "RRULE:FREQ=WEEKLY" + (f";COUNT={count}" if count is not None else "")
    return CalendarEvent(
        id="series",
        etag="x",
        summary=PRIVATE_TITLE,
        start=timed(SERIES_START, "Europe/Brussels"),
        end=timed(SERIES_END, "Europe/Brussels"),
        recurrence=(rule,),
        updated=UPDATED,
    )


MONTH = (utc("2026-12-01T00:00:00+00:00"), utc("2026-12-31T00:00:00+00:00"))


@pytest.mark.anyio
async def test_a_weekly_series_yields_one_slot_per_occurrence_in_the_window(
    store: Store, projection: CalendarProjection
) -> None:
    api = FakeCalendarApi(page_size=100)
    api.put(weekly_master(4))
    await sync(store, api)
    # Asked to expand, the provider sent occurrences and no master: RRULE is never interpreted.
    assert api.calls[0].single_events is True
    assert all(r["in_series"] == 1 and r["has_recurrence"] == 0 for r in slot_rows(store))

    report = projection.busy(ctx(), *MONTH)

    assert [s.start.isoformat() for s in report.slots] == [
        "2026-12-01T09:00:00+00:00",
        "2026-12-08T09:00:00+00:00",
        "2026-12-15T09:00:00+00:00",
        "2026-12-22T09:00:00+00:00",
    ]
    assert report.coverage.recurring_series == 0 and report.coverage.complete


@pytest.mark.anyio
async def test_an_exception_instance_overrides_its_occurrence_and_a_cancelled_one_frees_it(
    store: Store, projection: CalendarProjection
) -> None:
    api = FakeCalendarApi(page_size=100)
    api.put(weekly_master(4))
    api.put(
        CalendarEvent(
            id="series_20261208T090000Z",
            etag="x",
            summary=PRIVATE_TITLE,
            recurring_event_id="series",
            original_start_time=timed("2026-12-08T10:00:00+01:00", "Europe/Brussels"),
            start=timed("2026-12-08T14:00:00+01:00", "Europe/Brussels"),
            end=timed("2026-12-08T15:00:00+01:00", "Europe/Brussels"),
            updated=UPDATED,
        )
    )
    api.put(
        CalendarEvent(
            id="series_20261215T090000Z",
            etag="x",
            status="cancelled",
            recurring_event_id="series",
            original_start_time=timed("2026-12-15T10:00:00+01:00", "Europe/Brussels"),
        )
    )
    await sync(store, api)

    assert [s.start.isoformat() for s in projection.busy(ctx(), *MONTH).slots] == [
        "2026-12-01T09:00:00+00:00",
        "2026-12-08T13:00:00+00:00",  # the moved occurrence replaced its slot, not added to it
        "2026-12-22T09:00:00+00:00",  # the 15th is cancelled
    ]
    # Moving the exception again is a new revision of the same object: one row, new time.
    api.edit(
        "series_20261208T090000Z",
        start=timed("2026-12-08T16:00:00+01:00", "Europe/Brussels"),
        end=timed("2026-12-08T17:00:00+01:00", "Europe/Brussels"),
    )
    await sync(store, api)
    starts = [s.start.isoformat() for s in projection.busy(ctx(), *MONTH).slots]
    assert "2026-12-08T15:00:00+00:00" in starts and "2026-12-08T13:00:00+00:00" not in starts
    assert len([r for r in slot_rows(store) if r["provider_id"] == "series_20261208T090000Z"]) == 1


@pytest.mark.anyio
async def test_an_unbounded_series_is_cut_at_the_horizon_and_the_coverage_says_so(
    store: Store, projection: CalendarProjection
) -> None:
    api = FakeCalendarApi(page_size=100, unbounded_instances=100)  # about two years of Tuesdays
    api.put(weekly_master(None))
    await sync(store, api)

    horizon = T0 + SERIES_HORIZON
    kept = [r for r in slot_rows(store) if r["in_series"] == 1]
    assert 50 < len(kept) < 100
    assert all(r["start_utc"] <= horizon.strftime("%Y-%m-%dT%H:%M:%S.%fZ") for r in kept)
    skipped = [v for v in routes(store).values() if v == ("calendar", "beyond_horizon")]
    assert len(kept) + len(skipped) == 100

    june = (utc("2027-06-01T00:00:00+00:00"), utc("2027-06-30T00:00:00+00:00"))
    inside = projection.busy(ctx(), *june)
    assert inside.coverage.horizon_end == horizon and not inside.coverage.beyond_horizon
    later = (utc("2028-01-01T00:00:00+00:00"), utc("2028-01-31T00:00:00+00:00"))
    beyond = projection.busy(ctx(), *later)
    assert beyond.slots == () and beyond.coverage.beyond_horizon  # "no slot" is not "free"
    assert not beyond.coverage.complete
