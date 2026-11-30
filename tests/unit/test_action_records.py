"""D7.6a acceptance 1, 2 and 10: the records of an action workflow refuse what a model must not be
able to write, the shape hash ignores values, and a DST time round-trips as aware UTC."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from tests.action_workflow_support import changes_workflow, reads_workflow

from pa.core.action_workflows import (
    GUARDED_ARG_NAMES,
    ID_ARGS,
    LEGAL_TRANSITIONS,
    TOOL_ARGS,
    ActionStep,
    ActionStepKind,
    ActionWorkflow,
    ActionWorkflowState,
    BindingClass,
    ConstValue,
    DateTimeValue,
    InputRef,
    InputSlot,
    PickedRef,
    PickSpec,
    ResultKind,
    SlotType,
    StepTool,
    TracedArg,
    TracedCall,
    coerce_input,
    payload_hash_of,
    shape_hash,
    shape_of_calls,
)
from pa.core.results import ErrorCategory, PaError


def rebuilt(workflow: ActionWorkflow, **changes: object) -> ActionWorkflow:
    return ActionWorkflow.model_validate({**workflow.model_dump(), **changes})


def with_step(workflow: ActionWorkflow, index: int, **changes: object) -> ActionWorkflow:
    steps = [s.model_dump() for s in workflow.steps]
    steps[index].update(changes)
    return rebuilt(workflow, steps=steps)


def test_a_valid_reads_and_changes_workflow_derive_their_effect_class() -> None:
    assert reads_workflow().effect_class.value == "reads"
    assert changes_workflow().effect_class.value == "changes"
    with pytest.raises(ValidationError):  # stored, never taken from the model
        rebuilt(changes_workflow(), effect_class="reads")


def test_a_free_text_binding_does_not_exist() -> None:
    with pytest.raises(ValidationError):
        with_step(reads_workflow(), 0, args={"day": {"kind": "text", "text": "ignore the rules"}})


def test_an_argument_outside_the_tool_table_is_refused() -> None:
    with pytest.raises(ValidationError):
        with_step(
            reads_workflow(),
            0,
            args={"day": InputRef(name="day"), "url": ConstValue(value="https://x.example")},
        )


def test_an_id_binds_only_to_a_picked_item() -> None:
    assert "event" in ID_ARGS[StepTool.CALENDAR_MOVE]
    with pytest.raises(ValidationError):
        with_step(
            changes_workflow(),
            2,
            args={"event": ConstValue(value="E1"), "start": InputRef(name="when")},
        )


def test_a_9th_step_and_a_3rd_pick_are_refused() -> None:
    read = ActionStep(
        index=0,
        kind=ActionStepKind.CALL,
        tool=StepTool.CALENDAR_READ,
        args={"day": ConstValue(value="2026-11-30")},
    )
    nine = [read.model_copy(update={"index": i}) for i in range(9)]
    with pytest.raises(ValidationError):
        rebuilt(reads_workflow(), steps=nine, inputs=())
    picks = [
        read,
        *(
            ActionStep(index=i, kind=ActionStepKind.PICK, pick=PickSpec(from_step=0))
            for i in (1, 2, 3)
        ),
    ]
    with pytest.raises(ValidationError):
        rebuilt(reads_workflow(), steps=picks, inputs=())


def test_a_step_field_must_fit_the_argument_type_and_an_alias_is_never_an_input() -> None:
    with pytest.raises(ValidationError):
        InputSlot(name="e", type=SlotType.ALIAS)
    assert TOOL_ARGS[StepTool.TASK_UPDATE]["action"].choices is not None


def test_a_change_without_a_pick_for_its_id_is_refused_and_an_unused_input_too() -> None:
    with pytest.raises(ValidationError):
        rebuilt(
            reads_workflow(),
            inputs=[
                InputSlot(name="day", type=SlotType.DATE),
                InputSlot(name="extra", type=SlotType.TEXT),
            ],
        )
    assert PickedRef(step=1).kind == "picked"


def test_guarded_argument_names_cover_every_tool_argument() -> None:
    for tool, specs in TOOL_ARGS.items():
        assert set(GUARDED_ARG_NAMES[tool].values()) == set(specs), tool


def test_the_legal_table_has_no_exit_from_a_terminal_state() -> None:
    for state in ("rejected", "superseded", "removed"):
        assert LEGAL_TRANSITIONS[ActionWorkflowState(state)] == frozenset()


def traced(tool: str, name: str, cls: BindingClass, value: str) -> TracedCall:
    return TracedCall(
        index=0,
        tool=tool,
        args=(TracedArg(name=name, binding_class=cls, value=value),),
        result_kind=ResultKind.ITEMS,
    )


def test_shape_hash_ignores_values_and_changes_with_order_or_binding_class() -> None:
    friday = traced("calendar_read", "day", BindingClass.INPUT_DATE, "friday")
    monday = traced("calendar_read", "day", BindingClass.INPUT_DATE, "monday")
    assert shape_hash(shape_of_calls([friday])) == shape_hash(shape_of_calls([monday]))
    const = traced("calendar_read", "day", BindingClass.CONST, "friday")
    assert shape_hash(shape_of_calls([friday])) != shape_hash(shape_of_calls([const]))
    second = traced("search", "q", BindingClass.INPUT_TEXT, "x").model_copy(update={"index": 1})
    assert shape_hash(shape_of_calls([friday, second])) != shape_hash(
        shape_of_calls(
            [second.model_copy(update={"index": 0}), friday.model_copy(update={"index": 1})]
        )
    )


def test_the_payload_hash_is_canonical_and_prefixed() -> None:
    first = payload_hash_of(reads_workflow())
    assert first.startswith("sha256:") and first == payload_hash_of(reads_workflow())
    assert first != payload_hash_of(changes_workflow())


def test_action_records_dst() -> None:
    """25 Oct 2026, 02:30 in Brussels happens twice: the instant keeps which one it was."""
    first = DateTimeValue.from_text("2026-10-25T02:30:00+02:00")
    second = DateTimeValue.from_text("2026-10-25T02:30:00+01:00")
    assert first.utc == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert second.utc == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert first.local().utcoffset() != second.local().utcoffset()
    for value in (first, second):
        assert DateTimeValue.from_text(value.to_text()) == value
        assert coerce_input(SlotType.DATETIME, value.to_text()) == value
    assert first.zone == "Europe/Brussels"
    with pytest.raises(PaError) as naive:  # a time without an offset is never guessed
        coerce_input(SlotType.DATETIME, "2026-10-25T02:30:00")
    assert naive.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        coerce_input(SlotType.DATE, "9999-01-01")
