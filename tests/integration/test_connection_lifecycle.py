"""D2.9: the connection lifecycle (AD-16): forgotten is terminal, and a re-consent by a different
account never inherits the old connection's sync position.

Acceptance 1 and 2 of the slice brief. Real databases in `tmp_path`, a dict-backed fake keyring
and `httpx.MockTransport` playing Google; nothing touches the network, the Credential Manager or
the runtime data folder. Every identifier is synthetic.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.app import build_parser
from pa.connectors import google_auth
from pa.connectors.google_auth import (
    CALENDAR_SCOPE,
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GMAIL_SCOPE,
    PRINCIPAL_KEY,
    REFRESH_TOKEN_KEY,
    ConsentResult,
    check_reconsent_principal,
    run_consent,
    run_google_command,
)
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops.secrets import SecretStore
from tests.integration.test_deletion_manifest import MemoryBackend
from tests.unit.test_google_auth import (
    ACCESS_TOKEN,
    CLIENT_ID,
    CLIENT_SECRET,
    REFRESH_TOKEN,
    Browser,
    grant,
)

OWNER = OwnerId("owner_a")
OTHER_OWNER = OwnerId("owner_b")
CONN = ConnectionId("conn_mail")
PROVIDER = "mail_fixture"
PRINCIPAL = "synthetic.owner@example.test"
OTHER_PRINCIPAL = "synthetic.stranger@example.test"
NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
FINGERPRINT = "sha256:" + "ab" * 32

pytestmark = pytest.mark.anyio


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def connection(
    connection_id: ConnectionId = CONN,
    *,
    principal: str = PRINCIPAL,
    provider: str = PROVIDER,
    owner: OwnerId = OWNER,
) -> Connection:
    return Connection(
        connection_id=connection_id,
        owner_id=owner,
        provider=provider,
        provider_principal=principal,
        state=ConnectionState.ACTIVE,
        generation=1,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW)
    opened.connections.register_connection(ctx(), connection(), NOW)
    yield opened
    opened.close()


def put_cursor(store: Store, connection_id: ConnectionId = CONN, version: int = 3) -> None:
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_cursors (owner_id, connection_id, query_fingerprint,"
            " connection_generation, version, token, coverage, published_at)"
            " VALUES (?, ?, ?, 1, ?, 'synthetic-token', 'complete', '2026-10-27T09:00:00.000000Z')",
            (OWNER, connection_id, FINGERPRINT, version),
        )


def cursors(store: Store, connection_id: ConnectionId) -> list[tuple[int, str]]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT version, token FROM source_cursors WHERE owner_id = ? AND connection_id = ?",
            (OWNER, connection_id),
        ).fetchall()
    return [(row["version"], row["token"]) for row in rows]


def put_alias(store: Store, connection_id: ConnectionId, handle: str) -> None:
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO entities (owner_id, entity_id, display_name, created_at)"
            " VALUES (?, 'entity_1', 'Synthetic Person', '2026-10-27T09:00:00.000000Z')",
            (OWNER,),
        )
        conn.execute(
            "INSERT INTO identity_aliases (owner_id, connection_id, handle, entity_id,"
            " evidence_json, confirmed_at) VALUES (?, ?, ?, 'entity_1', '{}',"
            " '2026-10-27T09:00:00.000000Z')",
            (OWNER, connection_id, handle),
        )


def aliases(store: Store, connection_id: ConnectionId) -> list[str]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT handle FROM identity_aliases WHERE owner_id = ? AND connection_id = ?",
            (OWNER, connection_id),
        ).fetchall()
    return [row["handle"] for row in rows]


def state_of(store: Store, connection_id: ConnectionId = CONN) -> tuple[str, int]:
    found = store.connections.get_connection(ctx(), connection_id)
    assert found is not None
    return found.state.value, found.generation


# --- 1. forgotten is terminal -----------------------------------------------------------------


@pytest.mark.parametrize(
    "target", [ConnectionState.ACTIVE, ConnectionState.PAUSED, ConnectionState.REVOKED]
)
def test_a_forgotten_connection_cannot_be_moved_to_any_other_state(
    store: Store, target: ConnectionState
) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, NOW)
    forgotten = state_of(store)

    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(ctx(), CONN, target, NOW)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "consent again as a new connection" in caught.value.failure.message
    assert state_of(store) == forgotten  # the generation did not move


def test_the_terminal_refusal_wins_over_a_compare_and_set_mismatch(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, NOW)
    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(
            ctx(), CONN, ConnectionState.ACTIVE, NOW, expected=ConnectionState.PAUSED
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_forgetting_again_changes_nothing_and_is_not_an_error(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, NOW)
    forgotten = state_of(store)
    again = store.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, NOW)
    assert again.state is ConnectionState.FORGOTTEN
    assert state_of(store) == forgotten


def test_a_forgotten_connection_stays_forgotten_across_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "again.db"
    with open_store(path, now=NOW) as first:
        first.connections.register_connection(ctx(), connection(), NOW)
        first.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, NOW)
    with (
        open_store(path, now=NOW) as second,
        pytest.raises(PaError) as caught,
    ):
        second.connections.set_connection_state(ctx(), CONN, ConnectionState.ACTIVE, NOW)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_the_other_lifecycle_moves_still_work(store: Store) -> None:
    paused = store.connections.set_connection_state(ctx(), CONN, ConnectionState.PAUSED, NOW)
    revoked = store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    resumed = store.connections.set_connection_state(ctx(), CONN, ConnectionState.ACTIVE, NOW)
    assert [paused.generation, revoked.generation, resumed.generation] == [2, 3, 4]


# --- 2. wrong account on re-consent ----------------------------------------------------------


def test_a_different_principal_is_refused_and_the_old_cursor_stays_untouched(store: Store) -> None:
    put_cursor(store)
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    before = (state_of(store), cursors(store, CONN))

    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(
            ctx(), CONN, ConnectionState.ACTIVE, NOW, verified_principal=OTHER_PRINCIPAL
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "different account" in caught.value.failure.message
    assert OTHER_PRINCIPAL not in caught.value.failure.message  # no address in an error line
    assert PRINCIPAL not in caught.value.failure.message
    assert (state_of(store), cursors(store, CONN)) == before  # state, generation and cursor


def test_a_different_principal_gets_a_new_connection_with_no_inherited_position(
    store: Store,
) -> None:
    put_cursor(store)
    put_alias(store, CONN, "handle_old")
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    store.connections.register_connection(
        ctx(), connection(ConnectionId("conn_mail_second"), principal=OTHER_PRINCIPAL), NOW
    )

    second = ConnectionId("conn_mail_second")
    assert cursors(store, second) == []  # a rebuild, not a resume
    assert aliases(store, second) == []  # and no handle was confirmed for it
    assert aliases(store, CONN) == ["handle_old"]  # the old ones stay with the old one
    assert cursors(store, CONN) == [(3, "synthetic-token")]  # the old position is still the old one
    old = store.connections.get_connection(ctx(), CONN)
    assert old is not None
    assert old.provider_principal == PRINCIPAL  # never rewritten to the new account


def test_the_same_principal_resumes_with_its_cursor_and_a_new_generation(store: Store) -> None:
    put_cursor(store)
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    _, generation = state_of(store)

    resumed = store.connections.set_connection_state(
        ctx(), CONN, ConnectionState.ACTIVE, NOW, verified_principal=PRINCIPAL
    )
    assert resumed.state is ConnectionState.ACTIVE
    assert resumed.generation == generation + 1
    assert cursors(store, CONN) == [(3, "synthetic-token")]


def test_the_principal_comparison_ignores_case_and_padding(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    resumed = store.connections.set_connection_state(
        ctx(), CONN, ConnectionState.ACTIVE, NOW, verified_principal=f"  {PRINCIPAL.upper()} "
    )
    assert resumed.state is ConnectionState.ACTIVE


def test_the_principal_check_applies_even_when_the_state_would_not_change(store: Store) -> None:
    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(
            ctx(), CONN, ConnectionState.ACTIVE, NOW, verified_principal=OTHER_PRINCIPAL
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_an_empty_verified_principal_never_matches(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.REVOKED, NOW)
    for empty in ("", "   "):
        with pytest.raises(PaError):
            store.connections.set_connection_state(
                ctx(), CONN, ConnectionState.ACTIVE, NOW, verified_principal=empty
            )
    assert state_of(store)[0] == "revoked"


def test_list_connections_filters_by_provider_hides_forgotten_and_scopes_the_owner(
    store: Store,
) -> None:
    store.connections.register_connection(
        ctx(), connection(ConnectionId("conn_chat"), provider="chat_fixture"), NOW
    )
    store.connections.register_connection(
        ctx(OTHER_OWNER),
        connection(ConnectionId("conn_foreign"), owner=OTHER_OWNER),
        NOW,
    )
    store.connections.register_connection(
        ctx(), connection(ConnectionId("conn_gone"), principal=OTHER_PRINCIPAL), NOW
    )
    store.connections.set_connection_state(
        ctx(), ConnectionId("conn_gone"), ConnectionState.FORGOTTEN, NOW
    )

    mail = store.connections.list_connections(ctx(), provider=PROVIDER)
    assert [c.connection_id for c in mail] == [CONN]
    everything = store.connections.list_connections(ctx())
    assert {c.connection_id for c in everything} == {CONN, ConnectionId("conn_chat")}
    with_forgotten = store.connections.list_connections(ctx(), include_forgotten=True)
    assert ConnectionId("conn_gone") in {c.connection_id for c in with_forgotten}
    assert ConnectionId("conn_foreign") not in {c.connection_id for c in with_forgotten}


# --- 2. the Google consent path --------------------------------------------------------------

PROFILE_PATH = "/gmail/v1/users/me/profile"


class Google:
    """Token endpoint and `users.getProfile` in one mock transport."""

    def __init__(self, mailbox: str, *, profile_status: int = 200) -> None:
        self.mailbox = mailbox
        self.profile_status = profile_status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(
                200,
                json={
                    "access_token": ACCESS_TOKEN,
                    "expires_in": 3599,
                    "scope": f"{GMAIL_SCOPE} {CALENDAR_SCOPE}",
                    "token_type": "Bearer",
                    "refresh_token": REFRESH_TOKEN,
                },
            )
        if request.url.host == "gmail.googleapis.com" and request.url.path == PROFILE_PATH:
            if self.profile_status != 200:
                return httpx.Response(self.profile_status, json={"error": "synthetic"})
            return httpx.Response(200, json={"emailAddress": self.mailbox, "historyId": "77"})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def profile_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == PROFILE_PATH]


def keyring_store() -> SecretStore:
    store = SecretStore(MemoryBackend())
    store.set(CLIENT_ID_KEY, CLIENT_ID)
    store.set(CLIENT_SECRET_KEY, CLIENT_SECRET)
    return store


async def consent(
    secrets: SecretStore,
    google: Google,
    *,
    verify_principal: bool = False,
    expected_principal: str | None = None,
) -> ConsentResult:
    opener: Callable[[str], bool] = Browser(grant())
    return await run_consent(
        secrets,
        transport=google.transport,
        opener=opener,
        timeout_s=5.0,
        clock=VirtualClock(NOW),
        verify_principal=verify_principal,
        expected_principal=expected_principal,
    )


async def test_consent_records_the_verified_principal_beside_the_token() -> None:
    secrets, google = keyring_store(), Google(PRINCIPAL)
    result = await consent(secrets, google, verify_principal=True)
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN
    assert PRINCIPAL not in repr(result)  # the result never prints the address
    request = google.profile_requests()[0]
    assert request.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"


async def test_the_same_account_consenting_again_resumes() -> None:
    secrets, google = keyring_store(), Google(PRINCIPAL)
    await consent(secrets, google, verify_principal=True)
    secrets.set(REFRESH_TOKEN_KEY, "older-refresh-token")  # pragma: allowlist secret
    await consent(secrets, Google(PRINCIPAL.upper()), verify_principal=True)
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN  # replaced by the new grant


async def test_a_different_account_is_refused_and_nothing_in_the_keyring_changes() -> None:
    secrets = keyring_store()
    await consent(secrets, Google(PRINCIPAL), verify_principal=True)
    secrets.set(REFRESH_TOKEN_KEY, "token-of-the-first-account")  # pragma: allowlist secret

    with pytest.raises(PaError) as caught:
        await consent(secrets, Google(OTHER_PRINCIPAL), verify_principal=True)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "different account" in caught.value.failure.message
    for address in (PRINCIPAL, OTHER_PRINCIPAL):
        assert address not in caught.value.failure.message
    assert (
        secrets.get(REFRESH_TOKEN_KEY) == "token-of-the-first-account"
    )  # pragma: allowlist secret
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL


async def test_a_connections_stored_principal_is_checked_before_anything_is_stored() -> None:
    secrets = keyring_store()
    with pytest.raises(PaError) as caught:
        await consent(secrets, Google(OTHER_PRINCIPAL), expected_principal=PRINCIPAL)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert secrets.get(REFRESH_TOKEN_KEY) is None
    assert secrets.get(PRINCIPAL_KEY) is None

    await consent(secrets, Google(PRINCIPAL), expected_principal=PRINCIPAL)
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN


async def test_a_failing_profile_call_stores_nothing() -> None:
    secrets = keyring_store()
    with pytest.raises(PaError) as caught:
        await consent(secrets, Google(PRINCIPAL, profile_status=500), verify_principal=True)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert secrets.get(REFRESH_TOKEN_KEY) is None
    assert secrets.get(PRINCIPAL_KEY) is None


async def test_without_the_verification_flag_consent_behaves_as_before() -> None:
    secrets, google = keyring_store(), Google(PRINCIPAL)
    await consent(secrets, google)
    assert google.profile_requests() == []
    assert secrets.get(PRINCIPAL_KEY) is None


def test_the_principal_check_is_one_comparison_with_one_typed_refusal() -> None:
    check_reconsent_principal(PRINCIPAL, PRINCIPAL.upper())
    with pytest.raises(PaError) as caught:
        check_reconsent_principal(PRINCIPAL, OTHER_PRINCIPAL)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        check_reconsent_principal(PRINCIPAL, "")


# --- the command: `pa google consent --db --owner` --------------------------------------------

OLD_TOKEN = "token-of-the-first-account"  # pragma: allowlist secret


def gmail_database(
    tmp_path: Path,
    *,
    state: ConnectionState = ConnectionState.ACTIVE,
    principal: str = PRINCIPAL,
    with_cursor: bool = False,
) -> Path:
    path = tmp_path / "google.db"
    with open_store(path, now=NOW) as opened:
        opened.connections.register_connection(
            ctx(),
            connection(ConnectionId("conn_gmail"), principal=principal, provider="gmail"),
            NOW,
        )
        if with_cursor:
            put_cursor(opened, ConnectionId("conn_gmail"))
        if state is not ConnectionState.ACTIVE:
            opened.connections.set_connection_state(ctx(), ConnectionId("conn_gmail"), state, NOW)
    return path


def run_command(
    secrets: SecretStore,
    google: Google,
    *,
    db: Path | None = None,
    owner: str | None = None,
    opener: Callable[[str], object] | None = None,
    replace: bool = False,
) -> tuple[int, str]:
    args = argparse.Namespace(
        google_command="consent", db=db, owner=owner, replace_recorded_account=replace
    )
    out: list[str] = []
    code = run_google_command(
        args,
        out.append,
        secret_store=secrets,
        transport=google.transport,
        opener=opener if opener is not None else Browser(grant()),
    )
    return code, "\n".join(out)


def installed(*, principal: str | None) -> SecretStore:
    """An install that already holds a credential; `principal=None` is every pre-D2.9 install."""
    secrets = keyring_store()
    secrets.set(REFRESH_TOKEN_KEY, OLD_TOKEN)
    if principal is not None:
        secrets.set(PRINCIPAL_KEY, principal)
    return secrets


def test_a_pre_existing_install_consenting_as_another_account_is_refused_and_nothing_is_stored(
    tmp_path: Path,
) -> None:
    """No `google_principal` in the keyring (every install made before it existed): the
    connection's own principal in the database is what the new account is compared with."""
    db = gmail_database(tmp_path, with_cursor=True)
    secrets, google = installed(principal=None), Google(OTHER_PRINCIPAL)

    code, output = run_command(secrets, google, db=db, owner=str(OWNER))

    assert code == 1
    assert "different account" in output
    assert PRINCIPAL not in output and OTHER_PRINCIPAL not in output
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN
    assert secrets.get(PRINCIPAL_KEY) is None
    with open_store(db, now=NOW) as reopened:
        found = reopened.connections.get_connection(ctx(), ConnectionId("conn_gmail"))
        assert found is not None
        assert (found.state, found.generation, found.provider_principal) == (
            ConnectionState.ACTIVE,
            1,
            PRINCIPAL,
        )
        assert cursors(reopened, ConnectionId("conn_gmail")) == [(3, "synthetic-token")]


