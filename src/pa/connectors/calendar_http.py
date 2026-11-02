"""The live `CalendarApi`: read-only Google Calendar `events.list` over httpx (D1.4; D3.4 seam).

One request shape serves every call of a listing: `maxResults`, `showDeleted` and `singleEvents`
are sent on the first page, on every later page and on every incremental request, because the
provider rejects a page token used with different parameters (that rejection is HTTP 400,
`CalendarBadRequest`). The JSON goes through the adapter's own wire models, which ignore the
many fields the adapter does not read.

Failures are typed and never echo a response body: event text can be in it. HTTP 410 is the
sync-token-expired signal, not an error; the runner rebuilds. Nothing is retried here.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import cast
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from pa.connectors.calendar import (
    ID_MAX_CHARS,
    CalendarBadRequest,
    CalendarEvent,
    CalendarEventsPage,
    CalendarSyncTokenExpired,
)
from pa.connectors.google_auth import AccessTokenSource, google_request, map_http_error
from pa.core.models import SYNC_PAGE_MAX_ITEMS, QuarantineReason, RejectedItem
from pa.core.results import ErrorCategory, PaError

CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
_SERVICE = "calendar api"


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _unreadable(problems: int) -> PaError:
    # Only the count: the details quote the offending event text.
    return PaError(
        ErrorCategory.SOURCE_UNAVAILABLE,
        f"calendar page is not a valid listing ({problems} problems)",
    )


def _parse_listing(content: bytes) -> CalendarEventsPage:
    """The listing, with an event that does not parse set aside instead of failing the page.

    One event with a date the strict models refuse used to fail the whole listing, so the
    calendar stopped syncing on it until the event changed (D3.20b B4). An event that still carries
    a usable ID and ETag becomes a content-free rejected item; one without them cannot be named,
    so the page fails as before. `rejected` is filled here and nowhere else: a `rejected` key in
    the response is never read."""
    try:
        document: object = json.loads(content)
    except ValueError:
        raise _unreadable(1) from None
    if not isinstance(document, dict):
        raise _unreadable(1)
    body = cast("dict[str, object]", document)
    raw_items: object = body.get("items", [])
    if not isinstance(raw_items, list):
        raise _unreadable(1)
    try:
        # The page-level fields only; the items are judged one by one below.
        page = CalendarEventsPage.model_validate(
            {k: body[k] for k in ("nextPageToken", "nextSyncToken") if k in body}
        )
    except ValidationError as exc:
        raise _unreadable(len(exc.errors())) from None
    items: list[CalendarEvent] = []
    rejected: list[RejectedItem] = []
    for raw in cast("list[object]", raw_items):
        try:
            items.append(CalendarEvent.model_validate(raw))
        except ValidationError as exc:
            named = _named(raw)
            if named is None:
                raise _unreadable(len(exc.errors())) from None
            rejected.append(named)
    return page.model_copy(update={"items": tuple(items), "rejected": tuple(rejected)})


def _named(raw: object) -> RejectedItem | None:
    """A rejected item for an event that carries a usable ID and ETag, else None."""
    if not isinstance(raw, dict):
        return None
    event = cast("dict[str, object]", raw)
    identity, etag = event.get("id"), event.get("etag")
    if not isinstance(identity, str) or not isinstance(etag, str):
        return None
    try:
        # The same ID rule the adapter applies (letters, digits, `_`, `-`): it keeps reserved
        # prefixes such as `owner_command:` out of a quarantine row too.
        CalendarEvent.model_validate({"id": identity, "etag": etag})
        return RejectedItem(
            provider_id=identity[:ID_MAX_CHARS], revision=etag, reason=QuarantineReason.INVALID_ITEM
        )
    except ValidationError:
        return None


class HttpCalendarApi:
    """Satisfies `CalendarApi`."""

    def __init__(self, tokens: AccessTokenSource, client: httpx.AsyncClient) -> None:
        self._tokens = tokens
        self._client = client

    async def _get(
        self,
        path: str,
        params: list[tuple[str, str]],
        *,
        passthrough: frozenset[int] = frozenset(),
    ) -> httpx.Response:
        token = await self._tokens.access_token()
        response = await google_request(
            self._client,
            _SERVICE,
            "GET",
            f"{CALENDAR_BASE}{path}",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
        if response.status_code == 200 or response.status_code in passthrough:
            return response
        if response.status_code == 401:
            self._tokens.invalidate()  # the next call refreshes; this one is not retried
        raise map_http_error(_SERVICE, response)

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
        params = [
            ("maxResults", str(max_results)),
            ("showDeleted", _bool(show_deleted)),
            ("singleEvents", _bool(single_events)),
        ]
        if time_min is not None:
            # Whole seconds in UTC: the same text on every page of the listing.
            params.append(("timeMin", time_min.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")))
        if sync_token is not None:
            params.append(("syncToken", sync_token))
        if page_token is not None:
            params.append(("pageToken", page_token))
        response = await self._get(
            f"/calendars/{quote(calendar_id, safe='')}/events",
            params,
            passthrough=frozenset({400, 410}),
        )
        if response.status_code == 410:
            raise CalendarSyncTokenExpired
        if response.status_code == 400:
            raise CalendarBadRequest
        return _parse_listing(response.content)

    async def get_calendar_id(self, calendar_id: str = "primary") -> str:
        """The calendar's own ID (the account address for the primary calendar), for a probe to
        hash. Not part of the `CalendarApi` protocol."""
        response = await self._get(f"/calendars/{quote(calendar_id, safe='')}", [])
        try:
            body: object = response.json()
        except ValueError:
            body = None
        identity = body.get("id") if isinstance(body, dict) else None
        if not isinstance(identity, str) or not identity:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "calendar api answered with an unexpected shape"
            )
        return identity
