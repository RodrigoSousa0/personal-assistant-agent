"""D7.6b acceptance 7 and 8 (the distiller): steps, slots and bindings come from the trace by code,
the shape hash is the trace's own, and a draft always satisfies the records' own checks."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pa.action_workflows.distil import DraftSpec, NeedsLabel, distil, draft_of, shape_of_used
from pa.core.action_workflows import (
    ActionStepKind,
    ActionTrace,
    BindingClass,
    ConstValue,
    DateTimeValue,
    EffectClass,
    InputRef,
    PickedRef,
    ResultKind,
    StopKind,
    TracedArg,
    TracedCall,
    shape_hash,
    shape_of_calls,
)
from pa.core.models import OwnerInterface
from pa.core.results import PaError

B = BindingClass


def arg(name: str, bound: BindingClass, value: str | None = "x") -> TracedArg:
    return TracedArg(name=name, binding_class=bound, value=value)


def call(index: int, tool: str, *args: TracedArg, offered: tuple[str, ...] = ()) -> TracedCall:
    return TracedCall(
        index=index,
        tool=tool,
        args=args,
        result_kind=ResultKind.RECEIPT
        if tool.startswith(("calendar_c", "calendar_m"))
        else ResultKind.ITEMS,
        offered_ids=offered,
        outcome="confirmed" if tool.startswith(("calendar_c", "calendar_m")) else "ok",
    )


def trace_of(*calls: TracedCall) -> ActionTrace:
    return ActionTrace(
        trace_id="atr_dis",
        turn_id="turn_1",
        message_event="evt_1",
        interface=OwnerInterface.TERMINAL,
        resource_id="john-cli",
        at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
        answered=True,
        calls=calls,
    )


def move_trace() -> ActionTrace:
    return trace_of(
        call(0, "calendar_read", arg("day", B.INPUT_DATE, "2026-12-04"), offered=("E1", "E2")),
        call(
            1,
            "calendar_move",
            arg("event", B.RESULT_ID, "E1"),
            arg("start", B.INPUT_DATETIME, "2026-12-04T14:00:00Z@Europe/Brussels"),
        ),
    )


def test_distil_a_read_then_a_picked_change_makes_call_pick_change() -> None:
    spec = distil(move_trace(), 2)
    assert isinstance(spec, DraftSpec)
    kinds = [s.kind for s in spec.steps]
    assert kinds == [ActionStepKind.CALL, ActionStepKind.PICK, ActionStepKind.CHANGE]
    pick, change = spec.steps[1], spec.steps[2]
    # the chooser sees the inputs declared before the pick (what the owner said to find it)
    assert pick.pick is not None and pick.pick.from_step == 0 and pick.pick.inputs == ("day",)
    assert change.args["event"] == PickedRef(step=1)  # an ID binds only to a picked item
    assert change.args["start"] == InputRef(name="start")
    assert [(s.name, s.type.value) for s in spec.inputs] == [("day", "date"), ("start", "datetime")]
    workflow = draft_of(spec, "atr_dis")
    assert workflow.effect_class is EffectClass.CHANGES  # derived by code, never taken from a model


def test_distil_a_literal_becomes_a_constant_and_a_fixed_choice_stays_one() -> None:
    trace = trace_of(
        call(0, "search", arg("q", B.INPUT_TEXT, "landlord"), arg("scope", B.CONST, "messages"))
    )
    spec = distil(trace, 1)
    assert isinstance(spec, DraftSpec)
    assert spec.steps[0].args["scope"] == ConstValue(value="messages")
    assert spec.steps[0].args["q"] == InputRef(name="query")
    assert draft_of(spec, "atr_dis").effect_class is EffectClass.READS


def test_distil_dst_a_constant_time_keeps_its_instant_and_zone() -> None:
    text = "2026-10-25T01:30:00Z@Europe/Brussels"  # 02:30 at +01:00, the second 02:30
    trace = trace_of(
        call(0, "calendar_create", arg("title", B.CONST, "dentist"), arg("start", B.CONST, text))
    )
    spec = distil(trace, 1)
    assert isinstance(spec, DraftSpec)
    const = spec.steps[0].args["start"]
    assert isinstance(const, ConstValue) and isinstance(const.value, str)
    kept = DateTimeValue.from_text(const.value)
    assert (kept.utc, kept.zone) == (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), "Europe/Brussels")
    draft_of(spec, "atr_dis")  # the record accepts it


def test_distil_an_unclassified_argument_asks_for_a_label_and_takes_one() -> None:
    trace = trace_of(call(0, "calendar_read", arg("day", B.UNCLASSIFIED, "soon")))
    needs = distil(trace, 1)
    assert isinstance(needs, NeedsLabel) and needs.keys == ("0.day",)
    spec = distil(trace, 1, {"0.day": "input"})
    assert isinstance(spec, DraftSpec) and [s.name for s in spec.inputs] == ["day"]
    assert spec.shape_hash == needs.shape_hash  # a label never changes the shape


def test_distil_a_skill_view_is_dropped_and_offers_use_the_flight_options() -> None:
    trace = trace_of(
        call(
            0,
            "search",
            arg("q", B.CONST, "flights"),
            arg("scope", B.CONST, "tasks"),
            offered=("T1",),
        ),
        call(1, "skill"),
        call(2, "offers", arg("task", B.RESULT_ID, "T1")),
    )
    spec = distil(trace, 3)
    assert isinstance(spec, DraftSpec)
    assert [s.kind for s in spec.steps] == [
        ActionStepKind.CALL,
        ActionStepKind.PICK,
        ActionStepKind.USE,
    ]
    draft_of(spec, "atr_dis")


def test_distil_a_flight_search_is_a_stop_before_the_effect() -> None:
    trace = trace_of(call(0, "flight_search", arg("destination", B.INPUT_TEXT, "Lisbon")))
    spec = distil(trace, 1)
    assert isinstance(spec, DraftSpec)
    assert (spec.steps[0].kind, spec.steps[0].stop) == (
        ActionStepKind.STOP_BEFORE_EFFECT,
        StopKind.BOOK,
    )


def test_distil_refuses_an_id_nobody_offered_and_a_constant_that_was_not_kept() -> None:
    nobody = trace_of(call(0, "calendar_delete", arg("event", B.RESULT_ID, "E7")))
    with pytest.raises(PaError):
        distil(nobody, 1)
    blank = trace_of(call(0, "calendar_read", arg("day", B.CONST, None)))
    with pytest.raises(PaError):
        distil(blank, 1)


def test_the_draft_shape_hash_equals_the_traces_own_shape() -> None:
    trace = move_trace()
    spec = distil(trace, 2)
    assert isinstance(spec, DraftSpec)
    assert spec.shape_hash == shape_hash(shape_of_calls(trace.calls)) == shape_of_used(trace, 2)
    assert draft_of(spec, "atr_dis").shape_hash == spec.shape_hash


def test_an_alias_nobody_offered_is_refused_before_any_label_is_asked_for() -> None:
    """No label can make an ID an input, so the draft is dropped before the labeller is called."""
    trace = trace_of(
        call(0, "calendar_read", arg("day", B.UNCLASSIFIED, "soon")),
        call(1, "calendar_delete", arg("event", B.UNCLASSIFIED, None)),
    )
    with pytest.raises(PaError):
        distil(trace, 2)