def test_a_stored_credential_with_no_account_on_record_and_no_database_fails_closed(
    tmp_path: Path,
) -> None:
    secrets, google = installed(principal=None), Google(OTHER_PRINCIPAL)

    code, output = run_command(secrets, google)

    assert code == 1
    assert "not on record" in output
    # Refused before any browser consent or account read. The only call is the one fresh refresh
    # that checks whether the stored sign-in is dead (D1.4 fix); it works here, so nothing clears.
    assert [r.url.host for r in google.requests] == ["oauth2.googleapis.com"]
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN
    assert secrets.get(PRINCIPAL_KEY) is None


def test_the_same_account_resumes_its_revoked_connection_with_the_cursor_intact(
    tmp_path: Path,
) -> None:
    db = gmail_database(tmp_path, state=ConnectionState.REVOKED, with_cursor=True)
    secrets, google = installed(principal=None), Google(PRINCIPAL.upper())

    code, output = run_command(secrets, google, db=db, owner=str(OWNER))

    assert code == 0, output
    assert "1 existing connection(s) resumed" in output
    assert PRINCIPAL not in output.lower()
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN  # the new grant replaced the old token
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL.upper()
    with open_store(db, now=NOW) as reopened:
        found = reopened.connections.get_connection(ctx(), ConnectionId("conn_gmail"))
        assert found is not None
        assert (found.state, found.generation) == (ConnectionState.ACTIVE, 3)
        assert cursors(reopened, ConnectionId("conn_gmail")) == [(3, "synthetic-token")]


