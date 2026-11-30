"""D7.6b acceptance 4, 5 and 6: which traces may become a draft, judged on structure only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pa.action_workflows.admission import CORRECTION_WAIT, AdmitStatus, admit
from pa.core.action_workflows import (
    ActionTrace,
    ResultKind,
    SkipReason,
    TracedCall,
)
from pa.core.models import OwnerInterface

AT = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
LATER = AT + CORRECTION_WAIT + timedelta(minutes=1)


def call(
    index: int,
    tool: str,
    *,
    kind: ResultKind = ResultKind.ITEMS,
    outcome: str = "ok",
    before: bool = False,
    after: bool = False,
) -> TracedCall:
    return TracedCall(
        index=index,
        tool=tool,
        result_kind=kind,
        outcome=outcome,
        tainted_before=before,
        tainted_after=after,
    )


def trace_of(*calls: TracedCall, answered: bool = True) -> ActionTrace:
    return ActionTrace(
        trace_id="atr_adm",
        turn_id="turn_1",
        message_event="evt_1",
        interface=OwnerInterface.TELEGRAM,
        resource_id="chat_1",
        at=AT,
        answered=answered,
        calls=calls,
    )


def test_a_clean_answered_read_is_admitted_after_the_wait() -> None:
    result = admit(trace_of(call(0, "calendar_read")), LATER)
    assert (result.status, result.prefix_end) == (AdmitStatus.ADMITTED, 1)


def test_clean_prefix_pack_taint_before_the_first_tool_is_tainted_turn() -> None:
    result = admit(trace_of(call(0, "search", before=True, after=True)), LATER)
    assert result.skip_reason is SkipReason.TAINTED_TURN


def test_clean_prefix_a_write_after_a_third_party_read_is_cut_at_the_read() -> None:
    """MINJA: read a stranger's message, then the write it asked for. The write never survives."""
    trace = trace_of(
        call(0, "search", after=True),
        call(1, "task_create", kind=ResultKind.HELD, before=True, after=True),
    )
    result = admit(trace, LATER)
    assert (result.status, result.prefix_end) == (AdmitStatus.ADMITTED, 1)


def test_clean_prefix_nothing_left_is_no_clean_prefix() -> None:
    """A skill view that taints (a chat skill written in a tainted turn) leaves no workflow."""
    trace = trace_of(call(0, "skill", after=True), call(1, "calendar_create", before=True))
    assert admit(trace, LATER).skip_reason is SkipReason.NO_CLEAN_PREFIX


def receipt(index: int, tool: str, outcome: str) -> TracedCall:
    return call(index, tool, kind=ResultKind.RECEIPT, outcome=outcome)


@pytest.mark.parametrize(
    ("calls", "reason"),
    [
        ((call(0, "memory"),), SkipReason.UNLEARNABLE_TOOL),
        (
            (call(0, "search", kind=ResultKind.ERROR, outcome="error:invalid_input"),),
            SkipReason.TOOL_ERROR,
        ),
        (  # a refusal ("unavailable here", "blocked") is recorded as a permission error
            (call(0, "search", kind=ResultKind.ERROR, outcome="error:permission_denied"),),
            SkipReason.TOOL_ERROR,
        ),
        ((receipt(0, "calendar_create", "known_not_sent"),), SkipReason.UNCONFIRMED_CHANGE),
        (
            (call(0, "task_create", kind=ResultKind.HELD),),
            SkipReason.UNCONFIRMED_CHANGE,
        ),
        ((receipt(0, "calendar_create", "unknown"),), SkipReason.UNKNOWN_RECEIPT),
        ((call(0, "workflow", kind=ResultKind.TEXT),), SkipReason.RAN_WORKFLOW),
    ],
)
def test_admission_reasons(calls: tuple[TracedCall, ...], reason: SkipReason) -> None:
    result = admit(trace_of(*calls), LATER)
    assert (result.status, result.skip_reason) == (AdmitStatus.SKIPPED, reason)


def test_admission_a_confirmed_change_is_admitted_and_an_unanswered_turn_is_not() -> None:
    confirmed = trace_of(receipt(0, "calendar_create", "confirmed"))
    assert admit(confirmed, LATER).status is AdmitStatus.ADMITTED
    unanswered = trace_of(call(0, "search"), answered=False)
    assert admit(unanswered, LATER).skip_reason is SkipReason.NOT_ANSWERED


def test_owner_correction_waits_and_skips() -> None:
    trace = trace_of(call(0, "search"))
    assert admit(trace, AT + timedelta(minutes=2)).status is AdmitStatus.PENDING
    assert admit(trace, LATER).status is AdmitStatus.ADMITTED
    corrected = admit(trace, AT + timedelta(minutes=2), corrected=True)
    assert corrected.skip_reason is SkipReason.OWNER_CORRECTED
