"""The screens: every `draw_*` takes a `Ui` and a view and prints; none reads a service.

They follow `docs/delivery/john-cli-design.md` section 4. A screen leads with state, then detail,
and ends in the next action or an explicit "nothing to do". Problem rows are followed by a fix
line. Wording that differs from the mock-ups is listed in the slice report.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from rich.cells import cell_len
from rich.text import Text

from pa import __version__
from pa.channel import tools_text
from pa.cli import voice
from pa.cli.appearance import TerminalRow, draw_terminal_group
from pa.cli.art import BannerFacts
from pa.cli.render import (
    Column,
    Fix,
    Marker,
    Row,
    Ui,
    fmt_day_time,
    fmt_in,
    fmt_when,
    overdue_days,
    plural,
    safe_text,
    short_id,
    shorten_path,
    t,
)
from pa.cli.theme import ASCII, UNICODE, Role, ascii_safe
from pa.cli.views import (
    BannerView,
    DoctorView,
    InboxView,
    LogEntry,
    LogsView,
    SectionsView,
    StatusView,
    TaskItem,
    TasksView,
    VRow,
    WhyView,
    command_of,
    log_time,
    task_due_text,
)
from pa.mcp_client import words
from pa.obligations.steps import step_words
from pa.obligations.trail import (
    ActionEntry,
    ChatReplyEntry,
    ClosureEntry,
    DecisionEntry,
    DispatchEntry,
    LinkEntry,
    PreparationEntry,
    ReceiptEntry,
    RedactionEntry,
    ReminderEntry,
    RevisionEntry,
    RunEntry,
    SourceEntry,
    StepEntry,
    TextState,
    Trail,
    TrailEntry,
    displayable,
)
from pa.ops.doctor import Status
from pa.ops.tools_catalog import Mark, McpServerEntry, McpToolEntry, ToolsOverview

_MASKED = re.escape(UNICODE.mask) + "|" + re.escape(ASCII.mask)
_TOKEN = re.compile(rf"(@\w{{3,}}|(?:{_MASKED}){{5}}\d*)")
_ID = re.compile(r"\b(?:obl|act|con|job|evt|ent|fct|run)_[A-Za-z0-9_]+")
MAX_WORD = 30


def mode_label(mode: str) -> str:
    return "demo mode" if mode == "fixture" else f"{mode} mode"


def with_ids(ui: Ui, text: str, taken: Sequence[str] = ()) -> Text:
    """A sentence in which every long ID is shown short and in the `id` style."""
    out = Text()
    last = 0
    for match in _ID.finditer(text):
        out.append_text(t(text[last : match.start()]))
        out.append_text(t((short_id(match.group(), taken), Role.ID)))
        last = match.end()
    out.append_text(t(text[last:]))
    return out


def styled_detail(text: str) -> Text:
    """A row's detail with bot names and masked accounts in the `id` style."""
    out = Text()
    for index, piece in enumerate(_TOKEN.split(text)):
        if piece:
            out.append_text(t((piece, Role.ID)) if index % 2 else t(piece))
    return out


def _row_from(ui: Ui, row: VRow) -> Row:
    compact = ui.profile.compact
    fix = row.fix_compact if compact and row.fix_compact is not None else row.fix
    detail = row.detail_compact if compact and row.detail_compact is not None else row.detail
    return Row(
        row.marker,
        row.label,
        styled_detail(detail),
        tuple(ui.fix_copy(line) for line in fix),
        row.verbose,
    )


def _label_cell(label: str) -> Text:
    """Bot names, like IDs, are copyable tokens: drawn in the `id` style."""
    return t((label, Role.ID)) if label.startswith("@") else t(label)


# --- the session ------------------------------------------------------------------------------


def draw_demo_block(ui: Ui, env_path: str | None) -> None:
    ui.note(
        Marker.ATTENTION,
        ("Demo mode.", Role.BOLD),
        " John AI uses synthetic data and none of your accounts.",
    )
    where = env_path or ".env"
    ui.fix(ui.fix_copy(f"To use your own accounts, set `PA_MODE=personal` in {where}"), indent=2)


def mode_fact(ui: Ui, mode: str, owner: str | None) -> Text:
    """ "personal mode", the owner and a separator, with the mode in `warn` when it is demo mode."""
    shown = (mode_label(mode), Role.WARN) if mode == "fixture" else mode_label(mode)
    sep = f" {ui.glyphs.sep} "
    return t(shown, (sep, Role.MUTED), owner) if owner else t(shown)


def tagline(*, hosted: bool | None) -> Text:
    """The line under the product name. "local" is shown only when inference is known to stay
    on this computer (AD-34 section 6): `False` says so, `True` says it does not, and `None`
    says the caller cannot tell, which is treated like not local."""
    return t(("your local assistant" if hosted is False else "your assistant", Role.MUTED))


def banner_facts(
    ui: Ui,
    title: str,
    *,
    mode: str | None,
    owner: str,
    now: datetime | None,
    version: str,
    hosted: bool = False,
) -> BannerFacts:
    """The facts beside the art (v2 section 1.1): product and version, the mode and owner, the
    local date and time. Facts only: nothing that changes between runs, nothing from the network."""
    sep = f" {ui.glyphs.sep} "
    facts: list[Text] = []
    if mode is not None:
        facts.append(mode_fact(ui, mode, owner))
    clock = None if now is None else fmt_day_time(now, sep if ui.profile.unicode else " ")
    if clock:
        facts.append(t((clock, Role.MUTED)))
    return BannerFacts(
        t((title, Role.BOLD), " ", (version, Role.MUTED)),
        tagline(hosted=hosted),
        tuple(facts),
    )


