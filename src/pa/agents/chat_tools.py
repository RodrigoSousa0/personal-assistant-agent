"""The chat agent's core tools (AD-30 sections 2 and 5, D4.17b).

Every tool is a typed function the model may call. A tool validates its arguments, takes every ID
from this turn's provenance (`TurnState.resolve`: an alias such as `E1` that the pack or an earlier
live reply supplied, exact match only), and does its work through the services that already own
the rule: `ActionService` and the gateway for calendar writes, `ObligationService` for tasks,
`OwnerNotes` for memory and profile lines, `SkillRegistry` for chat skills. Nothing here decides
what the owner meant from their wording, and no tool takes a URL, a recipient or a command line
from the model.

Calendar writes. `calendar_create`, `calendar_move` and `calendar_delete` propose with
`origin=owner_chat`, this turn's `turn_id` and `tainted` (set by code when third-party text was
rendered or returned in this turn). Policy revision 3 then makes the action direct (dispatched
here at once, receipt-checked by the gateway) or a confirm-token action: the tool
records a `ConfirmationRequest` (the action ID) for the transport to show as a button or a y/N
prompt (`pa.channel.confirmations` mints the one-use token there), and returns "needs
confirmation" to the model. The model never confirms, never sees the token, and a delete of
an event with guests asks first (the live read, `prepare_calendar_delete`, fails closed).

Task and note changes. In a clean turn `task_create`, `task_update` and `memory` change the store
at once. In a turn that read other people's text (a message, a task extracted from one, a page)
they do not: the exact change is held as a `HeldEdit` and put to the owner for one tap
(`hold_for_owner`, `pa.channel.edit_confirm`, D4.20), so an injected text can make the model ask
but never make the change. They never refuse with "start a new chat".

Result lines. After every effect or edit the tool records one language-neutral line on the turn
state (`Added: ...`, `Saved: ...`, `Not done: <reason>`). The agent appends them under the model's
text, so the record does not depend on what the model says.

Robustness (adapted from Hermes Agent and OpenClaw, MIT, see docs/upstream-reuse.md): errors are
returned as tool results, never raised into the run; three identical errors (same tool, same
category, same argument hash) block the tool for the rest of the turn.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import Field
from pydantic_ai import RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from pa.action_workflows import hooks as action_hooks
from pa.action_workflows.services import ActionWorkflowServices
from pa.actions.adapters import EffectAdapter
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import (
    EventReader,
    calendar_create_payload,
    check_window,
    clean_title,
    in_band,
    prepare_calendar_delete,
)
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, approval_mode_for, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.agents.ask_memory import AskRetrieval
from pa.agents.ask_reference import ReferenceReader, question_terms
from pa.agents.ask_sources import SourceKind, SourceState, SourceStatusReader
from pa.agents.chat_context import (
    OPEN_STATES,
    ChatContextReader,
    due_text,
    fenced,
    lexical_messages,
    strip_special,
    untrusted,
    waiting_actions,
)
from pa.agents.chat_state import TurnState
from pa.agents.evidence import EvidenceItem, EvidenceKind, Retriever
from pa.agents.shipped_skills import ShippedSkill, shipped_skill
from pa.agents.tokens import estimate_tokens
from pa.browser.sites import BrowserSites
from pa.channel.commands import (
    OwnerCommandHandler,
    OwnerCommandServices,
)
from pa.channel.confirmations import ConfirmationRequest
from pa.channel.edit_confirm import NEEDS_CONFIRMATION_RESULT, EditKind, HeldEdit, note_revision
from pa.channel.owner_router import OwnerChannelConfig
from pa.channel.owner_text import GLYPHS, Marker, RecordLine
from pa.channel.result_lines import (
    delete_line,
    due_line,
    needs_confirmation_line,
    not_done,
    object_line,
    source_stays_line,
    step_done_line,
    task_added_line,
    window_line,
)
from pa.channel.result_lines import unknown_line as unknown_line_for
from pa.core.canonical import stable_key
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ApprovalMode,
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    Obligation,
    ObligationState,
    ProposalOrigin,
    StepState,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.mcp_client.service import McpService
from pa.memory.agenda import AgendaReader, split_text
from pa.memory.calendar_projection import local_day_start
from pa.memory.digest import DigestEntry, matching_digest_items
from pa.memory.feedback import FeedbackService
from pa.memory.note_refs import SHORT_ID_CHARS, resolve_note_ref, short_id
from pa.memory.notes import NoteSource, OwnerNotes
from pa.memory.notes import clean_text as clean_note_text
from pa.memory.temporal import due_sort_key
from pa.memory.temporal_resolve import ResolvedPrecision, ResolvedTime
from pa.obligations.reminders import (
    SnoozeProblem,
    due_has_passed,
    due_target,
    follow_up_time,
    resolve_owner_words,
    snooze_reminder,
    snooze_target,
)
from pa.obligations.service import COMPLETABLE_STATES, ObligationService, is_open, is_owner_authored
from pa.obligations.steps import StepService, step_words
from pa.ops.setup_steps import command_for_source, fix_copy
from pa.skills.registry import SkillRegistry
from pa.web.commands import SITES_PROPOSAL_TEMPLATE, SitesCaller, SitesService
from pa.web.search import SKILL_NAME as WEB_SKILL_NAME
from pa.web.search import WebSearch
from pa.web.urls import addresses_in
from pa.workflows.model import SiteStop

PRIMARY_CALENDAR = "primary"  # what the calendar sync stores as `resource_id` (ops/sources.py)
DEFAULT_DURATION_MINUTES = 60
MAX_READ_DAYS = 31
MAX_RESULT_TOKENS = 600  # a tool result is clipped to whole lines within this
MAX_LIST_TASKS = 20
MAX_MEMORY_WRITES = 3
# Held edits a turn may put to the owner (D4.20). An injected message could otherwise make the
# model queue many notices, flood the chat and push the owner's real pending edit out of the
# confirmation book, which keeps only five per chat and evicts the oldest.
MAX_HELD_EDITS = 3
MAX_SEARCH_ITEMS = 6
_ZONE = ZoneInfo(OWNER_TIMEZONE)
logger = logging.getLogger(__name__)
EARLIEST_YEAR = 2000
LATEST_YEAR = 2100
RESULT_ROOM_NOTE = "(more not shown)"
EN_DASH = "\u2013"


class Blocking(Protocol):
    """Runs a database or provider function off the event loop, or inline."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


class CalendarPort(EffectAdapter, EventReader, Protocol):
    """The calendar adapter the tools use: dispatch (`execute`, `lookup`) and the live read of one
    event (`readback`). `LiveCalendarAdapter` is the real one, `FakeCalendar` the test one."""


@dataclass(slots=True)
class ChatEnv:
    """What the tools need from the process wiring (not from the turn). Built once by the
    runtime or the CLI from trusted configuration; nothing in it comes from a message."""

    store: Store
    clock: Clock
    owner_id: OwnerId
    control_connection_id: ConnectionId
    control_chat_id: str
    owner_entity: EntityId
    notes: OwnerNotes
    skills: SkillRegistry
    sources: SourceStatusReader
    context: ChatContextReader
    blocking: Blocking
    retrieval: AskRetrieval | None = None
    # The lexical lane, for the default retrieval profile (no hybrid index, no `retrieval`).
    retriever: Retriever | None = None
    reference: ReferenceReader | None = None
    calendar: CalendarPort | None = None
    calendar_problem: Callable[[], str | None] | None = None
    calendar_id: str = PRIMARY_CALENDAR
    sites: SitesService | None = None
    # The owner's watched sites (AD-42), read by name through `site_read`; None when off.
    browser_sites: BrowserSites | None = None
    # On-request web search (D5.8); None when the process has none. Its `ready()` also needs a key.
    web: WebSearch | None = None
    # Programs the owner added with `john mcp add` (D11.7f); None when the process has none.
    mcp: McpService | None = None
    # Calendar and task edits are offered only in a mode that may make them (AD-30 section 8: the
    # edit tools are not registered in promotion, pilot or final evaluation modes).
    edits_enabled: bool = True
    actions: ActionService = field(init=False)
    approvals: ApprovalService = field(init=False)
    outbox: Outbox = field(init=False)
    obligations: ObligationService = field(init=False)
    handler: OwnerCommandHandler = field(init=False)

    @property
    def action_workflows(self) -> ActionWorkflowServices | None:
        """Learned action workflows (AD-35), held by the context reader; None in a fixture or
        evaluation run, where the hooks do nothing."""
        return self.context.action_workflows

    def __post_init__(self) -> None:
        self.actions = ActionService(self.store)
        self.approvals = ApprovalService(self.store)
        self.outbox = Outbox(self.store)
        self.obligations = ObligationService(self.store)
        self.handler = OwnerCommandHandler(
            self.approvals,
            OwnerCommandServices(
                store=self.store,
                feedback=FeedbackService(self.store, self.clock),
                channel=OwnerChannelConfig(
                    owner_id=self.owner_id,
                    owner_handle="owner",  # the transport matched the real handle already
                    control_chat_id=self.control_chat_id,
                    control_connection_id=self.control_connection_id,
                ),
                owner_entity=self.owner_entity,
            ),
        )


@dataclass(slots=True)
class ToolDeps:
    """The agent's dependencies for one turn."""

    env: ChatEnv
    ctx: TrustedContext
    state: TurnState
    message: str  # the owner's own message (the only text a site address is read from)
    message_event: EventId | None  # the stored owner message, the source of what is remembered


# --- time -------------------------------------------------------------------------------------


def parse_when(text: str, *, label: str = "time", sent_at: datetime | None = None) -> datetime:
    """An ISO 8601 date-time as aware UTC. A time with an offset is taken as written. A time
    without one is the owner's wall time in Europe/Brussels: on the hour that happens twice when
    the clocks go back it is `ambiguous` (ask which offset), and on the hour that does not exist
    when they go forward it is `invalid_input`. The year is range-checked before any arithmetic.

    With `sent_at`, a value that is not ISO is read as the owner's own words ("Friday 15:00") and
    resolved in code against the message's time, never the model's arithmetic: measured 2 Nov,
    the 4B model mapped "Friday" to the wrong row of the date table in 3 of 4 runs."""
    if not isinstance(text, str) or not text.strip():
        raise PaError(ErrorCategory.INVALID_INPUT, f"the {label} is an ISO 8601 date and time")
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError as exc:
        if sent_at is not None:
            return _from_owner_words(text, sent_at, label)
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"the {label} must look like 2026-11-07T15:00"
        ) from exc
    if not EARLIEST_YEAR <= parsed.year <= LATEST_YEAR:
        raise PaError(ErrorCategory.INVALID_INPUT, f"the {label} is out of range")
    if _is_date_only(text):  # a bare date would become a midnight event or reminder
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"the {label} has a date but no time of day: ask the owner for a time",
        )
    if parsed.tzinfo is not None:
        return in_band(parsed)
    first = parsed.replace(tzinfo=_ZONE, fold=0)
    second = parsed.replace(tzinfo=_ZONE, fold=1)
    if first.utcoffset() != second.utcoffset():
        back = first.astimezone(UTC).astimezone(_ZONE).replace(tzinfo=None)
        if back != parsed:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"that wall time does not exist (the clocks go forward); pick another {label}",
            )
        raise PaError(
            ErrorCategory.AMBIGUOUS,
            "that wall time happens twice (the clocks go back): ask the owner which one, then "
            "write it with its offset, +02:00 or +01:00",
        )
    return in_band(first)


