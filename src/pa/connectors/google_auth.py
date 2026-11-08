"""Google OAuth for the Gmail and Calendar clients (D1.4; H-4 egress, H-7 scopes; D4.15).

The owner downloads a desktop OAuth client from their own Google Cloud project, imports it with
`pa google import-client`, and consents once in their own browser with `pa google consent`. The
client ID, client secret, refresh token and granted scopes live in the keyring (`SecretStore`)
and nowhere else; an access token is held in memory and never printed, logged or put in a repr.

Nothing here is account-specific: the project, client and mailbox come from the keyring and the
command line at run time.

Egress is closed by construction. Every request goes through `build_google_client`, which allows
three TLS hosts, never follows a redirect and never reads proxy variables. Error text names a
status and a category, never a response body: Google's replies can echo tokens or mail content.
There are no retries here; a failed call is reported once and the caller decides.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import socketserver
import sys
import threading
import webbrowser
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import anyio
import httpx

from pa.connectors.base import AccessDenied, RateLimited
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.install import owner_command
from pa.ops.secrets import SecretStore, open_windows_secret_store

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
# Calendar writes (D4.15, AD-28) are asked for in addition to the read scopes, never instead of
# them: the read path is unchanged, and a grant without this scope simply has no writer.
#
# The scope asked for is the narrow one: "See, create, change, and delete events on Google
# calendars you own" (developers.google.com/workspace/calendar/api/auth). The Calendar API
# reference lists it among the scopes that authorise events.insert and events.patch, and the
# primary calendar is one the owner owns. `calendar.events` ("view and edit events on all your
# calendars") is never requested, but a grant that holds it already (an earlier consent, or the
# owner's own choice in a hand-built request) is accepted, so that no one is forced to re-consent.
CALENDAR_EVENTS_OWNED_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
READ_SCOPES = (GMAIL_SCOPE, CALENDAR_SCOPE)
GOOGLE_SCOPES = (GMAIL_SCOPE, CALENDAR_SCOPE, CALENDAR_EVENTS_OWNED_SCOPE)
CALENDAR_WRITE_SCOPES = frozenset({CALENDAR_EVENTS_OWNED_SCOPE, CALENDAR_EVENTS_SCOPE})
# Every scope a grant may hold without being refused.
ACCEPTED_SCOPES = frozenset(GOOGLE_SCOPES) | CALENDAR_WRITE_SCOPES

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  # pragma: allowlist secret  (a URL or a keyring name, not a credential)
ALLOWED_HOSTS = frozenset({"gmail.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com"})

CLIENT_ID_DOMAIN = ".apps.googleusercontent.com"  # the suffix of every Google client ID

# Fixed keyring names: the only place these values live.
CLIENT_ID_KEY = "google_client_id"
CLIENT_SECRET_KEY = "google_client_secret"  # noqa: S105  # pragma: allowlist secret  (a URL or a keyring name, not a credential)
REFRESH_TOKEN_KEY = "google_refresh_token"  # noqa: S105  # pragma: allowlist secret  (a URL or a keyring name, not a credential)
GRANTED_SCOPES_KEY = "google_granted_scopes"
# The mailbox the stored credential belongs to, as verified by the provider at consent (D2.9).
PRINCIPAL_KEY = "google_principal"
GMAIL_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"

CONSENT_TIMEOUT_S = 180.0
HANDLER_TIMEOUT_S = 5
_REQUEST_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_EXPIRY_MARGIN = timedelta(seconds=60)
_CODE_MAX_CHARS = 2048
_CREDENTIAL_MAX_CHARS = 512
_CONSENT_HINT = f"run {owner_command('google', 'consent')}"

JSON = Mapping[str, object]

_log = logging.getLogger(__name__)


# --- the one HTTP client shape -----------------------------------------------------------------


async def _guard_request(request: httpx.Request) -> None:
    """Refuse any request that is not TLS to an allow-listed Google host, before it is sent."""
    if request.url.scheme != "https" or request.url.host not in ALLOWED_HOSTS:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "request host is not on the Google allow-list"
        )


def build_google_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The client every Google call uses: allow-listed hosts, no redirects, no proxy variables,
    bounded timeouts. `transport` is the offline test seam."""
    return httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=_REQUEST_TIMEOUT,
        event_hooks={"request": [_guard_request]},
    )


