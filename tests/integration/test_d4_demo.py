from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from pydantic_ai import models

from pa import app


def test_cpu_only_d4_command_exercises_the_complete_local_spine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("D4 offline demonstration must never construct a real model")

    monkeypatch.setattr(app, "build_agent_model", forbidden)
    path = tmp_path / "d4.db"
    assert app.main(["fixture", "d4", "--db", str(path)]) == 0
    report = json.loads(capsys.readouterr().out.split("D4_DEMO ")[-1])
    assert report["fixture_only"] and report["model_calls"] == 1
    assert report["source_fact_task_joined"]
    assert report["replay_no_new_inference"] and report["correction_changes_current_answer"]
    assert report["earlier_known_answer_preserved"] and report["stale_preparation_invalidated"]
    assert report["stale_edit_rejected"] and report["preference_changes_next_preparation"]
    assert report["repair_state"] == "proposed" and report["fixed_appointments_unchanged"]
    assert report["mixed_page_refreshed"] and report["sole_page_erased"]
    assert report["effects_dispatched"] == 0 and models.ALLOW_MODEL_REQUESTS is False
    with sqlite3.connect(path) as conn:
        assert (
            conn.execute("SELECT count(*) FROM obligations WHERE state='active'").fetchone()[0] == 1
        )
        assert conn.execute("SELECT count(*) FROM feedback_receipts").fetchone()[0] == 2
        assert (
            conn.execute("SELECT count(*) FROM memory_pages WHERE state='erased'").fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT count(*) FROM preparations WHERE state='invalidated'").fetchone()[
                0
            ]
            >= 2
        )


def test_d4_command_refuses_an_existing_database_without_overwriting_it(tmp_path: Path) -> None:
    path = tmp_path / "existing.db"
    marker = b"existing fixture state must remain intact"
    path.write_bytes(marker)
    assert app.main(["fixture", "d4", "--db", str(path)]) == 1
    assert path.read_bytes() == marker