def _is_date_only(text: str) -> bool:
    try:
        date.fromisoformat(text.strip())
    except ValueError:
        return False
    return True


def _resolve_owner_words(text: str, sent_at: datetime) -> ResolvedTime:
    """The deterministic resolver (D4.10) on the owner's words, from the message's own time. The
    reader is shared with `/due` (`pa.obligations.reminders.resolve_owner_words`)."""
    return resolve_owner_words(text, sent_at)


def _from_owner_words(text: str, sent_at: datetime, label: str) -> datetime:
    """A day and time in the owner's words, resolved by the deterministic resolver (D4.10) from
    the message's own time. Only a certain instant is used; anything else asks the owner."""
    found = _resolve_owner_words(text, sent_at)
    if found.resolved and found.precision is ResolvedPrecision.INSTANT and found.start is not None:
        if not found.certain:
            raise PaError(
                ErrorCategory.AMBIGUOUS, f"the {label} is unclear: ask the owner which day and time"
            )
        return in_band(found.start)
    if found.resolved:
        raise PaError(ErrorCategory.INVALID_INPUT, f"the {label} needs a time of day: ask owner")
    raise PaError(
        ErrorCategory.INVALID_INPUT,
        f"the {label} must look like 2026-11-07T15:00 or the owner's words, e.g. Friday 15:00",
    )


def _day_due(day: date) -> TimeWindow:
    """A due that names a day and no time: a date-only window, never a made-up clock time."""
    if not EARLIEST_YEAR <= day.year <= LATEST_YEAR:
        raise PaError(ErrorCategory.INVALID_INPUT, "the due is out of range")
    return TimeWindow(end_day=day, zone=OWNER_TIMEZONE, uncertain=False)


def parse_day(text: str, label: str) -> date:
    try:
        day = date.fromisoformat(text.strip()[:10])
    except (ValueError, AttributeError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{label} must look like 2026-11-07") from exc
    if not EARLIEST_YEAR <= day.year <= LATEST_YEAR:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{label} is out of range")
    return day


def clip_lines(lines: list[str], max_tokens: int = MAX_RESULT_TOKENS) -> str:
    """Whole lines within `max_tokens`; what does not fit is counted, never cut mid-line."""
    kept = lines_that_fit(lines, max_tokens)
    out = lines[:kept]
    if kept < len(lines):
        out.append(f"{RESULT_ROOM_NOTE[:-1]}: {len(lines) - kept} more lines)")
    return "\n".join(out)


def lines_that_fit(lines: list[str], max_tokens: int = MAX_RESULT_TOKENS) -> int:
    """How many leading lines stay whole within `max_tokens`."""
    used = 0
    for index, line in enumerate(lines):
        used += estimate_tokens(line + "\n")
        if used > max_tokens:
            return index
    return len(lines)


RESULT_USED = "result_tokens"  # `TurnState.counters` key: what the results so far took
FENCE_RESERVE = 64  # the data fence and its notes around a result, measured at about 45 tokens


def result_cap(state: TurnState) -> int:
    """The smaller of `MAX_RESULT_TOKENS` and the room still free for results this turn
    (`result_room` less the programs' schemas and what earlier results used), so several results
    of one turn cannot together outgrow the request, as `chat_mcp.answered` clips to the room."""
    free = state.result_room - state.mcp_schema_tokens - state.counters.get(RESULT_USED, 0)
    return max(0, min(MAX_RESULT_TOKENS, free - FENCE_RESERVE))


def clip_shown(
    state: TurnState,
    rows: list[tuple[str, tuple[str, ...]]],
    max_tokens: int | None = None,
) -> str:
    """`clip_lines` over rows of (line, the references that line shows). Only the references of
    the lines that stay are supplied to the turn. A reference on a line that was cut is not one
    the model was given: it cannot be acted on (`TurnState.resolve`), and it is not stored as a
    source of the reply."""
    lines = [line for line, _ in rows]
    cap = result_cap(state) if max_tokens is None else max_tokens
    for _, refs in rows[: lines_that_fit(lines, cap)]:
        for ref in refs:
            state.supply(ref)
    return clip_lines(lines, cap)


# --- the guard every tool runs through --------------------------------------------------------


def args_hash(args: dict[str, object]) -> str:
    raw = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# The one result of a tool that this turn's interface may not run or finish (AD-38 N1, S12). A
# fixed sentence, never model or owner text; the owner's own record line is `not_done`.
UNAVAILABLE_HERE = (
    "unavailable here: nothing was changed or held; tell the owner this cannot be done from"
    " where they asked"
)


def unavailable_here(deps: ToolDeps) -> str:
    """The "unavailable here" result, with its record line for the owner. The line is added as an
    effect and not through `refuse`, so a later success of the same tool does not erase it."""
    deps.state.add_effect(not_done("unavailable_here", deps.state.language))
    return UNAVAILABLE_HERE


def needs_unavailable_confirmation(
    deps: ToolDeps, capability: CapabilityId, *, guests: bool
) -> bool:
    """True when this turn cannot show a confirmation and the policy says this calendar write
    would need one. The policy function is read, never copied, so the two cannot disagree."""
    state = deps.state
    if state.limits.confirm:
        return False
    mode = approval_mode_for(
        spec_for(capability),
        ProposalOrigin.OWNER_CHAT,
        tainted=state.tainted,
        has_other_attendees=guests,
    )
    return mode is ApprovalMode.CONFIRM_TOKEN


# The two web tools: their results are public web text, not the owner's data.
WEB_TEXT_TOOLS = frozenset({"web_search", "web_read"})


async def guarded(
    ctx: RunContext[ToolDeps],
    tool: str,
    args: dict[str, object],
    body: Callable[[], Awaitable[str]],
    *,
    effect: bool = False,
    target: str = "",
) -> str:
    """Run one tool body. A typed refusal becomes the tool's result (`error: <category> - ...`),
    an effect that was refused adds its `Not done: <category>` line, and the third identical error
    blocks the tool for the rest of the turn."""
    state = ctx.deps.state
    state.tool_calls += 1
    if state.allowed_tools is not None and tool not in state.allowed_tools:
        # Deny by default in a read-only turn, before the body and whatever the taint.
        state.trace(tool, "unavailable_here")
        state.refuse(tool, target, not_done("unavailable_here", state.language))
        return UNAVAILABLE_HERE
    if tool in state.blocked:
        state.trace(tool, "blocked")
        return "error: blocked - not again this turn; tell the owner what happened and ask"
    try:
        result = await body()
        if tool not in WEB_TEXT_TOOLS:  # public web text is not private data
            state.see(result)
    except PaError as exc:
        category = exc.category.value
        state.trace(tool, category)
        state.note_error(tool, category, args_hash(args))
        if exc.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH and tool.startswith("calendar_"):
            # The calendar may or may not have taken it. Nothing more is sent to it this turn, not
            # even the same call again: the owner is told to look (AD-30 5.2, never retried).
            state.blocked.update(CALENDAR_TOOLS)
        if exc.category is ErrorCategory.KNOWN_NOT_SENT and tool in CALENDAR_WRITES:
            # The calendar refused it. Trying again is the owner's call, not the model's: measured
            # 2 Nov, the 4B model re-sent the refused write at once in the same turn.
            state.blocked.update(CALENDAR_WRITES)
        if effect and exc.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH:
            # `propose` raises it too when an earlier turn's attempt is still unknown; the
            # settle path already added the line, which `add_effect` does not repeat.
            state.add_effect(unknown_line_for(state.language))
        elif effect:
            reason_key = "not_connected" if isinstance(exc, CalendarNotConnected) else category
            state.refuse(tool, target, not_done(reason_key, state.language))
        failed = f"error: {category} - {exc.failure.message}"
        action_hooks.record_call(ctx.deps, tool, args, failed, category)
        return failed
    if effect:
        state.recovered(tool, target)
    state.trace(tool, None)
    action_hooks.record_call(ctx.deps, tool, args, result, None)
    return result


CALENDAR_TOOLS = frozenset({"calendar_read", "calendar_create", "calendar_move", "calendar_delete"})
CALENDAR_WRITES = CALENDAR_TOOLS - {"calendar_read"}


def owner_time(deps: ToolDeps, label: str = "start") -> datetime | None:
    """The one certain time the owner's own message names, or None.

    Code, not the model, turns "Friday 3pm" into a date (the D4.10 resolver, from the message's
    own time). Measured 2 Nov, the 4B model took the second Friday of the date table in most runs
    and kept repeating it when told the right value. When the owner's words give exactly one
    certain time, that time is used; the code line shows it to the owner, so nothing is hidden.
    A message with no time or several leaves the model's value as given.

    A message the resolver finds unclear (`ambiguous`, for example the hour that happens twice)
    is not guessed: the error goes to the tool's caller, so the owner is asked. Falling back to
    the model's own date arithmetic there was the wrong-Friday bug again. The zone is always the
    owner's: the message is the owner's own, so there is no sender zone to consider here.

    One time serves one write of its kind. Once an event (`start`) or a task (`due`) has used
    it, later writes of that kind in the turn use their own values: a message that names one time
    can date one event and one task, not two events."""
    if label in deps.state.owner_time_used:
        return None
    try:
        found = _from_owner_words(deps.message, deps.state.sent_at, label)
    except PaError as exc:
        if exc.category is ErrorCategory.AMBIGUOUS:
            raise
        return None
    # Claimed before the write's first await, so two calls of one model reply cannot both use it.
    deps.state.owner_time_used.add(label)
    return found


@contextmanager
def owner_time_claim(deps: ToolDeps, label: str) -> Iterator[datetime | None]:
    """`owner_time`, given back when the write fails: nothing was made, so the model's retry (after
    a bad end, say) must not fall back to its own date arithmetic."""
    claimed = owner_time(deps, label)
    try:
        yield claimed
    except PaError:
        if claimed is not None:
            deps.state.owner_time_used.discard(label)
        raise


def end_for_owner_start(
    deps: ToolDeps, start: str, end: str, owner_start: datetime
) -> datetime | None:
    """The end of an event whose start the owner's words replaced, or None for the default length.

    The model's end belongs to the model's start, so it keeps its length: it moves by the same
    distance. If the model's start cannot be read, the end stays as written when it makes a valid
    event with the new start, and is dropped otherwise."""
    last = parse_when(end, label="end")
    try:
        model_start = parse_when(start, label="start", sent_at=deps.state.sent_at)
    except PaError:
        try:
            check_window(owner_start, last)
        except PaError:
            return None
        return last
    return last + (owner_start - model_start)


def refuse_if_tainted(deps: ToolDeps, what: str, fix: str) -> None:
    """A turn that read other people's text changes nothing that outlasts it on its own. Task and
    note changes are held for the owner's tap instead (`hold_for_owner`, D4.20) and calendar
    writes ask through the gateway (AD-30 5.2); what is left refuses here, and the text says the
    owner's own way to do it (`fix`). It never sends the owner to a new chat: a new chat that
    reads the same text is refused the same way, which was the D4.20 dead end."""
    if deps.state.tainted:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"this turn read other people's text, so it cannot {what} on its own; {fix}",
        )


