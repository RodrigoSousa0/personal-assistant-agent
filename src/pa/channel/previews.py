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
from datetime import date, datetime

from pa.actions.calendar_events import clean_title, parse_create, render_delete_preview
from pa.channel.owner_text import (
    GLYPHS,
    Mark,
    Marker,
    Styled,
    StyledBuilder,
    kind_glyph,
    label,
    task_handles,
)
from pa.channel.result_lines import one_line
from pa.core.clock import ensure_utc, to_owner_local
from pa.core.ids import ActionId
from pa.core.models import ActionPayload, CapabilityId, Obligation, ObligationState, TimeWindow
from pa.core.results import ErrorCategory, PaError

MAX_PREVIEW_CHARS = 2000
# Reminder text is an argument value (at most 2000 characters); stay well inside it.
MAX_REMINDER_CHARS = 1000
# A digest of reminders is one notice too: 15 lines of about 105 characters and its frame.
MAX_DIGEST_CHARS = 1800
# A single reminder names its own task and carries buttons that do the jobs of the old hint
# line, so it has none.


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
        # The title is shown, not the provider's opaque event ID: the owner confirms the words
        # on the button, and the payload hash covers them (review B, M3). It goes through the
        # same one-line sanitiser as a delete, because an invite's title is a stranger's text.
        title = clean_title(_argument_text(payload, "title"))
        return _clip(f"Move: {title} to {_window(start, end)}", MAX_PREVIEW_CHARS)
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
    language: str | None = None,
) -> Styled:
    """The owner message that carries the one-use nonce. Shown once, never stored.

    The three last lines (`Valid until`, `Approve:` and `Deny:`) keep their shape: the terminal,
    the clipper and the adapter's approval entity read them. The approve line is the exact line
    the router accepts; everything above it is layout around it."""
    builder = StyledBuilder()
    builder.add(f"{GLYPHS[Marker.WAITING][0]} ")
    builder.add(label("waiting_approval", language), Mark.STRONG)
    builder.add(f"\n{label('approval_rule', language)}\n\n{preview}\n\n")
    builder.add(f"{label('valid_until', language)} ").moment(expires_at)
    builder.add("\nApprove: ")
    builder.add(f"/approve {action_id} {payload_hash} {nonce}", Mark.CODE)
    builder.add("\nDeny: ")
    builder.add(f"/deny {action_id}", Mark.CODE)
    return builder.build()


def owner_due_date(window: TimeWindow) -> date | None:
    """The day an obligation is due in the owner's zone, or None when it is not resolved.

    The one rule for every surface (notice, reminder, briefing): a task shows one due day, so a
    23:30 Lisbon due is the next day in Brussels everywhere. Follows the reminder's own rule
    (`reminder_time`, D4.10): only a certain window with a date names a day; an uncertain or
    label-only one is never turned into a date. A day window's first day is the due day (its end
    is exclusive)."""
    if window.uncertain:
        return None
    point = window.start or window.end
    if point is not None:
        try:
            return to_owner_local(point).date()
        except (OverflowError, ValueError):
            return None
    return window.start_day or window.end_day


def _due_day(window: TimeWindow) -> str | None:
    day = owner_due_date(window)
    return None if day is None else day.isoformat()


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


def render_new_task_notice(
    obligation: Obligation,
    language: str | None = None,
    phone_link: str | None = None,
    source: str | None = None,
) -> Styled:
    """The one message the owner gets when triage turns a message into an obligation.

        ✈️ Christmas in Lisbon
        Suggested task · due 2026-12-20
        From WhatsApp

    What it is first: the kind glyph and the cleaned title, then one code-only line (the headline
    and the due day when it is resolved, which Telegram draws as the weekday and date), then where
    it came from when the caller knows the source (`source` is a code-set provider name such as
    "WhatsApp", never source text). There is no ID or handle line: the owner asked for none
    (9 Nov), and the buttons carry accept, dismiss and why (`/tasks` shows the handle for a typed
    command). The title comes from third-party text, so the notice is shown only in the owner's
    own private chat, and the Telegram minimal-reply mode sends the second line only
    (`TelegramOwnerChannel`). A title with nothing printable left gives the headline as the
    first line, so the second line is code-only either way."""
    day = owner_due_date(obligation.due)
    headline = label(
        "suggested_task" if obligation.state is ObligationState.PROPOSED else "new_task", language
    )
    title = one_line(obligation.title)
    builder = StyledBuilder().add(f"{kind_glyph(obligation.kind.value)} ")
    builder.add(title or headline, Mark.STRONG).add("\n")
    if title:
        builder.add(f"{headline} \u00b7 ")
        if day is None:
            builder.add(label("date_unclear", language).lower())
        else:
            builder.add(f"{label('due', language)} ").date(day)
    elif day is None:
        builder.add(label("date_unclear", language))
    else:
        builder.add(f"{label('due_cap', language)} ").date(day)
    if source:
        builder.add(f"\n{label('from_source', language)} {source}")
    if phone_link:
        builder.add(f"\n{label('on_your_phone', language)}: {phone_link}")
    return builder.build()


MAX_GROUP_LINES = 5


