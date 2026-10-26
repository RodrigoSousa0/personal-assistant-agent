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

from urllib.parse import quote

import httpx
from pydantic import ValidationError

from pa.connectors.calendar import (
    CalendarBadRequest,
    CalendarEventsPage,
    CalendarSyncTokenExpired,
)
from pa.connectors.google_auth import AccessTokenSource, google_request, map_http_error
from pa.core.models import SYNC_PAGE_MAX_ITEMS
from pa.core.results import ErrorCategory, PaError

CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
_SERVICE = "calendar api"


def _bool(value: bool) -> str:
    return "true" if value else "false"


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
    ) -> CalendarEventsPage:
        params = [
            ("maxResults", str(max_results)),
            ("showDeleted", _bool(show_deleted)),
            ("singleEvents", _bool(single_events)),
        ]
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
        try:
            return CalendarEventsPage.model_validate_json(response.content)
        except ValidationError as exc:
            # Only the count: the details quote the offending event text.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"calendar page is not a valid listing ({len(exc.errors())} problems)",
            ) from None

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
