"""Owner-facing text, rendered by code from typed records only (plan sections 9 and 16).

A preview is what the owner consents to, so it is built from the `ActionPayload` and never from
model prose. Dates are shown in Europe/Brussels and are never invented: an uncertain or missing
window says so (plan 16: "Possible task - dates unclear"). Nothing here logs or stores content;
callers decide where the text goes.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pa.actions.calendar_events import parse_create, render_delete_preview
from pa.channel.owner_text import StyledBuilder
from pa.core.clock import ensure_utc, to_owner_local
from pa.core.ids import ActionId
from pa.core.models import ActionPayload, CapabilityId, Obligation, ObligationState, TimeWindow
from pa.core.results import ErrorCategory, PaError

MAX_PREVIEW_CHARS = 2000
# Reminder text is an argument value (at most 2000 characters); stay well inside it.
MAX_REMINDER_CHARS = 1000
# A digest of reminders is one notice too: 15 lines of about 105 characters and its frame.
MAX_DIGEST_CHARS = 1800
# The last line of a reminder: the two next moves (review of D11.3b, item 9). The digest lists
# several tasks, so it keeps this generic line; a single reminder names its own task.
REMINDER_HINT = "Done? /done <id> · Later? /snooze <id> <when>"


def reminder_hint(obligation_id: str) -> str:
    """The hint line of one task's reminder, with that task's real ID (code-generated, never
    source text), so the owner can copy the commands as they stand."""
    return f"Done? /done {obligation_id} · Later? /snooze {obligation_id} <when>"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _local(value: datetime) -> str:
    """Brussels wall time with its zone abbreviation. On the day the clocks go back, 02:00-02:59
    occurs twice, and only CEST/CET tells the two apart."""
    return to_owner_local(value).strftime("%Y-%m-%d %H:%M %Z")


def _window(start: datetime, end: datetime) -> str:
    """`2026-10-30 15:00-16:00` (en dash) in the owner's zone, which is never written; the zone
    abbreviation appears only in the hour the clocks repeat."""
    return StyledBuilder().window(start, end).build().text


def _argument_text(payload: ActionPayload, name: str) -> str:
    value = payload.arguments.get(name)
    if not isinstance(value, str) or not value:
        raise PaError(ErrorCategory.INVALID_INPUT, f"argument '{name}' must be non-empty text")
    return value


def _argument_time(payload: ActionPayload, name: str) -> datetime:
    text = _argument_text(payload, name)
    try:
        return ensure_utc(datetime.fromisoformat(text))
    except ValueError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"argument '{name}' must be an aware timestamp"
        ) from exc


def render_preview(payload: ActionPayload) -> str:
    """The text the owner sees for this exact payload (stored with the action, no nonce)."""
    if payload.capability is CapabilityId.NOTIFY_OWNER:
        return _clip(_argument_text(payload, "text"), MAX_PREVIEW_CHARS)
    if payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
        start = _argument_time(payload, "start")
        end = _argument_time(payload, "end")
        if end <= start:
            raise PaError(ErrorCategory.INVALID_INPUT, "the new event end is not after its start")
        return _clip(
            f"Move calendar event {_argument_text(payload, 'event_id')} to {_window(start, end)}",
            MAX_PREVIEW_CHARS,
        )
    if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
        # `parse_create` re-checks everything the adapter will rely on, so a payload that would
        # be refused at dispatch is refused here, before the owner is asked to approve it.
        event = parse_create(payload)
        return _clip(
            f"Add to your calendar: {event.title} \u00b7 {_window(event.start, event.end)}",
            MAX_PREVIEW_CHARS,
        )
    if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
        return _clip(render_delete_preview(payload), MAX_PREVIEW_CHARS)
    raise PaError(ErrorCategory.INVALID_INPUT, "no preview exists for this capability")


def render_approval_request(
    *,
    action_id: ActionId,
    payload_hash: str,
    nonce: str,
    preview: str,
    expires_at: datetime,
) -> str:
    """The owner message that carries the one-use nonce. Shown once, never stored."""
    return (
        f"Waiting for approval: {preview}\n"
        f"Valid until {_local(expires_at)} (Europe/Brussels).\n"
        f"Approve: /approve {action_id} {payload_hash} {nonce}\n"
        f"Deny: /deny {action_id}"
    )


def _describe_window(window: TimeWindow) -> str | None:
    """Dates of a window as the owner reads them, or None when it carries none."""
    begin = window.start or window.start_day
    finish = window.end or window.end_day
    if window.start is None and window.start_day is not None and window.end_day is not None:
        # A day window's end is exclusive: 30 to 31 October is the 30th alone.
        begin = window.start_day
        finish = max(begin, window.end_day - timedelta(days=1))

    def show(value: date) -> str:
        return _local(value) if isinstance(value, datetime) else value.isoformat()

    if begin is not None and finish is not None and begin != finish:
        return f"{show(begin)} to {show(finish)}"
    only = begin if begin is not None else finish
    return None if only is None else show(only)


def _due_day(window: TimeWindow) -> str | None:
    """The day an obligation is due as an ISO date, or None when it is not resolved.

    Follows the reminder's own rule (`reminder_time`, D4.10): only a certain window with a date
    names a day; an uncertain or label-only one is never turned into a date, so the notice says
    the date is unclear. An instant is read in the window's zone (else the owner's), and a day
    window's first day is the due day (its end is exclusive)."""
    if window.uncertain:
        return None
    point = window.start or window.end
    if point is not None:
        if window.zone:
            return ensure_utc(point).astimezone(ZoneInfo(window.zone)).date().isoformat()
        return to_owner_local(point).date().isoformat()
    named = window.start_day or window.end_day
    return None if named is None else named.isoformat()