def draw_john_help(
    ui: Ui,
    text: str,
    groups: Sequence[str],
    *,
    version: str = __version__,
    hosted: bool | None = None,
) -> None:
    """`john --help` on a terminal: the small banner, then the plain help text with its group
    headings in `accent` and each verb or flag in `cmd`. Nothing is added or reworded (P12): the
    plain text is `parser.john_help()`."""
    facts = BannerFacts(
        t(("John AI", Role.BOLD), " ", (version, Role.MUTED)),
        facts=(tagline(hosted=hosted),),
    )
    if ui.banner(facts, small=True):
        ui.blank()
    headings = {*groups, "Options (before or after the command)"}
    for line in text.splitlines():
        if line in headings:
            ui.heading(line)
        elif line.startswith("  ") and not line.startswith("   ") and line.strip():
            verb = line.split()[0]
            gap = len(line) - len(line.lstrip()) + len(verb)
            tail = line[gap:]
            # The indent is given to `ui.line`, not written into the text: a row too long for
            # the screen (60 columns) is wrapped, and wrapping drops leading spaces, which put
            # the row and its continuation at the left edge. The rest hangs under the
            # description, or under the verb when that column leaves too little room.
            ui.line(t((verb, Role.CMD), tail), indent=2, hang=_help_hang(ui, line))
        elif line:
            lead = len(line) - len(line.lstrip())
            ui.line(t(line.lstrip()), indent=lead, hang=lead if lead < ui.width // 2 else 4)
        else:
            ui.blank()


_HELP_COLUMNS = re.compile(r"\S {2,}(?=\S)")


def _help_hang(ui: Ui, line: str) -> int:
    """Where the continuation of a wrapped help row starts: the column of its description,
    which the plain help separates from the command by two spaces or more."""
    found = _HELP_COLUMNS.search(line, 2)
    column = found.end() if found else 4
    return column if column < ui.width // 2 else 4


def draw_banner(
    ui: Ui,
    view: BannerView,
    *,
    tab_hint: bool,
    version: str = __version__,
    keys_hint: bool = False,
) -> None:
    demo = view.mode == "fixture"
    facts = banner_facts(
        ui,
        "John AI",
        mode=view.mode,
        owner=view.owner,
        now=view.now,
        version=version,
        hosted=view.hosted,
    )
    if not ui.banner(facts):
        ui.title(
            "John AI",
            (mode_label(view.mode), Role.WARN) if demo else mode_label(view.mode),
            view.owner,
        )
    ui.blank()
    width = max(len(row.text) for row in view.rows) + 2
    for row in view.rows:
        line = t(ui.marker(row.marker), " ", row.text)
        if row.extra:
            line = t(line, " " * (width - len(row.text)), _muted_copy(ui, row.extra))
        elif row.fix:
            line = t(line, " " * (width - len(row.text)))
        if row.fix:
            line = t(line, (ui.glyphs.fix, Role.MUTED), " ", ui.copy_line(row.fix))
        ui.line(line, hang=2)
    ui.blank()
    hint = "Type `/help` for commands, `/quit` to leave."
    if keys_hint:
        # prompt_toolkit runs: the hint names its keys (v2 section 2.2). Without it the v1 hint.
        hint = (
            "Ask anything, or type `/` for commands. `Tab` completes, "
            f"`{ui.glyphs.updown[0]}` recalls, `Esc` closes."
        )
    elif tab_hint:
        hint += " Tab completes commands and IDs."
    ui.line(ui.copy_line(hint))


def _muted_copy(ui: Ui, text: str) -> Text:
    """Muted facts; a backticked command inside keeps its command style."""
    out = Text()
    for index, piece in enumerate(ui.program(text).split("`")):
        if piece:
            out.append_text(t((piece, Role.CMD if index % 2 else Role.MUTED)))
    return out


def draw_help(ui: Ui, topic: str | None = None) -> None:
    if topic is None:
        ui.title("John AI help", "type a command, or ask", strip_only=True)
    if topic is not None:
        spec = voice.spec_for(topic.lstrip("/").lower())
        if spec is None:
            draw_unknown_command(ui, topic.lstrip("/"))
            return
        usage = f"/{spec.name}" + (f" {spec.arg}" if spec.arg else "")
        ui.heading(usage)
        ui.para(spec.summary + ".", indent=2)
        if spec.detail:
            ui.para(spec.detail, indent=2)
        return
    column = max(len(f"/{s.name}" + (f" {s.arg}" if s.arg else "")) for s in voice.COMMANDS) + 2
    for group in voice.GROUPS:
        ui.heading(group)
        for spec in voice.COMMANDS:
            if spec.group != group:
                continue
            name = t(("/" + spec.name, Role.CMD))
            if spec.arg:
                name = t(name, " ", (spec.arg, Role.MUTED))
            pad = " " * (column - len(f"/{spec.name}" + (f" {spec.arg}" if spec.arg else "")))
            summary = spec.short if ui.profile.compact and spec.short else spec.summary
            ui.line(name, pad, summary, indent=2, hang=2 + column)
    if ui.profile.decor:
        _help_examples(ui)


def _help_examples(ui: Ui) -> None:
    """Three things to type, so the list ends in a first step (decoration: the list above says
    everything; nothing here is the only place a command is named)."""
    ui.blank()
    ui.heading("Try")
    examples = (
        ("/tasks", "see what you have to do", True),
        ("/why <task>", "see where a task came from", True),
        ("what is on this week?", "or just ask, in your own words", False),
    )
    column = max(len(example) for example, _, _ in examples) + 2  # two columns, like the list above
    for example, what, is_command in examples:
        shown = t((example, Role.CMD)) if is_command else t(example)
        ui.line(
            t(shown, " " * (column - len(example)), (what, Role.MUTED)), indent=2, hang=2 + column
        )


def draw_unknown_command(ui: Ui, word: str, suggestion: str | None = None) -> None:
    typed = word[:MAX_WORD]
    if suggestion:
        ui.note(
            Marker.ATTENTION,
            "Unknown command ",
            (f"/{typed}", Role.CMD),
            ". Did you mean ",
            (f"/{suggestion}", Role.CMD),
            "?",
        )
    else:
        ui.note(
            Marker.ATTENTION,
            "Unknown command ",
            (f"/{typed}", Role.CMD),
            ". ",
            ("/help", Role.CMD),
            " lists the commands.",
        )


def draw_ambiguous_command(ui: Ui, word: str, options: Sequence[str]) -> None:
    names = ", ".join(f"/{o}" for o in options)
    ui.note(Marker.ATTENTION, f"/{word[:MAX_WORD]} could be any of: {names}. Type more letters.")


def draw_free_text(ui: Ui) -> None:
    ui.note(
        Marker.SKIPPED,
        "John AI can answer questions once Telegram is set up. Until then it runs commands: ",
        ("/help", Role.CMD),
        " lists them.",
    )
    ui.fix(ui.fix_copy("`john onboard telegram`"), indent=2)


def draw_reply(ui: Ui, reply: voice.Reply, taken: Sequence[str] = ()) -> None:
    """A reworded command reply: one marker line, then its fix at indent 2. A reply of several
    lines (the `/memory` listing) keeps them: the first carries the marker, the rest are drawn at
    indent 2, so a list is never wrapped into one paragraph."""
    text = reply.text if ui.profile.unicode else ascii_safe(reply.text)
    first, *rest = text.splitlines() or [""]
    ui.line(ui.marker(reply.marker), " ", with_ids(ui, first, taken), hang=2)
    for piece in rest:
        if piece.strip():
            ui.line(with_ids(ui, piece.strip(), taken), indent=2, hang=4)
    if reply.fix:
        ui.fix(ui.fix_copy(reply.fix), indent=2)
    if ui.verbose and reply.category:
        ui.para(f"(category: {reply.category})", indent=2, muted=True)


def _state_cell(state: str) -> Text:
    word = voice.TASK_STATE_WORDS.get(state, state)
    return t((word, Role.WARN)) if state in voice.TASK_STATE_WARN else t(word)


def _duplicate_hints(ui: Ui, items: Sequence[TaskItem], ids: Sequence[str]) -> None:
    """After a list, one line per task that cites a message another open task cites. The only
    action offered is the existing `/dismiss`, on the newest task of the group."""
    for item in items:
        if item.newest_duplicate is None:
            continue
        taken = [*ids, *item.same_source_as]
        others = ", ".join(short_id(o, taken) for o in item.same_source_as)
        ui.line(
            ui.copy_line(
                f"{short_id(item.obligation_id, taken)}: Same message as {others}:"
                f" if it is a duplicate, `/dismiss {short_id(item.newest_duplicate, taken)}`"
            ),
            indent=2,
        )


def draw_tasks(ui: Ui, view: TasksView) -> None:
    now = view.now
    ids = [task.obligation_id for task in (*view.open, *view.proposed)]
    if not view.open and not view.proposed:
        ui.line("No open tasks yet. John AI adds one when it notices something you need to do.")
        return
    shown = {full: short_id(full, ids) for full in ids}
    title = "hidden" if view.titles_hidden else None
    if view.open:
        ui.heading("Your tasks", len(view.open) + view.more_open)
        _task_list(ui, view.open, shown, now, with_state=True, hidden=title)
        if view.more_open:
            ui.line(ui.copy_line(_more_line(view.more_open, explain=True)), indent=2)
        _duplicate_hints(ui, view.open, ids)
    else:
        ui.line("No open tasks yet.")
    if view.proposed:
        ui.blank()
        ui.heading(voice.PROPOSED_HEADING, len(view.proposed) + view.more_proposed)
        _task_list(ui, view.proposed, shown, now, with_state=False, hidden=title)
        if view.more_proposed:
            # when the first group already said how to see them all, this one only counts
            ui.line(
                ui.copy_line(_more_line(view.more_proposed, explain=not view.more_open)),
                indent=2,
            )
        _duplicate_hints(ui, view.proposed, ids)
        first = shown[view.proposed[0].obligation_id]
        ui.blank()
        ui.action_line("Keep it", f"`/accept {first}`", label_width=10)
        ui.action_line("Drop it", f"`/dismiss {first}`", label_width=10)
    if view.titles_hidden:
        ui.blank()
        ui.para("Titles are hidden because minimal replies are on.", indent=2, muted=True)


def task_due_label(ui: Ui, item: TaskItem, now: datetime) -> str:
    """The due date as words: on a terminal a date already past reads `overdue 2d`. The list and
    the pickers of `/tasks` all word it through this one function."""
    return _due_cell(ui, item, now).plain


def _more_line(count: int, *, explain: bool) -> str:
    """`+3 more. john tasks --all lists every task.`; the second cut group of a screen says only
    `+2 more`, so the way to the full list is named once."""
    if not explain:
        return f"+{count} more"
    return f"+{count} more. `john tasks --all` lists every task."


def _due_cell(ui: Ui, item: TaskItem, now: datetime) -> Text:
    """The due date; on a terminal a date already past reads `overdue 2d` in the warning colour.
    The words carry the meaning, the colour only repeats it (P3); a pipe keeps the v1 date."""
    late = overdue_days(item.due, now) if ui.profile.decor else None
    if late is None:
        return t(task_due_text(item, now))
    return t((f"overdue {late}d" + (" (uncertain)" if item.uncertain else ""), Role.WARN))


def _task_list(
    ui: Ui,
    tasks: Sequence[object],
    shown: dict[str, str],
    now: datetime,
    *,
    with_state: bool,
    hidden: str | None,
) -> None:
    from pa.cli.views import TaskItem

    items = [task for task in tasks if isinstance(task, TaskItem)]
    with_steps = any(item.steps_total for item in items)
    if ui.profile.compact:
        word_width = max(
            (len(voice.TASK_STATE_WORDS.get(i.state, i.state)) for i in items), default=0
        )
        for item in items:
            head = t((shown[item.obligation_id], Role.ID))
            if with_state:
                word = voice.TASK_STATE_WORDS.get(item.state, item.state)
                head = t(head, "  ", _state_cell(item.state), " " * (word_width - len(word)))
            head = t(head, "  ", _due_cell(ui, item, now))
            if item.steps_total:
                head = t(head, "  ", f"{item.steps_done}/{item.steps_total}")
            body = t((hidden, Role.MUTED)) if hidden else t(item.title)
            ui.stacked(head, body)
        return
    columns = [Column("ID")]
    if with_state:
        columns.append(Column("State"))
    columns.append(Column("Due"))
    if with_steps:
        columns.append(Column("Steps"))
    columns.append(Column("Task", flex=True))
    rows: list[list[Text | str]] = []
    for item in items:
        row: list[Text | str] = [t((shown[item.obligation_id], Role.ID))]
        if with_state:
            row.append(_state_cell(item.state))
        row.append(_due_cell(ui, item, now))
        if with_steps:
            row.append(f"{item.steps_done}/{item.steps_total}" if item.steps_total else "")
        row.append(t((hidden, Role.MUTED)) if hidden else t(item.title))
        rows.append(row)
    ui.table(columns, rows)


_CLOSES_WHEN = {
    "booking_confirmation": "a booking confirmation arrives",
    "payment_match": "a payment matches",
    "calendar_readback": "the calendar shows it",
    "submission_receipt": "a submission receipt arrives",
    "owner_verified": "you say it is done",
}


def draw_why(ui: Ui, view: WhyView, now: datetime) -> None:
    ui.line(
        t(
            ("Task", Role.ACCENT),
            " ",
            (short_id(view.obligation_id), Role.ID),
            "  ",
            _state_cell(view.state),
        ),
        hang=2,
    )
    hidden = t(("hidden", Role.MUTED))
    evidence = plural(view.evidence_count, "message")
    if view.first_seen is not None:
        evidence += f", first seen {fmt_when(view.first_seen, now)}"
    if view.texts_dropped:
        evidence += f"; the text of {view.texts_dropped} is no longer kept"
    waiting: Text = t("nothing")
    if view.waiting_on:
        awaiting = all(state == "awaiting_approval" for _, state in view.waiting_on)
        parts = [
            t((aid, Role.ID))
            if state == "awaiting_approval"
            else t((aid, Role.ID), f" ({voice.ACTION_PHRASES.get(state, state)})")
            for aid, state in view.waiting_on
        ]
        noun = plural(len(parts), "approval" if awaiting else "action")
        waiting = t(noun)
        for part in parts:
            waiting = t(waiting, ", ", part)
    rows: list[tuple[str, Text]] = [
        ("Title", hidden if view.titles_hidden else t(view.title)),
        ("Due", t(view.due_text)),
        ("Evidence", t(evidence)),
        ("Next step", hidden if view.titles_hidden else t(view.next_step or "none")),
        ("Waiting on", waiting),
    ]
    if view.steps_total:
        rows.insert(3, ("Steps", t(f"{view.steps_done}/{view.steps_total}")))
    if view.awaiting is not None:  # code's words for the closure predicate, never source text
        rows.insert(0, ("Closes when", t(_CLOSES_WHEN.get(view.awaiting, view.awaiting))))
    column = max(len(label) for label, _ in rows) + 1
    for label, value in rows:
        ui.line(t((label.ljust(column), Role.MUTED), " ", value), indent=2, hang=2 + column + 1)
    if ui.verbose:
        ui.para(f"(state {view.state}, revision {view.revision})", indent=2, muted=True)
    if view.titles_hidden:
        ui.para("Titles are hidden because minimal replies are on.", indent=2, muted=True)


# --- the follow-through trail (H4a) -----------------------------------------------------------

MAX_TERMINAL_ENTRIES = 40  # the first TRAIL_FIRST and the newest of the rest, `... N more` between
TRAIL_FIRST = 5
_OUT_OF_RANGE = "time out of range"
_TRAIL_ROLES = {"triage": "reading", "specialist": "preparation", "planner": "planning"}
_TRAIL_KINDS = {
    "message": "message",
    "edit": "edit",
    "delete": "deletion",
    "email": "email",
    "calendar_change": "calendar change",
}
_TRAIL_TEXT = {
    TextState.ERASED: "text erased",
    TextState.RETRACTED: "deleted by the sender",
    TextState.SOURCE_REMOVED: "source removed",
    TextState.DROPPED: "text no longer kept",
    TextState.UNQUOTABLE: "text not readable",
}
_TRAIL_LINKS = {
    "created": "a message made this task",
    "linked": "a message was added to this task",
    "reopened": "a message reopened this task",
    "cancelled": "a message cancelled this task",
    "unchanged": "a message changed nothing",
    "no_match": "a message matched no task",
    "ambiguous": "a message matched several tasks",
}
_TRAIL_ACTORS = {
    "owner": "you",
    "sweep": "John AI's tidy-up",
    "receipt": "a verified receipt",
    "source": "a message",
    "unknown": "unknown",
}
_TRAIL_STATUS = {
    "completed": "done",
    "waiting_user": "waiting for you",
    "waiting_external": "waiting",
    "denied": "denied",
    "unavailable": "unavailable",
    "failed": "failed",
    "budget_exhausted": "out of budget",
    "unknown": "result unknown",
}
_TRAIL_STEP_ORIGINS = {"planner": "added by the planner", "owner": "added by you"}
_TRAIL_STEP_STATES = {"todo": "to do", "done": "done", "skipped": "skipped"}
_TRAIL_REMINDERS = {
    "derived": "reminder planned",
    "snooze": "snoozed reminder",
    "remind": "reminder you asked for",
    "follow_up": "follow-up planned",
}
_TRAIL_CAPABILITIES = {
    "notify_owner": "notice",
    "calendar_move_event": "calendar move",
    "calendar_create_event": "calendar event",
    "calendar_delete_event": "calendar removal",
}
_TRAIL_NOTICES = {
    "reminder": "reminder",
    "reminder_digest": "reminder digest",
    "follow_up": "follow-up",
    "briefing": "briefing",
    "next_step": "next step",
    "new_task": "new task",
    "prepared": "prepared plan",
    "approval_request": "approval request",
}
_TRAIL_MODES = {
    "automatic": "no approval needed",
    "exact": "exact approval",
    "direct": "asked in your chat turn",
    "confirm_token": "Yes button",
}
# `unknown` is never worded as sent: the outcome is not known and it is not retried.
_TRAIL_ACTION_STATES = {
    "proposed": "waiting for your approval",
    "awaiting_approval": "waiting for your approval",
    "ready": "approved, waiting its turn",
    "dispatching": "in progress",
    "confirmed": "done and confirmed",
    "known_not_sent": "not sent",
    "unknown": "outcome unknown, not retried",
    "denied": "denied",
    "expired": "expired",
    "cancelled": "cancelled",
}
_TRAIL_CHANNELS = {
    "cli": "terminal or app",
    "owner_chat": "Telegram",
    "fixture": "a test channel",
    "worker": "a background job",
}
_TRAIL_INTERFACES = {"telegram": "Telegram", "terminal": "the terminal", "app": "the app"}
_TRAIL_DECISIONS = {
    "approved": "approved in {where}",
    "denied": "denied in {where}",
    "confirmed": "confirmed in {where}",
    "declined": "declined in {where}",
    "expired": "confirmation expired",
    "superseded": "confirmation replaced",
    "reissued": "approval renewed in {where}",
    "automatic": "no approval needed",
    "direct": "asked in your chat turn",
}
_TRAIL_PHASES = {
    "accepted": "accepted",
    "delivered": "delivered",
    "read": "read",
    "domain_completed": "completed at the provider",
}
_TRAIL_CLOSED = {
    "receipt": "closed on a verified receipt",
    "owner": "closed by you",
    "unreadable": "closed, proof not readable",
}
_TRAIL_CANCELLED = {
    "owner": "cancelled by you",
    "sweep": "set aside by John AI",
    "source": "cancelled by a message",
    "unreadable": "cancelled, reason not readable",
}
_TRAIL_GAPS = {
    "chat": "chat",
    "owner_facts": "owner facts",
    "skill_learner": "skill learning",
    "briefer": "briefing",
}
_TRAIL_UNAVAILABLE = "Follow-through unavailable: a stored value could not be read."
_TRAIL_NOT_RECORDED = {
    "link_author": "who wrote each link",
    "step_history": "a step's earlier states",
    "edit_interface": "where an edit came from",
}


def _trail_when(value: datetime, now: datetime) -> str:
    """Brussels time with the zone only inside the repeated hour; an absurd provider time is
    named, never converted (`OverflowError` must not wedge `/why`)."""
    return fmt_when(value, now) if displayable(value) else _OUT_OF_RANGE


def _their_time(entry: SourceEntry) -> str | None:
    """The sender's own wall time, when their zone's offset differs from Brussels at that
    instant; None when it adds nothing or cannot be computed."""
    sent = entry.sent
    if not isinstance(sent, datetime) or entry.source_zone is None or not displayable(sent):
        return None
    try:
        theirs = sent.astimezone(ZoneInfo(entry.source_zone))
    except (ValueError, OverflowError, KeyError, OSError):
        return None
    if theirs.utcoffset() == sent.astimezone(_BRUSSELS).utcoffset():
        return None
    month = _MONTH_NAMES[theirs.month - 1]
    return f"sender's time {theirs:%H:%M} on {theirs.day} {month} ({entry.source_zone})"


_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _trail_source(entry: SourceEntry, trail: Trail, verbose: bool) -> tuple[str, list[Text]]:
    if entry.interface is not None:
        who = f"you, in {_TRAIL_INTERFACES[entry.interface.value]}"
    elif entry.from_owner_account:
        who = "you, from your own account"
    else:
        who = "someone else"
    words = [f"{_TRAIL_KINDS.get(entry.event_kind, 'message')} from {who}"]
    words.append(voice.source_name(entry.provider))
    if entry.forwarded:
        words.append("forwarded")
    their = _their_time(entry)
    if their is not None:
        words.append(their)
    elif (
        entry.sent is not None and isinstance(entry.sent, datetime) and not displayable(entry.sent)
    ):
        words.append(f"sent: {_OUT_OF_RANGE}")
    if entry.text is not TextState.KEPT:
        words.append(_TRAIL_TEXT[entry.text])
    if verbose and entry.added_in is not None:
        words.append(f"added in revision {entry.added_in}")
    extra: list[Text] = []
    if entry.text is TextState.KEPT:
        shown = (
            t(("hidden", Role.MUTED)) if entry.quote is None else t(f'"{safe_text(entry.quote)}"')
        )
        extra.append(t(("quoted: ", Role.MUTED), shown))
    return " \u00b7 ".join(words), extra


def _trail_run(entry: RunEntry, verbose: bool) -> str:
    role = _TRAIL_ROLES.get(entry.role or "", "a model run")
    calls = plural(entry.model_calls, "call")
    words = [
        f"{role} [{entry.label}]",
        calls,
        f"{entry.seconds} s",
        _TRAIL_STATUS[entry.status.value],
    ]
    if entry.failure is not None:
        words.append(entry.failure)
    if verbose:
        if entry.revision is not None:
            words.append(f"revision {entry.revision}")
        if entry.attempt is not None:
            words.append(f"attempt {entry.attempt}")
        words.append(entry.model_id)
        if entry.budget is not None:
            b = entry.budget
            words.append(
                f"episode {b.calls_used}/{b.max_calls} calls, "
                f"{b.active_seconds_used}/{b.max_active_seconds} s active"
            )
    return " \u00b7 ".join(words)


def _trail_action(entry: ActionEntry, verbose: bool) -> str:
    what = _TRAIL_CAPABILITIES[entry.capability.value]
    if entry.notice is not None:
        what += f" ({_TRAIL_NOTICES[entry.notice]})"
    words = [f"{what} {short_id(entry.action_id)}"]
    if entry.redacted:
        words.append("content erased")
    else:
        words.append(_TRAIL_MODES[entry.approval_mode.value])
        if entry.payload_hash is not None:
            words.append(entry.payload_hash)
    words.append(f"now: {_TRAIL_ACTION_STATES[entry.state.value]}")
    if entry.cancel_reason is not None:
        words.append(entry.cancel_reason.replace("_", " "))
    if verbose and entry.revision is not None:
        words.append(f"pinned to revision {entry.revision}")
    return " \u00b7 ".join(words)


def _trail_line(
    entry: TrailEntry, trail: Trail, verbose: bool, now: datetime
) -> tuple[str, list[Text]]:
    """The one line an entry draws, and the lines under it (a quote). Words come from the closed
    tables above, never from a stored string except the cleaned quote and step label."""
    match entry:
        case SourceEntry():
            return _trail_source(entry, trail, verbose)
        case LinkEntry():
            return _TRAIL_LINKS[entry.outcome.value], []
        case RevisionEntry():
            state = voice.TASK_STATE_WORDS.get(entry.to_state.value, entry.to_state.value)
            if entry.from_state is None:
                words = f"task created as {state}"
            else:
                words = f"became {state} \u00b7 by {_TRAIL_ACTORS[entry.actor.value]}"
            if verbose:
                words += f" \u00b7 revision {entry.revision} \u00b7 {entry.reason}"
            return words, []
        case RedactionEntry():
            return "source erased, its text was cleared", []
        case RunEntry():
            return _trail_run(entry, verbose), []
        case PreparationEntry():
            word = "ready" if entry.state == "ready" else "set aside"
            return f"preparation {word}", []
        case StepEntry():
            return _trail_step(entry, trail)
        case ReminderEntry():
            words = f"{_TRAIL_REMINDERS[entry.reminder.value]} \u00b7 {entry.state.value}"
            return f"{words} \u00b7 due {_trail_when(entry.run_at, now)}", []
        case ActionEntry():
            return _trail_action(entry, verbose), []
        case DecisionEntry():
            where = _TRAIL_CHANNELS.get(entry.channel.value, "") if entry.channel else ""
            words = _TRAIL_DECISIONS[entry.how.value].format(where=where)
            if entry.for_this_payload is False:
                words += " \u00b7 not for this version of the action"
            return f"{short_id(entry.action_id)} \u00b7 {words}", []
        case DispatchEntry():
            return _trail_dispatch(entry, now), []
        case ReceiptEntry():
            phase = _TRAIL_PHASES[entry.phase]
            return (
                f"receipt: {phase} \u00b7 {short_id(entry.action_id)} \u00b7 {entry.verifier}",
                [],
            )
        case ClosureEntry():
            return _trail_closure(entry), []
        case ChatReplyEntry():
            return f"answered in {_TRAIL_INTERFACES[entry.interface.value]}", []


def _trail_step(entry: StepEntry, trail: Trail) -> tuple[str, list[Text]]:
    origin = (
        f"from the {trail.kind} template"
        if entry.origin.value == "template"
        else _TRAIL_STEP_ORIGINS[entry.origin.value]
    )
    words = f"step {entry.ordinal}: {step_words(entry.step_kind)} \u00b7 {origin}"
    words += f" \u00b7 {_TRAIL_STEP_STATES[entry.state.value]}"
    extra: list[Text] = []
    if entry.label_erased:
        extra.append(t(("step text: ", Role.MUTED), "erased"))
    elif entry.step_kind.value == "custom":
        shown = (
            t(("hidden", Role.MUTED)) if entry.label is None else t(f'"{safe_text(entry.label)}"')
        )
        extra.append(t(("step text: ", Role.MUTED), shown))
    return words, extra


def _trail_dispatch(entry: DispatchEntry, now: datetime) -> str:
    del now
    if entry.outcome is None:
        words = "sending, no outcome recorded"
    elif entry.outcome == "unknown":
        words = _TRAIL_ACTION_STATES["unknown"]
    elif entry.outcome == "known_not_sent":
        words = f"attempt {entry.attempt} not sent"
    else:
        words = f"attempt {entry.attempt} confirmed"
    return f"{short_id(entry.action_id)} \u00b7 {words}"


def _trail_closure(entry: ClosureEntry) -> str:
    if entry.state.value == "cancelled":
        return _TRAIL_CANCELLED[entry.how.value]
    words = _TRAIL_CLOSED[entry.how.value]
    if entry.action_id is not None and entry.capability is not None:
        capability = _TRAIL_CAPABILITIES[entry.capability.value]
        words += f" \u00b7 {short_id(entry.action_id)} \u00b7 {capability}"
        if entry.phase is not None:
            words += f" \u00b7 {_TRAIL_PHASES[entry.phase]}"
    return words


def draw_trail_unavailable(ui: Ui) -> None:
    """One line in place of the trail when a stored value the code did not expect broke it."""
    ui.blank()
    ui.para(_TRAIL_UNAVAILABLE, indent=2, muted=True)


def draw_trail(ui: Ui, trail: Trail, now: datetime) -> None:
    """The follow-through trail under the why screen: what John recorded, oldest first, at most
    `MAX_TERMINAL_ENTRIES` (the first few and the newest), the count of what is left out, then the
    roles that keep no run record. The default screen never prints the word "revision"; revision
    numbers, model IDs and episode budgets appear only with `--verbose`."""
    entries = trail.entries
    total = len(entries) + trail.omitted
    ui.blank()
    ui.heading("Follow-through", total)
    shown: list[TrailEntry | None] = list(entries)
    if len(entries) > MAX_TERMINAL_ENTRIES:
        recent = MAX_TERMINAL_ENTRIES - TRAIL_FIRST
        shown = [*entries[:TRAIL_FIRST], None, *entries[-recent:]]
    for entry in shown:
        if entry is None:
            left = total - MAX_TERMINAL_ENTRIES
            at_least = "" if trail.complete else "at least "
            ui.line(t((f"\u2026 {at_least}{left} more", Role.MUTED)), indent=2)
            continue
        words, extra = _trail_line(entry, trail, ui.verbose, now)
        ui.line(t((_trail_when(entry.at, now), Role.MUTED), "  ", words), indent=2, hang=4)
        for line in extra:
            ui.line(line, indent=6, hang=6)
    if len(entries) <= MAX_TERMINAL_ENTRIES and trail.omitted:
        at_least = "" if trail.complete else "at least "
        ui.line(t((f"\u2026 {at_least}{trail.omitted} more", Role.MUTED)), indent=2)
    gaps = ", ".join(_TRAIL_GAPS[gap.role] for gap in trail.gaps)
    ui.para(f"These keep no run record: {gaps}.", indent=2, muted=True)
    missing = ", ".join(_TRAIL_NOT_RECORDED[item] for item in trail.not_recorded)
    ui.para(f"Not recorded: {missing}.", indent=2, muted=True)


def draw_inbox(ui: Ui, view: InboxView) -> None:
    if not view.items:
        ui.note(Marker.SKIPPED, "No approvals are waiting for you.")
        if view.expired:
            ui.para(f"{view.expired} expired without an answer.", indent=2, muted=True)
        return
    ids = [item.action_id for item in view.items]
    ui.heading("Waiting for your approval", len(view.items) + view.hidden)
    for item in view.items:
        shown = short_id(item.action_id, ids)
        preview = t(("hidden", Role.MUTED)) if view.titles_hidden else t(item.preview)
        until = fmt_when(item.expires_at, view.now)
        when = f"valid until {until} ({fmt_in(item.expires_at, view.now)})"
        if ui.profile.compact:
            ui.stacked(t((shown, Role.ID), "  ", (when, Role.MUTED)), preview)
            continue
        ui.line(t((shown, Role.ID), "  ", preview), indent=2, hang=2 + len(shown) + 2)
        ui.line(t((when, Role.MUTED)), indent=2 + len(shown) + 2)
    if view.hidden:
        ui.line(f"+{view.hidden} more", indent=2)
    first = short_id(view.items[0].action_id, ids)
    ui.blank()
    ui.action_line("Look at it", f"`/approve {first}`", label_width=13)
    ui.action_line("Refuse it", f"`/deny {first}`", label_width=13)
    if view.expired:
        ui.para(f"{view.expired} expired without an answer.", indent=2, muted=True)


def draw_approve_card(
    ui: Ui, action_id: str, valid_until: datetime, now: datetime, preview: str | None
) -> None:
    ui.panel(
        [
            t(
                (short_id(action_id), Role.ID),
                "  ",
                (f"valid until {fmt_when(valid_until, now)}", Role.MUTED),
            ),
            t(preview)
            if preview
            else t(("Preview hidden because minimal replies are on.", Role.MUTED)),
        ],
        title="Approve this action?",
    )


# --- status ------------------------------------------------------------------------------------


def _verdict_rest(ui: Ui, view: StatusView) -> tuple[str, Text | str]:
    if view.verdict == "attention":
        count = view.attention
        head = f"{count} {'thing needs' if count == 1 else 'things need'} attention."
        rest: Text | str = ""
        if view.first_fix:
            rest = t("Start with: ", ui.copy_line("`" + view.first_fix + "`"))
        return head, rest
    if view.verdict == "healthy":
        n = len(view.decisions)
        waiting = f"{n} {'thing is' if n == 1 else 'things are'} waiting for you"
        command = next(
            (c for r in view.decisions for line in r.fix if (c := command_of(line))), None
        )
        text = f"{waiting}: `{command}`" if command else f"{waiting}."
        return "Healthy.", ui.copy_line(text)
    return "All good.", "Nothing needs you."


def draw_status(ui: Ui, view: StatusView) -> None:
    demo = view.mode == "fixture"
    ui.title(
        "John AI",
        (mode_label(view.mode), Role.WARN) if demo else mode_label(view.mode),
        view.owner,
        screen="status",
    )
    ui.blank()
    head, rest = _verdict_rest(ui, view)
    ui.verdict(Marker.ATTENTION if view.verdict == "attention" else Marker.DONE, head, rest)
    if demo:
        ui.blank()
        draw_demo_block(ui, view.env_path)
    ui.blank()
    blocks = (*view.blocks, ("Evidence", view.evidence_rows)) if view.evidence_rows else view.blocks
    rows = [_row_from(ui, row) for _, group in blocks for row in group]
    width = ui.label_width(rows)
    for heading, group in blocks:
        ui.heading(heading)
        for row in group:
            built = _row_from(ui, row)
            ui.row(
                built.marker,
                _label_cell(row.label),
                built.detail,
                fix=built.fix,
                label_width=width,
                verbose=built.verbose,
            )
    if ui.verbose:
        ui.blank()
        ui.heading("Details")
        ui.para(f"Database: {view.db_path}", indent=2, muted=True)


# --- doctor ------------------------------------------------------------------------------------


def _doctor_detail(
    name: str,
    status: Status,
    detail: str,
    ui: Ui,
    ollama_url: str,
    *,
    hosted: bool = False,
) -> str:
    detail = detail.replace("fixture", "demo")
    if name == "python":
        return detail.split(" ", 1)[0]
    if name == "time zone" and status is Status.OK:
        return "Europe/Brussels, 25 Oct clock change handled"
    if name == "sqlite" and status is Status.OK:
        return detail.split(",", 1)[0] + " (search, WAL, foreign keys)"
    if name == "data dir":
        return shorten_path(detail, max(ui.width - 24, 20), ui.glyphs)
    if name == "storage" and status is Status.FAIL:
        parts = [label for key, label in _STORAGE_PARTS if f"{key}:" in detail]
        return "Not verified: " + ", ".join(parts or ["the data folder"])
    if name == "ollama server" and status is Status.OK:
        shown = f"{detail.removeprefix('version ')} at {ollama_url}"
        # "this computer only" is a claim about inference; with the Claude API prompts do
        # not stay here, and Ollama is only the search model.
        return shown if hosted else f"{shown} (this computer only)"
    if name == "agent model" and status is Status.FAIL:
        return detail.split(" not found")[0] + " is not installed"
    return detail[:1].upper() + detail[1:] if status is Status.FAIL else detail


# The storage row's detail is "<check>: <reason>; ..."; the screen names the checks in words.
_STORAGE_PARTS = (
    ("data_dir", "folder outside the repository"),
    ("sqlite_engine", "SQLite engine"),
    ("volume_encryption", "disk encryption"),
    ("directory_access", "folder readable by you only"),
    ("retention_smoke", "erasing message text"),
)


_DOCTOR_MARKER = {
    Status.OK: Marker.DONE,
    Status.WARN: Marker.ATTENTION,
    Status.FAIL: Marker.FAILED,
    Status.SKIP: Marker.SKIPPED,
}


def draw_doctor(
    ui: Ui,
    view: DoctorView,
    *,
    ollama_url: str,
    terminal: Sequence[TerminalRow] = (),
) -> None:
    ui.title("John AI health check", mode_label(view.mode))
    ui.blank()
    all_rows = [Row(_DOCTOR_MARKER[r.status], r.label) for _, group in view.groups for r in group]
    width = ui.label_width(all_rows)
    for heading, group in view.groups:
        ui.heading(heading)
        for row in group:
            if row.name == "ollama host" and row.status is Status.OK:
                continue
            detail = _doctor_detail(
                row.name, row.status, row.detail, ui, ollama_url, hosted=view.hosted
            )
            lines = list(row.fix)
            fixes: list[str] = []
            for index, line in enumerate(lines):
                last = index == len(lines) - 1
                is_command = line.startswith("`") and line.endswith("`")
                if last and row.status is Status.FAIL and not is_command:
                    line += " Then run `john doctor`." if "`john" not in line else ""
                fixes.append(line)
            ui.row(
                _DOCTOR_MARKER[row.status],
                row.label,
                t((detail, Role.MUTED)) if row.status is Status.SKIP else detail,
                fix=[ui.fix_copy(line) for line in fixes],
                label_width=width,
                verbose=row.name,
            )
    if terminal:
        draw_terminal_group(ui, terminal, label_width=width)
    ui.blank()
    if view.problems:
        ui.verdict(
            Marker.FAILED,
            plural(view.problems, "problem") + ".",
            ui.copy_line(
                ("Fix it" if view.problems == 1 else "Fix the first one")
                + ", then run `john doctor` again."
            ),
        )
    else:
        ui.verdict(Marker.DONE, "Everything checks out.")
        if not view.loaded and not view.hosted:
            ui.para(
                ui.program(
                    "The model was not loaded. `john doctor --load` tests it (about 20 s)."
                ).replace("`", ""),
                muted=True,
            )


# --- logs --------------------------------------------------------------------------------------


LOG_AREA_WIDTH = 6  # the longest area name, "action"; fixed so follow mode lines up too
LOG_TIME_WIDTH = 8


@dataclass(frozen=True, slots=True)
class LogLayout:
    """Column widths shared by the header, every row and every line `--follow` adds."""

    what: int


def logs_layout(ui: Ui, view: LogsView) -> LogLayout:
    glyph_cells = 2  # a marker and a space
    widest = max((glyph_cells + len(e.phrase) for e in view.entries), default=0)
    return LogLayout(max(widest, len("What")))


def log_follow_line(ui: Ui, entry: LogEntry, layout: LogLayout) -> None:
    """One entry on the shared row layout: time, area, marker and phrase, then the ID. A line
    that does not fit puts the ID under the phrase."""
    head = t("  ", log_time(entry), "  ", entry.area.ljust(LOG_AREA_WIDTH), "  ")
    phrase_col = len(head.plain)
    what = t(ui.marker(entry.marker), " ", entry.phrase)
    ref = t((entry.ref, Role.ID)) if entry.ref else t()
    # A compact screen has no Ref column: the ID follows the phrase.
    pad = "" if ui.profile.compact else " " * max(layout.what - len(what.plain), 0)
    whole = t(head, what, pad, "  ", ref) if entry.ref else t(head, what)
    if len(whole.plain) <= ui.width:
        ui.line(whole)
        return
    ui.line(
        t(log_time(entry), "  ", entry.area.ljust(LOG_AREA_WIDTH), "  ", what),
        indent=2,
        hang=phrase_col + 2,
    )
    if entry.ref:
        ui.line(ref, indent=phrase_col + 2)


def draw_logs(ui: Ui, view: LogsView, *, follow: bool = False) -> LogLayout:
    ui.title("Recent activity", "newest last", "times Europe/Brussels")
    ui.blank()
    layout = logs_layout(ui, view)
    if not view.entries:
        ui.note(Marker.SKIPPED, "No activity yet. Start John AI: ", ui.cmd("run"))
        return layout
    if not ui.profile.compact:
        gap = " " * (layout.what - len("What"))
        ui.line(
            t(
                "  ",
                ("Time".ljust(LOG_TIME_WIDTH), Role.MUTED),
                "  ",
                ("Area".ljust(LOG_AREA_WIDTH), Role.MUTED),
                "  ",
                ("What", Role.MUTED),
                gap,
                "  ",
                ("Ref", Role.MUTED),
            )
        )
    for entry in view.entries:
        log_follow_line(ui, entry, layout)
    ui.blank()
    if follow:
        ui.line("Following new activity. Ctrl-C stops.")
        return layout
    count = plural(len(view.entries), "entry", "entries")
    sentence = f"Showing the last {count}."
    watch = ui.copy_line("Keep watching: `john logs --follow`")
    if len(sentence) + 1 + len(watch.plain) <= ui.width:
        ui.line(t(sentence, " ", watch))
    else:
        ui.line(sentence)
        ui.line(watch)
    return layout


# --- onboarding without a person ----------------------------------------------------------------


def draw_sections(ui: Ui, view: SectionsView) -> None:
    ui.title("John AI setup", "what is left")
    ui.blank()
    rows = [Row(Marker.DONE, r.title) for r in view.rows]
    width = ui.label_width(rows)
    for r in view.rows:
        if r.done:
            marker = Marker.DONE
            detail = r.detail
        elif r.required:
            marker, detail = Marker.TODO_REQUIRED, r.detail
        else:
            marker, detail = Marker.TODO_OPTIONAL, "optional: " + r.detail
        ui.row(
            marker, r.title, detail, fix=[ui.fix_copy(line) for line in r.fix], label_width=width
        )
    ui.blank()
    if view.missing_required:
        word = "step is" if view.missing_required == 1 else "steps are"
        ui.note(
            Marker.ATTENTION,
            f"{view.missing_required} required {word} left. Next: ",
            ui.cmd(*(view.first_required or "").split()),
        )
    else:
        ui.note(Marker.DONE, "Everything is set up. Start John AI: ", ui.cmd("run"))


def draw_not_set_up(ui: Ui, searched: Sequence[str] = (), *, version: str = __version__) -> None:
    """The first-run card. `searched` names the folders a `.env` was looked for in, so a person
    who has one somewhere else can see why it was not used."""
    card = BannerFacts(
        t(("John AI", Role.BOLD), " ", (version, Role.MUTED)),
        facts=(t(("not set up yet", Role.WARN)),),
    )
    if not ui.banner(card, small=True):  # the small letters and the one fact, on a terminal
        ui.line(t(("John AI", Role.ACCENT), " isn't set up yet."))
    ui.blank()
    if ui.profile.compact:
        ui.para(
            "John AI needs an owner name, a Telegram bot and a quick check of this computer. "
            "Setup takes about 3 minutes, and you can stop and continue.",
            indent=2,
        )
    else:
        ui.line("John AI needs an owner name, a Telegram bot and a quick check of this", indent=2)
        ui.line("computer. Setup takes about 3 minutes, and you can stop and continue.", indent=2)
    ui.blank()
    ui.line(t("Run  ", ui.cmd("onboard")), indent=2)
    if searched:
        ui.blank()
        where = " and ".join(searched)
        ui.para(f"Looked for .env in {where}.", indent=2)  # the owner needs this one


def draw_stopped(ui: Ui, done: Sequence[str], resume: str | None) -> None:
    ui.note(Marker.SKIPPED, ("Stopped.", Role.BOLD), " Nothing is half-done.")
    if done:
        ui.para("Done so far: " + ", ".join(done) + ".", indent=2, muted=True)
    if resume is not None:
        ui.fix(ui.fix_copy(resume), indent=2)


def draw_unexpected(ui: Ui, exc: BaseException) -> None:
    ui.error_card(
        "Something unexpected went wrong.",
        "No details are printed, to keep your data private.",
        ui.fix_copy("Run it again with `--verbose` for the error type and place."),
        joined=True,
    )
    if ui.verbose:
        place = type(exc).__module__
        ui.para(f"({type(exc).__name__} in {place})", indent=2, muted=True)


def draw_not_a_terminal(ui: Ui) -> None:
    ui.error(
        "This needs a yes or no from you.",
        None,
        ui.fix_copy("Run it in a terminal, or add `--yes`."),
    )


# --- the Tools area (D11.7a) --------------------------------------------------------------------

_TOOLS_MARKER = {
    Mark.OK: Marker.DONE,
    Mark.WARN: Marker.ATTENTION,
    Mark.FAIL: Marker.FAILED,
    Mark.OFF: Marker.SKIPPED,
    Mark.NONE: Marker.TODO_OPTIONAL,
}
_TOOLS_GROUPS = (("accounts", "Sources"), ("web", "The web"), ("control", "Control chat"))


# A label longer than this (an MCP server name the owner chose) takes a line of its own. It
# does not set the column: one long name would push every value on the screen to the right
# and still be cut.
_COLUMN_LABEL_CAP = 22
_ROW_LEAD = 4  # what a row draws before its label: two spaces, the marker and one space


def _value_column(ui: Ui, labels: Iterable[str]) -> int:
    """The label column of a whole screen: its longest label plus one space, so every group on
    the screen starts its values at the same column (at most half the width, to leave room).
    A label over `_COLUMN_LABEL_CAP` is left out of the count; `_own_column` draws it."""
    widths = [cell_len(label) for label in labels]
    longest = max((width for width in widths if width <= _COLUMN_LABEL_CAP), default=0)
    return min(longest + 1, max(ui.width // 2, 8))


def _own_column(ui: Ui, label: str, column: int) -> int:
    """The column for one row: the one of the screen, or, for a label that does not fit it,
    the width of the label itself, so the name is drawn whole on a line of its own with its
    value under it. Only a name wider than the screen is shortened."""
    width = cell_len(label)
    if width < column:
        return column
    return min(width + 1, ui.width - _ROW_LEAD)


def _source_labels(ov: ToolsOverview, groups: Sequence[tuple[str, str]]) -> list[str]:
    shown = {group for group, _ in groups}
    return [tools_text.label_of(e) for e in ov.sources if e.group in shown]


def _skill_labels(ov: ToolsOverview) -> list[str]:
    labels = ["On"]  # always drawn, even as "none"
    if any(s.origin == "by_john" for s in ov.skills):
        labels.append("By John AI")
    if any(not s.on for s in ov.skills):
        labels.append("Off")
    return labels


def _source_block(ui: Ui, ov: ToolsOverview, groups: Sequence[tuple[str, str]], width: int) -> None:
    for group, heading in groups:
        entries = [e for e in ov.sources if e.group == group]
        if not entries:
            continue
        ui.heading(heading, len(entries) if ui.profile.decor else None)
        for entry in entries:
            fix = [ui.fix_copy(f"`{entry.fix}`")] if entry.fix and entry.mark is not Mark.OK else []
            ui.row(
                _TOOLS_MARKER[entry.mark],
                tools_text.label_of(entry),
                tools_text.describe(entry),
                fix=fix,
                label_width=width,
            )


def _needs(count: int) -> str:
    return "needs" if count == 1 else "need"


def _verdict(ui: Ui, ov: ToolsOverview) -> None:
    if ov.attention:
        first = ov.first_fix
        rest = f" Start with: {first}" if first else ""
        ui.note(
            Marker.ATTENTION,
            (
                f"{plural(ov.attention, 'thing')} {_needs(ov.attention)} attention.",
                Role.BOLD,
            ),
            rest,
        )
    else:
        ui.note(Marker.DONE, ("Everything you set up works.", Role.BOLD))
    if ov.unseen:
        names = ", ".join(label for label, _ in ov.unseen)
        ui.para(f"Not connected: {names}.", indent=2, muted=True)


def draw_tools(ui: Ui, ov: ToolsOverview) -> None:
    """`/tools`: every source, the skills and the MCP servers on one screen (design 4.2)."""
    ui.title("John AI tools", mode_label(ov.mode), ov.owner)
    ui.blank()
    _verdict(ui, ov)
    ui.blank()
    width = _value_column(
        ui,
        [
            *_source_labels(ov, _TOOLS_GROUPS),
            *_skill_labels(ov),
            *(m.name for m in ov.mcp),
        ],
    )
    _source_block(ui, ov, _TOOLS_GROUPS, width)
    _skills_block(ui, ov, width)
    _mcp_block(ui, ov, width)
    ui.blank()
    ui.line(
        t(
            ("Details:", Role.MUTED),
            " ",
            ui.copy_line("`/sources`, `/skills`, `/mcp`, `/sites`"),
        )
    )


def _skills_block(ui: Ui, ov: ToolsOverview, width: int) -> None:
    ui.heading("Skills", len(ov.skills) if ui.profile.decor else None)
    on = [s.name for s in ov.skills if s.on and s.origin == "built_in"]
    john = [s for s in ov.skills if s.origin == "by_john"]
    off = [s for s in ov.skills if not s.on]
    ui.row(Marker.DONE, "On", ", ".join(on) or "none", label_width=width)
    if john:
        ui.row(
            Marker.DONE,
            "By John AI",
            plural(len(john), "text skill") + " it wrote",
            label_width=width,
        )
    for skill in off:
        note = tools_text.word(skill.note) if skill.note else ""
        ui.row(
            Marker.SKIPPED,
            "Off",
            f"{skill.name} ({note})" if note else skill.name,
            label_width=width,
        )


def _mcp_block(ui: Ui, ov: ToolsOverview, width: int) -> None:
    ui.heading("MCP servers", len(ov.mcp) if ui.profile.decor else None)
    for server in ov.mcp:
        if server.builtin:
            ui.row(
                Marker.DONE,
                server.name,
                f"built in: {len(server.tools)} tools that only read",
                label_width=width,
            )
            continue
        marker, detail = _mcp_state(server)
        ui.row(
            marker,
            server.name,
            f"added by you: {detail}",
            label_width=_own_column(ui, server.name, width),
        )


def _day(value: datetime, now: datetime) -> str:
    """`Tue 27 Oct`: the date alone, in Brussels."""
    return fmt_when(value.astimezone(_BRUSSELS).date(), now)


_BRUSSELS = ZoneInfo("Europe/Brussels")


def _mcp_state(server: McpServerEntry, now: datetime | None = None) -> tuple[Marker, str]:
    """The marker and the few words after an owner-added server's name."""
    if server.state == "changed":
        return Marker.ATTENTION, "its program changed since you added it"
    if server.state == "off":
        since = (
            ""
            if server.off_since is None or now is None
            else f" since {_day(server.off_since, now)}"
        )
        return Marker.SKIPPED, f"off{since}"
    on = plural(server.tools_on, "tool") + " on"
    if server.tools_changed:
        them = "it" if server.tools_changed == 1 else "them"
        return Marker.ATTENTION, f"{on}, {server.tools_changed} changed since you turned {them} on"
    return Marker.DONE, on


def _mcp_fix(ui: Ui, server: McpServerEntry) -> list[Fix]:
    if server.state == "off":
        return [ui.fix_command("mcp", "on", server.key)]
    return [ui.fix_command("mcp", "review", server.key)] if server.fix else []


def draw_mcp(ui: Ui, ov: ToolsOverview, now: datetime | None = None) -> None:
    """`/mcp`: the built-in server and the ones the owner added (design 4.5)."""
    moment = now or datetime.now(tz=_BRUSSELS)
    ui.title("MCP servers", "tools from other programs John AI may use")
    ui.blank()
    owned = [m for m in ov.mcp if not m.builtin]
    attention = [m for m in owned if m.needs_attention]
    if attention:
        first = attention[0].fix
        ui.note(
            Marker.ATTENTION,
            (f"{plural(len(attention), 'thing')} {_needs(len(attention))} attention.", Role.BOLD),
            f" Start with: {first}" if first else "",
        )
    elif not owned:
        ui.note(Marker.DONE, ("Only the built-in server.", Role.BOLD), " You have not added one.")
    ui.blank()
    width = _value_column(ui, [m.name for m in ov.mcp])
    ui.heading("Built in, part of John AI")
    for server in (m for m in ov.mcp if m.builtin):
        ui.row(
            Marker.DONE,
            server.name,
            f"{len(server.tools)} tools that only read; always on",
            label_width=width,
        )
    if owned:
        ui.heading("Added by you")
        for server in owned:
            marker, detail = _mcp_state(server, moment)
            ui.row(
                marker,
                server.name,
                detail,
                fix=_mcp_fix(ui, server),
                label_width=_own_column(ui, server.name, width),
            )
    ui.blank()
    if owned:
        ui.line("Add one: john mcp add <name> -- <program> [arguments]")
        ui.line(ui.copy_line("Details: `/mcp <server>`"))
    else:
        ui.para(
            "An MCP server is a program on this computer that gives John AI extra tools that "
            "only read, for example a weather forecast or a search in your notes.",
            muted=True,
        )
        ui.line("Add one you trust: john mcp add <name> -- <program> [arguments]")


def _tool_when(tool: McpToolEntry) -> str:
    match tool.state:
        case "on":
            return tool.label or ""
        case "changed":
            return "off until you review it"
        case "refused":
            return "never: " + words.refusal_short(tool.refusal, tool.refusal_token)
        case "gone":
            return "the program no longer lists it"
    return "not used until you turn it on"


def draw_mcp_server(ui: Ui, ov: ToolsOverview, key: str, now: datetime) -> bool:
    """`/mcp <server>`: one server in detail (design 4.5). False when there is no such server."""
    server = next((m for m in ov.mcp if m.key == key), None)
    if server is None:
        return False
    if server.builtin:
        ui.title("John AI context", "built-in MCP server")
        ui.blank()
        ui.note(
            Marker.DONE, ("Part of John AI.", Role.BOLD), " Always on; it cannot be turned off."
        )
        ui.blank()
        ui.row(
            Marker.DONE,
            "Server",
            "pa-context-v1, inside John AI (no program is started)",
            label_width=18,
            indent=2,
        )
        ui.row(
            Marker.DONE,
            "Used by",
            "the step that prepares your tasks, such as flights",
            label_width=18,
            indent=2,
        )
        ui.blank()
        ui.heading("Tools")
        for name in server.tools:
            ui.line(name, indent=2)
        return True
    ui.title(server.name, "MCP server added by you")
    ui.blank()
    if server.needs_attention and server.fix:
        what = (
            "Its program changed since you added it."
            if server.state == "changed"
            else f"{plural(server.tools_changed, 'tool')} changed since you turned "
            f"{'it' if server.tools_changed == 1 else 'them'} on."
        )
        ui.note(Marker.ATTENTION, (what, Role.BOLD), f" Start with: {server.fix}")
        ui.blank()
    program = " ".join([server.program or "", *server.args]).strip()
    facts: list[tuple[str, str]] = [("Starts", program)]
    if server.added_at is not None:
        since = _day(server.added_at, now)
        on = since if since in {"today", "tomorrow"} else f"on {since}"
        facts.append(
            (
                "Program",
                f"changed since you added it {on}: it is a different file now"
                if server.state == "changed"
                else f"unchanged since you added it {on}",
            )
        )
    if server.says_it_is is not None:
        name, version = server.says_it_is
        facts.append(("Says it is", f"{name} {version}".strip()))
    if server.secret_env:
        facts.append(
            ("Secrets", ", ".join(server.secret_env) + ", in the Windows Credential Manager")
        )
    if server.folder:
        facts.append(("Folder", shorten_path(server.folder, max(ui.width - 22, 20), ui.glyphs)))
    if server.last_start is not None:
        took = (
            ""
            if server.last_start_ms is None
            else f", ready in {server.last_start_ms / 1000:.1f} s"
        )
        facts.append(("Last start", fmt_when(server.last_start, now) + took))
    facts.append(("Used", f"{plural(server.calls_7d, 'time')} in the last 7 days"))
    for label, value in facts:
        ui.line(t((f"{label:<14}", Role.MUTED), value), indent=2, hang=16)
    ui.blank()
    ui.heading("Tools")
    ui.table(
        [Column("Tool"), Column("State"), Column("Looks like"), Column("When John AI uses it")],
        [
            [tool.name, tool.state, tool.looks_like, _tool_when(tool)]
            for tool in server.tool_entries
        ],
    )
    ui.blank()
    ui.para(
        "What it answers is information from another program. John AI labels it and never "
        "treats it as a fact about you.",
    )
    ui.blank()
    shown = next((x for x in server.tool_entries if x.state == "on"), None)
    pick = shown or (server.tool_entries[0] if server.tool_entries else None)
    commands = [
        (f"/mcp disable {server.key} {pick.name if pick else '<tool>'}", "turn one tool off"),
        (f"/mcp off {server.key}", f"stop using every tool of {server.key}"),
        (f"john mcp forget {server.key}", "remove it and everything John AI kept"),
    ]
    # each command in the form of the place it is read in; `forget` exists in the shell only
    commands = [(ui.program(f"`{c}`").strip("`"), what) for c, what in commands]
    width = max(len(c) for c, _ in commands) + 4
    for command, what in commands:
        ui.line(t((command.ljust(width), Role.CMD), what), indent=2, hang=2 + width)
    return True


def draw_sources(ui: Ui, ov: ToolsOverview) -> None:
    """`/sources`: what John AI can read and what it cannot see (design 4.3)."""
    ui.title("Sources", "what John AI can read")
    ui.blank()
    accounts = [e for e in ov.sources if e.group == "accounts"]
    connected = sum(1 for e in accounts if e.mark is Mark.OK)
    ui.note(
        Marker.DONE if connected == len(accounts) else Marker.ATTENTION,
        (f"{connected} of {len(accounts)} accounts connected.", Role.BOLD),
    )
    if ov.unseen:
        ui.para(
            f"Not connected: {', '.join(label for label, _ in ov.unseen)}.", indent=2, muted=True
        )
    ui.blank()
    groups = (("accounts", "Your accounts"), ("web", "The web"), ("control", "Control chat"))
    _source_block(ui, ov, groups, _value_column(ui, _source_labels(ov, groups)))
    ui.blank()
    # Muted, as it was before it went through `copy_line`: a closing aside, not an instruction.
    ui.para(
        ui.copy_line("`/pause gmail` stops reading one. `/sources gmail` shows one in detail."),
        muted=True,
    )
