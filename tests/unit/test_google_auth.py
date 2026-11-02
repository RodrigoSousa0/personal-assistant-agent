"""D1.4 acceptance 1-3 and 7: client import, PKCE loopback consent and token refresh.

Everything is offline: `httpx.MockTransport` plays Google, a dict-backed keyring backend plays
the Credential Manager and a fake opener plays the owner's browser (it calls the loopback
callback directly). No test contacts Google or opens a real browser. All values are synthetic.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import socket
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest

from pa import app
from pa.connectors import google_auth
from pa.connectors.base import AccessDenied
from pa.connectors.gmail import GmailMessageNotFound
from pa.connectors.google_auth import (
    CALENDAR_EVENTS_OWNED_SCOPE,
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_SCOPE,
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GMAIL_SCOPE,
    GOOGLE_SCOPES,
    GRANTED_SCOPES_KEY,
    REFRESH_TOKEN_KEY,
    ConsentResult,
    GoogleTokenSource,
    build_google_client,
    calendar_writes_granted,
    import_client,
    run_consent,
)
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore

CLIENT_ID = "1234567890-synthetic.apps.example.test"
CLIENT_SECRET = "synthetic-client-secret-0451"  # pragma: allowlist secret
REFRESH_TOKEN = "synthetic-refresh-token-9981"  # pragma: allowlist secret
ACCESS_TOKEN = "synthetic-access-token-7742"  # pragma: allowlist secret
WRITE_SCOPE = "https://www.googleapis.com/auth/gmail.send"
NOW = datetime(2026, 10, 26, 9, tzinfo=UTC)

# Sync tests carry no marker of their own; the async ones need the anyio plugin.
pytestmark = pytest.mark.anyio


class MemoryBackend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


def make_store() -> tuple[SecretStore, MemoryBackend]:
    backend = MemoryBackend()
    return SecretStore(backend), backend


def seeded_store() -> SecretStore:
    store, _ = make_store()
    store.set(CLIENT_ID_KEY, CLIENT_ID)
    store.set(CLIENT_SECRET_KEY, CLIENT_SECRET)
    return store


def refresh_store() -> SecretStore:
    store = seeded_store()
    store.set(REFRESH_TOKEN_KEY, REFRESH_TOKEN)
    store.set(GRANTED_SCOPES_KEY, " ".join(sorted(GOOGLE_SCOPES)))
    return store


def write_client_json(path: Path, body: object) -> Path:
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def installed_section() -> dict[str, object]:
    return {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "project_id": "synthetic-project",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }


# --- acceptance 1: client import --------------------------------------------------------------


def test_import_stores_two_keyring_entries_and_returns_only_the_id_tail(tmp_path: Path) -> None:
    store, backend = make_store()
    path = write_client_json(tmp_path / "client.json", {"installed": installed_section()})
    tail = import_client(path, store)
    assert tail == CLIENT_ID[-6:]
    assert store.get(CLIENT_ID_KEY) == CLIENT_ID
    assert store.get(CLIENT_SECRET_KEY) == CLIENT_SECRET
    assert len(backend.items) == 2
    assert path.exists()  # the owner's file stays where it was


def test_import_reads_at_most_64_kb_of_a_client_file(tmp_path: Path) -> None:
    store, backend = make_store()
    path = tmp_path / "huge.json"
    path.write_bytes(b'{"installed": {"client_id": "' + b"x" * 70_000 + b'"}}')
    with pytest.raises(PaError) as caught:
        import_client(path, store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "too large" in str(caught.value) and backend.items == {}


def test_import_refuses_a_web_client(tmp_path: Path) -> None:
    store, backend = make_store()
    path = write_client_json(tmp_path / "client.json", {"web": installed_section()})
    with pytest.raises(PaError) as caught:
        import_client(path, store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert backend.items == {}
    assert CLIENT_SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "text",
    ["not json at all", "[]", "{}", '{"installed": {"client_id": "x"}}', '{"installed": []}'],
)
def test_import_refuses_malformed_json(tmp_path: Path, text: str) -> None:
    store, backend = make_store()
    path = tmp_path / "client.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PaError) as caught:
        import_client(path, store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert backend.items == {}


def test_import_refuses_a_missing_file(tmp_path: Path) -> None:
    store, _ = make_store()
    with pytest.raises(PaError) as caught:
        import_client(tmp_path / "absent.json", store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_import_refuses_a_foreign_token_endpoint(tmp_path: Path) -> None:
    """The token endpoint is a constant of this code, so a downloaded file cannot redirect the
    client secret to another host."""
    section = installed_section()
    section["token_uri"] = "https://evil.example.test/token"
    store, backend = make_store()
    path = write_client_json(tmp_path / "client.json", {"installed": section})
    with pytest.raises(PaError) as caught:
        import_client(path, store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert backend.items == {}


def test_cli_import_prints_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _ = make_store()
    monkeypatch.setattr(google_auth, "_open_store", lambda: store)
    path = write_client_json(tmp_path / "client.json", {"installed": installed_section()})
    assert app.main(["google", "import-client", str(path)]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert CLIENT_ID[-6:] in text
    assert CLIENT_SECRET not in text
    assert CLIENT_ID not in text
    assert "delete" in text.lower()  # the reminder to remove the downloaded file


def test_cli_import_failure_is_typed_and_silent_about_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _ = make_store()
    monkeypatch.setattr(google_auth, "_open_store", lambda: store)
    path = write_client_json(tmp_path / "client.json", {"web": installed_section()})
    assert app.main(["google", "import-client", str(path)]) == 1
    out = capsys.readouterr()
    assert "invalid_input" in out.out
    assert CLIENT_SECRET not in out.out + out.err


# --- acceptance 2: consent ---------------------------------------------------------------------


def challenge_of(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def callback(redirect_uri: str, query: str) -> int:
    """GET the loopback callback as the owner's browser would (no proxy, no redirects)."""
    parts = urlsplit(redirect_uri)
    connection = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    try:
        connection.request("GET", f"{parts.path or '/'}?{query}")
        return connection.getresponse().status
    finally:
        connection.close()


