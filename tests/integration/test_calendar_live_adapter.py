"""D4.15: the calendar adapter `pa run` registers, over a real database and `MockTransport`.

It decides on every call, from the owner's own state: the stored write consent, exactly one active
calendar connection, the account the connection was made for, and the owner's own action rows.
Anything missing fails closed (nothing is sent), and one owner's action id is nothing to another.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from pa.actions.adapters import KnownNotSent
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.proposals import ActionService
from pa.connectors.calendar_write import (
    ACCOUNT_CHANGED_REPLY,
    NO_WRITE_SCOPE_REPLY,
    LiveCalendarAdapter,
    build_google_sync_client,
)
from pa.connectors.google_auth import (
    CALENDAR_SCOPE,
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GMAIL_SCOPE,
    GOOGLE_SCOPES,
    GRANTED_SCOPES_KEY,
    PRINCIPAL_KEY,
    REFRESH_TOKEN_KEY,
)
from pa.core.ids import ConnectionId
from pa.core.models import Connection, ConnectionState, RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore
from tests.calendar_server import FakeCalendarServer
from tests.integration.d6_support import (
    CALENDAR_CONN,
    OTHER,
    OWNER,
    T0,
    World,
    build_world,
    ensure_calendar,
)
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.telegram_support import MemoryBackend

PROVIDER = "calendar_fixture"  # the provider of the synthetic calendar connection
PRINCIPAL = "principal_calendar"  # what ensure_calendar stores for the connection
TOKEN = "synthetic-access-token-5521"  # pragma: allowlist secret
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    ensure_calendar(world.store, world.ctx, T0)
    yield world
    world.store.close()


def secrets_with(
    scopes: tuple[str, ...] | None = GOOGLE_SCOPES, account: str | None = PRINCIPAL
) -> SecretStore:
    store = SecretStore(MemoryBackend())
    store.set(CLIENT_ID_KEY, "synthetic-client.apps.example.test")
    store.set(CLIENT_SECRET_KEY, "synthetic-client-secret")  # pragma: allowlist secret
    store.set(REFRESH_TOKEN_KEY, "synthetic-refresh-token")  # pragma: allowlist secret
    if scopes is not None:
        store.set(GRANTED_SCOPES_KEY, " ".join(scopes))
    if account is not None:
        store.set(PRINCIPAL_KEY, account)
    return store


class Wire:
    """The Google hosts behind one `MockTransport`: the token endpoint and the events API."""

    def __init__(self) -> None:
        self.server = FakeCalendarServer()
        self.token_requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            self.token_requests += 1
            return httpx.Response(
                200,
                json={
                    "access_token": TOKEN,
                    "expires_in": 3599,
                    "scope": " ".join(GOOGLE_SCOPES),
                },
            )
        return self.server(request)


def adapter_for(w: World, store: SecretStore, wire: Wire | None = None) -> LiveCalendarAdapter:
    wire = wire or Wire()
    return LiveCalendarAdapter(
        store,
        lambda: w.store,
        OWNER,
        RuntimeMode.FIXTURE,
        clock=w.clock,
        provider=PROVIDER,
        client=build_google_sync_client(httpx.MockTransport(wire)),
    )


def propose_create(w: World, intent: str = "chat:1"):
    payload = calendar_create_payload(
        OWNER,
        calendar_id="primary",
        intent_key=intent,
        title="Dentist",
        start=START,
        end=START + timedelta(hours=1),
    )
    return w.actions.propose(w.ctx, payload, intent_key=intent, now=w.clock.now()), payload


# --- ready --------------------------------------------------------------------------------------


def test_with_consent_one_calendar_and_the_right_account_it_writes_and_reads_back(
    w: World,
) -> None:
    wire = Wire()
    adapter = adapter_for(w, secrets_with(), wire)
    assert adapter.problem() is None and adapter.health() is None
    assert adapter.connection_id == str(CALENDAR_CONN)  # the connection the proposal targeted
    proposed, payload = propose_create(w)
    ack = adapter.execute(payload, proposed.proposal.action_id)
    assert wire.server.events  # the one event exists at the provider
    (found,) = adapter.lookup(proposed.proposal.action_id)  # reconcile reads it by its own ID
    assert found.provider_reference == ack.provider_reference
    event_id = payload.arguments["event_key"]
    held = adapter.readback(str(event_id))
    assert held is not None and held.summary == "Dentist"


# --- fail closed ----------------------------------------------------------------------------------


def test_without_the_write_scope_nothing_is_sent_and_the_reply_names_the_command(
    w: World,
) -> None:
    wire = Wire()
    adapter = adapter_for(w, secrets_with((GMAIL_SCOPE, CALENDAR_SCOPE)), wire)
    assert (
        adapter.problem() == NO_WRITE_SCOPE_REPLY and "john google consent" in NO_WRITE_SCOPE_REPLY
    )
    proposed, payload = propose_create(w)
    with pytest.raises(KnownNotSent):
        adapter.execute(payload, proposed.proposal.action_id)
    assert adapter.lookup(proposed.proposal.action_id) == ()
    with pytest.raises(PaError) as caught:  # "unreadable" is never "the event is gone"
        adapter.readback("anything")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert wire.server.requests == [] and wire.token_requests == 0


def test_with_no_calendar_connection_the_adapter_names_none_and_sends_nothing(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path)  # no calendar connection registered
    try:
        wire = Wire()
        adapter = adapter_for(world, secrets_with(), wire)
        assert adapter.connection_id == ""  # the outbox refuses an adapter that names none
        assert adapter.problem() is None  # not a consent problem; the caller says "no calendar"
        assert adapter.health() is None  # and no standing health line for it
        with pytest.raises(KnownNotSent):
            adapter.execute(
                calendar_create_payload(
                    OWNER,
                    calendar_id="primary",
                    intent_key="chat:1",
                    title="Dentist",
                    start=START,
                    end=START + timedelta(hours=1),
                ),
                "act_none",
            )
        assert wire.server.requests == []
    finally:
        world.store.close()


@pytest.mark.parametrize("state", [ConnectionState.PAUSED, ConnectionState.FORGOTTEN])
def test_a_connection_that_is_not_active_is_not_used(w: World, state: ConnectionState) -> None:
    w.store.connections.set_connection_state(w.ctx, CALENDAR_CONN, state, T0)
    adapter = adapter_for(w, secrets_with())
    assert adapter.connection_id == ""


def test_two_active_calendar_connections_are_ambiguous_and_none_is_used(w: World) -> None:
    w.store.connections.register_connection(
        w.ctx,
        Connection(
            connection_id=ConnectionId("conn_calendar_two"),
            owner_id=OWNER,
            provider=PROVIDER,
            provider_principal="principal_two",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    wire = Wire()
    adapter = adapter_for(w, secrets_with(), wire)
    assert adapter.connection_id == ""
    _, payload = propose_create(w)
    with pytest.raises(KnownNotSent):
        adapter.execute(payload, "act_1")
    assert wire.server.requests == []


def test_another_account_in_the_keyring_is_refused_before_any_calendar_request(
    w: World,
) -> None:
    wire = Wire()
    adapter = adapter_for(w, secrets_with(account="someone.else@example.test"), wire)
    assert adapter.problem() == ACCOUNT_CHANGED_REPLY  # the connection is for another account
    assert adapter.health() == ACCOUNT_CHANGED_REPLY
    proposed, payload = propose_create(w)
    with pytest.raises((KnownNotSent, PaError)):
        adapter.execute(payload, proposed.proposal.action_id)
    assert wire.server.requests == []


def test_the_principal_is_the_connections_not_whatever_was_in_the_keyring_at_start(
    w: World,
) -> None:
    """A consent as another account after start-up changes the keyring but not the connection,
    so the next write is refused even though the adapter was built while the account matched."""
    store = secrets_with()
    wire = Wire()
    adapter = adapter_for(w, store, wire)
    proposed, payload = propose_create(w)
    adapter.execute(payload, proposed.proposal.action_id)
    sent = len(wire.server.requests)
    store.set(PRINCIPAL_KEY, "intruder@example.test")
    second_payload = calendar_create_payload(
        OWNER,
        calendar_id="primary",
        intent_key="chat:2",
        title="Other",
        start=START + timedelta(days=1),
        end=START + timedelta(days=1, hours=1),
    )
    with pytest.raises((KnownNotSent, PaError)):
        adapter.execute(second_payload, "act_2")
    assert len(wire.server.requests) == sent


def test_a_consent_made_after_start_up_takes_effect_on_the_next_call(w: World) -> None:
    store = secrets_with((GMAIL_SCOPE, CALENDAR_SCOPE))
    adapter = adapter_for(w, store)
    assert adapter.problem() == NO_WRITE_SCOPE_REPLY
    store.set(GRANTED_SCOPES_KEY, " ".join(GOOGLE_SCOPES))
    assert adapter.problem() is None


# --- one owner's action id is nothing to another (review note N3) ---------------------------------


def test_another_owners_action_id_finds_nothing_and_sends_nothing(w: World) -> None:
    other_conn = ConnectionId("conn_calendar_other")
    w.store.connections.register_connection(
        d6_ctx(OTHER),
        Connection(
            connection_id=other_conn,
            owner_id=OTHER,
            provider=PROVIDER,
            provider_principal="principal_other",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    foreign_payload = calendar_create_payload(
        OTHER,
        calendar_id="primary",
        intent_key="chat:9",
        title="Not yours",
        start=START,
        end=START + timedelta(hours=1),
    )
    foreign = ActionService(w.store).propose(
        d6_ctx(OTHER),
        foreign_payload,
        intent_key="chat:9",
        now=w.clock.now(),
        target_connection_id=other_conn,
    )
    wire = Wire()
    adapter = adapter_for(w, secrets_with(), wire)
    # The provider already holds an event with that very ID: only the owner scope stops a match.
    event_id = str(foreign_payload.arguments["event_key"])
    wire.server.seed(
        event_id, "Not yours", "2026-10-30T15:00:00+01:00", "2026-10-30T16:00:00+01:00", "e1"
    )
    assert adapter.lookup(foreign.proposal.action_id) == ()
    assert [r for r in wire.server.requests if r.method == "GET"] == []  # not even asked


# --- no secret in a repr or a log line ------------------------------------------------------------


def test_the_repr_and_the_logs_carry_no_token_or_account(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    adapter = adapter_for(w, secrets_with())
    proposed, payload = propose_create(w)
    adapter.execute(payload, proposed.proposal.action_id)
    everything = repr(adapter) + caplog.text
    assert TOKEN not in everything and PRINCIPAL not in everything
    assert "synthetic-refresh-token" not in everything