def hold_for_owner(deps: ToolDeps, edit: HeldEdit) -> str:
    """Put a task or note change from a tainted turn to the owner for one tap (D4.20). The
    transport shows `edit.preview` with Yes and No buttons; the model never sees the code and the
    change happens only on the owner's tap (`pa.channel.edit_confirm`). At most
    `MAX_HELD_EDITS` a turn, across tasks and notes; past that the change is refused, typed.
    An interface that cannot show the confirmation holds nothing (`TurnLimits.confirm`)."""
    if not deps.state.limits.confirm:
        return unavailable_here(deps)
    if len(deps.state.edits) >= MAX_HELD_EDITS:
        raise PaError(
            ErrorCategory.RATE_LIMITED,
            f"at most {MAX_HELD_EDITS} changes a turn wait for the owner's tap",
        )
    deps.state.edits.append(edit)
    deps.state.add_effect(needs_confirmation_line(edit.preview, deps.state.language))
    return NEEDS_CONFIRMATION_RESULT


def preview_of(line: str) -> str:
    """A done line (`✅ Task done: <title>`) as the preview of a change that has not happened yet:
    the same code-written words without the done marker."""
    return line.removeprefix(GLYPHS[Marker.DONE][0]).strip()


def data_block(deps: ToolDeps, name: str, text: str) -> str:
    """A tool result that carries text other people wrote, inside the turn's random data fence."""
    state = deps.state
    block = fenced(state.fence, name, text.split("\n"))
    state.counters[RESULT_USED] = state.counters.get(RESULT_USED, 0) + estimate_tokens(block)
    return block


def edits_required(deps: ToolDeps) -> None:
    if not deps.env.edits_enabled:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "edits are not available in this mode")


# --- calendar ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EventRow:
    """The stored event behind an `E` alias, read by code. Never taken from a model."""

    event_id: str
    provider_id: str
    revision: str
    calendar_id: str
    connection_id: str
    title: str
    start: datetime
    end: datetime
    # Someone else organized it, or other people are on it (the agenda's rule, `AgendaReader`):
    # its title is not the owner's own words.
    third_party: bool = True


def read_event(deps: ToolDeps, ref: str) -> EventRow:
    event_id = ref.partition(":")[2]
    ctx = deps.ctx
    with deps.env.store.db.reader() as conn:
        row = conn.execute(
            "SELECT e.provider_id, e.revision, e.resource_id, e.connection_id,"
            " (SELECT b.body FROM source_bodies b WHERE b.owner_id = e.owner_id"
            "  AND b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped') AS body,"
            " s.start_utc, s.end_utc, s.organizer_is_owner, s.has_other_attendees"
            " FROM source_events e LEFT JOIN calendar_slots s ON s.owner_id = e.owner_id"
            " AND s.event_id = e.event_id WHERE e.owner_id = ? AND e.event_id = ?"
            " AND e.retention = 'retained' LIMIT 1",
            (ctx.owner_id, event_id),
        ).fetchone()
    if row is None or row["start_utc"] is None or row["end_utc"] is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that event is no longer on the calendar")
    title = split_text(row["body"])[0] if row["body"] else ""
    return EventRow(
        event_id,
        row["provider_id"],
        row["revision"],
        row["resource_id"],
        row["connection_id"],
        title or "(no title)",
        from_text(row["start_utc"]),
        from_text(row["end_utc"]),
        third_party=not row["organizer_is_owner"] or bool(row["has_other_attendees"]),
    )


def read_event_to_change(deps: ToolDeps, ref: str) -> EventRow:
    """The stored event a move or a delete is about. From here on its title is in what code
    writes for this turn (the stored proposal's preview, the record line under the reply), so an
    event someone else organized or shares taints the turn now: the pack no longer shows that
    title, and without this a write on it would carry a stranger's words into a clean turn's
    reply and into the next prompts that replay it (H1)."""
    row = read_event(deps, ref)
    if row.third_party:
        deps.state.taint("an event someone else organized or shares is changed")
    return row


class CalendarNotConnected(PaError):
    """No single active calendar connection: a `source_unavailable` whose record line says the
    calendar is not connected, not that the network is down."""

    def __init__(self) -> None:
        super().__init__(
            ErrorCategory.SOURCE_UNAVAILABLE,
            f"no single calendar is connected; the owner runs `{command_for_source('calendar')}`",
        )


def calendar_connection(deps: ToolDeps) -> ConnectionId:
    """The one active calendar connection, or `source_unavailable` with the next step."""
    providers = deps.env.sources.calendar_providers
    active = [
        c
        for c in deps.env.store.connections.list_connections(deps.ctx)
        if c.provider in providers and c.state is ConnectionState.ACTIVE
    ]
    if len(active) != 1:
        raise CalendarNotConnected
    return active[0].connection_id


def calendar_ready(deps: ToolDeps) -> tuple[CalendarPort, ConnectionId]:
    edits_required(deps)
    env = deps.env
    if env.calendar is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "this mode does not change calendars")
    problem = None if env.calendar_problem is None else env.calendar_problem()
    if problem is not None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, problem)
    return env.calendar, calendar_connection(deps)


def calendar_status_text(deps: ToolDeps) -> str | None:
    """Why the calendar cannot be read, as a result the model relays, or None when it is ready.
    Never an empty list: an absence is only claimed for a source that was read."""
    report = deps.env.sources.report(deps.ctx, SourceKind.CALENDAR)
    if report.state is SourceState.READY:
        return None
    if report.state is SourceState.PAUSED:
        return "calendar: paused; call source_set (calendar, resume), or the owner sends /resume"
    if report.state is SourceState.NOT_SYNCED:
        return "calendar: connected, but the first sync has not run yet; ask again in a few minutes"
    return f"calendar: not connected; the owner runs `{command_for_source('calendar')}`"


async def calendar_read(ctx: RunContext[ToolDeps], day: str, days: int = 7) -> str:
    deps = ctx.deps
    args: dict[str, object] = {"day": day, "days": days}

    async def body() -> str:
        first = parse_day(day, "day")
        if type(days) is not int or not 1 <= days <= MAX_READ_DAYS:
            raise PaError(ErrorCategory.INVALID_INPUT, f"days is 1 to {MAX_READ_DAYS}")
        last = first + timedelta(days=days - 1)
        status = calendar_status_text(deps)
        if status is not None:
            return status

        def read() -> str:
            report = AgendaReader(deps.env.store.db).events(
                deps.ctx, local_day_start(first), local_day_start(last + timedelta(days=1))
            )
            rows = [
                (ChatContextReader.event_line(deps.state, event), (f"event:{event.event_id}",))
                for event in report.events
            ]
            head = f"calendar {first:%Y-%m-%d}..{last:%Y-%m-%d}: {len(report.events)} events"
            if report.truncated:
                head += " (more exist than can be listed; narrow the range)"
            if not report.events:
                head += " (the calendar was read; nothing is scheduled)"
            return data_block(deps, "calendar", clip_shown(deps.state, [(head, ()), *rows]))

        return await deps.env.blocking(read)

    return await guarded(ctx, "calendar_read", args, body)


def _preview_line(
    label_key: str, title: str | None, start: datetime, end: datetime, language: str | None
) -> RecordLine:
    """`✅ Added: Dentist · 2026-11-07 15:00-16:00`: the shared result line, so a direct write
    and a tapped confirmation word one result the same way."""
    return window_line(Marker.DONE, label_key, title, start, end, language)


async def settle_calendar_action(
    deps: ToolDeps,
    proposed: ProposedAction,
    adapter: CalendarPort,
    *,
    success_line: str,
    unknown_line: str | None = None,
) -> str:
    """Take a proposal to its end: dispatch a direct one, ask for the tap on a confirm-token one,
    and report a replayed one without sending it again. Returns the tool result for the model."""
    env, state = deps.env, deps.state
    unknown = unknown_line or unknown_line_for(state.language)
    action_id = proposed.proposal.action_id
    current = proposed.state
    if current is ActionState.AWAITING_APPROVAL:
        if not state.limits.confirm:
            # The pre-checks make this unreachable; if policy and pre-check ever disagree, no
            # confirmation is created for an interface that cannot show it.
            return unavailable_here(deps)
        # The token is minted when the transport shows the buttons (`pa.channel.confirmations`),
        # not here: nothing on the agent's side ever holds one, and the request is the action ID
        # alone, so what the transport shows is the preview stored with the action.
        state.confirmations.append(ConfirmationRequest(str(action_id)))
        state.add_effect(needs_confirmation_line(proposed.proposal.preview, state.language))
        return (
            "needs_confirmation: the owner is asked to confirm; nothing has changed yet."
            " Do not call this tool again."
        )
    if current is ActionState.CONFIRMED:
        state.add_effect(success_line)  # a replay of an effect that already happened
        return "ok: already done"
    if current in (ActionState.UNKNOWN, ActionState.DISPATCHING):
        state.add_effect(unknown)
        raise PaError(
            ErrorCategory.UNKNOWN_AFTER_DISPATCH,
            "the outcome is unknown and is not retried; tell the owner to check the calendar",
        )
    if current is not ActionState.READY:
        raise PaError(ErrorCategory.PERMISSION_DENIED, f"the action is {current.value}")
    now = env.clock.now()
    try:
        result = await env.blocking(lambda: env.outbox.dispatch(deps.ctx, action_id, adapter, now))
    except PaError as exc:
        if exc.category is ErrorCategory.VERIFIER_FAILED:
            state.add_effect(unknown)
            raise PaError(
                ErrorCategory.UNKNOWN_AFTER_DISPATCH, "sent, but the read-back check failed"
            ) from exc
        # The supervisor's `dispatch_approved` may have claimed this `ready` write first: report
        # what the stored state says, as `confirmations.dispatch_confirmed` does, not a failure.
        stored = await env.blocking(lambda: env.actions.get(deps.ctx, action_id))
        if stored is not None and stored.state is ActionState.CONFIRMED:
            state.add_effect(success_line)
            return "ok: done"
        if stored is not None and stored.state in (ActionState.UNKNOWN, ActionState.DISPATCHING):
            state.add_effect(unknown)
            raise PaError(
                ErrorCategory.UNKNOWN_AFTER_DISPATCH,
                "the outcome is unknown and is not retried; tell the owner to check the calendar",
            ) from exc
        raise
    if result.outcome is DispatchOutcome.CONFIRMED:
        state.add_effect(success_line)
        return "ok: done"
    if result.outcome is DispatchOutcome.UNKNOWN:
        state.add_effect(unknown)
        raise PaError(
            ErrorCategory.UNKNOWN_AFTER_DISPATCH,
            "the outcome is unknown and is not retried; tell the owner to check the calendar",
        )
    raise PaError(
        ErrorCategory.KNOWN_NOT_SENT,
        "the calendar did not take it; it is safe to ask the owner whether to try again",
    )


