"""D7.6c acceptance 10: the idle check replays a draft against its source run. A faithful replay
passes; a changed offered set, a different chosen ID and a changed change-argument digest each
reject for good. Synthetic data only; the model is scripted and no calendar is touched."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.action_workflows.check import check_pass
from pa.action_workflows.idle import IdleDeps
from pa.action_workflows.lifecycle import StoreLifecycle
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.offers import OfferResult, OfferStatus
from pa.action_workflows.runner import ToolOutcome
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionTrace,
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    BindingClass,
    ConstValue,
    EffectClass,
    InputRef,
    InputSlot,
    ResultKind,
    SlotType,
    StepTool,
    StopKind,
    TracedArg,
    TracedCall,
    UseTarget,
)
from pa.core.clock import UtcDatetime
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from tests.action_run_support import READ, FakeInvoker
from tests.action_workflow_support import NOW, World, changes_workflow, reads_workflow

pytestmark = pytest.mark.anyio

WHEN = "2026-11-30T15:00:00+01:00"
OTHER_WHEN = "2026-11-30T16:00:00+01:00"


def read_call(offered: Sequence[str] = ("E1", "E2", "E3"), chosen: str | None = "E2") -> TracedCall:
    return TracedCall(
        index=0,
        tool="calendar_read",
        args=(TracedArg(name="day", binding_class=BindingClass.CONST, value="2026-11-30"),),
        result_kind=ResultKind.ITEMS,
        offered_ids=tuple(offered),
        chosen_id=chosen,
    )


def move_call(when: str | None = WHEN) -> TracedCall:
    return TracedCall(
        index=1,
        tool="calendar_move",
        args=(
            TracedArg(name="event", binding_class=BindingClass.RESULT_ID),
            TracedArg(name="start", binding_class=BindingClass.INPUT_DATETIME, value=when),
        ),
        result_kind=ResultKind.RECEIPT,
        outcome="confirmed",
    )


def trace(
    calls: Sequence[TracedCall],
    trace_id: str = "atr_two",
    interface: OwnerInterface = OwnerInterface.TELEGRAM,
) -> ActionTrace:
    return ActionTrace(
        trace_id=trace_id,
        turn_id=f"turn_{trace_id}",
        message_event="evt_1",
        interface=interface,
        resource_id="chat_1",
        at=NOW,
        answered=True,
        calls=tuple(calls),
    )


class Reads(AwfIndex):
    """The index object that also gives the check its read source (`check.CheckReads`)."""

    def __init__(
        self,
        world: World,
        outcome: ToolOutcome = READ,
        extra: dict[StepTool | UseTarget, ToolOutcome] | None = None,
    ) -> None:
        super().__init__(world.store, world.workflows, world.clock)
        self.invokers: list[FakeInvoker] = []
        self._outcome = outcome
        self._extra = extra or {}

    def reader(self, ctx: Any, sent_at: UtcDatetime) -> FakeInvoker:
        invoker = FakeInvoker({StepTool.CALENDAR_READ: self._outcome, **self._extra})
        self.invokers.append(invoker)
        return invoker


@dataclass
class SpyOffers:
    unavailable_for: set[OwnerInterface] = field(default_factory=lambda: {OwnerInterface.TERMINAL})
    undo: list[tuple[str, OwnerInterface, str]] = field(default_factory=list)
    fail_undo: int = 0  # how many offers raise before one goes through
    switch_on: list[tuple[str, OwnerInterface, str]] = field(default_factory=list)

    def _result(self, asked_in: OwnerInterface) -> OfferResult:
        if asked_in in self.unavailable_for:
            return OfferResult(OfferStatus.UNAVAILABLE, reason="terminal_cannot_hold")
        return OfferResult(OfferStatus.HELD, item_id="cnf_1")

    def offer_undo(self, ctx: Any, stored: Any, asked_in: OwnerInterface, resource_id: str):
        self.undo.append((stored.workflow.name, asked_in, resource_id))
        if self.fail_undo > 0:
            self.fail_undo -= 1
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the desk is not available")
        return self._result(asked_in)

    def offer_switch_on(self, ctx: Any, stored: Any, asked_in: OwnerInterface, resource_id: str):
        self.switch_on.append((stored.workflow.name, asked_in, resource_id))
        return self._result(asked_in)


class Answers:
    def __init__(self, *choices: str, down: bool = False) -> None:
        self.choices = list(choices)
        self.down = down
        self.requests = 0

    @property
    def model(self) -> FunctionModel:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.requests += 1
            if self.down:
                raise ModelAPIError("synthetic", "unreachable")
            return ModelResponse(parts=[TextPart(json.dumps({"choice": self.choices.pop(0)}))])

        return FunctionModel(respond, model_name="synthetic-chooser")


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.store.close()


@dataclass
class Rig:
    world: World
    index: AwfIndex
    offers: SpyOffers
    answers: Answers
    channel: Any = None

    def deps(self) -> IdleDeps:
        async def blocking(fn: Any) -> Any:
            return fn()

        return IdleDeps(
            store=self.world.workflows,
            traces=self.world.traces,
            lifecycle=StoreLifecycle(self.world.workflows, self.index),
            offers=self.offers,  # type: ignore[arg-type]  # the spy keeps what the pass offered
            index=self.index,
            model=self.answers.model,
            model_lock=anyio.Lock(),
            blocking=blocking,
            ctx=self.world.ctx,
            channel=self.channel,
            undos=None,
            clock=self.world.clock,
        )

    def invokers(self) -> list[FakeInvoker]:
        assert isinstance(self.index, Reads)
        return self.index.invokers

    def state_of(self, workflow_id: str) -> ActionWorkflowState:
        found = self.world.workflows.get(self.world.ctx, workflow_id)
        assert found is not None
        return found.state

    def reasons(self, workflow_id: str) -> list[str]:
        return [h.reason_code for h in self.world.workflows.history(self.world.ctx, workflow_id)]


def rig_for(world: World, *choices: str, items: ToolOutcome = READ, down: bool = False) -> Rig:
    return Rig(world, Reads(world, items), SpyOffers(), Answers(*choices, down=down))


def drafted_changes(world: World, calls: Sequence[TracedCall]) -> str:
    wf = changes_workflow()
    world.traces.record(world.ctx, trace(calls))
    world.draft(wf)
    return wf.workflow_id


async def test_check_a_faithful_replay_of_a_changes_draft_passes_and_is_offered_not_switched_on(
    world: World,
) -> None:
    rig = rig_for(world, "E2")
    wid = drafted_changes(world, [read_call(), move_call()])

    report = await check_pass(rig.deps())

    assert (
        rig.state_of(wid) is ActionWorkflowState.CHECKED
    )  # a changes workflow never comes on alone
    assert rig.offers.switch_on == [("move-the-event", OwnerInterface.TELEGRAM, "chat_1")]
    assert rig.offers.undo == []
    assert (report.count, report.model_calls, report.unavailable) == (1, 1, False)


async def test_check_a_faithful_replay_of_a_reads_draft_switches_it_on_with_an_undo(
    world: World,
) -> None:
    wf = reads_workflow()
    world.traces.record(
        world.ctx,
        trace(
            [
                TracedCall(
                    index=0,
                    tool="calendar_read",
                    args=(
                        TracedArg(
                            name="day", binding_class=BindingClass.INPUT_DATE, value="2026-11-30"
                        ),
                    ),
                    result_kind=ResultKind.ITEMS,
                )
            ],
            trace_id="atr_one",
        ),
    )
    world.draft(wf)
    rig = rig_for(world)

    await check_pass(rig.deps())

    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.ACTIVE
    found = world.workflows.get(world.ctx, wf.workflow_id)
    assert found is not None and found.activated_via is ActivationVia.AUTO_READS
    assert rig.offers.undo == [("what-is-on", OwnerInterface.TELEGRAM, "chat_1")]
    assert rig.offers.switch_on == []
    assert wf.workflow_id in rig.index.indexed(world.ctx)  # findable at once


async def reject_case(world: World, rig: Rig, calls: Sequence[TracedCall]) -> str:
    wid = drafted_changes(world, calls)
    report = await check_pass(rig.deps())
    assert rig.state_of(wid) is ActionWorkflowState.REJECTED
    assert rig.offers.switch_on == [] and rig.offers.undo == []
    assert report.count == 1
    return wid


async def test_check_a_changed_offered_set_rejects(world: World) -> None:
    rig = rig_for(world, "E2")
    wid = await reject_case(world, rig, [read_call(offered=("E1", "E2")), move_call()])
    assert rig.reasons(wid)[-1] == "check_mismatch"


async def test_check_a_different_chosen_id_rejects(world: World) -> None:
    rig = rig_for(world, "E3")  # the chooser now picks E3; the recorded run chose E2
    wid = await reject_case(world, rig, [read_call(), move_call()])
    assert rig.reasons(wid)[-1] == "check_mismatch"


def create_workflow() -> ActionWorkflow:
    """A change whose title is a constant of the source run and whose start is an input."""
    return ActionWorkflow(
        workflow_id="aw_create",
        version=1,
        name="add-study-time",
        use_when="the owner asks for study time",
        inputs=(InputSlot(name="when", type=SlotType.DATETIME),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CHANGE,
                tool=StepTool.CALENDAR_CREATE,
                args={"title": ConstValue(value="Study"), "start": InputRef(name="when")},
            ),
        ),
        effect_class=EffectClass.CHANGES,
        shape_hash=reads_workflow(shape="z").shape_hash,
        source_trace_id="atr_create",
    )


def create_call(title: str | None) -> TracedCall:
    return TracedCall(
        index=0,
        tool="calendar_create",
        args=(
            TracedArg(name="title", binding_class=BindingClass.CONST, value=title),
            TracedArg(name="start", binding_class=BindingClass.INPUT_DATETIME, value=WHEN),
        ),
        result_kind=ResultKind.RECEIPT,
        outcome="confirmed",
    )


@pytest.mark.parametrize(("title", "expected"), [("Study", "checked"), ("Gym", "rejected")])
async def test_check_a_changed_change_argument_digest_rejects_and_nothing_is_dispatched(
    world: World, title: str, expected: str
) -> None:
    """The change is rendered to the arguments the live tool would use and compared with the
    recorded ones by digest. It is never sent: only reads reach the invoker."""
    rig = rig_for(world)
    world.traces.record(world.ctx, trace([create_call(title)], trace_id="atr_create"))
    world.draft(create_workflow())

    await check_pass(rig.deps())

    assert rig.state_of("aw_create").value == expected
    assert [t for inv in rig.invokers() for t in inv.tools] == []


async def test_check_a_rejected_draft_is_never_retried(world: World) -> None:
    rig = rig_for(world, "E3")
    await reject_case(world, rig, [read_call(), move_call()])
    requests = rig.answers.requests

    again = await check_pass(rig.deps())

    assert (again.count, rig.answers.requests) == (0, requests)  # no draft left, no model call


async def test_check_inputs_that_were_not_recorded_reject(world: World) -> None:
    rig = rig_for(world, "E2")
    wid = await reject_case(world, rig, [read_call(), move_call(None)])
    assert rig.reasons(wid)[-1] == "inputs_not_recorded"


async def test_check_a_model_that_is_down_leaves_the_draft_for_later(world: World) -> None:
    rig = rig_for(world, down=True)
    wid = drafted_changes(world, [read_call(), move_call()])

    report = await check_pass(rig.deps())

    assert rig.state_of(wid) is ActionWorkflowState.DRAFT
    assert report.unavailable is True and rig.answers.requests == 1  # one call, no retry


async def test_check_without_a_read_source_does_nothing(world: World) -> None:
    rig = rig_for(world)
    rig.index = AwfIndex(world.store, world.workflows, world.clock)  # no reader
    wid = drafted_changes(world, [read_call(), move_call()])

    report = await check_pass(rig.deps())

    assert rig.state_of(wid) is ActionWorkflowState.DRAFT and report.unavailable is True


async def test_check_makes_at_most_two_drafts_a_look_and_records_each_chooser_call(
    world: World,
) -> None:
    rig = rig_for(world, "E2", "E2", "E2")
    ids = []
    for n in range(3):
        wf = changes_workflow(f"aw_c{n}", f"atr_c{n}", shape=f"s{n}")
        world.traces.record(world.ctx, trace([read_call(), move_call()], trace_id=f"atr_c{n}"))
        world.draft(wf, event=f"evt_{n + 10}")
        ids.append(wf.workflow_id)

    report = await check_pass(rig.deps())

    states = [rig.state_of(i) for i in ids]
    assert states.count(ActionWorkflowState.DRAFT) == 1 and report.count == 2
    assert world.workflows.model_calls_since(world.ctx, _chooser(), NOW) == 2


async def test_check_a_terminal_source_offers_in_telegram_when_it_is_open(world: World) -> None:
    rig = rig_for(world, "E2")
    rig.channel = SimpleNamespace(adapter=SimpleNamespace(chat_id="tg_chat"))
    wf = changes_workflow()
    world.traces.record(
        world.ctx, trace([read_call(), move_call()], interface=OwnerInterface.TERMINAL)
    )
    world.draft(wf)

    await check_pass(rig.deps())

    assert [(i, r) for _, i, r in rig.offers.switch_on] == [
        (OwnerInterface.TERMINAL, "chat_1"),
        (OwnerInterface.TELEGRAM, "tg_chat"),
    ]
    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.CHECKED


async def test_check_a_terminal_source_without_telegram_stays_checked(world: World) -> None:
    rig = rig_for(world, "E2")
    wf = changes_workflow()
    world.traces.record(
        world.ctx, trace([read_call(), move_call()], interface=OwnerInterface.TERMINAL)
    )
    world.draft(wf)

    await check_pass(rig.deps())

    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.CHECKED
    assert len(rig.offers.switch_on) == 1


def _chooser() -> Any:
    from pa.core.action_workflows import ModelRole

    return ModelRole.CHOOSER


async def test_check_a_change_argument_whose_value_was_not_recorded_rejects_closed(
    world: World,
) -> None:
    """Security fix: a constant that was not kept cannot be compared, and an empty digest must
    never be compared with an empty digest: the draft is refused as not replayable."""
    rig = rig_for(world)
    world.traces.record(world.ctx, trace([create_call(None)], trace_id="atr_create"))
    world.draft(create_workflow())

    await check_pass(rig.deps())

    assert rig.state_of("aw_create") is ActionWorkflowState.REJECTED
    assert rig.reasons("aw_create")[-1] == "inputs_not_recorded"
    assert rig.offers.switch_on == [] and rig.offers.undo == []


def reads_trace() -> ActionTrace:
    return trace(
        [
            TracedCall(
                index=0,
                tool="calendar_read",
                args=(
                    TracedArg(
                        name="day", binding_class=BindingClass.INPUT_DATE, value="2026-11-30"
                    ),
                ),
                result_kind=ResultKind.ITEMS,
            )
        ],
        trace_id="atr_one",
    )


async def test_check_an_offer_that_raises_is_finished_on_the_next_look(world: World) -> None:
    """The Undo is offered before the switch-on, so a failing offer leaves the workflow `checked`
    (never on with no Undo); the next look offers it again and switches it on."""
    wf = reads_workflow()
    world.traces.record(world.ctx, reads_trace())
    world.draft(wf)
    rig = rig_for(world)
    rig.offers.fail_undo = 1

    await check_pass(rig.deps())

    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.CHECKED
    assert len(rig.offers.undo) == 1

    again = await check_pass(rig.deps())

    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.ACTIVE
    assert len(rig.offers.undo) == 2 and again.count == 1


async def test_check_checked_rows_with_no_trace_do_not_hold_the_stuck_slots(world: World) -> None:
    """A restored archived workflow has lost its source trace; such rows cannot be finished and
    must not use up the look's slots ahead of a row that can."""
    for n in "abc":
        orphan = reads_workflow(f"aw_0{n}", f"atr_gone{n}", shape="s" + n)
        world.draft(orphan)
        world.workflows.set_state(
            world.ctx, orphan.workflow_id, 1, ActionWorkflowState.CHECKED, world.hash_of(orphan)
        )
    wf = reads_workflow()
    world.traces.record(world.ctx, reads_trace())
    world.draft(wf)
    world.workflows.set_state(
        world.ctx, wf.workflow_id, 1, ActionWorkflowState.CHECKED, world.hash_of(wf)
    )
    rig = rig_for(world)

    await check_pass(rig.deps())

    assert rig.state_of(wf.workflow_id) is ActionWorkflowState.ACTIVE
    assert rig.state_of("aw_0a") is ActionWorkflowState.CHECKED


