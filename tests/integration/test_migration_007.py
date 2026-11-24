from __future__ import annotations

from pathlib import Path

import pytest

from pa.db.connection import Database, _statements, connect, load_migrations
from pa.db.store import Store, open_store

STAMP = "2026-10-24T12:00:00.000000Z"
HASH = "sha256:" + "c" * 64


def test_upgrade_preserves_existing_epoch_and_is_repeatable(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for migration in load_migrations():
        if migration.version >= 7:
            break
        for statement in _statements(migration.sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version VALUES (?,?)", (migration.version, STAMP))
    conn.execute("INSERT INTO owners VALUES ('fixture_owner',?)", (STAMP,))
    conn.execute("UPDATE context_versions SET epoch=12")
    conn.close()
    for _ in range(2):
        with Store(Database(path)) as store, store.db.reader() as reader:
            # Contract migration009 invalidates old contexts once; reopening does not bump again.
            assert reader.execute("SELECT epoch FROM context_versions").fetchone()[0] == 13
            assert reader.execute("PRAGMA foreign_key_check").fetchall() == []
            assert reader.execute("SELECT count(*) FROM memory_pages").fetchone()[0] == 0


def test_epoch_change_purges_page_payload_in_same_transaction_and_rolls_back(
    tmp_path: Path,
) -> None:
    with open_store(tmp_path / "pages.db") as store:
        with store.writer.transaction() as conn:
            conn.execute("INSERT INTO owners VALUES ('fixture_owner',?)", (STAMP,))
            conn.execute(
                "INSERT INTO memory_pages VALUES ('fixture_owner','page',1,0,'{}',?,?,'ready',?)",
                ('{"markdown":"private synthetic marker"}', HASH, STAMP),
            )
        with pytest.raises(RuntimeError), store.writer.transaction() as conn:
            conn.execute("UPDATE context_versions SET epoch=1")
            row = conn.execute("SELECT state,page_json FROM memory_pages").fetchone()
            assert tuple(row) == ("stale", None)
            raise RuntimeError("synthetic rollback")
        with store.db.reader() as conn:
            assert (
                "private synthetic marker"
                in conn.execute("SELECT page_json FROM memory_pages").fetchone()[0]
            )
        with store.writer.transaction() as conn:
            conn.execute("UPDATE context_versions SET epoch=2")
        with store.db.reader() as conn:
            assert tuple(conn.execute("SELECT state,page_json FROM memory_pages").fetchone()) == (
                "stale",
                None,
            )
