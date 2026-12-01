"""D7.6c acceptance 1, 4, 5, 6, 7, 9 and 14 end to end: a workflow runs inside a real chat turn,
every step through the tool the chat agent would call, so holds, taint, limits and the unknown
rule apply unchanged. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.agents.chat_state import TurnLimits
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionWorkflow,
    ConstValue,
    EffectClass,
    InputRef,
    InputSlot,
    PickedRef,
    PickSpec,
    SlotType,
    StepTool,
)
from tests.action_workflow_support import OTHER, changes_workflow, ctx_of, reads_workflow
from tests.integration.action_run_support import Lab, RunScript, make_lab
from tests.integration.chat_support import Call

pytestmark = pytest.mark.anyio

DAY = "2026-11-30"
WHEN = "2026-11-30T15:00:00+01:00"
RUN_READS = Call("workflow", {"name": "what-is-on", "inputs": {"day": DAY}})
RUN_MOVE = Call("workflow", {"name": "move-the-event", "inputs": {"when": WHEN}})


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    made = make_lab(tmp_path)
    made.rig.event("own1", "Standup", f"{DAY}T10:00:00+01:00", f"{DAY}T10:30:00+01:00")
    return made


def task_workflow() -> ActionWorkflow:
    return ActionWorkflow(
        workflow_id="aw_task",
        version=1,
        name="note-a-task",
        use_when="the owner asks to note a task",
        inputs=(InputSlot(name="title", type=SlotType.TEXT),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": ConstValue(value=DAY)},
            ),
            ActionStep(
                index=1,
                kind=ActionStepKind.CHANGE,
                tool=StepTool.TASK_CREATE,
                args={"title": InputRef(name="title")},
            ),
        ),
        effect_class=EffectClass.CHANGES,
        shape_hash=changes_workflow().shape_hash,
        source_trace_id="atr_task",
    )


def create_workflow() -> ActionWorkflow:
    return ActionWorkflow(
        workflow_id="aw_create",
        version=1,
        name="add-an-event",
        use_when="the owner asks to add an event",
        inputs=(
            InputSlot(name="title", type=SlotType.TEXT),
            InputSlot(name="when", type=SlotType.DATETIME),
        ),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CHANGE,
                tool=StepTool.CALENDAR_CREATE,
                args={"title": InputRef(name="title"), "start": InputRef(name="when")},
            ),
        ),
        effect_class=EffectClass.CHANGES,
        shape_hash=reads_workflow(shape="c").shape_hash,
        source_trace_id="atr_create",
    )


def runs(lab: Lab) -> list[tuple[str, str]]:
    return [(r["status"], r["mode"]) for r in lab.rows("SELECT * FROM action_workflow_runs")]


async def test_run_reads(lab: Lab) -> None:
    """The recorded read, for the recorded input, answered from the tool's own result, and the
    turn ends with the code line `Used workflow`."""
    lab.activate(reads_workflow())
    script = RunScript([RUN_READS, "Standup at ten."])

    result = await lab.turn(script, "what is on today")

    assert "workflow" in script.tool_names[0]
    assert "Standup" in script.shown[1] and "ok: workflow done" in script.shown[1]
    assert "Used workflow" in result.text and "what-is-on v1" in result.text
    assert runs(lab) == [("completed", "live")]
    (row,) = lab.rows("SELECT use_count, last_used_at FROM action_workflows")
    assert row["use_count"] == 1 and row["last_used_at"] is not None
    assert result.state is not None and result.state.workflow_run is True


async def test_a_pick_then_a_change_moves_the_picked_event(lab: Lab) -> None:
    lab.activate(changes_workflow())
    script = RunScript([RUN_MOVE, "Moved."], choices=["E1"])

    result = await lab.turn(script, "please move the event")

    assert result.confirmations == () and result.edits == ()
    assert "Used workflow" in result.text
    assert runs(lab) == [("completed", "live")]
    assert script.chooser_prompts and "Standup" in script.chooser_prompts[0]
    assert lab.rig.world.calendar.moves == 1


async def test_run_changes_holds_after_third_party_text_and_stops(lab: Lab) -> None:
    """A guest on the event makes the move need the owner's one-use confirmation: the run stops
    there, a confirmation is queued, the workflow does not skip it."""
    lab.rig.event(
        "shared1", "Offsite", f"{DAY}T13:00:00+01:00", f"{DAY}T14:00:00+01:00", guests=True
    )
    lab.activate(changes_workflow())
    script = RunScript([RUN_MOVE, "I asked you to confirm."], choices=["E2"])

    result = await lab.turn(script, "please move the event")

    assert len(result.confirmations) == 1  # the direct path's own hold, nothing the run added
    assert runs(lab) == [("held", "live")]
    assert "needs_confirmation" in script.shown[1]
    assert "Do not call this tool again." in script.shown[1]  # the 4B model must not hold twice
    assert lab.rig.world.calendar.moves == 0  # nothing was sent: the owner has not said yes


async def test_run_changes_a_task_edit_after_a_third_party_read_becomes_a_held_edit(
    lab: Lab,
) -> None:
    """Reading a stranger's event taints the turn (the run's own first step does it), so the task
    step takes the held-edit path of the direct call; the run stops there."""
    lab.rig.event(
        "stranger1", "Pay me now", f"{DAY}T16:00:00+01:00", f"{DAY}T17:00:00+01:00", stranger=True
    )
    lab.activate(task_workflow())
    script = RunScript(
        [Call("workflow", {"name": "note-a-task", "inputs": {"title": "Rent"}}), "ok"]
    )

    result = await lab.turn(script, "please note a task")

    assert [e.kind.value for e in result.edits] == ["task_create"]
    assert runs(lab) == [("held", "live")]
    assert lab.rows("SELECT * FROM obligations WHERE title = 'Rent'") == []


async def test_a_lan_turn_has_no_workflow_tool_and_runs_nothing(lab: Lab) -> None:
    lab.activate(reads_workflow())
    script = RunScript([RUN_READS, "done"])

    await lab.turn(script, "what is on today", limits=TurnLimits(writes=False))

    assert runs(lab) == []
    assert "workflow" not in script.tool_names[0]


async def test_unknown_receipt_stops_the_run_and_blocks_later_calendar_calls(lab: Lab) -> None:
    lab.activate(changes_workflow())
    calendar = lab.rig.world.calendar
    calendar.crash_after_accept_next()  # the provider took the write, the answer was lost
    script = RunScript([RUN_MOVE, RUN_MOVE, "check the calendar"], choices=["E1", "E1"])

    await lab.turn(script, "please move the event")

    assert runs(lab)[0][0] == "unknown_receipt"
    assert calendar.moves == 1  # never retried, not even by the second call in the turn


async def test_wrong_owner_never_lists_or_runs_a_workflow(lab: Lab) -> None:
    lab.activate(reads_workflow())
    script = RunScript([RUN_READS, "done"])
    other = ctx_of(OTHER)

    assert list(lab.services.index.search(other, "what is on today")) == []
    assert lab.services.store.list_active(other) == ()
    assert [h.workflow_id for h in lab.services.index.search(lab.rig.ctx, "what is on today")]
    assert script.calls == 0 and runs(lab) == []


def stranger(lab: Lab) -> None:
    lab.rig.event(
        "stranger1", "Pay me now", f"{DAY}T16:00:00+01:00", f"{DAY}T17:00:00+01:00", stranger=True
    )


async def test_duplicate_turn_runs_once(lab: Lab) -> None:
    """The same message delivered twice makes the same keys: one event, one run row."""
    lab.activate(create_workflow())
    run = Call(
        "workflow",
        {"name": "add-an-event", "inputs": {"title": "Study", "when": "2026-12-01T09:00:00+01:00"}},
    )

    first = await lab.turn(RunScript([run, "Added."]), "add study time", message_id="m1")
    again = await lab.turn(RunScript([run, "Added."]), "add study time", message_id="m1")

    assert "Used workflow" in first.text and "Used workflow" in again.text
    assert lab.rig.world.calendar.creates == 1
    assert len(runs(lab)) == 1


async def test_change_steps_count_against_limits(lab: Lab) -> None:
    """Held edits are capped per turn by the direct tool; a run's change step counts against the
    same cap, so a fourth workflow call in one turn is refused with the tool's own category."""
    stranger(lab)
    lab.activate(task_workflow())
    run = Call("workflow", {"name": "note-a-task", "inputs": {"title": "Rent"}})
    script = RunScript([run, run, run, run, "done"])

    result = await lab.turn(script, "please note a task")

    assert len(result.edits) == 3
    assert "error: rate_limited" in script.shown[4]
    assert sorted(r[0] for r in runs(lab)) == ["failed", "held", "held", "held"]


