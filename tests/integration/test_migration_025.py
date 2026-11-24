"""Migration 025: conversation sessions and turns, their search index and erasure trigger (D4.11).

It must apply on an empty database and on one that already holds an owner's events at version 24,
with foreign keys enforced, and its CHECKs and triggers must hold the guarantees the conversation
log relies on: only owner turns are searchable, a reply belongs to one owner turn, and erasing the
source event removes the turn, its reply and the index entries together.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    _statements,  # pyright: ignore[reportPrivateUsage]  # builds a database at an old version
    connect,
    load_migrations,
    migrate,
    schema_version,
)
from pa.db.store import open_store

STAMP = "2026-10-26T08:00:00.000000Z"
OWNER = "owner_025"
EVENT = "evt_025_old"
HASH = "sha256:" + "d" * 64
BODY = "synthetic message from before the upgrade"


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _seed_old_event(conn: sqlite3.Connection, event_id: str = EVENT, owner: str = OWNER) -> None:
    conn.execute("INSERT OR IGNORE INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT OR IGNORE INTO connections"
        " VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (f"conn_{owner}", owner, STAMP, STAMP),
    )
    conn.execute("INSERT OR IGNORE INTO source_bodies VALUES (?, ?, ?)", (owner, HASH, BODY))
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, ?, 'r1',"
        " 'provider_ordered', 'message', 'principal', 'thread', '{}', ?, ?, 'retained')",
        (event_id, owner, f"conn_{owner}", f"owner_command:chat:{event_id}", STAMP, HASH),
    )


def _session(conn: sqlite3.Connection, session_id: str = "sess_1", owner: str = OWNER) -> None:
    conn.execute(
        "INSERT INTO conversation_sessions (owner_id, session_id, started_at) VALUES (?, ?, ?)",
        (owner, session_id, STAMP),
    )


def _owner_turn(conn: sqlite3.Connection, **changes: Any) -> int:
    row: dict[str, Any] = {
        "owner_id": OWNER,
        "session_id": "sess_1",
        "role": "owner",
        "text": "synthetic owner words",
        "event_id": EVENT,
        "created_at": STAMP,
    } | changes
    cursor = conn.execute(
        # Column names are this test's own literals; every value is a bound parameter.
        f"INSERT INTO conversation_turns ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _reply(conn: sqlite3.Connection, reply_to: int, text: str = "synthetic reply words") -> int:
    cursor = conn.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
        " cited_json, created_at) VALUES (?, 'sess_1', 'assistant', ?, ?, '[]', ?)",
        (OWNER, text, reply_to, STAMP),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _hits(conn: sqlite3.Connection, term: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM conversation_turns_fts WHERE conversation_turns_fts MATCH ?",
        (term,),
    ).fetchone()[0]


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    """A connection at the newest schema with one retained owner event to attach turns to."""
    conn = connect(tmp_path / "at25.db")
    migrate(conn)
    _seed_old_event(conn)
    _session(conn)
    return conn


def test_it_applies_on_an_empty_database_with_foreign_keys_on(tmp_path: Path) -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 25
    assert [m.version for m in load_migrations()] == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    conn = connect(tmp_path / "fresh.db")
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        migrate(conn)
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {
            "conversation_sessions",
            "conversation_turns",
            "conversation_turns_fts",
            "erase_conversation_turns",
        } <= names
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_it_upgrades_a_database_at_024_that_already_holds_events(tmp_path: Path) -> None:
    path = tmp_path / "at24.db"
    conn = connect(path)
    try:
        for migration in load_migrations():
            if migration.version > 24:
                break
            _apply(conn, migration)
        assert schema_version(conn) == 24
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        _seed_old_event(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert "conversation_turns" not in tables

        migrate(conn)

        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT count(*) FROM source_events").fetchone()[0] == 1
        # The old event is usable as the source of a new turn straight away.
        _session(conn)
        _owner_turn(conn)
        assert _hits(conn, "owner") == 1
    finally:
        conn.close()

    with open_store(path) as store, store.db.reader() as reader:  # reopening is idempotent
        assert schema_version(reader) == SUPPORTED_SCHEMA_VERSION


def test_only_owner_turns_are_searchable_and_a_reply_cascades_with_its_turn(
    db: sqlite3.Connection,
) -> None:
    turn = _owner_turn(db, text="the quokka dentist visit")
    _reply(db, turn, "your platypus appointment is booked")

    assert _hits(db, "quokka") == 1
    assert _hits(db, "platypus") == 0  # a reply is never retrieved on its own

    db.execute("DELETE FROM conversation_turns WHERE seq = ?", (turn,))
    assert db.execute("SELECT count(*) FROM conversation_turns").fetchone()[0] == 0
    assert _hits(db, "quokka") == 0


def test_erasing_the_source_event_removes_the_turn_the_reply_and_the_index_entry(
    db: sqlite3.Connection,
) -> None:
    _seed_old_event(db, "evt_025_keep")
    gone = _owner_turn(db, text="narwhal words")
    _reply(db, gone)
    # Same text on another event: erased by identity, never by text.
    _owner_turn(db, text="narwhal words", event_id="evt_025_keep")

    db.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (EVENT,))

    rows = db.execute("SELECT role, event_id FROM conversation_turns").fetchall()
    assert [tuple(r) for r in rows] == [("owner", "evt_025_keep")]
    assert _hits(db, "narwhal") == 1  # only the surviving turn is still indexed
    db.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_025_keep'")
    assert db.execute("SELECT count(*) FROM conversation_turns").fetchone()[0] == 0
    assert _hits(db, "narwhal") == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"role": "system"},
        {"text": ""},
        {"text": "x" * 4097},
        {"text": "nul\x00inside"},
        {"session_id": ""},
        {"session_id": "sess_unknown"},  # foreign key to conversation_sessions
        {"event_id": None},  # an owner turn names its event
        {"event_id": "evt_025_missing"},  # foreign key to source_events
        {"owner_id": "owner_nobody"},  # foreign key to owners
        {"created_at": "yesterday"},
        {"provider_message_id": ""},
        {"cited_json": "[]"},  # only a reply carries citations
        {"plan_json": "{}"},
    ],
)
def test_invalid_turns_are_rejected(db: sqlite3.Connection, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _owner_turn(db, **changes)


def test_replies_and_events_are_unique_per_turn(db: sqlite3.Connection) -> None:
    turn = _owner_turn(db)
    with pytest.raises(sqlite3.IntegrityError):
        _owner_turn(db, text="same event twice")  # one turn per (owner, event)
    _reply(db, turn)
    with pytest.raises(sqlite3.IntegrityError):
        _reply(db, turn, "a second reply")
    with pytest.raises(sqlite3.IntegrityError):  # a reply must point at a turn
        db.execute(
            "INSERT INTO conversation_turns (owner_id, session_id, role, text, created_at)"
            " VALUES (?, 'sess_1', 'assistant', 'orphan', ?)",
            (OWNER, STAMP),
        )
    with pytest.raises(sqlite3.IntegrityError):  # an assistant turn has no event
        db.execute(
            "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
            " reply_to_seq, created_at) VALUES (?, 'sess_1', 'assistant', 'x', ?, ?, ?)",
            (OWNER, EVENT, turn, STAMP),
        )


def test_a_session_is_unique_per_owner_and_the_newest_row_is_current(
    db: sqlite3.Connection,
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _session(db, "sess_1")
    _session(db, "sess_2")
    newest = db.execute(
        "SELECT session_id FROM conversation_sessions WHERE owner_id = ? ORDER BY seq DESC LIMIT 1",
        (OWNER,),
    ).fetchone()
    assert newest[0] == "sess_2"


# --- a reply goes when a source it cited goes ------------------------------------------------


def _cited_reply(conn: sqlite3.Connection, reply_to: int, text: str, *refs: str) -> int:
    cursor = conn.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
        " cited_json, plan_json, created_at) VALUES (?, 'sess_1', 'assistant', ?, ?, ?,"
        ' \'{"outcome":"answered"}\', ?)',
        (OWNER, text, reply_to, json.dumps(list(refs)), STAMP),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _reply_row(conn: sqlite3.Connection, seq: int) -> tuple[str, str, str]:
    row = conn.execute(
        "SELECT text, cited_json, plan_json FROM conversation_turns WHERE seq = ?", (seq,)
    ).fetchone()
    return (row[0], row[1], row[2])


def _erase(conn: sqlite3.Connection, kind: str, ident: str) -> None:
    """Make the source `kind:ident` unavailable the way the real paths do."""
    if kind == "event":
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (OWNER, ident),
        )
    elif kind == "retracted":
        conn.execute(
            "INSERT INTO source_retractions VALUES (?, ?, ?, ?)", (OWNER, ident, EVENT, STAMP)
        )
    elif kind == "obligation":
        conn.execute(
            "INSERT INTO obligation_redactions VALUES (?, ?, 1, ?, ?)", (OWNER, ident, EVENT, STAMP)
        )
    else:
        conn.execute(
            "UPDATE fact_changes SET payload_json = NULL, erased = 1 WHERE fact_id = ?", (ident,)
        )


@pytest.mark.parametrize(
    ("kind", "ref", "ident"),
    [
        ("event", "event:evt_025_src", "evt_025_src"),
        ("retracted", "event:evt_025_src", "evt_025_src"),
        ("obligation", "obligation:obl_025", "obl_025"),
        ("fact", "fact:fact_025", "fact_025"),
    ],
)
def test_erasing_what_a_reply_cited_erases_the_reply_text_by_identity(
    db: sqlite3.Connection, kind: str, ref: str, ident: str
) -> None:
    _seed_old_event(db, "evt_025_src")
    db.execute("PRAGMA foreign_keys = OFF")  # the obligation and fact rows are bare stand-ins
    db.execute(
        "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
        " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json)"
        " VALUES ('fact_025', ?, 'ent', 'p', 1, 'mk', 'sha256:x', 'assert', ?, ?, '{}')",
        (OWNER, STAMP, STAMP),
    )
    turn = _owner_turn(db)
    cited = _cited_reply(db, turn, "the secret quote from the source", ref)
    unrelated = _cited_reply_for_second_turn(db)

    _erase(db, kind, ident)

    assert _reply_row(db, cited) == ("[erased]", "[]", '{"outcome":"erased"}')
    assert (
        db.execute(
            "SELECT count(*) FROM conversation_turns WHERE text LIKE '%secret quote%'"
        ).fetchone()[0]
        == 0
    )
    # The row stays, so the question is still answered and is not asked again.
    assert (
        db.execute(
            "SELECT count(*) FROM conversation_turns WHERE reply_to_seq = ?", (turn,)
        ).fetchone()[0]
        == 1
    )
    # A reply that cited something else is untouched.
    assert _reply_row(db, unrelated)[0] == "reply built from another source"


def _cited_reply_for_second_turn(db: sqlite3.Connection) -> int:
    _seed_old_event(db, "evt_025_other")
    second = _owner_turn(db, event_id="evt_025_other", text="second owner words")
    return _cited_reply(db, second, "reply built from another source", "event:evt_025_other")


def test_another_owners_reply_citing_the_same_identifier_is_not_touched(
    db: sqlite3.Connection,
) -> None:
    _seed_old_event(db, "evt_025_src")
    _seed_old_event(db, "evt_b_own", owner="owner_b")
    _session(db, "sess_b", owner="owner_b")
    mine = _owner_turn(db)
    _cited_reply(db, mine, "mine", "event:evt_025_src")
    theirs_turn = _owner_turn(
        db, owner_id="owner_b", session_id="sess_b", event_id="evt_b_own", text="b words"
    )
    theirs = db.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
        " cited_json, created_at) VALUES ('owner_b', 'sess_b', 'assistant', 'theirs', ?,"
        " '[\"event:evt_025_src\"]', ?)",
        (theirs_turn, STAMP),
    ).lastrowid
    assert theirs is not None

    _erase(db, "event", "evt_025_src")

    assert (
        db.execute("SELECT text FROM conversation_turns WHERE seq = ?", (theirs,)).fetchone()[0]
        == "theirs"
    )


def _unsent_answer(conn: sqlite3.Connection, action_id: str, state: str, template: str) -> None:
    payload = json.dumps({"arguments": {"template": template, "text": "Your dentist is Dr Silva."}})
    conn.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, state, attempts, redacted,"
        " created_at, expires_at, updated_at) VALUES (?, ?, 'notify_owner', 1, 1, 1, ?, 1,"
        " 'sha256:aa', ?, 'preview text', '[]', ?, 1, 0, ?, '2026-10-27T08:00:00.000000Z', ?)",
        (OWNER, action_id, f"sha256:{action_id}", payload, state, STAMP, STAMP),
    )


@pytest.mark.parametrize("kind", ["event", "retracted"])
def test_erasing_what_a_reply_cited_cancels_and_redacts_the_unsent_answers_only(
    db: sqlite3.Connection, kind: str
) -> None:
    _seed_old_event(db, "evt_025_src")
    turn = _owner_turn(db)
    _cited_reply(db, turn, "Your dentist is Dr Silva.", "event:evt_025_src")
    db.execute("PRAGMA foreign_keys = OFF")
    _unsent_answer(db, "act_retry", "known_not_sent", "owner_answer")
    _unsent_answer(db, "act_ready", "ready", "owner_answer")
    _unsent_answer(db, "act_flying", "dispatching", "owner_answer")
    # Not an answer. A notice, because migration 039 cancels an unsent command reply
    # (`owner_reply`) on any erasure (test_migration_039.py).
    _unsent_answer(db, "act_other", "known_not_sent", "new_task")

    _erase(db, kind, "evt_025_src")

    rows = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT action_id, state, redacted, payload_json IS NULL, preview IS NULL FROM actions"
        )
    }
    assert rows["act_retry"] == ("cancelled", 1, 1, 1)
    assert rows["act_ready"] == ("cancelled", 1, 1, 1)
    assert rows["act_flying"] == ("dispatching", 0, 0, 0)  # in flight keeps its state
    assert rows["act_other"] == ("known_not_sent", 0, 0, 0)  # an ordinary notice is not an answer


def test_an_answer_unrelated_to_the_erased_source_is_left_alone(db: sqlite3.Connection) -> None:
    _seed_old_event(db, "evt_025_src")
    _seed_old_event(db, "evt_025_kept")
    turn = _owner_turn(db)
    _cited_reply(db, turn, "reply", "event:evt_025_kept")
    db.execute("PRAGMA foreign_keys = OFF")
    _unsent_answer(db, "act_retry", "known_not_sent", "owner_answer")

    _erase(db, "event", "evt_025_src")

    assert tuple(db.execute("SELECT state, redacted FROM actions").fetchone()) == (
        "known_not_sent",
        0,
    )
