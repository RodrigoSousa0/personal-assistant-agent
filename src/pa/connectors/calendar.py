"""Read-only Google Calendar adapter over a narrow `CalendarApi` protocol (D3.4; AD-3, H-14).

The adapter turns one calendar's change feed into provider-normalized `StagedEvent`s for
`SyncRunner`. It decides nothing about obligations and never writes to the calendar. Everything
that varies by provider lives in `CalendarApi`, so the live HTTP client (owner-gated) is one
small class that returns the models below; this slice proves the behaviour against
`FakeCalendarApi`.

Identity rules that the rest of the system relies on:

- `provider_id` is the event ID and `revision` is the ETag, which is opaque and never ordered
  lexically (`PROVIDER_ORDERED`: the provider says which revision is current).
- The listing asks the provider to expand recurring series (`singleEvents=true`), so every
  occurrence arrives as its own event and RRULE is never interpreted here. Google allows
  `syncToken` with `singleEvents` as long as every request of the listing repeats the same
  parameters (the fingerprint below covers that). An occurrence, moved or not, is identified by
  the series it belongs to and the slot it replaced (`originalStartTime`), so moving one does not
  change its identity. A master that does arrive (a provider that ignores the parameter) keeps
  its RRULE text in the header.
- `transparency` is the provider's own busy/free choice for the event (`opaque` blocks time,
  `transparent` does not); the header always carries it for a live event.
- A date-only value is never turned into an instant or given a zone.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Protocol

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

from pa.core.canonical import content_hash, payload_hash
from pa.core.clock import UtcDatetime, ZoneKey
from pa.core.ids import BatchId, EventId, new_id
from pa.core.models import (
    SYNC_BATCH_MAX_BYTES,
    SYNC_BATCH_MAX_ITEMS,
    SYNC_PAGE_MAX_ITEMS,
    AnchorProvenance,
    CursorExpired,
    EventKind,
    ProviderPage,
    QuarantineReason,
    RejectedItem,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.sync import DELETE_REJECT_PREFIX, staged_size, with_coverage_gap

CALENDAR_PROVIDER = "google_calendar"
DESCRIPTION_MAX_BYTES = 16 * 1024
SUMMARY_MAX_BYTES = 1024
RECURRENCE_MAX_LINES = 20
RECURRENCE_LINE_MAX_CHARS = 512
# Years the assistant can plan around. An invite dated outside them (year 0001 or 9999) is set
# aside as an invalid item instead of being stored: the projection could not place it, and the
# date arithmetic of any later reader would overflow. The same bounds as the calendar projection.
YEAR_MIN = 1970
YEAR_MAX = 2200
# How far back a rebuild lists. The first listing expands recurring series (`singleEvents=true`),
# so without a bound it covers the whole history: a long-lived calendar outgrows the batch cap,
# the batch is abandoned and the next run fetches all of it again (D3.20b S2). Changes made later
# arrive through the sync token the bounded listing issues.
REBUILD_WINDOW = timedelta(days=90)


class CalendarSyncTokenExpired(Exception):
    """The provider no longer accepts the sync token (HTTP 410 Gone)."""


class CalendarBadRequest(Exception):
    """The provider rejected the request (HTTP 400), for example a page token that is used with
    parameters different from the ones that produced it."""


# Strict shapes, not `fromisoformat`: it accepts any separator character (a newline, a bidi
# override) and compact or week forms, and these strings end up in the body header verbatim.
# `[0-9]` and `fullmatch` because `\d` matches non-ASCII digits and `$` matches before a newline.
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_INSTANT_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})"
)
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
ID_MAX_CHARS = 1024


def _check_instant_text(value: str) -> str:
    if _INSTANT_RE.fullmatch(value) is None:
        raise ValueError("dateTime must be RFC 3339 with an explicit UTC offset")
    datetime.fromisoformat(value)  # also rejects impossible dates and offsets
    return value


def _check_date_text(value: str) -> str:
    if _DATE_RE.fullmatch(value) is None:
        raise ValueError("date must be YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def _check_event_id(value: str) -> str:
    # Event IDs become provider IDs and occurrence keys. Letters, digits, `_` and `-` cover the
    # provider's own IDs and keep reserved prefixes such as `owner_command:` out.
    if _SAFE_ID_RE.fullmatch(value) is None:
        raise ValueError("event id may only use letters, digits, underscore and hyphen")
    return value


CalendarEventId = Annotated[
    str, Field(min_length=1, max_length=ID_MAX_CHARS), AfterValidator(_check_event_id)
]


def _updated_or_unknown(value: object) -> object:
    """The `updated` stamp, or None when it lies outside `YEAR_MIN`..`YEAR_MAX`.

    A stamp of year 0001 or 9999 with an offset cannot be converted to UTC (the conversion raises
    `OverflowError`, which no validator turns into a validation error), so one such event used to
    fail the whole page. The stamp is only the revision's time, so out of range means unknown. A
    malformed text still goes on to the field's own validation and is rejected there."""
    parsed: datetime
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return value
    else:
        return value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return value  # a naive stamp is the field's error to report
    if not YEAR_MIN <= parsed.year <= YEAR_MAX:
        return None
    try:
        in_utc = parsed.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("the updated stamp cannot be converted to UTC") from exc
    return in_utc if YEAR_MIN <= in_utc.year <= YEAR_MAX else None