def url_params(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Browser:
    """The fake opener: records the authorization URL, then answers it with `respond`."""

    def __init__(self, respond: Callable[[dict[str, str]], str | None]) -> None:
        self.urls: list[str] = []
        self.statuses: list[int] = []
        self._respond = respond

    def __call__(self, url: str) -> bool:
        self.urls.append(url)
        params = url_params(url)
        query = self._respond(params)
        if query is not None:
            self.statuses.append(callback(params["redirect_uri"], query))
        return True


def grant(code: str = "synthetic-code") -> Callable[[dict[str, str]], str]:
    return lambda params: f"code={code}&state={params['state']}"


class TokenEndpoint:
    def __init__(self, scope: str | None = None, refresh_token: str | None = REFRESH_TOKEN) -> None:
        self.requests: list[httpx.Request] = []
        self._scope = scope if scope is not None else " ".join(GOOGLE_SCOPES)
        self._refresh = refresh_token

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body: dict[str, object] = {
            "access_token": ACCESS_TOKEN,
            "expires_in": 3599,
            "scope": self._scope,
            "token_type": "Bearer",
        }
        if self._refresh is not None:
            body["refresh_token"] = self._refresh
        return httpx.Response(200, json=body)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def form(self, index: int = 0) -> dict[str, str]:
        return url_params("?" + self.requests[index].content.decode())


async def consent(
    store: SecretStore, browser: Browser, endpoint: TokenEndpoint, timeout_s: float = 5.0
) -> ConsentResult:
    return await run_consent(
        store,
        transport=endpoint.transport,
        opener=browser,
        timeout_s=timeout_s,
        clock=VirtualClock(NOW),
    )


async def test_consent_builds_a_pkce_url_with_the_read_scopes_and_the_calendar_write_scope() -> (
    None
):
    store, endpoint, browser = seeded_store(), TokenEndpoint(), Browser(grant())
    result = await consent(store, browser, endpoint)
    url = urlsplit(browser.urls[0])
    params = url_params(browser.urls[0])
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "accounts.google.com",
        "/o/oauth2/v2/auth",
    )
    assert params["code_challenge_method"] == "S256"
    # The narrow write scope is asked for. The broad `calendar.events` never is.
    assert set(params["scope"].split()) == {
        GMAIL_SCOPE,
        CALENDAR_SCOPE,
        CALENDAR_EVENTS_OWNED_SCOPE,
    }
    assert CALENDAR_EVENTS_SCOPE not in params["scope"].split()
    assert params["access_type"] == "offline"
    assert params["prompt"] == "consent"
    assert params["response_type"] == "code"
    assert params["client_id"] == CLIENT_ID
    redirect = urlsplit(params["redirect_uri"])
    assert redirect.scheme == "http"
    assert redirect.hostname == "127.0.0.1"
    assert redirect.port not in (None, 0)
    assert len(params["state"]) >= 32
    # the exchange proves the verifier that belongs to the challenge in the URL
    form = endpoint.form()
    assert challenge_of(form["code_verifier"]) == params["code_challenge"]
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "synthetic-code"
    assert form["redirect_uri"] == params["redirect_uri"]
    assert form["client_secret"] == CLIENT_SECRET
    assert result.granted_scopes == tuple(sorted(GOOGLE_SCOPES))
    assert browser.statuses == [200]
    assert endpoint.requests[0].url.host == "oauth2.googleapis.com"


