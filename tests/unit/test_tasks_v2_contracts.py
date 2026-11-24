"""Contract for tasks v2 (AD-37): obligation steps, the planner's typed answer, and the obligation
transitions `/wait` and `/resume` rely on. Pure records, no database. Every value is synthetic."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pa.core.ids import EventId, ObligationId, OwnerId, StepId
from pa.core.models import (
    ERASED_STEP_LABEL,
    MAX_PLANNED_STEPS,
    MAX_STEP_LABEL_CHARS,
    MAX_STEPS_PER_OBLIGATION,
    OBLIGATION_TRANSITIONS,
    ClosurePredicate,
    EvidenceRef,
    Obligation,
    ObligationKind,
    ObligationState,
    ObligationStep,
    PlannedStep,
    StepKind,
    StepOrigin,
    StepState,
    TaskPlan,
    TimeWindow,
    TransitionCommand,
    step_progress,
)
from pa.core.results import ErrorCategory, PaError

# 25 Oct 2026 02:30 CET: the second pass through the hour the clocks repeat in Brussels.
NOW = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
MIGRATION = (
    Path(__file__).resolve().parents[2] / "src/pa/db/migrations/038_obligation_steps.sql"
).read_text(encoding="utf-8")


def step(**changes: Any) -> ObligationStep:
    fields: dict[str, Any] = {
        "step_id": StepId("stp_1"),
        "owner_id": OwnerId("owner_a"),
        "obligation_id": ObligationId("obl_1"),
        "ordinal": 1,
        "kind": StepKind.BOOK,
        "state": StepState.TODO,
        "origin": StepOrigin.TEMPLATE,
        "obligation_revision": 1,
        "revision": 1,
        "created_at": NOW,
        "updated_at": NOW,
    }
    fields.update(changes)
    return ObligationStep.model_validate(fields)


def custom(label: str) -> ObligationStep:
    return step(kind=StepKind.CUSTOM, origin=StepOrigin.OWNER, label=label)


# --- vocabularies -------------------------------------------------------------------------------


def test_the_step_vocabularies_are_the_closed_lists_of_the_decision() -> None:
    assert [k.value for k in StepKind] == [
        "check_calendar",
        "research",
        "decide",
        "book",
        "pay",
        "submit",
        "reply",
        "confirm",
        "custom",
    ]
    assert [s.value for s in StepState] == ["todo", "done", "skipped"]
    assert [o.value for o in StepOrigin] == ["template", "planner", "owner"]


def _check_list(column: str) -> set[str]:
    found = re.search(rf"{column}\s+TEXT NOT NULL CHECK \({column} IN \(([^)]*)\)\)", MIGRATION)
    assert found is not None, column
    return set(re.findall(r"'([a-z_]+)'", found.group(1)))


def test_the_migration_checks_the_same_values_and_limits_as_the_records() -> None:
    assert _check_list("kind") == {k.value for k in StepKind}
    assert _check_list("state") == {s.value for s in StepState}
    assert _check_list("origin") == {o.value for o in StepOrigin}
    assert f"ordinal BETWEEN 1 AND {MAX_STEPS_PER_OBLIGATION}" in MIGRATION
    assert f"length(label) BETWEEN 1 AND {MAX_STEP_LABEL_CHARS}" in MIGRATION
    assert "due_offset_days BETWEEN -60 AND 0" in MIGRATION
    assert MIGRATION.count(f"'{ERASED_STEP_LABEL}'") == 2  # the redaction and its guard


# --- ObligationStep -----------------------------------------------------------------------------


def test_a_typed_step_has_no_text_and_a_custom_step_is_the_owners() -> None:
    assert step().label is None
    assert custom("Ask the landlord about the deposit").label is not None
    with pytest.raises(ValidationError, match="custom step has the owner's label"):
        step(kind=StepKind.BOOK, label="Book the cheapest one")
    with pytest.raises(ValidationError, match="custom step has the owner's label"):
        step(kind=StepKind.CUSTOM, origin=StepOrigin.OWNER)
    for origin in (StepOrigin.TEMPLATE, StepOrigin.PLANNER):
        with pytest.raises(ValidationError, match="only the owner writes a custom step"):
            step(kind=StepKind.CUSTOM, origin=origin, label="Model text")


@pytest.mark.parametrize(
    "label",
    [
        "",
        " leading space",
        "trailing space ",
        "two  spaces",
        "two\nlines",
        "a\ttab",
        "bell\x07",
        "x" * (MAX_STEP_LABEL_CHARS + 1),
    ],
)
def test_a_custom_label_is_one_clean_line(label: str) -> None:
    with pytest.raises(ValidationError):
        custom(label)


def test_a_custom_label_keeps_the_owners_words_and_the_erased_marker() -> None:
    assert custom("x" * MAX_STEP_LABEL_CHARS).label == "x" * MAX_STEP_LABEL_CHARS
    assert custom("Pagar a renda até sexta").label == "Pagar a renda até sexta"
    assert custom(ERASED_STEP_LABEL).label == ERASED_STEP_LABEL


@pytest.mark.parametrize("offset", [-60, -1, 0, None])
def test_a_due_offset_is_zero_to_sixty_days_before_the_due(offset: int | None) -> None:
    assert step(due_offset_days=offset).due_offset_days == offset


@pytest.mark.parametrize("offset", [-61, 1, True, 1.0, "-3"])
def test_a_due_offset_outside_the_band_or_not_an_integer_is_refused(offset: object) -> None:
    with pytest.raises(ValidationError):
        step(due_offset_days=offset)


@pytest.mark.parametrize(
    "changes",
    [
        {"ordinal": 0},
        {"ordinal": MAX_STEPS_PER_OBLIGATION + 1},
        {"revision": 0},
        {"obligation_revision": 0},
        {"updated_at": NOW - timedelta(microseconds=1)},
        {"created_at": datetime(2026, 10, 25, 2, 30)},  # noqa: DTZ001 - a naive time must fail
        {"note": "an unknown field"},
    ],
)
def test_a_step_refuses_impossible_values(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        step(**changes)


def test_progress_counts_done_over_the_steps_not_skipped() -> None:
    assert step_progress(()) == (0, 0)
    steps = [
        step(ordinal=1, state=StepState.DONE),
        step(ordinal=2, state=StepState.DONE),
        step(ordinal=3, state=StepState.TODO),
        step(ordinal=4, state=StepState.SKIPPED),
        step(ordinal=5, state=StepState.TODO),
    ]
    assert step_progress(steps) == (2, 4)
    assert step_progress([step(state=StepState.SKIPPED), step(state=StepState.SKIPPED)]) == (0, 0)


# --- the planner's answer -----------------------------------------------------------------------


def test_a_plan_is_parsed_from_the_models_json_and_names_kinds_only() -> None:
    text = (
        '{"steps": [{"kind": "check_calendar", "due_offset_days": -21},'
        ' {"kind": "book", "due_offset_days": null}]}'
    )
    plan = TaskPlan.model_validate_json(text)
    assert plan.steps == (
        PlannedStep(kind=StepKind.CHECK_CALENDAR, due_offset_days=-21),
        PlannedStep(kind=StepKind.BOOK, due_offset_days=None),
    )
    assert TaskPlan.model_validate_json('{"steps": []}').steps == ()


@pytest.mark.parametrize(
    "text",
    [
        '{"steps": [{"kind": "custom", "due_offset_days": null}]}',  # text needs the owner
        '{"steps": [{"kind": "book", "due_offset_days": 3}]}',  # after the due
        '{"steps": [{"kind": "book", "due_offset_days": -61}]}',
        '{"steps": [{"kind": "book"}]}',  # the offset is always written, null or a number
        '{"steps": [{"kind": "book", "due_offset_days": null, "label": "Book it"}]}',
        '{"steps": [], "owner_id": "owner_b"}',
        '{"steps": [{"kind": "send_money", "due_offset_days": null}]}',
    ],
)
def test_a_plan_with_text_an_unknown_kind_or_an_impossible_date_is_refused(text: str) -> None:
    with pytest.raises(ValidationError):
        TaskPlan.model_validate_json(text)


def test_a_plan_holds_at_most_six_steps() -> None:
    entry = {"kind": "research", "due_offset_days": None}
    assert len(TaskPlan.model_validate({"steps": [entry] * MAX_PLANNED_STEPS}).steps) == 6
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({"steps": [entry] * (MAX_PLANNED_STEPS + 1)})


def test_the_plan_schema_the_model_reads_offers_no_text_field_and_no_custom_kind() -> None:
    schema = TaskPlan.model_json_schema()
    item = schema["$defs"]["PlannedStep"]
    assert item["additionalProperties"] is False
    assert schema["additionalProperties"] is False
    assert set(item["properties"]) == {"kind", "due_offset_days"}
    assert set(item["required"]) == {"kind", "due_offset_days"}
    assert item["properties"]["kind"]["enum"] == [
        k.value for k in StepKind if k is not StepKind.CUSTOM
    ]
    assert schema["properties"]["steps"]["maxItems"] == MAX_PLANNED_STEPS


# --- the transitions /wait and /resume use ------------------------------------------------------


def obligation(state: ObligationState, revision: int = 3) -> Obligation:
    return Obligation(
        obligation_id=ObligationId("obl_1"),
        owner_id=OwnerId("owner_a"),
        creation_key="sha256:" + "a" * 64,
        kind=ObligationKind.TRAVEL,
        title="Christmas trip",
        state=state,
        due=TimeWindow(label="Natal", uncertain=True),
        tentative=False,
        evidence=(
            EvidenceRef(
                source_event_id=EventId("evt_1"),
                revision="1",
                provider_id="msg_1",
                span_start=0,
                span_end=5,
                observed_at=NOW,
            ),
        ),
        revision=revision,
        closure=ClosurePredicate.BOOKING_CONFIRMATION,
        created_at=NOW,
        updated_at=NOW,
    )


def move(state: ObligationState, to: ObligationState, expected: int = 3) -> Obligation:
    return obligation(state).transitioned(
        TransitionCommand(
            obligation_id=ObligationId("obl_1"),
            expected_revision=expected,
            to_state=to,
            reason="owner_waiting",
            requested_at=NOW,
        )
    )


def test_waiting_external_is_reachable_and_left_as_the_owner_commands_need() -> None:
    allowed = OBLIGATION_TRANSITIONS
    assert ObligationState.WAITING_EXTERNAL in allowed[ObligationState.ACTIVE]
    assert ObligationState.WAITING_EXTERNAL in allowed[ObligationState.WAITING_USER]
    assert ObligationState.ACTIVE in allowed[ObligationState.WAITING_EXTERNAL]
    # A suggestion is accepted first: /wait does not skip the owner's decision.
    assert ObligationState.WAITING_EXTERNAL not in allowed[ObligationState.PROPOSED]
    waiting = move(ObligationState.ACTIVE, ObligationState.WAITING_EXTERNAL)
    assert (waiting.state, waiting.revision, waiting.receipt_id) == (
        ObligationState.WAITING_EXTERNAL,
        4,
        None,
    )
    resumed = waiting.transitioned(
        TransitionCommand(
            obligation_id=ObligationId("obl_1"),
            expected_revision=4,
            to_state=ObligationState.ACTIVE,
            reason="owner_resumed",
            requested_at=NOW,
        )
    )
    assert (resumed.state, resumed.revision) == (ObligationState.ACTIVE, 5)


def test_a_wait_on_a_stale_revision_or_a_proposed_task_is_a_typed_error() -> None:
    with pytest.raises(PaError) as stale:
        move(ObligationState.ACTIVE, ObligationState.WAITING_EXTERNAL, expected=2)
    assert stale.value.category is ErrorCategory.STALE_REVISION
    with pytest.raises(PaError) as proposed:
        move(ObligationState.PROPOSED, ObligationState.WAITING_EXTERNAL)
    assert proposed.value.category is ErrorCategory.INVALID_INPUT
