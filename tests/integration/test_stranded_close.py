"""A task left open by a crash between `confirmed` and the close (review finding 7).

The Outbox commits `confirmed` with its `domain_completed` receipt, then a separate step closes the
obligation. If the process stops (or the close hits a busy database) in between, nothing used to
retry the close: the task stayed active and kept reminding. `dispatch_approved` now closes it.
Synthetic data only.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from pa.actions.outbox import DispatchOutcome
from pa.core.models import CapabilityId
from pa.ops.prepare import dispatch_approved
from tests.integration.d6_support import World, approved_move, build_world


def _confirmed_with_open_task(tmp_path: Path) -> tuple[World, str]:
    """A move confirmed with its receipt by the Outbox alone: no close ran."""
    w = build_world(tmp_path)
    action_id = approved_move(w)
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    with w.store.writer.transaction() as conn:  # a meeting closes on the calendar read-back
        conn.execute("UPDATE obligations SET closure = 'calendar_readback'")
    return w, str(action_id)


def _task(w: World) -> sqlite3.Row:
    with w.store.db.reader() as conn:
        return conn.execute("SELECT state, receipt_id FROM obligations").fetchone()


def test_a_confirmed_action_whose_close_never_ran_closes_its_task_on_the_next_pass(
    tmp_path: Path,
) -> None:
    w, action_id = _confirmed_with_open_task(tmp_path)
    assert _task(w)["state"] == "active"
    adapters = {CapabilityId.CALENDAR_MOVE_EVENT: w.calendar}

    report = dispatch_approved(w.ctx, w.store, adapters, w.clock, set())

    with w.store.db.reader() as conn:
        (receipt_id,) = conn.execute(
            "SELECT receipt_id FROM action_receipts WHERE action_id = ?"
            " AND phase = 'domain_completed'",
            (action_id,),
        ).fetchone()
    task = _task(w)
    assert (task["state"], task["receipt_id"]) == ("closed", receipt_id)
    assert report.closed == 1


def test_an_already_closed_task_is_untouched_by_the_stranded_pass(tmp_path: Path) -> None:
    w, _action_id = _confirmed_with_open_task(tmp_path)
    adapters = {CapabilityId.CALENDAR_MOVE_EVENT: w.calendar}
    dispatch_approved(w.ctx, w.store, adapters, w.clock, set())
    before = tuple(_task(w))

    report = dispatch_approved(w.ctx, w.store, adapters, w.clock, set())

    assert tuple(_task(w)) == before
    assert report.closed == 0
