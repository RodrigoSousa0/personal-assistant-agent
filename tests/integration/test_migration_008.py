from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db.connection import Database, _statements, connect, load_migrations
from pa.db.store import Store, open_store

STAMP = "2026-10-24T09:00:00.000000Z"


def test_specialist_upgrade_claim_ownership_and_atomic_invalidation(tmp_path: Path) -> None:
    path = tmp_path / "upgrade.db"
    conn = connect(path)
    for migration in load_migrations():
        if migration.version >= 8:
            break
        for statement in _statements(migration.sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version VALUES (?,?)", (migration.version, STAMP))
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='specialist_runs'").fetchall()
    conn.close()
    with Store(Database(path)) as store:
        with store.writer.transaction() as conn:
            conn.executemany(
                "INSERT INTO owners VALUES (?,?)", [("owner_a", STAMP), ("owner_b", STAMP)]
            )
            conn.execute(
                "INSERT INTO episodes VALUES ('episode_a','owner_a',8,120000,2,1,10,0,0,?,?)",
                (STAMP, STAMP),
            )
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO specialist_runs VALUES "
                "('owner_b','foreign','hash','episode_a',0,'pending',NULL)"
            )
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO specialist_runs VALUES "
                "('owner_a','one','hash','episode_a',0,'pending',NULL)"
            )
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO specialist_runs VALUES "
                "('owner_a','two','hash','episode_a',0,'pending',NULL)"
            )
        with pytest.raises(RuntimeError), store.writer.transaction() as conn:
            conn.execute("UPDATE context_versions SET epoch=epoch+1 WHERE owner_id='owner_a'")
            assert tuple(
                conn.execute("SELECT state,output_json FROM specialist_runs").fetchone()
            ) == (
                "invalidated",
                None,
            )
            raise RuntimeError("roll back fixture")
        with store.writer.transaction() as conn:
            assert conn.execute("SELECT state FROM specialist_runs").fetchone()[0] == "pending"
            conn.execute("UPDATE specialist_runs SET state='completed',output_json='{}'")
            conn.execute("UPDATE context_versions SET epoch=epoch+1 WHERE owner_id='owner_a'")
            # Since 047 a finished run outlives the epoch; only an erasure event wipes it.
            assert tuple(
                conn.execute("SELECT state,output_json FROM specialist_runs").fetchone()
            ) == (
                "completed",
                "{}",
            )
    with open_store(path) as store, store.db.reader() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT calls_used FROM episodes").fetchone()[0] == 1