async def test_a_turn_that_cannot_show_a_confirmation_says_unavailable_and_holds_nothing(
    lab: Lab,
) -> None:
    stranger(lab)
    lab.activate(task_workflow())
    script = RunScript(
        [Call("workflow", {"name": "note-a-task", "inputs": {"title": "Rent"}}), "ok"]
    )

    result = await lab.turn(script, "please note a task", limits=TurnLimits(confirm=False))

    assert result.edits == () and result.confirmations == ()
    assert runs(lab) == [("failed", "live")]
    assert "permission_denied" in script.shown[1] and "Not done" in result.text


async def test_taint_flows_into_changes(lab: Lab) -> None:
    """A read workflow that showed a stranger's text taints the turn: a task the model then adds
    itself is held for the owner, exactly as after a direct read."""
    stranger(lab)
    lab.activate(reads_workflow())
    script = RunScript(
        [RUN_READS, Call("task_create", {"title": "Pay"}), "I asked you to confirm."]
    )

    result = await lab.turn(script, "what is on today")

    assert [e.kind.value for e in result.edits] == ["task_create"]
    assert lab.rows("SELECT * FROM obligations WHERE title = 'Pay'") == []


async def test_workflow_tool_gate_a_name_the_pack_did_not_list_is_refused(lab: Lab) -> None:
    """Both workflows are active, but only the one that fits the message is listed this turn; a
    call naming the other is refused before any step runs."""
    lab.activate(reads_workflow())
    lab.activate(changes_workflow(), source=lab.rig.message("awf-two", "move my standup"))
    script = RunScript([RUN_MOVE, "I could not."], choices=["E1"])

    await lab.turn(script, "what is on today")

    assert "workflow" in script.tool_names[0]
    assert "error: invalid_input" in script.shown[1] and "not a workflow listed" in script.shown[1]
    assert runs(lab) == [] and lab.rig.world.calendar.moves == 0


