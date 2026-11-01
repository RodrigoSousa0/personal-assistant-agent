"""The live Google Calendar writer for the move, create and delete capabilities (D4.15, S0b).

This is the only code that changes a calendar. It satisfies the same adapter protocol as
`FakeCalendar` (`execute`, `lookup`, `readback`), so the outbox, the receipt check and the
reconciler treat it exactly like the fake. The request shapes are fixed here and nowhere else:

- move: `PATCH /calendars/{calendar}/events/{event}?sendUpdates=none`, `If-Match: <etag>`, a body
  of `start` and `end` only. HTTP 412 is a stale preview: `KnownNotSent(stale=True)`.
- create: `POST /calendars/{calendar}/events?sendUpdates=none`, a body of `id`, `summary`, `start`
  and `end` only: no attendees, conference data, reminders or description. The `id` is chosen by
  code, so HTTP 409 means the event exists, and it counts as ours only if title and times match.
- delete: `DELETE /calendars/{calendar}/events/{event}?sendUpdates=none`, `If-Match: <etag>`, no
  body. HTTP 412 is a stale preview (`KnownNotSent(stale=True)`); 404 and 410 are "already gone",
  also `KnownNotSent`, because this request removed nothing. `events.delete` accepts the
  `calendar.events.owned` scope already requested for create and move, and honours `If-Match`
  (Google Calendar API reference, Events: delete; "Conditional modification"). Reconciling a
  delete whose answer was lost finds no record (`lookup` returns nothing): an event that is gone
  does not say who removed it, so that action stays unknown for the owner to judge.

Outcomes follow plan 24.2. A 4xx answer, or a failure before a connection existed, is
`KnownNotSent`: nothing changed. A timeout, a reset or a 5xx after the request left is an
unknown outcome and raises `PaError(unknown_after_dispatch)`; the outbox never repeats it, and
`lookup` reads the event by ID so `reconcile` can confirm it from one matching record. There are
no retries anywhere here: no transport retries and no loops.

The host is `www.googleapis.com` (the shared allow-list); no redirect is followed. No error,
message or log line carries a response body, because event text can be in it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast
from urllib.parse import quote

import httpx

from pa.actions.adapters import (
    AdapterAck,
    CalendarEvent,
    KnownNotSent,
    effect_content_hash,
    provider_content_hash,
)
from pa.actions.calendar_events import (
    CreateRequest,
    in_band,
    is_event_id,
    parse_create,
    parse_delete,
)
from pa.connectors.calendar import CALENDAR_PROVIDER
from pa.connectors.calendar_http import CALENDAR_BASE
from pa.connectors.google_auth import (
    ACCEPTED_SCOPES,
    ALLOWED_HOSTS,
    GRANTED_SCOPES_KEY,
    PRINCIPAL_KEY,
    READ_SCOPES,
    REFRESH_TOKEN_KEY,
    TOKEN_URL,
    calendar_writes_granted,
    client_credentials,
    map_http_error,
    parse_token_reply,
    scopes_of,
    token_failure,
)
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import (
    ActionPayload,
    CapabilityId,
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.ops.secrets import SecretStore

_SERVICE = "calendar api"
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_EXPIRY_MARGIN = timedelta(seconds=60)
# What the owner is told when no write scope is stored (also what `pa doctor` will say).
NO_WRITE_SCOPE_REPLY = (
    "John AI cannot change your calendar yet: the Google consent does not include calendar "
    "changes. Run `john google consent` on the computer where John AI runs to grant it."
)
ACCOUNT_CHANGED_REPLY = (
    "John AI turned calendar changes off: the Google account is not the one it was set up "
    "with. Run `john google consent` to set it up again."
)
NO_WRITE_SCOPE_REPLY_PT = (
    "O John AI ainda não pode alterar o teu calendário: o consentimento da Google não inclui "
    "alterações ao calendário. Corre `john google consent` no computador onde o John AI corre "
    "para o dar."
)
# Failures before a connection existed: nothing reached Google.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

PayloadOf = Callable[[str], ActionPayload | None]
"""The stored payload of an action, by action ID, for `lookup` after a restart."""


def _unknown(reason: str) -> PaError:
    return PaError(ErrorCategory.UNKNOWN_AFTER_DISPATCH, reason)


# --- one synchronous client shape -----------------------------------------------------------


def _guard_request(request: httpx.Request) -> None:
    """Refuse any request that is not TLS to an allow-listed Google host, before it is sent."""
    if request.url.scheme != "https" or request.url.host not in ALLOWED_HOSTS:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "request host is not on the Google allow-list"
        )


def require_guarded_client(client: httpx.Client) -> None:
    """Refuse any client that `build_google_sync_client` did not make (or that was changed
    after): one that follows redirects, reads proxy variables or lacks the host guard could carry
    a bearer token to a host that is not Google's."""
    if (
        client.follow_redirects
        or client.trust_env
        or _guard_request not in client.event_hooks["request"]
    ):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "the calendar writer needs the guarded Google client"
        )


