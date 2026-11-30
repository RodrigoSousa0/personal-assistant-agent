"""D7.6e acceptance 1 and 2: signals are derived by code from rows that exist, once each, and merge
into one open review per workflow."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.action_upkeep_support import UpkeepWorld
from tests.action_workflow_support import OTHER, ctx_of, reads_workflow, trace_of

from pa.action_workflows.review import review_pass
from pa.action_workflows.runner import RunStatus
from pa.action_workflows.signals import UNDO_REASON, derive_signals
from pa.core.action_workflows import (
    ActionTrace,
    HistoryActor,
    SignalKind,
    SkipReason,
    TraceStatus,
)

K = SignalKind


@pytest.fixture
def world(tmp_path: Path) -> Iterator[UpkeepWorld]:
    w = UpkeepWorld(tmp_path)
    yield w
    w.store.close()


def kinds(w: UpkeepWorld, wf_id: str = "aw_one") -> list[str]:
    return sorted(s.kind.value for s in w.workflows.signals(w.ctx, wf_id))


def test_signals_idempotent(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.run(wf, RunStatus.COMPLETED, turn="t1", calls=2)
    world.run(wf, RunStatus.FAILED, turn="t2", calls=2)
    world.run(wf, RunStatus.AMBIGUOUS, turn="t3", calls=2)
    world.run(wf, RunStatus.UNKNOWN_RECEIPT, turn="t4", calls=2)
    world.run(wf, RunStatus.COMPLETED, turn="t5", calls=5)  # 3 more than the first run: cost_up
    world.run(wf, RunStatus.COMPLETED, turn="t6", calls=4)  # only 2 more: not cost_up
    world.run(wf, RunStatus.MISMATCH, turn="t7", calls=9)  # a dry-run differing is not a signal

    assert derive_signals(world.deps()) == 4
    expected = ["cost_up", "pick_ambiguous", "step_failed", "unknown_receipt"]
    assert kinds(world) == expected
    for _ in range(3):  # however often the pass runs
        assert derive_signals(world.deps()) == 0
    assert kinds(world) == expected
    assert all(s.turn_id for s in world.workflows.signals(world.ctx, "aw_one"))


def test_an_undo_in_the_history_is_one_owner_undid_signal(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.history_row(wf, "remove", "owner", UNDO_REASON)
    world.history_row(wf, "pin", "owner", "pinned")  # other history rows are not undos
    assert derive_signals(world.deps()) == 1
    assert derive_signals(world.deps()) == 0
    assert kinds(world) == ["owner_undid"]


def test_an_undo_the_desk_already_signalled_is_not_counted_twice(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.history_row(wf, "remove", "owner", UNDO_REASON)
    world.signal(wf, K.OWNER_UNDID, turn="")  # D7.6c writes its own with no turn
    assert derive_signals(world.deps()) == 0
    assert kinds(world) == ["owner_undid"]


def skipped_duplicate(world: UpkeepWorld, trace_id: str, turn: str, shape: str) -> ActionTrace:
    trace = trace_of(trace_id, turn, event=f"evt_{trace_id}")
    assert world.traces.record(world.ctx, trace)
    assert world.traces.mark(
        world.ctx, trace_id, TraceStatus.SKIPPED, SkipReason.DUPLICATE_SHAPE, shape
    )
    return trace


def test_done_without_is_a_duplicate_shape_turn_that_ran_no_workflow(
    world: UpkeepWorld,
) -> None:
    wf = reads_workflow()
    world.active(wf)
    skipped_duplicate(world, "atr_d1", "turn_d1", wf.shape_hash)
    skipped_duplicate(world, "atr_d2", "turn_d2", wf.shape_hash)
    skipped_duplicate(world, "atr_d3", "turn_d3", "sha256:" + "9" * 64)  # another shape
    world.run(wf, RunStatus.COMPLETED, turn="turn_d2")  # this turn did run the workflow

    assert derive_signals(world.deps()) == 1
    (signal,) = world.workflows.signals(world.ctx, wf.workflow_id)
    assert signal.kind is K.DONE_WITHOUT and signal.turn_id == "atr_d1"
    assert derive_signals(world.deps()) == 0


def test_done_without_ignores_a_workflow_that_is_not_active(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.draft(wf)  # a draft is not "done without": the shape was skipped as taken by a draft
    skipped_duplicate(world, "atr_d1", "turn_d1", wf.shape_hash)
    assert derive_signals(world.deps()) == 0


def test_one_review(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.signal(wf, K.PICK_AMBIGUOUS, "t1")
    world.signal(wf, K.COST_UP, "t2")
    assert review_pass(world.deps()) == 1  # opened
    world.signal(wf, K.PICK_AMBIGUOUS, "t3")
    review_pass(world.deps())
    review_pass(world.deps())
    (review,) = world.workflows.reviews(world.ctx)
    assert review.signal_count == 3  # merged into the one open review, never a second
    assert len(world.workflows.reviews(world.ctx, open_only=False)) == 1


def test_a_signal_on_a_removed_workflow_opens_no_review(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.lifecycle.remove(world.ctx, wf.workflow_id, 1, HistoryActor.OWNER)
    world.history_row(wf, "remove", "owner", UNDO_REASON)
    world.run(wf, RunStatus.FAILED, turn="t1")
    derive_signals(world.deps())
    review_pass(world.deps())
    assert world.workflows.reviews(world.ctx, open_only=False) == ()


def test_signals_are_per_owner(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.run(wf, RunStatus.FAILED, turn="t1")
    assert world.workflows.signals(ctx_of(OTHER), wf.workflow_id) == ()
    assert derive_signals(world.deps()) == 1
    assert world.workflows.signals(ctx_of(OTHER), wf.workflow_id) == ()
