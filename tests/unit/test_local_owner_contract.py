"""H1a-2 contract: the local owner connection constants and the repository's rules for it.

Real database in `tmp_path`; synthetic identifiers only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PRINCIPAL,
    LOCAL_OWNER_PROVIDER,
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
MAIL = ConnectionId("conn_mail")


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def make(connection_id: ConnectionId, provider: str, principal: str) -> Connection:
    return Connection(
        connection_id=connection_id,
        owner_id=OWNER,
        provider=provider,
        provider_principal=principal,
        state=ConnectionState.ACTIVE,
        generation=1,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW)
    opened.connections.register_connection(
        ctx(), make(LOCAL_OWNER_CONNECTION_ID, LOCAL_OWNER_PROVIDER, LOCAL_OWNER_PRINCIPAL), NOW
    )
    opened.connections.register_connection(ctx(), make(MAIL, "mail_fixture", "a@example.test"), NOW)
    yield opened
    opened.close()


def test_h1a2_constants_are_the_reserved_identity() -> None:
    assert LOCAL_OWNER_PROVIDER == "local_owner"
    assert LOCAL_OWNER_CONNECTION_ID == "conn_local_owner"
    assert LOCAL_OWNER_PRINCIPAL == "owner"


def test_h1a2_list_connections_hides_the_local_connection_unless_asked(store: Store) -> None:
    default = store.connections.list_connections(ctx())
    assert [c.connection_id for c in default] == [MAIL]
    by_provider = store.connections.list_connections(ctx(), provider=LOCAL_OWNER_PROVIDER)
    assert by_provider == ()
    everything = store.connections.list_connections(ctx(), include_local=True)
    assert {c.connection_id for c in everything} == {MAIL, LOCAL_OWNER_CONNECTION_ID}


@pytest.mark.parametrize(
    "target", [ConnectionState.FORGOTTEN, ConnectionState.PAUSED, ConnectionState.REVOKED]
)
def test_h1a2_the_local_connection_refuses_every_state_change(
    store: Store, target: ConnectionState
) -> None:
    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(ctx(), LOCAL_OWNER_CONNECTION_ID, target, NOW)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    row = store.connections.get_connection(ctx(), LOCAL_OWNER_CONNECTION_ID)
    assert row is not None
    assert (row.state, row.generation) == (ConnectionState.ACTIVE, 1)


def test_h1a2_other_connections_still_change_state(store: Store) -> None:
    changed = store.connections.set_connection_state(ctx(), MAIL, ConnectionState.PAUSED, NOW)
    assert changed.state is ConnectionState.PAUSED
