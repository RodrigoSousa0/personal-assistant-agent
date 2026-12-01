"""D7.6a review fixes landed with D7.6b (F1 to F7): each has its test here. Synthetic data only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from pa.action_workflows.traces import SqliteActionTraceStore
from pa.core.action_workflows import (
    ActionTrace,
    ActionWorkflowState,
    BindingClass,
    ResultKind,
    SkipReason,
    SlotType,
    TracedArg,
    TracedCall,
    TraceStatus,
    coerce_input,
)
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from tests.action_workflow_support import (
    OTHER,
    World,
    changes_workflow,
    reads_workflow,
    trace_of,
)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    built = World(tmp_path)
    yield built
    built.store.close()


def erase(world: World, event: str) -> None:
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event,))


def test_f3_a_source_that_is_not_an_event_of_this_owner_is_refused(world: World) -> None:
    wf = reads_workflow()
    with pytest.raises(PaError) as unknown:  # an event ID that does not exist
        world.workflows.create_draft(world.ctx, wf, wf.source_trace_id, ["event:evt_missing"])
    assert unknown.value.category is ErrorCategory.STALE_REVISION
    world.event(OTHER, "evt_theirs")
    with pytest.raises(PaError) as theirs:  # an event that exists, but is another owner's
        world.workflows.create_draft(world.ctx, wf, wf.source_trace_id, ["event:evt_theirs"])
    assert theirs.value.category is ErrorCategory.STALE_REVISION
    with pytest.raises(PaError) as trace:  # a trace of a message that was never stored
        SqliteActionTraceStore(world.store, world.clock).record(  # the world seeds; this does not
            world.ctx, trace_of(event="evt_missing")
        )
    assert trace.value.category is ErrorCategory.STALE_REVISION
    assert world.draft(wf).state is ActionWorkflowState.DRAFT  # a real event of the owner passes


def test_f1_a_call_made_after_third_party_text_keeps_no_value() -> None:
    clean = TracedArg(name="q", binding_class=BindingClass.INPUT_TEXT, value="landlord")
    assert TracedCall(index=0, tool="search", args=(clean,), result_kind=ResultKind.ITEMS)
    with pytest.raises(ValidationError):
        TracedCall(
            index=0, tool="search", args=(clean,), result_kind=ResultKind.ITEMS, tainted_before=True
        )
    blank = TracedArg(name="q", binding_class=BindingClass.INPUT_TEXT)
    assert TracedCall(
        index=0, tool="search", args=(blank,), result_kind=ResultKind.ITEMS, tainted_before=True
    )


@pytest.mark.parametrize("status", [TraceStatus.SKIPPED, TraceStatus.DRAFTED])
def test_f1_a_settled_trace_keeps_no_argument_value(world: World, status: TraceStatus) -> None:
    """Skipped: blanked when it settles. Drafted: it keeps the values for the check, and is
    blanked once the check has decided its draft."""
    call = TracedCall(
        index=0,
        tool="search",
        args=(TracedArg(name="q", binding_class=BindingClass.INPUT_TEXT, value="landlord"),),
        result_kind=ResultKind.ITEMS,
    )
    trace = ActionTrace(
        **{**trace_of().model_dump(), "calls": (call,), "interface": OwnerInterface.TELEGRAM}
    )
    assert world.traces.record(world.ctx, trace)
    assert world.traces.pending(world.ctx)[0].calls[0].args[0].value == "landlord"
    shape = "sha256:" + "a" * 64
    reason = SkipReason.DUPLICATE_SHAPE if status is TraceStatus.SKIPPED else None
    assert world.traces.mark(world.ctx, trace.trace_id, status, reason, shape)
    settled = world.traces.get(world.ctx, trace.trace_id)
    assert settled is not None
    if status is TraceStatus.DRAFTED:
        assert settled.calls[0].args[0].value == "landlord"  # still there for the check
        assert world.traces.blank(world.ctx, trace.trace_id)  # the check decided
        settled = world.traces.get(world.ctx, trace.trace_id)
        assert settled is not None
    assert settled.calls[0].args[0].value is None
    with world.store.db.reader() as conn:  # and not in the stored row either
        text = conn.execute("SELECT trace_json FROM action_traces").fetchone()[0]
    assert "landlord" not in text


def test_f2_a_workflow_goes_with_the_message_of_its_trace_even_if_the_caller_left_it_out(
    world: World,
) -> None:
    assert world.traces.record(world.ctx, trace_of(event="evt_trace"))
    unrelated = world.event(world.ctx.owner_id, "evt_unrelated")
    wf = reads_workflow()
    world.workflows.create_draft(world.ctx, wf, wf.source_trace_id, [f"event:{unrelated}"])
    erase(world, "evt_trace")
    assert world.workflows.get(world.ctx, wf.workflow_id) is None
    # a new version is bound to the trace's message the same way
    assert world.traces.record(world.ctx, trace_of("atr_two", "turn_2", "evt_trace2"))
    other = changes_workflow(trace_id="atr_two")
    world.workflows.create_draft(world.ctx, other, "atr_two", [f"event:{unrelated}"])
    erase(world, "evt_trace2")
    assert world.workflows.get(world.ctx, other.workflow_id) is None


def test_f4_a_corrupt_row_is_skipped_and_logged_by_class(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    good, bad = reads_workflow(), changes_workflow()
    world.draft(good)
    world.draft(bad, event="evt_2")
    with world.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER action_workflows_identity_immutable")
        conn.execute(
            "UPDATE action_workflows SET payload_hash = ? WHERE workflow_id = ?",
            ("sha256:" + "0" * 64, bad.workflow_id),
        )
    with caplog.at_level(logging.WARNING):
        listed = world.workflows.list(world.ctx)
        active = world.workflows.list_active(world.ctx)
    assert [s.workflow.workflow_id for s in listed] == [good.workflow_id] and active == ()
    assert "PaError" in caplog.text and bad.workflow_id not in caplog.text


@pytest.mark.parametrize("raw", ["²", "--5", "+-5", "9" * 5000, "٣", "1e3", "", " ", "1 2"])
def test_f6_an_odd_number_is_invalid_input_never_a_bare_value_error(raw: str) -> None:
    with pytest.raises(PaError) as refused:
        coerce_input(SlotType.INT, raw)
    assert refused.value.category is ErrorCategory.INVALID_INPUT


def test_f6_signed_and_padded_numbers_still_pass() -> None:
    assert [coerce_input(SlotType.INT, t) for t in ("5", " -5 ", "+7", 3)] == [5, -5, 7, 3]


def test_f7_a_history_reason_is_a_code_never_free_text(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    digest = world.hash_of(wf)
    for reason in ("the owner said this: hello", "Upper", "", "x" * 41, "with-dash"):
        with pytest.raises(PaError) as refused:
            world.workflows.set_state(
                world.ctx, wf.workflow_id, 1, ActionWorkflowState.CHECKED, digest, reason=reason
            )
        assert refused.value.category is ErrorCategory.INVALID_INPUT
    moved = world.workflows.set_state(
        world.ctx, wf.workflow_id, 1, ActionWorkflowState.CHECKED, digest, reason="dry_run_passed"
    )
    assert moved.state is ActionWorkflowState.CHECKED


def test_f1_a_drafted_trace_that_still_holds_its_values_goes_with_its_erased_source(
    world: World,
) -> None:
    call = TracedCall(
        index=0,
        tool="search",
        args=(TracedArg(name="q", binding_class=BindingClass.INPUT_TEXT, value="landlord"),),
        result_kind=ResultKind.ITEMS,
    )
    trace = ActionTrace(**{**trace_of(event="evt_drafted").model_dump(), "calls": (call,)})
    assert world.traces.record(world.ctx, trace)
    shape = "sha256:" + "a" * 64
    assert world.traces.mark(world.ctx, trace.trace_id, TraceStatus.DRAFTED, None, shape)

    erase(world, "evt_drafted")

    assert world.traces.get(world.ctx, trace.trace_id) is None
