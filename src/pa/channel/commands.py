"""Owner commands (plan sections 6, 9 and 24.2; D3.5).

The router has already established that the text is a strict command from the configured owner
on the control chat. This module executes it:

- `/approve` and `/deny` map to an `ApprovalDecision` and the approval service;
- `/status`, `/tasks` and `/why` read counts, identifiers and times through `pa.channel.status`;
- `/pause` and `/resume` change a connection's state through the connection repository, which
  bumps the generation, cancels queued work and (migration 013) abandons open sync batches;
- `/correct` records the owner's free-text correction through `FeedbackService`;
- `/accept`, `/dismiss` and `/done` decide or finish an obligation through the obligation
  service's compare-and-set (D3.14b, D4.12);
- `/snooze` moves the reminder of one of the owner's active tasks (D11.3b): the words about when
  are read by `pa.obligations.reminders.snooze_target`, never guessed.

The plain-language actions of D4.12 ("accept that task", "pause the calendar") call the same
public methods (`decide`, `set_connection_state`, `correct_text`) with ids that code resolved, so
a sentence and a command share one tested path and one set of refusal rules.

The handler returns reply text; delivering it is the notify path's job. Replies are short and
bounded, and never carry source text, tokens, nonces or the correction text itself. A refusal
raises a typed `PaError`, as approve and deny do.

**What the owner reads of a refusal (D11.3b).** A `PaError` raised here whose sentence the code
itself wrote is marked `owner_visible=True` and shown as written: the stale-revision and
expired-approval texts below. Each is a fixed string constant; the message of any other error, and
anything a library raised, never reaches the chat (`pa.channel.inbound` sends the fixed text of the
error's category instead).
"""

from __future__ import annotations

import hashlib
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pa.actions.approvals import ApprovalService
from pa.channel.conversation_text import (
    NEW_TEXT,
    NO_CHAT_FORGET_TEXT,
    NOTHING_RUNNING_TEXT,
    STOPPING_TEXT,
)
from pa.channel.owner_router import (
    MAX_CORRECTION_CHARS,
    ConversationAction,
    ObligationDecision,
    ObligationDecisionKind,
    OwnerChannelConfig,
)
from pa.channel.owner_text import (
    GLYPHS,
    LONG_HANDLE_CHARS,
    WHY_MARK,
    Mark,
    Marker,
    Styled,
    StyledBuilder,
    due_plain,
    label,
    task_handle,
    task_handles,
    when_plain,
)
from pa.channel.result_lines import one_line
from pa.channel.status import (
    ConnectionStatus,
    age_text,
    fact_slot_revision,
    pending_actions,
    read_status,
    recorded_feedback,
    stored_event_identity,
)
from pa.channel.task_refs import task_ref_start
from pa.cli.voice import source_name
from pa.core.canonical import content_hash, stable_key
from pa.core.clock import OWNER_TIMEZONE
from pa.core.ids import ConnectionId, EntityId, EventId, JobId, OwnerId, new_id
from pa.core.models import (
    ERASED_STEP_LABEL,
    MAX_STEPS_PER_OBLIGATION,
    OWNER_COMMAND_PROVIDER_PREFIX,
    ActionState,
    AnchorProvenance,
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalReceipt,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactReceipt,
    FeedbackCommand,
    FeedbackKind,
    FeedbackReceipt,
    Job,
    JobKind,
    JobState,
    Obligation,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    RevisionAuthority,
    SourceEvent,
    StepState,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    step_progress,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import UPDATE_BACKUP_TEXT, UPDATE_RESTART_TEXT
from pa.db.jobs import JobRepository
from pa.db.obligation_steps import StepRepository
from pa.db.obligations import find_ids_by_prefix
from pa.db.retention import dropped_text_notes
from pa.db.store import Store
from pa.memory.conversation import ConversationLog
from pa.memory.evidence import require_owner_channel
from pa.memory.feedback import FeedbackService
from pa.memory.owner_profile import OwnerProfile
from pa.obligations.reminders import (
    SnoozeProblem,
    add_reminder,
    due_target,
    follow_up_time,
    snooze_reminder,
    snooze_target,
)
from pa.obligations.service import (
    COMPLETABLE_STATES,
    ObligationService,
    clean_owner_title,
    is_open,
)
from pa.obligations.steps import StepService, clean_step_text, plan_entries, step_words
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
    build_trail,
    displayable,
)
from pa.ops.forget_preview import render_outcome, render_preview
from pa.ops.run_status import RuntimeView, read_run_view

_DECIDING = frozenset({OwnerCommandKind.APPROVE, OwnerCommandKind.DENY})

MAX_STATUS_LINES = 12
MAX_RUNTIME_ISSUES = 2  # health lines shown under "Runtime:"; the rest is counted, not listed
MAX_TASKS_SHOWN = 10
MAX_PROPOSED_SHOWN = 5
MAX_TITLE_CHARS = 80
MAX_NEXT_ACTION_CHARS = 120
MAX_EVIDENCE_SHOWN = 5
MAX_ACTIONS_SHOWN = 5
MAX_STEP_SHOWN_CHARS = 120
# The Telegram command-reply cap (`pa.channel.inbound.MAX_REPLY_CHARS`; a test pins the two
# equal). The trail block is filled up to it, so `clip_reply` never cuts a reply mid-trail.
TRAIL_REPLY_BUDGET = 1500

# A correction is free text, and the memory contract keys facts by a name, not by text. The
# `preference.` family is the owner-authority free-text family `FeedbackService` accepts.
CORRECTION_PREDICATE = "preference.owner_correction"
# The correction is an event at one instant, not a standing value: a short window keeps two
# corrections from being read as two conflicting values of one scalar slot.
_CORRECTION_WINDOW = timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class CommandResult:
    executed: bool
    reply: str
    receipt: ApprovalReceipt | None = None
    feedback: FeedbackReceipt | None = None
    # The same reply with its spans (bold headings, dates, IDs and commands as code). `reply`
    # is its plain text; a channel that cannot draw spans (the terminal, minimal mode) uses it.
    styled: Styled | None = None


LISTING_TTL = timedelta(minutes=30)

# --- the sentences the owner reads (D11.3b). Each says what happened and what to do, is fixed
# text, and names nothing the owner or a source wrote. They are the only messages of this module
# that `PaError(..., owner_visible=True)` carries.
NOT_FOUND_TEXT = "⚠️ No task with that ID. Send /tasks to see yours."
STALE_TASK_TEXT = (
    "⚠️ That task changed in the meantime, so nothing was changed. Send /tasks to see it as it is "
    "now, then try again."
)
STALE_CONNECTION_TEXT = (
    "⚠️ That connection changed in the meantime, so nothing was changed. Send /status to see it as "
    "it is now, then try again."
)
STALE_CORRECTION_TEXT = (
    "⚠️ Something changed while your correction was being recorded, so it was not recorded. Send "
    "the correction again."
)
EXPIRED_APPROVE_TEXT = (
    "⚠️ That approval expired, so nothing was sent or changed. Ask John AI to prepare it again and "
    "it will send you a new approval line."
)
EXPIRED_DENY_TEXT = (
    "⚠️ That approval has already expired, so there is nothing left to refuse and nothing will be "
    "sent."
)
STALE_APPROVAL_TEXT = (
    "⚠️ The task this approval was for has changed or is finished, so it no longer applies and "
    "nothing was sent. Ask John AI to prepare it again if you still want it."
)
# The sentences a `PaError(..., owner_visible=True)` may carry. `pa.channel.inbound` shows a flagged
# message only when it is one of these, so the flag alone does not put a string in the chat: a
# future raise site must register its sentence here, next to the others, to be read.
OWNER_SENTENCES = frozenset(
    {
        STALE_TASK_TEXT,
        STALE_CONNECTION_TEXT,
        STALE_CORRECTION_TEXT,
        EXPIRED_APPROVE_TEXT,
        EXPIRED_DENY_TEXT,
        STALE_APPROVAL_TEXT,
        UPDATE_RESTART_TEXT,
        UPDATE_BACKUP_TEXT,
    }
)


def owner_sentence(exc: PaError) -> str | None:
    """The sentence the raising code wrote, when it marked it `owner_visible` and registered it in
    `OWNER_SENTENCES`; None otherwise. The one rule for every surface (Telegram and the terminal):
    the flag alone shows nothing, and the message is never `str(exc)`."""
    if exc.owner_visible and exc.failure.message in OWNER_SENTENCES:
        return exc.failure.message
    return None


