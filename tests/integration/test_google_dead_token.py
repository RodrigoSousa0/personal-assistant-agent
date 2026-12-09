"""D1.4 fix: a stored Google sign-in that Google no longer accepts (Testing mode expires it
after seven days) must not leave `john google consent` and `john onboard google` stuck.

Everything is offline: a mock transport plays Google (token endpoint and Gmail's profile), a dict
keyring plays the Credential Manager. The token values are synthetic canaries; none may appear in
any output, log or error text.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from pa.connectors.google_auth import (
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GOOGLE_SCOPES,
    GRANTED_SCOPES_KEY,
    PRINCIPAL_KEY,
    REFRESH_TOKEN_KEY,
    SignInExpired,
    clear_expired_sign_in,
    run_google_command,
    token_failure,
)
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import PaError
from pa.db.store import open_store
from pa.ops import onboard
from pa.ops.onboard import StepState, run_onboard
from pa.ops.paths import RUN_BUSY_MESSAGE, database_path
from pa.ops.secrets import SecretStore
from tests.integration.test_connection_lifecycle import (
    OTHER_PRINCIPAL,
    PRINCIPAL,
    keyring_store,
)
from tests.integration.test_john_cli import ScriptedRich
from tests.integration.test_john_onboard import world_token
from tests.integration.test_onboard import World, make_world
from tests.integration.test_onboarding import MAILBOX, FakePrincipals, make_rig, set_up
from tests.unit.test_google_auth import (
    ACCESS_TOKEN,
    CLIENT_ID,
    CLIENT_SECRET,
    Browser,
    grant,
)

DEAD_TOKEN = "synthetic-dead-refresh-canary-5531"  # pragma: allowlist secret
NEW_TOKEN = "synthetic-new-refresh-canary-8842"  # pragma: allowlist secret
OLD_SCOPES = "synthetic-old-scopes"
CANARIES = (DEAD_TOKEN, NEW_TOKEN, CLIENT_SECRET, ACCESS_TOKEN)
EXPIRED = "consent expired or revoked"
COMMAND = "john google consent"


class Google:
    """Token endpoint (the refresh answer is chosen per test) and `users.getProfile`."""

    def __init__(self, refresh: str = "invalid_grant", account: str = MAILBOX) -> None:
        self.refresh = refresh
        self.account = account
        self.refreshes = 0
        self.exchanges = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            form = dict(httpx.QueryParams(request.content.decode()))
            scope = " ".join(GOOGLE_SCOPES)
            if form["grant_type"] == "refresh_token":
                self.refreshes += 1
                # The error bodies echo the token: it must still never reach any output.
                if self.refresh == "invalid_grant":
                    return httpx.Response(
                        400, json={"error": "invalid_grant", "error_description": DEAD_TOKEN}
                    )
                if self.refresh == "500":
                    return httpx.Response(500, text=DEAD_TOKEN)
                if self.refresh == "429":
                    return httpx.Response(429, text=DEAD_TOKEN)
                if self.refresh == "network":
                    raise httpx.ConnectError(DEAD_TOKEN)
                return httpx.Response(
                    200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599, "scope": scope}
                )
            self.exchanges += 1
            return httpx.Response(
                200,
                json={
                    "access_token": ACCESS_TOKEN,
                    "expires_in": 3599,
                    "scope": scope,
                    "refresh_token": NEW_TOKEN,
                },
            )
        if request.url.host == "gmail.googleapis.com":
            return httpx.Response(200, json={"emailAddress": self.account, "historyId": "1"})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def dead_store(*, principal: str | None = None) -> SecretStore:
    store = keyring_store()  # the OAuth client only
    store.set(REFRESH_TOKEN_KEY, DEAD_TOKEN)
    store.set(GRANTED_SCOPES_KEY, OLD_SCOPES)
    if principal is not None:
        store.set(PRINCIPAL_KEY, principal)
    return store


def run_cli(
    store: SecretStore, google: Google, *, confirm: Callable[[str], bool] | None
) -> tuple[int, str, Browser]:
    browser = Browser(grant())
    out: list[str] = []
    code = run_google_command(
        argparse.Namespace(google_command="consent", db=None, owner=None),
        out.append,
        secret_store=store,
        transport=google.transport,
        opener=browser,
        confirm=confirm,
    )
    return code, "\n".join(out), browser


def asker(answer: bool) -> tuple[Callable[[str], bool], list[str]]:
    asked: list[str] = []

    def confirm(question: str) -> bool:
        asked.append(question)
        return answer

    return confirm, asked


def no_canary(*texts: str) -> None:
    for text in texts:
        for canary in CANARIES:
            assert canary not in text


# --- B: `john google consent` ------------------------------------------------------------------


def test_a_dead_sign_in_with_yes_clears_only_the_two_entries_and_consents(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, google = dead_store(), Google()
    confirm, asked = asker(True)
    with caplog.at_level(logging.DEBUG):
        code, out, browser = run_cli(store, google, confirm=confirm)
    assert code == 0, out
    assert google.refreshes == 1 and google.exchanges == 1  # one proof, then the normal consent
    assert len(asked) == 1
    assert store.get(REFRESH_TOKEN_KEY) == NEW_TOKEN
    assert store.get(GRANTED_SCOPES_KEY) != OLD_SCOPES
    assert store.get(CLIENT_ID_KEY) == CLIENT_ID and store.get(CLIENT_SECRET_KEY) == CLIENT_SECRET
    assert store.get(PRINCIPAL_KEY) == MAILBOX  # the new account is recorded
    assert len(browser.urls) == 1 and EXPIRED in out
    assert any("cleared" in r.getMessage() for r in caplog.records)  # the event is logged
    no_canary(out, caplog.text)


def test_a_dead_sign_in_with_no_clears_nothing_and_shows_the_reason_and_the_command() -> None:
    store, google = dead_store(), Google()
    confirm, asked = asker(False)
    code, out, browser = run_cli(store, google, confirm=confirm)
    assert code == 1 and len(asked) == 1
    assert EXPIRED in out and COMMAND in out
    assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert store.get(GRANTED_SCOPES_KEY) == OLD_SCOPES
    assert browser.urls == [] and google.exchanges == 0
    no_canary(out)


def test_without_a_terminal_a_dead_sign_in_is_refused_as_before_and_nothing_is_cleared() -> None:
    store, google = dead_store(), Google()
    code, out, browser = run_cli(store, google, confirm=None)
    assert code == 1 and "not on record" in out
    assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert store.get(GRANTED_SCOPES_KEY) == OLD_SCOPES
    assert browser.urls == []
    no_canary(out)


@pytest.mark.parametrize("answer", ["500", "429", "network"])
def test_any_refresh_result_but_invalid_grant_clears_nothing_and_never_asks(answer: str) -> None:
    store, google = dead_store(), Google(refresh=answer)
    confirm, asked = asker(True)
    code, out, browser = run_cli(store, google, confirm=confirm)
    assert code == 1 and "not on record" in out  # today's refusal stands
    assert len(out.splitlines()) >= 2  # and the typed reason of the check came first
    assert asked == [] and browser.urls == []
    assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert store.get(GRANTED_SCOPES_KEY) == OLD_SCOPES
    no_canary(out)


def test_a_sign_in_that_still_works_is_not_cleared_even_when_the_owner_would_say_yes() -> None:
    store, google = dead_store(), Google(refresh="ok")
    confirm, asked = asker(True)
    code, out, _ = run_cli(store, google, confirm=confirm)
    assert code == 1 and "not on record" in out and asked == []
    assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN


def test_a_recorded_account_still_refuses_a_different_account() -> None:
    store, google = dead_store(principal=PRINCIPAL), Google(account=OTHER_PRINCIPAL)
    confirm, _ = asker(True)
    code, out, _ = run_cli(store, google, confirm=confirm)
    assert code == 1 and "different account" in out
    assert PRINCIPAL not in out and OTHER_PRINCIPAL not in out
    assert store.get(PRINCIPAL_KEY) == PRINCIPAL  # unchanged
    assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN  # the failed consent stored nothing new


# --- C and A: `john onboard google` ------------------------------------------------------------


def google_section(
    tmp_path: Path,
    store: SecretStore,
    google: Google,
    answers: list[str],
    *,
    tty: bool = True,
    prepare: Callable[[World], None] | None = None,
) -> tuple[int, ScriptedRich, Browser, World]:
    world = make_world(tmp_path)
    setup = ScriptedRich(answers=["owner_alice"], secrets=[world_token()])
    world.console = setup  # type: ignore[assignment]  # the world reads the pairing code from it
    seams = world.seams()
    seams.google_principals = FakePrincipals()
    seams.synthetic = True
    quick = run_onboard(None, non_interactive=False, console=setup, seams=seams, flow="quickstart")
    assert quick == 0, setup.text
    for key in (CLIENT_ID_KEY, CLIENT_SECRET_KEY, REFRESH_TOKEN_KEY, GRANTED_SCOPES_KEY):
        value = store.get(key)
        if value is not None:
            world.secrets.set(key, value)
    recorded = store.get(PRINCIPAL_KEY)
    if recorded is not None:
        world.secrets.set(PRINCIPAL_KEY, recorded)
    if prepare is not None:
        prepare(world)
    browser = Browser(grant())
    seams = world.seams()
    seams.google_principals = FakePrincipals()
    seams.synthetic = True
    seams.google_transport = google.transport
    seams.google_opener = browser
    console = ScriptedRich(answers=answers, secrets=[], tty=tty)
    code = run_onboard("google", non_interactive=not tty, console=console, seams=seams, flow=None)
    return code, console, browser, world


def test_onboarding_with_a_dead_sign_in_and_yes_clears_it_consents_and_connects(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    google = Google()
    with caplog.at_level(logging.DEBUG):
        code, console, browser, world = google_section(tmp_path, dead_store(), google, ["y"])
    assert code == 0, console.text
    assert EXPIRED in console.text  # the reason is shown before the offer
    assert world.secrets.get(REFRESH_TOKEN_KEY) == NEW_TOKEN
    assert world.secrets.get(CLIENT_ID_KEY) == CLIENT_ID  # the client was kept
    assert world.secrets.get(CLIENT_SECRET_KEY) == CLIENT_SECRET
    assert google.refreshes == 1 and google.exchanges == 1 and len(browser.urls) == 1
    assert console.states("google: consent") == [StepState.START, StepState.DONE]
    assert console.states("google: gmail") == [StepState.DONE]
    assert console.states("google: google_calendar") == [StepState.DONE]
    no_canary(console.text, caplog.text)


def test_onboarding_with_no_clears_nothing_and_shows_the_reason_and_the_command(
    tmp_path: Path,
) -> None:
    google = Google()
    code, console, browser, world = google_section(tmp_path, dead_store(), google, ["n"])
    assert code == 1
    assert EXPIRED in console.text and COMMAND in console.text
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert world.secrets.get(GRANTED_SCOPES_KEY) == OLD_SCOPES
    assert browser.urls == [] and google.exchanges == 0
    no_canary(console.text)


def test_onboarding_without_a_terminal_refuses_and_clears_nothing(tmp_path: Path) -> None:
    google = Google()
    code, console, browser, world = google_section(tmp_path, dead_store(), google, [], tty=False)
    assert code == 1 and "keyboard" in console.text
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert browser.urls == [] and google.refreshes == 0


@pytest.mark.parametrize("answer", ["500", "network"])
def test_onboarding_stops_with_the_reason_when_the_check_is_not_invalid_grant(
    tmp_path: Path, answer: str
) -> None:
    google = Google(refresh=answer)
    code, console, browser, world = google_section(tmp_path, dead_store(), google, ["y"])
    assert code == 1
    text = " ".join(console.text.split())
    assert ("endpoint answered http 500" if answer == "500" else "request failed") in text.lower()
    assert "john onboard google" in text
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert browser.urls == [] and google.exchanges == 0
    assert not any("Clear the expired" in p for p in console.prompts)  # never offered
    no_canary(console.text)


def test_onboarding_with_a_working_sign_in_skips_consent_as_before(tmp_path: Path) -> None:
    google = Google(refresh="ok")
    code, console, browser, world = google_section(tmp_path, dead_store(), google, [])
    assert code == 0, console.text
    assert browser.urls == [] and google.exchanges == 0 and google.refreshes >= 1
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert console.states("google: consent") == []


def test_onboarding_with_a_recorded_other_account_still_refuses_the_new_account(
    tmp_path: Path,
) -> None:
    google = Google(account=OTHER_PRINCIPAL)
    store = dead_store(principal=PRINCIPAL)
    code, console, _, world = google_section(tmp_path, store, google, ["y"])
    text = " ".join(console.text.split())
    assert code == 1
    assert "Google did not finish the sign-in" in text and "different account" in text
    assert world.secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert world.secrets.get(REFRESH_TOKEN_KEY) is None  # cleared on yes, nothing new stored
    assert PRINCIPAL not in text and OTHER_PRINCIPAL not in text
    no_canary(text)


def test_the_onboard_failure_line_carries_the_connect_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = f"permission_denied: {EXPIRED}; run {COMMAND}"

    def failing(
        args: argparse.Namespace, settings: object, emit: Callable[[str], None], *_: object
    ) -> int:
        emit(reason)
        return 1

    monkeypatch.setattr(onboard, "run_onboarding_command", failing)
    code, console, _, _ = google_section(tmp_path, dead_store(), Google(refresh="ok"), [])
    text = " ".join(console.text.split())
    assert code == 1
    assert f"gmail could not be connected: {reason}" in text.lower()
    assert "john onboard google" in text


def test_the_clear_refuses_when_the_token_changed_between_the_check_and_the_yes() -> None:
    """TOCTOU: another window consented while the question was open; the new token survives."""
    store, google = dead_store(), Google()

    def swap_then_yes(_question: str) -> bool:
        store.set(REFRESH_TOKEN_KEY, NEW_TOKEN)
        return True

    code, out, browser = run_cli(store, google, confirm=swap_then_yes)
    assert code == 1 and "changed while you were asked" in out
    assert store.get(REFRESH_TOKEN_KEY) == NEW_TOKEN
    assert browser.urls == []
    no_canary(out)


def test_clear_expired_sign_in_needs_the_exact_token_that_was_tested() -> None:
    store = dead_store()
    for expected in (None, "", NEW_TOKEN):
        with pytest.raises(PaError):
            clear_expired_sign_in(store, expected)
        assert store.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    clear_expired_sign_in(store, DEAD_TOKEN)
    assert store.get(REFRESH_TOKEN_KEY) is None and store.get(GRANTED_SCOPES_KEY) is None
    assert store.get(CLIENT_ID_KEY) == CLIENT_ID


def test_onboarding_google_is_refused_while_john_run_holds_the_instance_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    google = Google()
    held = {"on": False}
    monkeypatch.setattr(onboard, "lock_is_held", lambda _db: held["on"])

    def prepare(_world: World) -> None:
        held["on"] = True

    code, console, browser, world = google_section(
        tmp_path, dead_store(), google, [], prepare=prepare
    )
    assert code == 1 and RUN_BUSY_MESSAGE.lower() in " ".join(console.text.split()).lower()
    assert google.refreshes == 0 and browser.urls == []
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN


@pytest.mark.parametrize("status", [401, 403, 200])
def test_invalid_grant_only_counts_as_dead_with_status_400(status: int) -> None:
    response = httpx.Response(status, json={"error": "invalid_grant"})
    failure = token_failure(response, refreshing=True)
    assert not isinstance(failure, SignInExpired)
    dead = token_failure(httpx.Response(400, json={"error": "invalid_grant"}), refreshing=True)
    assert isinstance(dead, SignInExpired)


def test_onboarding_does_not_offer_the_clear_when_forgotten_google_connections_exist(
    tmp_path: Path,
) -> None:
    def forget_one(world: World) -> None:
        db = database_path(world.settings(world.env_path))
        owner = OwnerId("owner_alice")
        trusted = issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        now = datetime(2026, 10, 27, 9, tzinfo=UTC)
        with open_store(db, now=now) as opened:
            made = Connection(
                connection_id=ConnectionId("conn_gmail_old"),
                owner_id=owner,
                provider="gmail",
                provider_principal=PRINCIPAL,
                state=ConnectionState.ACTIVE,
                generation=1,
            )
            opened.connections.register_connection(trusted, made, now)
            opened.connections.set_connection_state(
                trusted, made.connection_id, ConnectionState.FORGOTTEN, now
            )

    google = Google()
    code, console, browser, world = google_section(
        tmp_path, dead_store(), google, ["y"], prepare=forget_one
    )
    assert code == 1 and EXPIRED in console.text
    assert not any("Clear the expired" in p for p in console.prompts)
    assert world.secrets.get(REFRESH_TOKEN_KEY) == DEAD_TOKEN
    assert browser.urls == [] and google.exchanges == 0


def test_john_connect_gmail_message_is_unchanged(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, secrets=dead_store())
    rig.seams.principals = None
    rig.seams.transport = Google().transport
    set_up(rig)
    code, out = rig.run("connect", "gmail")
    assert code == 1
    assert out.strip().splitlines()[-1] == f"permission_denied: {EXPIRED}; run {COMMAND}"
    no_canary(out)
