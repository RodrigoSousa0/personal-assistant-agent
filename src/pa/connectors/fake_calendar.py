"""An in-memory Calendar API for tests (synthetic data only, no network).

It behaves like the parts of `events.list` the adapter depends on:

- a listing without a sync token returns every event, and the last page carries
  `next_sync_token`; a listing with a token returns only what changed since that token;
- a page token belongs to the exact parameters of the listing that issued it, and is rejected
  with `CalendarBadRequest` when another request presents it with different ones;
- an expired token (or all tokens, after `expire_sync_tokens`) raises `CalendarSyncTokenExpired`;
- every change gets a new ETag, and a deleted event stays as a `cancelled` tombstone;
- with `single_events=True` a recurring master is replaced by its occurrences, as the provider
  does: one event per occurrence with `recurringEventId` and `originalStartTime`, no `recurrence`,
  an id built from the master and the original start, and a stored exception with the same
  original start taking the place of the generated occurrence. Only `FREQ=DAILY|WEEKLY` with
  `INTERVAL` and `COUNT` is understood; a series without `COUNT` is cut at `unbounded_instances`
  (the real provider's own limit is not documented, so the consumer must not rely on one).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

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
    time_min: datetime | None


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
    time_min: datetime | None = None


class FakeCalendarApi:
    """Satisfies `CalendarApi` for one calendar. `calls` records every request."""

    def __init__(
        self,
        calendar_id: str = "cal_main",
        *,
        page_size: int = 2,
        on_list: Callable[[ListCall], None] | None = None,
        unbounded_instances: int = 120,
        expand_series: bool = True,
    ) -> None:
        self.calendar_id = calendar_id
        self.unbounded_instances = unbounded_instances
        # False models a provider that ignores `singleEvents` and still lists masters.
        self.expand_series = expand_series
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
        time_min: datetime | None = None,
    ) -> CalendarEventsPage:
        call = ListCall(
            calendar_id, sync_token, page_token, show_deleted, single_events, max_results, time_min
        )
        self.calls.append(call)
        if self.on_list is not None:
            self.on_list(call)
        if self.scripted_pages is not None:
            return self.scripted_pages[page_token]
        listing = _Listing(
            calendar_id, sync_token, show_deleted, single_events, max_results, time_min
        )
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
            if listing.time_min is not None:
                # The provider: "timeMin ... cannot be used together with syncToken".
                raise CalendarBadRequest("a time bound cannot be used with a sync token")
            since = self._parse_token(listing.sync_token)
        source = self._expanded() if listing.single_events and self.expand_series else self._plain()
        changed = [
            event
            for event_id, (event, changed_at) in source.items()
            if changed_at > since
            and _ends_after(event, listing.time_min)
            and (
                listing.sync_token is not None
                or listing.show_deleted
                or event.status != "cancelled"
            )
        ]
        issued = f"sync-{self._version}-{self._expire_all_before or 0}"
        return _Cursor(listing, tuple(changed), 0, issued)

    def _plain(self) -> dict[str, tuple[CalendarEvent, int]]:
        return {i: (e, self._changed_at[i]) for i, e in self._events.items()}

    def _expanded(self) -> dict[str, tuple[CalendarEvent, int]]:
        """What the provider lists with `singleEvents=true`: masters become occurrences."""
        taken = {
            (e.recurring_event_id, _slot_key(e.original_start_time))
            for e in self._events.values()
            if e.recurring_event_id is not None and e.original_start_time is not None
        }
        out: dict[str, tuple[CalendarEvent, int]] = {}
        for event_id, event in self._events.items():
            is_master = bool(event.recurrence) and event.recurring_event_id is None
            if not is_master or event.status == "cancelled":
                out[event_id] = (event, self._changed_at[event_id])
                continue
            for instance in self._occurrences(event):
                if (event.id, _slot_key(instance.original_start_time)) not in taken:
                    out[instance.id] = (instance, self._changed_at[event_id])
        return out

    def _occurrences(self, master: CalendarEvent) -> list[CalendarEvent]:
        rule = next((r for r in master.recurrence if r.startswith("RRULE:")), "")
        parts = dict(p.split("=", 1) for p in rule.removeprefix("RRULE:").split(";") if "=" in p)
        days = {"DAILY": 1, "WEEKLY": 7}.get(parts.get("FREQ", ""), 0)
        step = days * int(parts.get("INTERVAL", "1"))
        if master.start is None or master.end is None or step == 0:
            return []
        count = int(parts["COUNT"]) if "COUNT" in parts else self.unbounded_instances
        start, end = master.start, master.end
        out = []
        for n in range(count):
            delta = timedelta(days=step * n)
            moved_start, moved_end = _shift(start, delta), _shift(end, delta)
            out.append(
                master.model_copy(
                    update={
                        "id": f"{master.id}_{_stamp(moved_start)}",
                        "etag": f"{master.etag}#{n}",
                        "recurrence": (),
                        "recurring_event_id": master.id,
                        "original_start_time": moved_start,
                        "start": moved_start,
                        "end": moved_end,
                    }
                )
            )
        return out

    def _parse_token(self, token: str) -> int:
        try:
            _, version, epoch = token.split("-")
            version_number, epoch_number = int(version), int(epoch)
        except ValueError:
            raise CalendarBadRequest("malformed sync token") from None
        if (self._expire_all_before or 0) > epoch_number:
            raise CalendarSyncTokenExpired(token)
        return version_number


def _ends_after(event: CalendarEvent, bound: datetime | None) -> bool:
    """The provider's `timeMin`: the event's end is after the bound. A tombstone has no end and
    is kept, as the provider keeps what it cannot place."""
    if bound is None or event.end is None:
        return True
    if event.end.date is not None:
        end = datetime.fromisoformat(event.end.date).replace(tzinfo=UTC)
    else:
        end = datetime.fromisoformat(event.end.as_written)
    return end > bound


def _shift(value: CalendarTime, delta: timedelta) -> CalendarTime:
    """Move an occurrence by whole days the way the provider does: a zoned event keeps its wall
    time across a daylight-saving change (its offset changes), a zoneless one keeps its offset."""
    if value.date is not None:
        return CalendarTime(date=(date.fromisoformat(value.date) + delta).isoformat())
    moved = datetime.fromisoformat(value.as_written)
    if value.time_zone is not None:
        zone = ZoneInfo(value.time_zone)
        wall = moved.astimezone(zone).replace(tzinfo=None) + delta
        return CalendarTime(
            date_time=wall.replace(tzinfo=zone).isoformat(), time_zone=value.time_zone
        )
    return CalendarTime(date_time=(moved + delta).isoformat(), time_zone=value.time_zone)


def _stamp(value: CalendarTime) -> str:
    """The id suffix the provider derives from an occurrence's original start."""
    if value.date is not None:
        return value.date.replace("-", "")
    return datetime.fromisoformat(value.as_written).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _slot_key(value: CalendarTime | None) -> str:
    """An occurrence slot compared by instant (or date), not by the text's offset."""
    if value is None:
        return ""
    if value.date is not None:
        return value.date
    return datetime.fromisoformat(value.as_written).astimezone(UTC).isoformat()