def flight_workflow() -> ActionWorkflow:
    from pa.core.action_workflows import PickedRef, PickSpec

    return ActionWorkflow(
        workflow_id="aw_flights",
        version=1,
        name="flight-options",
        use_when="the owner asks for flight options",
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.SEARCH,
                args={"q": ConstValue(value="trip"), "scope": ConstValue(value="tasks")},
            ),
            ActionStep(index=1, kind=ActionStepKind.PICK, pick=PickSpec(from_step=0)),
            ActionStep(
                index=2,
                kind=ActionStepKind.USE,
                use=UseTarget.FLIGHT_OFFERS,
                args={"task": PickedRef(step=1)},
            ),
        ),
        effect_class=EffectClass.READS,
        shape_hash=reads_workflow(shape="f").shape_hash,
        source_trace_id="atr_flights",
    )


async def test_check_a_flight_workflow_passes_and_comes_on(world: World) -> None:
    """A `use(flight_offers)` step is compared with its recorded call and never executed by the
    check: the idle loop makes no live offers read (the spy sees only the search)."""
    from pa.action_workflows.runner import OfferedItem

    search = ToolOutcome(items=(OfferedItem("T1", "Trip to Lisbon", {}),))
    calls = [
        TracedCall(
            index=0,
            tool="search",
            args=(
                TracedArg(name="q", binding_class=BindingClass.CONST, value="trip"),
                TracedArg(name="scope", binding_class=BindingClass.CONST, value="tasks"),
            ),
            result_kind=ResultKind.ITEMS,
            offered_ids=("T1",),
            chosen_id="T1",
        ),
        TracedCall(
            index=1,
            tool="offers",
            args=(TracedArg(name="task", binding_class=BindingClass.RESULT_ID),),
            result_kind=ResultKind.TEXT,
        ),
    ]
    world.traces.record(world.ctx, trace(calls, trace_id="atr_flights"))
    world.draft(flight_workflow())
    rig = rig_for(world, "T1")
    rig.index = Reads(
        world, extra={StepTool.SEARCH: search, UseTarget.FLIGHT_OFFERS: ToolOutcome()}
    )

    await check_pass(rig.deps())

    assert rig.state_of("aw_flights") is ActionWorkflowState.ACTIVE
    assert [t for inv in rig.invokers() for t in inv.tools] == [StepTool.SEARCH]  # no `offers`
    assert rig.offers.undo == [("flight-options", OwnerInterface.TELEGRAM, "chat_1")]