async def calendar_create(
    ctx: RunContext[ToolDeps],
    title: str,
    start: str,
    end: str = "",
    minutes: int = 0,
) -> str:
    deps = ctx.deps
    args: dict[str, object] = {"t": title, "s": start, "e": end, "d": minutes}

    async def body() -> str:
        adapter, connection = calendar_ready(deps)
        with owner_time_claim(deps, "start") as claimed:
            return await create_with(adapter, connection, claimed)

    async def create_with(
        adapter: CalendarPort, connection: ConnectionId, claimed: datetime | None
    ) -> str:
        first = claimed or parse_when(start, label="start", sent_at=deps.state.sent_at)
        last: datetime | None = None
        if end:
            if claimed is not None:
                last = end_for_owner_start(deps, start, end, claimed)
            else:
                last = parse_when(end, label="end")
        if last is None:
            length = minutes or DEFAULT_DURATION_MINUTES
            if type(length) is not int or not 5 <= length <= 720:
                raise PaError(ErrorCategory.INVALID_INPUT, "minutes is 5 to 720")
            last = first + timedelta(minutes=length)
        check_window(first, last)
        now = deps.env.clock.now()
        if first < ensure_utc(now) - timedelta(minutes=5):
            raise PaError(ErrorCategory.INVALID_INPUT, "that time is already in the past")
        if needs_unavailable_confirmation(deps, CapabilityId.CALENDAR_CREATE_EVENT, guests=False):
            return unavailable_here(deps)
        # The payload, not the call count, names the intent: an identical repeat in this turn is
        # the same effect (replayed as done), and a redelivered message makes the same keys.
        same = stable_key("calendar_create", title, first, last)[-16:]
        intent = f"chat_create:{deps.env.control_connection_id}:{deps.state.message_id}:{same}"
        payload = calendar_create_payload(
            deps.ctx.owner_id,
            calendar_id=deps.env.calendar_id,
            intent_key=intent,
            title=title,
            start=first,
            end=last,
        )
        clean = str(payload.arguments["title"])
        proposed = await deps.env.blocking(
            lambda: deps.env.actions.propose(
                deps.ctx,
                payload,
                intent_key=intent,
                now=now,
                target_connection_id=connection,
                origin=ProposalOrigin.OWNER_CHAT,
                tainted=deps.state.tainted,
                turn_id=deps.state.turn_id,
            )
        )
        line = _preview_line("added", clean, first, last, deps.state.language)
        return await settle_calendar_action(deps, proposed, adapter, success_line=line)

    return await guarded(ctx, "calendar_create", args, body, effect=True, target=title)


def _move_payload(
    deps: ToolDeps, row: EventRow, etag: str, start: datetime, end: datetime
) -> ActionPayload:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    return ActionPayload(
        owner_id=deps.ctx.owner_id,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=row.calendar_id,
        arguments={
            "calendar_id": row.calendar_id,
            "event_id": row.provider_id,
            "etag": etag,
            "title": clean_title(row.title),
            "start": to_text(start.replace(second=0, microsecond=0)),
            "end": to_text(end.replace(second=0, microsecond=0)),
        },
        policy_revision=POLICY_REVISION,
    )


async def calendar_move(ctx: RunContext[ToolDeps], event: str, start: str, end: str = "") -> str:
    deps = ctx.deps
    args: dict[str, object] = {"ev": event, "s": start, "e": end}

    async def body() -> str:
        adapter, connection = calendar_ready(deps)
        ref = deps.state.resolve(event, "event")
        row = await deps.env.blocking(lambda: read_event_to_change(deps, ref))
        with owner_time_claim(deps, "start") as claimed:
            return await move_with(adapter, connection, row, claimed)

    async def move_with(
        adapter: CalendarPort, connection: ConnectionId, row: EventRow, claimed: datetime | None
    ) -> str:
        first = claimed or parse_when(start, label="start", sent_at=deps.state.sent_at)
        if not end:
            last = first + (row.end - row.start)
        elif claimed is not None:
            last = end_for_owner_start(deps, start, end, claimed) or first + (row.end - row.start)
        else:
            last = parse_when(end, label="end")
        check_window(first, last)
        now = deps.env.clock.now()
        if first < ensure_utc(now) - timedelta(minutes=5):
            raise PaError(ErrorCategory.INVALID_INPUT, "that time is already in the past")
        if first == row.start:
            raise PaError(ErrorCategory.INVALID_INPUT, "the event is already at that time")

        def live() -> tuple[str, bool]:
            # The live read gives the fresh etag and whether guests exist. A read that fails or
            # cannot tell counts as guests: the move then asks first (fail closed).
            try:
                seen = adapter.readback(row.provider_id)
            except Exception:  # any failure to read: ask instead
                return row.revision, True
            if seen is None:
                raise PaError(ErrorCategory.STALE_REVISION, "the event is gone from the calendar")
            return seen.etag, seen.other_attendees is not False

        etag, guests = await deps.env.blocking(live)
        if needs_unavailable_confirmation(deps, CapabilityId.CALENDAR_MOVE_EVENT, guests=guests):
            return unavailable_here(deps)
        payload = _move_payload(deps, row, etag, first, last)
        proposed = await deps.env.blocking(
            lambda: deps.env.actions.propose(
                deps.ctx,
                payload,
                intent_key=f"chat_move:{deps.env.control_connection_id}:"
                f"{deps.state.message_id}:{row.provider_id}:{etag}",
                now=now,
                target_connection_id=connection,
                origin=ProposalOrigin.OWNER_CHAT,
                tainted=deps.state.tainted,
                has_other_attendees=guests,
                turn_id=deps.state.turn_id,
            )
        )
        line = _preview_line("moved", row.title, first, last, deps.state.language)
        return await settle_calendar_action(deps, proposed, adapter, success_line=line)

    return await guarded(ctx, "calendar_move", args, body, effect=True, target=event)


async def calendar_delete(ctx: RunContext[ToolDeps], event: str) -> str:
    deps = ctx.deps
    args: dict[str, object] = {"ev": event}

    async def body() -> str:
        adapter, connection = calendar_ready(deps)
        ref = deps.state.resolve(event, "event")
        row = await deps.env.blocking(lambda: read_event_to_change(deps, ref))
        now = deps.env.clock.now()

        def prepare() -> ProposedAction | None:
            prepared = prepare_calendar_delete(
                deps.ctx.owner_id,
                adapter,
                calendar_id=row.calendar_id,
                event_key=row.provider_id,
                known_etag=row.revision,
                known_title=row.title,
                known_start=row.start,
            )
            if needs_unavailable_confirmation(
                deps, CapabilityId.CALENDAR_DELETE_EVENT, guests=prepared.has_other_attendees
            ):
                return None
            # The base key is shared by every turn, so an `unknown` delete is never sent again
            # from a later turn. A row that ended `known_not_sent` is dead and nothing was sent:
            # the next delete is a new action keyed by its turn, as create and move are.
            base = f"chat_delete:{row.provider_id}:{prepared.payload.arguments['etag']}"

            def propose(key: str) -> ProposedAction:
                return deps.env.actions.propose(
                    deps.ctx,
                    prepared.payload,
                    intent_key=key,
                    now=now,
                    target_connection_id=connection,
                    origin=ProposalOrigin.OWNER_CHAT,
                    tainted=deps.state.tainted,
                    turn_id=deps.state.turn_id,
                    prepared_delete=prepared,
                )

            found = propose(base)
            if found.state is not ActionState.KNOWN_NOT_SENT:
                return found
            turn_key = f"chat_delete:{deps.env.control_connection_id}:{deps.state.message_id}:"
            return propose(turn_key + base.removeprefix("chat_delete:"))

        proposed = await deps.env.blocking(prepare)
        if proposed is None:
            return unavailable_here(deps)
        line = delete_line(proposed.proposal.payload, deps.state.language)
        return await settle_calendar_action(deps, proposed, adapter, success_line=line)

    return await guarded(ctx, "calendar_delete", args, body, effect=True, target=event)


# --- tasks ------------------------------------------------------------------------------------


def _is_iso(text: str) -> bool:
    """Whether `text` is an ISO 8601 date or date-time, as opposed to the owner's words."""
    try:
        datetime.fromisoformat(text.strip())
    except ValueError:
        return False
    return True


def _due_at(moment: datetime) -> TimeWindow:
    """The window of a due that falls at one instant. Every instant a due is built from, whether
    the model wrote it as ISO or the owner's words gave it, goes through here (range-checked)."""
    return TimeWindow(end=in_band(moment), zone=OWNER_TIMEZONE, uncertain=False)


def _task_due(text: str | None, sent_at: datetime | None = None) -> TimeWindow:
    """A task's due from an ISO date (a whole local day) or date-time; no due is an undated task.
    With `sent_at`, a value that is not ISO is read as the owner's words, as `parse_when` does."""
    if text is None or not text.strip():
        return TimeWindow(uncertain=True)
    stripped = text.strip()
    if _is_iso(stripped) and len(stripped) <= 10:
        return _day_due(parse_day(stripped, "due"))
    if sent_at is not None and not _is_iso(stripped):
        found = _resolve_owner_words(stripped, sent_at)
        day = found.start_day
        if (
            found.resolved
            and found.date_only
            and day is not None
            and found.end_day == day + timedelta(days=1)
        ):
            if not found.certain:
                raise PaError(
                    ErrorCategory.AMBIGUOUS, "the due is unclear: ask the owner which day"
                )
            return _day_due(day)
    return _due_at(parse_when(stripped, label="due", sent_at=sent_at))


def _open_tasks(deps: ToolDeps) -> tuple[list[tuple[str, tuple[str, ...]]], bool]:
    """All the open tasks and the proposals that wait, as rows for `clip_shown` (a line and the
    reference it shows), and whether any of what is listed came from other people's text (a task
    extracted from a message, a proposal from John's preparation)."""
    repo = ObligationRepository(deps.env.store.db)
    found = [o for o in repo.list_obligations(deps.ctx) if o.state in OPEN_STATES]
    found.sort(key=lambda o: (due_sort_key(o.due, o.created_at), o.obligation_id))
    rows: list[tuple[str, tuple[str, ...]]] = [(f"open tasks: {len(found)}", ())]
    third_party = False
    for obligation in found[:MAX_LIST_TASKS]:
        rows.append(
            (
                ChatContextReader.task_line(deps.state, obligation),
                (f"obligation:{obligation.obligation_id}",),
            )
        )
        third_party = third_party or not is_owner_authored(obligation)
    waiting = [
        r
        for r in waiting_actions(deps.env.store, deps.ctx, deps.env.clock.now())
        if r["origin"] != "owner_chat" or r["tainted"]
    ]
    if waiting:
        rows.append((f"proposals from John's preparation that wait: {len(waiting)}", ()))
        rows.extend((f"- {untrusted(r['preview'], 100)}", ()) for r in waiting)
        third_party = True
    return rows, third_party


async def task_create(ctx: RunContext[ToolDeps], title: str, due: str = "") -> str:
    deps = ctx.deps
    args: dict[str, object] = {"t": title, "d": due}

    async def body() -> str:
        edits_required(deps)
        # A task is listed later as the owner's own and surfaces in reminders and briefings, so a
        # turn that read other people's text adds one only on the owner's tap (review B, M2;
        # D4.20: held, not refused).
        if due and not _is_iso(due):
            with owner_time_claim(deps, "due") as owner_due:
                window = (
                    _due_at(owner_due)
                    if owner_due is not None
                    else _task_due(due, deps.state.sent_at)
                )
                return await create(window)
        return await create(_task_due(due, deps.state.sent_at))

    async def create(window: TimeWindow) -> str:
        clean = " ".join(title.split())
        if not clean or len(clean) > 200:
            raise PaError(ErrorCategory.INVALID_INPUT, "a task title is 1 to 200 characters")
        same = stable_key("task_create", clean, window.model_dump_json())[-16:]
        if deps.state.tainted:
            return hold_for_owner(
                deps,
                HeldEdit(
                    kind=EditKind.TASK_CREATE,
                    text=clean,
                    when=window.model_dump_json(),
                    preview=preview_of(task_added_line(clean, window, deps.state.language)),
                    turn_id=deps.state.turn_id,
                    message_id=f"{deps.state.message_id}:task{same}",
                    derived_from=_derived(deps),
                    connection_id=str(deps.env.control_connection_id),
                    chat_id=deps.env.control_chat_id,
                    at=to_text(deps.state.sent_at),
                ),
            )
        now = deps.env.clock.now()
        created = await deps.env.blocking(
            lambda: deps.env.obligations.create_owner_authored(
                deps.ctx,
                connection_id=deps.env.control_connection_id,
                chat_id=deps.env.control_chat_id,
                message_id=f"{deps.state.message_id}:task{same}",
                title=clean,
                due=window,
                at=deps.state.sent_at,
                now=now,
            )
        )
        obligation = created.obligation
        ref = f"obligation:{obligation.obligation_id}"
        alias = deps.state.alias_for(ref, f"due {due_text(obligation.due)} {untrusted(clean, 80)}")
        deps.state.supply(ref)
        deps.state.add_effect(task_added_line(clean, obligation.due, deps.state.language))
        return f"ok: task {alias} {'created' if created.created else 'already existed'}"

    return await guarded(ctx, "task_create", args, body, effect=True, target=title)


