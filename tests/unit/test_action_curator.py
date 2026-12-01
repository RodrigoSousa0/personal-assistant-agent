"""D7.6e acceptance 5, 6 and 11: the daily curator stales, archives and caps, and never deletes."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.action_upkeep_support import UpkeepWorld
from tests.action_workflow_support import reads_workflow

from pa.action_workflows.curator import CuratorPolicy, curate
from pa.core.action_workflows import ActionWorkflowState, HistoryActor

S = ActionWorkflowState
POLICY = CuratorPolicy()


@pytest.fixture
def world(tmp_path: Path) -> Iterator[UpkeepWorld]:
    w = UpkeepWorld(tmp_path)
    yield w
    w.store.close()


def days(w: UpkeepWorld, n: float) -> None:
    w.clock.advance(timedelta(days=n))


def test_curator_thresholds(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    days(world, 29)
    assert curate(world.deps()) == 0
    assert world.state(wf) is S.ACTIVE
    days(world, 2)  # 31 days unused
    assert curate(world.deps()) == 1
    assert world.state(wf) is S.STALE
    days(world, 60)  # 91 days unused
    curate(world.deps())
    assert world.state(wf) is S.ARCHIVED
    assert world.count("action_workflows") == 1  # never deleted
    actors = {h.actor for h in world.workflows.history(world.ctx, wf.workflow_id)}
    assert HistoryActor.CURATOR in actors


def test_curator_one_long_idle_workflow_goes_stale_then_archived_in_one_sweep(
    world: UpkeepWorld,
) -> None:
    wf = reads_workflow()
    world.active(wf)
    days(world, 91)
    curate(world.deps())
    assert world.state(wf) is S.ARCHIVED


def test_curator_use_resets_the_clock(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    days(world, 25)
    world.workflows.touch_used(world.ctx, wf.workflow_id, 1)
    days(world, 25)  # 50 days since activation, 25 since use
    curate(world.deps())
    assert world.state(wf) is S.ACTIVE


def test_curator_a_pinned_workflow_is_untouched(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.workflows.set_pinned(world.ctx, wf.workflow_id, True)
    days(world, 400)
    assert curate(world.deps()) == 0
    assert world.state(wf) is S.ACTIVE


def test_curator_off_workflow_archives_at_90_days_and_a_young_one_does_not(
    world: UpkeepWorld,
) -> None:
    off = reads_workflow("aw_off", "atr_off", shape="o")
    world.active(off)
    world.lifecycle.deactivate(world.ctx, off.workflow_id, 1, HistoryActor.OWNER)
    days(world, 89)
    curate(world.deps())
    assert world.state(off) is S.OFF
    days(world, 2)
    curate(world.deps())
    assert world.state(off) is S.ARCHIVED


def test_curator_the_41st_active_archives_the_least_recently_used_unpinned(
    world: UpkeepWorld,
) -> None:
    flows = world.many(41)
    for i, wf in enumerate(flows):
        world.active(wf, event=f"evt_{i}")
        days(world, 0.01)
    world.workflows.touch_used(world.ctx, flows[0].workflow_id, 1)  # no longer the oldest
    world.workflows.set_pinned(world.ctx, flows[1].workflow_id, True)  # the next oldest is pinned
    assert curate(world.deps()) == 1
    assert world.state(flows[2]) is S.ARCHIVED  # the oldest unpinned unused one
    assert sum(world.state(f) is S.ACTIVE for f in flows) == 40
    assert world.state(flows[0]) is S.ACTIVE and world.state(flows[1]) is S.ACTIVE
    assert world.count("action_workflows") == 41


def test_curator_with_40_pinned_nothing_is_archived_for_the_cap(world: UpkeepWorld) -> None:
    flows = world.many(41)
    for i, wf in enumerate(flows[:40]):
        world.active(wf, event=f"evt_{i}")
        world.workflows.set_pinned(world.ctx, wf.workflow_id, True)
    world.active(flows[40], event="evt_40")
    world.workflows.set_pinned(world.ctx, flows[40].workflow_id, True)
    assert curate(world.deps()) == 0
    assert sum(world.state(f) is S.ACTIVE for f in flows) == 41


def test_curator_a_second_sweep_inside_24_hours_does_nothing(world: UpkeepWorld) -> None:
    first, second = reads_workflow("aw_f", "atr_f", shape="f"), reads_workflow("aw_g", "atr_g", "g")
    world.active(first, event="evt_f")
    days(world, 0.5)
    world.active(second, event="evt_g")
    days(world, 29.7)  # first: 30.2 days unused, second: 29.7
    assert curate(world.deps()) == 1
    assert world.state(first) is S.STALE
    days(world, 0.4)  # second is now 30.1 days unused, but the sweep was 0.4 days ago
    # `world.deps()` builds a fresh object each time: nothing but the database remembers the sweep,
    # so this is also what a restarted process sees.
    assert curate(world.deps()) == 0
    assert world.state(second) is S.ACTIVE
    days(world, 0.7)
    assert curate(world.deps()) == 1
    assert world.state(second) is S.STALE


@pytest.mark.parametrize(
    ("minutes_before", "moved", "state"),
    [(1, 0, S.ACTIVE), (0, 1, S.STALE)],
)
def test_curator_dst(world: UpkeepWorld, minutes_before: int, moved: int, state: S) -> None:
    """Used at 25 Oct 2026 02:30 Brussels the second time (01:30 UTC, after the clocks go back):
    stale exactly 30 days later in UTC, not an hour off. One minute short, it is not."""
    used = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    world.clock.set_wall(used)
    wf = reads_workflow()
    world.active(wf)
    world.clock.set_wall(used + timedelta(days=30) - timedelta(minutes=minutes_before))
    assert curate(world.deps()) == moved
    assert world.state(wf) is state


def test_curator_a_sweep_that_moved_nothing_is_still_not_repeated_inside_24_hours(
    world: UpkeepWorld,
) -> None:
    """No history row marks a sweep that moved nothing, so the sweep itself is remembered."""
    wf = reads_workflow()
    world.active(wf)
    days(world, 29.9)
    assert curate(world.deps()) == 0  # nothing to move; no row written
    assert world.count("action_workflow_history") == 3  # create, check, activate: no sweep row
    days(world, 0.2)  # now 30.1 days unused, but the sweep was 0.2 days ago
    assert curate(world.deps()) == 0
    assert world.state(wf) is S.ACTIVE
    days(world, 1)
    assert curate(world.deps()) == 1
    assert world.state(wf) is S.STALE


def test_curator_prune_waits_for_the_same_daily_sweep(world: UpkeepWorld) -> None:
    from tests.action_workflow_support import trace_of

    from pa.core.action_workflows import SkipReason, TraceStatus

    def settled(trace_id: str) -> None:
        assert world.traces.record(world.ctx, trace_of(trace_id, f"t_{trace_id}", event=trace_id))
        assert world.traces.mark(world.ctx, trace_id, TraceStatus.SKIPPED, SkipReason.DAILY_CAP)

    settled("atr_p")
    days(world, 31)
    assert curate(world.deps()) == 1  # the sweep prunes the settled trace past its 30 days
    assert world.traces.get(world.ctx, "atr_p") is None
    settled("atr_q")  # also old: its `at` is the fixture's, 31 days back
    assert curate(world.deps()) == 0  # inside the same day: no sweep, so no prune
    assert world.traces.get(world.ctx, "atr_q") is not None
    days(world, 1.1)
    assert curate(world.deps()) == 1
    assert world.traces.get(world.ctx, "atr_q") is None


def test_curator_an_unanswered_checked_workflow_is_retired_after_30_days(
    world: UpkeepWorld,
) -> None:
    wf = reads_workflow()
    world.draft(wf)
    world.workflows.set_state(world.ctx, wf.workflow_id, 1, S.CHECKED, world.hash_of(wf))
    days(world, 29)
    assert curate(world.deps()) == 0
    days(world, 2)
    assert curate(world.deps()) == 1
    # `archived` is not a legal move from `checked`; the legal one that keeps the row is removed.
    assert world.state(wf) is S.REMOVED
    assert world.count("action_workflows") == 1
    rows = world.workflows.history(world.ctx, wf.workflow_id)
    assert rows[-1].reason_code == "unanswered" and rows[-1].actor is HistoryActor.CURATOR


def test_curator_a_draft_nobody_checked_is_rejected_after_7_days(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.draft(wf)
    days(world, 6)
    assert curate(world.deps()) == 0
    days(world, 2)
    assert curate(world.deps()) == 1
    assert world.state(wf) is S.REJECTED
    assert world.workflows.history(world.ctx, wf.workflow_id)[-1].reason_code == "unchecked"


def test_curator_never_deletes_whatever_the_age(world: UpkeepWorld) -> None:
    flows = world.many(5)
    for i, wf in enumerate(flows):
        world.active(wf, event=f"evt_{i}")
    days(world, 1000)
    curate(world.deps())
    days(world, 1000)
    curate(world.deps())
    assert world.count("action_workflows") == 5
    assert all(world.state(f) is S.ARCHIVED for f in flows)
    assert POLICY.max_active == 40