MAX_NOTICE_TITLE_CHARS = 80
TITLE_PREFIX = "Task: "


def notice_title(title: str) -> str:
    """The task title as one printable line of at most `MAX_NOTICE_TITLE_CHARS` characters:
    control, format (bidi, zero-width) and line-separator characters are removed or turned into
    a space, runs of space collapse, and a longer title ends with an ellipsis. A title comes
    from the words of a source, so this is the only form in which one reaches a notice."""
    kept: list[str] = []
    for char in title:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    cleaned = " ".join("".join(kept).split())
    if len(cleaned) <= MAX_NOTICE_TITLE_CHARS:
        return cleaned
    return cleaned[: MAX_NOTICE_TITLE_CHARS - 1] + "\u2026"


def render_new_task_notice(obligation: Obligation) -> str:
    """The one message the owner gets when triage turns a message into an obligation.

    The first line is code only: the kind, the due day when it is resolved, the short ID and the
    commands that follow from it. A second line, `Task: <title>`, shows the cleaned, clipped
    title so the owner need not ask `/why` to see what the task is (D4.17a, the owner's UX
    direction). The title comes from third-party text, so the notice is shown only in the
    owner's own private chat, and the Telegram minimal-reply mode sends the first line alone
    (`TelegramOwnerChannel`). `/why <id>` shows the evidence, on demand."""
    day = _due_day(obligation.due)
    due = f"due {day}" if day is not None else "due date unclear"
    oid = obligation.obligation_id
    if obligation.state is ObligationState.PROPOSED:
        text = (
            f"New task invitation ({obligation.kind.value}), {due}. ID {oid}. "
            f"/why {oid} shows the evidence; /accept {oid} keeps it, /dismiss {oid} drops it."
        )
    else:
        text = (
            f"New task ({obligation.kind.value}), {due}. ID {oid}. /why {oid} shows the evidence."
        )
    title = notice_title(obligation.title)
    first = _clip(text, MAX_REMINDER_CHARS)
    return f"{first}\n{TITLE_PREFIX}{title}" if title else first


def render_reminder_text(obligation: Obligation, *, was_due: str | None = None) -> str:
    """Reminder copy from plan 16. An uncertain window stays uncertain: the source's own words
    are quoted as a label, and no date is made up.

    A reminder that reaches the owner long after its time ends its first line with
    ` (was due 08:00)` (D11.3b): `was_due` is the time as `pa.obligations.reminders.was_due_text`
    writes it. The text is followed by one line with the two next moves for this task
    (`reminder_hint`).
    The label and the hint are kept whole when the text has to be clipped to its limit."""
    title = obligation.title
    when = _describe_window(obligation.due)
    if obligation.due.uncertain or when is None:
        text = f"Possible task — dates unclear: {title}"
        if obligation.due.label:
            text += f' (source wording: "{obligation.due.label}")'
    elif obligation.tentative:
        text = f"Possible task: {title} — {when}"
    else:
        text = f"Reminder: {title} — {when}"
    label = "" if was_due is None else f" (was due {was_due})"
    tail = f"\n{reminder_hint(obligation.obligation_id)}"
    return _clip(text, MAX_REMINDER_CHARS - len(label) - len(tail)) + label + tail


@dataclass(frozen=True, slots=True)
class DigestItem:
    """One line of a reminders digest, from typed records only: the task's ID and kind, the day
    it is due when that is certain, and the time its reminder was set for. No title, no quote."""

    obligation_id: str
    kind: str
    due_day: str | None
    reminder_time: str


def digest_item(obligation: Obligation, reminder_time: str) -> DigestItem:
    return DigestItem(
        obligation.obligation_id, obligation.kind.value, _due_day(obligation.due), reminder_time
    )


def render_reminder_digest(items: Sequence[DigestItem]) -> str:
    """The one message that stands for several reminders that came due together (D11.3b).

    Built from `DigestItem`s only, so nothing a source or the owner wrote can reach it (the same
    rule as `render_new_task_notice`). The caller keeps the list short enough for one message."""
    lines = [f"{len(items)} reminders came due together:"]
    for item in items:
        due = f"due {item.due_day}" if item.due_day is not None else "due date unclear"
        lines.append(
            f"- {item.obligation_id} ({item.kind}), {due}, "
            f"reminder was set for {item.reminder_time}"
        )
    lines.append("Send /tasks for the list, or /why <id> for the evidence.")
    lines.append(REMINDER_HINT)
    return _clip("\n".join(lines), MAX_DIGEST_CHARS)
