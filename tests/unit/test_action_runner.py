"""D7.6c acceptance 1, 4 (runner side) and 5: the code-owned runner stops at the first step that is
not ok, never skips a held change, never retries an unknown receipt. Fakes only."""

from __future__ import annotations

import pytest
from tests.action_run_support import (
    HELD,
    OK_WRITE,
    READ,
    FakeChooser,
    FakeInvoker,
    request,
)
from tests.action_workflow_support import changes_workflow, reads_workflow

from pa.action_workflows.runner import (
    Choice,
    HeldRef,
    Receipt,
    RunStatus,
    StepOutcome,
    StepRunner,
    ToolOutcome,
)
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionTrace,
    ActionWorkflow,
    ConstValue,
    EffectClass,
    InputRef,
    InputSlot,
    PickSpec,
    ReceiptOutcome,
    SlotType,
    StepTool,
    StopKind,
)
from pa.core.results import ErrorCategory

pytestmark = pytest.mark.anyio

WHEN = "2026-11-30T15:00:00+01:00"


def with_stop(workflow: ActionWorkflow) -> ActionWorkflow:
    steps = (
        *workflow.steps,
        ActionStep(
            index=len(workflow.steps),
            kind=ActionStepKind.STOP_BEFORE_EFFECT,
            stop=StopKind.BOOK,
        ),
    )
    return workflow.model_copy(update={"steps": steps})


async def test_run_reads() -> None:
    """A read then a pick then a read returns the recorded items for the recorded inputs."""
    wf = ActionWorkflow(
        workflow_id="aw_three",
        version=1,
        name="what-is-on",
        use_when="the owner asks what is on a day",
        inputs=(InputSlot(name="day", type=SlotType.DATE),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": InputRef(name="day")},
            ),
            ActionStep(index=1, kind=ActionStepKind.PICK, pick=PickSpec(from_step=0)),
            ActionStep(
                index=2,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": ConstValue(value="2026-12-01")},
            ),
        ),
        effect_class=EffectClass.READS,
        shape_hash=reads_workflow().shape_hash,
        source_trace_id="atr_three",
    )
    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ})
    from datetime import date

    result = await StepRunner().run(
        request(wf, invoker, FakeChooser(Choice.picked("E2")), {"day": date(2026, 11, 30)})
    )

    assert result.status is RunStatus.COMPLETED
    assert [s.outcome for s in result.steps] == [StepOutcome.OK] * 3
    assert result.steps[1].chosen_id == "E2"
    assert invoker.calls[0][1] == {"day": date(2026, 11, 30)}
    assert invoker.calls[1][1] == {"day": date(2026, 12, 1)}


async def test_a_change_binds_the_picked_id_and_a_typed_input() -> None:
    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ, StepTool.CALENDAR_MOVE: OK_WRITE})
    from pa.core.action_workflows import coerce_datetime

    when = coerce_datetime(WHEN)
    result = await StepRunner().run(
        request(changes_workflow(), invoker, FakeChooser(Choice.picked("E3")), {"when": when})
    )

    assert result.status is RunStatus.COMPLETED
    assert invoker.calls[-1] == (StepTool.CALENDAR_MOVE, {"event": "E3", "start": when})


async def test_run_changes_holds_stop_the_run_and_no_later_step_runs() -> None:
    """A held change ends the run `held` with the item; the stop step after it never runs."""
    from pa.core.action_workflows import coerce_datetime

    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ, StepTool.CALENDAR_MOVE: HELD})
    wf = with_stop(changes_workflow())

    result = await StepRunner().run(
        request(
            wf,
            invoker,
            FakeChooser(Choice.picked("E1")),
            {"when": coerce_datetime(WHEN)},
        )
    )

    assert result.status is RunStatus.HELD
    assert result.held == (HeldRef("act_1", "calendar", 2),)  # the step is filled in by the runner
    assert result.steps[-1].outcome is StepOutcome.HELD
    assert len(result.steps) == 3  # the stop step has no result: it never ran


async def test_unknown_receipt_stops_and_is_never_retried() -> None:
    from pa.core.action_workflows import coerce_datetime

    unknown = ToolOutcome(
        receipt=Receipt(ReceiptOutcome.UNKNOWN), category=ErrorCategory.UNKNOWN_AFTER_DISPATCH
    )
    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ, StepTool.CALENDAR_MOVE: unknown})

    result = await StepRunner().run(
        request(
            with_stop(changes_workflow()),
            invoker,
            FakeChooser(Choice.picked("E1")),
            {"when": coerce_datetime(WHEN)},
        )
    )

    assert result.status is RunStatus.UNKNOWN_RECEIPT
    assert result.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert invoker.tools.count(StepTool.CALENDAR_MOVE) == 1


