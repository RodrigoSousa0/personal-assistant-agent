"""D3.16 finding 1: erasing a revision removes every staged copy of that revision.

Migration 014 deleted staged rows that shared the erased revision's content hash. A conflicting
rewrite of the same revision (same connection, object and revision, different text) has another
hash, so it stayed readable in a COMPLETE batch the breaker had stopped. Migration 024 keys the
trigger on the revision's identity alone. Synthetic text only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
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
    issue_trusted_context,
)
from pa.db.codec import to_text
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    _statements,  # pyright: ignore[reportPrivateUsage]  # builds a database at an old version
    connect,
    load_migrations,
    migrate,
)
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store

NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)
STAMP = to_text(NOW)
FP = "sha256:" + "a" * 64
OWNER = OwnerId("owner_stage")
CONN = ConnectionId("conn_stage")
ORIGINAL = "synthetic original text"
REWRITE = "synthetic conflicting rewrite of the same revision"
LATER_EDIT = "synthetic later edit"
UNRELATED = "synthetic text of another message"


def _event(provider_id: str, revision: str, text: str, event_id: str) -> SourceEvent:
    return SourceEvent(
        event_id=EventId(event_id),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        provider_id=provider_id,
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.EMAIL,
        provider_principal="principal_stage",
        resource_id="thread_stage",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=NOW,
            zone="Europe/Brussels",
        ),
        observed_at=NOW,
        content_hash=content_hash(text),
    )


def _batch(conn: sqlite3.Connection, batch_id: str, state: str) -> None:
    final = {"final_token": "t1"} if state == "complete" else {}
    row = {
        "batch_id": batch_id,
        "owner_id": OWNER,
        "connection_id": CONN,
        "connection_generation": 1,
        "query_fingerprint": FP,
        "mode": "incremental",
        "base_version": 0,
        "state": state,
        "created_at": STAMP,
        "updated_at": STAMP,
    } | final
    conn.execute(
        f"INSERT INTO sync_batches ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608 - column names are this test's literals
        tuple(row.values()),
    )


def _stage(
    conn: sqlite3.Connection, batch_id: str, ordinal: int, event: SourceEvent, text: str
) -> None:
    conn.execute(
        "INSERT INTO sync_staged_events VALUES (?, ?, ?, ?, ?, ?)",
        (OWNER, batch_id, ordinal, event.content_hash, event.model_dump_json(), text),
    )


def _staged_bodies(store: Store) -> list[str]:
    with store.db.reader() as conn:
        return [r[0] for r in conn.execute("SELECT body FROM sync_staged_events ORDER BY body")]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "stage.db") as opened:
        ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        opened.connections.register_connection(
            ctx,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_stage",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        yield opened


@pytest.mark.parametrize("state", ["staging", "complete"])
def test_a_conflicting_rewrite_of_the_erased_revision_is_deleted_with_it(
    store: Store, state: str
) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    original = _event("msg_a", "r1", ORIGINAL, "evt_a")
    store.events.record_source_event(ctx, original, ORIGINAL)
    rewrite = _event("msg_a", "r1", REWRITE, "evt_a_rewrite")  # same revision, other text
    next_revision = _event("msg_a", "r2", LATER_EDIT, "evt_a2")
    unrelated = _event("msg_b", "r1", UNRELATED, "evt_b")
    with store.writer.transaction() as conn:
        _batch(conn, "batch_one", state)
        _stage(conn, "batch_one", 0, rewrite, REWRITE)
        _stage(conn, "batch_one", 1, next_revision, LATER_EDIT)
        _stage(conn, "batch_one", 2, unrelated, UNRELATED)
    assert REWRITE in _staged_bodies(store)

    erase_event_body(store, ctx, original.event_id)

    # Only the erased revision's identity goes: another revision of the object and another
    # message stay (migration 014's guarantee is kept).
    assert _staged_bodies(store) == sorted([LATER_EDIT, UNRELATED])


def test_the_same_identity_on_another_connection_is_not_touched(store: Store) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    original = _event("msg_a", "r1", ORIGINAL, "evt_a")
    store.events.record_source_event(ctx, original, ORIGINAL)
    elsewhere = _event("msg_a", "r1", REWRITE, "evt_elsewhere").model_copy(
        update={"connection_id": ConnectionId("conn_other")}
    )
    with store.writer.transaction() as conn:
        _batch(conn, "batch_one", "complete")
        _stage(conn, "batch_one", 0, elsewhere, REWRITE)

    erase_event_body(store, ctx, original.event_id)

    assert _staged_bodies(store) == [REWRITE]


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _trigger_sql(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'erase_staged_copies'")
    return str(row.fetchone()[0])


def test_migration_024_replaces_the_trigger_on_a_database_at_023(tmp_path: Path) -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 24
    conn = connect(tmp_path / "at23.db")
    try:
        for migration in load_migrations():
            if migration.version > 23:
                break
            _apply(conn, migration)
        assert "content_hash" in _trigger_sql(conn)  # migration 014's form: keyed on the hash too
        migrate(conn)
        new = _trigger_sql(conn)
        assert "content_hash" not in new
        assert "$.revision" in new and "$.provider_id" in new and "$.connection_id" in new
        newest = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert newest == SUPPORTED_SCHEMA_VERSION
    finally:
        conn.close()
