"""The lines code writes about what an effect did (D4.17a, AD-30 section 5 and 11.6; D11.8).

The chat agent never says an action happened: the line under its reply is the record, and it is
built from the stored payload and the dispatch outcome, not from model state. Each line starts
with a marker, so the owner reads its outcome before any word, and its title and date carry
spans (`pa.channel.owner_text`). On Telegram the lines sit inside one blockquote that model text
cannot produce:

    ✅ Added: Dentist · 2026-11-07 15:00-16:00 (en dash)
    ✅ Moved: 2026-11-07 15:00-16:00 (en dash)
    ✅ Deleted: Dentist · 2026-11-07 15:00
    ⚠️ Unknown: check Google Calendar · not retried
    ❌ Not done: too many changes in one message

The marker, the ISO date, the 24-hour time and the layout are the same in every language. The
words come from the small English and Portuguese catalogue (AD-30 section 11.7), English when the
transport's language is unknown. A typed category is never shown: it stays in the turn plan, the
activity log and the action record. Times are the owner's (Europe/Brussels), so no zone is
written; the abbreviation appears only in the hour the clocks repeat.

A tap on a confirmation button uses them to answer the owner (`tap_handler`); the chat tools of
D4.17b use the same functions for a direct write, so the two transports cannot word one result
two ways.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from pa.actions.calendar_events import clean_title, parse_create, parse_delete
from pa.channel.owner_text import (
    EN_DASH,
    GLYPHS,
    Mark,
    Marker,
    RecordLine,
    StyledBuilder,
    label,
    reason,
)
from pa.core.clock import OWNER_TIMEZONE, ensure_utc
from pa.core.models import ActionPayload, CapabilityId, DispatchOutcome, TimeWindow
from pa.core.results import ErrorCategory, PaError
from pa.memory.temporal import last_day

# Fixed reasons of code, keys of `owner_text.REASON`.
NEEDS_CONFIRMATION_REASON = "needs_confirmation"
DECLINED_REASON = "declined"
TASK_CHANGED_REASON = "task_changed"


def start_line(marker: Marker, text: str = "") -> StyledBuilder:
    """A builder that begins with a marker and a space (and `text`, plain)."""
    builder = StyledBuilder().add(f"{GLYPHS[marker][0]} ")
    return builder.add(text) if text else builder


def one_line(title: str | None) -> str:
    """The one sanitiser for every title inside a record bar: a stored title can hold line
    breaks, bidi marks or zero-width characters that would split or disguise the line. A title
    with nothing printable left is shown as no title."""
    if not title:
        return ""
    try:
        return clean_title(title)
    except PaError:
        return ""


def titled(
    marker: Marker, label_key: str, title: str | None, language: str | None
) -> StyledBuilder:
    """`✅ Added: <title>` with the title in bold; without a title, `✅ Moved:`."""
    builder = start_line(marker, f"{label(label_key, language)}:")
    shown = one_line(title)
    if shown:
        builder.add(" ").add(shown, Mark.STRONG)
    return builder


def not_done(reason_key: str, language: str | None = None) -> RecordLine:
    """`❌ Not done: <phrase>`. The key is an error category value or a fixed reason of this
    module, never text from a person, a model or a source."""
    return start_line(
        Marker.FAILED, f"{label('not_done', language)}: {reason(reason_key, language)}"
    ).record()


def refusal_line(category: ErrorCategory, language: str | None = None) -> RecordLine:
    return not_done(category.value, language)


def unknown_line(language: str | None = None) -> RecordLine:
    """The calendar may or may not have taken it: where to look, and that it is not retried."""
    return start_line(
        Marker.UNKNOWN,
        f"{label('unknown', language)}: {label('check_calendar', language)}"
        f" · {label('not_retried', language)}",
    ).record()


def in_progress_line(language: str | None = None) -> RecordLine:
    """The change was confirmed and is being sent by another pass (the supervisor claimed it)."""
    return start_line(
        Marker.PROGRESS, f"{label('in_progress', language)}: {label('being_sent', language)}"
    ).record()


def task_changed_line(language: str | None = None) -> RecordLine:
    """The task a button belongs to changed after the notice was sent, so the button is stale."""
    return not_done(TASK_CHANGED_REASON, language)


def needs_confirmation_line(preview: str, language: str | None = None) -> RecordLine:
    return start_line(Marker.WAITING, f"{label('needs_ok', language)}: {preview}").record()


UNKNOWN_LINE = unknown_line()
IN_PROGRESS_LINE = in_progress_line()
TASK_CHANGED_LINE = task_changed_line()


def event_span(start: datetime, end: datetime) -> str:
    """`2026-11-07 15:00-16:00` (en dash) for a window inside one local day; a window over
    midnight, or one touching the hour that happens twice when the clocks go back, is written in
    full."""
    return StyledBuilder().window(start, end).build().text


def window_line(
    marker: Marker,
    label_key: str,
    title: str | None,
    start: datetime,
    end: datetime,
    language: str | None = None,
) -> RecordLine:
    builder = titled(marker, label_key, title, language)
    builder.add(" · " if title else " ")
    return builder.window(start, end).record()


def object_line(
    label_key: str,
    obj: str,
    language: str | None = None,
    *,
    when: datetime | None = None,
    due_day: date | None = None,
) -> RecordLine:
    """`✅ Task snoozed: <title> · until 2026-11-07 09:00`: a done line about one object (a task,
    a note, a skill), with its title in bold and an optional time or due day."""
    builder = titled(Marker.DONE, label_key, obj, language)
    if when is not None:
        builder.add(f" · {label('until', language)} ").moment(when)
    elif due_day is not None:
        builder.add(f" · {label('due', language)} ").date(due_day)
    return builder.record()


def source_stays_line(short_id: str, language: str | None = None) -> RecordLine:
    """`⏳ Still stored: the message it came from · /memory forget #3fa2c1d0 messages`: written
    under a chat forget of a note that came from the owner's own message. The forget erased the
    note only; the command previews erasing the message too. `short_id` is the note's handle
    (hex), never text."""
    builder = start_line(
        Marker.PROGRESS,
        f"{label('still_stored', language)}: {label('source_message', language)} · ",
    )
    return builder.add(f"/memory forget #{short_id} messages", Mark.CODE).record()


def due_line(
    label_key: str, title: str | None, due: TimeWindow, language: str | None = None
) -> RecordLine:
    """`✅ Due date changed: <title> · due 2026-11-07 09:00`: a done line about a task and its new
    due, drawn as the due is stored (an instant, a day, or a deadline's end)."""
    builder = titled(Marker.DONE, label_key, title, language)
    builder.add(f" · {label('due', language)} ").due(due, language)
    return builder.record()


def step_done_line(
    title: str | None,
    ordinal: int,
    words: str,
    custom: str | None,
    language: str | None = None,
) -> RecordLine:
    """`✅ Step done: <title> (2: Look at the options)`. A typed step is named by the code's words
    (`words`); a custom step by the owner's own one line (`custom`), through `one_line`."""
    name = one_line(custom) if custom is not None else words
    return (
        titled(Marker.DONE, "step_marked_done", title, language)
        .add(f" ({ordinal}: {name})")
        .record()
    )


def program_footer(name: str, at: datetime, language: str | None = None) -> RecordLine:
    """`From weather, a program you added, 14:32. John AI did not check it.`: the line under a
    reply that quoted another program's answer (AD-29 5.2.6). Written by code from the owner's
    own server name and the call's time, never from the program's text."""
    clock = ensure_utc(at).astimezone(ZoneInfo(OWNER_TIMEZONE))
    text = label("program_footer", language).format(name=one_line(name), time=f"{clock:%H:%M}")
    return StyledBuilder().add(text).record()


def task_added_line(title: str, due: TimeWindow, language: str | None = None) -> RecordLine:
    """`✅ Task added: <title> · due 2026-11-07 09:00`; a date-only task shows its day, one with
    no date says so."""
    builder = titled(Marker.DONE, "task_added", title, language)
    builder.add(f" · {label('due', language)} ")
    moment = due.end or due.start
    day = last_day(due)  # `end_day` is exclusive: printing it showed the day after
    if moment is not None:
        builder.moment(moment)
    elif day is not None:
        builder.date(day)
    else:
        builder.add(label("no_date", language))
    return builder.record()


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


def delete_line(payload: ActionPayload, language: str | None = None) -> RecordLine:
    """`✅ Deleted: <title> · 2026-11-07 15:00`, from a payload the adapter would accept."""
    request = parse_delete(payload)
    builder = titled(Marker.DONE, "deleted", request.title, language).add(" · ")
    return builder.moment(request.start).record()


def effect_line(
    payload: ActionPayload, outcome: DispatchOutcome, language: str | None = None
) -> RecordLine:
    """The line for a dispatched calendar effect. `confirmed` is the verified result;
    `unknown` is never retried and says where to look; `known_not_sent` is a typed refusal.
    Raises `invalid_input` for a payload that is not a calendar effect."""
    if outcome is DispatchOutcome.UNKNOWN:
        return unknown_line(language)
    if outcome is DispatchOutcome.KNOWN_NOT_SENT:
        return not_done(ErrorCategory.KNOWN_NOT_SENT.value, language)
    if payload.capability is CapabilityId.CALENDAR_CREATE_EVENT:
        event = parse_create(payload)
        return window_line(Marker.DONE, "added", event.title, event.start, event.end, language)
    if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
        return delete_line(payload, language)
    if payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
        start, end = _argument_time(payload, "start"), _argument_time(payload, "end")
        title = payload.arguments.get("title")
        return window_line(
            Marker.DONE, "moved", title if isinstance(title, str) else None, start, end, language
        )
    raise PaError(ErrorCategory.INVALID_INPUT, "no result line exists for this capability")


__all__ = [
    "DECLINED_REASON",
    "EN_DASH",
    "IN_PROGRESS_LINE",
    "NEEDS_CONFIRMATION_REASON",
    "TASK_CHANGED_LINE",
    "UNKNOWN_LINE",
    "delete_line",
    "due_line",
    "effect_line",
    "event_span",
    "in_progress_line",
    "needs_confirmation_line",
    "not_done",
    "object_line",
    "one_line",
    "refusal_line",
    "start_line",
    "step_done_line",
    "task_added_line",
    "task_changed_line",
    "titled",
    "unknown_line",
    "window_line",
]
