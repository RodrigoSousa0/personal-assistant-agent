"""Which traces may become a draft (AD-35 section 3.2, D7.6b). Pure: structure only, no model,
no store, no clock of its own (the caller passes `now`).

The trace is judged on its clean prefix: the calls up to and including the first one that read
third-party text. What the turn did after that read never survives, so a write after a read is
cut with it and a held or refused write there does not condemn the read before it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pa.action_workflows.tracing import (
    CHANGES,
    FLIGHT_SEARCH,
    OFFERS,
    SITE_READ,
    SKILL,
    WORKFLOW,
)
from pa.core.action_workflows import (
    ActionTrace,
    ReceiptOutcome,
    ResultKind,
    SkipReason,
    StepTool,
    TracedCall,
)

# How long a trace waits for the owner to undo or decline what it did (AD-35 section 3.2).
CORRECTION_WAIT = timedelta(minutes=10)
_LEARNABLE = frozenset({*(t.value for t in StepTool), SKILL, OFFERS, FLIGHT_SEARCH, SITE_READ})
_ERROR = "error:"


class AdmitStatus(StrEnum):
    ADMITTED = "admitted"
    SKIPPED = "skipped"
    PENDING = "pending"


@dataclass(frozen=True, slots=True)
class Admission:
    status: AdmitStatus
    skip_reason: SkipReason | None = None
    prefix_end: int = 0  # how many calls from the start are kept


def _skip(reason: SkipReason) -> Admission:
    return Admission(AdmitStatus.SKIPPED, reason)


def clean_prefix(calls: tuple[TracedCall, ...]) -> int:
    """The number of leading calls up to and including the first that read third-party text."""
    for i, call in enumerate(calls):
        if call.tainted_after:
            return i + 1
    return len(calls)


def _judge(call: TracedCall) -> SkipReason | None:
    if call.tool not in _LEARNABLE:
        return SkipReason.UNLEARNABLE_TOOL
    if call.outcome.startswith(_ERROR) or call.result_kind is ResultKind.ERROR:
        return SkipReason.TOOL_ERROR
    if call.outcome == ReceiptOutcome.UNKNOWN.value:
        return SkipReason.UNKNOWN_RECEIPT
    if call.tool in CHANGES and not (
        call.result_kind is ResultKind.RECEIPT and call.outcome == ReceiptOutcome.CONFIRMED.value
    ):
        return SkipReason.UNCONFIRMED_CHANGE
    return None


def admit(trace: ActionTrace, now: datetime, *, corrected: bool = False) -> Admission:
    """`corrected` is the owner's undo or declined held item on this turn's notices, read by the
    caller from structure (never from wording). A trace younger than `CORRECTION_WAIT` stays
    pending so that a correction has time to arrive."""
    if any(c.tool == WORKFLOW for c in trace.calls):
        return _skip(SkipReason.RAN_WORKFLOW)  # a replay is never learned again as a new action
    if not trace.answered:
        return _skip(SkipReason.NOT_ANSWERED)
    if not trace.calls or trace.calls[0].tainted_before:
        return _skip(SkipReason.TAINTED_TURN)
    end = clean_prefix(trace.calls)
    kept = trace.calls[:end]
    if all(c.tool == SKILL for c in kept):
        return _skip(SkipReason.NO_CLEAN_PREFIX)
    for call in kept:
        reason = _judge(call)
        if reason is not None:
            return _skip(reason)
    if corrected:
        return _skip(SkipReason.OWNER_CORRECTED)
    if now - trace.at < CORRECTION_WAIT:
        return Admission(AdmitStatus.PENDING)
    return Admission(AdmitStatus.ADMITTED, prefix_end=end)