async def test_consent_stores_the_refresh_token_and_scopes_and_no_access_token() -> None:
    store, endpoint = seeded_store(), TokenEndpoint()
    result = await consent(store, Browser(grant()), endpoint)
    assert store.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN
    assert set((store.get(GRANTED_SCOPES_KEY) or "").split()) == set(GOOGLE_SCOPES)
    assert result.access_expires_at == NOW + timedelta(seconds=3599)
    assert ACCESS_TOKEN not in repr(result)
    assert REFRESH_TOKEN not in repr(result)


async def test_each_consent_uses_a_fresh_state_and_verifier() -> None:
    first, second = Browser(grant()), Browser(grant())
    a, b = TokenEndpoint(), TokenEndpoint()
    await consent(seeded_store(), first, a)
    await consent(seeded_store(), second, b)
    assert url_params(first.urls[0])["state"] != url_params(second.urls[0])["state"]
    assert a.form()["code_verifier"] != b.form()["code_verifier"]


async def test_callback_with_a_wrong_state_is_refused_and_nothing_is_exchanged() -> None:
    store, endpoint = seeded_store(), TokenEndpoint()
    browser = Browser(lambda params: "code=forged&state=not-the-state")
    with pytest.raises(PaError) as caught:
        await consent(store, browser, endpoint, timeout_s=0.4)
    assert browser.statuses == [400]
    assert endpoint.requests == []  # the forged code was never sent to Google
    assert store.get(REFRESH_TOKEN_KEY) is None
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE  # the wait timed out


async def test_a_forged_callback_does_not_end_the_wait_for_the_real_one() -> None:
    store, endpoint = seeded_store(), TokenEndpoint()

    def respond(params: dict[str, str]) -> str:
        callback(params["redirect_uri"], "code=forged&state=wrong")
        return f"code=real&state={params['state']}"

    await consent(store, Browser(respond), endpoint)
    assert endpoint.form()["code"] == "real"
    assert store.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN


async def test_a_denied_consent_is_a_typed_error() -> None:
    store, endpoint = seeded_store(), TokenEndpoint()
    browser = Browser(lambda params: f"error=access_denied&state={params['state']}")
    with pytest.raises(PaError) as caught:
        await consent(store, browser, endpoint)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert endpoint.requests == []
    assert store.get(REFRESH_TOKEN_KEY) is None


async def test_no_callback_before_the_deadline_is_a_typed_timeout() -> None:
    store, endpoint = seeded_store(), TokenEndpoint()
    with pytest.raises(PaError) as caught:
        await consent(store, Browser(lambda params: None), endpoint, timeout_s=0.3)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "timed out" in str(caught.value)
    assert store.get(REFRESH_TOKEN_KEY) is None