def test_a_keyring_principal_alone_is_enough_to_refuse_when_no_database_is_given() -> None:
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)
    code, output = run_command(secrets, google)
    assert code == 1 and "different account" in output
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_when_every_google_connection_was_forgotten_the_owner_may_consent_as_another_account(
    tmp_path: Path,
) -> None:
    """With the explicit flag, the stale principal that belonged to nothing live is replaced by
    the new one, and the output names the replaced account only in masked form."""
    db = gmail_database(tmp_path, state=ConnectionState.FORGOTTEN)
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)

    code, output = run_command(secrets, google, db=db, owner=str(OWNER), replace=True)

    assert code == 0, output
    assert "replacing the recorded account s***@e***.test" in output
    assert PRINCIPAL not in output and OTHER_PRINCIPAL not in output
    assert secrets.get(PRINCIPAL_KEY) == OTHER_PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN
    assert "resumed" not in output  # the forgotten connection is never reactivated


def forgotten_database(tmp_path: Path, principal: str) -> Path:
    return gmail_database(tmp_path, state=ConnectionState.FORGOTTEN, principal=principal)


def test_a_stale_database_copy_cannot_swap_the_account_without_the_explicit_flag(
    tmp_path: Path,
) -> None:
    """The picture "no live Google connection, the recorded account is a forgotten one" is also
    what a stale copy of the database, or a wrong --owner, looks like while the real database
    has a live connection. Without --replace-recorded-account a different account is refused."""
    db = forgotten_database(tmp_path, PRINCIPAL)
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)

    code, output = run_command(secrets, google, db=db, owner=str(OWNER))

    assert code == 1 and "different account" in output
    assert "--replace-recorded-account" in output  # the way forward is named, not taken
    assert PRINCIPAL not in output and OTHER_PRINCIPAL not in output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_the_flag_needs_a_forgotten_connection_of_the_recorded_account(tmp_path: Path) -> None:
    db = forgotten_database(tmp_path, OTHER_PRINCIPAL)  # forgotten, but not the recorded one
    secrets, google = installed(principal=PRINCIPAL), Google("third.account@example.test")

    code, output = run_command(secrets, google, db=db, owner=str(OWNER), replace=True)

    assert code == 1 and "different account" in output
    assert "replacing the recorded account" not in output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_the_flag_does_not_override_a_live_connection(tmp_path: Path) -> None:
    db = gmail_database(tmp_path)  # a live connection of the recorded account
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)

    code, output = run_command(secrets, google, db=db, owner=str(OWNER), replace=True)

    assert code == 1 and "different account" in output
    assert "replacing the recorded account" not in output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL


