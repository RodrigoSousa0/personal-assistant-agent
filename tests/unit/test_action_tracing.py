"""D7.6b acceptance 4 and 7 (the recording side): binding classes come from structure, the clean
prefix needs the taint of each call, and a refused call is never left out of the trace."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pa.action_workflows import tracing
from pa.agents.chat_state import AliasEntry, TurnState
from pa.core.action_workflows import BindingClass, DateTimeValue, ResultKind, TracedCall
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError

SENT = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)  # a Monday, 10:00 in Brussels


def deps_for(message: str) -> Any:
    state = TurnState("turn_1", "msg_1", SENT)
    return cast(Any, SimpleNamespace(message=message, state=state))


def record(
    deps: Any, tool: str, args: dict[str, object], result: str = "ok: done", category=None
) -> TracedCall:
    tracing.record_call(deps, tool, args, result, category)
    return deps.state.calls[-1]


def classes(call: TracedCall) -> dict[str, BindingClass]:
    return {a.name: a.binding_class for a in call.args}


def test_distil_classification_date_text_and_choice_come_from_the_message() -> None:
    deps = deps_for("what is on tomorrow, and find the landlord mail")
    read = record(deps, "calendar_read", {"day": "2026-12-01", "days": 7})
    # "tomorrow" resolved by the deterministic resolver against the message's own time
    assert classes(read) == {"day": BindingClass.INPUT_DATE, "days": BindingClass.CONST}
    found = record(deps, "search", {"q": "landlord", "s": "messages"})
    assert classes(found) == {"q": BindingClass.INPUT_TEXT, "scope": BindingClass.CONST}
    assert [a.value for a in found.args] == ["landlord", "messages"]


def test_distil_classification_a_literal_not_in_the_message_is_a_constant() -> None:
    call = record(deps_for("check my day"), "calendar_read", {"day": "2026-12-24", "days": 1})
    assert classes(call)["day"] is BindingClass.CONST


def test_distil_classification_an_alias_an_earlier_result_offered_is_a_result_id() -> None:
    deps = deps_for("move the dentist to 2026-12-04T15:00:00+01:00")
    deps.state.aliases["E1"] = AliasEntry("event:evt_a", "a dentist")
    shown = "calendar 2026-12-04..2026-12-04: 1 events\nE1 2026-12-04 15:00 a dentist"
    record(deps, "calendar_read", {"day": "2026-12-04", "days": 1}, shown)
    move = record(deps, "calendar_move", {"ev": "E1", "s": "2026-12-04T15:00:00+01:00"})
    assert classes(move) == {
        "event": BindingClass.RESULT_ID,
        "start": BindingClass.INPUT_DATETIME,
    }
    # An alias nobody offered (the pack, or an invention) is not an ID a workflow may bind.
    invented = record(deps, "calendar_delete", {"ev": "E9"})
    assert classes(invented) == {"event": BindingClass.UNCLASSIFIED}


def test_a_pack_alias_is_never_credited_to_a_call_that_did_not_show_it() -> None:
    """The pack shows E1 before any tool runs. A read whose result does not show it did not offer
    it, so a write that uses it binds to nothing (`unclassified`, the draft is dropped)."""
    deps = deps_for("delete the dentist")
    deps.state.aliases["E1"] = AliasEntry("event:evt_pack", "from the pack")
    read = record(deps, "calendar_read", {"day": "2026-12-04", "days": 1}, "calendar: 0 events")
    assert read.offered_ids == ()
    delete = record(deps, "calendar_delete", {"ev": "E1"})
    assert classes(delete) == {"event": BindingClass.UNCLASSIFIED}


def test_aliases_a_later_call_makes_are_offered_by_that_call_only() -> None:
    deps = deps_for("add a task")
    first = record(deps, "search", {"q": "task"}, "no hits")
    deps.state.aliases["T1"] = AliasEntry("obligation:ob_1", "a task")
    second = record(deps, "task_create", {"t": "task"}, "ok: task T1 created")
    assert (first.offered_ids, second.offered_ids) == ((), ("T1",))


def test_distil_dst_an_ambiguous_wall_time_keeps_the_instant_and_the_zone() -> None:
    """25 Oct 2026 02:30 happens twice in Brussels. The model gave +01:00; the owner's words name
    that wall minute, so it is an input, and the value kept is aware UTC with the source zone."""
    deps = deps_for("add dentist on 25 Oct 2026, 02:30")
    call = record(deps, "calendar_create", {"t": "dentist", "s": "2026-10-25T02:30:00+01:00"})
    start = next(a for a in call.args if a.name == "start")
    assert start.binding_class is BindingClass.INPUT_DATETIME
    value = DateTimeValue.from_text(start.value or "")
    assert (value.utc, value.zone) == (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), "Europe/Brussels")
    assert start.value == "2026-10-25T01:30:00Z@Europe/Brussels"


def test_a_value_is_not_kept_after_third_party_text() -> None:
    deps = deps_for("find the landlord mail")
    deps.state.taint("an earlier reply from a tainted turn is replayed", inherited=True)
    deps.state.pack_tainted = deps.state.tainted  # as the chat agent sets it after the pack
    call = record(deps, "search", {"q": "landlord", "s": "messages"})
    assert call.tainted_before and all(a.value is None for a in call.args)


def test_a_constant_cannot_be_distilled_from_text_of_a_note_the_turn_showed() -> None:
    """The note may be forgotten later; a title copied from it must not survive as a constant."""
    from pa.action_workflows.distil import DraftSpec, NeedsLabel, distil
    from pa.core.action_workflows import ConstValue

    deps = deps_for("put it in my calendar")
    deps.state.supply("note:nt_1")
    call = record(
        deps, "calendar_create", {"t": "Dinner at the Alma bistro", "s": "2026-12-05T19:00:00Z"}
    )
    assert all(a.value is None for a in call.args)
    trace = tracing.build_trace(
        "owner",
        deps.state,
        (call,),
        message_event="evt_1",
        interface=OwnerInterface.TERMINAL,
        resource_id="chat_1",
        answered=True,
    )
    try:
        spec = distil(trace, 1)
    except PaError:  # a constant that is no longer kept drops the draft
        return
    assert isinstance(spec, NeedsLabel) or (
        isinstance(spec, DraftSpec)
        and not any(
            isinstance(v, ConstValue) and "Alma" in str(v.value)
            for step in spec.steps
            for v in step.args.values()
        )
    )


def test_a_forgotten_note_still_blanks_the_values_of_its_turn() -> None:
    deps = deps_for("put it in my calendar")
    deps.state.supply("note:nt_1")
    deps.state.unsupply("note:nt_1")  # the note was deleted later in the same turn
    call = record(deps, "calendar_create", {"t": "Dinner at the Alma bistro"})
    assert all(a.value is None for a in call.args)


def test_an_unclassified_value_of_a_noted_turn_keeps_no_text_and_is_never_labelled() -> None:
    from pa.action_workflows.distil import distil

    deps = deps_for("what is on")
    deps.state.supply("note:nt_1")
    call = record(deps, "calendar_read", {"day": "the day the note names"})
    assert [(a.binding_class, a.value) for a in call.args] == [(BindingClass.UNCLASSIFIED, None)]
    trace = tracing.build_trace(
        "owner",
        deps.state,
        (call,),
        message_event="evt_1",
        interface=OwnerInterface.TERMINAL,
        resource_id="chat_1",
        answered=True,
    )
    with pytest.raises(PaError):  # no NeedsLabel: the labeller is not asked about nothing
        distil(trace, 1)


def test_a_turn_without_a_note_still_keeps_owner_typed_values() -> None:
    call = record(deps_for("find the landlord mail"), "search", {"q": "landlord", "s": "messages"})
    assert [a.value for a in call.args] == ["landlord", "messages"]


def test_a_pack_that_taints_directly_with_one_reason_still_taints_the_first_call() -> None:
    """A pack section that taints without inheriting (one direct reason) once looked like the first
    tool's own taint. `pack_tainted` is read before any tool, so it cannot be mistaken for one."""
    deps = deps_for("find the landlord mail")
    deps.state.taint("a pack section that read third-party text")  # direct, one reason
    deps.state.pack_tainted = deps.state.tainted
    call = record(deps, "search", {"q": "landlord", "s": "messages"})
    assert (call.tainted_before, call.tainted_after) == (True, True)
    assert all(a.value is None for a in call.args)


