"""Migration 043 (audit finding 5): a text that retention dropped stays gone. A fresh database and
one upgraded from 042 end with the same schema, the newest-migration downgrade helper undoes it,
and the backfill marks the messages whose text was dropped before the upgrade."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from tests.integration.memory_support import build_mem_world
from tests.integration.schema_support import downgrade_newest, schema_objects, scratch_objects
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]


def test_043_changes_only_the_eligibility_view() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 43
    fresh, before = scratch_objects(43), scratch_objects(42)
    assert {k for k in fresh if k not in before} == set()
    assert {k for k in fresh if k in before and fresh[k] != before[k]} == {
        ("view", "retrieval_eligible")
    }
    assert "body_ref IS NOT 'dropped'" in fresh[("view", "retrieval_eligible")][1]


def test_an_upgrade_from_042_equals_a_fresh_database(tmp_path: Path) -> None:
    conn = _at(tmp_path / "at42.db", 42)
    assert schema_version(conn) == 42
    conn.close()
    upgraded = connect(tmp_path / "at42.db")
    try:
        migrate(upgraded)
        assert schema_version(upgraded) == SUPPORTED_SCHEMA_VERSION
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        upgraded.close()


def test_the_downgrade_helper_undoes_043_and_the_backfill_marks_dropped_text(
    tmp_path: Path,
) -> None:
    if SUPPORTED_SCHEMA_VERSION != 43:
        pytest.skip("043 is not the newest migration: the helper would undo a later one")
    world = build_mem_world(tmp_path, dense=False)
    dropped = world.message("text that retention dropped", key="dropped")
    kept = world.message("text that is still stored", key="kept")
    with world.store.writer.transaction() as conn:
        conn.execute(
            "DELETE FROM source_bodies WHERE body = ?", ("text that retention dropped",)
        )  # what a retention pass of an older version left behind
    world.store.close()
    db = tmp_path / "pa.db"
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        downgrade_newest(conn)
        assert schema_version(conn) == 42
        view = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'retrieval_eligible'")
        assert "body_ref" not in view.fetchone()[0]
    with closing(connect(db)) as conn:
        migrate(conn)
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        assert schema_objects(conn) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        marks = dict(conn.execute("SELECT event_id, body_ref IS 'dropped' FROM source_events"))
    assert marks == {str(dropped): 1, str(kept): 0}
