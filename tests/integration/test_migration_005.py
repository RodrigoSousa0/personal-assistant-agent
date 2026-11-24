"""FTS is a transactional, rebuildable projection with per-owner construction epochs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db.connection import Database, _statements, connect, load_migrations
from pa.db.store import Store, open_store

STAMP = "2026-10-23T00:00:00.000000Z"
HASH = "sha256:" + "c" * 64


def seed(conn: sqlite3.Connection, owner: str = "synthetic_a") -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (f"conn_{owner}", owner, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO source_bodies VALUES (?, ?, 'synthetic searchable evidence')", (owner, HASH)
    )
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, 'message', 'r1',"
        " 'provider_ordered', 'message', 'principal', 'thread', '{}', ?, ?, 'retained')",
        (f"event_{owner}", owner, f"conn_{owner}", STAMP, HASH),
    )


def matches(conn: sqlite3.Connection, term: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM evidence_fts WHERE evidence_fts MATCH ?", (term,)
    ).fetchone()[0]


def test_retrieval_schema_is_installed(tmp_path: Path) -> None:
    with open_store(tmp_path / "search.db") as store, store.db.reader() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {"retrieval_documents", "evidence_fts", "context_versions"} <= names
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_backfills_existing_source_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for migration in load_migrations():
        if migration.version >= 5:
            break
        for statement in _statements(migration.sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))
    seed(conn)
    conn.close()
    for _ in range(2):
        with Store(Database(path)) as store, store.db.reader() as reader:
            assert matches(reader, "searchable") == 1
            assert reader.execute("SELECT count(*) FROM retrieval_documents").fetchone()[0] == 1


def test_projection_update_delete_and_rollback_are_atomic(tmp_path: Path) -> None:
    with open_store(tmp_path / "atomic.db") as store:
        with store.writer.transaction() as conn:
            seed(conn)
        with pytest.raises(RuntimeError), store.writer.transaction() as conn:
            conn.execute("UPDATE source_bodies SET body = 'replacement lexical'")
            assert matches(conn, "searchable") == 0
            assert matches(conn, "replacement") == 1
            raise RuntimeError("synthetic rollback")
        with store.db.reader() as conn:
            assert matches(conn, "searchable") == 1
            assert matches(conn, "replacement") == 0
        with store.writer.transaction() as conn:
            conn.execute("DELETE FROM source_events")
            assert matches(conn, "searchable") == 0
            assert conn.execute("SELECT count(*) FROM retrieval_documents").fetchone()[0] == 0


def test_invalidation_is_owner_scoped_and_cannot_restore_old_generation(tmp_path: Path) -> None:
    with open_store(tmp_path / "scope.db") as store, store.writer.transaction() as conn:
        seed(conn)
        seed(conn, "synthetic_b")
        before = dict(conn.execute("SELECT owner_id, epoch FROM context_versions"))
        conn.execute(
            "UPDATE connections SET state='forgotten', generation=2 WHERE owner_id='synthetic_a'"
        )
        assert matches(conn, "searchable") == 1
        conn.execute(
            "UPDATE connections SET state='active', generation=3 WHERE owner_id='synthetic_a'"
        )
        conn.execute(
            "INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible "
            "WHERE owner_id='synthetic_a'"
        )
        assert matches(conn, "searchable") == 1
        after = dict(conn.execute("SELECT owner_id, epoch FROM context_versions"))
        assert after["synthetic_a"] > before["synthetic_a"]
        assert after["synthetic_b"] == before["synthetic_b"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_embedded_nul_cannot_bypass_the_projection_body_limit(tmp_path: Path) -> None:
    with open_store(tmp_path / "nul.db") as store, store.writer.transaction() as conn:
        seed(conn)
        conn.execute("UPDATE source_bodies SET body = ?", ("prefix\0" + "x" * 70000,))
        assert conn.execute("SELECT count(*) FROM retrieval_documents").fetchone()[0] == 0