async def test_a_grant_of_the_read_scopes_alone_is_valid_and_leaves_calendar_changes_off() -> None:
    store = seeded_store()
    endpoint = TokenEndpoint(scope=f"{GMAIL_SCOPE} {CALENDAR_SCOPE}")  # the owner unticked it
    result = await consent(store, Browser(grant()), endpoint)
    assert set(result.granted_scopes) == {GMAIL_SCOPE, CALENDAR_SCOPE}
    assert set((store.get(GRANTED_SCOPES_KEY) or "").split()) == {GMAIL_SCOPE, CALENDAR_SCOPE}
    assert calendar_writes_granted(result.granted_scopes) is False
    assert store.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN


@pytest.mark.parametrize(
    "write_scopes",
    [
        (CALENDAR_EVENTS_OWNED_SCOPE,),
        (CALENDAR_EVENTS_SCOPE,),  # the broader scope, held from an earlier consent
        (CALENDAR_EVENTS_OWNED_SCOPE, CALENDAR_EVENTS_SCOPE),
    ],
)
async def test_either_calendar_write_scope_turns_calendar_changes_on(
    write_scopes: tuple[str, ...],
) -> None:
    store = seeded_store()
    scope = " ".join((GMAIL_SCOPE, CALENDAR_SCOPE, *write_scopes))
    result = await consent(store, Browser(grant()), TokenEndpoint(scope=scope))
    assert calendar_writes_granted(result.granted_scopes) is True
    assert set((store.get(GRANTED_SCOPES_KEY) or "").split()) == set(scope.split())


def test_no_calendar_write_scope_means_calendar_changes_stay_off() -> None:
    assert calendar_writes_granted((GMAIL_SCOPE, CALENDAR_SCOPE)) is False
    assert calendar_writes_granted(()) is False
    assert calendar_writes_granted(("https://www.googleapis.com/auth/calendar",)) is False


async def test_a_full_grant_turns_calendar_changes_on() -> None:
    result = await consent(seeded_store(), Browser(grant()), TokenEndpoint())
    assert calendar_writes_granted(result.granted_scopes) is True


@pytest.mark.parametrize(
    "scope",
    [
        f"{GMAIL_SCOPE} {CALENDAR_EVENTS_SCOPE}",  # the calendar read scope is missing
        f"{CALENDAR_SCOPE} {CALENDAR_EVENTS_SCOPE}",  # the mail read scope is missing
        CALENDAR_EVENTS_SCOPE,
    ],
)
async def test_the_write_scope_never_stands_in_for_a_missing_read_scope(scope: str) -> None:
    store = seeded_store()
    with pytest.raises(PaError) as caught:
        await consent(store, Browser(grant()), TokenEndpoint(scope=scope))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.get(REFRESH_TOKEN_KEY) is None and store.get(GRANTED_SCOPES_KEY) is None


async def test_a_reply_missing_one_scope_is_refused_and_nothing_is_stored() -> None:
    store, endpoint = seeded_store(), TokenEndpoint(scope=GMAIL_SCOPE)
    with pytest.raises(PaError) as caught:
        await consent(store, Browser(grant()), endpoint)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.get(REFRESH_TOKEN_KEY) is None
    assert store.get(GRANTED_SCOPES_KEY) is None
    assert REFRESH_TOKEN not in str(caught.value)


async def test_a_reply_adding_a_write_scope_is_refused_and_nothing_is_stored() -> None:
    store = seeded_store()
    endpoint = TokenEndpoint(scope=f"{' '.join(GOOGLE_SCOPES)} {WRITE_SCOPE}")
    with pytest.raises(PaError) as caught:
        await consent(store, Browser(grant()), endpoint)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.get(REFRESH_TOKEN_KEY) is None
    assert store.get(GRANTED_SCOPES_KEY) is None


async def test_a_reply_without_a_refresh_token_is_refused() -> None:
    store, endpoint = seeded_store(), TokenEndpoint(refresh_token=None)
    with pytest.raises(PaError) as caught:
        await consent(store, Browser(grant()), endpoint)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.get(GRANTED_SCOPES_KEY) is None