def build_google_sync_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """The client the writer and its token source use: allow-listed hosts, no redirects, no
    proxy variables, bounded timeouts, and no transport retries (httpx's default is none).
    `transport` is the offline test seam."""
    return httpx.Client(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=_TIMEOUT,
        event_hooks={"request": [_guard_request]},
    )


# --- tokens -----------------------------------------------------------


class SyncAccessTokens(Protocol):
    def access_token(self) -> str: ...

    def invalidate(self) -> None: ...

    def problem(self) -> str | None:
        """Why no token can be had right now, as owner-facing text, or None. For health."""
        ...


def _same_account(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return bool(a.strip()) and a.strip().casefold() == b.strip().casefold()


class SyncGoogleTokens:
    """Refreshes an access token for the writer, in memory only.

    The effect adapter protocol is synchronous (the outbox calls it from a worker thread), so
    this repeats the refresh of `GoogleTokenSource` over a synchronous client. It checks the
    stored grant before every token it hands out and refuses unless a calendar write scope is
    in it: a consent that was replaced or narrowed after start-up takes effect on the next write.

    It also compares the stored account with the one it was configured for (the verified
    principal of the consent, read when it was built unless one is given), before every token. The
    keyring holds one credential under fixed names, so another account's consent would otherwise
    be used for writes the owner approved against the first account's calendar (lessons: D3.14a)."""

    def __init__(
        self,
        store: SecretStore,
        client: httpx.Client,
        *,
        clock: Clock | None = None,
        principal: str | None = None,
    ) -> None:
        require_guarded_client(client)
        self._store = store
        self._principal = principal if principal is not None else store.get(PRINCIPAL_KEY)
        self._client = client
        self._clock = clock or SystemClock()
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: datetime | None = None
        self._refresh_used: str | None = None
        self._granted: frozenset[str] | None = None

    def __repr__(self) -> str:  # never the token, the client secret or the refresh token
        return "SyncGoogleTokens(...)"

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = None

    def problem(self) -> str | None:
        with self._lock:
            try:
                self._account_check()
                self._write_scope_check()
            except PaError as exc:
                return exc.failure.message
            return None

    def _account_check(self) -> None:
        if not _same_account(self._store.get(PRINCIPAL_KEY), self._principal):
            self._token = None
            self._expires_at = None
            raise PaError(ErrorCategory.PERMISSION_DENIED, ACCOUNT_CHANGED_REPLY)

    def _write_scope_check(self) -> None:
        stored = scopes_of(self._store.get(GRANTED_SCOPES_KEY)) or set()
        # What the last refresh stated wins over the stored copy, but only for the same refresh
        # token; a new consent replaces both.
        current = self._granted if self._granted is not None else stored
        if not calendar_writes_granted(current) or not calendar_writes_granted(stored):
            raise PaError(ErrorCategory.PERMISSION_DENIED, NO_WRITE_SCOPE_REPLY)

    def access_token(self) -> str:
        with self._lock:
            self._account_check()
            self._write_scope_check()
            refresh = self._store.get(REFRESH_TOKEN_KEY)
            if not refresh:
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED,
                    "no Google consent is stored; run john google consent",
                )
            now = self._clock.now()
            if (
                self._token
                and self._expires_at
                and refresh == self._refresh_used
                and now + _EXPIRY_MARGIN < self._expires_at
            ):
                return self._token
            client_id, client_secret = client_credentials(self._store)
            try:
                response = self._client.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh,
                        "client_id": client_id,
                        "client_secret": client_secret,
                    },
                )
            except httpx.HTTPError as exc:  # the message can carry a URL; keep the class only
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    f"google token endpoint request failed ({type(exc).__name__})",
                ) from None
            if response.status_code != 200:
                raise token_failure(response, refreshing=True)
            reply = parse_token_reply(response)
            granted = scopes_of(reply.scope)
            if granted is not None:
                if granted - ACCEPTED_SCOPES or set(READ_SCOPES) - granted:
                    raise PaError(
                        ErrorCategory.PERMISSION_DENIED,
                        "the Google grant is not the one that was asked for; "
                        "run john google consent",
                    )
                self._granted = frozenset(granted)
                self._write_scope_check()
            self._token = reply.access_token
            self._expires_at = now + timedelta(seconds=reply.expires_in)
            self._refresh_used = refresh
            return self._token