async def google_request(
    client: httpx.AsyncClient,
    service: str,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    params: Sequence[tuple[str, str]] | None = None,
    data: Mapping[str, str] | None = None,
) -> httpx.Response:
    """One request, no retry. Transport failures become a typed error that names only the
    exception class (a message can carry a URL with a token or a page token)."""
    query = httpx.QueryParams(list(params)) if params else None
    try:
        return await client.request(method, url, headers=headers, params=query, data=data)
    except httpx.HTTPError as exc:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, f"{service} request failed ({type(exc).__name__})"
        ) from None


async def google_get(
    client: httpx.AsyncClient,
    tokens: AccessTokenSource,
    service: str,
    url: str,
    *,
    params: Sequence[tuple[str, str]] | None = None,
    passthrough: frozenset[int] = frozenset(),
    call: str | None = None,
) -> httpx.Response:
    """A read: GET with the bearer token, returning a 200 or a status in `passthrough`.

    A 401 drops the token, refreshes and asks once more. An access token can be refused for
    reasons that say nothing about the consent (the clock is ahead of Google's by more than the
    expiry margin, or it was revoked a moment ago), and a read that fails there used to end a
    rebuild half way and show the owner a false revocation (D3.20b S4). A second 401 is an
    `AccessDenied`. A refresh that fails (a dead grant) raises its own error, unchanged.

    Reads only. A write is never repeated, whatever the answer, because the first request may have
    taken effect; the calendar writer has its own request path and does not call this."""
    refused = 0
    while True:
        token = await tokens.access_token()
        response = await google_request(
            client,
            service,
            "GET",
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
        if response.status_code == 200 or response.status_code in passthrough:
            return response
        if response.status_code == 401:
            tokens.invalidate(token)  # the next call refreshes; a newer token is left alone
            refused += 1
            if refused == 1:
                continue
        raise map_http_error(service, response, call=call)


def _error_reason(response: httpx.Response) -> str | None:
    """The first machine reason of a Google error body, only when it has a plain shape."""
    try:
        body: object = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    error: object = cast("dict[str, object]", body).get("error")
    if isinstance(error, dict):
        errors: object = cast("dict[str, object]", error).get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            reason: object = cast("dict[str, object]", errors[0]).get("reason")
            if isinstance(reason, str) and re.fullmatch(r"[A-Za-z]{1,40}", reason):
                return reason
    return None


# Google answers a quota or capacity problem with 403 as well as 429. None of these means the
# owner's sign-in was refused: telling them to consent again would be wrong, and the batch is
# worth keeping (D3.20b S7).
_RATE_LIMIT_REASONS = frozenset(
    {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
        "dailyLimitExceeded",
        "backendError",
    }
)


def _retry_after(response: httpx.Response) -> float | None:
    """`Retry-After` as seconds when it is a plain non-negative number. An HTTP date or anything
    else is ignored, so the caller falls back to its own backoff."""
    value = response.headers.get("retry-after", "").strip()
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,3})?", value):
        return None
    return float(value)


def _rate_limited(
    service: str, response: httpx.Response, reason: str | None, call: str | None
) -> RateLimited:
    """The rate-limit error with what a diagnosis needs and nothing else: which call, Google's
    reason token, the HTTP status and whether `Retry-After` came. The sentence is built here, so
    it can be shown as written (it passes the run status plain-sentence check: no digits besides
    the status, no long tokens)."""
    present = "retry-after" in response.headers
    where = f" on {call}" if call else ""
    why = reason or "no reason code"
    when = "Retry-After present" if present else "no Retry-After"
    return RateLimited(
        f"{service} rate limited{where} (HTTP {response.status_code}, reason {why}, {when})",
        retry_after_s=_retry_after(response),
        reason=reason,
        call=call,
        retry_after_present=present,
    )


def map_http_error(service: str, response: httpx.Response, *, call: str | None = None) -> PaError:
    """The typed error for a non-success API response. The body is read for a reason code only
    and never echoed. A 401 or a 403 is an `AccessDenied`: refused, grant not known to be gone."""
    status = response.status_code
    if status == 401:
        return AccessDenied(
            ErrorCategory.PERMISSION_DENIED,
            f"{service} rejected the access token; {_CONSENT_HINT} if this repeats",
        )
    if status == 403:
        reason = _error_reason(response)
        if reason in _RATE_LIMIT_REASONS:
            return _rate_limited(service, response, reason, call)
        return AccessDenied(ErrorCategory.PERMISSION_DENIED, f"{service} refused access (HTTP 403)")
    if status == 429:
        return _rate_limited(service, response, _error_reason(response), call)
    if status == 400:
        return PaError(ErrorCategory.INVALID_INPUT, f"{service} rejected the request (HTTP 400)")
    return PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"{service} answered HTTP {status}")


# --- scopes ------------------------------------------------------------------------------------