async def test_the_exchange_error_never_echoes_the_response_body() -> None:
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": "invalid_grant", "error_description": ACCESS_TOKEN}
        )

    with pytest.raises(PaError) as caught:
        await run_consent(
            seeded_store(),
            transport=httpx.MockTransport(reject),
            opener=Browser(grant()),
            timeout_s=5.0,
            clock=VirtualClock(NOW),
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert ACCESS_TOKEN not in str(caught.value)


async def test_consent_without_an_imported_client_says_how_to_import() -> None:
    store, _ = make_store()
    browser = Browser(grant())
    with pytest.raises(PaError) as caught:
        await consent(store, browser, TokenEndpoint())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "import-client" in str(caught.value)
    assert browser.urls == []  # no browser is opened without a client


def test_the_callback_handler_drops_a_silent_connection_after_five_seconds() -> None:
    assert google_auth._CallbackHandler.timeout == 5  # pins the documented bound


async def test_a_silent_local_connection_neither_blocks_the_callback_nor_the_timeout() -> None:
    """A socket that connects and sends nothing must not hold up the real callback."""
    endpoint, silent = TokenEndpoint(), []

    def opener(url: str) -> bool:
        params = url_params(url)
        parts = urlsplit(params["redirect_uri"])
        sock = socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5)
        silent.append(sock)  # stays open and silent for the whole test
        callback(params["redirect_uri"], f"code=after-silence&state={params['state']}")
        return True

    try:
        started = time.monotonic()
        await run_consent(
            seeded_store(),
            transport=endpoint.transport,
            opener=opener,
            timeout_s=5.0,
            clock=VirtualClock(NOW),
        )
        assert time.monotonic() - started < 4  # not delayed by the 5 s handler timeout
    finally:
        for sock in silent:
            sock.close()
    assert endpoint.form()["code"] == "after-silence"


async def test_a_silent_connection_still_gives_the_typed_timeout_without_hanging() -> None:
    silent: list[socket.socket] = []

    def opener(url: str) -> bool:
        parts = urlsplit(url_params(url)["redirect_uri"])
        silent.append(socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5))
        return True

    try:
        started = time.monotonic()
        with pytest.raises(PaError) as caught:
            await run_consent(
                seeded_store(),
                transport=TokenEndpoint().transport,
                opener=opener,
                timeout_s=0.4,
                clock=VirtualClock(NOW),
            )
        assert time.monotonic() - started < 4  # shutdown did not wait for the silent socket
    finally:
        for sock in silent:
            sock.close()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "timed out" in str(caught.value)


async def test_a_failing_opener_does_not_end_the_wait() -> None:
    """A browser that cannot be started must not lose a consent the owner completes by hand."""
    endpoint = TokenEndpoint()

    def opener(url: str) -> bool:
        params = url_params(url)
        callback(params["redirect_uri"], f"code=by-hand&state={params['state']}")
        raise RuntimeError("no browser here")

    await run_consent(
        seeded_store(),
        transport=endpoint.transport,
        opener=opener,
        timeout_s=5.0,
        clock=VirtualClock(NOW),
    )
    assert endpoint.form()["code"] == "by-hand"


# --- acceptance 3: refresh ---------------------------------------------------------------------


def source_with(
    handler: Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]],
    store: SecretStore | None = None,
) -> tuple[GoogleTokenSource, VirtualClock]:
    client = build_google_client(httpx.MockTransport(handler))
    clock = VirtualClock(NOW)
    return GoogleTokenSource(store or refresh_store(), client, clock=clock), clock


async def test_refresh_returns_an_access_token_and_caches_it_in_memory() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "expires_in": 3599,
                "scope": f"{CALENDAR_SCOPE} {GMAIL_SCOPE}",
            },
        )

    source, clock = source_with(handler)
    assert await source.access_token() == ACCESS_TOKEN
    assert await source.access_token() == ACCESS_TOKEN
    assert len(seen) == 1
    form = url_params("?" + seen[0].content.decode())
    assert form["grant_type"] == "refresh_token"
    assert form["refresh_token"] == REFRESH_TOKEN
    assert source.scopes == frozenset({CALENDAR_SCOPE, GMAIL_SCOPE})
    clock.advance(timedelta(seconds=3600))  # past expiry: a new refresh
    await source.access_token()
    assert len(seen) == 2