# --- request parsing -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _MoveRequest:
    calendar_id: str
    event_id: str
    etag: str
    start: datetime
    end: datetime


def _wire_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_move(payload: ActionPayload) -> _MoveRequest:
    """The move arguments, or `KnownNotSent`: a request the writer would not have built is
    refused before anything is sent."""
    arguments = payload.arguments

    def text(name: str) -> str:
        value = arguments.get(name)
        if not isinstance(value, str) or not value:
            raise KnownNotSent(f"the move request has no usable {name}")
        return value

    calendar_id = text("calendar_id")
    if payload.target != calendar_id:
        raise KnownNotSent("the move target is not the payload's calendar")
    try:
        start = in_band(datetime.fromisoformat(text("start")))
        end = in_band(datetime.fromisoformat(text("end")))
    except (PaError, ValueError, OverflowError):
        raise KnownNotSent("the move request has no usable times") from None
    if end <= start or start.microsecond or end.microsecond:
        raise KnownNotSent("the move request times are not a whole-second window")
    event_id = text("event_id")
    if not is_event_id(event_id):
        # `.` and `..` are path segments an HTTP client resolves, which would turn a request for
        # an event into one for the calendar. Only Google's own alphabet may reach a URL.
        raise KnownNotSent("the move request names no usable event id")
    return _MoveRequest(calendar_id, event_id, text("etag"), start, end)


def _event_from(body: object) -> CalendarEvent | None:
    """A timed, non-cancelled event from a provider JSON object, else None. All-day events
    (a `date`, no `dateTime`) are not ours to match, so they read as absent."""
    if not isinstance(body, dict):
        return None
    event = cast("dict[str, object]", body)
    if event.get("status") == "cancelled":
        return None

    def instant(name: str) -> datetime | None:
        part = event.get(name)
        if not isinstance(part, dict):
            return None
        raw = cast("dict[str, object]", part).get("dateTime")
        if not isinstance(raw, str):
            return None
        try:
            return in_band(datetime.fromisoformat(raw))
        except (PaError, ValueError, OverflowError):
            return None

    start, end = instant("start"), instant("end")
    etag = event.get("etag")
    summary = event.get("summary")
    if start is None or end is None or not isinstance(etag, str):
        return None
    return CalendarEvent(
        start,
        end,
        etag,
        summary if isinstance(summary, str) else None,
        _other_attendees(event),
    )


