"""The morning briefing and the Sunday review (D6.9).

One message when quiet hours end, listing today's calendar, tasks due today and overdue, what
waits for the owner (proposals and approvals) and one line per source problem. On Sunday evening
the same mechanism covers the next seven days and stale tasks.

Who writes what. Code builds a typed `BriefingDigest` from the store. A short model call
(`briefer.agent.md`: tool-free, one call, thinking off, a role card pinned to the template hash,
the prompt counted before the call) turns it into a few lines in the owner's language. If the
model is unavailable, over budget, answers nothing or answers too long, code renders the list
itself (`render_digest`: fixed words, language-neutral). A digest with nothing in it sends
nothing, and a message is never empty.

Once per day, across restarts. The notice is a `notify_owner` action under the intent
`briefing:<kind>:<local date>`. Before anything is composed, the pass looks for that action: one
that went out (or may have) ends the day, a stored one that was not sent is dispatched as stored
(no second model call, so no second wording), and only when there is none is the digest built and
composed. A crash between composing and storing recomputes, a crash after storing resumes, and the
dispatch claim keeps a send from happening twice. No model call runs inside a transaction.

Proposals. A pending proposal gets its own notice with its Accept, Dismiss and Why buttons, a
waiting approval its Confirm and Cancel buttons (`TelegramConfirmations`, idempotent per action),
at most `MAX_FOLLOW_UPS` per briefing, sent after the briefing itself.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import zoneinfo
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from statistics import median
from typing import Any

import anyio
from anyio import fail_after
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.agents.agent_template import load_template
from pa.agents.chat_context import fenced, new_fence_marker, strip_special
from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.fact_keys import FactKey
from pa.agents.llm import is_guarded_model
from pa.agents.roles import BRIEFER
from pa.agents.tokens import estimate_tokens
from pa.channel.confirmations import (
    ConfirmationRequest,
    ConfirmationStatus,
    TelegramConfirmations,
)
from pa.channel.notifications import (
    FOLLOW_UP_TEMPLATE,
    MAX_ATTEMPTS,
    notice_buttons,
    notify_owner_payload,
)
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
from pa.channel.previews import notice_title, render_new_task_notice, render_preview
from pa.channel.quiet_hours import QuietHours
from pa.channel.status import read_status, sync_detail, week_start
from pa.channel.transport_language import primary_language
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionState,
    ConnectionState,
    Obligation,
    ObligationState,
    TrustedContext,
)
from pa.core.results import PaError
from pa.db.codec import from_text, to_text
from pa.db.obligations import ObligationRepository
from pa.db.runs import EpisodeRepository
from pa.db.store import Store
from pa.ingest.triage_job import never_reached_model
from pa.memory.agenda import AgendaReader
from pa.memory.note_refs import short_id as note_short_id
from pa.memory.notes import NoteKind, OwnerNotes
from pa.obligations.service import is_open

_LOG = logging.getLogger(__name__)

BRIEFER_TEMPLATE_FILE = "briefer.agent.md"
BRIEFING_TEMPLATE = "briefing"
DEFAULT_BRIEFING_TIME = time(8, 0)
# A briefing that was not sent by then is skipped for the day: "good morning" at 15:00 is noise.
BRIEFING_WINDOW = timedelta(hours=6)
WEEKLY_AT = time(18, 0)  # Sunday evening, local
STALE_AFTER = timedelta(days=14)
UNUSED_NOTE_AFTER = timedelta(days=60)
MAX_UNUSED_NOTES = 3
MAX_EVENTS = 12
MAX_TASKS = 12
MAX_PENDING = 8
MAX_PROBLEMS = 6
MAX_FOLLOW_UPS = 3
MAX_MESSAGE_CHARS = 1200
MAX_MESSAGE_LINES = 16
_MODEL_TIMEOUT_S = 45.0

_OPEN_TASK_STATES = frozenset(
    {
        ObligationState.ACTIVE,
        ObligationState.WAITING_USER,
        ObligationState.WAITING_EXTERNAL,
        ObligationState.BLOCKED,
    }
)


class BriefingKind(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"


@dataclass(frozen=True, slots=True)
class EventLine:
    when: str  # "09:00-10:00", "all day", or a date and time in a weekly review
    title: str


@dataclass(frozen=True, slots=True)
class TaskLine:
    obligation_id: str
    kind: str
    title: str
    due: str | None  # the local due day, ISO, when the due is certain
    late: bool = False  # waiting on others and the due day has passed
    stale: bool = False  # waiting on others and untouched (the weekly's stale rule)


@dataclass(frozen=True, slots=True)
class PendingLine:
    kind: str  # "proposal" or "approval"
    ref: str  # obligation ID or action ID
    summary: str
    revision: int | None = None  # the obligation revision, for a proposal's button notice


@dataclass(frozen=True, slots=True)
class ProblemLine:
    source: str  # the provider name, never a connection ID
    detail: str


@dataclass(frozen=True, slots=True)
class WeekScore:
    """The owner's last seven days, counted from the obligation events (no model)."""

    noticed: int
    receipt: int  # closed with a receipt (closure other than owner_verified)
    owner_word: int  # closed on the owner's word (closure owner_verified)
    cancelled: int
    median_hours: float | None  # first noticed to closed, over the tasks closed this week