_SNOOZE_EXAMPLE = (
    "For example: /snooze <id> tomorrow 9am, /snooze <id> in 2 hours or /snooze <id> friday."
)
SNOOZE_PROBLEM_TEXT: dict[SnoozeProblem, str] = {
    SnoozeProblem.UNREADABLE: (
        f"I could not read a time from that, so nothing was changed. {_SNOOZE_EXAMPLE}"
    ),
    SnoozeProblem.AMBIGUOUS: (
        "That can be read more than one way, so nothing was changed. Give the day and the time, "
        "for example /snooze <id> 2026-11-03 14:00 or /snooze <id> friday 9am."
    ),
    SnoozeProblem.REPEATED_HOUR: (
        "That clock time happens twice on the day the clocks go back, so I did not guess and "
        "nothing was changed. Send it again with CEST for the first one or CET for the second, "
        "for example /snooze <id> 25 Oct 02:30 CEST."
    ),
    SnoozeProblem.SKIPPED_HOUR: (
        "That clock time does not exist on the day the clocks go forward, so nothing was "
        "changed. Pick another time."
    ),
    SnoozeProblem.NEEDS_TIME: (
        "Give a time of day as well, because that day is not specific enough or its morning has "
        "passed. Nothing was changed. For example /snooze <id> tomorrow 9am."
    ),
    SnoozeProblem.HOURS_OR_CLOCK: (
        "Do you mean a clock time or a wait in hours? Nothing was changed. Write 14:00 for the "
        "clock or in 14 hours for the wait."
    ),
    SnoozeProblem.PAST: "That time has already passed, so nothing was changed.",
    SnoozeProblem.TOO_FAR: (
        "That is too far away (a reminder can be moved up to a year ahead), so nothing was changed."
    ),
}


def snooze_problem_text(problem: SnoozeProblem, hours: int | None, command: str = "snooze") -> str:
    """The fixed sentence for a time that cannot be used. The one question that repeats a number
    ("14h": clock or wait?) builds it from the integer the reader parsed, never from the text.
    `command` is the owner's own command word (`snooze`, `due`, `remind`, `wait`): the same
    sentences, with the examples naming the command that was sent."""
    if problem is SnoozeProblem.HOURS_OR_CLOCK and hours is not None:
        text = (
            f"Do you mean {hours:02d}:00 or in {hours} hours? Nothing was changed. Send "
            f"/snooze <id> {hours:02d}:00 for the clock time, or /snooze <id> in {hours} hours "
            "for the wait."
        )
    else:
        text = SNOOZE_PROBLEM_TEXT[problem]
    return text if command == "snooze" else text.replace("/snooze", f"/{command}")


@dataclass(frozen=True, slots=True)
class TaskListing:
    """The two lists `/tasks` last showed the owner, as obligation IDs in the order shown."""

    at: datetime
    open_ids: tuple[str, ...]
    proposed_ids: tuple[str, ...]


class ListingMemory:
    """Remembers, in this process, the last `/tasks` listing per owner so that "the second one"
    in a plain-language message means the second line the owner was looking at (D4.12).

    It is deliberately not stored: a restart forgets it, and an ordinal without a listing is then
    answered with a question, never a guess. IDs only, never titles. The poller thread writes it
    (`/tasks`) and the supervisor's thread reads it, so it is guarded by a lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[OwnerId, TaskListing] = {}

    def remember(self, owner_id: OwnerId, listing: TaskListing) -> None:
        with self._lock:
            self._last[owner_id] = listing

    def recall(self, owner_id: OwnerId, now: datetime) -> TaskListing | None:
        """The owner's last listing while it is recent enough to still mean what they saw."""
        with self._lock:
            listing = self._last.get(owner_id)
        if listing is None or now - listing.at > LISTING_TTL or listing.at > now + LISTING_TTL:
            return None
        return listing

    def clear(self) -> None:
        with self._lock:
            self._last.clear()


# The one the handler and the plain-language actions share unless a test passes its own.
TASK_LISTINGS = ListingMemory()


@dataclass(frozen=True, slots=True)
class OwnerCommandServices:
    """What the read and state commands need beyond the approval service.

    `owner_entity` is the owner's own entity: the subject a correction is recorded about. The
    control chat and connection come from trusted runtime configuration, never from the command.
    """

    store: Store
    feedback: FeedbackService
    channel: OwnerChannelConfig
    owner_entity: EntityId


