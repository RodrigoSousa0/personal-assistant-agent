"""Migration 013: sync batch schema, its state checks and the generation/forget triggers."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    BatchState,
    Connection,
    ConnectionState,
    CursorCoverage,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    SyncMode,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store

STAMP = "2026-10-26T08:00:00.000000Z"
STAGED_TEXT = "synthetic staged text"
STAGED_HASH = content_hash(STAGED_TEXT)
FP = "sha256:" + "a" * 64
OWNER = OwnerId("owner_sync")
CONN = ConnectionId("conn_sync")
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path):
    with open_store(tmp_path / "sync.db") as opened:
        ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        opened.connections.register_connection(
            ctx,
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_sync",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        yield opened


def _batch(conn: sqlite3.Connection, batch_id: str, state: str = "staging", **cols: object) -> None:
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
    } | cols
    conn.execute(
        # Column names are this test's own literals; every value is a bound parameter.
        f"INSERT INTO sync_batches ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


def _stage(
    conn: sqlite3.Connection, batch_id: str, event_json: str = "{}", ordinal: int = 0
) -> None:
    conn.execute(
        "INSERT INTO sync_staged_events VALUES (?, ?, ?, ?, ?, ?)",
        (OWNER, batch_id, ordinal, STAGED_HASH, event_json, STAGED_TEXT),
    )


def test_state_checks_match_the_core_vocabularies(store: Store) -> None:
    with store.db.reader() as conn:
        schema = " ".join(r[0] for r in conn.execute("SELECT sql FROM sqlite_master") if r[0])
    for enum in (BatchState, SyncMode, CursorCoverage):
        for member in enum:
            assert f"'{member.value}'" in schema, f"{enum.__name__}.{member.name} not in schema"


@pytest.mark.parametrize(
    ("state", "cols"),
    [
        ("complete", {}),  # complete without a final token
        ("complete", {"final_token": "t1", "next_page": "p2"}),  # complete with a next page
        ("published", {"final_token": "t1"}),  # published without a version
        ("published", {"final_token": "t1", "published_version": 3}),  # skips a version
        ("staging", {"published_version": 1}),  # version on an unpublished batch
        ("staging", {"staged_items": 10001}),  # over the batch item cap
    ],
)
def test_inconsistent_batches_are_rejected(
    store: Store, state: str, cols: dict[str, object]
) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _batch(conn, "batch_bad", state, **cols)


def test_complete_cursor_needs_a_token(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_cursors VALUES (?, ?, ?, 1, 1, NULL, 'complete', ?)",
            (OWNER, CONN, FP, STAMP),
        )


def test_generation_change_abandons_open_batches_and_drops_staged_text(store: Store) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with store.writer.transaction() as conn:
        _batch(conn, "batch_open")
        _stage(conn, "batch_open")
        _batch(conn, "batch_done", "complete", final_token="t1")
        _stage(conn, "batch_done")
        _batch(conn, "batch_pub", "published", final_token="t0", published_version=1)
    store.connections.set_connection_state(ctx, CONN, ConnectionState.PAUSED, NOW)
    with store.db.reader() as conn:
        states = dict(conn.execute("SELECT batch_id, state FROM sync_batches").fetchall())
        staged = conn.execute("SELECT COUNT(*) FROM sync_staged_events").fetchone()[0]
    assert states == {
        "batch_open": "abandoned",
        "batch_done": "abandoned",
        "batch_pub": "published",
    }
    assert staged == 0


def test_forgetting_removes_cursors_and_staged_text(store: Store) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_cursors VALUES (?, ?, ?, 1, 1, 'tok', 'complete', ?)",
            (OWNER, CONN, FP, STAMP),
        )
        _batch(conn, "batch_open", base_version=1)
        _stage(conn, "batch_open")
    store.connections.set_connection_state(ctx, CONN, ConnectionState.FORGOTTEN, NOW)
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_cursors").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sync_staged_events").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_staged_rows_cannot_point_at_another_owners_batch(store: Store) -> None:
    with store.writer.transaction() as conn:
        _batch(conn, "batch_open")
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners VALUES ('owner_other', ?)", (STAMP,))
        conn.execute(
            "INSERT INTO sync_staged_events VALUES ('owner_other', 'batch_open', 0, ?, '{}', 'x')",
            (STAGED_HASH,),
        )


def _event() -> SourceEvent:
    return SourceEvent(
        event_id=EventId("evt_sync"),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        provider_id="msg_sync",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.EMAIL,
        provider_principal="principal_sync",
        resource_id="thread_sync",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=NOW,
            zone="Europe/Brussels",
        ),
        observed_at=NOW,
        content_hash=STAGED_HASH,
    )


def test_generation_change_drops_staged_text_left_on_ended_batches(store: Store) -> None:
    # Defence in depth: the repository deletes staged rows when a batch ends, but text left
    # behind by a crash between the two steps must not outlive the next generation change.
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    with store.writer.transaction() as conn:
        _batch(conn, "batch_old", "abandoned")
        _stage(conn, "batch_old")
        _batch(conn, "batch_pub", "published", final_token="t0", published_version=1)
        _stage(conn, "batch_pub")
    store.connections.set_connection_state(ctx, CONN, ConnectionState.PAUSED, NOW)
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_staged_events").fetchone()[0] == 0


def test_erasing_an_event_removes_staged_copies_of_its_text(store: Store) -> None:
    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    event = _event()
    store.events.record_source_event(ctx, event, STAGED_TEXT)
    other = event.model_copy(update={"event_id": EventId("evt_other"), "provider_id": "msg_x"})
    with store.writer.transaction() as conn:
        _batch(conn, "batch_open")
        _stage(conn, "batch_open", event.model_dump_json(), 0)
        _stage(conn, "batch_open", other.model_dump_json(), 1)
    erase_event_body(store, ctx, event.event_id)
    with store.db.reader() as conn:
        left = conn.execute("SELECT event_json FROM sync_staged_events").fetchall()
    # Migration 014: only the erased revision's own staged copy goes; a different message
    # with the same text stays in the batch, as its body would in source_bodies.
    assert [SourceEvent.model_validate_json(r[0]).provider_id for r in left] == ["msg_x"]


def test_oversize_staged_text_is_rejected(store: Store) -> None:
    with store.writer.transaction() as conn:
        _batch(conn, "batch_open")
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO sync_staged_events VALUES (?, 'batch_open', 0, ?, '{}', ?)",
            (OWNER, STAGED_HASH, "x" * (1024 * 1024 + 1)),
        )
