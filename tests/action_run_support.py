"""Fakes for the AD-35 run, pick and check tests (D7.6c). Synthetic data only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from pa.action_workflows.runner import (
    Choice,
    ChoiceContext,
    HeldRef,
    OfferedItem,
    Receipt,
    RunMode,
    RunRequest,
    ToolOutcome,
)
from pa.core.action_workflows import (
    ActionWorkflow,
    ActionWorkflowState,
    DateTimeValue,
    InputValue,
    ReceiptOutcome,
    ResultField,
    StepTool,
    StoredActionWorkflow,
    UseTarget,
    payload_hash_of,
)
from pa.core.models import TrustedContext
from tests.action_workflow_support import NOW, ctx_of

START = DateTimeValue(utc=datetime(2026, 11, 30, 10, 0, tzinfo=UTC))
END = DateTimeValue(utc=datetime(2026, 11, 30, 11, 0, tzinfo=UTC))
ITEMS = tuple(
    OfferedItem(
        f"E{n}",
        f"2026-11-30 {9 + n}:00 meeting {n}",
        {ResultField.EVENT_START: START, ResultField.EVENT_END: END},
    )
    for n in (1, 2, 3)
)


def stored(
    workflow: ActionWorkflow, state: ActionWorkflowState = ActionWorkflowState.ACTIVE
) -> StoredActionWorkflow:
    return StoredActionWorkflow(
        workflow=workflow,
        state=state,
        payload_hash=payload_hash_of(workflow),
        created_at=NOW,
    )


class FakeInvoker:
    """Returns the outcome registered for a tool, or an empty success; records every call."""

    def __init__(self, outcomes: Mapping[StepTool | UseTarget, ToolOutcome] | None = None) -> None:
        self.outcomes = dict(outcomes or {})
        self.calls: list[tuple[StepTool | UseTarget, dict[str, InputValue]]] = []

    async def invoke(
        self, tool: StepTool | UseTarget, args: Mapping[str, InputValue]
    ) -> ToolOutcome:
        self.calls.append((tool, dict(args)))
        return self.outcomes.get(tool, ToolOutcome())

    @property
    def tools(self) -> list[StepTool | UseTarget]:
        return [tool for tool, _ in self.calls]


class FakeChooser:
    """Answers each pick with the next scripted choice; counts calls like the real one."""

    def __init__(self, *choices: Choice) -> None:
        self._choices = list(choices)
        self.calls = 0
        self.seen: list[tuple[Sequence[OfferedItem], ChoiceContext]] = []

    async def choose(self, items: Sequence[OfferedItem], context: ChoiceContext) -> Choice:
        self.calls += 1
        self.seen.append((items, context))
        return self._choices.pop(0)


READ = ToolOutcome(items=ITEMS, fields={ResultField.ITEM_COUNT: 3})
OK_WRITE = ToolOutcome(receipt=Receipt(ReceiptOutcome.CONFIRMED))
HELD = ToolOutcome(held=(HeldRef("act_1", "calendar", -1),))


def request(
    workflow: ActionWorkflow,
    invoker: FakeInvoker,
    chooser: FakeChooser,
    inputs: Mapping[str, InputValue] | None = None,
    *,
    mode: RunMode = RunMode.LIVE,
    recorded=None,
    ctx: TrustedContext | None = None,
) -> RunRequest:
    return RunRequest(
        ctx=ctx or ctx_of(),
        workflow=stored(workflow),
        inputs=dict(inputs or {}),
        mode=mode,
        invoker=invoker,
        chooser=chooser,
        recorded=recorded,
    )