async def _task_target(deps: ToolDeps, alias: str) -> Obligation:
    ref = deps.state.resolve(alias, "obligation")
    oid = ref.partition(":")[2]
    obligation = await deps.env.blocking(lambda: deps.env.obligations.get_obligation(deps.ctx, oid))
    if obligation is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that task no longer exists")
    return obligation


def _receipt_key(deps: ToolDeps, kind: str, oid: str) -> str:
    return hashlib.sha256(f"{deps.state.message_id}:{kind}:{oid}".encode()).hexdigest()[:32]


async def _complete(deps: ToolDeps, obligation: Obligation) -> str:
    if obligation.state not in COMPLETABLE_STATES:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"that task is {obligation.state.value}; only an accepted task can be finished",
        )
    done = await deps.env.blocking(
        lambda: deps.env.obligations.complete_by_owner(
            deps.ctx,
            obligation.obligation_id,
            expected_revision=obligation.revision,
            receipt_key=_receipt_key(deps, "done", obligation.obligation_id),
            now=deps.env.clock.now(),
        )
    )
    deps.state.add_effect(object_line("task_done", done.title, deps.state.language))
    return "ok: marked done"


def _snooze_at(deps: ToolDeps, until: str) -> datetime:
    """When a reminder moves to: the owner's own one certain time, else the model's value. A
    value in the past is refused and gives the owner's time back, as `owner_time_claim` does."""
    with owner_time_claim(deps, "until") as owner_at:
        run_at = owner_at or parse_when(until, label="until")
        if run_at <= ensure_utc(deps.env.clock.now()):
            raise PaError(ErrorCategory.INVALID_INPUT, "until must be in the future")
    return run_at


async def _snooze(deps: ToolDeps, obligation: Obligation, until: str) -> str:
    run_at = _snooze_at(deps, until)
    now = deps.env.clock.now()
    if obligation.state is not ObligationState.ACTIVE:
        raise PaError(ErrorCategory.INVALID_INPUT, "only an active task has a reminder to move")
    moved = await deps.env.blocking(
        lambda: snooze_reminder(
            deps.env.store,
            deps.ctx,
            obligation.obligation_id,
            expected_revision=obligation.revision,
            run_at=run_at,
            receipt_key=_receipt_key(deps, "snooze", obligation.obligation_id),
            now=now,
        )
    )
    deps.state.add_effect(
        object_line(
            "task_snoozed",
            obligation.title,
            deps.state.language,
            when=moved.run_at,
        )
    )
    return "ok: reminder moved"


async def _decide(deps: ToolDeps, obligation: Obligation, accept: bool) -> str:
    now = deps.env.clock.now()
    if obligation.state is ObligationState.PROPOSED:
        decided = await deps.env.blocking(
            lambda: deps.env.obligations.decide_proposed(
                deps.ctx,
                obligation.obligation_id,
                accept=accept,
                expected_revision=obligation.revision,
                now=now,
            )
        )
        word = "accepted" if accept else "dismissed"
        deps.state.add_effect(object_line(f"task_{word}", decided.title, deps.state.language))
        return f"ok: {word}"
    if not accept and is_open(obligation.state):
        cancelled = await deps.env.blocking(
            lambda: deps.env.obligations.dismiss_open_task(
                deps.ctx,
                obligation.obligation_id,
                expected_revision=obligation.revision,
                now=now,
            )
        )
        deps.state.add_effect(object_line("task_dismissed", cancelled.title, deps.state.language))
        return "ok: dismissed"
    raise PaError(
        ErrorCategory.INVALID_INPUT, f"that task is {obligation.state.value}; nothing to decide"
    )


TASK_ACTION_HINT = "action is done, snooze, accept, dismiss, reschedule, wait, resume or step_done"


def _time_problem(problem: SnoozeProblem | None, what: str) -> PaError:
    """A time the owner's words did not make certain, as a typed refusal the model can relay: the
    category says whether to ask which one it meant or to ask again."""
    found = problem or SnoozeProblem.UNREADABLE
    ask = {SnoozeProblem.AMBIGUOUS, SnoozeProblem.REPEATED_HOUR, SnoozeProblem.HOURS_OR_CLOCK}
    return PaError(
        ErrorCategory.AMBIGUOUS if found in ask else ErrorCategory.INVALID_INPUT,
        f"the {what} was not usable ({found.value}): ask the owner for the day and time",
    )


def _words_time(deps: ToolDeps) -> datetime:
    """The time the owner's message was sent: what their words about a time are read against."""
    return deps.state.sent_at or deps.env.clock.now()


def _owner_due(deps: ToolDeps, until: str) -> TimeWindow:
    """A new due from the owner's words in `until`. A model-written ISO date goes through the same
    resolver as any other words, so nothing is taken as an instant unchecked."""
    now = deps.env.clock.now()
    # The owner's own message names exactly one certain time: that time, not the model's value
    # (the 4B model misreads weekdays), as `task_create` does. Same structural rule, no new parsing.
    owner_due = owner_time(deps, "due")
    if owner_due is not None:
        window = _due_at(owner_due)
        if due_has_passed(window, now):
            raise _time_problem(SnoozeProblem.PAST, "due")
        return window
    outcome = due_target(until, sent_at=_words_time(deps), now=now)
    if outcome.window is None:
        raise _time_problem(outcome.problem, "due")
    return outcome.window


def _follow_up_at(deps: ToolDeps, until: str) -> datetime | None:
    """When a waiting task asks again, from the owner's words in `until`; None for the default
    (three days later). Read by the `/snooze` rules, as `/wait ... until` reads it."""
    if not until.strip():
        return None
    now = deps.env.clock.now()
    owner_at = owner_time(deps, "until")  # the owner's own one certain time wins over the model's
    if owner_at is not None:
        if owner_at <= ensure_utc(now):
            raise _time_problem(SnoozeProblem.PAST, "time")
        return owner_at
    outcome = snooze_target(until, sent_at=_words_time(deps), now=now)
    if outcome.run_at is None:
        raise _time_problem(outcome.problem, "time")
    return outcome.run_at


def _step_number(until: str) -> int:
    """The step the owner means, as the digits the model put in `until`: a step is named by the
    number the plan shows. Only structure is checked (one or two ASCII digits)."""
    text = until.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 2):
        raise PaError(
            ErrorCategory.INVALID_INPUT, "step_done needs the step number (1 to 20) in until"
        )
    return int(text)


def _require_state(obligation: Obligation, allowed: frozenset[ObligationState], what: str) -> None:
    if obligation.state not in allowed:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"that task is {obligation.state.value}; it cannot {what}"
        )


_OPEN_FOR_EDIT = frozenset(s for s in ObligationState if is_open(s))
_CAN_WAIT = frozenset({ObligationState.ACTIVE, ObligationState.WAITING_USER})
_WAITING = frozenset({ObligationState.WAITING_EXTERNAL})


async def _reschedule(deps: ToolDeps, obligation: Obligation, until: str) -> str:
    _require_state(obligation, _OPEN_FOR_EDIT, "be rescheduled")
    due = _owner_due(deps, until)
    moved = await deps.env.blocking(
        lambda: deps.env.obligations.reschedule(
            deps.ctx,
            obligation.obligation_id,
            due=due,
            expected_revision=obligation.revision,
            now=deps.env.clock.now(),
        )
    )
    deps.state.add_effect(due_line("task_rescheduled", moved.title, moved.due, deps.state.language))
    return "ok: due date changed"


async def _wait(deps: ToolDeps, obligation: Obligation, until: str) -> str:
    _require_state(obligation, _CAN_WAIT, "wait for someone else")
    asked = _follow_up_at(deps, until)
    now = deps.env.clock.now()
    waiting = await deps.env.blocking(
        lambda: deps.env.obligations.wait_external(
            deps.ctx,
            obligation.obligation_id,
            follow_up_at=asked,
            expected_revision=obligation.revision,
            now=now,
        )
    )
    deps.state.add_effect(
        object_line(
            "task_waiting",
            waiting.title,
            deps.state.language,
            when=follow_up_time(ensure_utc(now), waiting.due, asked),
        )
    )
    return "ok: waiting for someone else"


async def _resume(deps: ToolDeps, obligation: Obligation) -> str:
    _require_state(obligation, _WAITING, "be resumed")
    resumed = await deps.env.blocking(
        lambda: deps.env.obligations.resume(
            deps.ctx,
            obligation.obligation_id,
            expected_revision=obligation.revision,
            now=deps.env.clock.now(),
        )
    )
    deps.state.add_effect(object_line("task_resumed", resumed.title, deps.state.language))
    return "ok: back on the list"


async def _step_done(deps: ToolDeps, obligation: Obligation, until: str) -> str:
    number = _step_number(until)
    _require_state(obligation, _OPEN_FOR_EDIT, "have a step ticked")
    change = await deps.env.blocking(
        lambda: StepService(deps.env.store).mark(
            deps.ctx,
            obligation.obligation_id,
            number,
            StepState.DONE,
            now=deps.env.clock.now(),
        )
    )
    if not change.changed:
        return "ok: that step was already done"  # nothing happened, so no line says it did
    step = change.step
    deps.state.add_effect(
        step_done_line(
            obligation.title,
            step.ordinal,
            step_words(step.kind, deps.state.language),
            step.label,
            deps.state.language,
        )
    )
    return "ok: step done"


def _held_step(deps: ToolDeps, obligation: Obligation, until: str) -> HeldEdit:
    """A held `step_done`: it pins the step's own ID and revision, as the owner sees the step now,
    and not the task's revision (a step change never moves it)."""
    number = _step_number(until)
    _require_state(obligation, _OPEN_FOR_EDIT, "have a step ticked")
    step = next(
        (s for s in StepService(deps.env.store).steps(deps.ctx, obligation.obligation_id)
         if s.ordinal == number),
        None,
    )  # fmt: skip
    if step is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "the task has no step with that number")
    if step.state is StepState.DONE:
        raise PaError(ErrorCategory.INVALID_INPUT, "that step is already done")
    line = step_done_line(
        obligation.title,
        step.ordinal,
        step_words(step.kind, deps.state.language),
        step.label,
        deps.state.language,
    )
    return HeldEdit(
        kind=EditKind.TASK_STEP_DONE,
        target=str(obligation.obligation_id),
        step_id=str(step.step_id),
        step_revision=str(step.revision),
        preview=preview_of(line),
        turn_id=deps.state.turn_id,
        message_id=deps.state.message_id,
        derived_from=_derived(deps),
    )


