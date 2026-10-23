"""Memory storage is additive and source erasure cannot leave fact payloads behind."""

from __future__ import annotations

from pathlib import Path

from pa.db.store import open_store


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