def check_granted_scopes(granted: set[str]) -> tuple[str, ...]:
    """H-7: the grant must hold both read scopes and may add the one calendar write scope that was
    asked for. A missing read scope cannot do the job, and anything else (a mail write scope
    above all) is more power than was asked for. Google lets the owner untick a scope, so a
    grant without `calendar.events` is valid and means calendar changes stay off."""
    missing = sorted(set(READ_SCOPES) - granted)
    extra = sorted(granted - ACCEPTED_SCOPES)
    if missing or extra:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"granted scopes differ from the request (missing {missing}, unexpected {extra}); "
            "remove this app's access in your Google account and consent again",
        )
    return tuple(sorted(granted))


def calendar_writes_granted(scopes: Iterable[str]) -> bool:
    """Whether a grant lets the assistant write calendar events (and so build the writer)."""
    return not CALENDAR_WRITE_SCOPES.isdisjoint(scopes)


def scopes_of(value: object) -> set[str] | None:
    return set(value.split()) if isinstance(value, str) and value.strip() else None


# --- client import -----------------------------------------------------------------------------


def _object(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _credential(section: dict[str, object], key: str) -> str:
    value = section.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _CREDENTIAL_MAX_CHARS
        or any(c.isspace() or not c.isprintable() for c in value)
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, f"client file has no usable {key}")
    return value


MAX_CLIENT_FILE_BYTES = 64 * 1024


def import_client(path: Path, store: SecretStore) -> str:
    """Store a downloaded desktop-client file's ID and secret in the keyring.

    Returns the last 6 characters of the part before `.apps.googleusercontent.com`, the only
    part of the ID ever shown. The file stays where the owner put it; deleting it is the owner's
    step. Every refusal is fixed text, since the file holds a secret.
    """
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_CLIENT_FILE_BYTES + 1)  # a client file is a few hundred bytes
        if len(raw) > MAX_CLIENT_FILE_BYTES:
            raise PaError(ErrorCategory.INVALID_INPUT, "client file is too large to be a client")
        loaded: object = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        raise PaError(
            ErrorCategory.INVALID_INPUT, "client file is missing or not valid JSON"
        ) from None
    document = _object(loaded)
    if document is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "client file is not a JSON object")
    if "web" in document:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "this is a web client; create a Desktop app OAuth client and download that one",
        )
    section = _object(document.get("installed"))
    if section is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "client file has no installed (desktop) section")
    client_id = _credential(section, "client_id")
    client_secret = _credential(section, "client_secret")
    token_uri = section.get("token_uri")
    if token_uri is not None and token_uri != TOKEN_URL:
        # The secret is only ever sent to the constant endpoint, so a file naming another one
        # is either damaged or hostile.
        raise PaError(ErrorCategory.INVALID_INPUT, "client file names an unexpected token endpoint")
    store.set(CLIENT_ID_KEY, client_id)
    store.set(CLIENT_SECRET_KEY, client_secret)
    return client_id_fragment(client_id)


def client_id_fragment(client_id: str) -> str:
    """The last 6 characters of the client ID's own part. Every Google client ID ends in the
    same `.apps.googleusercontent.com`, so the plain tail would identify nothing."""
    own = client_id.removesuffix(CLIENT_ID_DOMAIN)
    return own[-6:]


def client_credentials(store: SecretStore) -> tuple[str, str]:
    client_id, client_secret = store.get(CLIENT_ID_KEY), store.get(CLIENT_SECRET_KEY)
    if not client_id or not client_secret:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "no Google client imported; run john google import-client <path-to-client_secret.json>",
        )
    return client_id, client_secret


# --- token endpoint ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _TokenReply:
    access_token: str = ""
    expires_in: int = 0
    scope: str | None = None
    refresh_token: str | None = None

    def __repr__(self) -> str:
        return "_TokenReply(...)"


def parse_token_reply(response: httpx.Response) -> _TokenReply:
    try:
        body = _object(response.json())
        if body is None:
            raise ValueError
        access, expires = body.get("access_token"), body.get("expires_in")
        refresh = body.get("refresh_token")
        scope = body.get("scope")
        if not isinstance(access, str) or not access:
            raise ValueError
        if isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= 0:
            raise ValueError
        return _TokenReply(
            access_token=access,
            expires_in=int(expires),
            scope=scope if isinstance(scope, str) else None,
            refresh_token=refresh if isinstance(refresh, str) and refresh else None,
        )
    except ValueError:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "token endpoint answered with an unusable reply"
        ) from None