def clean_line(text: str, limit: int) -> str:
    """One line of printable text: line breaks and other control characters become spaces or
    vanish (bidi overrides and zero-width characters hide text), then clip to `limit`."""
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    cleaned = " ".join("".join(kept).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def local_time(value: datetime) -> str:
    """Brussels wall time, `2026-10-30 15:00`. The zone is the owner's, so it is not written; the
    abbreviation appears only in the hour 25 October 2026 repeats."""
    return when_plain(value)


def _day_start(value: date, zone: str | None) -> datetime:
    return datetime.combine(value, time.min, tzinfo=ZoneInfo(zone or OWNER_TIMEZONE)).astimezone(
        UTC
    )


def _due_instant(window: TimeWindow) -> datetime | None:
    if window.start is not None:
        return window.start
    if window.start_day is not None:
        return _day_start(window.start_day, window.zone)
    if window.end is not None:
        return window.end
    if window.end_day is not None:
        return _day_start(window.end_day, window.zone)
    return None


def due_text(window: TimeWindow) -> str:
    """The due date as known, never invented: a date-only due stays date-only."""
    return due_plain(window)


@dataclass(frozen=True, slots=True)
class ConversationReply:
    """What `/new` and `/forget chat [confirm]` answer, typed (H5a F3): a confirm that fails
    half-way is a refusal that still carries its counts, so a transport sends `text` with
    `refused` and never replaces it with the category's fixed sentence. `nothing_to_do` marks a
    forget whose preview found nothing to erase (the terminal then asks no question)."""

    text: str
    refused: bool = False
    category: ErrorCategory | None = None
    nothing_to_do: bool = False


class ConversationCommands:
    """`/new` and `/forget chat [confirm]` (D4.11). They change the conversation memory only and
    reply with code-written text; nothing the owner typed is echoed.

    `/forget chat` changes nothing: it answers the counts the erasure would reach and what it
    cannot. `/forget chat confirm` previews again, erases through `OwnerProfile.forget_chat` (every
    stored chat message through the ordinary erasure path, which removes the turns, the facts and
    the profile page that rested on them), reads back, and answers what was erased and what is
    left. Questions still waiting for an answer go with their turns, so none is answered from
    erased text."""

    def __init__(
        self,
        log: ConversationLog,
        profile: OwnerProfile,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        self._log = log
        self._profile = profile
        # Asks the supervisor to end its running turn; None where no supervisor runs (the
        # terminal's own process: its turn is that process, and Ctrl+C stops it).
        self.stop = stop

    def handle(self, ctx: TrustedContext, action: ConversationAction) -> ConversationReply:
        require_owner_channel(ctx)
        match action:
            case ConversationAction.NEW:
                self._log.start_session(ctx)
                return ConversationReply(NEW_TEXT)
            case ConversationAction.FORGET_ASK:
                preview = self._profile.preview_forget_chat(ctx)
                if preview.empty:
                    return ConversationReply(NO_CHAT_FORGET_TEXT, nothing_to_do=True)
                return ConversationReply(render_preview(preview))
            case ConversationAction.STOP:
                stopping = self.stop is not None and self.stop()
                return ConversationReply(STOPPING_TEXT if stopping else NOTHING_RUNNING_TEXT)
            case ConversationAction.FORGET_CONFIRM:
                outcome = self._profile.forget_chat_checked(ctx)
                return ConversationReply(
                    render_outcome(outcome),
                    refused=outcome.failure is not None,
                    category=outcome.failure,
                )


class OwnerCommandHandler:
    def __init__(
        self,
        approvals: ApprovalService,
        services: OwnerCommandServices | None = None,
        listing: ListingMemory | None = None,
    ) -> None:
        self._approvals = approvals
        self._services = services
        self._listing = TASK_LISTINGS if listing is None else listing

    def handle(
        self, ctx: TrustedContext, command: OwnerCommand | ObligationDecision, now: datetime
    ) -> CommandResult:
        """Run one command; a refusal raises a typed `PaError`."""
        if isinstance(command, ObligationDecision):
            return self._decide(ctx, command, now)
        if command.kind in _DECIDING:
            try:
                receipt = self._approvals.record(ctx, ApprovalDecision.from_command(command), now)
            except PaError as exc:
                refusal = _approval_refusal(exc, command.kind)
                if refusal is exc:
                    raise
                raise refusal from exc
            if receipt.decision is ApprovalDecisionKind.APPROVE:
                styled = _short_reply(
                    Marker.DONE,
                    f"{label('approved')} \u2014 {label('ready_to_send')}",
                    receipt.action_id,
                )
            else:
                styled = _short_reply(
                    "\u2716\ufe0f",
                    f"{label('denied')} \u2014 {label('will_not_proposed')}",
                    receipt.action_id,
                )
            return CommandResult(executed=True, reply=styled.text, receipt=receipt, styled=styled)
        # The router bound the command to the configured owner; confirm it is also this
        # context's owner, on an owner channel, before anything is read or changed.
        require_owner_channel(ctx)
        if command.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the command is for another owner")
        services = self._services
        if services is None:
            return CommandResult(executed=False, reply="Command recognised; not available yet.")
        match command.kind:
            case OwnerCommandKind.STATUS:
                return _styled_result(self._status(ctx, services, now))
            case OwnerCommandKind.TASKS:
                return _styled_result(self._tasks(ctx, services, now))
            case OwnerCommandKind.WHY:
                return self._why(ctx, services, command, now)
            case OwnerCommandKind.PAUSE:
                return self._set_state(ctx, services, command.argument, ConnectionState.PAUSED, now)
            case OwnerCommandKind.RESUME:
                return self._set_state(ctx, services, command.argument, ConnectionState.ACTIVE, now)
            case OwnerCommandKind.CORRECT:
                return self._correct(
                    ctx, services, command.argument, command.provider_message_id,
                    command.received_at,
                )  # fmt: skip
        raise PaError(ErrorCategory.INVALID_INPUT, "unsupported command")

    # --- what plain-language actions call (D4.12) --------------------------------------------
    # Each takes ids and text that code resolved from the owner's own message and runs the same
    # path as the command, so the refusal rules cannot differ between a sentence and a command.

    def decide(
        self, ctx: TrustedContext, decision: ObligationDecision, now: datetime
    ) -> CommandResult:
        """`/accept`, `/dismiss` or `/done` of one obligation."""
        return self._decide(ctx, decision, now)

    def set_connection_state(
        self,
        ctx: TrustedContext,
        connection_id: str,
        target: ConnectionState,
        now: datetime,
    ) -> CommandResult:
        """`/pause` or `/resume` of one connection (`target` is `paused` or `active`)."""
        require_owner_channel(ctx)
        services = self._services
        if services is None:
            return CommandResult(executed=False, reply="Command recognised; not available yet.")
        return self._set_state(ctx, services, connection_id, target, now)

    def correct_text(
        self, ctx: TrustedContext, text: str, provider_message_id: str, received_at: datetime
    ) -> CommandResult:
        """`/correct <text>` for a correction the owner made in plain words."""
        require_owner_channel(ctx)
        services = self._services
        if services is None:
            return CommandResult(executed=False, reply="Command recognised; not available yet.")
        return self._correct(ctx, services, text, provider_message_id, received_at)

    # --- reads -------------------------------------------------------------------------------

    @staticmethod
    def _status(ctx: TrustedContext, services: OwnerCommandServices, now: datetime) -> Styled:
        """How things are, in the owner's words: whether John AI runs, each source with its last
        read, the open tasks and the approvals. Generations, job counts, connection IDs and the
        mode are internal and stay out (they are in the logs and in `john status`)."""
        snapshot = read_status(services.store, ctx, now)
        view = read_run_view(services.store.db.path)
        running = view.running
        builder = StyledBuilder().add(label("status"), Mark.STRONG).add(" \u00b7 ")
        builder.add(label("running") if running else label("not_running"))
        for line in _runtime_lines(view)[1:]:
            builder.add(f"\n{GLYPHS[Marker.UNKNOWN][0]} {line.removeprefix('! ')}")
        active = sum(1 for c in snapshot.connections if c.state is ConnectionState.ACTIVE)
        builder.add("\n\n").add(label("sources"), Mark.STRONG)
        builder.add(f" \u00b7 {active} {label('sources_active')}")
        # The reply stays within `MAX_STATUS_LINES`: the fixed lines and the failing components
        # come first, the sources take the rest, and what does not fit is counted.
        failing = len(_runtime_lines(view)) - 1 if running else 0
        room = MAX_STATUS_LINES - 7 - failing
        # A source with a problem takes a second line ("Problems: ..."), so those come first:
        # when the list is cut, only healthy sources are counted away, never a gap.
        entries = [
            (connection, _problem_text(connection, now))
            for connection in sorted(snapshot.connections, key=lambda c: not _problem_text(c, now))
        ]
        shown: list[tuple[ConnectionStatus, str]] = []
        used = 0
        for entry in entries:
            cost = 2 if entry[1] else 1
            reserve = 1 if len(shown) + 1 < len(entries) else 0
            if used + cost + reserve > room:
                break
            shown.append(entry)
            used += cost
        for connection, problems in shown:
            builder.add(f"\n{_source_line(services, ctx, connection, now)}")
            if problems:
                builder.add(f"\n   {label('problems')}: {problems}")
        if len(entries) > len(shown):
            builder.add(f"\n+{len(entries) - len(shown)} {label('more')}")
        listed = ObligationService(services.store).list_obligations(ctx)
        waiting_you = sum(
            1 for o in listed if o.state in {ObligationState.WAITING_USER, ObligationState.PROPOSED}
        )
        waiting_others = sum(1 for o in listed if o.state is ObligationState.WAITING_EXTERNAL)
        builder.add("\n\n").add(label("tasks"), Mark.STRONG)
        builder.add(
            f" \u00b7 {snapshot.open_obligations} {label('open')}"
            f" \u00b7 {waiting_you} {label('waiting_you')}"
        )
        if waiting_others:
            builder.add(f" \u00b7 {waiting_others} {label('waiting_others')}")
        builder.add("\n").add(label("approvals"), Mark.STRONG)
        builder.add(f" \u00b7 {snapshot.awaiting_approval} {label('waiting')}")
        if snapshot.expired_approvals:
            builder.add(f" \u00b7 {snapshot.expired_approvals} {label('expired')}")
        if snapshot.unknown_actions:
            builder.add(f"\n{GLYPHS[Marker.UNKNOWN][0]} {snapshot.unknown_actions} ")
            builder.add("may have been sent, being checked; not retried")
        if snapshot.unknown_by_hand:
            builder.add(f"\n{GLYPHS[Marker.UNKNOWN][0]} {snapshot.unknown_by_hand} ")
            builder.add("may have been sent, check by hand; not retried")
        return builder.build()

    def _tasks(self, ctx: TrustedContext, services: OwnerCommandServices, now: datetime) -> Styled:
        everything = [
            obligation
            for obligation in ObligationService(services.store).list_obligations(ctx)
            if is_open(obligation.state)
        ]
        # An invited obligation is not a task of the owner's yet: it is listed apart, with the
        # commands that decide it, and never counted among the open tasks.
        proposed = [o for o in everything if o.state is ObligationState.PROPOSED]
        open_ones = [o for o in everything if o.state is not ObligationState.PROPOSED]
        if not open_ones and not proposed:
            self._listing.remember(ctx.owner_id, TaskListing(now, (), ()))
            return Styled(label("no_open_tasks"))
        latest = datetime.max.replace(tzinfo=UTC)
        open_ones.sort(key=lambda o: (_due_instant(o.due) or latest, o.obligation_id))
        proposed.sort(key=lambda o: (_due_instant(o.due) or latest, o.obligation_id))
        shown_open = open_ones[:MAX_TASKS_SHOWN]
        shown_proposed = proposed[:MAX_PROPOSED_SHOWN]
        # What is shown is what "the second one" will mean: the listing is remembered as shown.
        self._listing.remember(
            ctx.owner_id,
            TaskListing(
                now,
                tuple(o.obligation_id for o in shown_open),
                tuple(o.obligation_id for o in shown_proposed),
            ),
        )
        builder = StyledBuilder()
        number = 0
        handles = task_handles(o.obligation_id for o in (*shown_open, *shown_proposed))
        progress = {
            oid: step_progress(found)
            for oid, found in StepRepository(services.store.db)
            .steps_by_obligation(ctx, [o.obligation_id for o in (*shown_open, *shown_proposed)])
            .items()
        }
        groups = (
            (label("open_tasks"), open_ones, shown_open),
            (label("proposed"), proposed, shown_proposed),
        )
        for heading, everyone, shown in groups:
            if not everyone:
                continue
            if builder.length:
                builder.add("\n\n")
            builder.add(heading, Mark.STRONG).add(f" \u00b7 {len(everyone)}")
            for obligation in shown:
                number += 1
                _task_entry(
                    builder,
                    number,
                    obligation,
                    handles[obligation.obligation_id],
                    progress.get(obligation.obligation_id, (0, 0)),
                )
            if len(everyone) > len(shown):
                builder.add(f"\n+{len(everyone) - len(shown)} {label('more')}")
        # The footer shows each command with a real handle from the list, so the owner can see
        # the shape and copy it: `/done` for the first open task, `/accept` and `/dismiss` for
        # the first invited one. Commands are code, so the line is the same in every language.
        footer: list[str] = []
        if shown_open:
            footer.append(f"/done {handles[shown_open[0].obligation_id]}")
        if shown_proposed:
            handle = handles[shown_proposed[0].obligation_id]
            footer.extend((f"/accept {handle}", f"/dismiss {handle}"))
        builder.add("\n\n")
        for index, command in enumerate(footer):
            builder.add("  " if index else "").add(command, Mark.CODE)
        return builder.build()

    # --- the owner's decision on an invited obligation ---------------------------------------

    def _decide(
        self, ctx: TrustedContext, decision: ObligationDecision, now: datetime
    ) -> CommandResult:
        """`/accept`, `/dismiss` and `/done`. The router bound the decision to the configured
        owner; this confirms it is also this context's owner, on an owner channel, before anything
        changes. The replies name the ID the owner typed and never the obligation's text."""
        require_owner_channel(ctx)
        if decision.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the command is for another owner")
        services = self._services
        if services is None:
            return CommandResult(executed=False, reply="Command recognised; not available yet.")
        service = ObligationService(services.store)
        obligation = _find_task(services.store, service, ctx, decision.obligation_id)
        if isinstance(obligation, CommandResult):
            return obligation  # two tasks start the same: the reply lists their longer handles
        if obligation is None:
            # The same reply for an unknown ID and another owner's: it does not echo the ID.
            return CommandResult(executed=False, reply=NOT_FOUND_TEXT)
        if decision.kind is ObligationDecisionKind.COMPLETE:
            return self._complete(ctx, service, obligation, decision, now)
        if decision.kind is ObligationDecisionKind.SNOOZE:
            return self._snooze(ctx, services, obligation, decision, now)
        edit = self._task_edit(ctx, services, service, obligation, decision, now)
        if edit is not None:
            return edit
        if (
            decision.kind is ObligationDecisionKind.DISMISS
            and obligation.state is not ObligationState.PROPOSED
            and is_open(obligation.state)
        ):
            # An open task the owner no longer wants, whether they asked for it ("remind me
            # to ...") or it was read from a message: it is taken back and stays closed.
            return self._take_back(ctx, service, obligation, now)
        if obligation.state is not ObligationState.PROPOSED:
            return _warning(
                f"{label('not_waiting')} \u2014 {label('it_is')} {_state_word(obligation.state)}.",
                task_handle(obligation.obligation_id),
            )
        accept = decision.kind is ObligationDecisionKind.ACCEPT
        try:
            # The revision the owner's decision is based on: a change between this read and the
            # write (a link, a retraction, a second decision) is `stale_revision`.
            decided = service.decide_proposed(
                ctx,
                obligation.obligation_id,
                accept=accept,
                expected_revision=obligation.revision,
                now=now,
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True
            ) from exc
        if accept:
            styled = _short_reply(
                "\U0001f44d",
                f"{label('accepted')} \u2014 {label('now_open_task')}",
                task_handle(decided.obligation_id),
            )
        else:
            styled = _short_reply(
                "\U0001f5d1\ufe0f",
                f"{label('dismissed')} \u2014 {label('not_tracked')}",
                task_handle(decided.obligation_id),
            )
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    @staticmethod
    def _complete(
        ctx: TrustedContext,
        service: ObligationService,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/done <id>`: the owner finishes a task of their own. Same refusals as `/accept`: an
        unknown or foreign ID is "not found", a task in the wrong state changes nothing and says
        what it is, and a revision that moved since the read is `stale_revision`. Erased
        support does not refuse it (unlike accepting): finishing only removes work."""
        oid = obligation.obligation_id
        if obligation.state is ObligationState.PROPOSED:
            return _only_proposed(oid)
        if obligation.state not in COMPLETABLE_STATES:
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('not_active_task')}.",
                task_handle(oid),
            )
        digest = hashlib.sha256(decision.provider_message_id.encode("utf-8")).hexdigest()[:32]
        try:
            done = service.complete_by_owner(
                ctx,
                oid,
                expected_revision=obligation.revision,
                receipt_key=digest,
                now=now,
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True
            ) from exc
        styled = _short_reply(Marker.DONE, label("done"), task_handle(done.obligation_id))
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    @staticmethod
    def _snooze(
        ctx: TrustedContext,
        services: OwnerCommandServices,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/snooze <id> <when>`: the reminder of one of the owner's active tasks moves to the
        time the words name, read against the message's own time. Same refusals as `/done`: an
        unknown or foreign ID is "not found", a task in the wrong state changes nothing and says
        what it is, and a revision that moved since the read is `stale_revision`. A time that
        cannot be read exactly (the repeated hour, a day with no time, a past moment) is asked
        about in fixed words and changes nothing. No external effect and no model."""
        oid = obligation.obligation_id
        if obligation.state is ObligationState.PROPOSED:
            return _only_proposed(oid)
        if obligation.state is not ObligationState.ACTIVE:
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, "
                f"{label('no_reminder_to_move')}.",
                task_handle(oid),
            )
        if decision.when is None or decision.sent_at is None:  # the decision's own invariant
            raise PaError(ErrorCategory.INVALID_INPUT, "a snooze names when")
        outcome = snooze_target(decision.when, sent_at=decision.sent_at, now=now)
        if outcome.run_at is None:
            problem = outcome.problem or SnoozeProblem.UNREADABLE
            return CommandResult(executed=False, reply=snooze_problem_text(problem, outcome.hours))
        receipt_key = hashlib.sha256(decision.provider_message_id.encode("utf-8")).hexdigest()[:32]
        try:
            moved = snooze_reminder(
                services.store,
                ctx,
                oid,
                expected_revision=obligation.revision,
                run_at=outcome.run_at,
                receipt_key=receipt_key,
                now=now,
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True
            ) from exc
        builder = StyledBuilder().add(f"{GLYPHS[Marker.REMINDER][0]} {label('snoozed_until')} ")
        builder.moment(moved.run_at).add("\n").add(task_handle(oid), Mark.CODE)
        styled = builder.build()
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    # --- the owner's edits of a task and its steps (AD-37 section 2) -------------------------

    def _task_edit(
        self,
        ctx: TrustedContext,
        services: OwnerCommandServices,
        service: ObligationService,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult | None:
        """`/due`, `/rename`, `/remind`, `/wait`, `/resume`, `/step` and `/plan`; None for the
        kinds that are not these. The same refusals as `/done` and `/snooze`: an unknown or foreign
        ID is "not found" (before this), a task in a state the edit does not fit changes nothing
        and says what it is, a revision that moved since the read is `stale_revision`, and a time
        or text that cannot be used is asked about in fixed words. No model, no external effect."""
        kind = decision.kind
        handle = task_handle(obligation.obligation_id)
        try:
            match kind:
                case ObligationDecisionKind.DUE:
                    return self._due(ctx, service, obligation, decision, now)
                case ObligationDecisionKind.RENAME:
                    return self._rename(ctx, service, obligation, decision, now)
                case ObligationDecisionKind.REMIND:
                    return self._remind(ctx, services, obligation, decision, now)
                case ObligationDecisionKind.WAIT:
                    return self._wait(ctx, service, obligation, decision, now)
                case ObligationDecisionKind.RESUME:
                    return self._resume(ctx, service, obligation, now)
                case ObligationDecisionKind.STEP:
                    return self._step(ctx, services, obligation, decision, now)
                case ObligationDecisionKind.PLAN:
                    return self._plan(ctx, services, obligation, now)
        except PaError as exc:
            if exc.category is ErrorCategory.STALE_REVISION:
                raise PaError(
                    ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True
                ) from exc
            if exc.category is ErrorCategory.RATE_LIMITED and kind is ObligationDecisionKind.REMIND:
                return _warning(label("remind_full"), handle)
            raise
        return None

    @staticmethod
    def _finished_or_proposed(obligation: Obligation, why: str) -> CommandResult | None:
        """The refusal for a task an edit does not fit: a proposed one is accepted first, a
        finished one is over. `why` is the label of the reason (`cannot_change`, `cannot_wait`)."""
        oid = obligation.obligation_id
        if obligation.state is ObligationState.PROPOSED:
            return _only_proposed(oid)
        if not is_open(obligation.state):
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label(why)}.",
                task_handle(oid),
            )
        return None

    def _due(
        self,
        ctx: TrustedContext,
        service: ObligationService,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/due <id> <when>`: the owner's words become the task's due, read against the message's
        own time by the D4.10 resolver, never guessed. Any open state (a proposed task's date can
        be fixed before it is accepted). The revision moves on purpose: a new due is material."""
        if not is_open(obligation.state):
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('cannot_change')}.",
                task_handle(obligation.obligation_id),
            )
        if decision.when is None or decision.sent_at is None:  # the decision's own invariant
            raise PaError(ErrorCategory.INVALID_INPUT, "a due names when")
        outcome = due_target(decision.when, sent_at=decision.sent_at, now=now)
        if outcome.window is None:
            problem = outcome.problem or SnoozeProblem.UNREADABLE
            return CommandResult(executed=False, reply=snooze_problem_text(problem, None, "due"))
        edited = service.reschedule(
            ctx,
            obligation.obligation_id,
            due=outcome.window,
            expected_revision=obligation.revision,
            now=now,
        )
        handle = task_handle(edited.obligation_id)
        if edited.revision == obligation.revision:
            return _warning(label("due_unchanged"), handle)
        builder = StyledBuilder().add(f"{GLYPHS[Marker.DONE][0]} {label('due_set')} ")
        builder.due(edited.due).add("\n").add(handle, Mark.CODE)
        styled = builder.build()
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    def _rename(
        self,
        ctx: TrustedContext,
        service: ObligationService,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/rename <id> <text>`: the owner's own title. The reply names the ID, never the title."""
        handle = task_handle(obligation.obligation_id)
        if not is_open(obligation.state):
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('cannot_change')}.",
                handle,
            )
        try:
            title = clean_owner_title(decision.text or "")
        except PaError:
            return _warning(label("title_refused"), handle)
        edited = service.rename(
            ctx,
            obligation.obligation_id,
            title=title,
            expected_revision=obligation.revision,
            now=now,
        )
        if edited.revision == obligation.revision:
            return _warning(label("title_unchanged"), handle)
        styled = _short_reply(Marker.DONE, label("renamed"), handle)
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    def _remind(
        self,
        ctx: TrustedContext,
        services: OwnerCommandServices,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/remind <id> <when>`: one more reminder at that time (an instant, or a day at 08:00),
        by the `/snooze` reading rules. It cancels nothing and the task does not change."""
        oid = obligation.obligation_id
        if obligation.state is ObligationState.PROPOSED:
            return _only_proposed(oid)
        if obligation.state not in {ObligationState.ACTIVE, ObligationState.WAITING_EXTERNAL}:
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('cannot_remind')}.",
                task_handle(oid),
            )
        if decision.when is None or decision.sent_at is None:  # the decision's own invariant
            raise PaError(ErrorCategory.INVALID_INPUT, "a reminder names when")
        outcome = snooze_target(decision.when, sent_at=decision.sent_at, now=now)
        if outcome.run_at is None:
            problem = outcome.problem or SnoozeProblem.UNREADABLE
            return CommandResult(
                executed=False, reply=snooze_problem_text(problem, outcome.hours, "remind")
            )
        digest = hashlib.sha256(decision.provider_message_id.encode("utf-8")).hexdigest()[:32]
        added = add_reminder(
            services.store,
            ctx,
            oid,
            expected_revision=obligation.revision,
            run_at=outcome.run_at,
            receipt_key=digest,
            now=now,
        )
        key = "reminder_set" if added.applied else "reminder_replayed"
        builder = StyledBuilder().add(f"{GLYPHS[Marker.REMINDER][0]} {label(key)} ")
        builder.moment(added.run_at).add("\n").add(task_handle(oid), Mark.CODE)
        styled = builder.build()
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    def _wait(
        self,
        ctx: TrustedContext,
        service: ObligationService,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/wait <id> [until <when>]`: the task waits for someone else. The follow-up is at the
        time given (read by the `/snooze` rules), else three days later at 08:00."""
        oid = obligation.obligation_id
        handle = task_handle(oid)
        if obligation.state is ObligationState.WAITING_EXTERNAL:
            return _warning(label("already_waiting"), handle)
        refused = self._finished_or_proposed(obligation, "cannot_wait")
        if refused is not None:
            return refused
        if obligation.state not in {ObligationState.ACTIVE, ObligationState.WAITING_USER}:
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('cannot_wait')}.", handle
            )
        asked = None
        if decision.when is not None:
            if decision.sent_at is None:  # the decision's own invariant
                raise PaError(ErrorCategory.INVALID_INPUT, "a follow-up names when")
            outcome = snooze_target(decision.when, sent_at=decision.sent_at, now=now)
            if outcome.run_at is None:
                problem = outcome.problem or SnoozeProblem.UNREADABLE
                return CommandResult(
                    executed=False, reply=snooze_problem_text(problem, outcome.hours, "wait")
                )
            asked = outcome.run_at
        waiting = service.wait_external(
            ctx, oid, follow_up_at=asked, expected_revision=obligation.revision, now=now
        )
        builder = StyledBuilder().add(f"{GLYPHS[Marker.PROGRESS][0]} {label('now_waiting')} ")
        builder.moment(follow_up_time(now, waiting.due, asked)).add("\n")
        builder.add(handle, Mark.CODE)
        styled = builder.build()
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    def _resume(
        self,
        ctx: TrustedContext,
        service: ObligationService,
        obligation: Obligation,
        now: datetime,
    ) -> CommandResult:
        """`/resume #h`: a task that waits for someone else is back on the owner's list."""
        oid = obligation.obligation_id
        if obligation.state is ObligationState.PROPOSED:
            return _only_proposed(oid)
        if obligation.state is not ObligationState.WAITING_EXTERNAL:
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, "
                f"{label('not_waiting_external')}.",
                task_handle(oid),
            )
        resumed = service.resume(ctx, oid, expected_revision=obligation.revision, now=now)
        styled = _short_reply(Marker.DONE, label("back_active"), task_handle(resumed.obligation_id))
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    def _step(
        self,
        ctx: TrustedContext,
        services: OwnerCommandServices,
        obligation: Obligation,
        decision: ObligationDecision,
        now: datetime,
    ) -> CommandResult:
        """`/step <id> <n> done|skip` and `/step <id> add <text>`. A step change never moves the
        task's revision, so nothing else about the task changes. A repeat is a no-op reply."""
        oid = obligation.obligation_id
        handle = task_handle(oid)
        if not is_open(obligation.state):
            return _warning(
                f"{label('it_is')} {_state_word(obligation.state)}, {label('cannot_change')}.",
                handle,
            )
        steps = StepService(services.store)
        if decision.step is None:
            return self._add_step(ctx, steps, obligation, decision.text or "", now)
        target = decision.step_state or StepState.DONE
        found = next((s for s in steps.steps(ctx, oid) if s.ordinal == decision.step), None)
        if found is None:
            return _warning(label("step_unknown"), handle)
        change = steps.mark(ctx, oid, decision.step, target, now=now)
        if not change.changed:
            key = "step_already_done" if target is StepState.DONE else "step_already_skipped"
            return _warning(label(key), handle)
        done, counted = step_progress(steps.steps(ctx, oid))
        word = "step_marked_done" if target is StepState.DONE else "step_marked_skipped"
        line = f"{label(word)} ({decision.step})" + (f" \u00b7 {done}/{counted}" if counted else "")
        styled = _short_reply(Marker.DONE, line, handle)
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    @staticmethod
    def _add_step(
        ctx: TrustedContext,
        steps: StepService,
        obligation: Obligation,
        text: str,
        now: datetime,
    ) -> CommandResult:
        oid = obligation.obligation_id
        handle = task_handle(oid)
        try:
            clean_step_text(text)
        except PaError:
            return _warning(label("step_text_refused"), handle)
        if len(steps.steps(ctx, oid)) >= MAX_STEPS_PER_OBLIGATION:
            return _warning(label("steps_full"), handle)
        added = steps.add(ctx, oid, text, now=now)
        styled = _short_reply(Marker.DONE, f"{label('step_added')} ({added.ordinal})", handle)
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    @staticmethod
    def _plan(
        ctx: TrustedContext,
        services: OwnerCommandServices,
        obligation: Obligation,
        now: datetime,
    ) -> CommandResult:
        """`/plan <id>`: the task's steps, each with its number, words, state and, when the task's
        due is certain and the step has an offset, the day it is due by; then the progress. A read
        of stored rows and code labels: no model. It names no title. A typed step is code text; the
        owner's own step text sits on a line of its own that starts with the marker the minimal
        mode drops, as it drops the next-step line of `/why`."""
        steps = StepService(services.store).steps(ctx, obligation.obligation_id)
        handle = task_handle(obligation.obligation_id)
        done, counted = step_progress(steps)
        builder = StyledBuilder().add(f"{WHY_MARK} ").add(label("plan"), Mark.STRONG)
        if counted:
            builder.add(f" \u00b7 {done}/{counted}")
        if not steps:
            builder.add(f"\n{label('no_steps')}\n")
            builder.add(f"/step {handle} add <text>", Mark.CODE)
            return _styled_result(builder.build())
        for entry in plan_entries(steps, obligation.due):
            state = label(f"s_step_{entry.state.value}")
            builder.add(f"\n{entry.ordinal}. {entry.words} \u2014 {state}")
            if entry.by is not None:
                builder.add(f" \u00b7 {label('plan_by')} ").date(entry.by)
            if entry.custom is not None:
                text = clean_line(entry.custom or ERASED_STEP_LABEL, MAX_STEP_SHOWN_CHARS)
                builder.add(f"\n{NEXT_STEP_MARK} {text}")
        builder.add("\n\n").add(handle, Mark.CODE)
        return _styled_result(builder.build())

    @staticmethod
    def _take_back(
        ctx: TrustedContext, service: ObligationService, obligation: Obligation, now: datetime
    ) -> CommandResult:
        try:
            gone = service.dismiss_open_task(
                ctx, obligation.obligation_id, expected_revision=obligation.revision, now=now
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True
            ) from exc
        styled = _short_reply(
            "\U0001f5d1\ufe0f",
            f"{label('dismissed')} \u2014 {label('not_tracked')}",
            task_handle(gone.obligation_id),
        )
        return CommandResult(executed=True, reply=styled.text, styled=styled)

    @staticmethod
    def _why(
        ctx: TrustedContext, services: OwnerCommandServices, command: OwnerCommand, now: datetime
    ) -> CommandResult:
        argument = command.argument
        obligation = (
            None
            if not argument
            else _find_task(services.store, ObligationService(services.store), ctx, argument)
        )
        if isinstance(obligation, CommandResult):
            return obligation
        if obligation is None:
            # The same reply for an unknown ID and another owner's: it does not echo the ID.
            return CommandResult(True, NOT_FOUND_TEXT)
        seen: dict[str, datetime] = {}
        for ref in obligation.evidence:
            seen.setdefault(ref.source_event_id, ref.observed_at)
        dropped = dropped_text_notes(services.store, ctx, [EventId(e) for e in seen])
        builder = StyledBuilder().add(f"{WHY_MARK} ").add(label("why_this_task"), Mark.STRONG)
        builder.add(f"\n{label('state')} \u00b7 {_state_word(obligation.state)}")
        done, counted = step_progress(
            StepRepository(services.store.db).list_steps(ctx, obligation.obligation_id)
        )
        if counted:
            builder.add(f"\n{label('steps')} \u00b7 {done}/{counted}")
        count = len(seen)
        noun = label("message" if count == 1 else "messages")
        builder.add(f"\n{label('seen_in')} {count} {noun}")
        for event, at in list(seen.items())[:MAX_EVIDENCE_SHOWN]:
            builder.add("\n\u2022 ")
            if displayable(at):
                builder.moment(at)
            else:
                # A provider time at year 9999 must not raise OverflowError and wedge `/why`.
                builder.add(label("tr_time_out_of_range"))
            note = dropped.get(EventId(event))
            if note is not None:
                builder.add(f" \u00b7 {label('no_longer_kept')}")
                if note.sender is not None:
                    builder.add(f" \u00b7 {clean_line(note.sender, 40)}")
        if count > MAX_EVIDENCE_SHOWN:
            builder.add(f"\n\u2022 +{count - MAX_EVIDENCE_SHOWN} {label('more')}")
        # The next step is the one line that can hold text from a source or a model, so it has
        # its own marker: the Telegram minimal mode drops every line that starts with it.
        next_action = (
            clean_line(obligation.next_action, MAX_NEXT_ACTION_CHARS)
            if obligation.next_action
            else ""
        )
        if next_action:
            builder.add(f"\n{NEXT_STEP_MARK} {label('next_step')} \u00b7 {next_action}")
        found = pending_actions(services.store, ctx, obligation.obligation_id, now)
        if found:
            builder.add(f"\n{label('pending_actions')}")
            for action_id, state in found[:MAX_ACTIONS_SHOWN]:
                builder.add(f"\n\u2022 {_action_word(state)} \u00b7 ")
                builder.add(str(action_id), Mark.CODE)
            if len(found) > MAX_ACTIONS_SHOWN:
                builder.add(f"\n\u2022 +{len(found) - MAX_ACTIONS_SHOWN} {label('more')}")
        # The follow-through trail (H4a): code phrases only, never a quote, a title or a step
        # text, so the minimal mode (which drops only the next-step line) stays safe.
        # `minimal=True` means no source body is read for it at all.
        handle = task_handle(obligation.obligation_id)
        room = TRAIL_REPLY_BUDGET - builder.length - len(f"\n\n{handle}")
        builder.append(_trail_block(services.store, ctx, obligation.obligation_id, now, room))
        builder.add("\n\n").add(handle, Mark.CODE)
        return _styled_result(builder.build())

    # --- connection state --------------------------------------------------------------------

    @staticmethod
    def _set_state(
        ctx: TrustedContext,
        services: OwnerCommandServices,
        connection_id: str | None,
        target: ConnectionState,
        now: datetime,
    ) -> CommandResult:
        if not connection_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "the command needs a connection ID")
        connection = services.store.connections.get_connection(ctx, ConnectionId(connection_id))
        if connection is None:
            # Another owner's connection looks the same as one that does not exist.
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown connection")
        if connection.state in {ConnectionState.REVOKED, ConnectionState.FORGOTTEN}:
            # Pausing a revoked connection would let a later /resume bring it back.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, f"connection is {connection.state.value}"
            )
        name = source_name(connection.provider)
        if connection.state is target:
            word = label("paused_state") if target is ConnectionState.PAUSED else label("running")
            warned = _warning(
                f"{name} {label('is_already')} {word}.",
                connection.connection_id,
            )
            return CommandResult(True, warned.reply, styled=warned.styled)
        try:
            # Compare-and-set on the state this command read: a revoke that lands in between
            # is stale_revision, never a resurrection.
            changed = services.store.connections.set_connection_state(
                ctx, connection.connection_id, target, now, expected=connection.state
            )
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_CONNECTION_TEXT, owner_visible=True
            ) from exc
        if target is ConnectionState.PAUSED:
            text = f"{label('paused')} {name}. {label('queued_dropped')}."
            if changed.connection_id == services.channel.control_connection_id:
                text += f" {label('control_chat_paused')}"
            styled = _short_reply("\u23f8\ufe0f", text, changed.connection_id)
        else:
            styled = _short_reply(
                "\u25b6\ufe0f", f"{label('resumed')} {name}.", changed.connection_id
            )
        return CommandResult(True, styled.text, styled=styled)

    # --- corrections -------------------------------------------------------------------------

    @staticmethod
    def _correct(
        ctx: TrustedContext,
        services: OwnerCommandServices,
        text: str | None,
        provider_message_id: str,
        received_at: datetime,
    ) -> CommandResult:
        if not text or len(text) > MAX_CORRECTION_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "the correction text is not valid")
        if any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in text):
            # Cf stays refused on purpose: bidi marks and zero-width joiners hide text on
            # display, and a correction is read back to the owner. Emoji sequences that need
            # a joiner are therefore not accepted either.
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "control characters and invisible formatting characters are not accepted "
                "in a correction",
            )
        channel = services.channel
        if channel.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the command is for another owner")
        # Keys come from the transport message ID, so the same message is the same correction
        # however many times it reaches the handler.
        digest = hashlib.sha256(provider_message_id.encode("utf-8")).hexdigest()[:32]
        key = f"owner_correction:{digest}"
        event_id = f"evt_ownercmd_{digest}"
        at = received_at
        stored = stored_event_identity(services.store, ctx, event_id)
        if stored is not None:
            if stored[0] != content_hash(text):
                # The same transport message ID can only ever carry one correction. Neither
                # the stored nor the new text is echoed.
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "this message ID was already used for a different correction",
                )
            # A retry after a crash cites the revision exactly as it was stored.
            at = stored[1]
        earlier = recorded_feedback(services.store, ctx, key)
        if earlier is not None:
            receipt = FeedbackReceipt(feedback_key=key, fact=earlier)
            return CommandResult(True, _correction_reply(earlier, repeat=True), feedback=receipt)

        try:
            event = _record_correction_event(
                ctx, services, provider_message_id, received_at, text, event_id
            )
            feedback = _apply_correction(ctx, services, key, text, event, at)
        except PaError as exc:
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
            raise PaError(
                ErrorCategory.STALE_REVISION, STALE_CORRECTION_TEXT, owner_visible=True
            ) from exc
        return CommandResult(
            True, _correction_reply(feedback.fact, repeat=False), feedback=feedback
        )


