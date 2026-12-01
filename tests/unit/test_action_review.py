"""D7.6e acceptance 3 and 4: a review only ever narrows, except that it may store a fix draft."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from tests.action_upkeep_support import UpkeepWorld
from tests.action_workflow_support import NOW, changes_workflow, reads_workflow

from pa.action_workflows import hooks
from pa.action_workflows.review import REVIEW_QUIET_DAYS, asks_often, review_pass
from pa.action_workflows.runner import RunStatus
from pa.action_workflows.signals import derive_signals
from pa.core.action_workflows import (
    ActionTrace,
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    BindingClass,
    ResultKind,
    SignalKind,
    SkipReason,
    TracedArg,
    TracedCall,
    TraceStatus,
    shape_hash,
    shape_of_calls,
)
from pa.core.models import OwnerInterface
from pa.core.results import PaError

S = ActionWorkflowState
K = SignalKind


@pytest.fixture
def world(tmp_path: Path) -> Iterator[UpkeepWorld]:
    w = UpkeepWorld(tmp_path)
    yield w
    w.store.close()


def settle(w: UpkeepWorld) -> None:
    derive_signals(w.deps())
    review_pass(w.deps())


def test_review_narrows(world: UpkeepWorld) -> None:
    receipt, failed_once, failed_twice, failed_apart = (
        reads_workflow(f"aw_{n}", f"atr_{n}", shape=f"s{n}") for n in "abcd"
    )
    for wf in (receipt, failed_once, failed_twice, failed_apart):
        world.active(wf, event=f"evt_{wf.workflow_id}")
    rows_before = world.count("action_workflows")

    world.run(receipt, RunStatus.UNKNOWN_RECEIPT, turn="r1")
    world.run(failed_once, RunStatus.FAILED, turn="f1")
    world.run(failed_twice, RunStatus.FAILED, turn="g1")
    world.run(failed_twice, RunStatus.FAILED, turn="g2", when=NOW + timedelta(days=6))
    world.run(failed_apart, RunStatus.FAILED, turn="h1")
    world.run(failed_apart, RunStatus.FAILED, turn="h2", when=NOW + timedelta(days=8))
    world.clock.advance(timedelta(days=9))
    settle(world)

    assert world.state(receipt) is S.OFF  # one unknown receipt, at once
    assert world.state(failed_once) is S.ACTIVE
    assert world.state(failed_twice) is S.OFF  # two failures inside 7 days
    assert world.state(failed_apart) is S.ACTIVE  # 8 days apart
    assert world.count("action_workflows") == rows_before  # narrowed, never deleted
    ops = [h.op.value for h in world.workflows.history(world.ctx, receipt.workflow_id)]
    assert ops[-1] == "deactivate"


def test_a_workflow_that_wrote_stops_after_an_unknown_receipt(world: UpkeepWorld) -> None:
    wf = changes_workflow()
    world.active(wf)
    world.run(wf, RunStatus.UNKNOWN_RECEIPT, turn="r1")
    settle(world)
    assert world.state(wf) is S.OFF
    assert world.workflows.list_active(world.ctx) == ()


def test_pick_ambiguous_three_times_asks_often_and_stays_active(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    for turn in ("p1", "p2"):
        world.run(wf, RunStatus.AMBIGUOUS, turn=turn)
    settle(world)
    assert not asks_often(world.workflows.signals(world.ctx, wf.workflow_id), 1)
    world.run(wf, RunStatus.AMBIGUOUS, turn="p3")
    settle(world)
    assert world.state(wf) is S.ACTIVE
    assert asks_often(world.workflows.signals(world.ctx, wf.workflow_id), 1)


def test_an_undone_workflow_closes_its_review(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.run(wf, RunStatus.AMBIGUOUS, turn="p1")
    settle(world)
    assert len(world.workflows.reviews(world.ctx)) == 1
    world.signal(wf, K.OWNER_UNDID, turn="")
    review_pass(world.deps())
    assert world.workflows.reviews(world.ctx) == ()
    assert len(world.workflows.reviews(world.ctx, open_only=False)) == 1


def test_a_review_closes_when_its_signals_stop_for_14_days(world: UpkeepWorld) -> None:
    wf = reads_workflow()
    world.active(wf)
    world.run(wf, RunStatus.AMBIGUOUS, turn="p1")
    settle(world)
    world.clock.advance(timedelta(days=REVIEW_QUIET_DAYS - 1))
    review_pass(world.deps())
    assert len(world.workflows.reviews(world.ctx)) == 1
    world.clock.advance(timedelta(days=2))
    review_pass(world.deps())
    assert world.workflows.reviews(world.ctx) == ()


# --- the fix version -------------------------------------------------------------------------


def trace_with(trace_id: str, turn: str, cls: BindingClass, value: str | None) -> ActionTrace:
    return ActionTrace(
        trace_id=trace_id,
        turn_id=turn,
        message_event=f"evt_{trace_id}",
        interface=OwnerInterface.TELEGRAM,
        resource_id="chat_1",
        at=NOW,
        answered=True,
        calls=(
            TracedCall(
                index=0,
                tool="calendar_read",
                args=(TracedArg(name="day", binding_class=cls, value=value),),
                result_kind=ResultKind.ITEMS,
            ),
        ),
    )


def fix_of(wf: ActionWorkflow) -> ActionWorkflow:
    """What the distiller would draft from the newer trace: the same steps under a new shape and
    a new ID (the review makes it the next version of `wf`)."""
    shape = shape_hash(
        shape_of_calls([TracedCall(index=0, tool="calendar_read", result_kind=ResultKind.ITEMS)])
    )
    return wf.model_copy(
        update={"shape_hash": shape, "workflow_id": "aw_fresh", "source_trace_id": "atr_f"}
    )


def keep_values(world: UpkeepWorld, trace: ActionTrace, wf: ActionWorkflow) -> None:
    """Put the argument values back into the settled row. `mark` wipes them for good (data
    minimisation), so a settled trace has no constants in production and the fix path below is
    not live; these tests exercise it as coded, for the day a settled trace keeps them."""
    settled = trace.model_copy(
        update={
            "status": TraceStatus.SKIPPED,
            "skip_reason": SkipReason.DUPLICATE_SHAPE,
            "shape_hash": wf.shape_hash,
        }
    )
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE action_traces SET trace_json = ? WHERE owner_id = ? AND trace_id = ?",
            (settled.model_dump_json(), world.ctx.owner_id, trace.trace_id),
        )


def done_without(
    world: UpkeepWorld, wf: ActionWorkflow, cls: BindingClass, *values: str | None
) -> None:
    for n, value in enumerate(values):
        trace = trace_with(f"atr_x{n}", f"turn_x{n}", cls, value)
        assert world.traces.record(world.ctx, trace)
        assert world.traces.mark(
            world.ctx,
            trace.trace_id,
            TraceStatus.SKIPPED,
            SkipReason.DUPLICATE_SHAPE,
            wf.shape_hash,
        )
        keep_values(world, trace, wf)
    settle(world)


def test_fix_version_path(world: UpkeepWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    wf = reads_workflow()
    world.active(wf)
    asked: list[str] = []

    def redistil(ctx: object, trace_id: str, traces: object) -> ActionWorkflow:
        asked.append(trace_id)
        return fix_of(wf)

    monkeypatch.setattr(hooks, "redistil", redistil)
    done_without(world, wf, BindingClass.CONST, "2026-12-24", "2026-12-25")

    assert asked == ["atr_x1"]  # the newest such trace
    fix = world.workflows.get(world.ctx, wf.workflow_id, 2)
    assert fix is not None and fix.state is S.DRAFT and fix.workflow.parent_version == 1
    assert world.state(wf) is S.ACTIVE  # N stays as it was until N+1 is active
    settle(world)  # a second pass does not make a third version
    assert world.workflows.get(world.ctx, wf.workflow_id, 3) is None

    # D7.6c's check then switches a reads fix on, and only then does version 1 step aside.
    world.workflows.set_state(world.ctx, wf.workflow_id, 2, S.CHECKED, fix.payload_hash)
    world.workflows.set_state(
        world.ctx, wf.workflow_id, 2, S.ACTIVE, fix.payload_hash, ActivationVia.AUTO_READS
    )
    assert world.state(wf, 1) is S.SUPERSEDED


def test_a_changes_fix_is_never_active_without_a_spent_code(
    world: UpkeepWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    wf = changes_workflow()
    world.active(wf)
    monkeypatch.setattr(hooks, "redistil", lambda ctx, trace_id, traces: fix_of(wf))
    done_without(world, wf, BindingClass.CONST, "2026-12-24", "2026-12-25")
    fix = world.workflows.get(world.ctx, wf.workflow_id, 2)
    assert fix is not None and fix.state is S.DRAFT
    assert world.state(wf) is S.ACTIVE
    ops = [h.op.value for h in world.workflows.history(world.ctx, wf.workflow_id)]
    assert ops.count("activate") == 1  # only the switch-on the test made; the review made none
    for via in (ActivationVia.AUTO_READS, ActivationVia.OWNER_COMMAND):
        with pytest.raises(PaError):  # a draft, and a changes workflow: no way short of the code
            world.workflows.set_state(world.ctx, wf.workflow_id, 2, S.ACTIVE, fix.payload_hash, via)


def test_redistil_returning_none_keeps_the_review_open_and_makes_no_version(
    world: UpkeepWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    wf = reads_workflow()
    world.active(wf)
    monkeypatch.setattr(hooks, "redistil", lambda ctx, trace_id, traces: None)
    done_without(world, wf, BindingClass.CONST, "2026-12-24", "2026-12-25")
    assert world.workflows.get(world.ctx, wf.workflow_id, 2) is None
    assert len(world.workflows.reviews(world.ctx)) == 1


def test_no_fix_when_the_later_traces_use_the_workflows_own_constants(
    world: UpkeepWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The traces bind `day` from the owner's words, as the workflow does (it holds no constant):
    nothing differs in constants, so the distiller is not asked."""
    wf = reads_workflow()
    world.active(wf)
    asked: list[str] = []

    def redistil(ctx: object, trace_id: str, traces: object) -> None:
        asked.append(trace_id)

    monkeypatch.setattr(hooks, "redistil", redistil)
    done_without(world, wf, BindingClass.INPUT_DATE, None, None)
    assert asked == []