def test_a_call_that_taints_by_itself_is_still_a_clean_prefix_of_one() -> None:
    deps = deps_for("find the landlord mail")
    state = deps.state

    def taint_in_body() -> None:
        state.taint("search (messages) returned third-party text")

    taint_in_body()  # the body ran before `guarded` records
    first = record(deps, "search", {"q": "landlord", "s": "messages"})
    assert (first.tainted_before, first.tainted_after) == (False, True)
    second = record(deps, "task_create", {"t": "pay rent"}, result="needs_confirmation: x")
    assert (second.tainted_before, second.tainted_after) == (True, True)
    assert second.result_kind is ResultKind.HELD


@pytest.mark.parametrize(
    ("tool", "result", "category", "kind", "outcome"),
    [
        ("calendar_create", "ok: done", None, ResultKind.RECEIPT, "confirmed"),
        ("calendar_create", "x", "known_not_sent", ResultKind.RECEIPT, "known_not_sent"),
        ("calendar_create", "x", "unknown_after_dispatch", ResultKind.RECEIPT, "unknown"),
        (
            "calendar_create",
            "unavailable here: nothing",
            None,
            ResultKind.ERROR,
            "error:permission_denied",
        ),
        ("calendar_read", "calendar ...", None, ResultKind.ITEMS, "ok"),
        ("search", "x", "invalid_input", ResultKind.ERROR, "error:invalid_input"),
    ],
)
def test_outcomes_are_read_from_the_category_and_the_code_written_line(
    tool: str, result: str, category: str | None, kind: ResultKind, outcome: str
) -> None:
    assert tracing.outcome_of(tool, result, category) == (kind, outcome)


def test_a_refused_call_is_put_back_in_its_place() -> None:
    """`guarded` returns before `record_call` for a blocked or unavailable tool (F10)."""
    deps = deps_for("find mail")
    state = deps.state
    state.trace("search", None)
    record(deps, "search", {"q": "mail"})
    state.trace("calendar_create", "unavailable_here")
    state.trace("calendar_create", "blocked")
    state.tool_calls = 3
    calls = tracing.turn_calls(state)
    assert [c.tool for c in calls] == ["search", "calendar_create", "calendar_create"]
    assert [c.outcome for c in calls[1:]] == ["error:permission_denied"] * 2
    assert [c.index for c in calls] == [0, 1, 2]


def test_a_call_that_raised_something_else_is_one_unrecorded_error() -> None:
    state = deps_for("x").state
    state.tool_calls = 1  # `guarded` counted it, then the body raised a non-PaError
    (call,) = tracing.turn_calls(state)
    assert call.tool == "unrecorded" and call.result_kind is ResultKind.ERROR


def test_a_typed_refusal_error_category_is_kept() -> None:
    deps = deps_for("x")
    call = record(
        deps, "calendar_read", {"day": "2026-12-01"}, "error: x", ErrorCategory.RATE_LIMITED.value
    )
    assert call.outcome == "error:rate_limited"