def _approval_refusal(exc: PaError, kind: OwnerCommandKind) -> PaError:
    """What the owner is told when `/approve` or `/deny` meets an approval that ran out or whose
    task moved on. Every other refusal keeps the fixed text of its category."""
    if exc.category is ErrorCategory.APPROVAL_EXPIRED:
        if kind is OwnerCommandKind.DENY:
            return PaError(ErrorCategory.APPROVAL_EXPIRED, EXPIRED_DENY_TEXT, owner_visible=True)
        return PaError(ErrorCategory.APPROVAL_EXPIRED, EXPIRED_APPROVE_TEXT, owner_visible=True)
    if exc.category is ErrorCategory.STALE_REVISION and kind is OwnerCommandKind.APPROVE:
        return PaError(ErrorCategory.STALE_REVISION, STALE_APPROVAL_TEXT, owner_visible=True)
    return exc


def _apply_correction(
    ctx: TrustedContext,
    services: OwnerCommandServices,
    key: str,
    text: str,
    event: SourceEvent,
    at: datetime,
) -> FeedbackReceipt:
    return services.feedback.apply(
        ctx,
        FeedbackCommand(
            feedback_key=key,
            kind=FeedbackKind.PREFERENCE,
            delta=FactDelta(
                mutation_key=key,
                subject_id=services.owner_entity,
                predicate=CORRECTION_PREDICATE,
                operation=FactOperation.ASSERT,
                value=text,
                effective=TimeWindow(start=at, end=at + _CORRECTION_WINDOW, uncertain=False),
                observed_at=at,
                evidence=(
                    EvidenceRef(
                        source_event_id=event.event_id,
                        revision=event.revision,
                        provider_id=event.provider_id,
                        span_start=0,
                        span_end=len(text),
                        observed_at=at,
                    ),
                ),
                authority=FactAuthority.OWNER,
                expected_revision=fact_slot_revision(
                    services.store, ctx, services.owner_entity, CORRECTION_PREDICATE
                ),
            ),
        ),
    )


