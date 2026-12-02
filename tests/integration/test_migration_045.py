"""Migration 045 (audit 4, finding 11): one new trigger blanks the replies that cite a message
whose text was dropped. A database upgraded from 044 ends with the same schema as a fresh one."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from tests.integration.schema_support import schema_objects, scratch_objects
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]

TRIGGER = ("trigger", "erase_cited_replies_on_text_drop")


def test_045_adds_only_the_text_drop_trigger() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 45
    fresh, before = scratch_objects(45), scratch_objects(44)
    assert {k for k in fresh if k not in before} == {TRIGGER}
    assert {k for k in fresh if k in before and fresh[k] != before[k]} == set()
    assert "OLD.body_ref IS NOT 'dropped'" in fresh[TRIGGER][1]


def test_an_upgrade_from_044_equals_a_fresh_database(tmp_path: Path) -> None:
    _at(tmp_path / "at44.db", 44).close()
    with closing(connect(tmp_path / "at44.db")) as upgraded:
        assert schema_version(upgraded) == 44
        migrate(upgraded)
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
