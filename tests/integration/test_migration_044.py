"""Migration 044 (audit 2, finding 5): forgetting a connection deletes the text that only dropped
events still share, so the erasure preview and the real deletion agree. A fresh database and one
upgraded from 043 end with the same schema, and the newest-migration downgrade helper undoes it."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from pa.db.erasure_reach import ErasureStore, reach_of_connection
from tests.integration.conversation_support import CONTROL_CONN
from tests.integration.memory_support import SRC, build_mem_world
from tests.integration.schema_support import downgrade_newest, schema_objects, scratch_objects
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]

TRIGGER = ("trigger", "forget_connection_sources")


def test_044_changes_only_the_forget_trigger() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 44
    fresh, before = scratch_objects(44), scratch_objects(43)
    assert {k for k in fresh if k not in before} == set()
    assert {k for k in fresh if k in before and fresh[k] != before[k]} == {TRIGGER}
    assert "body_ref IS NOT 'dropped'" in fresh[TRIGGER][1]


def test_an_upgrade_from_043_equals_a_fresh_database(tmp_path: Path) -> None:
    conn = _at(tmp_path / "at43.db", 43)
    assert schema_version(conn) == 43
    conn.close()
    upgraded = connect(tmp_path / "at43.db")
    try:
        migrate(upgraded)
        assert schema_version(upgraded) == SUPPORTED_SCHEMA_VERSION
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        upgraded.close()


def test_the_downgrade_helper_undoes_044(tmp_path: Path) -> None:
    if SUPPORTED_SCHEMA_VERSION != 44:
        pytest.skip("044 is not the newest migration: the helper would undo a later one")
    world = build_mem_world(tmp_path, dense=False)
    world.store.close()
    db = tmp_path / "pa.db"
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        downgrade_newest(conn)
        assert schema_version(conn) == 43
        trigger = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (TRIGGER[1],))
        assert "body_ref" not in trigger.fetchone()[0]
    with closing(connect(db)) as conn:
        migrate(conn)
        assert schema_objects(conn) == scratch_objects(SUPPORTED_SCHEMA_VERSION)


def test_forgetting_a_connection_deletes_a_text_only_a_dropped_event_shares(
    tmp_path: Path,
) -> None:
    world = build_mem_world(tmp_path, dense=False)
    try:
        words = "shared words zq9"
        dropped = world.message(words, key="dropped")
        with world.store.writer.transaction() as conn:  # X: on connection B, its text dropped
            conn.execute(
                "UPDATE source_events SET connection_id = ?, body_ref = 'dropped'"
                " WHERE event_id = ?",
                (str(CONTROL_CONN), str(dropped)),
            )
        world.message(words, key="kept")  # Y: the same words on the connection A we forget
        digest = content_hash(words)
        sql = "SELECT content_hash FROM source_bodies"
        with world.store.db.reader() as conn:
            before = {r[0] for r in conn.execute(sql)}
            preview = reach_of_connection(conn, world.ctx, str(SRC))
        assert digest in before
        with world.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE connections SET state = 'forgotten' WHERE connection_id = ?", (str(SRC),)
            )
        with world.store.db.reader() as conn:
            deleted = before - {r[0] for r in conn.execute(sql)}
        assert deleted == {digest}
        assert preview.identities[ErasureStore.MESSAGE_TEXTS] == {(h,) for h in deleted}
    finally:
        world.store.close()
