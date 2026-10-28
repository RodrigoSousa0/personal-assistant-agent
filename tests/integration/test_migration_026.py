"""Migration 026: the `memory` corpus, `source_at`, the chat neighbour index and the triggers that
remove a memory chunk with its record (D4.14b).

SQLite cannot widen a CHECK in place, so the migration rebuilds `retrieval_chunks`. What must
survive that rebuild is the point of these tests: chunks keep their identity and position, their
vectors are restored (the cascade of the rebuild must not eat them), the full-text copy answers
again, and foreign keys stay enforced. Every fixture is synthetic.
"""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import pytest

from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    _statements,  # pyright: ignore[reportPrivateUsage]  # builds a database at an old version
    connect,
    load_migrations,
    migrate,
)
from pa.db.store import open_store

STAMP = "2026-10-26T08:00:00.000000Z"
OWNER = "owner_026"
CONN = "conn_026"
HASH = "sha256:" + "e" * 64
OTHER_HASH = "sha256:" + "f" * 64
VECTOR = struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _at_025(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    for migration in load_migrations():
        if migration.version > 25:
            break
        _apply(conn, migration)
    return conn


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (CONN, OWNER, STAMP, STAMP),
    )
    conn.execute("INSERT INTO source_bodies VALUES (?, ?, 'synthetic body')", (OWNER, HASH))
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES ('evt_1', ?, ?, 1, 'p1',"
        " 'r1', 'provider_ordered', 'message', 'principal', 'thread', '{}', ?, ?, 'retained')",
        (OWNER, CONN, STAMP, HASH),
    )
    for ordinal, chunk in enumerate(("chk_a", "chk_b")):
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " event_id, connection_id, connection_generation, ordinal, span_start, span_end,"
            " header, text, content_hash, lexical_length, chunker_version, created_at)"
            " VALUES (?, ?, 'personal', 'fixture', ?, 'evt_1', ?, 1, ?, 0, 5, '[personal]',"
            " 'hello', ?, 2, 1, ?)",
            (chunk, OWNER, f"evt_1#{chunk}", CONN, ordinal, HASH, STAMP),
        )
    conn.execute(
        "INSERT INTO vector_generations (owner_id, model, model_digest, dimension, prefix_scheme,"
        " chunker_version, state, created_at, completed_at)"
        " VALUES (?, 'm', 'd', 4, 'none', 1, 'complete', ?, ?)",
        (OWNER, STAMP, STAMP),
    )
    conn.execute("INSERT INTO chunk_vectors VALUES (1, 'chk_a', ?, ?, ?)", (OWNER, HASH, VECTOR))


def test_it_applies_on_an_empty_database(tmp_path: Path) -> None:
    store = open_store(tmp_path / "fresh.db")
    with store.db.reader() as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
            SUPPORTED_SCHEMA_VERSION
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(retrieval_chunks)")}
    assert "source_at" in columns
    assert SUPPORTED_SCHEMA_VERSION >= 26


def test_chunks_positions_and_vectors_survive_the_rebuild(tmp_path: Path) -> None:
    conn = _at_025(tmp_path / "at25.db")
    try:
        _seed(conn)
        before = conn.execute(
            "SELECT seq, chunk_id, text, created_at FROM retrieval_chunks ORDER BY seq"
        ).fetchall()
        conn.execute("DELETE FROM retrieval_chunks WHERE chunk_id = 'chk_b'")  # a gap in seq
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " event_id, connection_id, connection_generation, ordinal, span_start, span_end,"
            " header, text, content_hash, lexical_length, chunker_version, created_at)"
            " VALUES ('chk_c', ?, 'personal', 'fixture', 'evt_1#c', 'evt_1', ?, 1, 2, 0, 5,"
            " '[personal]', 'hello', ?, 2, 1, ?)",
            (OWNER, CONN, HASH, STAMP),
        )
        conn.execute("DELETE FROM retrieval_chunks WHERE chunk_id = 'chk_c'")
        high_water = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'retrieval_chunks'"
        ).fetchone()[0]
        kept = [tuple(r) for r in before if r["chunk_id"] == "chk_a"]

        migrate(conn)

        after = conn.execute(
            "SELECT seq, chunk_id, text, created_at FROM retrieval_chunks ORDER BY seq"
        ).fetchall()
        assert [tuple(r) for r in after] == kept
        assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == 1
        # The FTS copy answers again, and the position counter did not go back.
        found = conn.execute(
            "SELECT c.chunk_id FROM retrieval_chunks_fts JOIN retrieval_chunks c"
            " ON c.seq = retrieval_chunks_fts.rowid WHERE retrieval_chunks_fts MATCH 'hello'"
        ).fetchall()
        assert [r[0] for r in found] == ["chk_a"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
            " chunker_version, created_at)"
            " VALUES ('chk_new', ?, 'memory', 'fact', 'fact:f1', 0, 0, 3, '[memory]', 'abc', ?,"
            " 1, 1, ?)",
            (OWNER, HASH, STAMP),
        )
        new_seq = conn.execute("SELECT seq FROM retrieval_chunks WHERE chunk_id='chk_new'")
        assert new_seq.fetchone()[0] > high_water
    finally:
        conn.close()


