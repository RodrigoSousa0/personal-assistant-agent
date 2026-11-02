"""The lines code writes about what an effect did (D4.17a, AD-30 section 5 and 11.6).

The chat agent never says an action happened: the line under its reply is the record, and it is
built from the stored payload and the dispatch outcome, not from model state. The lines are
language-neutral on purpose (ISO dates, 24-hour times, the zone name, a typed reason), so the same
line serves every language:

    Added: Dentist · 2026-11-07 15:00 to 16:00 (Europe/Brussels)
    Moved: 2026-11-07 15:00 to 16:00 (Europe/Brussels)
    Deleted: Dentist · 2026-11-07 15:00 (Europe/Brussels)
    Unknown: check Google Calendar · not retried
    Not done: needs confirmation

A tap on a confirmation button uses them to answer the owner (`tap_handler`); the chat tools of
D4.17b use the same functions for a direct write, so the two transports cannot word one result
two ways.
"""

from __future__ import annotations

from datetime import datetime

from pa.actions.calendar_events import (
    format_event_time,
    parse_create,
    render_delete_receipt,
)
from pa.core.clock import OWNER_TIMEZONE, ensure_utc, to_owner_local
from pa.core.models import ActionPayload, CapabilityId, DispatchOutcome
from pa.core.results import ErrorCategory, PaError

EN_DASH = "\u2013"
UNKNOWN_LINE = "Unknown: check Google Calendar · not retried"
NEEDS_CONFIRMATION_REASON = "needs confirmation"
# The change was confirmed and is being sent by another pass (the supervisor claimed it first).
IN_PROGRESS_LINE = "In progress: the change is being sent"
# The task a button belongs to changed after the notice was sent, so the button is out of date.
TASK_CHANGED_LINE = "Not done: stale_revision (the task changed; send /tasks)"


def not_done(reason: str) -> str:
    """`Not done: <typed reason>`. The reason is an error category value or a fixed phrase of
    this module, never text from a person, a model or a source."""
    return f"Not done: {reason}"


def refusal_line(category: ErrorCategory) -> str:
    return not_done(category.value)


def _ambiguous(local: datetime) -> bool:
    return local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset()


def event_span(start: datetime, end: datetime) -> str:
    """`2026-11-07 15:00 to 16:00 (Europe/Brussels)`, with an en dash for "to", for a window
    inside one local day. A window over midnight, or one touching the hour that happens twice when
    the clocks go back, is written in full for both ends."""
    first, last = to_owner_local(start), to_owner_local(end)
    if first.date() == last.date() and not _ambiguous(first) and not _ambiguous(last):
        return f"{first:%Y-%m-%d %H:%M}{EN_DASH}{last:%H:%M} ({OWNER_TIMEZONE})"
    return f"{format_event_time(start)} {EN_DASH} {format_event_time(end)}"


def _argument_time(payload: ActionPayload, name: str) -> datetime:
    value = payload.arguments.get(name)
    try:
        if not isinstance(value, str):
            raise ValueError
        return ensure_utc(datetime.fromisoformat(value))
    except ValueError:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"argument '{name}' is not a timestamp"
        ) from None


def effect_line(payload: ActionPayload, outcome: DispatchOutcome) -> str:
    """The line for a dispatched calendar effect. `confirmed` is the verified result;
    `unknown` is never retried and says where to look; `known_not_sent` is a typed refusal.
    Raises `invalid_input` for a payload that is not a calendar effect."""
    if outcome is DispatchOutcome.UNKNOWN:
        return UNKNOWN_LINE
    if outcome is DispatchOutcome.KNOWN_NOT_SENT:
        return not_done(ErrorCategory.KNOWN_NOT_SENT.value)
    if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
        event = parse_create(payload)
        return f"Added: {event.title} · {event_span(event.start, event.end)}"
    if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
        return render_delete_receipt(payload)
    if payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
        start, end = _argument_time(payload, "start"), _argument_time(payload, "end")
        return f"Moved: {event_span(start, end)}"
    raise PaError(ErrorCategory.INVALID_INPUT, "no result line exists for this capability")