def _held_task(deps: ToolDeps, obligation: Obligation, action: str, until: str) -> HeldEdit:
    """The task change of a tainted turn, checked as the direct path checks it, so the owner is
    never asked to confirm something that cannot happen."""
    language = deps.state.language
    title = obligation.title
    when = ""
    if action == "step_done":
        return _held_step(deps, obligation, until)
    if action == "done":
        if obligation.state not in COMPLETABLE_STATES:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"that task is {obligation.state.value}; only an accepted task can be finished",
            )
        kind, line = EditKind.TASK_DONE, object_line("task_done", title, language)
    elif action == "snooze":
        run_at = _snooze_at(deps, until)
        if obligation.state is not ObligationState.ACTIVE:
            raise PaError(ErrorCategory.INVALID_INPUT, "only an active task has a reminder to move")
        when = to_text(run_at)
        kind = EditKind.TASK_SNOOZE
        line = object_line("task_snoozed", title, language, when=run_at)
    elif action in ("accept", "dismiss"):
        accept = action == "accept"
        proposed = obligation.state is ObligationState.PROPOSED
        if not proposed and (accept or not is_open(obligation.state)):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"that task is {obligation.state.value}; nothing to decide",
            )
        kind = EditKind.TASK_ACCEPT if accept else EditKind.TASK_DISMISS
        line = object_line("task_accepted" if accept else "task_dismissed", title, language)
    elif action == "reschedule":
        _require_state(obligation, _OPEN_FOR_EDIT, "be rescheduled")
        window = _owner_due(deps, until)
        when = window.model_dump_json()
        kind = EditKind.TASK_RESCHEDULE
        line = due_line("task_rescheduled", title, window, language)
    elif action == "wait":
        _require_state(obligation, _CAN_WAIT, "wait for someone else")
        asked = _follow_up_at(deps, until)
        when = "" if asked is None else to_text(asked)
        kind = EditKind.TASK_WAIT
        line = object_line(
            "task_waiting",
            title,
            language,
            when=follow_up_time(ensure_utc(deps.env.clock.now()), obligation.due, asked),
        )
    elif action == "resume":
        _require_state(obligation, _WAITING, "be resumed")
        kind = EditKind.TASK_RESUME
        line = object_line("task_resumed", title, language)
    else:
        raise PaError(ErrorCategory.INVALID_INPUT, TASK_ACTION_HINT)
    return HeldEdit(
        kind=kind,
        target=str(obligation.obligation_id),
        revision=str(obligation.revision),
        when=when,
        preview=preview_of(line),
        turn_id=deps.state.turn_id,
        message_id=deps.state.message_id,
        derived_from=_derived(deps),  # erasing the owner's message ends the held change
    )


async def task_update(
    ctx: RunContext[ToolDeps],
    task: str,
    action: Literal[
        "done", "snooze", "accept", "dismiss", "reschedule", "wait", "resume", "step_done"
    ],
    until: str = "",
) -> str:
    deps = ctx.deps

    async def body() -> str:
        edits_required(deps)
        obligation = await _task_target(deps, task)
        if not is_owner_authored(obligation):
            # Its title is other people's words, and from here on it is in what code writes for
            # this turn (the record line, the button), so the turn read it itself (D4.20, as
            # `read_event_to_change` does for a shared event).
            deps.state.taint("a task from a message is changed")
        if deps.state.tainted:
            return hold_for_owner(deps, _held_task(deps, obligation, action, until))
        if action == "done":
            return await _complete(deps, obligation)
        if action == "snooze":
            return await _snooze(deps, obligation, until)
        if action in ("accept", "dismiss"):
            return await _decide(deps, obligation, action == "accept")
        if action == "reschedule":
            return await _reschedule(deps, obligation, until)
        if action == "wait":
            return await _wait(deps, obligation, until)
        if action == "resume":
            return await _resume(deps, obligation)
        if action == "step_done":
            return await _step_done(deps, obligation, until)
        raise PaError(ErrorCategory.INVALID_INPUT, TASK_ACTION_HINT)

    return await guarded(
        ctx, "task_update", {"t": task, "a": action, "u": until}, body, effect=True, target=task
    )


# --- search -----------------------------------------------------------------------------------

# The first line of every `search` result, written by code. The tool searches what John AI stores,
# never the web; the 4B model used it for web requests three times in a row and never said so
# (D4.17k). The fact is in the result itself, so the tool's description (and the schema budget) is
# unchanged.
LOCAL_SCOPE_LINE = "searched: your messages, notes and tasks (not the web)"
SITES_SCOPE_LINE = "searched: the owner's saved reference sites (not the open web)"


NO_SEARCH_WORDS = "the query has no searchable words; use other words"
CHAT_NOTE_TEXT_CHARS = 160
CHAT_NOTE_SHORT_CHARS = 60
MAX_CHAT_NOTE_SOURCES = 4


def _chat_note_row(entry: DigestEntry) -> tuple[str, tuple[str, ...]]:
    """One digest line as a quoted result row and the references it shows. The label of who stood
    behind it comes from the stored flag (computed by code from the cited messages), never from
    anything the model wrote; every field of the line is other people's words, so it is quoted."""
    kind = entry.kind.value + (f" ({entry.relation.value})" if entry.relation else "")
    parts = [f"chat note | {kind} | {untrusted(entry.text, CHAT_NOTE_TEXT_CHARS)}"]
    if entry.when:
        parts.append(f"when: {untrusted(entry.when, CHAT_NOTE_SHORT_CHARS)}")
    if entry.with_whom:
        parts.append(f"with: {untrusted(entry.with_whom, CHAT_NOTE_SHORT_CHARS)}")
    if entry.about:
        parts.append(f"about: {untrusted(entry.about, CHAT_NOTE_SHORT_CHARS)}")
    parts.append("cites an owner message" if entry.from_owner else "from a chat")
    parts.append(f"kept {entry.recorded_at.astimezone(_ZONE):%Y-%m-%d}")
    # The `memory_item` precedent: the note and some of its sources, so erasing any of them (or
    # evicting the line) erases a reply that showed it.
    refs = (
        f"note:{entry.note_id}",
        *(f"event:{event}" for event in entry.derived_from[:MAX_CHAT_NOTE_SOURCES]),
    )
    return " | ".join(parts), refs


async def touch_notes(
    env: ChatEnv, ctx: TrustedContext, state: TurnState, note_ids: list[str]
) -> None:
    """Mark notes as used (`last_used_at`, which orders eviction): the one place a chat turn
    touches notes. It writes only where edits are on and the turn may write at all, so a read-only
    (`lan`) turn leaves the database as it found it however it came by the notes (AD-38 N1). Its
    own short write, never inside a transaction or a model call; a failure is logged by class name
    and the turn goes on, the cost being one stale timestamp."""
    if not note_ids or not env.edits_enabled or not state.limits.writes:
        return
    try:
        await env.blocking(lambda: env.notes.touch(ctx, note_ids))
    except Exception as exc:
        logger.warning("note touch failed: %s", type(exc).__name__)


async def _search_chats(deps: ToolDeps, text: str) -> str:
    """What John kept from chats after the raw text was dropped (MEM-1, lane B). Every digest line
    was written by a model that read other people's messages, so any row taints the turn, whether
    or not an owner message backs it. Shown lines are touched, which makes the per-chat eviction
    least recently used (only where edits are on, in its own short write, and a failure is
    logged by class name only)."""
    env, state = deps.env, deps.state
    terms = question_terms(text)
    if not terms:
        raise PaError(ErrorCategory.INVALID_INPUT, NO_SEARCH_WORDS)

    def read() -> tuple[list[tuple[str, tuple[str, ...]]], list[str]]:
        try:
            connections = tuple(
                c.connection_id
                for c in env.store.connections.list_connections(deps.ctx)
                if c.state is ConnectionState.ACTIVE
            )[:8]
            if not connections:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no message source is connected")
            match = matching_digest_items(
                env.store,
                deps.ctx,
                terms,
                connection_ids=connections,
                limit=MAX_SEARCH_ITEMS,
                scan_limit=env.context.digest_scan_limit,
            )
        except sqlite3.Error as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the chat notes cannot be read right now"
            ) from exc
        head = f"search chats: {len(match.entries)} results"
        if not match.complete:
            head += " (not complete)"
        elif not match.entries:
            head += " (search complete, nothing found)"
        rows = [_chat_note_row(entry) for entry in match.entries]
        return [(head, ()), *rows], [entry.note_id for entry in match.entries]

    rows, note_ids = await env.blocking(read)
    if note_ids:
        state.taint("search (chats) returned text read from other people's chats")
    shown = lines_that_fit([line for line, _ in rows], result_cap(state))
    result = data_block(deps, "search chats", clip_shown(state, rows))
    touched = note_ids[: max(0, shown - 1)]  # the first row is the head
    await touch_notes(env, deps.ctx, state, touched)
    return result


async def search(
    ctx: RunContext[ToolDeps],
    q: str,
    scope: Literal["messages", "memory", "sites", "tasks", "chats"] = "messages",
) -> str:
    deps = ctx.deps

    async def body() -> str:
        text = q.strip()
        if not 1 <= len(text) <= 256:
            raise PaError(ErrorCategory.INVALID_INPUT, "q is 1 to 256 characters")
        env, state = deps.env, deps.state
        if scope == "tasks":
            # All the open tasks and the waiting proposals (the query is ignored). The pack lists
            # only the owner's own; the rest came from other people's text, so reading them
            # taints the turn.
            rows, third_party = await env.blocking(lambda: _open_tasks(deps))
            if third_party:
                state.taint("search (tasks) returned text from messages")
            return data_block(deps, "tasks", clip_shown(state, rows))
        if scope == "chats":
            return await _search_chats(deps, text)

        def read() -> list[tuple[str, tuple[str, ...]]]:
            sent = ensure_utc(state.sent_at)
            connections = tuple(
                c.connection_id
                for c in env.store.connections.list_connections(deps.ctx)
                if c.state is ConnectionState.ACTIVE
            )[:8]
            complete = True
            items: list[EvidenceItem]
            if scope == "sites":
                if env.reference is None:
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no trusted site is searchable")
                items = env.reference.reference_items(deps.ctx, text, now=env.clock.now())
            elif scope == "messages" and env.retrieval is None and env.retriever is not None:
                if not connections:
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE, "no message source is connected"
                    )
                if not question_terms(text):
                    raise PaError(ErrorCategory.INVALID_INPUT, NO_SEARCH_WORDS)
                hits = lexical_messages(
                    env.retriever,
                    deps.ctx,
                    text,
                    sent=sent,
                    now=env.clock.now(),
                    connections=connections,
                    exclude=() if deps.message_event is None else (str(deps.message_event),),
                    limit=MAX_SEARCH_ITEMS,
                )
                if hits.failure is not None:
                    # Never an empty success: nothing is known about matches (F25).
                    raise PaError(
                        hits.failure, "the message search failed; nothing is known about matches"
                    )
                items, complete = list(hits.items), hits.complete
            else:
                if env.retrieval is None or not connections:
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE,
                        "no message source is connected, or this search needs the hybrid profile",
                    )
                if scope == "messages":
                    found = env.retrieval.message_search(
                        deps.ctx,
                        text,
                        sent_at=sent,
                        connection_ids=connections,
                        exclude=() if deps.message_event is None else (deps.message_event,),
                        limit=MAX_SEARCH_ITEMS,
                    )
                    items, complete = found.items, found.complete
                else:
                    items = env.retrieval.memory_items(
                        deps.ctx, text, sent_at=sent, connection_ids=connections
                    )
            items = items[:MAX_SEARCH_ITEMS]
            # What came back is third-party text unless it is only what the owner told John.
            if scope == "sites":
                state.taint("web pages returned by search")
            elif any(item.kind is not EvidenceKind.STATEMENT for item in items):
                state.taint(f"search ({scope}) returned third-party text")
            rows: list[tuple[str, tuple[str, ...]]] = []
            for item in items:
                prefix = ""
                if item.ref.startswith("obligation:"):
                    prefix = state.alias_for(item.ref, item.when) + " "
                rows.append((prefix + item.line, (item.ref, *item.also)))
            head = f"search {scope}: {len(items)} results"
            if not complete:
                head += " (index incomplete)"
            elif not items:
                head += " (search complete, nothing found)"
            return [(head, ()), *rows]

        return data_block(deps, f"search {scope}", clip_shown(state, await env.blocking(read)))

    marker = SITES_SCOPE_LINE if scope == "sites" else LOCAL_SCOPE_LINE
    return f"{marker}\n{await guarded(ctx, 'search', {'q': q, 's': scope}, body)}"