@dataclass(frozen=True, slots=True)
class NoteLine:
    note_id: str
    text: str  # cleaned like a task title: a note may come from a stranger's message


@dataclass(frozen=True, slots=True)
class BriefingDigest:
    kind: BriefingKind
    day: date
    events: tuple[EventLine, ...] = ()
    due: tuple[TaskLine, ...] = ()  # due today (daily) or in the next seven days (weekly)
    overdue: tuple[TaskLine, ...] = ()
    stale: tuple[TaskLine, ...] = ()
    pending: tuple[PendingLine, ...] = ()
    problems: tuple[ProblemLine, ...] = ()
    # How many items each capped section dropped, so the owner sees "+N more" and not a silent cut.
    events_more: int = 0
    due_more: int = 0
    overdue_more: int = 0
    stale_more: int = 0
    waiting: tuple[TaskLine, ...] = ()  # waiting on others, late ones first
    waiting_more: int = 0
    score: WeekScore | None = None  # weekly only
    unused_notes: tuple[NoteLine, ...] = ()  # weekly only
    unused_notes_total: int = 0

    @property
    def is_empty(self) -> bool:
        # The score counts (a week of closed tasks is news); unused notes only ride along.
        return not (
            self.events
            or self.due
            or self.overdue
            or self.stale
            or self.waiting
            or self.pending
            or self.problems
            or self.score
        )


def zone() -> zoneinfo.ZoneInfo:
    return zoneinfo.ZoneInfo(OWNER_TIMEZONE)


def due_briefing(
    now: datetime,
    *,
    quiet: QuietHours | None,
    daily: bool,
    weekly: bool,
) -> tuple[BriefingKind, str] | None:
    """Which briefing, if any, is owed at `now`, and the key of its day.

    Daily: from the end of quiet hours (08:00 without quiet hours) for `BRIEFING_WINDOW`, never
    inside the window. Weekly: Sunday from 18:00 until quiet hours begin (or midnight)."""
    local = now.astimezone(zone())
    if quiet is not None and quiet.contains(now):
        return None
    wall = local.time().replace(tzinfo=None)
    anchor = DEFAULT_BRIEFING_TIME if quiet is None else quiet.end
    if weekly and local.weekday() == 6 and wall >= WEEKLY_AT:
        return BriefingKind.WEEKLY, f"weekly:{local.date().isoformat()}"
    if daily:
        started = datetime.combine(local.date(), anchor, tzinfo=zone())
        if started <= local < started + BRIEFING_WINDOW:
            return BriefingKind.DAILY, f"daily:{local.date().isoformat()}"
    return None


def seconds_until_window(
    now: datetime, *, quiet: QuietHours | None, daily: bool, weekly: bool, cap_s: float
) -> float:
    """How long the briefing step may sleep when nothing is owed: until the next instant at which
    `due_briefing` can turn non-None, never beyond `cap_s` (a clock change or a setting edit is
    noticed within the cap). An idle supervisor then wakes a few times an hour for this step, not
    once a minute. Wall-clock arithmetic, so a DST night only makes the answer early, never late."""
    tz = zone()
    local = now.astimezone(tz)
    anchor = DEFAULT_BRIEFING_TIME if quiet is None else quiet.end
    starts: list[datetime] = []
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        if daily:
            starts.append(datetime.combine(day, anchor, tzinfo=tz))
        if weekly and day.weekday() == 6:
            starts.append(datetime.combine(day, WEEKLY_AT, tzinfo=tz))
    ahead = [(start - local).total_seconds() for start in starts if start > local]
    return min([cap_s, *ahead]) if ahead else cap_s


# --- the typed digest -----------------------------------------------------------------------


def _local_day(due: Any, tz: zoneinfo.ZoneInfo) -> date | None:
    """The local day of a certain due, or None for an uncertain or undated one."""
    if due.uncertain:
        return None
    point = due.start or due.end
    if point is not None:
        try:
            return point.astimezone(tz).date()
        except (OverflowError, ValueError):
            return None
    return due.start_day or due.end_day


def _task_line(obligation: Obligation, day: date | None) -> TaskLine:
    return TaskLine(
        obligation.obligation_id,
        obligation.kind.value,
        notice_title(obligation.title),
        None if day is None else day.isoformat(),
    )


