"""The calendar projection: busy and free time from calendar changes, without event text (D3.15).

A `calendar_change` event is not something a model reads. When job materialization meets one it
calls `project_event_in`, which turns the event's header (status, start, end, zone, all-day,
transparency, recurrence) into one `calendar_slots` row, inside the same writer transaction that
records the route. No model, network or file I/O happens on this path, and the event's summary
and description are never read: the header ends at the first blank line, where the adapter puts
the author's text.

Rules the rest of the system relies on:

- Rows follow `source_heads`. Only the head revision of a provider object is projected, so a
  revision published late and older than the head changes nothing. A provider delete or an erase
  removes the row through triggers in migration 023 (the row names the event it came from).
- Times are aware UTC. An all-day event blocks the owner's whole local day in Europe/Brussels
  (the provider gives a date, not an instant), so that day is 23 or 25 hours long across a
  daylight-saving change. Nothing here compares wall-clock times.
- A paused, revoked, forgotten or re-generationed connection is excluded when the table is read,
  and `Coverage` says how many were left out. The owner always comes from the trusted context.
- The provider expands recurring series (the adapter lists with `singleEvents=true`), so every
  occurrence is its own row and RRULE is never interpreted here. Google does not document how far
  it expands an unbounded series, so the projection keeps an occurrence only if it starts within
  `SERIES_HORIZON` of the event that delivered it, and `Coverage.horizon_end` / `beyond_horizon`
  say when a window reaches past that. A master that still arrives with RRULE text (a provider
  that ignores the parameter) is one slot, and `Coverage.recurring_series` counts it.
- A connection that is active again at a newer generation is rebuilt from `source_heads`
  (`rebuild_stale_in`), because redelivered unchanged revisions keep the generation they were
  stored under and would otherwise stay excluded for good.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field

from pa.core.clock import OWNER_TIMEZONE, UtcDatetime, ensure_utc
from pa.core.models import ConnectionState, EventKind, Record, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.connection import Database

MAX_WINDOW = timedelta(days=31)
SERIES_HORIZON = timedelta(days=400)
# A sync older than this says nothing about today's calendar (D6.8).
SYNC_MAX_AGE = timedelta(hours=24)
MAX_SLOTS = 200
_MAX_ROWS = 5000
# Years the assistant can plan around (the Calendar adapter sets aside invites outside them). A
# value outside is unprojectable, never an exception: one hostile invite must not stop the owner's
# job materialization, which runs this code in its transaction.
YEAR_MIN = 1970
YEAR_MAX = 2200
# Heads re-projected per `rebuild_stale_in` call; the rest wait for the next call.
REBUILD_BATCH = 500

# Why a calendar event produced (or did not produce) a row. Stored in `event_routes.reason`.
REASON_PROJECTED = "projected"
REASON_SUPERSEDED = "superseded_by_head"
REASON_RETRACTED = "retracted"
REASON_ERASED = "erased"
REASON_UNPROJECTABLE = "unprojectable"
REASON_CONNECTION_MOVED_ON = "connection_moved_on"
REASON_BEYOND_HORIZON = "beyond_horizon"
REASON_ZERO_LENGTH = "zero_length"
REASON_PRINCIPAL_CHANGED = "principal_changed"

# The provider name of a calendar connection (`pa.connectors.calendar.CALENDAR_PROVIDER`; a test
# keeps the two equal, because the memory layer does not import connectors).
CALENDAR_PROVIDER = "google_calendar"
_STATUSES = frozenset({"confirmed", "tentative", "cancelled"})
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)


class SlotKind(StrEnum):
    BUSY = "busy"
    TENTATIVE = "tentative"


class BusySlot(Record):
    """A merged span of blocked time. No title, no description, no source text."""

    start: UtcDatetime
    end: UtcDatetime
    kind: SlotKind
    all_day: bool


class FreeGap(Record):
    start: UtcDatetime
    end: UtcDatetime


class Coverage(Record):
    """What the answer could not see, so "no busy slot" is never read as "certainly free".

    - `excluded_connections`: calendar connections with slots that are paused, revoked, forgotten
      or at another generation, and so not counted;
    - `pending_updates`: slots whose provider object has a newer head not projected yet;
    - `recurring_series`: recurring masters starting before the window ends; their later
      occurrences are not expanded (a provider that expands series sends none);
    - `horizon_end` / `beyond_horizon`: occurrences of expanded series are kept only up to
      `SERIES_HORIZON` after the sync that delivered them; `horizon_end` is the earliest such
      limit over the owner's series (each series counts from its own newest delivery; None when
      no series occurrence is stored) and `beyond_horizon` says the window reaches past it, so a
      series could have occurrences nobody projected.
    """

    excluded_connections: Annotated[int, Field(ge=0)] = 0
    pending_updates: Annotated[int, Field(ge=0)] = 0
    recurring_series: Annotated[int, Field(ge=0)] = 0
    horizon_end: UtcDatetime | None = None
    beyond_horizon: bool = False

    @property
    def complete(self) -> bool:
        return not (
            self.excluded_connections
            or self.pending_updates
            or self.recurring_series
            or self.beyond_horizon
        )


class BusyReport(Record):
    window_start: UtcDatetime
    window_end: UtcDatetime
    slots: Annotated[tuple[BusySlot, ...], Field(max_length=MAX_SLOTS)]
    coverage: Coverage


class FreeReport(Record):
    window_start: UtcDatetime
    window_end: UtcDatetime
    min_minutes: int
    gaps: tuple[FreeGap, ...]
    coverage: Coverage


# --- parsing the adapter's header --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedEvent:
    status: str
    transparency: str
    all_day: bool
    start_utc: datetime | None
    end_utc: datetime | None
    start_date: date | None
    end_date: date | None
    zone: str | None
    has_recurrence: bool
    series_id: str | None = None
    # H1: the owner organized the event / other people are on it. A header without the lines
    # (an older stored body) reads as the cautious pair.
    organizer_is_owner: bool = False
    has_other_attendees: bool = True


class _Unplaceable(PaError):
    """A body that cannot become a slot. `reason` is what the route records (an event that is
    simply empty is `zero_length`, anything else unreadable is `unprojectable`)."""

    def __init__(self, reason: str = REASON_UNPROJECTABLE) -> None:
        # Fixed text: the event's own content is never echoed.
        super().__init__(ErrorCategory.INVALID_INPUT, "calendar event cannot be projected")
        self.reason = reason


def _unprojectable() -> PaError:
    return _Unplaceable()


def _header(body: str) -> dict[str, list[str]]:
    """The `key: value` lines before the first blank line. The author's text starts after it,
    so nothing an event says can add or change a header line."""
    out: dict[str, list[str]] = {}
    for line in body.split("\n\n", 1)[0].splitlines():
        key, sep, value = line.partition(": ")
        if sep:
            out.setdefault(key, []).append(value)
    return out


def _instant(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text)
        if value.tzinfo is None or value.utcoffset() is None:
            raise _unprojectable()
        moved = value.astimezone(UTC)  # overflows near year 1 and year 9999
    except (ValueError, OverflowError):
        raise _unprojectable() from None
    if not YEAR_MIN <= moved.year <= YEAR_MAX:
        raise _unprojectable()
    return moved


def _day(text: str) -> date:
    if _DATE_RE.fullmatch(text) is None:
        raise _unprojectable()
    try:
        value = date.fromisoformat(text)
    except ValueError:
        raise _unprojectable() from None
    if not YEAR_MIN <= value.year <= YEAR_MAX:
        raise _unprojectable()
    return value


def local_day_start(day: date) -> datetime:
    """The instant the owner's local day `day` begins, in UTC (midnight is never ambiguous in
    Brussels: the zone changes at 02:00 and 03:00). A day outside `YEAR_MIN`..`YEAR_MAX` is
    `invalid_input`, never an `OverflowError`."""
    if not YEAR_MIN <= day.year <= YEAR_MAX:
        raise PaError(ErrorCategory.INVALID_INPUT, "date is outside the supported range")
    try:
        return datetime.combine(day, time.min, tzinfo=_BRUSSELS).astimezone(UTC)
    except (ValueError, OverflowError):
        raise PaError(ErrorCategory.INVALID_INPUT, "date is outside the supported range") from None


def parse_calendar_body(body: str) -> ParsedEvent:
    """Read the status, times, zone and transparency from a stored calendar-change body.

    Raises `invalid_input` for a body that is not a projectable event (no times on a live event,
    an end that is not after the start, an unknown status)."""
    header = _header(body)

    def one(key: str) -> str | None:
        values = header.get(key)
        return values[0] if values else None

    status = one("status")
    if status not in _STATUSES:
        raise _unprojectable()
    # Google's default is opaque; anything but an explicit "transparent" blocks time (fail safe).
    transparency = "free" if one("transparency") == "transparent" else "busy"
    zone = one("zone")
    zone = None if zone in (None, "none", "") else zone
    recurrence = bool(header.get("recurrence"))
    series_id = one("recurring_event_id")
    organizer_is_owner = one("organizer_self") == "true"
    other_attendees = one("other_attendees") != "false"
    start_text, end_text = one("start"), one("end")
    if status == "cancelled":
        return ParsedEvent(
            status,
            transparency,
            False,
            None,
            None,
            None,
            None,
            zone,
            recurrence,
            series_id,
            organizer_is_owner,
            other_attendees,
        )
    if start_text is None:
        raise _unprojectable()
    if one("all_day") == "true":
        first = _day(start_text)
        # The provider's all-day end is the day after the last day.
        after = _day(end_text) if end_text is not None else first + timedelta(days=1)
        if after == first:
            raise _Unplaceable(REASON_ZERO_LENGTH)
        if after < first:
            raise _unprojectable()
        return ParsedEvent(
            status,
            transparency,
            True,
            local_day_start(first),
            local_day_start(after),
            first,
            after,
            zone,
            recurrence,
            series_id,
            organizer_is_owner,
            other_attendees,
        )
    if end_text is None:
        raise _unprojectable()
    start, end = _instant(start_text), _instant(end_text)
    if end == start:
        raise _Unplaceable(REASON_ZERO_LENGTH)  # a marker, not time that blocks
    if end < start:
        raise _unprojectable()
    return ParsedEvent(
        status,
        transparency,
        False,
        start,
        end,
        None,
        None,
        zone,
        recurrence,
        series_id,
        organizer_is_owner,
        other_attendees,
    )


# --- writing: called from job materialization --------------------------------------------------


def project_event_in(
    conn: sqlite3.Connection,
    owner_id: str,
    event_id: str,
    now: datetime,
    *,
    rebuilding: bool = False,
) -> str:
    """Project one `calendar_change` event inside the caller's writer transaction and return the
    reason to record in `event_routes`.

    Only the object's head is projected. A superseded, retracted or erased revision, and an event
    of a connection that is no longer active at the generation it was stored under, leave the
    table as it is. A head that cannot be projected, or an occurrence of an expanded series that
    starts past `SERIES_HORIZON`, removes the object's row, because the row would describe a
    revision that is no longer current.

    `rebuilding` is for a connection that became active again at a newer generation
    (`rebuild_stale_in`): the event may carry an older generation, but only on the same
    provider account, and the row is stamped with the connection's current generation.
    """
    row = conn.execute(
        "SELECT e.event_id, e.event_kind, e.connection_id, e.connection_generation,"
        " e.provider_id, e.occurrence_key, e.retention, e.content_hash, e.observed_at,"
        " e.provider_principal, c.provider_principal AS conn_principal,"
        " h.event_id AS head_event_id, c.state AS conn_state, c.generation AS conn_generation,"
        " EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
        " AND r.event_id = e.event_id) AS retracted"
        " FROM source_events e JOIN connections c"
        " ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
        " LEFT JOIN source_heads h ON h.owner_id = e.owner_id"
        " AND h.connection_id = e.connection_id AND h.provider_id = e.provider_id"
        " WHERE e.owner_id = ? AND e.event_id = ?",
        (owner_id, event_id),
    ).fetchone()
    if row is None or row["event_kind"] != EventKind.CALENDAR_CHANGE.value:
        raise PaError(ErrorCategory.INVALID_INPUT, "not a calendar change of this owner")
    if row["retracted"]:
        return REASON_RETRACTED
    if row["head_event_id"] != event_id:
        return REASON_SUPERSEDED
    if row["retention"] == "erased":
        _delete_object(conn, owner_id, row)
        return REASON_ERASED
    if row["provider_principal"] != row["conn_principal"]:
        # Another account than the one that wrote this event: the old account's time is not the
        # owner's now. Terminal, so a rebuild does not look at it again.
        _delete_object(conn, owner_id, row)
        return REASON_PRINCIPAL_CHANGED
    if row["conn_state"] != ConnectionState.ACTIVE.value or (
        row["conn_generation"] < row["connection_generation"]
        if rebuilding
        else row["conn_generation"] != row["connection_generation"]
    ):
        return REASON_CONNECTION_MOVED_ON
    body = conn.execute(
        "SELECT b.body FROM source_events e JOIN source_bodies b"
        " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
        " WHERE e.owner_id = ? AND e.event_id = ? AND e.body_ref IS NOT 'dropped'",
        (owner_id, row["event_id"]),
    ).fetchone()
    try:
        if body is None:
            raise _unprojectable()
        parsed = parse_calendar_body(body["body"])
    except (PaError, ValueError, OverflowError) as exc:
        # What a hostile or damaged body can cause must not stop job materialization. Anything
        # else is a defect and propagates, so it rolls the transaction back instead of silently
        # deleting the object's row.
        _delete_object(conn, owner_id, row)
        return exc.reason if isinstance(exc, _Unplaceable) else REASON_UNPROJECTABLE
    _delete_object(conn, owner_id, row)
    if (
        parsed.series_id is not None
        and parsed.start_utc is not None
        and parsed.start_utc > from_text(row["observed_at"]) + SERIES_HORIZON
    ):
        return REASON_BEYOND_HORIZON
    conn.execute(
        "INSERT INTO calendar_slots (owner_id, connection_id, provider_id, occurrence_key,"
        " event_id, connection_generation, status, transparency, all_day, start_utc, end_utc,"
        " start_date, end_date, source_zone, has_recurrence, series_id, projected_at,"
        " organizer_is_owner, has_other_attendees)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            owner_id,
            row["connection_id"],
            row["provider_id"],
            row["occurrence_key"] or "",
            event_id,
            row["conn_generation"],
            parsed.status,
            parsed.transparency,
            int(parsed.all_day),
            None if parsed.start_utc is None else to_text(parsed.start_utc),
            None if parsed.end_utc is None else to_text(parsed.end_utc),
            None if parsed.start_date is None else parsed.start_date.isoformat(),
            None if parsed.end_date is None else parsed.end_date.isoformat(),
            parsed.zone,
            int(parsed.has_recurrence),
            parsed.series_id,
            to_text(now),
            int(parsed.organizer_is_owner),
            int(parsed.has_other_attendees),
        ),
    )
    return REASON_PROJECTED


def rebuild_stale_in(conn: sqlite3.Connection, owner_id: str, now: datetime) -> int:
    """Re-project, from `source_heads`, the heads of every active connection that has slots
    stamped with an older generation than its own, or that were skipped as `connection_moved_on`
    while the connection was paused. At most `REBUILD_BATCH` heads per call; the rest wait for
    the next call (the next sync pass). Returns how many heads were projected again.

    A pause or a re-authorization moves the generation, and a later rebuild of the source
    redelivers unchanged revisions as duplicates that keep the generation they were stored
    under, so nothing else would ever project them. The heads are the authoritative state of
    each provider object, so they are projected again on the same account. A head written by
    another account is terminal (`principal_changed`: its rows go and its route says why), and
    retracted and erased heads stay out. Every head it handles stops matching the selection
    below, so a second call does no work.
    """
    heads = conn.execute(
        "SELECT h.event_id FROM source_heads h JOIN connections c"
        " ON c.owner_id = h.owner_id AND c.connection_id = h.connection_id JOIN source_events e"
        " ON e.owner_id = h.owner_id AND e.event_id = h.event_id"
        " WHERE h.owner_id = ? AND c.state = 'active' AND h.event_kind = ?"
        " AND (EXISTS (SELECT 1 FROM calendar_slots s WHERE s.owner_id = h.owner_id"
        " AND s.connection_id = h.connection_id AND s.provider_id = h.provider_id"
        " AND s.connection_generation < c.generation)"
        " OR (e.connection_generation < c.generation AND EXISTS (SELECT 1 FROM event_routes r"
        " WHERE r.owner_id = h.owner_id AND r.event_id = h.event_id AND r.route = 'calendar'"
        " AND r.reason = ?)))"
        " ORDER BY h.head_seq LIMIT ?",
        (owner_id, EventKind.CALENDAR_CHANGE.value, REASON_CONNECTION_MOVED_ON, REBUILD_BATCH),
    ).fetchall()
    projected = 0
    for head in heads:
        outcome = project_event_in(conn, owner_id, head["event_id"], now, rebuilding=True)
        projected += outcome == REASON_PROJECTED
        if outcome != REASON_CONNECTION_MOVED_ON:
            # The route recorded why the event was skipped; it is now answered.
            conn.execute(
                "UPDATE event_routes SET reason = ? WHERE owner_id = ? AND event_id = ?"
                " AND route = 'calendar' AND reason = ?",
                (outcome, owner_id, head["event_id"], REASON_CONNECTION_MOVED_ON),
            )
    return projected


def _delete_object(conn: sqlite3.Connection, owner_id: str, row: sqlite3.Row) -> None:
    conn.execute(
        "DELETE FROM calendar_slots WHERE owner_id = ? AND connection_id = ? AND provider_id = ?",
        (owner_id, row["connection_id"], row["provider_id"]),
    )


# --- merging -----------------------------------------------------------------------------------

_Span = tuple[datetime, datetime, bool]


def _union(spans: Iterable[_Span]) -> list[_Span]:
    """Merge overlapping and touching spans; the result is all-day only if every part was."""
    merged: list[_Span] = []
    for start, end, all_day in sorted(spans, key=lambda s: (s[0], s[1])):
        if merged and start <= merged[-1][1]:
            last = merged[-1]
            merged[-1] = (last[0], max(last[1], end), last[2] and all_day)
        else:
            merged.append((start, end, all_day))
    return merged


def _subtract(spans: list[_Span], cover: list[_Span]) -> list[_Span]:
    out: list[_Span] = []
    for start, end, all_day in spans:
        cursor = start
        for c_start, c_end, _ in cover:
            if c_end <= cursor:
                continue
            if c_start >= end:
                break
            if c_start > cursor:
                out.append((cursor, c_start, all_day))
            cursor = max(cursor, c_end)
        if cursor < end:
            out.append((cursor, end, all_day))
    return out


def merge_slots(spans: Iterable[tuple[datetime, datetime, SlotKind, bool]]) -> tuple[BusySlot, ...]:
    """Merge blocked spans. Busy wins where a busy and a tentative span overlap; touching spans of
    one kind join. Spans are half-open and must be clipped to the window by the caller."""
    items = list(spans)
    busy = _union((s, e, a) for s, e, k, a in items if k is SlotKind.BUSY)
    tentative = _subtract(
        _union((s, e, a) for s, e, k, a in items if k is SlotKind.TENTATIVE), busy
    )
    slots = [BusySlot(start=s, end=e, kind=SlotKind.BUSY, all_day=a) for s, e, a in busy]
    slots += [BusySlot(start=s, end=e, kind=SlotKind.TENTATIVE, all_day=a) for s, e, a in tentative]
    return tuple(sorted(slots, key=lambda slot: (slot.start, slot.end)))


def _gaps(
    start: datetime, end: datetime, blocked: list[_Span], minimum: timedelta
) -> tuple[FreeGap, ...]:
    gaps: list[FreeGap] = []
    cursor = start
    for b_start, b_end, _ in blocked:
        if b_start - cursor >= minimum:
            gaps.append(FreeGap(start=cursor, end=b_start))
        cursor = max(cursor, b_end)
    if end - cursor >= minimum:
        gaps.append(FreeGap(start=cursor, end=end))
    return tuple(gaps)


# --- reading -----------------------------------------------------------------------------------

# A slot counts only while its connection is active at the generation it was projected under, on
# the account that wrote the event, and its provider object's head is still the event it came
# from (migration 023 also deletes a connection's slots when its principal changes).
_VALID = (
    " FROM calendar_slots s JOIN connections c ON c.owner_id = s.owner_id"
    " AND c.connection_id = s.connection_id"
    " JOIN source_events e ON e.owner_id = s.owner_id AND e.event_id = s.event_id"
    " JOIN source_heads h ON h.owner_id = s.owner_id AND h.connection_id = s.connection_id"
    " AND h.provider_id = s.provider_id"
    " WHERE s.owner_id = ? AND s.status <> 'cancelled'"
    " AND c.state = 'active' AND c.generation = s.connection_generation"
    " AND e.provider_principal = c.provider_principal"
)


def check_window(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    """Aware UTC bounds of a non-empty window of at most 31 days."""
    try:
        start, end = ensure_utc(start), ensure_utc(end)  # overflows near year 1 and year 9999
    except (ValueError, AttributeError):
        raise PaError(
            ErrorCategory.INVALID_INPUT, "window bounds must be aware datetimes"
        ) from None
    except OverflowError:
        raise PaError(ErrorCategory.INVALID_INPUT, "window bounds are out of range") from None
    if not (YEAR_MIN <= start.year <= YEAR_MAX and YEAR_MIN <= end.year <= YEAR_MAX):
        raise PaError(ErrorCategory.INVALID_INPUT, "window bounds are out of range")
    if end <= start:
        raise PaError(ErrorCategory.INVALID_INPUT, "window must end after it starts")
    if end - start > MAX_WINDOW:
        raise PaError(ErrorCategory.INVALID_INPUT, f"window is longer than {MAX_WINDOW.days} days")
    return start, end


class CalendarProjection:
    """Read side of `calendar_slots`. Every method takes the trusted context for the owner."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def busy(self, ctx: TrustedContext, start: datetime, end: datetime) -> BusyReport:
        start, end = check_window(start, end)
        with self._db.reader() as conn:
            spans = self._spans(conn, ctx, start, end)
            coverage = self._coverage(conn, ctx, end)
        slots = merge_slots(spans)
        if len(slots) > MAX_SLOTS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many busy slots for one window")
        return BusyReport(window_start=start, window_end=end, slots=slots, coverage=coverage)

    def sync_covers(
        self,
        ctx: TrustedContext,
        end: datetime,
        now: datetime,
        max_age: timedelta = SYNC_MAX_AGE,
    ) -> bool:
        """Whether the owner's calendar was synced well enough that "no busy slot until `end`"
        means free (D6.8).

        Every active calendar connection must have a recorded successful sync (no consecutive
        failure, a complete cursor of the current generation) that is no older than `max_age` and
        whose reach, `SERIES_HORIZON` after it, includes `end`. No connection, a connection that
        never synced, a trip beyond the synced range and a stale sync all answer False."""
        with self._db.reader() as conn:
            connections = conn.execute(
                "SELECT connection_id, generation FROM connections WHERE owner_id = ?"
                " AND provider = ? AND state = ?",
                (ctx.owner_id, CALENDAR_PROVIDER, ConnectionState.ACTIVE.value),
            ).fetchall()
            if not connections:
                return False
            for connection in connections:
                row = conn.execute(
                    "SELECT MAX(s.last_success_at) FROM source_sync_state s JOIN source_cursors k"
                    " ON k.owner_id = s.owner_id AND k.connection_id = s.connection_id"
                    " AND k.query_fingerprint = s.query_fingerprint"
                    " WHERE s.owner_id = ? AND s.connection_id = ? AND s.consecutive_failures = 0"
                    " AND s.last_success_at IS NOT NULL AND k.coverage = 'complete'"
                    " AND k.connection_generation = ?",
                    (ctx.owner_id, connection["connection_id"], connection["generation"]),
                ).fetchone()
                if row is None or row[0] is None:
                    return False
                synced = from_text(row[0])
                if now - synced > max_age or end > synced + SERIES_HORIZON:
                    return False
        return True

    def free(
        self,
        ctx: TrustedContext,
        start: datetime,
        end: datetime,
        min_minutes: int = 30,
        *,
        tentative_blocks: bool = True,
    ) -> FreeReport:
        """Gaps of at least `min_minutes` that no busy slot covers. A tentative slot blocks by
        default (the safe reading); pass `tentative_blocks=False` to treat it as free."""
        start, end = check_window(start, end)
        if not 1 <= min_minutes <= MAX_WINDOW.days * 24 * 60:
            raise PaError(ErrorCategory.INVALID_INPUT, "min_minutes is out of range")
        with self._db.reader() as conn:
            spans = self._spans(conn, ctx, start, end)
            coverage = self._coverage(conn, ctx, end)
        blocking = [s for s in spans if tentative_blocks or s[2] is SlotKind.BUSY]
        union = _union((s, e, a) for s, e, _k, a in blocking)
        return FreeReport(
            window_start=start,
            window_end=end,
            min_minutes=min_minutes,
            gaps=_gaps(start, end, union, timedelta(minutes=min_minutes)),
            coverage=coverage,
        )

    @staticmethod
    def _spans(
        conn: sqlite3.Connection, ctx: TrustedContext, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime, SlotKind, bool]]:
        rows = conn.execute(
            "SELECT s.start_utc, s.end_utc, s.status, s.all_day"
            + _VALID
            + " AND h.event_id = s.event_id AND s.transparency = 'busy'"
            " AND s.start_utc < ? AND s.end_utc > ? ORDER BY s.start_utc, s.end_utc LIMIT ?",
            (ctx.owner_id, to_text(end), to_text(start), _MAX_ROWS + 1),
        ).fetchall()
        if len(rows) > _MAX_ROWS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many calendar slots in the window")
        spans = []
        for r in rows:
            kind = SlotKind.TENTATIVE if r["status"] == "tentative" else SlotKind.BUSY
            spans.append(
                (
                    max(from_text(r["start_utc"]), start),
                    min(from_text(r["end_utc"]), end),
                    kind,
                    bool(r["all_day"]),
                )
            )
        return spans

    @staticmethod
    def _coverage(conn: sqlite3.Connection, ctx: TrustedContext, end: datetime) -> Coverage:
        excluded = conn.execute(
            "SELECT COUNT(DISTINCT s.connection_id) FROM calendar_slots s JOIN connections c"
            " ON c.owner_id = s.owner_id AND c.connection_id = s.connection_id"
            " WHERE s.owner_id = ? AND s.status <> 'cancelled' AND s.transparency = 'busy'"
            " AND (c.state <> 'active' OR c.generation <> s.connection_generation)",
            (ctx.owner_id,),
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*)" + _VALID + " AND h.event_id <> s.event_id", (ctx.owner_id,)
        ).fetchone()[0]
        # Each series counts from its own newest delivery; the window is only as covered as the
        # series that was refreshed longest ago.
        horizon = conn.execute(
            "SELECT MIN(newest) FROM (SELECT MAX(e.observed_at) AS newest"  # noqa: S608 - _VALID is a constant
            + _VALID
            + " AND h.event_id = s.event_id AND s.series_id IS NOT NULL"
            " GROUP BY s.connection_id, s.series_id)",
            (ctx.owner_id,),
        ).fetchone()[0]
        horizon_end = None if horizon is None else from_text(horizon) + SERIES_HORIZON
        recurring = conn.execute(
            "SELECT COUNT(*)"
            + _VALID
            + " AND h.event_id = s.event_id AND s.has_recurrence = 1 AND s.start_utc < ?",
            (ctx.owner_id, to_text(end)),
        ).fetchone()[0]
        return Coverage(
            excluded_connections=excluded,
            pending_updates=pending,
            recurring_series=recurring,
            horizon_end=horizon_end,
            beyond_horizon=horizon_end is not None and end > horizon_end,
        )


__all__ = [
    "CALENDAR_PROVIDER",
    "MAX_SLOTS",
    "MAX_WINDOW",
    "REASON_BEYOND_HORIZON",
    "REASON_CONNECTION_MOVED_ON",
    "REASON_ERASED",
    "REASON_PROJECTED",
    "REASON_RETRACTED",
    "REASON_SUPERSEDED",
    "REASON_UNPROJECTABLE",
    "SERIES_HORIZON",
    "SYNC_MAX_AGE",
    "BusyReport",
    "BusySlot",
    "CalendarProjection",
    "Coverage",
    "FreeGap",
    "FreeReport",
    "SlotKind",
    "check_window",
    "local_day_start",
    "merge_slots",
    "parse_calendar_body",
    "project_event_in",
    "rebuild_stale_in",
]