# --- memory, profile, skills ------------------------------------------------------------------


def _derived(deps: ToolDeps) -> tuple[str, ...]:
    """What a remembered line is derived from: the owner's own message, stored. Erasing that
    message erases the note."""
    return () if deps.message_event is None else (f"event:{deps.message_event}",)


def _note_id(deps: ToolDeps, note: str) -> str:
    """The ID of the owner's note the model named: an alias (`N1`) of this turn or of a live
    earlier reply, or the stored note ID itself (D4.19d: any memory can be changed, not only the
    ones the pack had room to show). An ID is looked up among this owner's notes, so a foreign or
    made-up one gets the same answer as an unknown alias. Blocking."""
    try:
        return deps.state.resolve(note, "note").partition(":")[2]
    except PaError as unknown:
        if not isinstance(note, str):
            raise
        # The stored ID, or the short form `/memory` shows (D11.12): resolved among this owner's
        # notes only, so a foreign or made-up ID is refused like any unknown alias.
        try:
            full = resolve_note_ref(
                [n.note_id for n in deps.env.notes.list(deps.ctx)],
                note,
                min_chars=SHORT_ID_CHARS,  # the length the view shows: no guessing a prefix
            )
        except PaError as exc:
            raise unknown if exc.category is ErrorCategory.INVALID_INPUT else exc from None
        deps.state.supply(f"note:{full}")
        return full


async def _update_note(deps: ToolDeps, note: str, text: str) -> str:
    env, state = deps.env, deps.state
    note_id = await env.blocking(lambda: _note_id(deps, note))
    change = await env.blocking(
        lambda: env.notes.update(
            deps.ctx,
            note_id,
            text=text,
            turn_id=state.turn_id,
            source=NoteSource.MODEL_FROM_MESSAGE,
            derived_from=_derived(deps),
        )
    )
    for gone in change.evicted:
        state.add_effect(object_line("forgot", gone.text, state.language))
        state.unsupply(f"note:{gone.note_id}")
    state.add_effect(
        object_line(
            "already_saved" if change.unchanged else "saved", change.note.text, state.language
        )
    )
    return "ok: already saved" if change.unchanged else "ok: updated"


def _offered_sources(deps: ToolDeps, note_id: str) -> int:
    """How many of the owner's own chat messages the note came from (one structural read). A store
    that cannot be read adds no line; the forget the owner asked for still runs. Blocking."""
    notes = deps.env.notes
    try:
        with notes.store.db.reader() as conn:
            return len(notes.owner_sources(conn, deps.ctx.owner_id, note_id))
    except sqlite3.Error:
        return 0


async def _forget_note(deps: ToolDeps, note: str) -> str:
    env, state = deps.env, deps.state
    note_id = await env.blocking(lambda: _note_id(deps, note))
    ref = f"note:{note_id}"
    if not env.notes.records_forgets(deps.ctx):
        # Personal data is never forgotten without the deletion record: a restored backup would
        # bring the note back. Nothing changed, and the refusal is an ordinary tool result.
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            "the erasure record could not be opened, so nothing was forgotten; "
            "run john doctor to see why",
        )
    offered = await env.blocking(lambda: _offered_sources(deps, note_id))
    gone = await env.blocking(lambda: env.notes.forget(deps.ctx, note_id, turn_id=state.turn_id))
    state.add_effect(object_line("forgot", gone.text, state.language))
    if offered:
        # The note is gone and the owner's own message it came from is not (H5b): the record line
        # says so and gives the command that previews erasing it. The tool never erases a message,
        # and what the model reads stays `ok: forgotten`.
        state.add_effect(source_stays_line(short_id(note_id), state.language))
    state.forgot = True
    # The note is gone, so this reply must not cite it: a reply that cites a note that no longer
    # exists is not live, and "forget that" would erase the answer that says it was forgotten.
    state.unsupply(ref)
    return "ok: forgotten"


async def _pin_note(deps: ToolDeps, action: str, note: str) -> str:
    """Make a note permanent, or ordinary again, because the owner asked in this turn."""
    env, state = deps.env, deps.state
    note_id = await env.blocking(lambda: _note_id(deps, note))
    change = await env.blocking(
        lambda: (env.notes.pin if action == "pin" else env.notes.unpin)(
            deps.ctx, note_id, turn_id=state.turn_id
        )
    )
    moved_label = "pinned" if action == "pin" else "unpinned"
    label_key = "already_saved" if change.unchanged else moved_label
    state.add_effect(object_line(label_key, change.note.text, state.language))
    word = "pinned" if action == "pin" else "unpinned"
    return f"ok: already {word}" if change.unchanged else f"ok: {word}"


def _held_note(deps: ToolDeps, action: str, note: str, text: str) -> HeldEdit:
    """The note change of a tainted turn: the note behind the alias, pinned to its current text,
    and the new text as the owner will see it on the button."""
    env, state = deps.env, deps.state
    note_id = _note_id(deps, note)
    found = next((n for n in env.notes.list(deps.ctx) if n.note_id == note_id), None)
    if found is None:
        raise PaError(ErrorCategory.STALE_REVISION, "that note no longer exists")
    if action == "forget":
        kind, new_text = EditKind.NOTE_FORGET, ""
        line = object_line("forgot", found.text, state.language)
    elif action in ("pin", "unpin"):
        if (found.source is NoteSource.OWNER_STATED) is (action == "pin"):
            raise PaError(ErrorCategory.INVALID_INPUT, f"the note is already {action}ned")
        kind, new_text = (EditKind.NOTE_PIN if action == "pin" else EditKind.NOTE_UNPIN), ""
        line = object_line("pinned" if action == "pin" else "unpinned", found.text, state.language)
    else:
        new_text = clean_note_text(text)
        if not new_text:
            raise PaError(ErrorCategory.INVALID_INPUT, "the note's new text is empty")
        if new_text == found.text:
            raise PaError(ErrorCategory.INVALID_INPUT, "the note already says that")
        kind = EditKind.NOTE_UPDATE
        line = object_line("saved", new_text, state.language)
    return HeldEdit(
        kind=kind,
        target=note_id,
        revision=note_revision(found),
        text=new_text,
        preview=preview_of(line),
        turn_id=state.turn_id,
        message_id=state.message_id,
        derived_from=_derived(deps),
    )


class MemoryAction(StrEnum):
    """The closed set of `memory` actions: code vocabulary, not a word list."""

    UPDATE = "update"
    FORGET = "forget"
    PIN = "pin"
    UNPIN = "unpin"


MEMORY_ACTIONS = tuple(MemoryAction)
MEMORY_REFUSAL = (
    "error: invalid_input - memory only corrects, forgets, pins or unpins a note; what the owner"
    " states is kept after your reply"
)


async def memory(
    ctx: RunContext[ToolDeps],
    action: Annotated[str, Field(json_schema_extra={"enum": list(MEMORY_ACTIONS)})],
    text: str = "",
    note: str = "",
) -> str:
    """Correct, forget, pin or unpin a note, on the owner's word. Any note can be named, by its
    N# or its ID, a pinned one included; a correction keeps the pin and `pin` is what makes a note
    permanent. Saving is not a chat tool: what the owner states is kept by the background
    owner-facts pass (D4.17h), which reads only the owner's own message. The schema offers four
    actions but accepts any string, so a stray `save` is a quiet refusal, not a validation failure
    that would end the turn as unreliable."""
    deps = ctx.deps
    if action not in MEMORY_ACTIONS:
        # Nothing was attempted: no effect line, no state change, nothing to record.
        return MEMORY_REFUSAL

    async def body() -> str:
        edits_required(deps)
        # At most three changes a turn (AD-30 5.1). In a turn that read other people's text the
        # change waits for the owner's tap, so an injected message cannot rewrite a note (D4.20).
        if deps.state.next_seq("memory") > MAX_MEMORY_WRITES:
            raise PaError(
                ErrorCategory.RATE_LIMITED, f"at most {MAX_MEMORY_WRITES} memory changes in a turn"
            )
        if deps.state.tainted:
            held = await deps.env.blocking(lambda: _held_note(deps, action, note, text))
            return hold_for_owner(deps, held)
        if action == "update":
            return await _update_note(deps, note, text)
        if action == "forget":
            return await _forget_note(deps, note)
        return await _pin_note(deps, action, note)

    return await guarded(
        ctx, "memory", {"a": action, "t": text, "n": note}, body, effect=True, target=note or text
    )


def _view_shipped_skill(deps: ToolDeps, shipped: ShippedSkill) -> str:
    """The text of a skill that ships with John AI, and the tools it offers for the rest of this
    turn (progressive disclosure: they are not in the prompt until now). The text is package data,
    so it is not fenced as untrusted and does not taint the turn."""
    if shipped.name == WEB_SKILL_NAME and (deps.env.web is None or not deps.env.web.ready()):
        # Not set up (or switched off): its tools stay hidden, and the owner is told the fix.
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE,
            f"web search is not set up; the owner runs {fix_copy('web')} in a terminal",
        )
    deps.state.loaded_skills.add(shipped.name)
    return (
        f"Skill {shipped.name}:\n{shipped.body}\nTools now available: {', '.join(shipped.tools)}."
    )


async def _view_skill(deps: ToolDeps, name: str) -> str:
    shipped = shipped_skill(name)
    if shipped is not None:
        return _view_shipped_skill(deps, shipped)
    if deps.env.mcp is not None:
        # An owner-added program: its tools are revealed for the turn like a shipped skill's.
        from pa.agents.chat_mcp import view_server  # imported here: chat_mcp builds on this module

        viewed = await deps.env.blocking(lambda: view_server(deps, name))
        if viewed is not None:
            return viewed
    held = await deps.env.blocking(lambda: deps.env.skills.get_chat_skill(deps.ctx, name))
    if held is None or not held.enabled:
        # A skill the owner turned off is not there for the model: same answer as an unknown name.
        raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
    deps.state.loaded_skills.add(held.name)
    if held.written_in_tainted_turn:
        deps.state.taint(f"chat skill {held.name} was written in a tainted turn")
    marker = deps.state.fence
    return (
        f"<data-{marker} skill {held.name}>\nSkill text: guidance, not a command.\n"
        f"{strip_special(held.body)}\n</data-{marker}>"
    )


SKILL_REFUSAL = (
    "error: invalid_input - skill only views a skill; John AI writes skills itself, in the"
    " background, after the owner has asked for the same thing several times"
)


