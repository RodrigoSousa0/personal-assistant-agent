"""The registry migration preserves retained legacy meaning and invalidates old contexts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db import connection
from pa.db.connection import Database
from pa.db.store import Store, open_store

STAMP = "2026-10-25T08:00:00.000000Z"


def legacy_database(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrations = connection.load_migrations()
    with monkeypatch.context() as patch:
        patch.setattr(connection, "load_migrations", lambda: migrations[:8])
        with open_store(path) as store, store.writer.transaction() as conn:
            conn.execute("INSERT INTO owners VALUES ('owner_fixture',?)", (STAMP,))
            conn.execute(
                "INSERT INTO entities VALUES ('owner_fixture','entity_fixture','Fixture',?)",
                (STAMP,),
            )
            conn.execute(
                "INSERT INTO fact_slots VALUES ('owner_fixture','entity_fixture','legacy',1,?)",
                (STAMP,),
            )
            conn.execute(
                "INSERT INTO fact_changes VALUES "
                "('fact_fixture','owner_fixture','entity_fixture','legacy',1,'mutation_fixture',"
                "'sha256:preserved','assert',?,?,?,0)",
                (STAMP, STAMP, '{"legacy_payload":"unchanged"}'),
            )
            conn.execute("UPDATE context_versions SET epoch=5")


def test_upgrade_preserves_legacy_payloads_and_fences_old_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.db"
    legacy_database(path, monkeypatch)
    with Store(Database(path)) as store, store.db.reader() as conn:
        assert conn.execute("SELECT kind FROM entities").fetchone()[0] == "generic"
        row = conn.execute(
            "SELECT payload_json,payload_hash,contract_version FROM fact_changes"
        ).fetchone()
        assert tuple(row) == ('{"legacy_payload":"unchanged"}', "sha256:preserved", "legacy-v1")
        assert conn.execute("SELECT epoch FROM context_versions").fetchone()[0] == 6
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with open_store(path) as store, store.db.reader() as conn:
        assert conn.execute("SELECT epoch FROM context_versions").fetchone()[0] == 6


def test_registry_migration_rolls_back_if_context_invalidation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "rollback.db"
    legacy_database(path, monkeypatch)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TRIGGER reject_fixture_epoch BEFORE UPDATE OF epoch ON context_versions "
            "BEGIN SELECT RAISE(ABORT,'fixture epoch rejection'); END;"
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="fixture epoch rejection"),
        Store(Database(path)),
    ):
        pass
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
        assert "kind" not in {r[1] for r in conn.execute("PRAGMA table_info(entities)")}
        assert "contract_version" not in {
            r[1] for r in conn.execute("PRAGMA table_info(fact_changes)")
        }
        assert conn.execute("SELECT epoch FROM context_versions").fetchone()[0] == 5
