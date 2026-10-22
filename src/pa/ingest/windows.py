"""Pure window policy (plan 24.3): when a chat's trigger window opens, grows and closes.

No I/O and no clock of its own: the caller passes every time. Window times come from
`observed_at` (when the assistant first saw the event), never from source timestamps, so a
delayed delivery or a wrong sender clock cannot stretch or shrink a window. A window is a triage
trigger, not an obligation identity.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from pa.core.canonical import stable_key
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    ConversationWindow,
    SourceEvent,
    WindowCloseReason,
    WindowLimits,
    WindowState,
)
from pa.core.results import ErrorCategory, PaError


def window_id_for(
    owner_id: OwnerId, connection_id: ConnectionId, resource_id: str, first_event_id: str
) -> str:
    """Derived from the window's first event, so replaying the same events reopens the same
    window instead of minting a new one."""
    return "win_" + stable_key("window", owner_id, connection_id, resource_id, first_event_id)[7:39]


def admit(
    window: ConversationWindow | None,
    event: SourceEvent,
    body_bytes: int,
    limits: WindowLimits,
) -> tuple[ConversationWindow, ConversationWindow | None]:
    """Append `event` in arrival order and close the window at once if a size limit is reached.

    `window` must be the chat's open window, or None to open one. Returns `(window, closed)`:
    `window` is the state after admission, and `closed` is that same window when this admission
    closed it (by `max_messages` or `max_bytes`), else None. Admitting an event already in the
    window changes nothing. Time-based closing is `due_to_close`'s job, not this function's.
    """
    if body_bytes < 0:
        raise PaError(ErrorCategory.INVALID_INPUT, "body size cannot be negative")
    if window is None:
        window = ConversationWindow(
            window_id=window_id_for(
                event.owner_id, event.connection_id, event.resource_id, event.event_id
            ),
            owner_id=event.owner_id,
            connection_id=event.connection_id,
            resource_id=event.resource_id,
            state=WindowState.OPEN,
            opened_at=event.observed_at,
            last_event_at=event.observed_at,
            event_ids=(event.event_id,),
            total_bytes=body_bytes,
        )
    else:
        if window.state is not WindowState.OPEN:
            raise PaError(ErrorCategory.INVALID_INPUT, "cannot admit into a closed window")
        if (window.owner_id, window.connection_id, window.resource_id) != (
            event.owner_id,
            event.connection_id,
            event.resource_id,
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "event belongs to another chat's window")
        if event.event_id in window.event_ids:
            return window, None
        window = window.model_copy(
            update={
                "event_ids": (*window.event_ids, event.event_id),
                "total_bytes": window.total_bytes + body_bytes,
                # A wall-clock jump backwards must not put the window before its own last event.
                "last_event_at": max(window.last_event_at, event.observed_at),
            }
        )
    reason = _size_limit_reached(window, limits)
    if reason is None:
        return window, None
    closed = close_window(window, reason, window.last_event_at)
    return closed, closed


def _size_limit_reached(
    window: ConversationWindow, limits: WindowLimits
) -> WindowCloseReason | None:
    if len(window.event_ids) >= limits.max_messages:
        return WindowCloseReason.MAX_MESSAGES
    if window.total_bytes >= limits.max_bytes:
        return WindowCloseReason.MAX_BYTES
    return None


def close_window(
    window: ConversationWindow, reason: WindowCloseReason, at: datetime
) -> ConversationWindow:
    """The closed form of `window`. `at` is raised to the last event time if it is earlier."""
    return ConversationWindow.model_validate(
        {
            **window.model_dump(),
            "state": WindowState.CLOSED,
            "closed_at": max(at, window.last_event_at),
            "close_reason": reason,
        }
    )


def close_deadline(
    window: ConversationWindow, limits: WindowLimits
) -> tuple[WindowCloseReason, datetime] | None:
    """The earlier of the quiet and max-age deadlines of an open window (quiet wins a tie)."""
    if window.state is not WindowState.OPEN:
        return None
    quiet = window.last_event_at + timedelta(milliseconds=limits.quiet_ms)
    age = window.opened_at + timedelta(milliseconds=limits.max_age_ms)
    if age < quiet:
        return WindowCloseReason.MAX_AGE, age
    return WindowCloseReason.QUIET, quiet


def due_to_close(
    window: ConversationWindow, now: datetime, limits: WindowLimits
) -> WindowCloseReason | None:
    """`quiet` or `max_age` if the window should have closed by `now`, else None. When both
    limits have passed, the reason is whichever deadline came first."""
    deadline = close_deadline(window, limits)
    if deadline is None or now < deadline[1]:
        return None
    return deadline[0]