async def test_invalid_grant_is_permission_denied_with_one_request_and_no_token_in_text() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            400, json={"error": "invalid_grant", "error_description": REFRESH_TOKEN}
        )

    source, _ = source_with(handler)
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "john google consent" in str(caught.value)
    assert len(seen) == 1  # no retry
    for text in (str(caught.value), repr(caught.value), repr(source), str(source)):
        assert REFRESH_TOKEN not in text
        assert CLIENT_SECRET not in text


async def test_the_access_token_is_not_in_the_repr_of_the_source() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599})

    source, _ = source_with(handler)
    await source.access_token()
    assert ACCESS_TOKEN not in repr(source)
    assert REFRESH_TOKEN not in repr(source)


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (429, ErrorCategory.RATE_LIMITED),
        (500, ErrorCategory.SOURCE_UNAVAILABLE),
        (503, ErrorCategory.SOURCE_UNAVAILABLE),
        (401, ErrorCategory.PERMISSION_DENIED),
    ],
)
async def test_refresh_failures_map_to_categories_without_retry(
    status: int, category: ErrorCategory
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=ACCESS_TOKEN)

    source, _ = source_with(handler)
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is category
    assert len(seen) == 1
    assert ACCESS_TOKEN not in str(caught.value)


async def test_six_concurrent_reads_that_meet_a_stale_token_cause_one_refresh() -> None:
    """D3.20b: each of six reads gets a 401 for the token it holds. Every one drops the token and
    asks for a new one; without a single flight that is six refreshes (and six tokens, each
    invalidating the last), with one the first refreshes and the rest take its result."""
    from pa.connectors.gmail_http import HttpGmailApi

    refreshes = 0

    async def api(request: httpx.Request) -> httpx.Response:
        nonlocal refreshes
        await anyio.sleep(0.01)  # a network round trip: the other reads get their turn
        if request.url.host == "oauth2.googleapis.com":
            refreshes += 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"access-{refreshes}",
                    "expires_in": 3599,
                },  # pragma: allowlist secret
            )
        if request.headers["Authorization"] == "Bearer access-1":  # the first token went stale
            return httpx.Response(401)
        return httpx.Response(404)  # a message that is gone: a clean, cheap answer

    source, _ = source_with(api)
    client = build_google_client(httpx.MockTransport(api))
    reader = HttpGmailApi(source, client)
    await source.access_token()  # one token in memory, as a running supervisor has
    assert refreshes == 1

    async def read(n: int) -> None:
        with pytest.raises(GmailMessageNotFound):
            await reader.get_message(f"m{n}")

    async with anyio.create_task_group() as group:
        for n in range(6):
            group.start_soon(read, n)

    assert refreshes == 2  # the first token, and one refresh for all six


async def test_a_read_that_was_refused_does_not_drop_a_token_someone_else_just_refreshed() -> None:
    source, _ = source_with(
        lambda r: httpx.Response(200, json={"access_token": "access-new", "expires_in": 3599})
    )
    assert await source.access_token() == "access-new"
    source.invalidate("access-old")  # a late 401 for a token that was already replaced
    assert await source.access_token() == "access-new"
    source.invalidate("access-new")
    assert source._token is None  # pyright: ignore[reportPrivateUsage] - the cached token


async def test_only_invalid_grant_and_a_missing_consent_end_the_batch_as_revoked() -> None:
    """D3.20b S4. `AccessDenied` is the refusal that keeps a staged batch: a 401 or a 403, and a
    token endpoint that refuses for any reason other than a dead grant."""
    revoked = httpx.Response(400, json={"error": "invalid_grant"})
    assert not isinstance(google_auth.token_failure(revoked, refreshing=True), AccessDenied)
    other = httpx.Response(401, json={"error": "invalid_client"})
    assert isinstance(google_auth.token_failure(other, refreshing=True), AccessDenied)
    for status in (401, 403):
        error = google_auth.map_http_error("calendar api", httpx.Response(status))
        assert isinstance(error, AccessDenied)
        assert error.category is ErrorCategory.PERMISSION_DENIED

    source, _ = source_with(lambda request: httpx.Response(500), store=seeded_store())
    with pytest.raises(PaError) as missing:
        await source.access_token()  # a client but no refresh token: no consent stored
    assert missing.value.category is ErrorCategory.PERMISSION_DENIED
    assert not isinstance(missing.value, AccessDenied)
    assert "no Google consent is stored" in str(missing.value)