class _Wire(BaseModel):
    """Mirrors the REST resource: camelCase on the wire, snake_case here. Fields the adapter
    does not read (kind, creator, attendees, htmlLink, ...) are ignored, not errors."""

    model_config = ConfigDict(
        frozen=True, extra="ignore", alias_generator=to_camel, populate_by_name=True
    )


class CalendarTime(_Wire):
    """`start`, `end` or `originalStartTime`: a dated instant with an optional zone name, or a
    date alone. The text is kept as the provider wrote it."""

    date_time: Annotated[str, AfterValidator(_check_instant_text)] | None = None
    date: Annotated[str, AfterValidator(_check_date_text)] | None = None
    time_zone: ZoneKey | None = None

    @model_validator(mode="after")
    def _one_form(self) -> CalendarTime:
        if (self.date_time is None) == (self.date is None):
            raise ValueError("a calendar time has dateTime or date, not both and not neither")
        if self.date is not None and self.time_zone is not None:
            raise ValueError("a date-only value has no time zone")
        return self

    @property
    def as_written(self) -> str:
        return self.date_time if self.date_time is not None else str(self.date)


class CalendarPerson(_Wire):
    """An organizer or attendee. Only the provider's own `self` flag is read (true when the
    person is the calendar's owner); the address is neither stored nor needed (H1)."""

    is_self: bool = Field(default=False, alias="self")


class CalendarEvent(_Wire):
    """The subset of an events resource that this adapter reads. A cancelled tombstone may carry
    little more than `id`, `etag` and `status`, so everything else is optional."""

    id: CalendarEventId
    etag: Annotated[str, Field(min_length=1, max_length=ID_MAX_CHARS)]
    status: str = "confirmed"
    summary: str | None = None
    description: str | None = None
    start: CalendarTime | None = None
    end: CalendarTime | None = None
    recurrence: tuple[str, ...] = ()
    transparency: str = "opaque"
    recurring_event_id: CalendarEventId | None = None
    original_start_time: CalendarTime | None = None
    organizer: CalendarPerson | None = None
    attendees: tuple[CalendarPerson, ...] = ()
    updated: Annotated[UtcDatetime | None, BeforeValidator(_updated_or_unknown)] = None


class CalendarEventsPage(_Wire):
    """One `events.list` response. `next_sync_token` appears only on the last page.

    `rejected` is not a provider field: the live client fills it with events that carried an ID and
    an ETag but did not parse, so one of them cannot fail the page (D3.20b B4). It is built in code
    from identifiers only; the client never reads it from the response."""

    items: tuple[CalendarEvent, ...] = ()
    next_page_token: str | None = None
    next_sync_token: str | None = None
    rejected: tuple[RejectedItem, ...] = ()