def skill_call() -> TracedCall:
    return TracedCall(index=0, tool="skill", result_kind=ResultKind.TEXT)


def renumbered(call: TracedCall, index: int) -> TracedCall:
    return call.model_copy(update={"index": index})


async def test_check_maps_steps_past_a_skill_view_before_the_first_call(world: World) -> None:
    """Distil drops `skill` calls and renumbers, so step 0 is the first real call; the check once
    indexed the raw trace and read the skill view as step 0."""
    rig = rig_for(world, "E2")
    wid = drafted_changes(
        world, [skill_call(), renumbered(read_call(), 1), renumbered(move_call(), 2)]
    )

    await check_pass(rig.deps())

    assert rig.state_of(wid) is ActionWorkflowState.CHECKED
    assert rig.reasons(wid)[-1] == "check_passed"


def stopping_workflow(extra: tuple[ActionStep, ...] = ()) -> ActionWorkflow:
    base = reads_workflow(workflow_id="aw_stops", trace_id="atr_stops")
    steps = (
        ActionStep(
            index=0,
            kind=ActionStepKind.CALL,
            tool=StepTool.CALENDAR_READ,
            args={"day": ConstValue(value="2026-11-30")},
        ),
        ActionStep(index=1, kind=ActionStepKind.STOP_BEFORE_EFFECT, stop=StopKind.BOOK),
        *extra,
    )
    # model_copy skips validation: the grammar forbids a stop before the last step, which is the
    # shape the check must still refuse if a stored draft ever has it.
    return base.model_copy(update={"inputs": (), "steps": steps})


