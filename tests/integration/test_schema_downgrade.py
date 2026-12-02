"""Guard for the update-safety fixtures: `downgrade_newest` really gives the schema of N-1, and
`migrate` brings it back to exactly the schema of N, whatever the newest migration is."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from pa.db.store import open_store
from tests.integration.schema_support import downgrade_newest, schema_objects, scratch_objects


def test_the_downgrade_is_the_previous_schema_and_the_upgrade_restores_the_newest(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pa.db"
    open_store(db).close()
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        downgrade_newest(conn)
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION - 1
        assert schema_objects(conn) == scratch_objects(SUPPORTED_SCHEMA_VERSION - 1)

    upgraded = connect(db)
    try:
        migrate(upgraded)
        assert schema_version(upgraded) == SUPPORTED_SCHEMA_VERSION
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        upgraded.close()


def test_an_old_session_cannot_write_after_another_process_migrated(tmp_path: Path) -> None:
    import pytest

    from pa.core.results import PaError
    from pa.db.connection import UPDATE_RESTART_TEXT, Database

    db = tmp_path / "pa.db"
    open_store(db).close()
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        downgrade_newest(conn)
        conn.execute("CREATE TABLE audit2_probe (x)")  # a table the old session may not touch

    old = Database(db, migrate=False)  # the terminal session: opened before the update
    assert old.pending is not None
    Database(db).close()  # `john run` upgrades the file meanwhile

    with pytest.raises(PaError) as refused, old.writer.transaction() as w:
        w.execute("INSERT INTO audit2_probe VALUES (1)")
    assert refused.value.failure.message == UPDATE_RESTART_TEXT
    with closing(sqlite3.connect(db)) as check:
        assert check.execute("SELECT COUNT(*) FROM audit2_probe").fetchone()[0] == 0
    old.close()