def test_the_flag_changes_nothing_when_the_same_account_consents(tmp_path: Path) -> None:
    db = forgotten_database(tmp_path, PRINCIPAL)
    secrets, google = installed(principal=PRINCIPAL), Google(PRINCIPAL)
    code, output = run_command(secrets, google, db=db, owner=str(OWNER), replace=True)
    assert code == 0, output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL


def test_the_parser_takes_the_replace_flag_and_it_is_off_by_default() -> None:
    parser = build_parser()
    assert parser.parse_args(["google", "consent"]).replace_recorded_account is False
    on = parser.parse_args(["google", "consent", "--replace-recorded-account"])
    assert on.replace_recorded_account is True


def test_a_consent_that_is_denied_leaves_the_recorded_principal_in_place(tmp_path: Path) -> None:
    """The stale principal is replaced only after the new account is verified, never before."""
    db = forgotten_database(tmp_path, PRINCIPAL)
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)
    denied = Browser(lambda params: f"error=access_denied&state={params['state']}")

    code, _ = run_command(secrets, google, db=db, owner=str(OWNER), opener=denied, replace=True)

    assert code == 1
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_a_consent_that_times_out_leaves_the_recorded_principal_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = forgotten_database(tmp_path, PRINCIPAL)
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)
    real = google_auth.run_consent

    async def quick(store: SecretStore, **kwargs: Any) -> ConsentResult:
        return await real(store, timeout_s=0.3, **kwargs)

    monkeypatch.setattr(google_auth, "run_consent", quick)
    code, output = run_command(
        secrets,
        google,
        db=db,
        owner=str(OWNER),
        opener=lambda url: True,  # nobody answers
        replace=True,
    )
    assert code == 1 and "timed out" in output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_a_failing_profile_call_leaves_the_recorded_principal_in_place(tmp_path: Path) -> None:
    db = forgotten_database(tmp_path, PRINCIPAL)
    secrets = installed(principal=PRINCIPAL)
    code, _ = run_command(
        secrets,
        Google(OTHER_PRINCIPAL, profile_status=500),
        db=db,
        owner=str(OWNER),
        replace=True,
    )
    assert code == 1
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL


