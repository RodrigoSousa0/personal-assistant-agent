"""Migration 030: owner notes learn the chat digest (kind `info`, source `chat_digest`).

The two note tables are rebuilt (a CHECK cannot change in place): their rows and sequence keep
their values, the new values are accepted, an invalid one still is not, and the erasure triggers
of migration 029 (which name both tables) still scrub a note when its source event is erased.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import load_migrations
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-02T09:00:00.000000Z"


@pytest.fixture
def at_029(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at29.db", 29)
    yield conn
    conn.close()


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    conn.execute(
        "INSERT INTO owner_notes VALUES ('o1', 'n1', 'note', 'k', 'likes aisle seats',"
        " 'owner_stated', 't1', ?, ?, ?)",
        (STAMP, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
        " at, turn_id) VALUES ('o1', 'n1', 'save', 'note', NULL, 'likes aisle seats', ?, 't1')",
        (STAMP,),
    )
    conn.execute("INSERT INTO owner_note_derivations VALUES ('o1', 'n1', 'event:evt_1')")


def test_rows_survive_new_values_are_accepted_and_bad_ones_are_not(
    at_029: sqlite3.Connection,
) -> None:
    conn = at_029
    _seed(conn)
    before = [tuple(r) for r in conn.execute("SELECT rowid, * FROM owner_notes")]
    history = [tuple(r) for r in conn.execute("SELECT * FROM owner_note_history")]

    _apply(conn, next(m for m in load_migrations() if m.version == 30))

    assert [tuple(r) for r in conn.execute("SELECT rowid, * FROM owner_notes")] == before
    assert [tuple(r) for r in conn.execute("SELECT * FROM owner_note_history")] == history
    conn.execute(
        "INSERT INTO owner_notes VALUES ('o1', 'n2', 'info', 'person.ana.1', 'person|Ana|family||',"
        " 'chat_digest', 'digest:w1', ?, ?, ?)",
        (STAMP, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
        " at, turn_id) VALUES ('o1', 'n2', 'save', 'info', NULL, 'x', ?, 'd')",
        (STAMP,),
    )
    for kind, source in (("other", "owner_stated"), ("info", "somebody")):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO owner_notes VALUES ('o1', 'n3', ?, NULL, 'x', ?, 't', ?, ?, ?)",
                (kind, source, STAMP, STAMP, STAMP),
            )
    with pytest.raises(sqlite3.IntegrityError):  # the unique key still holds
        conn.execute(
            "INSERT INTO owner_notes VALUES ('o1', 'n4', 'info', 'person.ana.1', 'y',"
            " 'chat_digest', 't', ?, ?, ?)",
            (STAMP, STAMP, STAMP),
        )
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_triggers_and_indexes_that_named_the_tables_are_back(
    at_029: sqlite3.Connection,
) -> None:
    conn = at_029
    names = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger','index')")
    }
    _apply(conn, next(m for m in load_migrations() if m.version == 30))
    after = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger','index')")
    }
    assert names <= after
    for wanted in (
        "erase_owner_notes_on_event_erasure",
        "erase_owner_notes_on_retraction",
        "erase_cited_replies_on_note_removal",
        "owner_notes_key",
        "owner_note_history_note",
    ):
        assert wanted in after


def test_only_the_digest_may_write_an_info_line(at_029: sqlite3.Connection) -> None:
    """A model-written or owner-stated line of kind `info` would be read as trusted digest data
    (or the reverse): the table itself refuses the pairing."""
    conn = at_029
    conn.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    _apply(conn, next(m for m in load_migrations() if m.version == 30))
    for source in ("owner_stated", "model_from_message"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO owner_notes VALUES ('o1', 'n1', 'info', 'k', 'x', ?, 't', ?, ?, ?)",
                (source, STAMP, STAMP, STAMP),
            )
    conn.execute(
        "INSERT INTO owner_notes VALUES ('o1', 'n2', 'info', 'k', 'x', 'chat_digest', 't',"
        " ?, ?, ?)",
        (STAMP, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO owner_notes VALUES ('o1', 'n3', 'note', NULL, 'y', 'owner_stated', 't',"
        " ?, ?, ?)",
        (STAMP, STAMP, STAMP),
    )  # the other kinds are unchanged