class CalendarApi(Protocol):
    """The one read the adapter needs. A page request repeats the parameters of the first
    request of its listing; the provider rejects a page token used with other parameters."""

    async def list_events(
        self,
        calendar_id: str,
        *,
        sync_token: str | None,
        page_token: str | None,
        show_deleted: bool = True,
        single_events: bool = False,
        max_results: int = SYNC_PAGE_MAX_ITEMS,
        time_min: datetime | None = None,
    ) -> CalendarEventsPage:
        """Raises `CalendarSyncTokenExpired` for HTTP 410 and `CalendarBadRequest` for 400. A
        400 on a request that carries a sync token is read as an expired token. `time_min` bounds
        a listing from below by the event's end; the provider refuses it with a sync token, and
        every page of one listing must repeat it."""
        ...


_STATUSES = frozenset({"confirmed", "tentative", "cancelled"})


class _UnusableEvent(Exception):
    """One event cannot be turned into a source event. Internal: `fetch_page` sets the event aside
    as a rejected item. Carries no text, because the cause can be the event's own."""


class CalendarAdapter:
    """Satisfies `SourceAdapter` for one calendar of one connection."""

    provider = CALENDAR_PROVIDER

    def __init__(
        self,
        api: CalendarApi,
        calendar_id: str,
        *,
        principal: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        batch_max_items: int = SYNC_BATCH_MAX_ITEMS,
        batch_max_bytes: int = SYNC_BATCH_MAX_BYTES,
    ) -> None:
        if batch_max_items < 1:
            raise ValueError("batch_max_items must be at least 1")
        if batch_max_bytes < 1:
            raise ValueError("batch_max_bytes must be at least 1")
        self.batch_max_items = batch_max_items
        self.batch_max_bytes = batch_max_bytes
        if not calendar_id:
            raise ValueError("calendar_id is required")
        if not principal:
            raise ValueError("principal is required")
        self._api = api
        self._calendar_id = calendar_id
        self._principal = principal
        self._now = now
        # Page tokens that empty middle pages of the current batch handed out. A provider that
        # keeps answering "nothing here, ask again" must not keep a batch (and a run) alive.
        self._empty_tokens: tuple[BatchId, set[str]] | None = None

    def query_fingerprint(self) -> str:
        # `single_events` is part of the query: expanded instances are a different stream from
        # masters, so a cursor from the other shape must rebuild.
        return payload_hash(
            {
                "provider": CALENDAR_PROVIDER,
                "calendar_id": self._calendar_id,
                "single_events": True,
            }
        )

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        # A rebuild is bounded; an incremental listing may not be. The bound is read from the batch,
        # which every page of the listing shares, and not from the clock: a bound that moved
        # between pages would be "other parameters" to the provider and fail the page token.
        time_min = batch.created_at.astimezone(UTC) - REBUILD_WINDOW if token is None else None
        try:
            response = await self._api.list_events(
                self._calendar_id,
                sync_token=token,
                page_token=page,
                show_deleted=True,
                single_events=True,
                max_results=SYNC_PAGE_MAX_ITEMS,
                time_min=time_min,
            )
        except CalendarSyncTokenExpired:
            return CursorExpired(provider_status=410)
        except CalendarBadRequest:
            if token is None:
                raise  # a first listing or a page token: nothing to expire, the request is wrong
            # Google answers a sync token it no longer accepts (or one used with other parameters)
            # with 400 as well as 410. Treated as a failure it pinned the staged page until the
            # 24-hour age-out; the token is the only thing that can be wrong here, so rebuild
            # (D3.20b N4).
            return CursorExpired(provider_status=400)
        self._bound_empty_pages(batch.batch_id, page, response)
        observed_at = self._now()
        try:
            items: list[StagedEvent] = []
            # Events the client could not parse arrive already rejected; the rest are judged here.
            rejected: list[RejectedItem] = list(response.rejected)
            for event in response.items:
                try:
                    if not _years_in_range(event):
                        raise _UnusableEvent
                    items.append(self._normalize(batch, event, observed_at))
                except (_UnusableEvent, ValidationError, ValueError, OverflowError):
                    # Identifiers only: the quarantine never stores event text. One poison event
                    # (unknown status, an exception without its slot, a date out of range) is
                    # set aside instead of stopping the calendar (D3.20b B4).
                    rejected.append(
                        rejected_event(event.id, event.etag, deleted=event.status == "cancelled")
                    )
            flagged = tuple(rejected)
            if token is None:
                # A rebuild over the item or byte cap is abandoned and repeats every run, because
                # only an incremental batch hands over to a rebuild. The sync token comes with the
                # last page, so listing goes on; what does not fit is left out and one coverage-gap
                # row records it. shortcut: listing order, not newest first (the API has no order
                # without a `timeMax` the HTTP client does not send), upgrade with that parameter.
                room = max(self.batch_max_items - batch.staged_items, 0)
                capped = len(items) > room
                items = items[:room]
                used = batch.staged_bytes
                kept: list[StagedEvent] = []
                for item in items:
                    size = staged_size(item.body, item.event)
                    if used + size > self.batch_max_bytes:
                        capped = True
                        break
                    used += size
                    kept.append(item)
                items = kept
                if capped:
                    flagged = with_coverage_gap(flagged)
            return ProviderPage(
                items=tuple(items),
                next_page=response.next_page_token,
                final_token=response.next_sync_token,
                rejected=flagged,
            )
        except ValidationError as exc:
            # The provider's own content is not echoed: it may carry event text.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"calendar page is not a valid listing ({len(exc.errors())} problems)",
            ) from None

    def _bound_empty_pages(
        self, batch_id: BatchId, requested: str | None, response: CalendarEventsPage
    ) -> None:
        next_page = response.next_page_token
        if response.items or next_page is None:
            self._empty_tokens = None
            return
        if next_page == requested:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "calendar keeps repeating one page")
        if self._empty_tokens is None or self._empty_tokens[0] != batch_id:
            self._empty_tokens = (batch_id, set())
        seen = self._empty_tokens[1]
        if next_page in seen:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "calendar keeps repeating empty pages")
        seen.add(next_page)

    def _normalize(
        self, batch: SyncBatch, event: CalendarEvent, observed_at: datetime
    ) -> StagedEvent:
        if event.status not in _STATUSES:
            raise _UnusableEvent
        body = render_body(event)
        if event.updated is None:
            anchor = TemporalAnchor(
                precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
            )
        else:
            anchor = TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=event.updated,
                # The author's zone is unknown: the event's own start zone is where the event
                # happens, not where it was edited. That zone stays in the body header.
            )
        source_event = SourceEvent(
            event_id=EventId(new_id("evt")),
            owner_id=batch.owner_id,
            connection_id=batch.connection_id,
            connection_generation=batch.connection_generation,
            provider_id=event.id,
            revision=event.etag,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.CALENDAR_CHANGE,
            provider_principal=self._principal,
            resource_id=self._calendar_id,
            occurrence_key=self._occurrence_key(event),
            source_revision_at=event.updated,
            anchor=anchor,
            observed_at=observed_at,
            content_hash=content_hash(body),
        )
        return StagedEvent(event=source_event, body=body)

    def _occurrence_key(self, event: CalendarEvent) -> str:
        if event.recurring_event_id is None:
            return f"{self._calendar_id}|{event.id}|"
        if event.original_start_time is None:
            # Without the replaced slot an exception has no identity; inventing one would merge
            # or split occurrences silently.
            raise _UnusableEvent
        return (
            f"{self._calendar_id}|{event.recurring_event_id}|{event.original_start_time.as_written}"
        )


