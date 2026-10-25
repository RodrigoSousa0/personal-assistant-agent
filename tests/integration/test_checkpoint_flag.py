"""F1: a post-erasure WAL checkpoint that an open reader keeps busy is recorded, not ignored.

A real second connection holds a read transaction on a `tmp_path` database, so SQLite really
reports the checkpoint as busy. The busy wait is shortened through an explicit helper; the
production constant is untouched.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_a")
CONN = ConnectionId("conn_chat")
EVENT = EventId("evt_1")
T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
BODY = "Synthetic checkpoint fixture message"
SHORT_BUSY_MS = 50


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def short_busy_wait(store: Store) -> None:
    """Make a blocked checkpoint give up after SHORT_BUSY_MS instead of BUSY_TIMEOUT_MS."""
    store.writer.run(lambda conn: conn.execute(f"PRAGMA busy_timeout = {SHORT_BUSY_MS}"))


def open_chat_store(path: Path) -> Store:
    store = open_store(path)
    store.connections.register_connection(
        ctx(),
        Connection(
            connection_id=CONN,
            owner_id=OWNER,
            provider="chat_fixture",
            provider_principal="principal_1",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    store.events.record_source_event(
        ctx(),
        SourceEvent(
            event_id=EVENT,
            owner_id=OWNER,
            connection_id=CONN,
            connection_generation=1,
            provider_id="msg_1",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id="chat_family",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=T0,
                zone="Europe/Brussels",
            ),
            observed_at=T0,
            content_hash=content_hash(BODY),
        ),
        BODY,
    )
    return store


def hold_read_snapshot(reader: sqlite3.Connection) -> None:
    """Open a read transaction that has seen the current WAL, so it pins the log."""
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM source_events").fetchone()


def flag_rows(store: Store) -> list[str]:
    with store.db.reader() as conn:
        return [r[0] for r in conn.execute("SELECT flag FROM maintenance_flags").fetchall()]


def erase(store: Store) -> None:
    assert erase_event_body(store, ctx(), EVENT) is True


def forget(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CONN, ConnectionState.FORGOTTEN, T0)


@pytest.mark.parametrize("remove", [erase, forget], ids=["erase", "forget"])
def test_a_busy_checkpoint_after_erase_or_forget_sets_a_flag_that_a_later_checkpoint_clears(
    tmp_path: Path, remove: Callable[[Store], None]
) -> None:
    with open_chat_store(tmp_path / "pa.db") as store:
        short_busy_wait(store)
        assert store.writer.checkpoint_pending() is False
        with store.db.reader() as reader:
            hold_read_snapshot(reader)

            remove(store)

            assert store.writer.checkpoint_pending() is True
            assert flag_rows(store) == ["wal_checkpoint_pending"]
            reader.execute("ROLLBACK")

        assert store.writer.checkpoint() is True
        assert store.writer.checkpoint_pending() is False
        assert flag_rows(store) == []


def test_repeated_busy_checkpoints_keep_a_single_flag_row(tmp_path: Path) -> None:
    with open_chat_store(tmp_path / "pa.db") as store:
        short_busy_wait(store)
        with store.db.reader() as reader:
            hold_read_snapshot(reader)
            erase(store)

            assert store.writer.checkpoint() is False
            assert store.writer.checkpoint() is False

            assert flag_rows(store) == ["wal_checkpoint_pending"]
            reader.execute("ROLLBACK")


def test_an_unblocked_erase_leaves_no_flag(tmp_path: Path) -> None:
    with open_chat_store(tmp_path / "pa.db") as store:
        erase(store)

        assert store.writer.checkpoint_pending() is False
        assert flag_rows(store) == []


def test_closing_the_database_clears_a_pending_flag_once_no_reader_remains(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pa.db"
    store = open_chat_store(path)
    short_busy_wait(store)
    with store.db.reader() as reader:
        hold_read_snapshot(reader)
        erase(store)
        assert store.writer.checkpoint_pending() is True
        reader.execute("ROLLBACK")

    store.close()

    with open_store(path) as reopened:
        assert reopened.writer.checkpoint_pending() is False
        assert flag_rows(reopened) == []


def test_closing_with_a_reader_still_open_keeps_the_flag_across_a_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pa.db"
    store = open_chat_store(path)
    short_busy_wait(store)
    with store.db.reader() as reader:
        hold_read_snapshot(reader)
        erase(store)

        store.close()  # one best-effort attempt; the reader still blocks it

        with open_store(path) as reopened:
            assert reopened.writer.checkpoint_pending() is True
            reader.execute("ROLLBACK")
            assert reopened.writer.checkpoint() is True
            assert reopened.writer.checkpoint_pending() is False


def test_closing_twice_is_harmless(tmp_path: Path) -> None:
    store = open_chat_store(tmp_path / "pa.db")
    store.close()

    store.close()
