"""Migration 042 (AD-35): a fresh database and one upgraded from 041 end with the same schema,
and the newest-migration downgrade helper really undoes it."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from pa.db.store import open_store
from tests.integration.schema_support import downgrade_newest, schema_objects, scratch_objects
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]

TABLES = {
    "action_workflows",
    "action_workflow_history",
    "action_traces",
    "action_workflow_derivations",
    "action_workflow_runs",
    "action_workflow_signals",
    "action_workflow_reviews",
    "action_workflow_model_calls",
    "action_workflow_removed_shapes",
}


def test_042_is_the_newest_and_adds_the_nine_tables_and_four_triggers() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 42
    fresh = scratch_objects(42)
    before = scratch_objects(41)
    added = {k for k in fresh if k not in before}
    assert {n for t, n in added if t == "table"} == TABLES
    triggers = {n for t, n in added if t == "trigger"}
    assert {
        "erase_action_traces_on_event_erasure",
        "erase_action_traces_on_retraction",
        "erase_action_workflows_on_event_erasure",
        "erase_action_workflows_on_retraction",
    } <= triggers


def test_an_upgrade_from_041_equals_a_fresh_database(tmp_path: Path) -> None:
    conn = _at(tmp_path / "at41.db", 41)
    assert schema_version(conn) == 41
    conn.close()
    upgraded = connect(tmp_path / "at41.db")
    try:
        migrate(upgraded)
        assert schema_version(upgraded) == SUPPORTED_SCHEMA_VERSION
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        upgraded.close()


def test_the_downgrade_helper_undoes_042_and_a_migrate_restores_it(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    open_store(db).close()
    if SUPPORTED_SCHEMA_VERSION != 42:
        pytest.skip("042 is not the newest migration: the helper would undo a later one")
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        downgrade_newest(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert schema_version(conn) == 41
    assert not TABLES & names  # the nine tables are really gone
    with closing(connect(db)) as conn:
        migrate(conn)
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        restored = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert schema_objects(conn) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
    assert restored >= TABLES  # and a migrate brings all nine back
