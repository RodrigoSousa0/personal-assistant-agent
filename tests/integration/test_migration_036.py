"""Migration 036 (D4.19e, OD-3): scrub the text that owner-memory history kept after an eviction
or a skill removal. It is data only, so the schema is unchanged, it blanks only the targeted rows,
it keeps every row, and a second run changes nothing. Every fixture is synthetic."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, load_migrations, schema_version
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-18T09:00:00.000000Z"
HASH = "sha256:" + "d" * 64


@pytest.fixture
def at_035(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at35.db", 35)
    yield conn
    conn.close()


def _migration() -> object:
    return next(m for m in load_migrations() if m.version == 36)


def _note_history(
    conn: sqlite3.Connection, note_id: str, op: str, before: str | None, after: str | None
) -> None:
    conn.execute(
        "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
        " at, turn_id) VALUES ('o1', ?, ?, 'note', ?, ?, ?, 't1')",
        (note_id, op, before, after, STAMP),
    )


def _note(conn: sqlite3.Connection, note_id: str, text: str) -> None:
    conn.execute(
        "INSERT INTO owner_notes (owner_id, note_id, kind, key, text, source, turn_id, created_at,"
        " updated_at, last_used_at) VALUES ('o1', ?, 'note', NULL, ?, 'model_from_message', 't1',"
        " ?, ?, ?)",
        (note_id, text, STAMP, STAMP, STAMP),
    )


def _skill_history(
    conn: sqlite3.Connection, skill_id: str, name: str, op: str, text: str | None
) -> None:
    conn.execute(
        "INSERT INTO chat_skill_history (owner_id, skill_id, name, op, version, before_hash,"
        " before_description, before_body, after_description, after_body, at, turn_id)"
        " VALUES ('o1', ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 't1')",
        (skill_id, name, op, HASH, text, text, text, text, STAMP),
    )


def _live_skill(conn: sqlite3.Connection, skill_id: str, name: str) -> None:
    conn.execute(
        "INSERT INTO chat_skills (owner_id, name, skill_id, description, body, version,"
        " content_hash, turn_id, written_in_tainted_turn, created_at, updated_at)"
        " VALUES ('o1', ?, ?, 'Livedesc', 'Livebody', 1, ?, 't1', 0, ?, ?)",
        (name, skill_id, HASH, STAMP, STAMP),
    )


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    # Notes: an evicted one (rows that wrote it, and the evict row), a live one, a forgotten one
    # (already scrubbed by forget) and a live one whose history shows an old eviction of another.
    _note(conn, "n_live", "Livetext")
    _note_history(conn, "n_live", "save", None, "Livetext")
    _note_history(conn, "n_evicted", "save", None, "Evictedtext")
    _note_history(conn, "n_evicted", "update", "Evictedtext", "Evictedtext2")
    _note_history(conn, "n_evicted", "evict", "Evictedtext2", None)
    _note_history(conn, "n_forgot", "forget", None, None)
    # Skills: removed for good, removed then written again under a new ID (the old ID is gone,
    # the new one is live), and one that was never removed.
    _skill_history(conn, "s_removed", "gone", "create", "Removedtext")
    _skill_history(conn, "s_removed", "gone", "remove", "Removedtext")
    _skill_history(conn, "s_live", "stays", "create", "Staystext")
    _live_skill(conn, "s_live", "stays")


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    queries = {
        "owner_notes": "SELECT * FROM owner_notes ORDER BY 1, 2",
        "owner_note_history": "SELECT * FROM owner_note_history ORDER BY 1, 2",
        "chat_skills": "SELECT * FROM chat_skills ORDER BY 1, 2",
        "chat_skill_history": "SELECT * FROM chat_skill_history ORDER BY 1, 2",
    }
    return {name: [tuple(row) for row in conn.execute(sql)] for name, sql in queries.items()}


def _note_texts(conn: sqlite3.Connection, note_id: str) -> list[tuple[object, object]]:
    return [
        (r["before_text"], r["after_text"])
        for r in conn.execute(
            "SELECT before_text, after_text FROM owner_note_history WHERE note_id = ? ORDER BY seq",
            (note_id,),
        )
    ]


def test_migration_036_scrubs_only_the_targeted_rows_and_keeps_every_row(
    at_035: sqlite3.Connection,
) -> None:
    assert [m.version for m in load_migrations()][35] == 36
    assert schema_version(at_035) == 35
    _seed(at_035)
    schema_before = at_035.execute(
        "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    before = _snapshot(at_035)

    _apply(at_035, _migration())  # pyright: ignore[reportArgumentType]

    assert schema_version(at_035) == 36 <= SUPPORTED_SCHEMA_VERSION
    assert at_035.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_035.execute("PRAGMA foreign_key_check").fetchall() == []
    after = _snapshot(at_035)
    # Counts are unchanged and the live tables are untouched.
    assert {t: len(rows) for t, rows in after.items()} == {
        t: len(rows) for t, rows in before.items()
    }
    assert after["owner_notes"] == before["owner_notes"]
    assert after["chat_skills"] == before["chat_skills"]
    assert (
        at_035.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        == schema_before
    )

    # An evicted note: every row of it lost its text, and kept who, when and the operation.
    assert _note_texts(at_035, "n_evicted") == [(None, None)] * 3
    assert [
        r[0]
        for r in at_035.execute(
            "SELECT op FROM owner_note_history WHERE note_id = 'n_evicted' ORDER BY seq"
        )
    ] == ["save", "update", "evict"]
    # A live note keeps its history text; so does anything else.
    assert _note_texts(at_035, "n_live") == [(None, "Livetext")]

    # A removed skill: every text column of every row is NULL; ops, versions and hashes stay.
    rows = at_035.execute(
        "SELECT * FROM chat_skill_history WHERE skill_id = 's_removed' ORDER BY seq"
    ).fetchall()
    assert [r["op"] for r in rows] == ["create", "remove"]
    for r in rows:
        assert (
            r["before_description"],
            r["before_body"],
            r["after_description"],
            r["after_body"],
        ) == (None,) * 4
        assert r["before_hash"] == HASH and r["name"] == "gone"
    # A skill that was not removed is untouched.
    (kept,) = at_035.execute(
        "SELECT * FROM chat_skill_history WHERE skill_id = 's_live'"
    ).fetchall()
    assert kept["before_body"] == "Staystext"


def test_migration_036_is_idempotent(at_035: sqlite3.Connection) -> None:
    _seed(at_035)
    migration = _migration()
    _apply(at_035, migration)  # pyright: ignore[reportArgumentType]
    once = _snapshot(at_035)
    # The same statements again (the version row is not inserted twice).
    from pa.db.connection import _statements  # pyright: ignore[reportPrivateUsage]

    for statement in _statements(migration.sql):  # pyright: ignore[reportAttributeAccessIssue]
        before_changes = at_035.total_changes
        at_035.execute(statement)
        assert at_035.total_changes == before_changes  # nothing left to blank
    assert _snapshot(at_035) == once


def test_migration_036_on_an_empty_database_changes_nothing(at_035: sqlite3.Connection) -> None:
    _apply(at_035, _migration())  # pyright: ignore[reportArgumentType]
    assert schema_version(at_035) == 36
    assert _snapshot(at_035) == {
        "owner_notes": [],
        "owner_note_history": [],
        "chat_skills": [],
        "chat_skill_history": [],
    }
