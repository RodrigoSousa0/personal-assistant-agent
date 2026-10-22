"""Migration 003: obligations, link records, episodes, runs and reminder jobs."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import connect
from pa.db.store import open_store

STAMP = "2026-10-24T17:02:00.000000Z"
LATER = "2026-10-24T17:05:00.000000Z"
KEY = "sha256:" + "b" * 64


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "pa.db"
    open_store(path).close()
    conn = connect(path)
    for owner in ("owner_a", "owner_b"):
        conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
        conn.execute(
            "INSERT INTO connections (connection_id, owner_id, provider, provider_principal,"
            " state, generation, created_at, updated_at) VALUES (?, ?, 'chat', 'p', 'active', 1,"
            " ?, ?)",
            (f"conn_{owner}", owner, STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, 'chat-1', 'closed', ?, ?, 10, ?, 'quiet')",
            (f"win_{owner}", owner, f"conn_{owner}", STAMP, STAMP, LATER),
        )
    yield conn
    conn.close()


def _obligation(
    conn: sqlite3.Connection,
    obligation_id: str = "obl_1",
    *,
    owner: str = "owner_a",
    key: str = KEY,
    state: str = "active",
    receipt: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision, closure,"
        " receipt_id, created_at, updated_at) VALUES (?, ?, ?, ?, 'chat-1', 'travel',"
        " 'Travel home for Christmas', ?, 1, '{}', '[]', 1, 'booking_confirmation', ?, ?, ?)",
        (obligation_id, owner, key, f"conn_{owner}", state, receipt, STAMP, STAMP),
    )


def test_one_obligation_per_creation_key_and_owner(db: sqlite3.Connection) -> None:
    _obligation(db)
    with pytest.raises(sqlite3.IntegrityError):
        _obligation(db, "obl_2")
    _obligation(db, "obl_b", owner="owner_b")  # same key, another owner


def test_a_closed_obligation_needs_a_receipt(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _obligation(db, state="closed")
    _obligation(db, state="closed", receipt="rcpt_1")


def test_obligation_history_starts_at_revision_one_without_a_from_state(
    db: sqlite3.Connection,
) -> None:
    _obligation(db)
    event = (
        "INSERT INTO obligation_events (owner_id, obligation_id, revision, from_state, to_state,"
        " reason, window_id, evidence_json, recorded_at) VALUES ('owner_a', 'obl_1', ?, ?,"
        " 'active', 'test', 'win_owner_a', '[]', ?)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(event, (1, "proposed", STAMP))
    db.execute(event, (1, None, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(event, (2, None, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(event.replace("'win_owner_a'", "'win_owner_b'"), (2, "active", STAMP))


def test_one_link_record_per_window_and_no_match_names_no_obligation(
    db: sqlite3.Connection,
) -> None:
    _obligation(db)
    link = (
        "INSERT INTO obligation_links (owner_id, window_id, intent, outcome, obligation_id,"
        " revision, recorded_at) VALUES ('owner_a', 'win_owner_a', ?, ?, ?, ?, ?)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(link, ("cancel", "no_match", "obl_1", 1, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(link, ("upsert", "created", None, None, STAMP))
    db.execute(link, ("upsert", "created", "obl_1", 1, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(link, ("cancel", "no_match", None, None, STAMP))  # second outcome, same window


def test_reminder_jobs_name_an_obligation_revision_and_other_jobs_do_not(
    db: sqlite3.Connection,
) -> None:
    _obligation(db)
    job = (
        "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, run_at, state, obligation_id,"
        " obligation_revision, created_at) VALUES (?, 'owner_a', ?, ?, ?, 'pending', ?, ?, ?)"
    )
    db.execute(job, ("job_r", "obligation_reminder", "k1", LATER, "obl_1", 1, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(job, ("job_x", "obligation_reminder", "k2", LATER, None, None, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(job, ("job_y", "triage_window", "k3", LATER, "obl_1", 1, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(job, ("job_z", "obligation_reminder", "k4", LATER, "obl_1", None, STAMP))
    with pytest.raises(sqlite3.IntegrityError):  # another owner's obligation
        db.execute(
            job.replace("'owner_a'", "'owner_b'"),
            ("job_b", "obligation_reminder", "k5", LATER, "obl_1", 1, STAMP),
        )


def _episode(conn: sqlite3.Connection, owner: str = "owner_a") -> None:
    conn.execute(
        "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms, max_repairs,"
        " calls_used, active_ms_used, repairs_used, cancelled, created_at, updated_at)"
        " VALUES (?, ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
        (f"ep_{owner}", owner, STAMP, STAMP),
    )


@pytest.mark.parametrize(
    ("status", "category", "message"),
    [
        ("completed", "invalid_input", "x"),
        ("failed", None, None),
        ("budget_exhausted", None, None),
        ("failed", "invalid_input", None),
        ("failed", "made_up", "x"),
    ],
)
def test_run_status_and_failure_must_agree(
    db: sqlite3.Connection, status: str, category: str | None, message: str | None
) -> None:
    _episode(db)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id, prompt_version,"
            " model_calls, started_at, ended_at, failure_category, failure_message)"
            " VALUES ('run_1', 'owner_a', 'ep_owner_a', ?, 'm', 'triage-v1', 1, ?, ?, ?, ?)",
            (status, STAMP, LATER, category, message),
        )


def test_a_run_belongs_to_an_episode_of_its_own_owner(db: sqlite3.Connection) -> None:
    _episode(db, "owner_b")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id, prompt_version,"
            " model_calls, started_at, ended_at) VALUES ('run_1', 'owner_a', 'ep_owner_b',"
            " 'completed', 'm', 'triage-v1', 1, ?, ?)",
            (STAMP, LATER),
        )