def _event_lines(
    store: Store,
    ctx: TrustedContext,
    start: datetime,
    end: datetime,
    tz: zoneinfo.ZoneInfo,
    *,
    with_date: bool,
) -> tuple[tuple[EventLine, ...], int]:
    try:
        report = AgendaReader(store.db).events(ctx, start, end)
    except PaError:
        return (), 0
    lines: list[EventLine] = []
    for event in report.events:
        local = event.start.astimezone(tz)
        prefix = f"{local.date().isoformat()} " if with_date else ""
        if event.all_day:
            when = f"{prefix}all day"
        else:
            when = f"{prefix}{local:%H:%M}-{event.end.astimezone(tz):%H:%M}"
        lines.append(EventLine(when, notice_title(event.title) or "(untitled)"))
    return tuple(lines[:MAX_EVENTS]), max(0, len(lines) - MAX_EVENTS)


def _pending_lines(store: Store, ctx: TrustedContext, now: datetime) -> tuple[PendingLine, ...]:
    lines: list[PendingLine] = []
    for obligation in ObligationRepository(store.db).list_obligations(
        ctx, ObligationState.PROPOSED
    ):
        lines.append(
            PendingLine(
                "proposal",
                obligation.obligation_id,
                notice_title(obligation.title),
                obligation.revision,
            )
        )
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT action_id FROM actions WHERE owner_id = ? AND state = ? AND expires_at > ?"
            " ORDER BY created_at, action_id",
            (ctx.owner_id, ActionState.AWAITING_APPROVAL.value, to_text(now)),
        ).fetchall()
    actions = ActionService(store)
    for row in rows:
        stored = actions.get(ctx, ActionId(row["action_id"]))
        if stored is None or stored.redacted:
            continue
        try:
            text = stored.preview
            if text is None and stored.payload is not None:
                text = render_preview(stored.payload)
        except PaError:
            text = None
        if text:
            lines.append(PendingLine("approval", str(stored.action_id), notice_title(text)))
    return tuple(lines[:MAX_PENDING])


def _problem_lines(store: Store, ctx: TrustedContext, now: datetime) -> tuple[ProblemLine, ...]:
    """One line per source with a problem, from the same read `john status` uses."""
    lines: list[ProblemLine] = []
    for status in read_status(store, ctx, now).connections:
        connection = store.connections.get_connection(ctx, ConnectionId(status.connection_id))
        provider = "source" if connection is None else connection.provider
        detail = sync_detail(status, now).lstrip(", ")
        if status.state is not ConnectionState.ACTIVE:
            detail = status.state.value + (f", {detail}" if detail else "")
        if detail:
            lines.append(ProblemLine(provider, detail))
    return tuple(lines[:MAX_PROBLEMS])


def _week_score(store: Store, ctx: TrustedContext, now: datetime) -> WeekScore | None:
    """Tasks noticed, closed and cancelled in the owner's last seven days, from the events.

    The rule: a task counts as closed (or cancelled) only if it is in that state now, so a task
    closed and reopened is not counted and one closed, reopened and closed again counts once,
    timed from the closing that stands (the latest in the week)."""
    start, end = to_text(week_start(now)), to_text(now)
    with store.db.reader() as conn:
        noticed = conn.execute(
            "SELECT COUNT(*) FROM obligation_events WHERE owner_id = ? AND revision = 1"
            " AND recorded_at >= ? AND recorded_at <= ?",
            (ctx.owner_id, start, end),
        ).fetchone()[0]
        ended = conn.execute(
            "SELECT e.to_state, o.closure, MAX(e.recorded_at) AS at, (SELECT f.recorded_at"
            " FROM obligation_events f WHERE f.obligation_id = e.obligation_id"
            " AND f.revision = 1) AS first FROM obligation_events e JOIN obligations o"
            " ON o.owner_id = e.owner_id AND o.obligation_id = e.obligation_id"
            " AND o.state = e.to_state WHERE e.owner_id = ?"
            " AND e.to_state IN ('closed', 'cancelled') AND e.recorded_at >= ?"
            " AND e.recorded_at <= ? GROUP BY e.obligation_id, e.to_state",
            (ctx.owner_id, start, end),
        ).fetchall()
    closed = [r for r in ended if r["to_state"] == "closed"]
    receipt = sum(1 for r in closed if r["closure"] != "owner_verified")
    cancelled = len(ended) - len(closed)
    if not (noticed or closed or cancelled):
        return None
    hours = [(from_text(r["at"]) - from_text(r["first"])).total_seconds() / 3600 for r in closed]
    return WeekScore(
        noticed, receipt, len(closed) - receipt, cancelled, median(hours) if hours else None
    )


def _unused_notes(
    store: Store, ctx: TrustedContext, now: datetime
) -> tuple[tuple[NoteLine, ...], int]:
    """Notes the owner did not pin that nothing has used for 60 days: the three longest unused
    and the total. Read only; the owner decides, nothing is forgotten here."""
    with store.db.reader() as conn:
        found = conn.execute(
            "SELECT note_id, text FROM owner_notes WHERE owner_id = ? AND kind IN (?, ?)"
            " AND source <> 'owner_stated' AND last_used_at < ? ORDER BY last_used_at, note_id",
            (
                ctx.owner_id,
                NoteKind.NOTE.value,
                NoteKind.PROFILE.value,
                to_text(now - UNUSED_NOTE_AFTER),
            ),
        ).fetchall()
    lines = tuple(NoteLine(r["note_id"], notice_title(r["text"])) for r in found[:MAX_UNUSED_NOTES])
    return lines, len(found)