def test_one_stale_vector_row_does_not_abort_the_migration(tmp_path: Path) -> None:
    conn = _at_025(tmp_path / "stale.db")
    try:
        _seed(conn)
        # A vector whose chunk text changed after it was computed (the code ignores such a row),
        # and one of the wrong length: either would trip the owner trigger on the restore.
        conn.execute(
            "UPDATE retrieval_chunks SET content_hash=? WHERE chunk_id='chk_a'", (OTHER_HASH,)
        )
        conn.execute("DROP TRIGGER chunk_vectors_same_owner")
        conn.execute(
            "INSERT INTO chunk_vectors VALUES (1, 'chk_b', ?, ?, ?)",
            (OWNER, HASH, struct.pack("<8f", *([0.5] * 8))),
        )

        migrate(conn)

        assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM retrieval_chunks").fetchone()[0] == 2
    finally:
        conn.close()


def test_a_vector_still_cascades_with_its_chunk_and_the_owner_trigger_still_holds(
    tmp_path: Path,
) -> None:
    conn = _at_025(tmp_path / "cascade.db")
    try:
        _seed(conn)
        migrate(conn)
        with pytest.raises(sqlite3.IntegrityError, match="does not match"):
            conn.execute(
                "INSERT INTO chunk_vectors VALUES (1, 'chk_b', 'someone_else', ?, ?)",
                (HASH, VECTOR),
            )
        conn.execute("DELETE FROM retrieval_chunks WHERE chunk_id = 'chk_a'")
        assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == 0
    finally:
        conn.close()


def test_the_new_corpus_and_a_bad_one_are_checked(tmp_path: Path) -> None:
    store = open_store(tmp_path / "check.db")
    with store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
        row = (
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
            " chunker_version, created_at) VALUES (?, ?, ?, 'fact', ?, 0, 0, 3, '[x]', 'abc', ?,"
            " 1, 1, ?)"
        )
        conn.execute(row, ("chk_ok", OWNER, "memory", "fact:f1", HASH, STAMP))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(row, ("chk_bad", OWNER, "gossip", "fact:f2", HASH, STAMP))
        with pytest.raises(sqlite3.IntegrityError):  # source_at has the fixed format
            conn.execute(
                "UPDATE retrieval_chunks SET source_at = '2026-10-26' WHERE chunk_id = 'chk_ok'"
            )


def test_the_backfill_work_list_is_answered_by_the_partial_index(tmp_path: Path) -> None:
    store = open_store(tmp_path / "backfill-plan.db")
    with store.db.reader() as conn:
        plan = " ".join(
            row[3]
            for row in conn.execute(
                # The backfill's own work-list query (chunk_index.backfill_source_at).
                "EXPLAIN QUERY PLAN SELECT min(c.seq) AS seq, c.event_id, e.anchor_json"
                " FROM retrieval_chunks c JOIN source_events e"
                " ON e.owner_id=c.owner_id AND e.event_id=c.event_id"
                " WHERE c.owner_id=? AND c.corpus='personal' AND c.source_at IS NULL AND c.seq>?"
                " AND json_extract(e.anchor_json, '$.precision')='instant'"
                " GROUP BY c.event_id ORDER BY min(c.seq) LIMIT ?",
                ("o", 0, 256),
            )
        )
    assert "retrieval_chunks_source_at_null" in plan


def test_the_neighbour_index_answers_the_chat_lookup(tmp_path: Path) -> None:
    store = open_store(tmp_path / "plan.db")
    with store.db.reader() as conn:
        plan = " ".join(
            row[3]
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT seq FROM source_events WHERE owner_id=? AND"
                " connection_id=? AND resource_id=? AND seq BETWEEN ? AND ? ORDER BY seq",
                ("o", "c", "r", 1, 9),
            )
        )
    assert "source_events_neighbours" in plan