class SignInExpired(PaError):
    """A refresh was answered `invalid_grant`: the stored sign-in is proven useless (Google's
    Testing mode expires it after seven days, or the owner revoked it). Still a `permission_denied`
    `PaError`, so every existing handler treats it as before.

    `refresh_token` is set by `check_stored_sign_in` to the exact token that was proven dead; it
    is never part of the message or the repr."""

    refresh_token: str | None = None


def token_failure(response: httpx.Response, *, refreshing: bool) -> PaError:
    status = response.status_code
    if status == 429:
        return PaError(ErrorCategory.RATE_LIMITED, "token endpoint rate limit (HTTP 429)")
    if status >= 500:
        return PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"token endpoint answered HTTP {status}")
    code: object = None
    body = _object(_safe_json(response))
    if body is not None:
        code = body.get("error")
    if code == "invalid_grant":
        if refreshing and status == 400:  # Google's documented status; others are not proof
            return SignInExpired(
                ErrorCategory.PERMISSION_DENIED,
                f"consent expired or revoked; {_CONSENT_HINT}",
            )
        return PaError(
            ErrorCategory.PERMISSION_DENIED, "the authorization code was rejected; consent again"
        )
    # Not a dead grant (an unknown client, a bad request): the request was refused, which says
    # nothing about the consent, so a staged batch is kept.
    return AccessDenied(
        ErrorCategory.PERMISSION_DENIED,
        f"token endpoint refused the request (HTTP {status}); check the imported client",
    )