def local_midnight(day: date, tz: tzinfo) -> datetime:
    """The UTC instant a local day starts: windows end at the next local midnight, not 24 hours
    on, because a daylight-saving day has 23 or 25."""
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC)


def build_digest(
    store: Store, ctx: TrustedContext, now: datetime, kind: BriefingKind
) -> BriefingDigest:
    """Read the owner's day (or week) into typed lines. Blocking; reads only."""
    tz = zone()
    today = now.astimezone(tz).date()
    if kind is BriefingKind.DAILY:
        events, events_more = _event_lines(
            store,
            ctx,
            local_midnight(today, tz),
            local_midnight(today + timedelta(days=1), tz),
            tz,
            with_date=False,
        )
        horizon = today
    else:
        events, events_more = _event_lines(
            store,
            ctx,
            local_midnight(today + timedelta(days=1), tz),
            local_midnight(today + timedelta(days=8), tz),
            tz,
            with_date=True,
        )
        horizon = today + timedelta(days=7)
    due: list[TaskLine] = []
    overdue: list[TaskLine] = []
    stale: list[TaskLine] = []
    waiting: list[TaskLine] = []
    weekly_view = kind is BriefingKind.WEEKLY
    for obligation in ObligationRepository(store.db).list_obligations(ctx):
        if obligation.state not in _OPEN_TASK_STATES or not is_open(obligation.state):
            continue
        day = _local_day(obligation.due, tz)
        if obligation.state is ObligationState.WAITING_EXTERNAL:
            # Its own section: what others owe the owner is not the owner's overdue or stale. The
            # daily lists only what needs a nudge today (late, or due today); the weekly all.
            late = day is not None and day < today
            if weekly_view or late or day == today:
                # The weekly's stale rule, kept so the app's Today can still place the task.
                idle = (
                    weekly_view
                    and not late
                    and not (day is not None and day <= horizon)
                    and now - obligation.updated_at > STALE_AFTER
                )
                waiting.append(replace(_task_line(obligation, day), late=late, stale=idle))
        elif day is not None and day < today:
            overdue.append(_task_line(obligation, day))
        elif day is not None and (day == today if kind is BriefingKind.DAILY else day <= horizon):
            due.append(_task_line(obligation, day))
        elif kind is BriefingKind.WEEKLY and now - obligation.updated_at > STALE_AFTER:
            stale.append(_task_line(obligation, day))
    key = lambda line: (line.due or "", line.obligation_id)  # noqa: E731 - a sort key
    # Late first, then dated before undated.
    waiting_key = lambda t: (not t.late, t.due is None, t.due or "", t.obligation_id)  # noqa: E731
    unused, unused_total = _unused_notes(store, ctx, now) if weekly_view else ((), 0)
    return BriefingDigest(
        kind=kind,
        day=today,
        events=events,
        due=tuple(sorted(due, key=key)[:MAX_TASKS]),
        overdue=tuple(sorted(overdue, key=key)[:MAX_TASKS]),
        stale=tuple(sorted(stale, key=key)[:MAX_TASKS]),
        pending=_pending_lines(store, ctx, now),
        problems=_problem_lines(store, ctx, now),
        events_more=events_more,
        due_more=max(0, len(due) - MAX_TASKS),
        overdue_more=max(0, len(overdue) - MAX_TASKS),
        stale_more=max(0, len(stale) - MAX_TASKS),
        waiting=tuple(sorted(waiting, key=waiting_key)[:MAX_TASKS]),
        waiting_more=max(0, len(waiting) - MAX_TASKS),
        score=_week_score(store, ctx, now) if weekly_view else None,
        unused_notes=unused,
        unused_notes_total=unused_total,
    )


# --- text -----------------------------------------------------------------------------------


def digest_prompt(
    digest: BriefingDigest, marker: str | None = None, language: str | None = None
) -> str:
    """The model's input: sections of `- item` lines, from typed fields only (titles cleaned).

    The items sit in a data fence whose marker is random per call, like the chat pack: a calendar
    title or a message-derived task title is a stranger's text, and it cannot close the fence
    (review B, M5). The owner's saved language preference, when there is one, is a quoted line
    of its own, outside the fence."""
    due_heading = "Due today" if digest.kind is BriefingKind.DAILY else "Due this week"
    handles = _handles(digest)
    sections: list[tuple[str, list[str]]] = [
        ("Calendar", [f"{e.when} {e.title}" for e in digest.events]),
        (due_heading, [_task_text(t, handles) for t in digest.due]),
        ("Overdue", [_task_text(t, handles) for t in digest.overdue]),
        ("Stale", [_task_text(t, handles) for t in digest.stale]),
        (
            "Waiting on others",
            [_task_text(t, handles) + (" LATE" if t.late else "") for t in digest.waiting],
        ),
        (
            "Waiting for you",
            [f"{p.kind} {_shown_ref(p, handles)}: {p.summary}" for p in digest.pending],
        ),
        ("Sources", [f"{p.source}: {p.detail}" for p in digest.problems]),
    ]
    body: list[str] = []
    for heading, items in sections:
        if items:
            body.append(f"{heading}:")
            body.extend(f"- {strip_special(item)}" for item in items)
    fence = fenced(marker or new_fence_marker(), "briefing", body)
    head = f"Briefing: {digest.kind.value}, {digest.day.isoformat()}"
    if language:
        head += f"\nOwner's language preference: {json.dumps(clean_message(language)[:60])}"
    return f"{head}\n{fence}"