def render_new_task_group(
    obligations: Sequence[Obligation],
    language: str | None = None,
    phone_link: str | None = None,
    total: int | None = None,
) -> Styled:
    """One message for several new obligations that wait together (a catch-up after a restart),
    instead of one notice each.

        🆕 3 new things John AI noticed
        ✈️ Christmas in Lisbon · 2026-12-20
        👥 Synthetic dinner · date unclear
        📌 Renew the parking permit · 2026-10-30

        /tasks

    The first line is code only (a count); each next line is the kind glyph, the cleaned title
    and the due day, as in the single notice, so the Telegram minimal-reply mode sends the first
    line only. At most `MAX_GROUP_LINES` are listed and the rest are counted ("+2 more"); `total`
    is the count when the caller passes only the first obligations. It has
    no buttons: a tap could not say which task it means, so `/tasks` and the phone link (when a
    phone is paired) lead to the list."""
    count = len(obligations) if total is None else max(total, len(obligations))
    noun = label("noticed_task" if count == 1 else "noticed_tasks", language)
    builder = StyledBuilder().add(f"{GLYPHS[Marker.NEW][0]} ")
    builder.add(f"{count} {noun}", Mark.STRONG)
    for obligation in obligations[:MAX_GROUP_LINES]:
        title = one_line(obligation.title) or label("new_task", language)
        builder.add(f"\n{kind_glyph(obligation.kind.value)} {title} \u00b7 ")
        day = owner_due_date(obligation.due)
        if day is None:
            builder.add(label("date_unclear", language).lower())
        else:
            builder.date(day)
    rest = count - MAX_GROUP_LINES
    if rest > 0:
        builder.add(f"\n+{rest} {label('more', language)}")
    if phone_link:
        builder.add(f"\n\n{label('on_your_phone', language)}: {phone_link}")
    builder.add("\n\n").add("/tasks", Mark.CODE)
    return builder.build()


def render_reminder_text(
    obligation: Obligation,
    *,
    was_due: str | None = None,
    language: str | None = None,
    phone_link: str | None = None,
) -> Styled:
    """Reminder copy from plan 16. An uncertain window stays uncertain: the source's own words
    are quoted as a label, and no date is made up.

        ⏰ Call the plumber
        Due 2026-10-27 10:00 · was due 2026-10-24 08:00

    A reminder that reaches the owner long after its time adds `was due`, with the time as
    `pa.obligations.reminders.was_due_forms` writes it (the dated form when it carries a date).
    The buttons do the jobs of the old hint line, so there is none."""
    title = one_line(obligation.title)
    when = obligation.due
    builder = StyledBuilder().add(f"{GLYPHS[Marker.REMINDER][0]} ")
    unclear = when.uncertain or (
        when.start is None and when.end is None and when.start_day is None and when.end_day is None
    )
    if unclear or obligation.tentative:
        builder.add(f"{label('possible_task', language)}: ")
    builder.add(title, Mark.STRONG)
    builder.add("\n")
    if unclear:
        builder.add(label("date_unclear", language))
        quote = one_line(when.label) if when.label else ""
        if quote:
            builder.add(f" \u00b7 {label('source', language)}: ")
            builder.add(f"\u201c{quote}\u201d", Mark.SOFT)
    else:
        builder.add(f"{label('due_cap', language)} ").due(when, language)
    if was_due is not None:
        builder.add(f" \u00b7 {label('was_due', language)} ")
        _was_due(builder, was_due)
    if phone_link:
        builder.add(f"\n{label('on_your_phone', language)}: {phone_link}")
    return builder.build()


def _was_due(builder: StyledBuilder, text: str) -> None:
    """`2026-10-24 08:00` with its date drawn as a date; any other form (a clock, a clock with
    the zone of the repeated hour) is written as it is."""
    day, _, rest = text.partition(" ")
    try:
        parsed = date.fromisoformat(day)
    except ValueError:
        builder.add(text)
        return
    builder.date(parsed)
    if rest:
        builder.add(f" {rest}")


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


def render_reminder_digest(items: Sequence[DigestItem], language: str | None = None) -> Styled:
    """The one message that stands for several reminders that came due together (D11.3b).

        ⏰ 3 reminders came due together

        ✈️ Due 2026-10-27 · #seed_1
        📌 Date unclear · #seed_2

        /tasks

    Built from `DigestItem`s only, so nothing a source or the owner wrote can reach it (the same
    rule as `render_new_task_notice`). The caller keeps the list short enough for one message.
    Each handle comes once, last on its line, as code."""
    builder = StyledBuilder().add(f"{GLYPHS[Marker.REMINDER][0]} ")
    builder.add(f"{len(items)} {label('reminders_together', language)}", Mark.STRONG)
    builder.add("\n")
    handles = task_handles(item.obligation_id for item in items)
    for item in items:
        builder.add(f"\n{kind_glyph(item.kind)} ")
        if item.due_day is None:
            builder.add(label("date_unclear", language))
        else:
            builder.add(f"{label('due_cap', language)} ").date(date.fromisoformat(item.due_day))
        builder.add(" \u00b7 ").add(handles[item.obligation_id], Mark.CODE)
    builder.add("\n\n").add("/tasks", Mark.CODE)
    return builder.build()