def _safe_json(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return None


class AccessTokenSource(Protocol):
    """What the HTTP clients need: a bearer token, and a way to drop one the API rejected."""

    async def access_token(self) -> str: ...

    def invalidate(self, rejected: str | None = None) -> None:
        """Drop the cached token. `rejected` is the token the API refused: when another caller has
        already replaced it, the newer token is kept (D3.20b single flight)."""
        ...


class GoogleTokenSource:
    """Refreshes an access token on demand and keeps it in memory only."""

    def __init__(
        self, store: SecretStore, client: httpx.AsyncClient, *, clock: Clock | None = None
    ) -> None:
        self._store = store
        self._client = client
        self._clock = clock or SystemClock()
        self._token: str | None = None
        self._expires_at: datetime | None = None
        self._scopes: frozenset[str] | None = None
        # One refresh at a time. A burst of reads that all meet the same stale token would
        # otherwise each call the token endpoint, and each new token would invalidate the last
        # (D3.20b): the rest wait here and take the result of the first.
        self._refreshing = anyio.Lock()

    def __repr__(self) -> str:  # never the token, the client secret or the refresh token
        return f"GoogleTokenSource(scopes={sorted(self.scopes)})"

    @property
    def scopes(self) -> frozenset[str]:
        """The granted scopes: from the last refresh, else what consent stored."""
        if self._scopes is not None:
            return self._scopes
        return frozenset(scopes_of(self._store.get(GRANTED_SCOPES_KEY)) or ())

    def _forget_grant(self) -> None:
        self.invalidate()
        self._scopes = None
        # Deleting is best effort: the permission error that follows is raised either way.
        for key in (REFRESH_TOKEN_KEY, GRANTED_SCOPES_KEY):
            with contextlib.suppress(PaError):
                self._store.delete(key)

    def invalidate(self, rejected: str | None = None) -> None:
        if rejected is not None and rejected != self._token:
            return  # a late 401 for a token that was already replaced: keep the newer one
        self._token = None
        self._expires_at = None

    def _cached(self) -> str | None:
        now = self._clock.now()
        if self._token and self._expires_at and now + _EXPIRY_MARGIN < self._expires_at:
            return self._token
        return None

    async def access_token(self) -> str:
        cached = self._cached()
        if cached is not None:
            return cached
        async with self._refreshing:
            cached = self._cached()  # another caller may have refreshed while this one waited
            if cached is not None:
                return cached
            return await self._refresh()

    async def _refresh(self) -> str:
        now = self._clock.now()
        client_id, client_secret = client_credentials(self._store)
        refresh = self._store.get(REFRESH_TOKEN_KEY)
        if not refresh:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, f"no Google consent is stored; {_CONSENT_HINT}"
            )
        response = await google_request(
            self._client,
            "google token endpoint",
            "POST",
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        if response.status_code != 200:
            raise token_failure(response, refreshing=True)
        reply = parse_token_reply(response)
        granted = scopes_of(reply.scope)
        # A refresh reply may omit `scope`. Then the grant verified at consent is the best
        # evidence there is, so `scopes` keeps returning the stored value.
        if granted is not None:
            if granted - ACCEPTED_SCOPES:
                # An over-scoped grant (a write scope above all) must not be usable again, by
                # this process or the next one.
                self._forget_grant()
            self._scopes = frozenset(check_granted_scopes(granted))
        self._token = reply.access_token
        self._expires_at = now + timedelta(seconds=reply.expires_in)
        return self._token


async def check_stored_sign_in(
    store: SecretStore, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """One fresh refresh attempt with the stored sign-in, at the moment of asking (never a cached
    flag). Returns the refresh token it tested when Google accepts it. Raises `SignInExpired`
    (carrying the tested token) when Google answers `invalid_grant`, and a plain `PaError` for
    anything else (network error, 5xx, rate limit, an unknown client): those prove nothing about
    the token, so no caller may clear it."""
    tested = store.get(REFRESH_TOKEN_KEY)
    async with build_google_client(transport) as client:
        try:
            await GoogleTokenSource(store, client).access_token()
        except SignInExpired as dead:
            dead.refresh_token = tested
            raise
    return tested or ""


def clear_expired_sign_in(store: SecretStore, expected: str | None) -> None:
    """Delete only the dead sign-in (refresh token and granted scopes). The OAuth client and the
    recorded account stay, so the next consent still compares the account. Call it only after
    `check_stored_sign_in` raised `SignInExpired` and the owner said yes. It deletes only while
    the stored token is still the one that was proven dead (the owner may have consented in
    another window while the question was open); otherwise it refuses and clears nothing."""
    if not expected or store.get(REFRESH_TOKEN_KEY) != expected:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "the stored Google sign-in changed while you were asked; nothing was cleared, "
            f"run {owner_command('google', 'consent')} again",
        )
    for key in (REFRESH_TOKEN_KEY, GRANTED_SCOPES_KEY):
        store.delete(key)
    _log.warning("google: cleared the expired stored sign-in on the owner's confirmation")


# --- consent -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConsentResult:
    """What a consent run may report: the scopes and when the first access token lapses. The
    verified principal (a mailbox address) is there for the caller to compare with a connection's
    stored one; it is kept out of the repr and is never printed by the command line."""

    granted_scopes: tuple[str, ...]
    access_expires_at: datetime
    principal: str | None = field(default=None, repr=False)


def _same_account(a: str, b: str) -> bool:
    return bool(a.strip()) and a.strip().casefold() == b.strip().casefold()


def check_reconsent_principal(stored: str, verified: str) -> None:
    """Refuse a re-consent by a different account than the one on record (D2.9).

    Refusing, rather than quietly making a new connection, is deliberate. The keyring holds one
    Google credential under fixed names, so a second account cannot live beside the first: adopting
    it would replace the token the existing connection syncs with, and that connection's cursor
    would then read the new account's mailbox from the old account's position. Whoever wants the
    other account forgets the old connection, removes its stored credential and consents again,
    which makes a new connection with no inherited position. Error text carries no address."""
    if not _same_account(stored, verified):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "this Google account is a different account from the one on record; forget the "
            "existing connection and remove its stored credential first, then consent again",
        )


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorization_url(
    client_id: str, redirect_uri: str, state: str, code_challenge: str
) -> str:
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_SCOPES),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    return f"{AUTH_URL}?{query}"


class _CallbackServer(ThreadingHTTPServer):
    """A one-shot loopback listener. Only a callback that carries the expected state counts, so
    a stray or forged request to the port can neither end the wait nor inject a code. Each
    request runs on its own daemon thread, so a connection that stays silent cannot hold up
    the real callback or the shutdown."""

    daemon_threads = True

    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.expected_state = state.encode("utf-8")
        self.done = threading.Event()
        self.outcome: tuple[str, str] | None = None  # ("code" | "error", value)
        self._lock = threading.Lock()

    def server_bind(self) -> None:
        # HTTPServer.server_bind resolves the host name (slow, and a lookup this code does not
        # need); the address is known.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def accept(self, outcome: tuple[str, str]) -> bool:
        with self._lock:
            if self.outcome is not None:
                return False
            self.outcome = outcome
        self.done.set()
        return True