def flight_search_trace() -> list[TracedCall]:
    return [
        skill_call(),
        renumbered(read_call(chosen=None), 1),
        TracedCall(index=2, tool="flight_search", result_kind=ResultKind.TEXT),
    ]


async def test_check_accepts_a_workflow_that_ends_in_a_stop_before_the_effect(
    world: World,
) -> None:
    world.traces.record(world.ctx, trace(flight_search_trace(), trace_id="atr_stops"))
    world.draft(stopping_workflow())
    rig = rig_for(world)

    await check_pass(rig.deps())

    assert rig.state_of("aw_stops") is ActionWorkflowState.ACTIVE


def test_check_rejects_a_stop_that_comes_before_the_last_step() -> None:
    """The grammar stores no such draft, so the rule is tested on the pure decision."""
    from pa.action_workflows.check import _finished
    from pa.action_workflows.runner import RunResult, RunStatus, StepOutcome, StepResult

    kind = ActionStepKind.STOP_BEFORE_EFFECT
    stopped = RunResult(
        RunStatus.STOPPED_BEFORE_EFFECT, steps=(StepResult(1, kind, StepOutcome.STOPPED),)
    )
    early = stopping_workflow(
        (
            ActionStep(
                index=2,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": ConstValue(value="2026-12-01")},
            ),
        )
    )

    assert not _finished(early, stopped)
    assert _finished(stopping_workflow(), stopped)