def _handles(digest: BriefingDigest) -> dict[str, str]:
    """The handle of every task the digest shows (D11.10): what the owner reads and types, so
    it is what the model is given and what the message must repeat. An approval's ref is an
    action ID and stays whole, because an approval binds to the full ID."""
    return task_handles(
        [t.obligation_id for t in (*digest.due, *digest.overdue, *digest.stale, *digest.waiting)]
        + [p.ref for p in digest.pending if p.kind == "proposal"]
    )


def _shown_ref(item: PendingLine, handles: dict[str, str]) -> str:
    return handles[item.ref] if item.kind == "proposal" else item.ref


def _task_text(task: TaskLine, handles: dict[str, str]) -> str:
    due = "" if task.due is None else f" (due {task.due})"
    return f"{handles[task.obligation_id]} [{task.kind}] {task.title}{due}"


def _truncate(styled: Styled, limit: int) -> Styled:
    """`styled` cut to `limit` characters with an ellipsis; spans cut by the cut are dropped."""
    if len(styled.text) <= limit:
        return styled
    keep = limit - 1
    spans = tuple(span for span in styled.spans if span.end <= keep)
    return Styled(styled.text[:keep] + "\u2026", spans)


def render_digest(digest: BriefingDigest, language: str | None = None) -> Styled:
    """The code-rendered briefing: the same sections in short phrases from the catalogue, no
    model involved. Never empty for a digest with content.

        \U0001f4c5 Daily briefing \u00b7 2026-11-02

        Calendar
        09:00\u201310:00 Planning sync

        Due today
        \u2708\ufe0f Call the plumber \u00b7 #seed_1

    One item per line, a blank line between groups, each handle once and last as code. Titles were
    cleaned when the digest was built (`notice_title`)."""
    heading = label(
        "briefing_daily" if digest.kind is BriefingKind.DAILY else "briefing_weekly", language
    )
    due_heading = label(
        "briefing_due_today" if digest.kind is BriefingKind.DAILY else "briefing_due_week",
        language,
    )
    builder = StyledBuilder().add("\U0001f4c5 ").add(heading, Mark.STRONG).add(" \u00b7 ")
    builder.date(digest.day)

    def section(name: str) -> None:
        builder.add("\n\n").add(name, Mark.STRONG)

    handles = _handles(digest)

    def more(cut: int) -> None:
        if cut:
            builder.add(f"\n+{cut} {label('more', language)}")

    def task(line: TaskLine) -> None:
        builder.add(f"\n{kind_glyph(line.kind)} {line.title}")
        if line.due is not None:
            builder.add(" \u00b7 ").date(date.fromisoformat(line.due))
        if line.late:
            builder.add(f" \u00b7 {label('briefing_late', language)}")
        builder.add(" \u00b7 ").add(handles[line.obligation_id], Mark.CODE)

    if digest.events:
        section(label("briefing_calendar", language))
        for event in digest.events:
            when = event.when.replace("-", "\u2013").replace("all day", label("all_day", language))
            builder.add(f"\n{when} {event.title}")
        more(digest.events_more)
    for name, lines, cut in (
        (due_heading, digest.due, digest.due_more),
        (label("briefing_overdue", language), digest.overdue, digest.overdue_more),
        (label("briefing_stale", language), digest.stale, digest.stale_more),
        (label("briefing_waiting_others", language), digest.waiting, digest.waiting_more),
    ):
        if lines:
            section(name)
            for line in lines:
                task(line)
            more(cut)
    if digest.pending:
        section(label("briefing_waiting", language))
        for item in digest.pending:
            builder.add(f"\n{GLYPHS[Marker.WAITING][0]} {item.summary} \u00b7 ")
            builder.add(_shown_ref(item, handles), Mark.CODE)
    if digest.problems:
        section(label("briefing_sources", language))
        for problem in digest.problems:
            builder.add(f"\n{GLYPHS[Marker.UNKNOWN][0]} {problem.source}: {problem.detail}")
    footer = _footer(digest, language)
    room = MAX_MESSAGE_CHARS - len(footer.text)
    return StyledBuilder().append(_truncate(builder.build(), room)).append(footer).build()


