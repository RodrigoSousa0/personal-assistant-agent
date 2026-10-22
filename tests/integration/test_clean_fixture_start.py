"""D2.5 acceptance 12 and 13: `pa fixture run` from a fresh database is repeatable and idempotent,
and it never reaches a model."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from pydantic_ai import models

from pa.app import main
from pa.core.models import JobKind, JobState, WindowCloseReason, WindowState
from pa.core.results import ErrorCategory
from pa.db.connection import connect

TABLES = (
    "owners",
    "connections",
    "source_events",
    "source_bodies",
    "jobs",
    "conversation_windows",
    "window_events",
)


def run(db: Path, capsys: pytest.CaptureFixture[str]) -> str:
    assert main(["fixture", "run", "--db", str(db)]) == 0
    return capsys.readouterr().out


def counts(db: Path) -> dict[str, int]:
    conn = connect(db, read_only=True)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}  # noqa: S608 - fixed table names
    finally:
        conn.close()


def snapshot(db: Path) -> dict[str, list[tuple[object, ...]]]:
    conn = connect(db, read_only=True)
    try:
        return {
            t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()]  # noqa: S608 - fixed table names
            for t in TABLES
        }
    finally:
        conn.close()


def test_the_model_stays_switched_off_for_the_whole_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert models.ALLOW_MODEL_REQUESTS is False
    run(tmp_path / "pa.db", capsys)  # would raise if anything tried a model request


def test_a_fresh_run_stores_the_two_christmas_messages_in_two_windows_with_two_jobs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "pa.db"
    run(db, capsys)

    assert counts(db) == {
        "owners": 1,
        "connections": 1,
        "source_events": 2,  # the owner's /status on the control chat is a command, not source
        "source_bodies": 2,
        # The fixture replays live arrival: the reply comes 3 minutes after the question, so
        # with the 60 s quiet default each message closes its own window (plan 24.3).
        "jobs": 4,  # two event jobs and two window jobs
        "conversation_windows": 2,
        "window_events": 2,
    }
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        windows = conn.execute("SELECT * FROM conversation_windows ORDER BY opened_at").fetchall()
        for window in windows:
            assert window["state"] == WindowState.CLOSED.value
            assert window["close_reason"] == WindowCloseReason.QUIET.value
            assert window["resource_id"] == "chat_family_demo"
        ordered = conn.execute(
            "SELECT w.window_id, b.body FROM window_events w"
            " JOIN source_events e ON e.owner_id = w.owner_id AND e.event_id = w.event_id"
            " JOIN source_bodies b ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
            " JOIN conversation_windows c ON c.window_id = w.window_id"
            " ORDER BY c.opened_at, w.position"
        ).fetchall()
        assert [(r["window_id"], r["body"]) for r in ordered] == [
            (windows[0]["window_id"], "Vens cá a casa no Natal?"),
            (windows[1]["window_id"], "Sim, depois dos exames. Vejo voos amanhã."),
        ]
        kinds = conn.execute("SELECT kind, state FROM jobs ORDER BY rowid").fetchall()
        assert [(r["kind"], r["state"]) for r in kinds] == [
            (JobKind.TRIAGE_SOURCE_EVENT.value, JobState.SUCCEEDED.value),
            (JobKind.TRIAGE_SOURCE_EVENT.value, JobState.SUCCEEDED.value),
            (JobKind.TRIAGE_WINDOW.value, JobState.PENDING.value),
            (JobKind.TRIAGE_WINDOW.value, JobState.PENDING.value),
        ]
    finally:
        conn.close()


def test_the_output_names_events_the_window_in_order_and_the_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "pa.db"
    out = run(db, capsys)
    conn = sqlite3.connect(db)
    try:
        event_ids = [r[0] for r in conn.execute("SELECT event_id FROM source_events ORDER BY seq")]
        (window_id,) = conn.execute("SELECT window_id FROM conversation_windows").fetchone()
        (job_id,) = conn.execute("SELECT job_id FROM jobs WHERE kind = 'triage_window'").fetchone()
        members = [
            r[0]
            for r in conn.execute("SELECT event_id FROM window_events ORDER BY position").fetchall()
        ]
    finally:
        conn.close()
    assert members == event_ids
    for identifier in (*event_ids, window_id, job_id):
        assert identifier in out
    positions = [out.index(i) for i in members]
    assert positions == sorted(positions)
    assert out.index(window_id) < out.index(job_id)


def test_the_owner_command_is_recognised_but_never_stored_as_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = run(tmp_path / "pa.db", capsys)
    assert "owner command status" in out
    assert "/status" not in out  # message text is never printed


def test_a_second_run_prints_the_same_ids_and_creates_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "pa.db"
    first = run(db, capsys)
    before = snapshot(db)
    second = run(db, capsys)
    assert second == first
    assert snapshot(db) == before  # no row created, changed or leased by the second run


def test_two_fresh_databases_give_the_same_event_window_and_job_ids(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path / "one.db", capsys) == run(tmp_path / "two.db", capsys)


def test_a_repeat_after_the_first_run_is_also_clean_with_a_new_process_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "pa.db"
    run(db, capsys)
    for _ in range(2):
        run(db, capsys)
    assert counts(db)["conversation_windows"] == 2
    assert counts(db)["jobs"] == 4


def test_a_database_from_newer_code_is_refused_with_a_typed_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "pa.db"
    run(db, capsys)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO schema_version VALUES (99, '2026-10-24T17:00:00.000000Z')")
    conn.commit()
    conn.close()
    assert main(["fixture", "run", "--db", str(db)]) == 1
    assert ErrorCategory.INVALID_INPUT.value in capsys.readouterr().out
