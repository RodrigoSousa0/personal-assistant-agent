"""D7.6e: the whole `upkeep_pass`, and acceptance 10: erasing the source message takes the workflow,
its pending review and its signals with it, and the curator resurrects nothing."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.action_workflows.commands_service import WorkflowCommands
from pa.action_workflows.lifecycle import NullWorkflowIndex, StoreLifecycle
from pa.action_workflows.offers import UnbuiltOffers
from pa.action_workflows.runner import RunRecord, RunStatus
from pa.action_workflows.store import SqliteActionWorkflowStore, WorkflowSignal
from pa.action_workflows.traces import SqliteActionTraceStore
from pa.action_workflows.upkeep import upkeep_pass
from pa.core.action_workflows import (
    ActionWorkflowState,
    ActivationVia,
    SignalKind,
    SkipReason,
    TraceStatus,
)
from pa.core.clock import VirtualClock
from pa.db.store import open_store
from tests.action_upkeep_support import UpkeepWorld, make_deps
from tests.action_workflow_support import reads_workflow, trace_of
from tests.integration.skill_support import NOW, OWNER_A, World, fixture_ctx

S = ActionWorkflowState
pytestmark = pytest.mark.anyio


@pytest.fixture
def world(tmp_path: Path) -> Iterator[UpkeepWorld]:
    w = UpkeepWorld(tmp_path)
    yield w
    w.store.close()


async def test_the_pass_derives_reviews_and_curates_in_one_go_and_calls_no_model(
    world: UpkeepWorld,
) -> None:
    risky, idle = reads_workflow(), reads_workflow("aw_idle", "atr_idle", shape="i")
    world.active(risky)
    world.active(idle, "evt_i")
    world.workflows.touch_used(world.ctx, "aw_one", 1)
    world.run(risky, RunStatus.UNKNOWN_RECEIPT, turn="r1")
    world.clock.advance(timedelta(days=31))

    report = await upkeep_pass(world.deps())  # the deps hold no model: any model call would raise

    assert report.count >= 3 and report.model_calls == 0 and not report.unavailable
    assert world.state(risky) is S.OFF  # the receipt, at once
    assert world.state(idle) is S.STALE  # unused for 31 days
    again = await upkeep_pass(world.deps())
    assert again.count == 0  # nothing left to do; a second pass is quiet


async def test_a_fault_in_upkeep_never_reaches_the_supervisor(world: UpkeepWorld) -> None:
    deps = world.deps()

    async def broken(work: object) -> object:
        raise RuntimeError("the database went away")

    from dataclasses import replace

    report = await upkeep_pass(replace(deps, blocking=broken))
    assert report.count == 0 and report.model_calls == 0


async def test_prune_deletes_settled_old_traces_with_their_derivation_rows(
    world: UpkeepWorld,
) -> None:
    old_settled, old_pending, new_settled = (
        trace_of(f"atr_{n}", f"turn_{n}", event=f"evt_{n}") for n in ("a", "b", "c")
    )
    for trace in (old_settled, old_pending):
        assert world.traces.record(world.ctx, trace)
    assert world.traces.mark(world.ctx, "atr_a", TraceStatus.SKIPPED, SkipReason.DAILY_CAP)
    world.clock.advance(timedelta(days=31))
    fresh = new_settled.model_copy(update={"at": world.clock.now()})
    assert world.traces.record(world.ctx, fresh)
    assert world.traces.mark(world.ctx, "atr_c", TraceStatus.SKIPPED, SkipReason.DAILY_CAP)
    assert world.count("action_workflow_derivations") == 3

    await upkeep_pass(world.deps())

    assert world.traces.get(world.ctx, "atr_a") is None  # settled and old: gone
    assert world.traces.get(world.ctx, "atr_b") is not None  # pending: the draft pass's
    assert world.traces.get(world.ctx, "atr_c") is not None  # settled but recent
    left = {
        r["subject_id"] for r in world.rows("SELECT subject_id FROM action_workflow_derivations")
    }
    assert left == {"atr_b", "atr_c"}  # the derivation row of the pruned trace went with it


async def test_the_sweep_prunes_old_model_calls_and_the_old_runs_of_gone_workflows_only(
    world: UpkeepWorld,
) -> None:
    from pa.core.action_workflows import HistoryActor, ModelRole

    gone = reads_workflow("aw_g", "atr_g", shape="g")
    live = reads_workflow("aw_l", "atr_l", shape="l")
    world.active(gone, "evt_g")
    world.active(live, "evt_l")
    world.lifecycle.remove(world.ctx, gone.workflow_id, 1, HistoryActor.OWNER)
    old = world.clock.now()
    world.run(gone, RunStatus.COMPLETED, turn="old_gone", when=old)
    world.run(live, RunStatus.COMPLETED, turn="old_live", when=old)
    world.workflows.record_model_call(world.ctx, ModelRole.CHOOSER, "ok")
    world.clock.advance(timedelta(days=31))
    world.workflows.record_model_call(world.ctx, ModelRole.CHOOSER, "ok")
    world.run(gone, RunStatus.COMPLETED, turn="new_gone")  # recent: kept

    await upkeep_pass(world.deps())

    left = {r["turn_id"] for r in world.rows("SELECT turn_id FROM action_workflow_runs")}
    assert left == {"old_live", "new_gone"}
    assert world.count("action_workflow_model_calls") == 1  # the 31-day-old one is gone


@pytest.fixture
def erasable(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "awf.db") as store:
        built = World(store, VirtualClock(NOW))
        built.add_owner(OWNER_A)
        yield built


async def test_upkeep_after_erasure(erasable: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    event = erasable.event(OWNER_A, "awf_src").source_event_id
    workflows = SqliteActionWorkflowStore(erasable.store, erasable.clock)
    traces = SqliteActionTraceStore(erasable.store, erasable.clock)
    deps = make_deps(workflows, traces, ctx, erasable.clock)
    wf = reads_workflow()
    stored = workflows.create_draft(ctx, wf, wf.source_trace_id, [f"event:{event}"])
    workflows.set_state(ctx, wf.workflow_id, 1, S.CHECKED, stored.payload_hash)
    workflows.set_state(
        ctx, wf.workflow_id, 1, S.ACTIVE, stored.payload_hash, ActivationVia.AUTO_READS
    )
    assert workflows.record_run(
        ctx,
        RunRecord(
            run_id="run_1",
            workflow_id=wf.workflow_id,
            version=1,
            turn_id="turn_1",
            at=erasable.clock.now(),
            status=RunStatus.AMBIGUOUS,
        ),
    )
    await upkeep_pass(deps)
    assert len(workflows.reviews(ctx)) == 1  # a pending review
    commands = WorkflowCommands(
        workflows, StoreLifecycle(workflows, NullWorkflowIndex()), UnbuiltOffers()
    )

    def listing() -> str:
        return commands.render(ctx)

    assert "what-is-on" in listing()

    with erasable.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event,))

    assert "what-is-on" not in listing()  # the list no longer shows it
    assert workflows.list(ctx) == () and workflows.reviews(ctx, open_only=False) == ()
    assert workflows.signals(ctx, wf.workflow_id) == ()
    erasable.clock.advance(timedelta(days=200))  # the curator has nothing to move, and brings
    await upkeep_pass(deps)  # nothing back: no row, no signal, no review appears
    assert workflows.list(ctx) == () and workflows.reviews(ctx, open_only=False) == ()
    assert workflows.signals(ctx, wf.workflow_id) == ()
    # A stale signal written for the erased workflow after the fact is not re-derived either.
    assert (
        workflows.record_signal(
            ctx,
            WorkflowSignal(
                workflow_id=wf.workflow_id,
                version=1,
                kind=SignalKind.STEP_FAILED,
                at=erasable.clock.now(),
                turn_id="late",
            ),
        )
        is True
    )  # the table takes it (no foreign key), but no review opens from a workflow with no row
    await upkeep_pass(deps)
    assert workflows.reviews(ctx, open_only=False) == ()


def test_the_real_trace_store_lists_skipped_traces_by_reason_for_one_owner_bounded(
    world: UpkeepWorld,
) -> None:
    from tests.action_workflow_support import OTHER, ctx_of

    for n in range(5):
        assert world.traces.record(world.ctx, trace_of(f"atr_s{n}", f"turn_s{n}", event=f"e{n}"))
        reason = SkipReason.DUPLICATE_SHAPE if n < 4 else SkipReason.DAILY_CAP
        assert world.traces.mark(world.ctx, f"atr_s{n}", TraceStatus.SKIPPED, reason)
    pending = trace_of("atr_pending", "turn_pending", event="ep")
    assert world.traces.record(world.ctx, pending)  # not settled: never listed
    assert world.traces.record(ctx_of(OTHER), trace_of("atr_o", "turn_o", event="eo"))
    assert world.traces.mark(
        ctx_of(OTHER), "atr_o", TraceStatus.SKIPPED, SkipReason.DUPLICATE_SHAPE
    )

    found = world.traces.skipped(world.ctx, SkipReason.DUPLICATE_SHAPE)
    assert {t.trace_id for t in found} == {f"atr_s{n}" for n in range(4)}  # not the cap, not theirs
    assert len(world.traces.skipped(world.ctx, SkipReason.DUPLICATE_SHAPE, limit=2)) == 2
    assert len(world.traces.skipped(world.ctx, SkipReason.DUPLICATE_SHAPE, limit=10**6)) == 4


async def test_done_without_is_derived_in_production_through_the_real_store(
    world: UpkeepWorld,
) -> None:
    from pa.core.action_workflows import SignalKind

    wf = reads_workflow()
    world.active(wf)
    assert world.traces.record(world.ctx, trace_of("atr_dw", "turn_dw", event="edw"))
    assert world.traces.mark(
        world.ctx, "atr_dw", TraceStatus.SKIPPED, SkipReason.DUPLICATE_SHAPE, wf.shape_hash
    )
    await upkeep_pass(world.deps())
    kinds = [s.kind for s in world.workflows.signals(world.ctx, wf.workflow_id)]
    assert kinds == [SignalKind.DONE_WITHOUT]