def _other_attendees(event: dict[str, object]) -> bool | None:
    """Whether anyone but the owner is invited: any attendee not marked `self`. An absent list is
    no guests; a list in a shape this code does not know is None (unknown), never "no guests"."""
    attendees = event.get("attendees")
    if attendees is None:
        return False
    if not isinstance(attendees, list):
        return None
    for item in cast("list[object]", attendees):
        if not isinstance(item, dict):
            return None
        if cast("dict[str, object]", item).get("self") is not True:
            return True
    return False


# --- the writer -----------------------------------------------------------


class GoogleCalendarWriter:
    """Satisfies `ReadbackAdapter`. Acts on one calendar chosen by trusted configuration; a
    payload that names another one is refused (`known_not_sent`) before any request."""

    def __init__(
        self,
        tokens: SyncAccessTokens,
        client: httpx.Client,
        *,
        calendar_id: str,
        connection_id: str,
        payload_of: PayloadOf,
        clock: Clock | None = None,
    ) -> None:
        require_guarded_client(client)
        self._tokens = tokens
        self._client = client
        self._calendar_id = calendar_id
        self._connection_id = connection_id
        self._payload_of = payload_of
        self._clock = clock or SystemClock()

    def __repr__(self) -> str:
        return "GoogleCalendarWriter(...)"

    @property
    def connection_id(self) -> str:
        return self._connection_id

    def health(self) -> str | None:
        """Why this writer cannot write right now (the account changed, the write scope was
        withdrawn), as owner-facing text, or None when it can."""
        return self._tokens.problem()

    # --- execute ----------------------------------------------------------------------------

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
            return self._create(payload)
        if payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
            return self._move(payload)
        if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
            return self._delete(payload)
        raise KnownNotSent("the calendar writer only accepts calendar requests")

    def _calendar_path(self, calendar_id: str) -> str:
        if calendar_id != self._calendar_id:
            raise KnownNotSent("the request is for a calendar this connection does not serve")
        return f"/calendars/{quote(calendar_id, safe='')}/events"

    def _create(self, payload: ActionPayload) -> AdapterAck:
        try:
            request = parse_create(payload)
        except PaError:
            raise KnownNotSent("the create request is not well formed") from None
        path = self._calendar_path(request.calendar_id)
        body = {
            "id": request.event_key,
            "summary": request.title,
            "start": {"dateTime": _wire_time(request.start)},
            "end": {"dateTime": _wire_time(request.end)},
        }
        response = self._write("POST", path, body, {})
        status = response.status_code
        if status == 200:
            return self._ack(payload, request.event_key, _etag_of(response))
        if status == 409:
            return self._confirm_existing(payload, request)
        raise self._failure(response)

    def _confirm_existing(self, payload: ActionPayload, request: CreateRequest) -> AdapterAck:
        """HTTP 409: an event holds this ID. It is ours only if title and times match."""
        try:
            held = self._get_event(request.event_key)
        except PaError:
            # The ID exists but cannot be read now: only reconcile can say whose it is.
            raise _unknown("the event for this id could not be checked") from None
        if (
            held is None
            or held.summary != request.title
            or held.start != request.start
            or held.end != request.end
        ):
            raise KnownNotSent("an event with that id already holds different content")
        return self._ack(payload, request.event_key, held.etag)

    def _move(self, payload: ActionPayload) -> AdapterAck:
        request = _parse_move(payload)
        path = f"{self._calendar_path(request.calendar_id)}/{quote(request.event_id, safe='')}"
        body = {
            "start": {"dateTime": _wire_time(request.start)},
            "end": {"dateTime": _wire_time(request.end)},
        }
        response = self._write("PATCH", path, body, {"If-Match": request.etag})
        status = response.status_code
        if status == 200:
            return self._ack(payload, request.event_id, _etag_of(response))
        if status == 412:
            raise KnownNotSent("the event changed since the preview", stale=True)
        raise self._failure(response)

    def _delete(self, payload: ActionPayload) -> AdapterAck:
        try:
            request = parse_delete(payload)
        except PaError:
            raise KnownNotSent("the delete request is not well formed") from None
        path = f"{self._calendar_path(request.calendar_id)}/{quote(request.event_key, safe='')}"
        response = self._write("DELETE", path, None, {"If-Match": request.etag})
        status = response.status_code
        if status in {200, 204}:
            return self._ack(payload, request.event_key, request.etag)
        if status == 412:
            raise KnownNotSent("the event changed since the preview", stale=True)
        if status in {404, 410}:
            raise KnownNotSent("the event is already gone", gone=True)
        raise self._failure(response)

    def _write(
        self, method: str, path: str, body: Mapping[str, object] | None, extra: Mapping[str, str]
    ) -> httpx.Response:
        """One write request. Everything that goes wrong before the request left is
        `KnownNotSent`; anything after is an unknown outcome."""
        try:
            token = self._tokens.access_token()
        except PaError as exc:
            raise KnownNotSent(exc.failure.message) from None
        try:
            return self._client.request(
                method,
                f"{CALENDAR_BASE}{path}",
                headers={"Authorization": f"Bearer {token}", **extra},
                params=[("sendUpdates", "none")],
                json=body,
            )
        except PaError:  # the host guard refused the request before it was sent
            raise KnownNotSent("the request host is not allowed") from None
        except _NOT_SENT as exc:
            raise KnownNotSent(f"no connection to the calendar ({type(exc).__name__})") from None
        except httpx.HTTPError as exc:
            raise _unknown(f"the calendar did not answer ({type(exc).__name__})") from None

    def _failure(self, response: httpx.Response) -> Exception:
        """What a non-success answer to a write means. A 4xx was refused before anything
        changed; anything else (5xx, a redirect, an odd 2xx) leaves the outcome unknown."""
        status = response.status_code
        if 400 <= status < 500:
            if status == 401:
                self._tokens.invalidate()  # the next call refreshes; this one is not repeated
            return KnownNotSent(map_http_error(_SERVICE, response).failure.message)
        return _unknown(f"the calendar answered HTTP {status} after the request was sent")

    def _ack(self, payload: ActionPayload, event_id: str, etag: str | None) -> AdapterAck:
        reference = event_id if not etag else f"{event_id}:{etag}"
        return AdapterAck(
            provider_reference=reference,
            content_hash=effect_content_hash(payload),
            observed_at=self._clock.now(),
        )

    # --- reads: readback and reconciliation ------------------------------------------------------

    def _get_event(self, event_id: str) -> CalendarEvent | None:
        """The event by ID, or None when it does not exist (404, 410, cancelled, all-day)."""
        found = self._get_body(event_id)
        return None if found is None else _event_from(found)

    def is_gone(self, event_id: str) -> bool:
        """Whether the calendar no longer shows the event: 404, 410 or `status=cancelled`.

        Stricter than `readback`, which also reads an all-day event as absent: an event that is
        still there must never count as deleted. Any other answer raises."""
        found = self._get_body(event_id)
        if found is None:
            return True
        return (
            isinstance(found, dict)
            and cast("dict[str, object]", found).get("status") == "cancelled"
        )

    def _get_body(self, event_id: str) -> object | None:
        """The event's JSON by ID, or None for 404 and 410."""
        if not is_event_id(event_id):
            raise PaError(ErrorCategory.INVALID_INPUT, "the event id is not a usable id")
        token = self._tokens.access_token()
        path = f"/calendars/{quote(self._calendar_id, safe='')}/events/{quote(event_id, safe='')}"
        try:
            response = self._client.get(
                f"{CALENDAR_BASE}{path}", headers={"Authorization": f"Bearer {token}"}
            )
        except PaError:
            raise
        except httpx.HTTPError as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"{_SERVICE} request failed ({type(exc).__name__})",
            ) from None
        if response.status_code in {404, 410}:
            return None
        if response.status_code != 200:
            if response.status_code == 401:
                self._tokens.invalidate()
            raise map_http_error(_SERVICE, response)
        try:
            body: object = response.json()
        except ValueError:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, f"{_SERVICE} answered with an unexpected shape"
            ) from None
        return body

    def readback(self, event_id: str) -> CalendarEvent | None:
        return self._get_event(event_id)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        """The event this action caused, read by its ID, as at most one record.

        The record's content hash is built from what the provider holds, so `reconcile` confirms
        only when the live event matches what the owner approved. A missing, cancelled or
        different event is no record, and the action stays unknown."""
        payload = self._payload_of(correlation)
        if payload is None:
            return ()
        approved: _MoveRequest | None = None
        try:
            if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
                request = parse_create(payload)
                event_id, calendar_id = request.event_key, request.calendar_id
                values: dict[str, object] = {"event_key": event_id}
            elif payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
                approved = _parse_move(payload)
                event_id, calendar_id = approved.event_id, approved.calendar_id
                values = {"event_id": event_id}
            else:
                # A delete leaves nothing of ours to find, and a missing event does not say who
                # removed it: no record, so the action stays unknown.
                return ()
        except (PaError, KnownNotSent):
            return ()
        if calendar_id != self._calendar_id:
            return ()
        held = self._get_event(event_id)
        if held is None:
            return ()
        if approved is not None and (
            held.etag == approved.etag or held.start != approved.start or held.end != approved.end
        ):
            # An event already at the target times with the ETag it had when the move was
            # planned was not moved by this action (the owner put it there, or nothing
            # changed). Without a changed ETag there is no evidence, so the action stays unknown.
            return ()
        values |= {
            "calendar_id": calendar_id,
            "title": held.summary,
            "start": to_text(held.start),
            "end": to_text(held.end),
        }
        return (
            AdapterAck(
                provider_reference=f"{event_id}:{held.etag}",
                content_hash=provider_content_hash(payload.capability, payload.target, values),
                observed_at=self._clock.now(),
            ),
        )


