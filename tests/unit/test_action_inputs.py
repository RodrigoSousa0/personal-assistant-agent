"""D7.6c acceptance 3: a workflow's inputs are typed by code the way the direct tools type them,
including the dates a model or a stranger could make overflow and the repeated hour of the
autumn clock change (25 Oct 2026, 03:00 to 02:00 in Brussels)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from tests.action_workflow_support import reads_workflow

from pa.action_workflows.invoker import typed_inputs
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionWorkflow,
    DateTimeValue,
    EffectClass,
    InputRef,
    InputSlot,
    SlotType,
    StepTool,
)
from pa.core.results import ErrorCategory, PaError

SENT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)

WORKFLOW = ActionWorkflow(
    workflow_id="aw_inputs",
    version=1,
    name="block-time",
    use_when="the owner asks for a block of study time",
    inputs=(
        InputSlot(name="day", type=SlotType.DATE),
        InputSlot(name="title", type=SlotType.TEXT),
        InputSlot(name="when", type=SlotType.DATETIME),
        InputSlot(name="minutes", type=SlotType.INT, required=False),
    ),
    steps=(
        ActionStep(
            index=0,
            kind=ActionStepKind.CALL,
            tool=StepTool.CALENDAR_READ,
            args={"day": InputRef(name="day")},
        ),
        ActionStep(
            index=1,
            kind=ActionStepKind.CHANGE,
            tool=StepTool.CALENDAR_CREATE,
            args={
                "title": InputRef(name="title"),
                "start": InputRef(name="when"),
                "minutes": InputRef(name="minutes"),
            },
        ),
    ),
    effect_class=EffectClass.CHANGES,
    shape_hash=reads_workflow().shape_hash,
    source_trace_id="atr_inputs",
)
GOOD = {"day": "2026-10-26", "title": "Study", "when": "2026-10-26T15:00+01:00"}


def refused(**changes: object) -> ErrorCategory:
    raw = {**GOOD, **changes}
    with pytest.raises(PaError) as failed:
        typed_inputs(WORKFLOW, {k: v for k, v in raw.items() if v is not None}, SENT)
    return failed.value.category


def test_inputs_a_valid_set_is_typed() -> None:
    typed = typed_inputs(WORKFLOW, {**GOOD, "minutes": 45}, SENT)

    assert typed["day"] == date(2026, 10, 26)
    assert typed["minutes"] == 45 and typed["title"] == "Study"
    assert isinstance(typed["when"], DateTimeValue)
    assert typed["when"].utc == datetime(2026, 10, 26, 14, 0, tzinfo=UTC)


@pytest.mark.parametrize("day", ["0001-01-01", "9999-12-31", "1899-12-31", "not a day"])
def test_inputs_a_date_outside_the_band_is_invalid_input_not_an_overflow(day: str) -> None:
    assert refused(day=day) is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("when", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_inputs_a_time_at_the_edge_of_the_calendar_is_invalid_input(when: str) -> None:
    assert refused(when=when) is ErrorCategory.INVALID_INPUT


def test_inputs_text_over_the_cap_a_missing_required_input_and_a_stray_input_are_refused() -> None:
    assert refused(title="x" * 201) is ErrorCategory.INVALID_INPUT
    assert refused(title="") is ErrorCategory.INVALID_INPUT
    assert refused(title=None) is ErrorCategory.INVALID_INPUT
    assert refused(url="https://elsewhere.example") is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("minutes", [True, 10**12, "soon", 1.5])
def test_inputs_a_number_is_a_whole_number_within_range(minutes: object) -> None:
    assert refused(minutes=minutes) is ErrorCategory.INVALID_INPUT


def test_inputs_a_date_must_be_text_not_a_number() -> None:
    assert refused(day=20261026) is ErrorCategory.INVALID_INPUT


def test_inputs_the_repeated_hour_without_an_offset_is_ambiguous() -> None:
    """25 Oct 2026 02:30 happens twice in Brussels: asking which one is the direct tool's answer."""
    assert refused(when="2026-10-25T02:30") is ErrorCategory.AMBIGUOUS


def test_inputs_the_repeated_hour_with_an_offset_is_the_one_named() -> None:
    first = typed_inputs(WORKFLOW, {**GOOD, "when": "2026-10-25T02:30+02:00"}, SENT)["when"]
    second = typed_inputs(WORKFLOW, {**GOOD, "when": "2026-10-25T02:30+01:00"}, SENT)["when"]

    assert isinstance(first, DateTimeValue) and isinstance(second, DateTimeValue)
    assert (first.utc.hour, second.utc.hour) == (0, 1)  # an hour apart, both 02:30 on the wall
    assert (second.utc - first.utc).total_seconds() == 3600


def test_inputs_a_time_in_the_skipped_hour_is_invalid_input() -> None:
    """29 Mar 2026 02:30 does not exist in Brussels."""
    assert refused(when="2026-03-29T02:30") is ErrorCategory.INVALID_INPUT


def test_inputs_words_resolve_against_the_message_time_not_processing_time() -> None:
    """'Friday 15:00' in a message of Tuesday 20 Oct is the 23rd."""
    typed = typed_inputs(WORKFLOW, {**GOOD, "when": "Friday 15:00"}, SENT)["when"]
    assert isinstance(typed, DateTimeValue)
    assert typed.local().date() == date(2026, 10, 23)


def test_inputs_the_tracers_own_time_text_keeps_its_instant_and_zone() -> None:
    """A recorded value is `<instant>Z@<zone>`; the owner's typed text still goes through the
    direct tool's parser, so words like "@ 15:00" are not mistaken for it."""
    typed = typed_inputs(WORKFLOW, {**GOOD, "when": "2026-11-30T14:00:00Z@Europe/Brussels"}, SENT)
    when = typed["when"]
    assert isinstance(when, DateTimeValue)
    assert (when.utc.hour, when.zone) == (14, "Europe/Brussels")
    assert refused(when="2026-11-30T14:00:00Z@Not/AZone") is ErrorCategory.INVALID_INPUT
    words = typed_inputs(WORKFLOW, {**GOOD, "when": "Friday @ 15:00"}, SENT)["when"]
    assert isinstance(words, DateTimeValue) and words.local().date() == date(2026, 10, 23)