def _runtime_lines(view: RuntimeView) -> list[str]:
    """What `pa run` is doing, from its status file, believed only while it holds the instance
    lock (D3.14). A stale file is said to be stale and its health lines are left out: they
    describe a process that is gone. The lines are the supervisor's own content-free ones."""
    if not view.running:
        if view.state is None:
            return ["Runtime: not running (no run recorded)"]
        seen = "" if view.updated_at is None else f" at {local_time(view.updated_at)}"
        state = clean_line(view.state, 20)
        return [f"Runtime: not running (stale: last recorded {state}{seen})"]
    # Failing components first, then standing notes (a component that is not configured).
    ordered = sorted(view.lines, key=lambda line: ": failing" not in line)
    failing = sum(1 for line in view.lines if ": failing" in line)
    head = "Runtime: running" + (f", {failing} failing" if failing else "")
    shown = ordered[:MAX_RUNTIME_ISSUES]
    hidden = len(ordered) - len(shown)
    out = [head, *(f"! {clean_line(line, 120)}" for line in shown)]
    if hidden:
        out[-1] += f" (+{hidden} more)"
    return out


NEXT_STEP_MARK = "\u25b8"  # starts the one line of `/why` that can hold outside text
MAX_TITLE_LIST_CHARS = 60  # a title on a list line; the notice's own title line keeps it whole
_STATE_MARKERS = {
    ObligationState.WAITING_USER: Marker.WAITING,
    ObligationState.WAITING_EXTERNAL: Marker.PROGRESS,
    ObligationState.BLOCKED: Marker.UNKNOWN,
}