async def test_a_receipt_of_unknown_without_a_category_also_stops() -> None:
    from pa.core.action_workflows import coerce_datetime

    invoker = FakeInvoker(
        {
            StepTool.CALENDAR_READ: READ,
            StepTool.CALENDAR_MOVE: ToolOutcome(receipt=Receipt(ReceiptOutcome.UNKNOWN)),
        }
    )
    result = await StepRunner().run(
        request(
            changes_workflow(),
            invoker,
            FakeChooser(Choice.picked("E1")),
            {"when": coerce_datetime(WHEN)},
        )
    )
    assert result.status is RunStatus.UNKNOWN_RECEIPT


async def test_known_not_sent_ends_the_run_failed() -> None:
    from pa.core.action_workflows import coerce_datetime

    refused = ToolOutcome(
        receipt=Receipt(ReceiptOutcome.KNOWN_NOT_SENT), category=ErrorCategory.KNOWN_NOT_SENT
    )
    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ, StepTool.CALENDAR_MOVE: refused})
    result = await StepRunner().run(
        request(
            changes_workflow(),
            invoker,
            FakeChooser(Choice.picked("E1")),
            {"when": coerce_datetime(WHEN)},
        )
    )
    assert result.status is RunStatus.FAILED
    assert result.category is ErrorCategory.KNOWN_NOT_SENT


async def test_a_failed_read_ends_the_run_with_its_category() -> None:
    invoker = FakeInvoker(
        {StepTool.CALENDAR_READ: ToolOutcome(category=ErrorCategory.SOURCE_UNAVAILABLE)}
    )
    result = await StepRunner().run(request(changes_workflow(), invoker, FakeChooser()))
    assert result.status is RunStatus.FAILED
    assert result.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert invoker.tools == [StepTool.CALENDAR_READ]  # the pick and the change never ran


async def test_a_stop_step_ends_the_run_before_the_effect() -> None:
    wf = with_stop(reads_workflow())
    from datetime import date

    result = await StepRunner().run(
        request(wf, FakeInvoker(), FakeChooser(), {"day": date(2026, 11, 30)})
    )
    assert result.status is RunStatus.STOPPED_BEFORE_EFFECT
    assert result.lines[-1] == "stopped_before_effect:book"


def unrecorded_move(start: str | None) -> ActionTrace:
    from tests.action_workflow_support import trace_of

    from pa.core.action_workflows import BindingClass, ResultKind, TracedArg, TracedCall

    read = TracedCall(
        index=0,
        tool="calendar_read",
        args=(TracedArg(name="day", binding_class=BindingClass.CONST, value="2026-11-30"),),
        result_kind=ResultKind.ITEMS,
        offered_ids=("E1", "E2", "E3"),
        chosen_id="E1",
    )
    move = TracedCall(
        index=1,
        tool="calendar_move",
        args=(
            TracedArg(name="event", binding_class=BindingClass.RESULT_ID),
            TracedArg(name="start", binding_class=BindingClass.INPUT_DATETIME, value=start),
        ),
        result_kind=ResultKind.RECEIPT,
        outcome="confirmed",
    )
    return trace_of().model_copy(update={"calls": (read, move)})


@pytest.mark.parametrize(
    ("start", "status"), [(WHEN, RunStatus.COMPLETED), (None, RunStatus.MISMATCH)]
)
async def test_replay_fails_closed_when_a_change_argument_was_not_recorded(
    start: str | None, status: RunStatus
) -> None:
    """Security fix: a non-ID argument with no recorded value never matches by an empty digest.
    The picked ID needs none (the pick covers it), so only the missing start refuses."""
    from pa.action_workflows.runner import RunMode
    from pa.core.action_workflows import coerce_datetime

    invoker = FakeInvoker({StepTool.CALENDAR_READ: READ})
    result = await StepRunner().run(
        request(
            changes_workflow(),
            invoker,
            FakeChooser(Choice.picked("E1")),
            {"when": coerce_datetime(WHEN)},
            mode=RunMode.DRY_RUN,
            recorded=unrecorded_move(start),
        )
    )

    assert result.status is status
    assert StepTool.CALENDAR_MOVE not in invoker.tools  # a dry run never dispatches