def rejected_event(event_id: str, etag: str, *, deleted: bool) -> RejectedItem:
    """An event set aside: identifiers and a reason, never text. A cancelled event (a tombstone)
    that could not be read is a delete that was not applied, so its revision says so and the
    status can tell the owner; any other event is simply unreadable."""
    return RejectedItem(
        provider_id=event_id,
        revision=f"{DELETE_REJECT_PREFIX}{etag}" if deleted else etag,
        reason=QuarantineReason.INVALID_ITEM,
    )


def _years_in_range(event: CalendarEvent) -> bool:
    """Every date the event carries is within `YEAR_MIN`..`YEAR_MAX` (the text is validated, so
    its first four characters are the year)."""
    return all(
        YEAR_MIN <= int(moment.as_written[:4]) <= YEAR_MAX
        for moment in (event.start, event.end, event.original_start_time)
        if moment is not None
    )


def _one_line(text: str, max_bytes: int) -> str:
    """Collapse line breaks so event text can never start a header line of its own."""
    return _cap_bytes(" ".join(text.split()), max_bytes, "summary", " ")


def _cap_bytes(text: str, max_bytes: int, label: str, separator: str = "\n") -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    kept = raw[:max_bytes].decode("utf-8", errors="ignore")
    return f"{kept}{separator}[{label} truncated at {max_bytes} bytes]"