def _styled_result(styled: Styled) -> CommandResult:
    return CommandResult(True, styled.text, styled=styled)


_DECIDABLE = (
    ObligationState.PROPOSED,
    ObligationState.ACTIVE,
    ObligationState.WAITING_USER,
    ObligationState.WAITING_EXTERNAL,
    ObligationState.BLOCKED,
)
MAX_AMBIGUOUS_SHOWN = 3


def _find_task(
    store: Store, service: ObligationService, ctx: TrustedContext, typed: str
) -> Obligation | CommandResult | None:
    """The owner's obligation that `typed` names: the full ID, `#859af5` or a longer start of it
    (D11.10). Only this owner's obligations are read, so another owner's never matches.

    A full ID is read directly. A start is looked up by prefix, among the tasks that can still be
    decided first: closed ones count only when no open one matches, so a finished task does not
    shadow a live one. Nothing found is None (the reply does not echo what was typed); two or
    more is a reply that lists their longer handles, so the owner has something to type."""
    exact = service.get_obligation(ctx, typed)
    if exact is not None:
        return exact
    start = task_ref_start(typed)
    if start is None:
        return None
    with store.db.reader() as conn:
        found = find_ids_by_prefix(
            conn, ctx.owner_id, start, _DECIDABLE, limit=MAX_AMBIGUOUS_SHOWN
        ) or find_ids_by_prefix(conn, ctx.owner_id, start, None, limit=MAX_AMBIGUOUS_SHOWN)
    if not found:
        return None
    if len(found) == 1:
        return service.get_obligation(ctx, found[0])
    builder = StyledBuilder().add(f"{GLYPHS[Marker.UNKNOWN][0]} {label('ambiguous_task')}\n")
    for index, oid in enumerate(found):
        builder.add("  " if index else "").add(f"#{oid[4:][:LONG_HANDLE_CHARS]}", Mark.CODE)
    styled = builder.build()
    return CommandResult(executed=False, reply=styled.text, styled=styled)