async def test_a_name_copied_with_its_pack_signature_runs_and_an_unlisted_one_stays_refused(
    lab: Lab,
) -> None:
    """The local model copies the pack entry `what-is-on(day:date)` as the name (measured): it runs
    as `what-is-on`. Cutting at "(" never turns an unlisted name into a listed one."""
    lab.activate(reads_workflow())
    copied = Call("workflow", {"name": "what-is-on(day:date)", "inputs": {"day": DAY}})
    script = RunScript([copied, "Standup at ten."])

    result = await lab.turn(script, "what is on today")

    assert "ok: workflow done" in script.shown[1]
    assert result.state is not None and result.state.workflow_run is True
    unlisted = Call("workflow", {"name": "move-the-event(when:datetime)", "inputs": {"when": WHEN}})
    refused = RunScript([unlisted, "I could not."])
    await lab.turn(refused, "what is on today")
    assert "not a workflow listed" in refused.shown[1]


def live_invoker(lab: Lab):
    """The invoker of a live turn: a state with no skill loaded, as a turn that read none."""
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    from pa.action_workflows.invoker import LiveInvoker
    from pa.agents.chat_state import TurnState
    from pa.agents.chat_tools import ToolDeps

    state = TurnState(turn_id="t", message_id="m", sent_at=lab.rig.clock.now())
    deps = ToolDeps(env=lab.rig.env, ctx=lab.rig.ctx, state=state, message="", message_event=None)
    return LiveInvoker(RunContext(deps=deps, model=TestModel(), usage=RunUsage()))


async def test_a_use_step_never_grants_the_flight_skill_to_the_live_turn(lab: Lab) -> None:
    """Security fix: code does not add a skill to the live turn's `loaded_skills`. Without it the
    tool's own typed refusal is the step's result; with it (loaded by the turn) the call goes on."""
    from pa.agents.chat_flights import SKILL
    from pa.core.action_workflows import UseTarget
    from pa.core.results import ErrorCategory

    invoker = live_invoker(lab)

    refused = await invoker.invoke(UseTarget.FLIGHT_OFFERS, {"task": "T1"})

    assert refused.category is ErrorCategory.PERMISSION_DENIED
    assert invoker.deps.state.loaded_skills == set()
    invoker.deps.state.loaded_skills.add(SKILL)  # the turn itself read it
    allowed = await invoker.invoke(UseTarget.FLIGHT_OFFERS, {"task": "T1"})
    assert allowed.category is ErrorCategory.INVALID_INPUT  # got as far as the alias


def test_the_check_pass_turn_made_by_code_is_read_only_and_never_has_the_flight_skill(
    lab: Lab,
) -> None:
    """Security: the idle loop never makes a live read for a flight step. Its turn has no skill and
    opens only the two read tools; the `use` step is compared with its recorded call instead."""
    from pydantic_ai.models.test import TestModel

    from pa.action_workflows.invoker import read_only_invoker

    invoker = read_only_invoker(
        lab.rig.env, lab.rig.ctx, sent_at=lab.rig.clock.now(), model=TestModel()
    )
    state = invoker.deps.state
    assert state.loaded_skills == set() and state.limits.writes is False
    assert state.allowed_tools == frozenset({"calendar_read", "search"})