def _etag_of(response: httpx.Response) -> str | None:
    """The new ETag from a successful write, or None. Never raises: the write succeeded."""
    try:
        body: object = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    etag = cast("dict[str, object]", body).get("etag")
    return etag if isinstance(etag, str) and 0 < len(etag) <= 128 else None


# --- configuration -----------------------------------------------------------


def configure_calendar_writer(
    store: SecretStore,
    client: httpx.Client,
    *,
    calendar_id: str,
    connection_id: str,
    payload_of: PayloadOf,
    clock: Clock | None = None,
    principal: str | None = None,
) -> GoogleCalendarWriter | None:
    """The writer, or None when the stored grant holds no calendar write scope.

    `principal` is the account the connection was set up for (its verified principal). Without
    it, the account recorded beside the stored credential when this is called is the reference.

    None is the whole answer for "writes are off": nothing is proposed against a calendar that
    cannot be written, and the owner is told `NO_WRITE_SCOPE_REPLY`."""
    granted = scopes_of(store.get(GRANTED_SCOPES_KEY)) or set()
    if not calendar_writes_granted(granted):
        return None
    tokens = SyncGoogleTokens(store, client, clock=clock, principal=principal)
    return GoogleCalendarWriter(
        tokens,
        client,
        calendar_id=calendar_id,
        connection_id=connection_id,
        payload_of=payload_of,
        clock=clock,
    )