def test_a_forgotten_connection_of_a_different_account_does_not_clear_the_real_principal(
    tmp_path: Path,
) -> None:
    """The database shows account B forgotten, the keyring says account A: that proves nothing
    about A, so a consent as account C is refused and A stays on record."""
    db = forgotten_database(tmp_path, OTHER_PRINCIPAL)
    secrets, google = installed(principal=PRINCIPAL), Google("third.account@example.test")

    code, output = run_command(secrets, google, db=db, owner=str(OWNER), replace=True)

    assert code == 1 and "different account" in output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_a_paused_connection_stays_paused_after_a_consent(tmp_path: Path) -> None:
    db = gmail_database(tmp_path, state=ConnectionState.PAUSED, with_cursor=True)
    secrets, google = installed(principal=None), Google(PRINCIPAL)

    code, output = run_command(secrets, google, db=db, owner=str(OWNER))

    assert code == 0, output
    assert "resumed" not in output
    assert secrets.get(REFRESH_TOKEN_KEY) == REFRESH_TOKEN  # the consent itself went through
    with open_store(db, now=NOW) as reopened:
        found = reopened.connections.get_connection(ctx(), ConnectionId("conn_gmail"))
        assert found is not None
        assert (found.state, found.generation) == (ConnectionState.PAUSED, 2)
        assert cursors(reopened, ConnectionId("conn_gmail")) == [(3, "synthetic-token")]


