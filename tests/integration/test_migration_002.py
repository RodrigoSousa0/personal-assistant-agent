"""Migration 002: jobs rebuilt for the triage_window kind, and the window tables' constraints."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Database,
    _statements,
    connect,
    load_migrations,
    schema_version,
)
from pa.db.store import Store, open_store

STAMP = "2026-10-24T17:02:00.000000Z"
LATER = "2026-10-24T17:05:00.000000Z"
HASH = "sha256:" + "a" * 64


def _seed(conn: sqlite3.Connection, owner: str = "owner_a") -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO connections (connection_id, owner_id, provider, provider_principal, state,"
        " generation, created_at, updated_at) VALUES (?, ?, 'chat', 'p', 'active', 1, ?, ?)",
        (f"conn_{owner}", owner, STAMP, STAMP),
    )
    for n in (1, 2):
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " VALUES (?, ?, ?, 1, ?, '1', 'provider_ordered', 'message', 'p', 'chat-1', '{}',"
            " ?, ?, 'retained')",
            (f"evt_{owner}_{n}", owner, f"conn_{owner}", f"msg_{n}", STAMP, HASH),
        )


def _version_1(path: Path) -> None:
    conn = connect(path)
    first = load_migrations()[0]
    conn.execute("BEGIN IMMEDIATE")
    for statement in _statements(first.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (1, ?)", (STAMP,))
    _seed(conn)
    conn.execute(
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,"
        " connection_generation, run_at, state, lease_owner, lease_until, attempt, created_at)"
        " VALUES ('job_1', 'owner_a', 'triage_source_event', 'k1', 'evt_owner_a_1',"
        " 'conn_owner_a', 1, ?, 'leased', 'worker_1', ?, 1, ?)",
        (STAMP, LATER, STAMP),
    )
    conn.execute("COMMIT")
    conn.close()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "pa.db"
    open_store(path).close()
    conn = connect(path)
    _seed(conn)
    _seed(conn, "owner_b")
    yield conn
    conn.close()


def _window(
    conn: sqlite3.Connection,
    window_id: str,
    *,
    owner: str = "owner_a",
    state: str = "open",
    closed_at: str | None = None,
    reason: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id, state,"
        " opened_at, last_event_at, total_bytes, closed_at, close_reason)"
        " VALUES (?, ?, ?, 'chat-1', ?, ?, ?, 10, ?, ?)",
        (window_id, owner, f"conn_{owner}", state, STAMP, STAMP, closed_at, reason),
    )


def test_upgrade_from_version_1_keeps_jobs_and_foreign_keys(tmp_path: Path) -> None:
    path = tmp_path / "pa.db"
    _version_1(path)
    Store(Database(path)).close()
    conn = connect(path)
    assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
    row = conn.execute("SELECT state, lease_owner, attempt FROM jobs").fetchone()
    assert tuple(row) == ("leased", "worker_1", 1)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"jobs_owner_state_run_at", "jobs_owner_connection"} <= indexes
    conn.close()


def test_triage_window_jobs_are_accepted_and_unknown_kinds_are_not(
    db: sqlite3.Connection,
) -> None:
    insert = (
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, created_at)"
        " VALUES (?, 'owner_a', ?, ?, ?, 'pending', ?)"
    )
    db.execute(insert, ("job_w", "triage_window", "kw", STAMP, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("job_x", "send_message", "kx", STAMP, STAMP))


def test_half_a_lease_is_rejected_in_any_state(db: sqlite3.Connection) -> None:
    insert = (
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, lease_owner,"
        " lease_until, created_at) VALUES (?, 'owner_a', 'triage_window', ?, ?, ?, ?, ?, ?)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("j1", "k1", STAMP, "pending", "worker_1", None, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("j2", "k2", STAMP, "leased", None, LATER, STAMP))


def test_one_open_window_per_chat_but_many_closed(db: sqlite3.Connection) -> None:
    _window(db, "win_1")
    with pytest.raises(sqlite3.IntegrityError):
        _window(db, "win_2")
    _window(db, "win_3", state="closed", closed_at=LATER, reason="quiet")
    _window(db, "win_4", state="closed", closed_at=LATER, reason="max_age")
    _window(db, "win_b", owner="owner_b")  # another owner's chat is independent


@pytest.mark.parametrize(
    ("state", "closed_at", "reason"),
    [
        ("closed", None, "quiet"),
        ("closed", LATER, None),
        ("open", LATER, None),
        ("open", None, "quiet"),
        ("closed", "2026-10-24T17:01:00.000000Z", "quiet"),  # before the last event
        ("closed", LATER, "bored"),
    ],
)
def test_window_close_fields_are_all_or_nothing(
    db: sqlite3.Connection, state: str, closed_at: str | None, reason: str | None
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _window(db, "win_x", state=state, closed_at=closed_at, reason=reason)


def test_an_event_belongs_to_one_window_of_its_own_owner(db: sqlite3.Connection) -> None:
    _window(db, "win_1")
    _window(db, "win_2", state="closed", closed_at=LATER, reason="quiet")
    member = "INSERT INTO window_events (window_id, owner_id, position, event_id) VALUES (?,?,?,?)"
    db.execute(member, ("win_1", "owner_a", 0, "evt_owner_a_1"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(member, ("win_2", "owner_a", 0, "evt_owner_a_1"))  # second window
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(member, ("win_1", "owner_a", 0, "evt_owner_a_2"))  # same position
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(member, ("win_1", "owner_a", 1, "evt_owner_b_1"))  # another owner's event
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(member, ("win_1", "owner_b", 1, "evt_owner_b_1"))  # another owner's window