def _footer(digest: BriefingDigest, language: str | None) -> Styled:
    """The weekly facts code owns: the score and the unused notes ('' when there are none). The
    model never words them, so a number cannot be misquoted. They are added whole after the
    body, which is cut to leave room for them, never the other way round."""
    builder = StyledBuilder()
    score = digest.score
    if score is not None:
        parts = [
            f"{score.noticed} {label('score_noticed', language)}",
            f"{score.receipt} {label('score_receipt', language)}",
            f"{score.owner_word} {label('score_owner', language)}",
            f"{score.cancelled} {label('score_cancelled', language)}",
        ]
        if score.median_hours is not None:
            hours = score.median_hours
            span = f"{round(hours)} h" if hours < 48 else f"{round(hours / 24)} d"
            parts.append(f"{label('score_median', language)} {span}")
        builder.add("\n\n").add(label("briefing_score", language), Mark.STRONG)
        builder.add("\n" + " \u00b7 ".join(parts))
    if digest.unused_notes:
        builder.add("\n\n").add(label("briefing_unused_notes", language), Mark.STRONG)
        builder.add(f" \u00b7 {digest.unused_notes_total}")
        for note in digest.unused_notes:
            builder.add(f"\n{note.text} \u00b7 ")
            builder.add(f"/memory forget #{note_short_id(note.note_id)}", Mark.CODE)
    return builder.build()


# Structure the briefer's text may not contain, whatever the digest says (review B, M5): a link,
# an address, a slash command or a code span. The briefing reaches the owner as John's own,
# trusted voice, so a stranger's title must not be able to put a way out of the app in it.
_LINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|\bwww\.|\bmailto:|[\w.+-]+@[\w-]+\.\w")
_COMMAND = re.compile(r"(?:^|\s)/[A-Za-z]|`")
_ID = re.compile(r"\b(?:obl|act)_\w+|#\w+")  # an ID or a task handle
_CLOCK = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?![\d:])")


def foreign_content(text: str, prompt: str) -> bool:
    """True when the model's `text` holds a link, an address, a command, or an ID or a clock time
    that the digest it was given does not hold. Checked by structure, never by words: the message
    may say anything about the items, but it may not name one that is not there."""
    if _LINK.search(text) or _COMMAND.search(text):
        return True
    return any(found not in prompt for pattern in (_ID, _CLOCK) for found in pattern.findall(text))


_CLOCK_TIME = re.compile(r"\b\d{1,2}:\d{2}\b")


def _digest_facts(digest: BriefingDigest) -> tuple[set[str], set[str]]:
    """The times and the IDs the digest holds: what a faithful message must repeat."""
    times: set[str] = set()
    for event in digest.events:
        times.update(_CLOCK_TIME.findall(event.when))
    handles = _handles(digest)
    ids = set(handles.values())
    ids.update(p.ref for p in digest.pending if p.kind != "proposal")
    return times, ids


def _grounded(text: str, digest: BriefingDigest) -> bool:
    """True when the message repeats every time and task ID of the digest and names no clock
    time that is not in it. Structure only (clock times and IDs), never the words: a model that
    drops an ID the owner types back, or adds a meeting at another time, is not used."""
    times, ids = _digest_facts(digest)
    if any(identifier not in text for identifier in ids) or any(t not in text for t in times):
        return False
    return all(_normal_time(found) in times for found in _CLOCK_TIME.findall(text))


def _normal_time(found: str) -> str:
    hour, _, minute = found.partition(":")
    return f"{int(hour):02d}:{minute}"


def _usable(text: str, digest: BriefingDigest) -> str | None:
    """The model's text if it is a plausible message that stays inside the digest, else None
    (code renders the list)."""
    cleaned = clean_message(text)
    if not cleaned or len(cleaned) > MAX_MESSAGE_CHARS:
        return None
    if cleaned.count("\n") + 1 > MAX_MESSAGE_LINES:
        return None
    return cleaned if _grounded(cleaned, digest) else None


def clean_message(text: str) -> str:
    """Printable text with line breaks kept: control and format characters other than newline
    are dropped, so a model cannot hide anything in the message."""
    import unicodedata

    kept = [
        char
        for char in text.replace("\r", "")
        if char == "\n" or unicodedata.category(char)[0] != "C"
    ]
    return "\n".join(line.rstrip() for line in "".join(kept).strip().split("\n"))