def test_an_active_connection_is_checked_but_not_counted_as_resumed(tmp_path: Path) -> None:
    db = gmail_database(tmp_path)
    secrets, google = installed(principal=None), Google(PRINCIPAL)
    code, output = run_command(secrets, google, db=db, owner=str(OWNER))
    assert code == 0 and "resumed" not in output
    with open_store(db, now=NOW) as reopened:
        found = reopened.connections.get_connection(ctx(), ConnectionId("conn_gmail"))
        assert found is not None and (found.state, found.generation) == (
            ConnectionState.ACTIVE,
            1,
        )


def test_a_live_connection_keeps_protecting_even_when_another_one_was_forgotten(
    tmp_path: Path,
) -> None:
    db = gmail_database(tmp_path)
    with open_store(db, now=NOW) as opened:
        opened.connections.register_connection(
            ctx(),
            connection(ConnectionId("conn_old"), principal=OTHER_PRINCIPAL, provider="gmail"),
            NOW,
        )
        opened.connections.set_connection_state(
            ctx(), ConnectionId("conn_old"), ConnectionState.FORGOTTEN, NOW
        )
    secrets, google = installed(principal=PRINCIPAL), Google(OTHER_PRINCIPAL)
    code, _ = run_command(secrets, google, db=db, owner=str(OWNER))
    assert code == 1
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL  # not cleared: a live connection remains