async def test_a_refresh_that_grants_a_write_scope_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "expires_in": 3599,
                "scope": f"{GMAIL_SCOPE} {CALENDAR_SCOPE} {WRITE_SCOPE}",
            },
        )

    source, _ = source_with(handler)
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


async def test_a_refresh_without_a_scope_field_keeps_the_scopes_verified_at_consent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599})

    store = refresh_store()
    source, _ = source_with(handler, store=store)
    assert await source.access_token() == ACCESS_TOKEN
    assert source.scopes == frozenset(GOOGLE_SCOPES)  # the consent-time grant, not a guess
    assert store.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN


async def test_an_over_scoped_refresh_deletes_the_stored_grant() -> None:
    """A write scope on a refresh reply means the grant can no longer be trusted, so the refresh
    token is removed and neither this process nor the next can use it again."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "expires_in": 3599,
                "scope": f"{GMAIL_SCOPE} {CALENDAR_SCOPE} {WRITE_SCOPE}",
            },
        )

    store = refresh_store()
    source, _ = source_with(handler, store=store)
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.get(REFRESH_TOKEN_KEY) is None
    assert store.get(GRANTED_SCOPES_KEY) is None
    assert store.get(CLIENT_SECRET_KEY) == CLIENT_SECRET  # only the grant goes
    # the over-scoped access token was not kept, and a second try cannot refresh at all
    with pytest.raises(PaError) as again:
        await source.access_token()
    assert "john google consent" in str(again.value)
    assert len(seen) == 1


async def test_a_missing_scope_on_refresh_is_refused_but_keeps_the_token() -> None:
    """Fewer scopes is not more power: the grant stays, the probe just cannot run."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599, "scope": GMAIL_SCOPE}
        )

    store = refresh_store()
    source, _ = source_with(handler, store=store)
    with pytest.raises(PaError):
        await source.access_token()
    assert store.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN


async def test_refresh_without_stored_consent_says_to_consent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request without a refresh token")

    source, _ = source_with(handler, store=seeded_store())
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "john google consent" in str(caught.value)


async def test_a_network_failure_is_source_unavailable_without_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {REFRESH_TOKEN}")

    source, _ = source_with(handler)
    with pytest.raises(PaError) as caught:
        await source.access_token()
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert REFRESH_TOKEN not in str(caught.value)


async def test_invalidate_forces_a_new_refresh() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599})

    source, _ = source_with(handler)
    await source.access_token()
    source.invalidate()
    await source.access_token()
    assert len(seen) == 2


# --- the shared HTTP client: egress allow-list (H-4) ---------------------------------------------


def test_the_client_neither_follows_redirects_nor_reads_the_environment() -> None:
    client = build_google_client(httpx.MockTransport(lambda r: httpx.Response(200)))
    assert client.follow_redirects is False
    assert client.trust_env is False


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.test/token",
        "http://gmail.googleapis.com/gmail/v1/users/me/profile",  # not TLS
        "https://gmail.googleapis.com.evil.example.test/x",
        "https://accounts.google.com/o/oauth2/v2/auth",  # browser-only host, never fetched
    ],
)
async def test_a_request_to_a_host_outside_the_allow_list_is_refused_before_sending(
    url: str,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    client = build_google_client(httpx.MockTransport(handler))
    with pytest.raises(PaError) as caught:
        await client.get(url)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert seen == []


def test_the_parser_accepts_the_google_commands() -> None:
    parser = app.build_parser()
    assert parser.parse_args(["google", "consent"]).google_command == "consent"
    assert parser.parse_args(["probe", "gmail"]).name == "gmail"
    assert parser.parse_args(["probe", "calendar"]).name == "calendar"


async def test_a_refresh_stating_the_calendar_write_scope_keeps_the_grant_and_reports_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "expires_in": 3599,
                "scope": " ".join(GOOGLE_SCOPES),
            },
        )

    source, _ = source_with(handler)
    assert await source.access_token() == ACCESS_TOKEN
    assert calendar_writes_granted(source.scopes) is True
    assert REFRESH_TOKEN not in repr(source)