class _CallbackHandler(BaseHTTPRequestHandler):
    # A client that connects and sends nothing is dropped after this many seconds instead of
    # holding its thread (and, on shutdown, the process) indefinitely.
    timeout = HANDLER_TIMEOUT_S

    def log_message(self, format: str, *args: object) -> None:  # signature of the base class
        """The default logs the request line, which holds the authorization code."""

    def _reply(self, status: int, text: str) -> None:
        payload = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        server = cast("_CallbackServer", self.server)
        parts = urlsplit(self.path)
        if parts.path != "/":
            self._reply(404, "not found")
            return
        query = parse_qs(parts.query)
        state = query.get("state", [""])[0].encode("utf-8")
        if not hmac.compare_digest(state, server.expected_state):
            self._reply(400, "this request does not belong to the consent in progress")
            return
        error, code = query.get("error", [""])[0], query.get("code", [""])[0]
        if error:
            accepted = server.accept(("error", "denied"))
        elif code and len(code) <= _CODE_MAX_CHARS:
            accepted = server.accept(("code", code))
        else:
            self._reply(400, "the callback carried no authorization code")
            return
        if accepted:
            self._reply(200, "You can close this tab and return to the terminal.")
        else:
            self._reply(400, "this consent was already answered")


def _default_opener(url: str) -> bool:
    return webbrowser.open(url)


async def run_consent(
    store: SecretStore,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    opener: Callable[[str], object] = _default_opener,
    timeout_s: float = CONSENT_TIMEOUT_S,
    clock: Clock | None = None,
    verify_principal: bool = False,
    expected_principal: str | Sequence[str] | None = None,
    replace_recorded_principal: bool = False,
) -> ConsentResult:
    """Consent in the owner's browser (PKCE S256, loopback redirect) and keep the refresh token.

    Nothing is stored unless the granted scopes are both read scopes, with or without the
    calendar write scope (H-7).

    With `verify_principal`, or an `expected_principal` (the stored one of each live
    connection), the account is read from Gmail's `users.getProfile` with the fresh access token
    and compared with the expected ones and with the one recorded beside the stored credential,
    all before anything is stored: a different account is refused and the keyring is left as
    it was (D2.9). A first consent has nothing to compare and records the verified principal.

    `replace_recorded_principal` skips only the comparison with the recorded one (the caller
    has shown it belongs to a forgotten connection); the new account then replaces it, and only
    after the new account has been verified, so a consent that fails changes nothing.
    """
    clock = clock or SystemClock()
    client_id, client_secret = client_credentials(store)
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    server = _CallbackServer(state)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/"
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        url = build_authorization_url(client_id, redirect_uri, state, pkce_challenge(verifier))
        # A browser that cannot start must not lose a consent the owner completes by
        # hand: the command line printed the URL before calling the opener.
        with contextlib.suppress(Exception):
            opener(url)
        deadline = anyio.current_time() + timeout_s
        while not server.done.is_set():
            if anyio.current_time() >= deadline:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "consent timed out; run it again")
            await anyio.sleep(0.05)
    finally:
        await anyio.to_thread.run_sync(server.shutdown)
        server.server_close()
        thread.join(timeout=2)
    outcome = server.outcome
    if outcome is None or outcome[0] == "error":
        raise PaError(ErrorCategory.PERMISSION_DENIED, "consent was denied in the browser")
    async with build_google_client(transport) as client:
        response = await google_request(
            client,
            "google token endpoint",
            "POST",
            TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": outcome[1],
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
    if response.status_code != 200:
        raise token_failure(response, refreshing=False)
    reply = parse_token_reply(response)
    granted = scopes_of(reply.scope)
    if granted is None:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "token reply does not state the granted scopes"
        )
    scopes = check_granted_scopes(granted)
    if reply.refresh_token is None:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "no refresh token was issued; remove this app's access in your Google account "
            "and consent again",
        )
    principal: str | None = None
    if verify_principal or expected_principal is not None:
        principal = await _verified_principal(reply.access_token, transport)
        expected = (
            [expected_principal]
            if isinstance(expected_principal, str)
            else (list(expected_principal or ()))
        )
        recorded = None if replace_recorded_principal else store.get(PRINCIPAL_KEY)
        for on_record in (*expected, recorded):
            if on_record is not None:
                check_reconsent_principal(on_record, principal)
    store.set(GRANTED_SCOPES_KEY, " ".join(scopes))
    store.set(REFRESH_TOKEN_KEY, reply.refresh_token)
    if principal is not None:
        store.set(PRINCIPAL_KEY, principal)
    return ConsentResult(scopes, clock.now() + timedelta(seconds=reply.expires_in), principal)


async def _verified_principal(access_token: str, transport: httpx.AsyncBaseTransport | None) -> str:
    """The mailbox the fresh access token belongs to (one read-only call, no retry)."""
    async with build_google_client(transport) as client:
        response = await google_request(
            client,
            "gmail api",
            "GET",
            GMAIL_PROFILE_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code != 200:
        raise map_http_error("gmail api", response)
    body = _object(_safe_json(response))
    address = None if body is None else body.get("emailAddress")
    if not isinstance(address, str) or not address.strip():
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "gmail api did not state which account this is"
        )
    return address.strip()


