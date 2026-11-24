"""Memory storage is additive and source erasure cannot leave fact payloads behind."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db.connection import Database, _statements, connect, load_migrations
from pa.db.store import Store, open_store

STAMP = "2026-10-23T00:00:00.000000Z"
HASH = "sha256:" + "c" * 64


def seed_source(conn: sqlite3.Connection, owner: str) -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (f"conn_{owner}", owner, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO source_bodies VALUES (?, ?, 'synthetic private evidence')", (owner, HASH)
    )
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, 'message', 'r1',"
        " 'provider_ordered', 'message', 'principal', 'thread', '{}', ?, ?, 'retained')",
        (f"event_{owner}", owner, f"conn_{owner}", STAMP, HASH),
    )


def seed_memory(conn: sqlite3.Connection, owner: str) -> None:
    conn.execute(
        "INSERT INTO entities (owner_id,entity_id,display_name,created_at) "
        "VALUES (?, 'entity', 'Synthetic Entity', ?)",
        (owner, STAMP),
    )
    conn.execute("INSERT INTO fact_slots VALUES (?, 'entity', 'place', 1, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
        " mutation_key,"
        " payload_hash, operation, observed_at, recorded_at, payload_json, erased)"
        " VALUES (?, ?, 'entity', 'place', 1, 'change', ?, 'assert', ?, ?, 'synthetic fact', 0)",
        (f"fact_{owner}", owner, HASH, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO fact_supports VALUES (?, ?, ?)",
        (owner, f"fact_{owner}", f"event_{owner}"),
    )
    conn.execute(
        "INSERT INTO identity_aliases VALUES (?, ?, 'handle', 'entity', '{}', ?)",
        (owner, f"conn_{owner}", STAMP),
    )
    conn.execute(
        "INSERT INTO alias_sources VALUES (?, ?, 'handle', ?)",
        (owner, f"conn_{owner}", f"event_{owner}"),
    )


def test_memory_schema_is_installed_and_reopens(tmp_path: Path) -> None:
    path = tmp_path / "memory.db"
    for _ in range(2):
        with open_store(path) as store, store.db.reader() as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
            assert {
                "entities",
                "identity_aliases",
                "alias_sources",
                "fact_slots",
                "fact_changes",
                "fact_supports",
                "fact_supersessions",
            } <= tables
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_from_populated_v3_preserves_source_and_durable_job(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for migration in load_migrations()[:3]:
        for statement in _statements(migration.sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))
    seed_source(conn, "owner_a")
    conn.execute(
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, attempt, created_at)"
        " VALUES ('job_old', 'owner_a', 'triage_source_event', 'old', ?, 'pending', 0, ?)",
        (STAMP, STAMP),
    )
    conn.close()
    with Store(Database(path)) as store, store.db.reader() as conn:
        assert conn.execute("SELECT body FROM source_bodies").fetchone()[0] == (
            "synthetic private evidence"
        )
        assert tuple(conn.execute("SELECT job_id, state FROM jobs").fetchone()) == (
            "job_old",
            "pending",
        )
        assert conn.execute("SELECT COUNT(*) FROM fact_changes").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_erasure_trigger_is_owner_scoped_and_rolls_back_with_its_parent(tmp_path: Path) -> None:
    with open_store(tmp_path / "memory.db") as store:
        with store.writer.transaction() as conn:
            for owner in ("owner_a", "owner_b"):
                seed_source(conn, owner)
                seed_memory(conn, owner)
        with pytest.raises(RuntimeError, match="crash"), store.writer.transaction() as conn:
            conn.execute("UPDATE source_events SET retention='erased' WHERE owner_id='owner_a'")
            assert (
                conn.execute(
                    "SELECT payload_json FROM fact_changes WHERE owner_id='owner_a'"
                ).fetchone()[0]
                is None
            )
            raise RuntimeError("synthetic crash")
        with store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM identity_aliases").fetchone()[0] == 2
            assert conn.execute("SELECT SUM(erased) FROM fact_changes").fetchone()[0] == 0
        with store.writer.transaction() as conn:
            conn.execute("UPDATE source_events SET retention='erased' WHERE owner_id='owner_a'")
        with store.db.reader() as conn:
            assert tuple(
                conn.execute(
                    "SELECT payload_json, erased FROM fact_changes WHERE owner_id='owner_a'"
                ).fetchone()
            ) == (None, 1)
            assert (
                conn.execute(
                    "SELECT payload_json FROM fact_changes WHERE owner_id='owner_b'"
                ).fetchone()[0]
                == "synthetic fact"
            )
            assert (
                conn.execute("SELECT owner_id FROM identity_aliases").fetchall()[0][0] == "owner_b"
            )
            assert conn.execute("SELECT owner_id FROM alias_sources").fetchall()[0][0] == "owner_b"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_source_lineage_cannot_cross_owners(tmp_path: Path) -> None:
    with open_store(tmp_path / "memory.db") as store:
        with store.writer.transaction() as conn:
            for owner in ("owner_a", "owner_b"):
                seed_source(conn, owner)
                seed_memory(conn, owner)
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO fact_supports VALUES ('owner_a', 'fact_owner_a', 'event_owner_b')"
            )


def test_forget_memory_trigger_rolls_back_with_connection_transition(tmp_path: Path) -> None:
    with open_store(tmp_path / "memory.db") as store:
        with store.writer.transaction() as conn:
            seed_source(conn, "owner_a")
            seed_memory(conn, "owner_a")
        with pytest.raises(RuntimeError, match="crash"), store.writer.transaction() as conn:
            conn.execute("UPDATE connections SET state='forgotten' WHERE owner_id='owner_a'")
            assert conn.execute("SELECT payload_json FROM fact_changes").fetchone()[0] is None
            assert conn.execute("SELECT COUNT(*) FROM identity_aliases").fetchone()[0] == 0
            raise RuntimeError("synthetic crash")
        with store.db.reader() as conn:
            assert conn.execute("SELECT state FROM connections").fetchone()[0] == "active"
            assert conn.execute("SELECT payload_json FROM fact_changes").fetchone()[0] == (
                "synthetic fact"
            )
            assert conn.execute("SELECT COUNT(*) FROM identity_aliases").fetchone()[0] == 1
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
