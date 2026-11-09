"""D11.9c seam c: `john run` records what it last found of the local model in the run-status file,
so the session's toolbar never calls Ollama. No new table; the file keeps its other keys."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.core.clock import VirtualClock
from pa.ops.run_status import MODEL_STATES, read_run_status, read_run_view
from pa.ops.runtime import MODEL_FLUSH_S, RuntimeHealth

START = datetime(2026, 10, 28, 13, 32, tzinfo=UTC)


def _health(tmp_path: Path) -> tuple[RuntimeHealth, VirtualClock, Path]:
    clock = VirtualClock(START)
    db = tmp_path / "pa.db"
    path = db.with_name(db.name + ".run-status.json")
    return RuntimeHealth(clock, path), clock, db


def test_the_model_state_and_check_time_are_written_beside_the_other_keys(tmp_path: Path) -> None:
    health, clock, db = _health(tmp_path)
    health.set_state("running")
    health.set_model("resident")
    data = read_run_status(db)
    assert data is not None
    assert data["state"] == "running" and data["lines"] == []
    assert data["model"] == {"state": "resident", "checked_at": clock.now().isoformat()}


def test_the_reader_gives_the_state_and_time(tmp_path: Path) -> None:
    health, clock, db = _health(tmp_path)
    health.set_model("unavailable")
    view = read_run_view(db)
    assert view.model == "unavailable"
    assert view.model_checked_at == clock.now()


def test_a_file_without_a_model_record_reads_as_unknown(tmp_path: Path) -> None:
    health, _, db = _health(tmp_path)
    health.set_state("running")
    view = read_run_view(db)
    assert view.model is None and view.model_checked_at is None


def test_damage_or_tampering_reads_as_unknown_never_echoed(tmp_path: Path) -> None:
    health, _, db = _health(tmp_path)
    health.set_state("running")
    path = db.with_name(db.name + ".run-status.json")
    body = json.loads(path.read_text(encoding="utf-8"))
    for bad in ({"state": "rm -rf /", "checked_at": "x"}, "resident", 7, {"state": 3}):
        body["model"] = bad
        path.write_text(json.dumps(body), encoding="utf-8")
        view = read_run_view(db)
        assert view.model is None and view.model_checked_at is None
    body["model"] = {"state": "resident", "checked_at": "not a time"}
    path.write_text(json.dumps(body), encoding="utf-8")
    view = read_run_view(db)
    assert view.model == "resident" and view.model_checked_at is None


def test_an_unknown_state_is_refused_by_the_writer(tmp_path: Path) -> None:
    health, _, db = _health(tmp_path)
    health.set_model("on fire")
    assert read_run_view(db).model is None
    assert {"resident", "loading", "unavailable"} == MODEL_STATES


def test_a_busy_queue_does_not_rewrite_the_file_on_every_call(tmp_path: Path) -> None:
    health, clock, db = _health(tmp_path)
    health.set_model("resident")
    first = read_run_view(db).model_checked_at
    clock.advance(timedelta(seconds=MODEL_FLUSH_S / 3))
    health.set_model("resident")
    assert read_run_view(db).model_checked_at == first  # same state, inside the window
    clock.advance(timedelta(seconds=MODEL_FLUSH_S))
    health.set_model("resident")
    assert read_run_view(db).model_checked_at == clock.now()
    health.set_model("unavailable")  # a change is always written at once
    assert read_run_view(db).model == "unavailable"


def test_model_starting_says_loading_until_the_model_is_known_resident(tmp_path: Path) -> None:
    health, _, db = _health(tmp_path)
    health.model_starting()
    assert read_run_view(db).model == "loading"
    health.set_model("resident")
    health.model_starting()
    assert read_run_view(db).model == "resident"