# --- command line ------------------------------------------------------------------------------


def _open_store() -> SecretStore:
    return open_windows_secret_store()


# The providers a Google consent covers: one account behind both read-only connections.
GOOGLE_PROVIDERS = ("gmail", "google_calendar")


def _stored_google_connections(db: Path, owner: str) -> tuple[list[Connection], list[Connection]]:
    """(the owner's live Google connections, the forgotten ones), read from the database at `db`.
    Raises `invalid_input` when there is no database there (nothing is created)."""
    from pa.db.store import open_store  # local: importing this module needs no database layer

    if not db.is_file():
        raise PaError(
            ErrorCategory.INVALID_INPUT, "google: no database at that path; nothing was changed"
        )
    ctx = issue_trusted_context(OwnerId(owner), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    live: list[Connection] = []
    forgotten: list[Connection] = []
    with open_store(db) as store:
        for provider in GOOGLE_PROVIDERS:
            for connection in store.connections.list_connections(
                ctx, provider=provider, include_forgotten=True
            ):
                (forgotten if connection.state is ConnectionState.FORGOTTEN else live).append(
                    connection
                )
    return live, forgotten


def _mask(address: str) -> str:
    """`u***@d***.tld`: enough to recognise the account, not enough to read it out."""
    local, at, domain = address.strip().partition("@")
    head = local[:1] + "***"
    if not at:
        return head
    tld = domain.rpartition(".")[2] if "." in domain else ""
    return f"{head}@{domain[:1]}***" + (f".{tld}" if tld else "")


def _same_account_text(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


class _UnrecordedCredential(PaError):
    """A stored credential with no account on record anywhere (see `_expected_accounts`)."""


def _expected_accounts(
    secrets_: SecretStore,
    live: list[Connection],
    forgotten: list[Connection],
    have_database: bool,
) -> tuple[list[str], bool, str | None]:
    """(the accounts a consent must match, whether the recorded account could be replaced, the
    recorded account), from the database and the keyring (D2.9). Nothing is changed here.

    A credential that is already stored with no account on record anywhere (every install made
    before the principal was recorded, consenting without a database) cannot be checked, so the
    consent fails closed rather than trusting whichever account the browser picks.

    The recorded account could be replaced only when the database shows no live Google
    connection and the recorded account is the account of one of the forgotten ones: it then
    belongs to nothing that is still live. A forgotten connection of some other account proves
    nothing about it. Whether it is replaced is the owner's explicit say-so
    (`--replace-recorded-account`), because a stale database copy or a wrong `--owner` shows
    the same picture while the real database has a live connection that would then read
    another mailbox. The replacement itself happens in `run_consent`, after the new account
    is verified."""
    accounts = {c.provider_principal.strip().casefold(): c.provider_principal for c in live}
    recorded = secrets_.get(PRINCIPAL_KEY)
    if (
        secrets_.get(REFRESH_TOKEN_KEY) is not None
        and not accounts
        and recorded is None
        and not (have_database and forgotten)
    ):
        raise _UnrecordedCredential(
            ErrorCategory.PERMISSION_DENIED,
            "a Google credential is already stored but its account is not on record; run "
            "`john google consent --db <pa.db> --owner <owner>` so it can be checked against "
            "the connection, or delete the stored google_* entries and consent again",
        )
    replaceable = (
        have_database
        and not live
        and recorded is not None
        and any(_same_account_text(recorded, c.provider_principal) for c in forgotten)
    )
    return list(accounts.values()), replaceable, recorded


def terminal_confirm() -> Callable[[str], bool] | None:
    """A y/N prompt (No by default) when a person is at the keyboard, else None: a piped or
    closed stdin never answers for the owner."""
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return None
    except (AttributeError, ValueError, OSError):
        return None

    def ask(question: str) -> bool:
        try:
            answer = input(f"{question} [y/N] ")
        except (EOFError, OSError):
            return False
        return answer.strip().lower() in {"y", "yes"}

    return ask


def _resolve_unrecorded(
    refusal: PaError,
    store: SecretStore,
    transport: httpx.AsyncBaseTransport | None,
    confirm: Callable[[str], bool] | None,
    emit: Callable[[str], None],
) -> None:
    """The stored credential has no account on record. If one fresh refresh proves it dead, offer
    to clear it (only the sign-in, y/N, default No); on any doubt the original refusal stands."""
    try:
        asyncio.run(check_stored_sign_in(store, transport))
    except SignInExpired as dead:
        if confirm is None:
            raise refusal from None
        emit(dead.failure.message)
        if not confirm("Clear the expired Google sign-in and sign in again?"):
            raise PaError(ErrorCategory.PERMISSION_DENIED, dead.failure.message) from None
        clear_expired_sign_in(store, dead.refresh_token)
        emit("cleared the expired sign-in; the OAuth client is kept")
        return
    except PaError as other:
        emit(other.failure.message)
        raise refusal from None
    raise refusal  # the token works: the refusal is about the missing account, not the token


def run_google_command(
    args: argparse.Namespace,
    emit: Callable[[str], None],
    *,
    secret_store: SecretStore | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    opener: Callable[[str], object] | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> int:
    """`pa google import-client|consent`. Emits a client ID tail, scopes and an expiry; never a
    token, a secret, a response body or an account. The keywords are for tests.

    `consent --db <pa.db> --owner <id>` compares the account the browser consents as with the
    owner's stored Google connections before anything is stored, and on success resumes them
    with the verified account (the repository refuses a different one again).

    `confirm` answers the y/N question that offers to clear a sign-in Google has just proven
    dead; without it (no terminal) such a credential is refused as before and nothing is cleared."""
    offer_replace = False
    try:
        store = secret_store if secret_store is not None else _open_store()
        if args.google_command == "import-client":
            tail = import_client(args.path, store)
            emit(f"imported client ending ...{tail} into the keyring")
            emit("delete the downloaded client_secret file now; it is no longer needed")
            return 0

        def open_browser(url: str) -> bool:
            emit("opening your browser; if it does not open, paste this URL into it:")
            emit(url)
            return _default_opener(url)

        db: Path | None = getattr(args, "db", None)
        owner: str | None = getattr(args, "owner", None)
        if (db is None) != (owner is None):
            raise PaError(ErrorCategory.INVALID_INPUT, "give --db and --owner together, or neither")
        live: list[Connection] = []
        forgotten: list[Connection] = []
        if db is not None and owner is not None:
            live, forgotten = _stored_google_connections(db, owner)
        try:
            expected, replaceable, recorded = _expected_accounts(
                store, live, forgotten, db is not None
            )
        except _UnrecordedCredential as refusal:
            _resolve_unrecorded(refusal, store, transport, confirm, emit)
            expected, replaceable, recorded = _expected_accounts(
                store, live, forgotten, db is not None
            )
        explicit = bool(getattr(args, "replace_recorded_account", False))
        replacing = replaceable and explicit
        if replacing and recorded is not None:
            emit(
                f"replacing the recorded account {_mask(recorded)}: "
                "every connection of it is forgotten in this database"
            )
        elif replaceable:
            offer_replace = True
        result = asyncio.run(
            run_consent(
                store,
                transport=transport,
                opener=opener if opener is not None else open_browser,
                verify_principal=True,
                expected_principal=expected or None,
                replace_recorded_principal=replacing,
            )
        )
        resumed = _resume_connections(db, owner, live, result.principal)
    except PaError as exc:
        emit(str(exc))
        if offer_replace:
            emit(
                "if that account was forgotten on purpose and the database shown is the real one, "
                "repeat with --replace-recorded-account"
            )
        return 1
    emit("granted scopes:")
    for scope in result.granted_scopes:
        emit(f"  {scope}")
    emit(f"first access token expires at {result.access_expires_at.isoformat()}")
    emit("refresh token stored in the keyring (not shown)")
    if resumed:
        emit(f"{resumed} existing connection(s) resumed with the verified account")
    return 0


def _resume_connections(
    db: Path | None, owner: str | None, live: list[Connection], principal: str | None
) -> int:
    """Resume the live Google connections the consent was run for: the revoked ones (their
    consent is what lapsed). A deliberately paused connection stays paused; an active one only
    has the account compared again. The repository compares the account on every call, so a
    mismatch cannot slip through this path either. Returns how many were resumed."""
    if db is None or owner is None or principal is None or not live:
        return 0
    from pa.db.store import open_store

    ctx = issue_trusted_context(OwnerId(owner), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    resumed = 0
    with open_store(db) as store:
        for connection in live:
            if connection.state is ConnectionState.PAUSED:
                continue
            store.connections.set_connection_state(
                ctx,
                connection.connection_id,
                ConnectionState.ACTIVE,
                datetime.now(UTC),
                verified_principal=principal,
            )
            resumed += connection.state is ConnectionState.REVOKED
    return resumed
