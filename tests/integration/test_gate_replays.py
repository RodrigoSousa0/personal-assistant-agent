"""Gate G1 and G2 fresh-state replays (plan 13.3) and receipt-driven closure (D6.4)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic_ai import models

from pa import app


def _report(capsys: pytest.CaptureFixture[str], tag: str) -> dict[str, object]:
    return json.loads(capsys.readouterr().out.split(f"{tag}_DEMO ")[-1])


def _forbid_real_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("gate replays must never construct a real model")

    monkeypatch.setattr(app, "build_agent_model", forbidden)


def test_g1_replays_the_shared_loop_from_source_to_owner_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g1.db"
    assert app.main(["fixture", "g1", "--db", str(path)]) == 0
    report = _report(capsys, "G1")
    assert report["fixture_only"] is True and report["gate"] == "G1"
    assert report["obligations_after_duplicate"] == 1
    assert report["duplicate_added_events"] == 0 and report["duplicate_added_runs"] == 0
    assert report["next_step_status"] in {"needs_context", "proposed"}
    assert report["specialist_separate"] is True
    assert report["notice_outcome"] == "confirmed" and report["notice_receipts"] == 1
    assert report["echo_suppressed"] is True
    assert report["reminders_delivered"] == 1 and report["reminders_delivered_on_repeat"] == 0
    assert report["cancellation_retires_obligation"] is True
    assert report["no_open_reminder_after_cancellation"] is True
    assert report["sent_after_cancellation"] == 0
    assert report["correction_is_current_answer"] is True
    assert report["correction_advances_epoch"] is True
    assert models.ALLOW_MODEL_REQUESTS is False
    with closing(sqlite3.connect(path)) as conn:
        # Two owner messages left through the gateway: the next-step notice and the reminder.
        assert (
            conn.execute(
                "SELECT count(*) FROM actions WHERE capability='notify_owner' AND state='confirmed'"
            ).fetchone()[0]
            == 2
        )
        assert conn.execute("SELECT count(*) FROM sent_messages").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM dispatch_attempts").fetchone()[0] == 2
        assert (
            conn.execute(
                "SELECT count(*) FROM actions WHERE capability<>'notify_owner'"
            ).fetchone()[0]
            == 0
        )


def test_g2_replays_schedule_change_and_deadline_through_the_same_services(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g2.db"
    assert app.main(["fixture", "g2", "--db", str(path)]) == 0
    report = _report(capsys, "G2")
    assert report["deadline_status"] == "needs_context"
    assert report["schedule_status"] == "proposed" and report["repair_state"] == "proposed"
    assert report["move_state_before_approval"] == "awaiting_approval"
    assert report["dispatch_before_approval_refused"] is True
    assert report["approval_executed"] is True and report["replayed_approval_refused"] is True
    assert report["echo_suppressed"] is True
    assert report["move_outcome"] == "confirmed" and report["move_dispatches"] == 1
    assert report["readback_matches"] is True
    assert report["move_receipt_phases"] == ["domain_completed"]
    assert report["meeting_state"] == "closed" and report["meeting_receipt"] is True
    assert report["deadline_notice"] == "confirmed"
    assert report["deadline_state"] == "active"
    assert report["deadline_refuses_foreign_receipt"] is True
    trace = report["specialist_trace"]
    assert isinstance(trace, dict) and trace["mcp_calls"]
    with closing(sqlite3.connect(path)) as conn:
        # One decision, consumed once; the meeting closed on the move's own receipt.
        assert conn.execute("SELECT count(*) FROM approval_decisions").fetchone()[0] == 1
        closed = conn.execute(
            "SELECT o.receipt_id, r.phase FROM obligations o JOIN action_receipts r"
            " ON r.receipt_id = o.receipt_id WHERE o.state = 'closed'"
        ).fetchall()
        assert [row[1] for row in closed] == ["domain_completed"]
        assert (
            conn.execute(
                "SELECT count(*) FROM obligation_events WHERE reason = 'receipt_verified'"
            ).fetchone()[0]
            == 1
        )
        assert conn.execute("SELECT count(*) FROM owner_command_receipts").fetchone()[0] == 1


@pytest.mark.parametrize("gate", ["g1", "g2"])
def test_gate_replays_refuse_an_existing_database(tmp_path: Path, gate: str) -> None:
    path = tmp_path / "existing.db"
    marker = b"existing fixture state must remain intact"
    path.write_bytes(marker)
    assert app.main(["fixture", gate, "--db", str(path)]) == 1
    assert path.read_bytes() == marker


def test_g2_never_leaves_the_clear_approval_nonce_in_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review of PR #1, 26 Oct: the approval-request notice stored "/approve <id> <hash> <nonce>"
    # in actions.payload_json. Only the nonce's hash may stay once the notice has settled.
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g2.db"
    assert app.main(["fixture", "g2", "--db", str(path)]) == 0
    capsys.readouterr()
    with closing(sqlite3.connect(path)) as conn:
        hashes = {
            r[0]
            for r in conn.execute("SELECT nonce_hash FROM actions WHERE nonce_hash IS NOT NULL")
        }
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        text = "\n".join(
            str(value)
            for table in tables
            for row in conn.execute(f'SELECT * FROM "{table}"')  # noqa: S608 - names from sqlite_master
            for value in row
            if isinstance(value, str)
        )
    assert hashes and "/approve " not in text
    tokens = set(re.findall(r"[A-Za-z0-9_-]{8,128}", text))
    assert not {"sha256:" + hashlib.sha256(t.encode()).hexdigest() for t in tokens} & hashes