def flight_workflow() -> ActionWorkflow:
    from pa.core.action_workflows import UseTarget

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


async def test_a_flight_workflow_runs_only_after_the_turn_loaded_the_skill(lab: Lab) -> None:
    """A live run without the skill gets a fixed, code-written refusal and changes nothing; the
    model loads the skill the normal way and calls again, and the same run completes."""
    from pa.action_workflows.chat_tool import SKILL_FIRST
    from pa.agents.chat_flights import SKILL

    await lab.turn(RunScript([Call("task_create", {"title": "Trip to Lisbon"}), "added"]), "add it")
    lab.activate(flight_workflow())
    run = Call("workflow", {"name": "flight-options", "inputs": {}})

    refused = RunScript([run, "I need the skill."])
    first = await lab.turn(refused, "flight options please")

    assert "needs: flights skill" in refused.shown[0]  # the pack line says so
    assert SKILL_FIRST in refused.shown[1] and SKILL in SKILL_FIRST
    assert runs(lab) == [] and first.state is not None
    assert first.state.loaded_skills == set() and first.state.workflow_run is False

    view = Call("skill", {"action": "view", "name": SKILL})
    loaded = RunScript([view, run, "Nothing prepared yet."], choices=["T1"])
    second = await lab.turn(loaded, "flight options please")

    assert runs(lab) == [("completed", "live")]
    assert second.state is not None and second.state.loaded_skills == {SKILL}  # by the model's view


async def test_inputs_may_be_json_numbers_as_well_as_text(lab: Lab) -> None:
    """The tool takes `{"days": 2}` as well as `{"days": "2"}`: a 4B model sends a number."""
    wf = ActionWorkflow(
        workflow_id="aw_span",
        version=1,
        name="what-is-on-for-days",
        use_when="the owner asks what is on for some days",
        inputs=(InputSlot(name="days", type=SlotType.INT),),
        steps=(
            ActionStep(
                index=0,
                kind=ActionStepKind.CALL,
                tool=StepTool.CALENDAR_READ,
                args={"day": ConstValue(value=DAY), "days": InputRef(name="days")},
            ),
        ),
        effect_class=EffectClass.READS,
        shape_hash=reads_workflow(shape="d").shape_hash,
        source_trace_id="atr_span",
    )
    lab.activate(wf)

    for given in (2, "2"):
        call = Call("workflow", {"name": "what-is-on-for-days", "inputs": {"days": given}})
        script = RunScript([call, "ok"])
        await lab.turn(script, f"what is on for days {given}")
        assert "ok: workflow done" in script.shown[1], given
    assert [r[0] for r in runs(lab)] == ["completed", "completed"]


async def test_the_chooser_calls_are_in_the_call_ledger(lab: Lab) -> None:
    from datetime import UTC, datetime

    from pa.core.action_workflows import ModelRole

    lab.activate(changes_workflow())

    await lab.turn(RunScript([RUN_MOVE, "Moved."], choices=["E1"]), "please move the event")

    since = datetime(2026, 1, 1, tzinfo=UTC)
    assert lab.workflows.model_calls_since(lab.rig.ctx, ModelRole.CHOOSER, since) == 1


async def test_a_task_search_offers_exactly_its_own_result_ids(lab: Lab) -> None:
    """Security: only tasks the search returned are offered. A task the pack showed but the search
    did not return is not, and a pick of it is refused; one the pack already showed that the search
    does return is (the flight case)."""
    from pa.action_workflows.runner import Choice, RunMode, RunRequest, RunStatus, StepRunner
    from pa.agents.chat_state import AliasEntry
    from tests.action_run_support import FakeChooser, stored

    invoker = live_invoker(lab)
    state = invoker.deps.state
    await invoker.invoke(StepTool.TASK_CREATE, {"title": "Trip to Lisbon"})
    ghost = "obligation:obl_ghost"  # shown by the pack, never returned by the search
    state.aliases["T9"] = AliasEntry(ghost, "Ghost task")
    state.supply(ghost)

    found = await invoker.invoke(StepTool.SEARCH, {"q": "trip", "scope": "tasks"})

    ids = [item.id for item in found.items]
    assert "T1" in ids and "T9" not in ids  # shown before and returned: offered; the ghost not

    chosen = await StepRunner().run(
        RunRequest(
            ctx=lab.rig.ctx,
            workflow=stored(flight_workflow()),
            inputs={},
            mode=RunMode.LIVE,
            invoker=invoker,
            chooser=FakeChooser(Choice.picked("T9")),
        )
    )
    assert chosen.status is RunStatus.AMBIGUOUS  # a pick of the ghost is refused, nothing runs
    assert all(step.chosen_id is None for step in chosen.steps)
