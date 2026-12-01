from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db.connection import Database, _statements, connect, load_migrations
from pa.db.store import Store, open_store

STAMP = "2026-10-24T09:00:00.000000Z"
HASH = "sha256:" + "c" * 64


def test_output_buffer_schema_exists(tmp_path: Path) -> None:
    with open_store(tmp_path / "buffer.db") as store, store.db.reader() as conn:
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='context_buffers'").fetchone()
            is not None
        )


def test_upgrade_from_005_preserves_epochs_and_reopens(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for migration in load_migrations():
        if migration.version >= 6:
            break
        for statement in _statements(migration.sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version VALUES (?,?)", (migration.version, STAMP))
    conn.execute("INSERT INTO owners VALUES ('synthetic',?)", (STAMP,))
    conn.execute("UPDATE context_versions SET epoch=12")
    conn.close()
    for _ in range(2):
        with Store(Database(path)) as store, store.db.reader() as reader:
            # Contract migration009 invalidates old contexts once; reopening does not bump again.
            assert reader.execute("SELECT epoch FROM context_versions").fetchone()[0] == 13
            assert reader.execute("SELECT count(*) FROM context_buffers").fetchone()[0] == 0
            assert reader.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("state", ("prepared", "admitted", "ready", "consumed"))
def test_epoch_invalidation_is_atomic_and_owner_scoped(tmp_path: Path, state: str) -> None:
    with open_store(tmp_path / "atomic.db") as store:
        with store.writer.transaction() as conn:
            for owner in ("synthetic", "other"):
                conn.execute("INSERT INTO owners VALUES (?,?)", (owner, STAMP))
                conn.execute(
                    "INSERT INTO context_buffers VALUES (?,?,0,'nonce',?,?,?,?,?,?)",
                    (
                        owner,
                        owner,
                        HASH,
                        state,
                        "{}",
                        "{}",
                        "synthetic draft" if state == "ready" else None,
                        STAMP,
                    ),
                )
        with pytest.raises(RuntimeError), store.writer.transaction() as conn:
            conn.execute("UPDATE context_versions SET epoch=1 WHERE owner_id='synthetic'")
            row = conn.execute(
                "SELECT state,output_json FROM context_buffers WHERE owner_id='synthetic'"
            ).fetchone()
            assert tuple(row) == ("consumed" if state == "consumed" else "invalidated", None)
            raise RuntimeError("rollback")
        with store.writer.transaction() as conn:
            assert (
                conn.execute(
                    "SELECT state FROM context_buffers WHERE owner_id='synthetic'"
                ).fetchone()[0]
                == state
            )
            conn.execute("UPDATE context_versions SET epoch=2 WHERE owner_id='synthetic'")
            assert (
                conn.execute("SELECT state FROM context_buffers WHERE owner_id='other'").fetchone()[
                    0
                ]
                == state
            )


def test_payload_size_and_ready_state_are_database_constraints(tmp_path: Path) -> None:
    with open_store(tmp_path / "limits.db") as store, store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners VALUES ('synthetic',?)", (STAMP,))
        for state, payload in (("prepared", "text"), ("ready", None), ("ready", "é" * 8193)):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO context_buffers VALUES ('request','synthetic',0,'nonce',"
                    "?,?, '{}','{}',?,?)",
                    (HASH, state, payload, STAMP),
                )
