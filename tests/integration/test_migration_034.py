"""Migration 034: `chat_skills.disabled_at` (D11.7g). It applies on top of 033, an existing row
reads as on, the timestamp CHECK holds, and the history table (which a switch must not write to)
is unchanged. Every fixture is synthetic."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, load_migrations, schema_version
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-03T09:00:00.000000Z"
HASH = "sha256:" + "e" * 64


@pytest.fixture
def at_033(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at33.db", 33)
    yield conn
    conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    _apply(conn, next(m for m in load_migrations() if m.version == 34))


def _skill(conn: sqlite3.Connection, name: str = "reply-style") -> None:
    conn.execute("INSERT OR IGNORE INTO owners VALUES ('o1', ?)", (STAMP,))
    conn.execute(
        "INSERT INTO chat_skills (owner_id, name, skill_id, description, body, version,"
        " content_hash, turn_id, written_in_tainted_turn, created_at, updated_at)"
        " VALUES ('o1', ?, ?, 'Use when replying', 'Keep it short.', 1, ?, 't1', 0, ?, ?)",
        (name, "cskill_" + name, HASH, STAMP, STAMP),
    )


def test_migration_034_applies_on_top_of_033(at_033: sqlite3.Connection) -> None:
    assert [m.version for m in load_migrations()][33] == 34
    assert schema_version(at_033) == 33
    columns = {r[1] for r in at_033.execute("PRAGMA table_info(chat_skills)")}
    assert "disabled_at" not in columns

    _migrate(at_033)

    assert schema_version(at_033) == 34 <= SUPPORTED_SCHEMA_VERSION
    columns = {r[1] for r in at_033.execute("PRAGMA table_info(chat_skills)")}
    assert "disabled_at" in columns
    assert at_033.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_skill_that_existed_before_reads_as_on(at_033: sqlite3.Connection) -> None:
    _skill(at_033)
    _migrate(at_033)
    row = at_033.execute("SELECT name, disabled_at, body FROM chat_skills").fetchone()
    assert tuple(row) == ("reply-style", None, "Keep it short.")


def test_the_timestamp_check_holds(at_033: sqlite3.Connection) -> None:
    _skill(at_033)
    _migrate(at_033)
    at_033.execute("UPDATE chat_skills SET disabled_at = ?", (STAMP,))
    at_033.execute("UPDATE chat_skills SET disabled_at = NULL")
    for bad in ("yesterday", "2026-11-03", "1"):
        with pytest.raises(sqlite3.IntegrityError):
            at_033.execute("UPDATE chat_skills SET disabled_at = ?", (bad,))


def test_the_history_check_is_unchanged_so_a_switch_is_not_a_history_row(
    at_033: sqlite3.Connection,
) -> None:
    _migrate(at_033)
    row = at_033.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'chat_skill_history'"
    ).fetchone()
    assert "op IN ('create', 'update', 'remove', 'erase')" in row[0]
