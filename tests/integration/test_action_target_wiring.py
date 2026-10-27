"""D6.6 wiring: the real proposers pass the connection their action acts on.

`ActionService.propose` takes `target_connection_id`; these tests drive the existing proposers
(reminder delivery, owner replies, the G1 and G2 fixture replays) and check the stored target,
so a paused or revoked connection really stops what they would have sent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from pa import app
from pa.channel import notifications
from pa.channel.inbound import LoopOutcome
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.core.models import ConnectionState
from pa.ops.g_fixture import CALENDAR_CONNECTION, OWNER_CONNECTION
from tests.integration.d6_support import CONTROL_CONN, ProcessDied, World, build_world, count, rows
from tests.integration.test_gate_replays import _forbid_real_model  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_owner_channel_loop import make_loop, msg


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def deliver(w: World) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")


def test_a_reminder_carries_the_control_channel_connection_and_its_generation(w: World) -> None:
    assert deliver(w) == ReminderReport(delivered=1)

    (action,) = rows(w.store, "SELECT * FROM actions")
    assert action["capability"] == "notify_owner" and action["state"] == "confirmed"
    assert (action["target_connection_id"], action["target_connection_generation"]) == (
        CONTROL_CONN,
        1,
    )


def test_pausing_the_control_connection_cancels_a_reminder_that_was_proposed_but_not_sent(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def process_dies_before_the_claim(*args: object, **kwargs: object) -> None:
        raise ProcessDied

    # The reminder is stored `ready`, and the worker dies before it is dispatched.
    monkeypatch.setattr(notifications.Outbox, "dispatch", process_dies_before_the_claim)
    with pytest.raises(ProcessDied):
        deliver(w)
    (action,) = rows(w.store, "SELECT state, target_connection_id FROM actions")
    assert (action["state"], action["target_connection_id"]) == ("ready", CONTROL_CONN)
    monkeypatch.undo()

    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.PAUSED, w.clock.now()
    )

    (cancelled,) = rows(w.store, "SELECT state, cancel_reason FROM actions")
    assert tuple(cancelled) == ("cancelled", "connection_unavailable")
    # The lease runs out and the next pass finds the control connection paused: no new action,
    # nothing sent, and the job does not loop.
    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(failed=1)
    assert w.channel.log == []
    assert count(w.store, "actions") == 1 and count(w.store, "dispatch_attempts") == 0


def test_an_owner_reply_carries_the_control_channel_connection(w: World) -> None:
    result = make_loop(w).process(msg("/status"))

    assert result.outcome is LoopOutcome.REPLIED
    (action,) = rows(w.store, "SELECT * FROM actions WHERE capability = 'notify_owner'")
    assert action["target_connection_id"] == CONTROL_CONN
    assert action["target_connection_generation"] == 1


def test_a_reply_is_not_proposed_or_sent_while_the_control_connection_is_paused(
    w: World,
) -> None:
    loop = make_loop(w)
    w.store.connections.set_connection_state(
        w.ctx, CONTROL_CONN, ConnectionState.PAUSED, w.clock.now()
    )

    result = loop.process(msg("/status"))

    assert result.outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert w.channel.log == [] and count(w.store, "actions") == 0


def test_g1_notices_carry_the_owner_control_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g1.db"
    assert app.main(["fixture", "g1", "--db", str(path)]) == 0
    capsys.readouterr()

    with closing(sqlite3.connect(path)) as conn:
        found = conn.execute(
            "SELECT DISTINCT target_connection_id FROM actions WHERE capability = 'notify_owner'"
        ).fetchall()
    assert found == [(str(OWNER_CONNECTION),)]


def test_g2_calendar_move_carries_the_calendar_connection_and_its_approval_request_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid_real_model(monkeypatch)
    path = tmp_path / "g2.db"
    assert app.main(["fixture", "g2", "--db", str(path)]) == 0
    capsys.readouterr()

    with closing(sqlite3.connect(path)) as conn:
        (move,) = conn.execute(
            "SELECT target_connection_id, target_connection_generation, state FROM actions"
            " WHERE capability = 'calendar_move_event'"
        ).fetchall()
        request = conn.execute(
            "SELECT DISTINCT target_connection_id FROM actions WHERE capability = 'notify_owner'"
            " AND payload_json IS NULL"
        ).fetchall()
        provider = conn.execute(
            "SELECT provider FROM connections WHERE connection_id = ?", (str(CALENDAR_CONNECTION),)
        ).fetchone()
    assert move == (str(CALENDAR_CONNECTION), 1, "confirmed")
    assert request == [(str(OWNER_CONNECTION),)]  # redacted once sent, still targeted
    assert provider == ("calendar_fixture",)