async def compose(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    model: Model | None,
    digest: BriefingDigest,
    key: str,
    *,
    model_lock: anyio.Lock | None = None,
    language: str | None = None,
) -> tuple[Styled, bool]:
    """`(text, used_model)`. One model call at most, counted against a keyed episode before it is
    sent. Any failure, an over-budget prompt included, or a text that leaves the digest, falls
    back to `render_digest`. `language` is the owner's saved language preference: the model is
    told to write in it, and the code list uses it when it is a language tag."""
    fallback = render_digest(digest, primary_language(language))
    if model is None or not is_guarded_model(model):
        return fallback, False
    template = load_template(BRIEFER_TEMPLATE_FILE)
    prompt = digest_prompt(digest, language=language)
    # Counted before the call: Ollama truncates silently above the context.
    if estimate_tokens(template.body + prompt) > TRIAGE_BUDGET.input_limit:
        return fallback, False
    lock = model_lock if model_lock is not None else anyio.Lock()
    try:
        async with lock:
            text = await _call(ctx, store, clock, model, template.body, prompt, key)
    except (PaError, UnexpectedModelBehavior, ValidationError, ModelAPIError, TimeoutError) as exc:
        _LOG.warning("briefing composed by code: model call failed (%s)", type(exc).__name__)
        return fallback, False
    usable = None if text is None else _usable(text, digest)
    if usable is not None and foreign_content(usable, prompt):
        _LOG.warning("briefing composed by code: model text named something not in the digest")
        usable = None
    if usable is None:
        return fallback, False
    footer = _footer(digest, primary_language(language))
    room = MAX_MESSAGE_CHARS - len(footer.text)
    if len(usable) > room:
        # Clip the model's text, never the footer; a clip that loses an ID or a time the digest
        # holds is not used (the code list is).
        usable = usable[: room - 1].rstrip() + "\u2026"
        if not _grounded(usable, digest):
            return fallback, False
    return StyledBuilder().add(usable).append(footer).build(), True


async def _call(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    model: Model,
    instructions: str,
    prompt: str,
    key: str,
) -> str | None:
    episodes = EpisodeRepository(store.db)
    budget = episodes.get_or_create_keyed(ctx, f"briefing:{key}", clock.now())
    budget.check_call()
    reserved = budget.charged(active_ms=0)
    episodes.save(ctx, reserved, clock.now())  # counted before the call is sent
    timeout = min(_MODEL_TIMEOUT_S, reserved.remaining_ms / 1000)
    agent: Agent[None, str] = Agent(model, output_type=str, instructions=instructions, retries=0)
    started = clock.monotonic()
    given_back = False
    try:
        with fail_after(timeout):
            result = await agent.run(
                prompt,
                model_settings=BRIEFER.settings(timeout_s=timeout),
                usage_limits=BRIEFER.usage_limits(),
                usage=RunUsage(),
            )
    except ModelAPIError as exc:
        if not never_reached_model(exc):
            raise
        with store.writer.transaction() as conn:
            EpisodeRepository.release_call_in(
                conn, ctx, reserved.episode_id, reserved.calls_used, clock.now()
            )
        given_back = True
        return None
    finally:
        if not given_back:
            active_ms = max(0, math.ceil((clock.monotonic() - started) * 1000))
            episodes.save(
                ctx,
                reserved.model_copy(update={"active_ms_used": reserved.active_ms_used + active_ms}),
                clock.now(),
            )
    return result.output


# --- delivery -------------------------------------------------------------------------------


class BriefingOutcome(StrEnum):
    NOT_DUE = "not_due"
    HELD = "held"  # the channel asked not to be used now
    EMPTY = "empty"  # nothing to say: nothing sent, nothing recorded
    SENT = "sent"
    RESUMED = "resumed"  # a stored, unsent briefing was dispatched
    DONE = "done"  # already sent today (or may have been): nothing to do
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BriefingReport:
    outcome: BriefingOutcome
    used_model: bool = False
    follow_ups: int = 0


def _stored_notice(
    store: Store, ctx: TrustedContext, adapter: OwnerChannelAdapter, intent_key: str
) -> tuple[ActionId, ActionState] | None:
    """The briefing notice under `intent_key`, whatever it said: the effect key does not depend
    on the text."""
    from pa.core.models import logical_effect_key

    probe = notify_owner_payload(ctx.owner_id, target=adapter.chat_id, text="-")
    effect_key = logical_effect_key(probe, intent_key)
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT action_id, state FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
            " AND effect_occurrence = 1",
            (ctx.owner_id, effect_key),
        ).fetchone()
    return None if row is None else (ActionId(row["action_id"]), ActionState(row["state"]))


def _dispatch_stored(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    action_id: ActionId,
    state: ActionState,
) -> bool:
    """Send a stored briefing that was not sent. True when it was confirmed."""
    outbox = Outbox(store)
    try:
        if state is ActionState.READY:
            return (
                outbox.dispatch(ctx, action_id, adapter, clock.now()).outcome.value == "confirmed"
            )
        if state is ActionState.KNOWN_NOT_SENT:
            stored = ActionService(store).get(ctx, action_id)
            if stored is not None and stored.attempts >= MAX_ATTEMPTS:
                return False
            result = outbox.retry_known_not_sent(ctx, action_id, adapter, clock.now())
            return result.outcome.value == "confirmed"
    except PaError:
        return False
    return False