def _short_reply(marker: Marker | str, text: str, ident: str) -> Styled:
    """`<marker> <text>`, then the ID once, last, as code."""
    glyph = GLYPHS[marker][0] if isinstance(marker, Marker) else marker
    return StyledBuilder().add(f"{glyph} {text}\n").add(ident, Mark.CODE).build()


def _warning(text: str, ident: str) -> CommandResult:
    """A reply that changed nothing: `⚠️ <text> Nothing changed.` and the ID last."""
    text = f"{text[:1].upper()}{text[1:]}"
    styled = _short_reply(Marker.UNKNOWN, f"{text} {label('nothing_changed')}.", ident)
    return CommandResult(executed=False, reply=styled.text, styled=styled)


def _only_proposed(oid: str) -> CommandResult:
    styled = (
        StyledBuilder()
        .add(f"{GLYPHS[Marker.UNKNOWN][0]} {label('only_proposed')} {label('nothing_changed')}.\n")
        .add(f"/accept {task_handle(oid)}", Mark.CODE)
        .build()
    )
    return CommandResult(executed=False, reply=styled.text, styled=styled)


def _state_word(state: ObligationState) -> str:
    return label(f"s_{state.value}")


_ACTION_WORDS = {
    ActionState.AWAITING_APPROVAL: "waiting for your approval",
    ActionState.UNKNOWN: "may have been sent, check it",
}


def _action_word(state: ActionState) -> str:
    return _ACTION_WORDS.get(state, "in progress")


# --- the follow-through trail, Telegram's short form (H4a) -------------------------------------
#
# One line per entry, from code values only: no quote, no title, no custom step text, no ID, no
# payload hash and no raw state code. A line is `\u2022 <moment> \u00b7 <phrase>`.


def _trail_where(channel: TrustedChannel | None) -> str:
    """Where a decision was given. `cli` is the terminal or the app, which cannot be told apart
    (both act as the `cli` channel), so it is never rendered as "terminal" alone."""
    return label(f"tr_ch_{channel.value}") if channel is not None else ""


def _trail_action_state(state: ActionState) -> str:
    # `unknown` never reads as sent: the outcome is not known and it is not retried.
    if state is ActionState.UNKNOWN:
        return label("tr_unknown")
    return label(f"tr_as_{state.value}")


def _trail_action(entry: ActionEntry) -> str:
    what = label(f"tr_act_{entry.capability.value}")
    if entry.notice is not None:
        what += f" ({label(f'tr_nk_{entry.notice}')})"
    head = (
        f"{what} \u00b7 {label('tr_content_erased')}"
        if entry.redacted
        else label("tr_proposed").format(what=what)
    )
    return f"{head} \u00b7 {label('tr_now')}: {_trail_action_state(entry.state)}"


def _trail_source(entry: SourceEntry) -> str:
    if entry.interface is not None:
        words = label("tr_msg_yours").format(where=label(f"tr_if_{entry.interface.value}"))
    else:
        words = label("tr_msg_from").format(name=source_name(entry.provider))
    suffix = {
        TextState.ERASED: "tr_t_erased",
        TextState.RETRACTED: "tr_t_retracted",
        TextState.SOURCE_REMOVED: "tr_t_removed",
        TextState.DROPPED: "tr_t_dropped",
        TextState.UNQUOTABLE: "tr_t_unreadable",
    }.get(entry.text)
    return words if suffix is None else f"{words} \u00b7 {label(suffix)}"


def _trail_revision(entry: RevisionEntry) -> str:
    state = _state_word(entry.to_state)
    if entry.from_state is None:
        return label("tr_created_as").format(state=state)
    who = label("tr_by").format(who=label(f"tr_by_{entry.actor.value}"))
    return f"{label('tr_became').format(state=state)} \u00b7 {who}"


def _trail_run(entry: RunEntry) -> str:
    role = label(f"tr_role_{entry.role}" if entry.role else "tr_role_none")
    calls = f"{entry.model_calls} {label('tr_call' if entry.model_calls == 1 else 'tr_calls')}"
    status = label(f"tr_rs_{entry.status.value}")
    return f"{role} \u00b7 {calls} \u00b7 {entry.seconds} s \u00b7 {status}"


def _trail_step(entry: StepEntry) -> str:
    words = label("tr_step").format(n=entry.ordinal, words=step_words(entry.step_kind))
    text = f"{words} \u00b7 {label(f'tr_so_{entry.origin.value}')}"
    if entry.state is not StepState.TODO:
        text += f" \u00b7 {label(f's_step_{entry.state.value}')}"
    return text


def _trail_decision(entry: DecisionEntry) -> str:
    where = _trail_where(entry.channel)
    text = label(f"tr_d_{entry.how.value}").format(where=where)
    if entry.for_this_payload is False:
        text += f" \u00b7 {label('tr_wrong_payload')}"
    return text


def _trail_dispatch(entry: DispatchEntry) -> str:
    if entry.outcome is None:
        return label("tr_disp_in_flight")
    if entry.outcome == "unknown":
        return label("tr_unknown")
    return label(f"tr_disp_{entry.outcome}").format(n=entry.attempt)


def _trail_closure(entry: ClosureEntry) -> str:
    prefix = "tr_close_" if entry.state is ObligationState.CLOSED else "tr_cancel_"
    return label(prefix + entry.how.value)