# --- the adapter the runtime registers -----------------------------------------------------


class LiveCalendarAdapter:
    """The calendar adapter `pa run` registers for both calendar capabilities (D4.15).

    The runtime builds its adapters before the database is open and before the owner has
    consented to calendar writes, so this one decides lazily and again on every call: the writer
    exists only while the stored grant holds a write scope and exactly one active calendar
    connection exists, and its account check compares the keyring's account with the one that
    connection was made for. Everything it reads is the owner's own state; nothing comes from a
    message or a model. Without a writer it fails closed: `execute` raises `KnownNotSent`,
    `lookup` finds nothing and `readback` is a source failure, never "the event is gone"."""

    def __init__(
        self,
        secrets: SecretStore,
        store_of: Callable[[], Store | None],
        owner: OwnerId,
        mode: RuntimeMode,
        *,
        clock: Clock | None = None,
        calendar_id: str = "primary",
        provider: str = CALENDAR_PROVIDER,
        client: httpx.Client | None = None,
    ) -> None:
        self._secrets = secrets
        self._store_of = store_of
        self._owner = owner
        self._mode = mode
        self._clock = clock or SystemClock()
        self._calendar_id = calendar_id
        self._provider = provider
        self._client = client
        self._lock = threading.Lock()
        self._built: tuple[str, str, GoogleCalendarWriter] | None = None

    def __repr__(self) -> str:
        return "LiveCalendarAdapter(...)"

    # --- what the owner's state says -----------------------------------------------------

    def _connection(self) -> Connection | None:
        store = self._store_of()
        if store is None:
            return None
        ctx = issue_trusted_context(self._owner, TrustedChannel.WORKER, self._mode)
        active = [
            c
            for c in store.connections.list_connections(ctx, provider=self._provider)
            if c.state is ConnectionState.ACTIVE
        ]
        return active[0] if len(active) == 1 else None

    def _writer(self) -> GoogleCalendarWriter | None:
        connection = self._connection()
        if connection is None:
            return None
        key = (connection.connection_id, connection.provider_principal)
        with self._lock:
            if self._built is not None and self._built[:2] == key:
                return self._built[2]
            if self._client is None:
                self._client = build_google_sync_client()
            writer = configure_calendar_writer(
                self._secrets,
                self._client,
                calendar_id=self._calendar_id,
                connection_id=connection.connection_id,
                payload_of=self._payload_of,
                clock=self._clock,
                principal=connection.provider_principal,
            )
            self._built = None if writer is None else (*key, writer)
            return writer

    def _payload_of(self, action_id: str) -> ActionPayload | None:
        """The payload of one of this owner's actions. An action of another owner is no action
        here: `ActionService.get` reads only the owner's own rows."""
        from pa.actions.proposals import ActionService  # local: it imports the channel previews

        store = self._store_of()
        if store is None:
            return None
        ctx = issue_trusted_context(self._owner, TrustedChannel.WORKER, self._mode)
        stored = ActionService(store).get(ctx, action_id)
        return None if stored is None else stored.payload

    def problem(self) -> str | None:
        """Why a calendar change cannot be made right now, as owner-facing text, or None.
        No connection is not a problem of consent: the caller reports that on its own."""
        granted = scopes_of(self._secrets.get(GRANTED_SCOPES_KEY)) or set()
        if not calendar_writes_granted(granted):
            return NO_WRITE_SCOPE_REPLY
        writer = self._writer()
        return None if writer is None else writer.health()

    def health(self) -> str | None:
        """`problem`, but silent for an owner with no active calendar connection: a standing
        health note about calendar changes means nothing to someone who never connected one."""
        return None if self._connection() is None else self.problem()

    # --- EffectAdapter / ReadbackAdapter -----------------------------------------------------

    @property
    def connection_id(self) -> str:
        connection = self._connection()
        return "" if connection is None else str(connection.connection_id)

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        writer = self._writer()
        if writer is None:
            raise KnownNotSent(self.problem() or "no calendar connection is available")
        return writer.execute(payload, correlation)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        writer = self._writer()
        return () if writer is None else writer.lookup(correlation)

    def readback(self, event_id: str) -> CalendarEvent | None:
        writer = self._writer()
        if writer is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the calendar writer is not available")
        return writer.readback(event_id)

    def is_gone(self, event_id: str) -> bool:
        writer = self._writer()
        if writer is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the calendar writer is not available")
        return writer.is_gone(event_id)