def test_db_and_owner_go_together_and_a_missing_database_is_never_created(tmp_path: Path) -> None:
    secrets, google = installed(principal=PRINCIPAL), Google(PRINCIPAL)
    code, output = run_command(secrets, google, db=tmp_path / "x.db")
    assert code == 1 and "--db and --owner" in output
    code, output = run_command(secrets, google, db=tmp_path / "x.db", owner=str(OWNER))
    assert code == 1 and "no database" in output
    assert not (tmp_path / "x.db").exists()
    assert google.requests == []
    assert secrets.get(REFRESH_TOKEN_KEY) == OLD_TOKEN


def test_the_first_consent_of_a_fresh_install_needs_no_database_and_records_the_account() -> None:
    secrets, google = keyring_store(), Google(PRINCIPAL)
    code, output = run_command(secrets, google)
    assert code == 0, output
    assert secrets.get(PRINCIPAL_KEY) == PRINCIPAL
    assert PRINCIPAL not in output


def test_the_parser_takes_db_and_owner_for_consent() -> None:
    args = build_parser().parse_args(["google", "consent", "--db", "x.db", "--owner", "owner_a"])
    assert (args.db, args.owner) == (Path("x.db"), "owner_a")
    bare = build_parser().parse_args(["google", "consent"])
    assert (bare.db, bare.owner) == (None, None)
