"""An in-memory Calendar API for tests (synthetic data only, no network).

It behaves like the parts of `events.list` the adapter depends on:

- a listing without a sync token returns every event, and the last page carries
  `next_sync_token`; a listing with a token returns only what changed since that token;
- a page token belongs to the exact parameters of the listing that issued it, and is rejected
  with `CalendarBadRequest` when another request presents it with different ones;
- an expired token (or all tokens, after `expire_sync_tokens`) raises `CalendarSyncTokenExpired`;
- every change gets a new ETag, and a deleted event stays as a `cancelled` tombstone.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from pa.connectors.calendar import (
    CalendarBadRequest,
    CalendarEvent,
    CalendarEventsPage,
    CalendarSyncTokenExpired,
    CalendarTime,
)

FAKE_UPDATED = datetime(2026, 10, 20, 9, tzinfo=UTC)


def timed(date_time: str, zone: str | None = None) -> CalendarTime:
    return CalendarTime(date_time=date_time, time_zone=zone)


def all_day(day: str) -> CalendarTime:
    return CalendarTime(date=day)


@dataclass(frozen=True, slots=True)
class _Listing:
    calendar_id: str
    sync_token: str | None
    show_deleted: bool
    single_events: bool
    max_results: int


@dataclass(frozen=True, slots=True)
class _Cursor:
    listing: _Listing
    events: tuple[CalendarEvent, ...]
    offset: int
    next_sync_token: str


@dataclass(frozen=True, slots=True)
class ListCall:
    calendar_id: str
    sync_token: str | None
    page_token: str | None
    show_deleted: bool
    single_events: bool
    max_results: int


class FakeCalendarApi:
    """Satisfies `CalendarApi` for one calendar. `calls` records every request."""

    def __init__(
        self,
        calendar_id: str = "cal_main",
        *,
        page_size: int = 2,
        on_list: Callable[[ListCall], None] | None = None,
    ) -> None:
        self.calendar_id = calendar_id
        self.page_size = page_size
        self.on_list = on_list
        self.calls: list[ListCall] = []
        self._events: dict[str, CalendarEvent] = {}
        self._changed_at: dict[str, int] = {}
        self._version = 0
        self._etags = 0
        self._cursors: dict[str, _Cursor] = {}
        self._expire_all_before: int | None = None
        # Test hook: scripted responses replace paging, to model a misbehaving provider.
        self.scripted_pages: dict[str | None, CalendarEventsPage] | None = None

    # --- calendar content --------------------------------------------------------------------

    def put(self, event: CalendarEvent) -> CalendarEvent:
        """Create or replace an event; the fake assigns the new ETag, like the provider."""
        self._etags += 1
        stored = event.model_copy(update={"etag": f'"etag-{self._etags}"'})
        self._version += 1
        self._events[stored.id] = stored
        self._changed_at[stored.id] = self._version
        return stored

    def edit(self, event_id: str, **changes: object) -> CalendarEvent:
        return self.put(self._events[event_id].model_copy(update=changes))

    def cancel(self, event_id: str) -> CalendarEvent:
        """Delete as the provider reports it: a tombstone, with the text gone."""
        current = self._events[event_id]
        return self.put(
            CalendarEvent(
                id=current.id,
                etag="pending",
                status="cancelled",
                recurring_event_id=current.recurring_event_id,
                original_start_time=current.original_start_time,
            )
        )

    def get(self, event_id: str) -> CalendarEvent:
        return self._events[event_id]

    def put_all(self, events: Iterable[CalendarEvent]) -> None:
        for event in events:
            self.put(event)

    def expire_sync_tokens(self) -> None:
        """Every token issued so far now fails with 410; new listings issue fresh ones."""
        self._expire_all_before = self._version + 1

    # --- the API -----------------------------------------------------------------------------

    async def list_events(
        self,
        calendar_id: str,
        *,
        sync_token: str | None,
        page_token: str | None,
        show_deleted: bool = True,
        single_events: bool = False,
        max_results: int = 100,
    ) -> CalendarEventsPage:
        call = ListCall(
            calendar_id, sync_token, page_token, show_deleted, single_events, max_results
        )
        self.calls.append(call)
        if self.on_list is not None:
            self.on_list(call)
        if self.scripted_pages is not None:
            return self.scripted_pages[page_token]
        listing = _Listing(calendar_id, sync_token, show_deleted, single_events, max_results)
        if page_token is not None:
            cursor = self._cursors.get(page_token)
            if cursor is None:
                raise CalendarBadRequest("unknown page token")
            if cursor.listing != listing:
                raise CalendarBadRequest("page token used with different parameters")
        else:
            cursor = self._begin(listing)
        size = min(self.page_size, max_results)
        page = cursor.events[cursor.offset : cursor.offset + size]
        end = cursor.offset + size
        if end < len(cursor.events):
            token = f"page-{len(self._cursors) + 1}"
            self._cursors[token] = _Cursor(listing, cursor.events, end, cursor.next_sync_token)
            return CalendarEventsPage(items=page, next_page_token=token)
        return CalendarEventsPage(items=page, next_sync_token=cursor.next_sync_token)

    def _begin(self, listing: _Listing) -> _Cursor:
        if listing.calendar_id != self.calendar_id:
            raise CalendarBadRequest("unknown calendar")
        since = 0
        if listing.sync_token is not None:
            since = self._parse_token(listing.sync_token)
        changed = [
            event
            for event_id, event in self._events.items()
            if self._changed_at[event_id] > since
            and (
                listing.sync_token is not None
                or listing.show_deleted
                or event.status != "cancelled"
            )
        ]
        issued = f"sync-{self._version}-{self._expire_all_before or 0}"
        return _Cursor(listing, tuple(changed), 0, issued)

    def _parse_token(self, token: str) -> int:
        try:
            _, version, epoch = token.split("-")
            version_number, epoch_number = int(version), int(epoch)
        except ValueError:
            raise CalendarBadRequest("malformed sync token") from None
        if (self._expire_all_before or 0) > epoch_number:
            raise CalendarSyncTokenExpired(token)
        return version_number
