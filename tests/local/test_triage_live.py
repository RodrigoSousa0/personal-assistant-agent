"""Model-backed development fixture replay, never selected by offline CI."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from pydantic_ai import models

from pa.app import main

pytestmark = pytest.mark.local_model


def test_local_christmas_replay_preserves_uncertainty_then_cancels_and_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    path = tmp_path / "local-triage.db"
    args = ["fixture", "run", "--triage", "--db", str(path)]
    assert main(args) == 0
    with sqlite3.connect(path) as conn:
        ((obligation_id, state, tentative, due_json, receipt),) = conn.execute(
            "SELECT obligation_id, state, tentative, due_json, receipt_id FROM obligations"
        ).fetchall()
        assert (state, tentative, receipt) == ("active", 1, None)
        due = json.loads(due_json)
        assert due["label"] == "Natal" and due["uncertain"]
        assert due["start"] is None and due["end"] is None
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone() == (2,)
        assert conn.execute("SELECT SUM(active_ms_used) FROM episodes").fetchone()[0] > 0
        assert all(
            0 < actual <= estimate <= 6144
            for estimate, actual in conn.execute(
                "SELECT estimated_input_tokens, input_tokens FROM runs"
            )
        )
    cancel = [*args, "--cancel"]
    assert main(cancel) == 0
    assert main(cancel) == 0
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT obligation_id, state, receipt_id FROM obligations"
        ).fetchall() == [(obligation_id, "cancelled", None)]
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone() == (3,)
        assert conn.execute(
            "SELECT state FROM jobs WHERE kind = 'obligation_reminder'"
        ).fetchall() == [("cancelled",)]
