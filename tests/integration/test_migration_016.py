"""Migration 016: the chunk table, its CHECKs against the corpus vocabulary, the FTS copy, the
erasure triggers, foreign keys, and upgrading a database that already holds events."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pa.db.connection as connection_module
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
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, Database, schema_version
from pa.db.store import Store, open_store
from pa.memory.chunk_index import ChunkIndex, ChunkQuery
from pa.memory.chunks import CHUNKER_VERSION, Corpus

STAMP = "2026-10-26T08:00:00.000000Z"
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)
OWNER = OwnerId("owner_chunks")
CONN = ConnectionId("conn_chunks")
CTX = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
TEXT = "synthetic chunk text"


def add_event(store: Store, key: str, body: str) -> EventId:
    event_id = EventId(f"event_{key}")
    store.events.record_source_event(
        CTX,
        SourceEvent(
            event_id=event_id,
            owner_id=OWNER,
            connection_id=CONN,
            connection_generation=1,
            provider_id=f"object_{key}",
            revision="r1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_chunks",
            resource_id="thread",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=NOW,
                zone="Europe/Brussels",
            ),
            observed_at=NOW,
            content_hash=content_hash(body),
        ),
        body,
    )
    return event_id


def add_old_schema_event(store: Store, key: str, body: str) -> EventId:
    """An event written the way code before migration 019 wrote it, for a database that is held
    at an older schema (the current repository also writes columns that schema lacks)."""
    event_id = EventId(f"event_{key}")
    digest = content_hash(body)
    anchor = TemporalAnchor(
        precision=TemporalPrecision.INSTANT,
        provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
        at=NOW,
        zone="Europe/Brussels",
    )
    with store.writer.transaction() as conn:
        conn.execute("INSERT OR IGNORE INTO source_bodies VALUES (?, ?, ?)", (OWNER, digest, body))
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " VALUES (?, ?, ?, 1, ?, 'r1', 'provider_ordered', 'message', 'principal_chunks',"
            " 'thread', ?, ?, ?, 'retained')",
            (event_id, OWNER, CONN, f"object_{key}", anchor.model_dump_json(), STAMP, digest),
        )
    return event_id


def add_connection(store: Store) -> None:
    store.connections.register_connection(
        CTX,
        Connection(
            connection_id=CONN,
            owner_id=OWNER,
            provider="fixture",
            provider_principal="principal_chunks",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        NOW,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "chunks.db") as opened:
        add_connection(opened)
        yield opened


def chunk_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "chunk_id": "chk_1",
        "owner_id": OWNER,
        "corpus": "reference",
        "source_kind": "page",
        "source_ref": "page_1",
        "event_id": None,
        "connection_id": None,
        "connection_generation": None,
        "ordinal": 0,
        "span_start": 0,
        "span_end": len(TEXT),
        "header": "[reference | site.test]",
        "text": TEXT,
        "content_hash": content_hash(TEXT),
        "lexical_length": 4,
        "scan_flags": "[]",
        "chunker_version": CHUNKER_VERSION,
        "created_at": STAMP,
        "expires_at": None,
    }
    return row | changes


def insert(conn: sqlite3.Connection, **changes: object) -> None:
    row = chunk_row(**changes)
    conn.execute(
        # Column names are this test's own literals; every value is a bound parameter.
        f"INSERT INTO retrieval_chunks ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


def test_the_schema_is_at_least_version_16_and_foreign_keys_hold(store: Store) -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 16
    with store.db.reader() as conn:
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"retrieval_chunks", "retrieval_chunks_fts"} <= names


def test_the_corpus_check_matches_the_code_vocabulary_exactly(store: Store) -> None:
    with store.db.reader() as conn:
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'retrieval_chunks'"
        ).fetchone()[0]
    for corpus in Corpus:
        assert f"'{corpus.value}'" in sql
    assert len(list(Corpus)) == 5  # the memory corpus joined in migration 026
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, corpus="web")


@pytest.mark.parametrize(
    "changes",
    [
        {"corpus": "personal"},  # personal without an event
        {"event_id": "event_x"},  # a non-personal chunk with an event
        {"connection_id": CONN},  # a non-personal chunk with a connection
        {"source_ref": ""},
        {"source_kind": ""},
        {"chunk_id": ""},
        {"span_end": 3},  # span length differs from the text length
        {"span_start": -1, "span_end": len(TEXT) - 1},
        {"ordinal": -1},
        {"header": ""},
        {"header": "[reference | line\nbreak]"},
        {"text": "", "span_end": 0},
        {"text": "nul\x00inside", "span_end": 10},
        {"content_hash": "md5:abc"},
        {"lexical_length": 0},
        {"scan_flags": "not json"},
        {"scan_flags": '{"a": 1}'},
        {"chunker_version": 0},
        {"created_at": "yesterday"},
        {"expires_at": "tomorrow"},
        {"owner_id": "owner_nobody"},  # foreign key
    ],
)
def test_invalid_rows_are_rejected(store: Store, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, **changes)


def test_a_chunk_is_unique_per_owner_corpus_source_ordinal_and_version(store: Store) -> None:
    with store.writer.transaction() as conn:
        insert(conn)
        insert(conn, chunk_id="chk_2", ordinal=1)
        insert(conn, chunk_id="chk_3", corpus="workflow")  # another corpus, same ref
        insert(conn, chunk_id="chk_4", chunker_version=CHUNKER_VERSION + 1)
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, chunk_id="chk_5")


def test_fts_follows_inserts_and_deletes_and_secure_delete_is_configured(store: Store) -> None:
    def matches(term: str) -> int:
        with store.db.reader() as conn:
            return conn.execute(
                "SELECT count(*) FROM retrieval_chunks_fts WHERE retrieval_chunks_fts MATCH ?",
                (term,),
            ).fetchone()[0]

    with store.writer.transaction() as conn:
        insert(conn, text="zqxneedle in text", span_end=17, header="[reference | zqxhead.test]")
    assert matches("zqxneedle") == 1 and matches("zqxhead") == 1
    with store.writer.transaction() as conn:
        conn.execute("DELETE FROM retrieval_chunks")
    assert matches("zqxneedle") == 0 and matches("zqxhead") == 0
    with store.db.reader() as conn:
        config = dict(conn.execute("SELECT k, v FROM retrieval_chunks_fts_config").fetchall())
    assert config["secure-delete"] == 1


def test_erasure_triggers_work_at_the_sql_level(store: Store) -> None:
    keep = add_event(store, "keep", "kept text")
    gone = add_event(store, "gone", "kept text")  # same text, a different event
    with store.writer.transaction() as conn:
        for number, (event_id, ref) in enumerate([(keep, "k"), (gone, "g")]):
            insert(
                conn,
                chunk_id=f"chk_p{number}",
                corpus="personal",
                source_ref=ref,
                event_id=event_id,
                connection_id=CONN,
                connection_generation=1,
            )
        conn.execute("UPDATE source_events SET retention='erased' WHERE event_id=?", (gone,))
        remaining = [r[0] for r in conn.execute("SELECT event_id FROM retrieval_chunks")]
    assert remaining == [keep]
    with store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET state='forgotten' WHERE connection_id=?", (CONN,))
        assert conn.execute("SELECT count(*) FROM retrieval_chunks").fetchone()[0] == 0


def test_a_database_that_holds_events_migrates_and_then_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "upgrade.db"
    older = tuple(m for m in connection_module.load_migrations() if m.version < 16)
    monkeypatch.setattr(connection_module, "load_migrations", lambda: older)
    with open_store(path) as store:
        add_connection(store)
        ids = [
            add_old_schema_event(store, "a", "christmas flights to lisbon"),
            add_old_schema_event(store, "b", "hotel"),
        ]
        with store.db.reader() as conn:
            assert schema_version(conn) == 15
            assert not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'retrieval_chunks'"
            ).fetchone()
    monkeypatch.undo()
    with Store(Database(path)) as store:
        with store.db.reader() as conn:
            assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        index = ChunkIndex(store)
        report = index.index_personal(CTX, ids)
        assert (report.indexed, report.skipped) == (2, ())
        found = index.search(
            CTX,
            ChunkQuery(corpora=(Corpus.PERSONAL,), query="christmas lisbon", cutoff=NOW, now=NOW),
        )
        assert [h.event_id for h in found.hits] == [ids[0]]