def _store_and_send(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    text: str | Styled,
    intent_key: str,
    *,
    template: str,
    buttons: Sequence[ButtonKind] = (),
    obligation: Obligation | None = None,
) -> bool:
    """Propose one notice under `intent_key` and dispatch it. True when it went out now."""
    styled = Styled(text) if isinstance(text, str) else text
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=styled.text,
        template=template,
        obligation_id=None if obligation is None else obligation.obligation_id,
        obligation_revision=None if obligation is None else obligation.revision,
        format=styled.format(),
    )
    if buttons:
        payload = with_buttons(payload, notice_buttons(ctx.owner_id, intent_key, tuple(buttons)))
    now = clock.now()
    try:
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
    except PaError:
        return False
    return _dispatch_stored(store, ctx, adapter, clock, proposed.proposal.action_id, proposed.state)


def _follow_ups(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    digest: BriefingDigest,
    key: str,
) -> int:
    """The buttons the briefing promises: one notice per pending item, at most `MAX_FOLLOW_UPS`."""
    sent = 0
    obligations = ObligationRepository(store.db)
    for item in digest.pending[:MAX_FOLLOW_UPS]:
        if send_hold(adapter) is not None:
            break
        if item.kind == "proposal":
            obligation = obligations.get_obligation(ctx, item.ref)
            if (
                obligation is None
                or obligation.state is not ObligationState.PROPOSED
                or obligation.revision != item.revision
            ):
                continue
            ok = _store_and_send(
                store,
                ctx,
                adapter,
                clock,
                render_new_task_notice(obligation),
                f"briefing_item:{key}:{obligation.obligation_id}:{obligation.revision}",
                template=FOLLOW_UP_TEMPLATE,
                buttons=(ButtonKind.ACCEPT, ButtonKind.DISMISS, ButtonKind.WHY),
                obligation=obligation,
            )
            sent += 1 if ok else 0
        else:
            try:
                shown = TelegramConfirmations(ctx, store, adapter, clock).present(
                    ConfirmationRequest(item.ref)
                )
            except PaError:
                continue
            # `asked` is also the answer for a notice shown earlier (one per action, never two).
            sent += 1 if shown.status is ConfirmationStatus.ASKED else 0
    return sent


def _saved_language(store: Store, clock: Clock, ctx: TrustedContext) -> str | None:
    """The owner's saved language preference (the profile line under the `language` key), if any."""
    try:
        found = OwnerNotes(store, clock).get_by_key(ctx, NoteKind.PROFILE, FactKey.LANGUAGE.value)
    except (PaError, sqlite3.Error):
        return None
    return None if found is None else found.text


async def deliver_briefing(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    *,
    quiet: QuietHours | None,
    daily: bool = True,
    weekly: bool = True,
    model: Model | None = None,
    model_lock: anyio.Lock | None = None,
    blocking: Callable[[Callable[[], Any]], Awaitable[Any]] | None = None,
) -> BriefingReport:
    """Send the briefing that is owed now, once per kind and local day. See the module text for
    the order of steps and what a crash at each leaves behind."""
    run: Callable[[Callable[[], Any]], Awaitable[Any]] = (
        blocking if blocking is not None else _inline
    )
    now = clock.now()
    owed = due_briefing(now, quiet=quiet, daily=daily, weekly=weekly)
    if owed is None:
        return BriefingReport(BriefingOutcome.NOT_DUE)
    kind, key = owed
    if send_hold(adapter) is not None or store.recovery.is_recovering():
        return BriefingReport(BriefingOutcome.HELD)
    intent_key = f"briefing:{key}"

    def look() -> tuple[BriefingOutcome | None, BriefingDigest | None]:
        found = _stored_notice(store, ctx, adapter, intent_key)
        if found is not None:
            action_id, state = found
            if state in (ActionState.READY, ActionState.KNOWN_NOT_SENT):
                sent = _dispatch_stored(store, ctx, adapter, clock, action_id, state)
                return (BriefingOutcome.RESUMED if sent else BriefingOutcome.FAILED), None
            return BriefingOutcome.DONE, None
        digest = build_digest(store, ctx, now, kind)
        return (BriefingOutcome.EMPTY, None) if digest.is_empty else (None, digest)

    outcome, digest = await run(look)
    if outcome is not None or digest is None:
        return BriefingReport(outcome or BriefingOutcome.FAILED)
    language = await run(lambda: _saved_language(store, clock, ctx))
    text, used_model = await compose(
        ctx, store, clock, model, digest, key, model_lock=model_lock, language=language
    )

    def send() -> BriefingReport:
        sent = _store_and_send(
            store, ctx, adapter, clock, text, intent_key, template=BRIEFING_TEMPLATE
        )
        if not sent:
            return BriefingReport(BriefingOutcome.FAILED, used_model)
        return BriefingReport(
            BriefingOutcome.SENT,
            used_model,
            _follow_ups(store, ctx, adapter, clock, digest, key),
        )

    report: BriefingReport = await run(send)
    return report


async def _inline(fn: Callable[[], Any]) -> Any:
    return fn()


__all__ = [
    "BRIEFER_TEMPLATE_FILE",
    "BriefingDigest",
    "BriefingKind",
    "BriefingOutcome",
    "BriefingReport",
    "build_digest",
    "deliver_briefing",
    "due_briefing",
    "render_digest",
]