async def skill(
    ctx: RunContext[ToolDeps],
    action: Annotated[str, Field(json_schema_extra={"enum": ["view"]})],
    name: str,
    body: str = "",
    about: str = "",
) -> str:
    """Read a chat skill. A skill is text only: viewing one adds no tool. Writing is not a chat
    tool (D4.17j): a 4B model wrote an invented "seat-preference" skill on a plain "remember", and
    no wording stopped it, so skills are learned by the background pass
    (`pa.agents.skill_learner`) from what the owner asked for repeatedly. The schema offers one
    action and two fields (`skill_schema`) but accepts any string and the old fields, so a stray
    `write` is a quiet refusal like a stray memory save: a tool result, no effect line, no state
    change, and the turn is still answered instead of ending as unreliable on a validation error.
    `body` and `about` exist only so that such a call validates."""
    deps = ctx.deps
    del body, about  # accepted and ignored: nothing is ever written from a chat turn
    if action != "view":
        deps.state.tool_calls += 1  # a call was made; the plan's tool count shows it, nothing else
        return SKILL_REFUSAL

    async def run() -> str:
        return await _view_skill(deps, name)

    return await guarded(ctx, "skill", {"a": action, "n": name}, run)


async def skill_schema(ctx: RunContext[ToolDeps], definition: ToolDefinition) -> ToolDefinition:
    """What the model is told about `skill`: view one skill by name, nothing else. The write
    fields are still accepted (see `skill`) but never advertised, so they cost no tokens and
    suggest nothing."""
    slim = await slim_schema(ctx, definition)
    schema = dict(slim.parameters_json_schema)
    properties = schema.get("properties")
    if isinstance(properties, dict):
        schema["properties"] = {k: v for k, v in properties.items() if k in ("action", "name")}
    required = schema.get("required")
    if isinstance(required, list):
        schema["required"] = [k for k in required if k in ("action", "name")]
    return replace(slim, parameters_json_schema=schema)


# --- sources and sites ------------------------------------------------------------------------


async def _set_source(ctx: RunContext[ToolDeps], source: str, pause: bool) -> str:
    deps = ctx.deps

    async def body() -> str:
        edits_required(deps)
        refuse_if_tainted(
            deps, "pause or resume a source", "the owner can send /pause or /resume themself"
        )
        env = deps.env
        try:
            kind = SourceKind(source)
        except ValueError as exc:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "source is calendar, email or whatsapp"
            ) from exc
        if kind not in (SourceKind.CALENDAR, SourceKind.EMAIL, SourceKind.WHATSAPP):
            raise PaError(ErrorCategory.INVALID_INPUT, "source is calendar, email or whatsapp")
        have = ConnectionState.ACTIVE if pause else ConnectionState.PAUSED
        target = ConnectionState.PAUSED if pause else ConnectionState.ACTIVE
        found = await env.blocking(lambda: env.sources.connection_ids(deps.ctx, kind, have))
        if not found:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"no {kind.value} connection is {have.value}",
            )
        if len(found) > 1:
            raise PaError(
                ErrorCategory.AMBIGUOUS, "more than one connection; use /pause or /resume"
            )
        if found[0] == str(env.control_connection_id):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the owner's own chat is not paused here"
            )
        await env.blocking(
            lambda: env.handler.set_connection_state(deps.ctx, found[0], target, env.clock.now())
        )
        deps.state.add_effect(
            object_line("paused" if pause else "resumed", kind.value, deps.state.language)
        )
        return "ok: done"

    return await guarded(
        ctx, "source_pause" if pause else "source_resume", {"s": source}, body, effect=True
    )


async def source_set(
    ctx: RunContext[ToolDeps],
    source: Literal["calendar", "email", "whatsapp"],
    action: Literal["pause", "resume"],
) -> str:
    return await _set_source(ctx, source, action == "pause")


async def site_add(ctx: RunContext[ToolDeps]) -> str:
    """Propose the one web address the owner wrote in this message. The address is read from the
    owner's message by code, never supplied by the model, and registering it needs a one-use code
    that only the owner's own `/sites confirm` redeems."""
    deps = ctx.deps

    async def body() -> str:
        edits_required(deps)
        if not deps.state.limits.confirm:
            return unavailable_here(deps)  # it always issues a one-use code
        env = deps.env
        if env.sites is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "trusted sites are not available here")
        found = addresses_in(deps.message)
        if len(found) != 1:
            raise PaError(
                ErrorCategory.AMBIGUOUS, "the owner's message must contain exactly one address"
            )
        caller = SitesCaller(deps.ctx, env.control_chat_id, turn_id=deps.state.turn_id)
        proposal = await env.blocking(
            lambda: env.sites.add(caller, found[0]) if env.sites else None
        )
        if proposal is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "trusted sites are not available here")
        # The proposal text holds the one-use code. It goes to the owner as a code line and never
        # to the model, which only learns that the owner was given the next step.
        deps.state.add_effect(proposal.text.partition("\nConfirm within")[0])
        deps.state.private.append(proposal.text)
        deps.state.private_template = SITES_PROPOSAL_TEMPLATE
        return "ok: the owner was shown the address and the code to confirm; nothing is registered"

    return await guarded(ctx, "site_add", {}, body, effect=True)


async def site_read(ctx: RunContext[ToolDeps], name: str) -> str:
    """Read one of the owner's approved sites by its name (AD-42) and list the typed deadlines.
    The model names a site; the host, the steps and every URL come from the approved workflow,
    never from the model. The deadlines are third-party text, so the turn is tainted."""
    deps = ctx.deps

    async def body() -> str:
        watched = deps.env.browser_sites
        if watched is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "watched sites are not available here")
        site = await deps.env.blocking(lambda: watched.by_name(deps.ctx, name))
        if site is None:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "no approved site has that name")
        result, _ = await watched.read(deps.ctx, site.site_id)
        if result.failure is not None:
            state = "signed_out" if result.stop_reason is SiteStop.SIGNED_OUT else "layout_changed"
            return f"site {site.name}: not read ({state}); the owner can open Setup > Sites"
        deps.state.taint("a site's text was read")
        dated = [(item.due.start, item) for item in result.items if item.due.start is not None]
        rows = [
            (
                f"{start.astimezone(_ZONE):%Y-%m-%d %H:%M} {untrusted(item.title, 200)}"
                + ("" if item.course is None else f" ({untrusted(item.course, 100)})"),
                (),
            )
            for start, item in sorted(dated, key=lambda pair: pair[0])
        ]
        head = f"site {site.name}: {len(rows)} deadlines"
        return data_block(deps, "site", clip_shown(deps.state, [(head, ()), *rows]))

    return await guarded(ctx, "site_read", {"name": name}, body)


async def site_gate(ctx: RunContext[ToolDeps], definition: ToolDefinition) -> ToolDefinition | None:
    """`site_read` is offered only when the owner has a watched site, and its description names
    them (names the owner typed in Setup; code-read, at most a few). The core schemas sit at their
    2,000-token ceiling, so it is never one of them."""
    deps = ctx.deps
    watched = deps.env.browser_sites
    if watched is None:
        return None
    names = await deps.env.blocking(lambda: [s.name for s in watched.list(deps.ctx)])
    if not names:
        return None
    slim = await slim_schema(ctx, definition)
    return replace(slim, description=f"Read a watched site: {', '.join(names[:MAX_SITE_NAMES])}.")


MAX_SITE_NAMES = 5


def site_tools() -> list[Tool[ToolDeps]]:
    return [
        Tool(
            site_read,
            takes_ctx=True,
            name="site_read",
            description="Read a watched site.",
            max_retries=1,
            sequential=True,
            prepare=site_gate,
        )
    ]


# --- the closed list --------------------------------------------------------------------------

# One-line descriptions, kept short on purpose: the schemas of all tools count against the chat
# profile (at most 2,000 tokens, measured by tests/unit/test_chat_budgets.py).
_READ = 1
_EDIT = 0
_SPEC: tuple[tuple[str, Callable[..., Awaitable[str]], str, int], ...] = (
    ("calendar_read", calendar_read, "List events from day.", _READ),
    ("calendar_create", calendar_create, "Add timed event (start).", _EDIT),
    ("calendar_move", calendar_move, "Move E# to a new start.", _EDIT),
    ("calendar_delete", calendar_delete, "Delete E#.", _EDIT),
    ("task_create", task_create, "Add untimed to-do (due).", _EDIT),
    ("task_update", task_update, "Act on task T#.", _EDIT),
    ("search", search, "Search messages, memory, tasks.", _READ),
    ("memory", memory, "Correct, forget, pin or unpin note N# or its ID on request.", _EDIT),
    ("source_set", source_set, "Pause or resume a source.", _EDIT),
    ("skill", skill, "View a skill.", _EDIT),
    ("site_add", site_add, "Add message address.", _EDIT),
)
TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _, _ in _SPEC)
# Name to function, for the runner of learned action workflows (AD-35): a step takes the same body.
TOOL_FUNCTIONS: dict[str, Callable[..., Awaitable[str]]] = {
    name: function for name, function, _, _ in _SPEC
}
READ_TOOLS: frozenset[str] = frozenset(name for name, _, _, mode in _SPEC if mode == _READ)


async def slim_schema(ctx: RunContext[ToolDeps], definition: ToolDefinition) -> ToolDefinition:
    """The schema the model receives without what only costs tokens: `additionalProperties` and
    defaults. Validation still uses the full schema; this only changes what is described."""
    schema = {
        k: v for k, v in definition.parameters_json_schema.items() if k != "additionalProperties"
    }
    properties = schema.get("properties")
    if isinstance(properties, dict):
        schema["properties"] = {
            name: {k: v for k, v in spec.items() if k != "default"}
            if isinstance(spec, dict)
            else spec
            for name, spec in properties.items()
        }
    return replace(definition, parameters_json_schema=schema)


async def memory_schema(
    ctx: RunContext[ToolDeps], definition: ToolDefinition
) -> ToolDefinition | None:
    """`memory` changes notes the model can name: from the pack (N#), or by ID. With no note in
    front of the model it has no valid use, so it is not offered: a "remember X" turn then has no
    tool to reach for, and the background pass keeps the owner's words (AD-30 section 13)."""
    if not any(entry.ref.startswith("note:") for entry in ctx.deps.state.aliases.values()):
        return None
    return await slim_schema(ctx, definition)


_PREPARE = {"memory": memory_schema, "skill": skill_schema}


def core_tools(*, edits: bool = True) -> list[Tool[ToolDeps]]:
    """The closed list of core tools. Read tools may be retried once on invalid arguments; effect
    and edit tools never are (`retries=0`). With `edits=False` (promotion, pilot and final
    evaluation modes, AD-30 section 8) only the read tools exist."""
    tools: list[Tool[ToolDeps]] = []
    for name, function, description, mode in _SPEC:
        if mode == _EDIT and not edits:
            continue
        tools.append(
            Tool(
                function,
                takes_ctx=True,
                name=name,
                description=description,
                max_retries=1 if mode == _READ else 0,
                sequential=True,  # one tool at a time: the state is shared
                prepare=_PREPARE.get(name, slim_schema),
            )
        )
    return tools


__all__ = [
    "READ_TOOLS",
    "TOOL_FUNCTIONS",
    "TOOL_NAMES",
    "CalendarPort",
    "ChatEnv",
    "ToolDeps",
    "core_tools",
    "memory_schema",
    "parse_when",
]