def render_body(event: CalendarEvent) -> str:
    """A deterministic, line-based header, a blank line, then the event's own text.

    Header values come from validated fields or are reduced to one line, so text written by an
    event's author (summary, description, RRULE) cannot add or change a header line. A
    cancellation keeps its header but has no text."""
    header = [f"status: {event.status}"]
    if event.start is not None:
        header.append(f"start: {event.start.as_written}")
    if event.end is not None:
        header.append(f"end: {event.end.as_written}")
        if event.end.date is not None:
            header.append("end_exclusive: true")  # the provider's all-day end is the next day
    if event.start is not None:
        header.append(f"zone: {event.start.time_zone or 'none'}")
        all_day = event.start.date is not None
        header.append(f"all_day: {'true' if all_day else 'false'}")
        header.append(
            f"precision: {(TemporalPrecision.DATE if all_day else TemporalPrecision.INSTANT).value}"
        )
    # Who wrote the title (H1): an event the owner did not organize, or one with other attendees,
    # carries words a third party could have chosen. Anything but the provider's explicit
    # `self: true` on the organizer counts as "not the owner".
    header.append(
        f"organizer_self: {'true' if event.organizer and event.organizer.is_self else 'false'}"
    )
    header.append(
        f"other_attendees: {'true' if any(not a.is_self for a in event.attendees) else 'false'}"
    )
    if event.status != "cancelled":
        # Only the provider's exact "transparent" frees the time; any other value blocks it.
        header.append(
            f"transparency: {'transparent' if event.transparency == 'transparent' else 'opaque'}"
        )
    for line in event.recurrence[:RECURRENCE_MAX_LINES]:
        header.append(f"recurrence: {' '.join(line.split())[:RECURRENCE_LINE_MAX_CHARS]}")
    if len(event.recurrence) > RECURRENCE_MAX_LINES:
        header.append(f"recurrence: [{len(event.recurrence) - RECURRENCE_MAX_LINES} more omitted]")
    if event.recurring_event_id is not None:
        header.append(f"recurring_event_id: {' '.join(event.recurring_event_id.split())}")
    if event.original_start_time is not None:
        header.append(f"original_start: {event.original_start_time.as_written}")
    if event.status == "cancelled":
        return "\n".join(header) + "\n"
    text = [
        "",
        f"summary: {_one_line(event.summary or '', SUMMARY_MAX_BYTES)}",
        "description:",
        _cap_bytes(event.description or "", DESCRIPTION_MAX_BYTES, "description"),
    ]
    return "\n".join([*header, *text]) + "\n"