def _trail_phrase(entry: TrailEntry) -> str:
    match entry:
        case SourceEntry():
            return _trail_source(entry)
        case LinkEntry():
            return label(f"tr_link_{entry.outcome.value}")
        case RevisionEntry():
            return _trail_revision(entry)
        case RedactionEntry():
            return label("tr_redaction")
        case RunEntry():
            return _trail_run(entry)
        case PreparationEntry():
            return label(f"tr_prep_{entry.state}")
        case StepEntry():
            return _trail_step(entry)
        case ReminderEntry():
            kind, state = label(f"tr_rem_{entry.reminder.value}"), entry.state.value
            return f"{kind} \u00b7 {label(f'tr_rem_{state}')}"
        case ActionEntry():
            return _trail_action(entry)
        case DecisionEntry():
            return _trail_decision(entry)
        case DispatchEntry():
            return _trail_dispatch(entry)
        case ReceiptEntry():
            return label("tr_rc").format(phase=label(f"tr_ph_{entry.phase}"))
        case ClosureEntry():
            return _trail_closure(entry)
        case ChatReplyEntry():
            return label("tr_chat").format(where=label(f"tr_if_{entry.interface.value}"))


def _trail_line(entry: TrailEntry) -> Styled:
    builder = StyledBuilder().add("\n\u2022 ")
    if displayable(entry.at):
        builder.moment(entry.at)
    else:
        builder.add(label("tr_time_out_of_range"))
    return builder.add(f" \u00b7 {_trail_phrase(entry)}").build()


def _trail_unrecorded(trail: Trail) -> str:
    words = ", ".join(label(f"tr_gap_{gap.role}") for gap in trail.gaps)
    return f"\n\u2022 {label('tr_not_recorded')}: {words}"


# What an unexpected stored value can raise while the trail is built or worded. A `PaError`
# (permission_denied, for one) is not in this list and still propagates.
_TRAIL_FAILURES = (ValueError, KeyError, LookupError, OverflowError)


def _trail_block(
    store: Store, ctx: TrustedContext, obligation_id: str, now: datetime, room: int
) -> Styled:
    """The trail block of `/why`, or one "trail unavailable" line when a stored value the code
    did not expect breaks it: the rest of the reply must still answer."""
    block = StyledBuilder()
    try:
        trail = build_trail(store, ctx, obligation_id, now, minimal=True)
        if trail is not None:
            _add_trail(block, trail, room)
    except _TRAIL_FAILURES:
        return StyledBuilder().add("\n\n" + label("tr_unavailable")).build()
    return block.build()


def _add_trail(builder: StyledBuilder, trail: Trail, room: int) -> None:
    """The trail block: a head, a count of what is left out, as many of the newest entries as
    fit in `room` characters (the reply budget minus everything else), and the roles that keep no
    record. It fits by construction, and the count of what it leaves out is exact, so
    `clip_reply` never has to cut it. When `room` cannot hold even the head and the last line,
    nothing is added."""
    lines = [_trail_line(entry) for entry in reversed(trail.entries)]  # newest first
    total = len(trail.entries) + trail.omitted
    at_least = "" if trail.complete else f"{label('tr_at_least')} "
    noun = label("tr_entry" if total == 1 and trail.complete else "tr_entries")
    unrecorded = _trail_unrecorded(trail)

    def head(shown: int) -> str:
        text = f"\n\n{label('tr_trail')} \u00b7 {at_least}{total} {noun}"
        return text if shown else f"{text} \u00b7 {label('tr_terminal_shows')}"

    def earlier(shown: int) -> str:
        left = total - shown
        return f"\n… {at_least}{left} {label('tr_earlier')}" if shown and left else ""

    if len(head(0)) + len(unrecorded) > room:
        return  # not even the smallest block fits: leave it out, never let the reply be clipped
    used = [0]
    for line in lines:
        used.append(used[-1] + len(line.text))
    shown = len(lines)
    while shown > 0:
        size = len(head(shown)) + len(earlier(shown)) + used[shown] + len(unrecorded)
        if size <= room:
            break
        shown -= 1
    builder.add(head(shown))
    builder.add(earlier(shown))
    for line in reversed(lines[:shown]):  # back into time order
        builder.append(line)
    builder.add(unrecorded)


def _problem_text(connection: ConnectionStatus, now: datetime) -> str:
    """What is wrong with one source, in the owner's words; empty for a healthy source. Counts,
    an age and an error category only: never an item's identifier or content."""
    parts: list[str] = []
    if connection.sync_failures and connection.last_failure is not None:
        parts.append(
            f"{label('sync_failing')} ({connection.last_failure.value} x{connection.sync_failures})"
        )
    if connection.quarantined and connection.oldest_gap_at is not None:
        age = age_text(now - connection.oldest_gap_at)
        parts.append(
            f"{connection.quarantined} {label('quarantined')}, {label('oldest_gap')} {age}"
        )
    if connection.unapplied_deletes:
        key = "deletes_not_applied" if connection.unapplied_deletes > 1 else "delete_not_applied"
        parts.append(f"{connection.unapplied_deletes} {label(key)}")
    if connection.coverage_gaps:
        parts.append(label("rebuild_cap_gap"))
    return "; ".join(parts)


def _source_line(
    services: OwnerCommandServices, ctx: TrustedContext, connection: ConnectionStatus, now: datetime
) -> str:
    """`Gmail \u00b7 last read 2026-10-26 08:10`, `Telegram \u00b7 ok`, `Gmail \u00b7 paused`, or
    `⚠️ Gmail \u00b7 needs attention` for a source with a failing sync, quarantined items
    or deletes it could not apply. The provider's name, never the connection ID."""
    record = services.store.connections.get_connection(ctx, connection.connection_id)
    name = source_name("source" if record is None else record.provider)
    if connection.state is not ConnectionState.ACTIVE:
        state = (
            label("paused_state")
            if connection.state is ConnectionState.PAUSED
            else connection.state.value.replace("_", " ")
        )
        return f"{name} \u00b7 {state}"
    if _problem_text(connection, now):
        return f"{GLYPHS[Marker.UNKNOWN][0]} {name} \u00b7 {label('needs_attention')}"
    if connection.last_published_at is None:
        return f"{name} \u00b7 {label('ok')}"
    return f"{name} \u00b7 {label('last_read')} {when_plain(connection.last_published_at)}"


def _task_entry(
    builder: StyledBuilder,
    number: int,
    obligation: Obligation,
    handle: str,
    progress: tuple[int, int] = (0, 0),
) -> None:
    """`1. <title>` and, indented, `<due> \u00b7 <steps done>/<steps> \u00b7 <id>` (the steps only
    when the task has some that count). The title is one cleaned line of at most
    `MAX_TITLE_LIST_CHARS`; a marker stands for a task that needs the owner."""
    title = one_line(obligation.title) or label("untitled")
    if len(title) > MAX_TITLE_LIST_CHARS:
        title = title[: MAX_TITLE_LIST_CHARS - 1].rstrip() + "\u2026"
    marker = _STATE_MARKERS.get(obligation.state)
    glyph = "" if marker is None else f"{GLYPHS[marker][0]} "
    builder.add(f"\n{number}. {glyph}{title}\n   ")
    builder.due(obligation.due).add(" \u00b7 ")
    if progress[1]:
        builder.add(f"{progress[0]}/{progress[1]} \u00b7 ")
    builder.add(handle, Mark.CODE)


def _correction_reply(fact: FactReceipt, *, repeat: bool) -> str:
    prefix = "Correction already recorded" if repeat else "Correction recorded"
    return _short_reply(Marker.DONE, prefix, fact.fact_id).text


def _record_correction_event(
    ctx: TrustedContext,
    services: OwnerCommandServices,
    provider_message_id: str,
    received_at: datetime,
    text: str,
    event_id: str,
) -> SourceEvent:
    """Keep the correction text as the evidence the fact contract requires.

    Facts cite a retained source revision, and an owner command has none, so the text is stored
    once as a revision on the control connection. It must not be triaged as source content
    (`materialize_jobs` would create a triage job for any new event), so a cancelled triage job
    with the dedupe key it would use is written in the same transaction: it keeps the
    watermark path from ever creating a runnable one. A replay finds the event and the job
    already there and changes nothing.
    """
    channel = services.channel
    connection = services.store.connections.get_connection(ctx, channel.control_connection_id)
    if connection is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the control connection is unavailable")
    at = received_at
    event = SourceEvent(
        event_id=EventId(event_id),
        owner_id=ctx.owner_id,
        connection_id=connection.connection_id,
        connection_generation=connection.generation,
        provider_id=f"{OWNER_COMMAND_PROVIDER_PREFIX}{provider_message_id}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal=connection.provider_principal,
        resource_id=channel.control_chat_id,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.TRANSPORT_RECEIVED,
            at=at,
            zone=OWNER_TIMEZONE,
        ),
        observed_at=at,
        content_hash=content_hash(text),
    )
    store = services.store
    with store.writer.transaction() as conn:
        # Atomic with the cancelled triage job below.
        store.events.record_owner_command_event(conn, ctx, event, text)
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(new_id("job")),
                owner_id=ctx.owner_id,
                kind=JobKind.TRIAGE_SOURCE_EVENT,
                dedupe_key=stable_key(
                    JobKind.TRIAGE_SOURCE_EVENT,
                    ctx.owner_id,
                    event.connection_id,
                    event.provider_id,
                    event.revision,
                ),
                source_event_id=event.event_id,
                connection_id=event.connection_id,
                connection_generation=event.connection_generation,
                run_at=at,
                state=JobState.CANCELLED,
                created_at=at,
            ),
        )
    return event
