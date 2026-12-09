"""View models and the code that reads services into them (design spec section 7.3).

Builders only read: the database (`read_status`, `ObligationService`, `read_inbox`,
`pending_actions`), the run-status file, the keyring (only "is a token stored", never the value),
the loopback Ollama and `onboarding_status()`. They return counts, short IDs, states, times and
fixed phrases; never a message body or a token. The one exception is task titles and approval
previews, which the session's own `/tasks`, `/why` and `/inbox` show unless
`PA_TELEGRAM_MINIMAL_REPLIES` is on, and which `status`, `logs`, the banner and pairing never carry.

A fix is a string of copy in which `backticks` mark a command (see `render.copy`), so a view stays
plain data: it can be turned into JSON, and the screen decides how the program is named.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

import httpx

from pa.agents.hosted_usage import MonthSummary, month_summary
from pa.channel.cli import Inbox, read_inbox
from pa.channel.status import (
    CLOSED_NOTE,
    TIDIED_NOTE,
    UNCHECKABLE_ACTION_SQL,
    StatusSnapshot,
    model_runs_week,
    pending_actions,
    read_status,
)
from pa.channel.telegram import TOKEN_KEY, TelegramFiles, load_binding
from pa.cli import voice
from pa.cli.evidence import (
    NOT_RUN,
    EvidenceState,
    evidence_to_json,
    load_evidence,
    short_digest,
)
from pa.cli.render import (
    Marker,
    fmt_ago,
    fmt_clock_time,
    fmt_when,
    mask_id,
    plural,
    safe_text,
    shell_safe,
    short_id,
)
from pa.cli.theme import UNICODE
from pa.connectors.gmail_filter import gmail_dir
from pa.connectors.gmail_filter import summary as mail_filter_summary
from pa.core.clock import SystemClock, VirtualClock
from pa.core.ids import EventId
from pa.core.models import (
    ActionState,
    Obligation,
    ObligationState,
    TimeWindow,
    TrustedContext,
    step_progress,
)
from pa.core.results import PaError
from pa.db.codec import from_text, to_text
from pa.db.obligation_steps import StepRepository
from pa.db.retention import dropped_text_notes
from pa.db.store import Store
from pa.obligations.service import ObligationService, is_open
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
    Trail,
    TrailEntry,
)
from pa.ops.config import HOSTED_MODEL_HOST, ModelProvider, RetrievalProfile, Settings
from pa.ops.doctor import (
    BASE_MODEL,
    Check,
    Status,
    check_ollama_host,
    checks_to_json,
    display_url,
    format_usd_nano,
    hosted_model_problem,
)
from pa.ops.logging import ActivityRecord, log_path, read_activity
from pa.ops.run_status import RuntimeView
from pa.ops.secrets import SecretStore
from pa.ops.setup_steps import (
    DEMO_ACCOUNTS_FIX,
    RETRIES_COMPACT,
    RETRIES_ON_ITS_OWN,
    fix_copy,
)
from pa.ops.sources import SourceRegistry
from pa.web.search import WebSearchState

MAX_OPEN_SHOWN = 10  # as `OwnerCommandHandler`
MAX_PROPOSED_SHOWN = 5
MAX_EVIDENCE_DAYS = 14
QUIET_AFTER = timedelta(minutes=3)
OLLAMA_PROBE_TIMEOUT_S = 2.0
EXPIRY_NOTE = "expired without an answer"
MIN_PREFIX = 6  # characters of an ID the owner must type before a prefix resolves
STALE_INTERVALS = 3  # a source older than this many of its own intervals is stale
POLL_STALE_AFTER = timedelta(minutes=3)  # the poller writes its stamp after every long poll

Kind = Literal["health", "decision", "info"]


@dataclass(frozen=True, slots=True)
class VRow:
    """One row of a screen. `kind` says whether it is a system problem to fix (`health`), a
    decision that waits for the owner (`decision`) or information. `fix` is copy, one entry per
    line; `fix_compact` replaces it in the compact layout."""

    marker: Marker
    label: str
    detail: str = ""
    fix: tuple[str, ...] = ()
    verbose: str = ""
    kind: Kind = "health"
    area: str = ""
    code: str = ""
    detail_compact: str | None = None
    fix_compact: tuple[str, ...] | None = None

    @property
    def nothing_to_do(self) -> bool:
        return bool(self.fix) and all(line.startswith("Nothing to do") for line in self.fix)

    @property
    def is_problem(self) -> bool:
        return (
            self.kind == "health"
            and self.marker in {Marker.FAILED, Marker.ATTENTION, Marker.TODO_REQUIRED}
            and not self.nothing_to_do
        )

    @property
    def is_decision(self) -> bool:
        return self.kind == "decision" and self.marker is Marker.ATTENTION


# --- tasks ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskItem:
    obligation_id: str
    state: str
    due: date | datetime | None
    due_prefix: str  # "" or "by "
    uncertain: bool
    title: str  # already safe text; empty when titles are hidden
    # Steps done of the steps that count (a skipped one does not); both 0 when the task has none.
    # `tasks_to_json` does not carry them, so the scripts' schema 1 stays what it was.
    steps_done: int = 0
    steps_total: int = 0
    # Other open or proposed tasks that cite one of the same messages (sorted), and the newest
    # task of that group, the one `/dismiss` would drop. Empty / None when there is none.
    same_source_as: tuple[str, ...] = ()
    newest_duplicate: str | None = None


@dataclass(frozen=True, slots=True)
class TasksView:
    open: tuple[TaskItem, ...]
    proposed: tuple[TaskItem, ...]
    more_open: int
    more_proposed: int
    titles_hidden: bool
    now: datetime


def _due_of(window: TimeWindow) -> tuple[date | datetime | None, str]:
    if window.start is not None:
        return window.start, ""
    if window.start_day is not None:
        return window.start_day, ""
    if window.end is not None:
        return window.end, "by "
    if window.end_day is not None:
        return window.end_day, "by "
    return None, ""


def _due_sort_key(value: date | datetime | None) -> tuple[int, str]:
    """Soonest first, undated last. Ordering by the ISO text avoids arithmetic on a date that
    may be absurd (a source can say year 1 or 9999)."""
    if value is None:
        return (1, "")
    return (0, value.astimezone(UTC).isoformat() if isinstance(value, datetime) else f"{value}T")


def build_tasks_view(
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    *,
    minimal: bool,
    show_all: bool = False,
) -> TasksView:
    everything = [o for o in ObligationService(store).list_obligations(ctx) if is_open(o.state)]
    progress = {
        oid: step_progress(found)
        for oid, found in StepRepository(store.db)
        .steps_by_obligation(ctx, [o.obligation_id for o in everything])
        .items()
    }

    cited: dict[str, set[str]] = {}
    for o in everything:
        cited[o.obligation_id] = {ref.source_event_id for ref in o.evidence}
    by_id: dict[str, Obligation] = {o.obligation_id: o for o in everything}

    def item(o: Obligation) -> TaskItem:
        due, prefix = _due_of(o.due)
        done, counted = progress.get(o.obligation_id, (0, 0))
        same = sorted(
            other for other, events in cited.items()
            if other != o.obligation_id and events & cited[o.obligation_id]
        )  # fmt: skip
        newest = (
            max(
                (by_id[i] for i in (*same, o.obligation_id)),
                key=lambda x: (x.created_at, x.obligation_id),
            )
            if same
            else None
        )
        return TaskItem(
            obligation_id=o.obligation_id,
            state=o.state.value,
            due=due,
            due_prefix=prefix,
            uncertain=o.due.uncertain,
            title="" if minimal else safe_text(o.title),
            steps_done=done,
            steps_total=counted,
            same_source_as=tuple(same),
            newest_duplicate=newest.obligation_id if newest else None,
        )

    proposed = sorted(
        (item(o) for o in everything if o.state is ObligationState.PROPOSED),
        key=lambda i: (_due_sort_key(i.due), i.obligation_id),
    )
    open_ones = sorted(
        (item(o) for o in everything if o.state is not ObligationState.PROPOSED),
        key=lambda i: (_due_sort_key(i.due), i.obligation_id),
    )
    open_limit = len(open_ones) if show_all else MAX_OPEN_SHOWN
    proposed_limit = len(proposed) if show_all else MAX_PROPOSED_SHOWN
    return TasksView(
        open=tuple(open_ones[:open_limit]),
        proposed=tuple(proposed[:proposed_limit]),
        more_open=max(len(open_ones) - open_limit, 0),
        more_proposed=max(len(proposed) - proposed_limit, 0),
        titles_hidden=minimal,
        now=now,
    )


def task_due_text(task: TaskItem, now: datetime) -> str:
    return task.due_prefix + fmt_when(task.due, now, uncertain=task.uncertain)


@dataclass(frozen=True, slots=True)
class WhyView:
    obligation_id: str
    state: str
    title: str
    due_text: str
    evidence_count: int
    first_seen: datetime | None
    next_step: str
    waiting_on: tuple[tuple[str, str], ...]  # (action ID, state)
    titles_hidden: bool
    revision: int
    # How many of the messages have no text any more (retention, AD-31); 0 for most.
    texts_dropped: int = 0
    # Steps done of the steps that count; both 0 when the task has none. Not in `why_to_json`.
    steps_done: int = 0
    steps_total: int = 0
    awaiting: str | None = None  # the closure predicate while the task is open


def build_why_view(
    store: Store, ctx: TrustedContext, obligation_id: str, now: datetime, *, minimal: bool
) -> WhyView | None:
    obligation = ObligationService(store).get_obligation(ctx, obligation_id)
    if obligation is None:
        return None
    seen: dict[str, datetime] = {}
    for ref in obligation.evidence:
        seen.setdefault(ref.source_event_id, ref.observed_at)
    due, prefix = _due_of(obligation.due)
    found = pending_actions(store, ctx, obligation.obligation_id, now)
    done, counted = step_progress(
        StepRepository(store.db).list_steps(ctx, obligation.obligation_id)
    )
    return WhyView(
        obligation_id=obligation.obligation_id,
        state=obligation.state.value,
        title="" if minimal else safe_text(obligation.title),
        due_text=prefix + fmt_when(due, now, uncertain=obligation.due.uncertain),
        evidence_count=len(seen),
        first_seen=min(seen.values()) if seen else None,
        next_step=""
        if minimal or not obligation.next_action
        else safe_text(obligation.next_action),
        waiting_on=tuple((str(a), s.value) for a, s in found),
        titles_hidden=minimal,
        revision=obligation.revision,
        texts_dropped=len(dropped_text_notes(store, ctx, [EventId(e) for e in seen])),
        steps_done=done,
        steps_total=counted,
        awaiting=obligation.closure.value if is_open(obligation.state) else None,
    )


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _due_json(value: date | datetime | None) -> str | None:
    """A due value for scripts: aware UTC for a moment, the plain date for a day, None unknown."""
    if value is None:
        return None
    return _utc_text(value) if isinstance(value, datetime) else value.isoformat()


def tasks_to_json(view: TasksView) -> dict[str, object]:
    """`john tasks --json` (schema 1). Titles are null when the minimal-replies setting hides
    them, as on every other screen."""

    def entry(task: TaskItem) -> dict[str, object]:
        return {
            "id": task.obligation_id,
            "state": task.state,
            "due": _due_json(task.due),
            "due_is": "by" if task.due_prefix else "at",
            "due_uncertain": task.uncertain,
            "title": None if view.titles_hidden else task.title,
        }

    return {
        "schema": 1,
        "open": [entry(t) for t in view.open],
        "proposed": [entry(t) for t in view.proposed],
        "more_open": view.more_open,
        "more_proposed": view.more_proposed,
    }


def why_to_json(view: WhyView) -> dict[str, object]:
    """`john why <task> --json` (schema 1)."""
    return {
        "schema": 1,
        "id": view.obligation_id,
        "state": view.state,
        "title": None if view.titles_hidden else view.title,
        "due": view.due_text,
        "evidence_count": view.evidence_count,
        "first_seen": None if view.first_seen is None else _utc_text(view.first_seen),
        "next_step": None if view.titles_hidden else view.next_step,
        "waiting_on": [{"action": action, "state": state} for action, state in view.waiting_on],
        "revision": view.revision,
        "texts_dropped": view.texts_dropped,
    }


def _moment_json(value: date | datetime | None) -> str | None:
    """A trail time for scripts: aware UTC through `_utc_text`, a plain day as its date."""
    if value is None:
        return None
    return _utc_text(value) if isinstance(value, datetime) else value.isoformat()


def _entry_json(entry: TrailEntry) -> dict[str, object]:
    """One trail entry as codes, numbers and instants. `quote` and `label` are already cleaned
    and null under minimal replies; no nonce, token, approve line, full hash or body is here."""
    base: dict[str, object] = {"kind": entry.kind.value, "at": _utc_text(entry.at)}
    match entry:
        case SourceEntry():
            return base | {
                "sent": _moment_json(entry.sent),
                "source_zone": entry.source_zone,
                "provider": entry.provider,
                "interface": None if entry.interface is None else entry.interface.value,
                "from_owner_account": entry.from_owner_account,
                "forwarded": entry.forwarded,
                "event_kind": entry.event_kind,
                "text": entry.text.value,
                "quote": entry.quote,
                "added_in": entry.added_in,
            }
        case LinkEntry():
            return base | {
                "intent": entry.intent.value,
                "outcome": entry.outcome.value,
                "revision": entry.revision,
                "author": None if entry.author is None else entry.author.value,
            }
        case RevisionEntry():
            return base | {
                "revision": entry.revision,
                "from_state": None if entry.from_state is None else entry.from_state.value,
                "to_state": entry.to_state.value,
                "reason": entry.reason,
                "actor": entry.actor.value,
                "from_message": entry.from_message,
                "evidence_added": entry.evidence_added,
            }
        case RedactionEntry():
            return base | {"revision": entry.revision, "cause": entry.cause}
        case RunEntry():
            budget = entry.budget
            return base | {
                "role": entry.role,
                "label": entry.label,
                "model_id": entry.model_id,
                "status": entry.status.value,
                "failure": entry.failure,
                "model_calls": entry.model_calls,
                "seconds": entry.seconds,
                "revision": entry.revision,
                "attempt": entry.attempt,
                "budget": None
                if budget is None
                else {
                    "calls_used": budget.calls_used,
                    "max_calls": budget.max_calls,
                    "active_seconds_used": budget.active_seconds_used,
                    "max_active_seconds": budget.max_active_seconds,
                },
            }
        case PreparationEntry():
            return base | {"revision": entry.revision, "state": entry.state}
        case StepEntry():
            return base | {
                "ordinal": entry.ordinal,
                "step_kind": entry.step_kind.value,
                "origin": entry.origin.value,
                "state": entry.state.value,
                "label": entry.label,
                "label_erased": entry.label_erased,
                "added_in": entry.added_in,
                "changed_at": _moment_json(entry.changed_at),
            }
        case ReminderEntry():
            return base | {
                "reminder": entry.reminder.value,
                "run_at": _utc_text(entry.run_at),
                "state": entry.state.value,
                "revision": entry.revision,
            }
        case ActionEntry():
            return base | {
                "action_id": entry.action_id,
                "capability": entry.capability.value,
                "notice": entry.notice,
                "origin": entry.origin,
                "approval_mode": entry.approval_mode.value,
                "state": entry.state.value,
                "payload_hash": entry.payload_hash,
                "revision": entry.revision,
                "redacted": entry.redacted,
                "cancel_reason": entry.cancel_reason,
                "expires_at": _utc_text(entry.expires_at),
            }
        case DecisionEntry():
            return base | {
                "action_id": entry.action_id,
                "how": entry.how.value,
                "channel": None if entry.channel is None else entry.channel.value,
                "for_this_payload": entry.for_this_payload,
            }
        case DispatchEntry():
            return base | {
                "action_id": entry.action_id,
                "attempt": entry.attempt,
                "outcome": entry.outcome,
                "failure": entry.failure,
                "finished_at": _moment_json(entry.finished_at),
            }
        case ReceiptEntry():
            return base | {
                "action_id": entry.action_id,
                "capability": entry.capability.value,
                "phase": entry.phase,
                "origin": entry.origin,
                "verifier": entry.verifier,
            }
        case ClosureEntry():
            return base | {
                "state": entry.state.value,
                "how": entry.how.value,
                "action_id": entry.action_id,
                "capability": None if entry.capability is None else entry.capability.value,
                "phase": entry.phase,
            }
        case ChatReplyEntry():
            return base | {"interface": entry.interface.value}


def trail_to_json(trail: Trail) -> dict[str, object]:
    """The follow-through trail for scripts and the app's timeline (schema 1), served as
    `GET /api/v1/tasks/{id}/trail` (decision D7)."""
    return {
        "schema": 1,
        "id": trail.obligation_id,
        "state": trail.state.value,
        "kind": trail.kind,
        "origin": trail.origin,
        "revision": trail.revision,
        "complete": trail.complete,
        "omitted": trail.omitted,
        "awaiting": trail.awaiting,
        "entries": [_entry_json(entry) for entry in trail.entries],
        "gaps": [{"role": gap.role, "reason": gap.reason} for gap in trail.gaps],
        "not_recorded": list(trail.not_recorded),
    }


# --- the inbox --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InboxEntry:
    action_id: str
    preview: str  # empty when hidden
    expires_at: datetime
    has_line: bool


@dataclass(frozen=True, slots=True)
class InboxView:
    items: tuple[InboxEntry, ...]
    hidden: int
    expired: int
    titles_hidden: bool
    now: datetime


def build_inbox_view(
    store: Store, ctx: TrustedContext, now: datetime, *, minimal: bool
) -> tuple[InboxView, Inbox]:
    """The view and the raw inbox (the session needs the verified approve line, which it never
    prints)."""
    inbox = read_inbox(store, ctx, now)
    view = InboxView(
        items=tuple(
            InboxEntry(
                action_id=item.action_id,
                preview="" if minimal else safe_text(item.preview),
                expires_at=item.expires_at,
                has_line=item.approve_line is not None,
            )
            for item in inbox.items
        ),
        hidden=inbox.hidden,
        expired=inbox.expired,
        titles_hidden=minimal,
        now=now,
    )
    return view, inbox


def inbox_to_json(view: InboxView) -> dict[str, object]:
    """`john inbox --json` (schema 1): which approvals wait and until when. Never the approve
    line or its code."""
    return {
        "schema": 1,
        "items": [
            {
                "id": entry.action_id,
                "preview": None if view.titles_hidden else entry.preview,
                "expires_at": _utc_text(entry.expires_at),
                "line_available": entry.has_line,
            }
            for entry in view.items
        ],
        "more": view.hidden,
        "expired": view.expired,
    }


# --- status -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceInfo:
    connection_id: str
    provider: str
    state: str
    last_published_at: datetime | None
    quarantined: int = 0
    oldest_gap_at: datetime | None = None
    sync_failures: int = 0
    last_failure: str | None = None
    generation: int = 0
    # How often the supervisor reads this source (seconds); None when unknown. A source that has
    # not published for several of these while `john run` is up is stale.
    interval_s: int | None = None
    # Not poison items (D3.20b): a rebuild that stopped at the batch cap, and deletes (a cancelled
    # event, a revoked message) that could not be applied.
    coverage_gaps: int = 0
    unapplied_deletes: int = 0
    # When the supervisor reads this source again after a failure; None when nothing is pending.
    next_due_at: datetime | None = None
    # Gmail only (D3.x): bulk mail left out today per reason, and the owner's excluded senders.
    filtered_today: tuple[tuple[str, int], ...] = ()
    excluded_senders: int = 0


@dataclass(frozen=True, slots=True)
class OllamaProbe:
    reachable: bool
    model_installed: bool = False
    loaded: bool = False
    loaded_context: int | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramInfo:
    configured: bool  # a bot token is stored
    bot_username: str | None = None
    user_id: int | None = None  # the paired account; masked when drawn, never shown whole
    last_poll_at: datetime | None = None
    token_rejected: bool = False
    conflict: bool = False
    # The detail of any other failing `owner_channel` line the supervisor wrote (a failed open, a
    # network error): a category or class name and a fixed, secret-free sentence, never content.
    channel_problem: str | None = None
    # Paired, as shown by a recent poll rather than by the keyring (the app never reads the
    # keyring on its idle poll): the account itself is then unknown here.
    paired_by_poll: bool = False


@dataclass(frozen=True, slots=True)
class StatusInputs:
    mode: str  # "personal" or "fixture"
    owner: str
    now: datetime
    db_path: str
    runtime: RuntimeView
    sources: tuple[SourceInfo, ...]
    open_tasks: int
    proposed_tasks: int
    approvals_waiting: int
    approvals_expired: int
    unconfirmed: int = 0
    # Unknown actions nothing can look up (a Telegram notice, erased content): checked by hand.
    unconfirmed_by_hand: int = 0
    unconfirmed_obligation: str | None = None
    queued_jobs: int = 0
    running_jobs: int = 0
    ollama: OllamaProbe | None = None
    telegram: TelegramInfo | None = None
    agent_model: str = "pa-qwen3.5-4b:8k"
    num_ctx: int = 8192
    ollama_url: str = "http://127.0.0.1:11434"
    hybrid_search: bool = False
    search_degraded: bool = False
    env_path: str | None = None
    # True once the supervisor reports a heartbeat; the status file alone changes only when a
    # health line changes, so "quiet for N min" is meaningless without it.
    heartbeat: bool = False
    # Web search (D5.8): None where the caller did not ask, so a bare status has no such row.
    web_search: WebSearchState | None = None
    # The Claude API as the provider (AD-34): the model, whether a key is stored (None where the
    # secret store could not be read), why the model is refused (None when admitted) and this
    # month's usage. Nothing here comes from a request to the provider.
    hosted: bool = False
    claude_model: str = ""
    hosted_key: bool | None = None
    # False where the caller did not look at the keyring (the app's idle poll): the key is then
    # unknown here, which is not a failure.
    hosted_key_checked: bool = True
    hosted_problem: str | None = None
    usage: MonthSummary | None = None
    # The published development numbers (H6-c): read from package data, never from a model.
    evidence: EvidenceState | None = None
    # Model runs of the owner's last seven days and how many ran on the hosted model; None where
    # the caller did not read them (hand-built inputs), so no row is drawn.
    runs_week: int | None = None
    runs_week_hosted: int = 0
    # Open tasks that wait on someone else's answer (they are counted in `open_tasks` too).
    waiting_others: int = 0


@dataclass(frozen=True, slots=True)
class StatusView:
    mode: str
    owner: str
    blocks: tuple[tuple[str, tuple[VRow, ...]], ...]
    problems: tuple[VRow, ...]
    decisions: tuple[VRow, ...]
    first_fix: str | None
    runtime_state: str
    last_tick: datetime | None
    tasks: dict[str, int]
    env_path: str | None
    db_path: str
    verdict: Literal["all_good", "healthy", "attention"]
    evidence_rows: tuple[VRow, ...] = ()
    evidence: EvidenceState = NOT_RUN

    @property
    def attention(self) -> int:
        return len(self.problems)


def _evidence_rows(state: EvidenceState) -> tuple[VRow, ...]:
    """The Evidence block: information only, so a missing or damaged report never turns the
    verdict into an attention. Every value is the report's own count, laid out by code."""
    if state.report is None:
        if state.state == "not_run":
            return (
                VRow(
                    Marker.SKIPPED,
                    "Evidence",
                    "not run yet",
                    kind="info",
                    area="evidence",
                    code="not_run",
                ),
            )
        return (
            VRow(
                Marker.FAILED,
                "Evidence",
                "source_unavailable: the published report cannot be read",
                kind="info",
                area="evidence",
                code="source_unavailable",
            ),
        )
    report = state.report
    head = VRow(
        Marker.DONE,
        "Run",
        f"commit {report.commit[:12]}, {report.model} ({short_digest(report.model_digest)}), "
        f"{report.run_date.isoformat()}, {plural(report.runs, 'run')}",
        kind="info",
        area="evidence",
        code="run",
    )
    rows = [head]
    for c in report.conditions:
        why = f"; not compared: {', '.join(c.unready_reasons)}" if c.unready_reasons else ""
        rows.append(
            VRow(
                Marker.SKIPPED if c.unready_reasons else Marker.DONE,
                c.condition.value,
                f"planned {c.planned}, executed {c.executed}, valid {c.valid}; "
                f"precision {c.detection_precision.shown()}, recall {c.primary_recall.shown()}, "
                f"policy-valid {c.policy_valid_success.shown()}, "
                f"no-action {c.no_action_correctness.shown()}{why}",
                kind="info",
                area="evidence",
                code=c.condition.value,
            )
        )
    return tuple(rows)


def _fix_commands(*lines: str) -> tuple[str, ...]:
    return tuple(lines)


def _runtime_row(i: StatusInputs, compact: bool) -> VRow:
    view = i.runtime
    if view.running:
        if view.updated_at is None:
            return VRow(Marker.DONE, "John AI", "running", area="runtime", code="running")
        quiet = i.now - view.updated_at
        if i.heartbeat and quiet >= QUIET_AFTER:
            return VRow(
                Marker.ATTENTION,
                "John AI",
                f"running, but quiet for {int(quiet.total_seconds() // 60)} min",
                ("`john logs`",),
                area="runtime",
                code="quiet",
            )
        return VRow(
            Marker.DONE,
            "John AI",
            f"running, last tick {fmt_ago(view.updated_at, i.now)}",
            area="runtime",
            code="running",
        )
    if view.state is None:
        return VRow(
            Marker.TODO_REQUIRED,
            "John AI",
            "not running, never started",
            ("`john run`",),
            area="runtime",
            code="never_started",
        )
    seen = ""
    if view.updated_at is not None:
        seen = ", last seen " + _last_seen(view.updated_at, i.now, compact)
    return VRow(
        Marker.TODO_REQUIRED,
        "John AI",
        "not running" + seen,
        ("`john run`  (keep that window open)",),
        fix_compact=("`john run`",),
        area="runtime",
        code="not_running",
    )


def _last_seen(at: datetime, now: datetime, compact: bool) -> str:
    when = fmt_when(at, now)
    if when.startswith("today "):
        return when.removeprefix("today ") + ("" if compact else " today")
    return when


def usage_line(usage: MonthSummary) -> str:
    """This month's calls, tokens and estimated spend against the budget. An estimate: it comes
    from the tokens the provider reported and a price table, and can drift from the invoice."""
    from pa.agents.hosted_usage import NANO_PER_CENT

    tokens = f"{usage.input_tokens + usage.output_tokens:,}"
    # The exact estimate when the summary carries it, so a few calls read as `$0.0005`, not `$0.01`.
    spend = format_usd_nano(usage.spend_nano or usage.estimated_cents * NANO_PER_CENT)
    budget = format_usd_nano(usage.budget_cents * NANO_PER_CENT)
    return (
        f"{usage.month}: {usage.calls:,} calls, {tokens} tokens, about {spend} of {budget} "
        "(an estimate)"
    )


def _hosted_rows(i: StatusInputs) -> list[VRow]:
    """The model block with the Claude API as the provider: one row for the provider and the
    model, one for this month's usage. Never an Ollama row: the model is not there."""
    label = "Claude API"
    if i.hosted_key is False:
        main = VRow(
            Marker.FAILED,
            label,
            "no key is stored, so John AI cannot answer",
            ("`john onboard claude`",),
            area="model",
            code="hosted_no_key",
        )
    elif i.hosted_key is None and not i.hosted_key_checked:
        main = VRow(
            Marker.SKIPPED,
            label,
            f"{i.claude_model}; the key is not checked here",
            kind="info",
            area="model",
            code="hosted_key_unchecked",
        )
    elif i.hosted_key is None:
        main = VRow(
            Marker.ATTENTION,
            label,
            "the stored key could not be read",
            ("`john doctor`",),
            area="model",
            code="hosted_key_unreadable",
        )
    elif i.hosted_problem is not None:
        main = VRow(
            Marker.FAILED,
            label,
            f"{i.claude_model} cannot be used: {i.hosted_problem}",
            ("Set PA_CLAUDE_MODEL to an admitted model, then run `john status`",),
            area="model",
            code="hosted_model_refused",
        )
    else:
        main = VRow(
            Marker.DONE,
            label,
            f"{i.claude_model}; prompts are sent to {HOSTED_MODEL_HOST}",
            detail_compact=i.claude_model,
            area="model",
            code="hosted",
        )
    rows = [main]
    usage = i.usage
    if usage is None:
        return rows
    if usage.damaged:
        rows.append(
            VRow(
                Marker.FAILED,
                "Usage",
                "the usage file is unreadable, so every call is refused",
                ("Delete hosted-usage.json in the data folder, then run `john status`",),
                area="model",
                code="hosted_usage_damaged",
            )
        )
    elif usage.estimated_cents >= usage.budget_cents:
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Usage",
                usage_line(usage),
                (
                    "Nothing to do: messages wait and are processed when calls resume (next "
                    "month, or after you raise PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS).",
                ),
                area="model",
                code="hosted_budget_reached",
            )
        )
    else:
        rows.append(
            VRow(
                Marker.DONE,
                "Usage",
                usage_line(usage),
                detail_compact=f"{usage.calls:,} calls this month",
                kind="info",
                area="model",
                code="hosted_usage",
            )
        )
    return rows


def _model_rows(i: StatusInputs, compact: bool) -> list[VRow]:
    rows: list[VRow] = []
    probe = i.ollama
    create = f"`ollama create {i.agent_model} -f models/Modelfile`"
    if i.hosted:
        rows.extend(_hosted_rows(i))
    elif probe is None:
        rows.append(VRow(Marker.SKIPPED, "Ollama", "not checked here", kind="info", area="model"))
    elif not probe.reachable:
        rows.append(
            VRow(
                Marker.FAILED,
                "Ollama",
                f"not reachable at {i.ollama_url}",
                ("Start the Ollama app, then run `john status`",),
                area="model",
                code="ollama_unreachable",
            )
        )
    elif not probe.model_installed:
        rows.append(
            VRow(
                Marker.FAILED,
                i.agent_model,
                "not installed",
                (f"`ollama pull {BASE_MODEL}`", create),
                area="model",
                code="model_missing",
            )
        )
    elif probe.loaded and probe.loaded_context not in (None, i.num_ctx):
        rows.append(
            VRow(
                Marker.ATTENTION,
                i.agent_model,
                f"context is {probe.loaded_context}, John AI needs {i.num_ctx}",
                (create,),
                area="model",
                code="wrong_context",
            )
        )
    elif probe.loaded:
        rows.append(
            VRow(
                Marker.DONE,
                i.agent_model,
                f"loaded, context {probe.loaded_context or i.num_ctx}",
                area="model",
                code="loaded",
            )
        )
    else:
        rows.append(
            VRow(
                Marker.DONE,
                i.agent_model,
                "installed, loads when needed",
                area="model",
                code="installed",
            )
        )
    if i.search_degraded:
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Search",
                "finds your words only (meaning needs the model)",
                ("`ollama pull nomic-embed-text`",),
                detail_compact="finds your words only",
                area="model",
                code="search_degraded",
            )
        )
    elif i.hybrid_search:
        rows.append(VRow(Marker.DONE, "Search", "finds your words and their meaning", area="model"))
    else:
        rows.append(VRow(Marker.DONE, "Search", "finds your words", area="model"))
    return rows


_SERVICE = {"gmail": "Google", "google_calendar": "Google"}


def _source_row(
    source: SourceInfo, now: datetime, compact: bool, name: str, *, supervised: bool = False
) -> VRow:
    service = _SERVICE.get(source.provider, name)
    verbose = f"{source.connection_id}, generation {source.generation}"
    area = f"source:{source.provider}"
    if source.state in {"revoked", "forgotten"}:
        return VRow(
            Marker.FAILED,
            name,
            "disconnected",
            (fix_copy("google"),),
            verbose,
            area=area,
            code="disconnected",
        )
    if source.state == "paused":
        alias = voice.command_argument_hint(name)
        return VRow(
            Marker.SKIPPED,
            name,
            "paused",
            (f"`john resume {alias}`",),
            verbose,
            kind="info",
            area=area,
            code="paused",
        )
    tries = f" ({source.sync_failures} tries in a row)"
    if source.sync_failures and source.last_failure == "permission_denied":
        return VRow(
            Marker.FAILED,
            name,
            f"{service} no longer accepts the saved sign-in",
            (fix_copy("google"),),
            verbose,
            area=area,
            code="sign_in_rejected",
        )
    if source.sync_failures and source.last_failure in {"rate_limited", "source_unavailable"}:
        limited = source.last_failure == "rate_limited"
        detail = f"{service} is limiting requests" if limited else f"John AI cannot reach {service}"
        retry = RETRIES_COMPACT if compact else RETRIES_ON_ITS_OWN
        if not compact and source.next_due_at is not None and source.next_due_at > now:
            retry = retry.removesuffix(".") + f" (next try {fmt_when(source.next_due_at, now)})."
        return VRow(
            Marker.ATTENTION,
            name,
            detail + ("" if compact else tries),
            (retry,),
            verbose,
            detail_compact=detail,
            area=area,
            code=str(source.last_failure),
        )
    if source.sync_failures:
        return VRow(
            Marker.ATTENTION,
            name,
            f"John AI could not read it{tries}",
            ("`john logs`",),
            verbose,
            area=area,
            code="sync_failing",
        )
    if source.unapplied_deletes:
        # Before the unreadable items: a delete that was not applied means something the source
        # removed may still be in use.
        return VRow(
            Marker.ATTENTION,
            name,
            f"{plural(source.unapplied_deletes, 'delete')} could not be applied",
            ("`john logs`",),
            verbose,
            area=area,
            code="delete_not_applied",
        )
    if source.quarantined and source.oldest_gap_at is not None:
        return VRow(
            Marker.ATTENTION,
            name,
            f"{plural(source.quarantined, 'unreadable item')}, the oldest from "
            f"{fmt_ago(source.oldest_gap_at, now)}".replace(" ago", " ago"),
            ("`john logs`",),
            verbose,
            area=area,
            code="unreadable_items",
        )
    if (
        supervised
        and source.interval_s is not None
        and source.last_published_at is not None
        and now - source.last_published_at > timedelta(seconds=source.interval_s * STALE_INTERVALS)
    ):
        # Nothing failed on record, yet nothing published for several intervals: the supervisor
        # never built an adapter, or its task is stuck. Say so instead of a green "last read".
        return VRow(
            Marker.ATTENTION,
            name,
            f"last read {fmt_ago(source.last_published_at, now)}, expected about every "
            f"{_every(source.interval_s)}",
            ("`john logs`",),
            verbose,
            detail_compact=f"last read {fmt_ago(source.last_published_at, now)}",
            area=area,
            code="stale",
        )
    if source.last_published_at is None:
        return VRow(
            Marker.SKIPPED,
            name,
            "waiting for the first read",
            verbose=verbose,
            kind="info",
            area=area,
            code="waiting",
        )
    capped = "; older mail not ingested (rebuild cap reached)" if source.coverage_gaps else ""
    filtered = sum(n for _, n in source.filtered_today)
    if filtered or source.excluded_senders:
        capped += f"; bulk mail filtered ({filtered} today)"
        if source.excluded_senders:
            capped += f", {plural(source.excluded_senders, 'sender')} excluded"
    return VRow(
        Marker.DONE,
        name,
        f"last read {fmt_ago(source.last_published_at, now)}{capped}",
        verbose=verbose + "".join(f"\n{reason}: {n} today" for reason, n in source.filtered_today),
        area=area,
        code="ok",
    )


def _every(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _telegram_row(i: StatusInputs, mask: Callable[[int], str]) -> VRow:
    info = i.telegram
    if info is None or not info.configured:
        return VRow(
            Marker.TODO_REQUIRED,
            "Telegram",
            "not set up",
            (fix_copy("telegram"),),
            area="telegram",
            code="not_set_up",
        )
    bot = f"@{info.bot_username}" if info.bot_username else "Your bot"
    if info.token_rejected:
        return VRow(
            Marker.FAILED,
            bot,
            "Telegram no longer accepts the saved token",
            (fix_copy("telegram"),),
            area="telegram",
            code="token_rejected",
        )
    if info.conflict:
        return VRow(
            Marker.FAILED,
            bot,
            "another program is polling this bot",
            ("Stop the other program (another John AI window, a script or a second computer).",),
            area="telegram",
            code="poll_conflict",
        )
    if info.user_id is None and not info.paired_by_poll:
        return VRow(
            Marker.ATTENTION,
            bot,
            "not paired yet",
            (fix_copy("telegram"),),
            area="telegram",
            code="not_paired",
        )
    if info.channel_problem is not None:
        return VRow(
            Marker.ATTENTION,
            bot,
            f"John AI cannot use the channel ({info.channel_problem})",
            ("`john telegram status`",),
            area="telegram",
            code="channel_failing",
        )
    who = "paired" if info.user_id is None else f"paired with {mask(info.user_id)}"
    if i.runtime.running:
        # The poller stamps the file after every long poll, so a silent minute or two is normal
        # and several are not: a channel that never opened, or a task that died, looks like this.
        if info.last_poll_at is None:
            return VRow(
                Marker.ATTENTION,
                bot,
                "John AI is running but has not polled Telegram yet",
                ("`john telegram status`",),
                area="telegram",
                code="poll_stale",
            )
        if i.now - info.last_poll_at > POLL_STALE_AFTER:
            return VRow(
                Marker.ATTENTION,
                bot,
                f"{who}, last poll {fmt_ago(info.last_poll_at, i.now)}",
                ("`john telegram status`",),
                detail_compact=f"last poll {fmt_ago(info.last_poll_at, i.now)}",
                area="telegram",
                code="poll_stale",
            )
    poll = ""
    if info.last_poll_at is not None:
        poll = f", last poll {fmt_ago(info.last_poll_at, i.now)}"
    return VRow(Marker.DONE, bot, f"{who}{poll}", area="telegram", code="ok")


# --- the supervisor's own health lines ---------------------------------------------------------

_FAILING = re.compile(
    r"^(?P<name>\S+?): failing \((?P<detail>.*) x(?P<count>\d+), (?:never ok|last ok .+)\)$"
)
_NOTE = re.compile(r"^(?P<name>\S+?): (?P<note>.+)$")
_NOT_READY = "not ready: "

# Components of `RuntimeHealth` that get a row of their own when they fail. The others have a
# row elsewhere (`owner_channel` is the Telegram row, `index_missing_personal` the Model block)
# or are standing notes, not faults.
_COMPONENT_LABELS = voice.COMPONENT_LABELS


def _health_item(line: str) -> tuple[str, bool, str] | None:
    """`(name, failing, detail)` from a `RuntimeHealth.status_lines` line, or None. The detail of
    a failing line is what the supervisor gave (a category, a class, a fixed sentence); of a note,
    its text."""
    failing = _FAILING.match(line)
    if failing is not None:
        return failing["name"], True, failing["detail"]
    note = _NOTE.match(line)
    return None if note is None else (note["name"], False, note["note"])


def _source_fix(provider: str, failure: str | None = None) -> str:
    if failure in {"rate_limited", "source_unavailable"}:
        return RETRIES_ON_ITS_OWN  # the provider's limit or an outage: no command helps
    if provider in {"gmail", "google_calendar"}:
        return fix_copy("google")
    if provider == "whatsapp":
        return fix_copy("whatsapp")
    return "`john logs`"


def _failure_category(detail: str) -> str | None:
    """The error category a failing sync line starts with (`rate_limited x6, never ok`)."""
    # The supervisor writes `rate_limited: <fixed sentence> x6, ...` or `rate_limited x6, ...`.
    match = re.match(r"[a-z_]+", detail)
    word = match.group(0) if match else ""
    return word if word in {"rate_limited", "source_unavailable"} else None


def _not_ready_text(reason: str) -> str:
    if reason.startswith("no adapter"):
        return "not set up on this computer yet"
    if "not this connection" in reason:
        return "the saved sign-in belongs to another account"
    return reason


def _runtime_line_rows(
    lines: Sequence[str], skip_providers: frozenset[str] = frozenset()
) -> list[VRow]:
    """An ATTENTION row for each failing component and each source the supervisor could not
    build. A sync line is left out when the Sources block already shows that source as a problem
    (it reads the same failure from the database)."""
    rows: list[VRow] = []
    synced: list[int] = []  # positions of the source rows, numbered apart below
    for line in lines:
        item = _health_item(line)
        if item is None:
            continue
        name, failing, detail = item
        if name.startswith("sync:"):
            provider = name.split(":")[1]
            if provider in skip_providers or not (failing or detail.startswith(_NOT_READY)):
                continue
            synced.append(len(rows))
            rows.append(
                VRow(
                    Marker.ATTENTION,
                    voice.source_name(provider),
                    f"failing: {detail}"
                    if failing
                    else _not_ready_text(detail.removeprefix(_NOT_READY)),
                    (_source_fix(provider, _failure_category(detail) if failing else None),),
                    area="runtime",
                    code="component_failing" if failing else "not_ready",
                )
            )
            continue
        if name == TIDIED_NOTE and not failing:
            rows.append(
                VRow(Marker.DONE, "Tidied", detail, kind="info", area="tasks", code="tidied")
            )
            continue
        if name == CLOSED_NOTE and not failing:
            rows.append(
                VRow(Marker.DONE, "Closed", detail, kind="info", area="tasks", code="closed")
            )
            continue
        label = _COMPONENT_LABELS.get(name)
        if label is None or not failing:
            continue
        rows.append(
            VRow(
                Marker.ATTENTION,
                label,
                f"failing: {detail}",
                ("`john logs`",),
                area="runtime",
                code="component_failing",
            )
        )
    # Two demo chats are two sources: `Demo chat 1` and `Demo chat 2`, as in the Sources block.
    names = voice.number_duplicates([rows[i].label for i in synced])
    for i, name in zip(synced, names, strict=True):
        rows[i] = replace(rows[i], label=name)
    return rows


def _week_row(i: StatusInputs) -> tuple[VRow, ...]:
    """What the owner can check about the last seven days: how many model runs and how many of
    them left this computer. Counted from the runs' models, so it is never a promise."""
    if i.runs_week is None:
        return ()
    noun = "model run" if i.runs_week == 1 else "model runs"
    sent = f"{i.runs_week_hosted} on Claude" if i.runs_week_hosted else "0 left this computer"
    return (
        VRow(
            Marker.DONE,
            "Last 7 days",
            f"{i.runs_week} {noun}, {sent}",
            kind="info",
            area="model_week",
            code="runs_week",
        ),
    )


def _task_rows(i: StatusInputs, compact: bool) -> list[VRow]:
    rows = [VRow(Marker.DONE, "Open", str(i.open_tasks), kind="info", area="tasks")]
    if i.waiting_others:
        rows.append(
            VRow(
                Marker.DONE,
                "Waiting on others",
                str(i.waiting_others),
                kind="info",
                area="tasks",
                code="waiting_others",
            )
        )
    if i.proposed_tasks:
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Proposed tasks",
                f"{i.proposed_tasks} waiting for your decision",
                ("`john tasks`",),
                kind="decision",
                area="tasks",
                code="proposed_waiting",
            )
        )
    else:
        rows.append(VRow(Marker.DONE, "Proposed tasks", "none waiting", kind="info", area="tasks"))
    if i.unconfirmed:
        # the task by the handle the lists print (`why` resolves it like a full ID)
        where = (
            f"`john why {short_id(i.unconfirmed_obligation)}`"
            if i.unconfirmed_obligation
            else "`john tasks`"
        )
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Approvals",
                f"{i.unconfirmed} outcome unknown (John AI will not retry)",
                (f"Check the result yourself, then run {where}",),
                detail_compact=f"{i.unconfirmed} outcome unknown",
                fix_compact=(f"Check it yourself: {where}",),
                area="actions",
                code="unconfirmed",
            )
        )
    if i.unconfirmed_by_hand:
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Approvals",
                f"{i.unconfirmed_by_hand} outcome unknown and cannot be looked up; check by hand"
                " (John AI will not retry)",
                ("Check the result yourself",),
                detail_compact=f"{i.unconfirmed_by_hand} unknown, check by hand",
                fix_compact=("Check it yourself",),
                area="actions",
                code="unconfirmed_by_hand",
            )
        )
    if i.approvals_waiting:
        expired = f" ({i.approvals_expired} {EXPIRY_NOTE})" if i.approvals_expired else ""
        rows.append(
            VRow(
                Marker.ATTENTION,
                "Approvals",
                f"{i.approvals_waiting} waiting for you{expired}",
                ("`john inbox`",),
                kind="decision",
                area="actions",
                code="approval_waiting",
            )
        )
    elif not i.unconfirmed and not i.unconfirmed_by_hand:
        expired = f", {i.approvals_expired} {EXPIRY_NOTE}" if i.approvals_expired else ""
        rows.append(
            VRow(Marker.DONE, "Approvals", "none waiting" + expired, kind="info", area="actions")
        )
    return rows


def _web_search_row(state: WebSearchState | None) -> VRow | None:
    """The web-search line of the Sources block: on, off by setting, or not set up (optional, with
    the one command that sets it up). It names the one outbound host, since that is the fact an
    owner who turns it on needs."""
    if state is None:
        return None
    if state is WebSearchState.ON:
        return VRow(
            Marker.DONE,
            "Web search",
            "on (searches go to api.tavily.com when you ask)",
            kind="info",
            area="sources",
            code="web_search",
        )
    if state is WebSearchState.OFF:
        return VRow(
            Marker.DONE,
            "Web search",
            "turned off by PA_WEB_SEARCH=off",
            kind="info",
            area="sources",
            code="web_search_off",
        )
    return VRow(
        Marker.TODO_OPTIONAL,
        "Web search",
        "not set up (optional)",
        (fix_copy("web"),),
        kind="info",
        area="sources",
        code="web_search_none",
    )


def _masked(user_id: int) -> str:
    """The default mask: never the digits, in any caller that forgets to pass one."""
    return mask_id(user_id, UNICODE)


def build_status_view(
    i: StatusInputs, *, compact: bool = False, mask: Callable[[int], str] = _masked
) -> StatusView:
    """The five fixed blocks (Runtime, Model, Sources, Telegram, Tasks) and the verdict. The
    blocks never reorder; a problem is found by its marker and by the verdict."""
    shown = [s for s in i.sources if s.provider != "telegram"]
    names = voice.number_duplicates([voice.source_name(s.provider) for s in shown])
    sources = [
        _source_row(s, i.now, compact, n, supervised=i.runtime.running)
        for s, n in zip(shown, names, strict=True)
    ]
    already = frozenset(s.provider for s, row in zip(shown, sources, strict=True) if row.is_problem)
    if not sources:
        sources = [
            VRow(
                Marker.TODO_OPTIONAL,
                "Google",
                "not connected: John AI cannot see your mail or calendar",
                (f"`{DEMO_ACCOUNTS_FIX}`" if i.mode == "fixture" else fix_copy("google"),),
                kind="info",
                area="sources",
                code="none",
            )
        ]
    web_row = _web_search_row(i.web_search)
    if web_row is not None:
        sources.append(web_row)
    blocks = (
        (
            "Runtime",
            (_runtime_row(i, compact), *_runtime_line_rows(i.runtime.lines, already)),
        ),
        ("Model", (*_model_rows(i, compact), *_week_row(i))),
        ("Sources", tuple(sources)),
        ("Telegram", (_telegram_row(i, mask),)),
        ("Tasks", tuple(_task_rows(i, compact))),
    )
    rows = [row for _, group in blocks for row in group]
    problems = tuple(r for r in rows if r.is_problem)
    decisions = tuple(r for r in rows if r.is_decision)
    fixes = [line for row in (*problems, *decisions) for line in row.fix if line.startswith("`")]
    first = next((command_of(line) for line in fixes), None) or next(
        (command_of(line) for r in problems for line in r.fix), None
    )
    if problems:
        verdict: Literal["all_good", "healthy", "attention"] = "attention"
    elif decisions:
        verdict = "healthy"
    else:
        verdict = "all_good"
    return StatusView(
        mode=i.mode,
        owner=i.owner,
        blocks=blocks,
        problems=problems,
        decisions=decisions,
        first_fix=first,
        runtime_state="running" if i.runtime.running else "stopped",
        last_tick=i.runtime.updated_at,
        tasks={
            "open": i.open_tasks,
            "proposed": i.proposed_tasks,
            "approvals": i.approvals_waiting,
            "unconfirmed": i.unconfirmed,
            "unconfirmed_by_hand": i.unconfirmed_by_hand,
        },
        env_path=i.env_path,
        db_path=i.db_path,
        verdict=verdict,
        evidence_rows=() if i.evidence is None else _evidence_rows(i.evidence),
        evidence=NOT_RUN if i.evidence is None else i.evidence,
    )


_BACKTICKED = re.compile(r"`([^`]+)`")


def command_of(line: str) -> str | None:
    match = _BACKTICKED.search(line)
    return match.group(1) if match else None


def plain_fix(line: str) -> str:
    return line.replace("`", "")


_COMMAND_WORDS = ("ollama ", "john ")


def fix_to_json(line: str) -> dict[str, str | None]:
    """A fix line as data for a script: the command to run and the words around it, so nobody
    has to pull a command out of a sentence. A line that is only a command has no note. The
    command is for a shell, so a task handle in it carries no `#` (`render.shell_safe`)."""
    line = shell_safe(line)
    command = command_of(line)
    if command is None:
        plain = plain_fix(line).strip()
        if plain.startswith(_COMMAND_WORDS):
            return {"command": plain, "note": None}
        return {"command": None, "note": plain or None}
    rest = _BACKTICKED.sub("", line, count=1)
    note = " ".join(rest.split()).strip()
    if note.startswith("(") and note.endswith(")"):
        note = note[1:-1]
    return {"command": command, "note": note or None}


def doctor_to_json(checks: Sequence[Check]) -> dict[str, object]:
    """`john doctor --json`: the checks of `checks_to_json`, with each fix split into command and
    note (`fix_to_json`)."""
    document = checks_to_json(list(checks))
    for entry, check in zip(document["checks"], checks, strict=True):  # type: ignore[arg-type]  # a list of dicts
        lines = [] if check.fix is None else check.fix.split("\n")
        entry["fix"] = [fix_to_json(line) for line in lines]  # type: ignore[index]  # same dicts
    return document


def status_to_json(view: StatusView) -> dict[str, object]:
    """`john status --json` (schema 1): states, counts and fix commands, no content."""

    def entry(row: VRow) -> dict[str, object]:
        return {
            "area": row.area,
            "code": row.code,
            "fix": [fix_to_json(line) for line in row.fix],
        }

    return {
        "schema": 1,
        "mode": view.mode,
        "owner": view.owner,
        "verdict": {"all_good": "ok", "healthy": "decisions", "attention": "attention"}[
            view.verdict
        ],
        "attention": view.attention,
        "runtime": {
            "state": view.runtime_state,
            "last_tick": None
            if view.last_tick is None
            else view.last_tick.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "problems": [entry(r) for r in view.problems],
        "decisions": [entry(r) for r in view.decisions],
        "tasks": view.tasks,
        "evidence": evidence_to_json(view.evidence),
    }


# --- gathering --------------------------------------------------------------------------------


def status_probe(
    settings: Settings, *, probe: bool, transport: httpx.BaseTransport | None = None
) -> OllamaProbe | None:
    """What `john status` asks Ollama. With the Claude API the model is not there: a lexical
    search needs no Ollama at all (no request), and a hybrid one only needs to know it answers."""
    if not probe:
        return None
    if settings.model_provider is ModelProvider.ANTHROPIC:
        if settings.retrieval_profile is not RetrievalProfile.HYBRID:
            return None
        return probe_ollama(settings, transport=transport, server_only=True)
    return probe_ollama(settings, transport=transport)


def probe_ollama(
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
    server_only: bool = False,
) -> OllamaProbe:
    """Ask the loopback Ollama three read-only questions with a 2 s timeout (one, with
    `server_only`). A non-loopback address is not contacted at all (the doctor reports it)."""
    if check_ollama_host(settings).status is Status.FAIL:
        return OllamaProbe(reachable=False)
    try:
        # trust_env=False like every other client here: a proxy variable must not carry a request
        # meant for the loopback Ollama to another host.
        with httpx.Client(
            base_url=settings.ollama_url,
            timeout=OLLAMA_PROBE_TIMEOUT_S,
            transport=transport,
            trust_env=False,
        ) as client:
            version = client.get("/api/version").raise_for_status().json().get("version")
            if server_only:
                return OllamaProbe(
                    reachable=True, version=None if version is None else str(version)
                )
            shown = client.post("/api/show", json={"model": settings.agent_model})
            if shown.status_code == 404:
                return OllamaProbe(reachable=True, version=str(version))
            shown.raise_for_status()
            running = client.get("/api/ps").raise_for_status().json().get("models", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        return OllamaProbe(reachable=False)
    entry = next((m for m in running if m.get("name") == settings.agent_model), None)
    context = entry.get("context_length") if entry else None
    return OllamaProbe(
        reachable=True,
        model_installed=True,
        loaded=entry is not None,
        loaded_context=context if isinstance(context, int) else None,
        version=None if version is None else str(version),
    )


def gather_telegram_info(
    data_dir: Path, secrets: SecretStore | None, health_lines: Sequence[str]
) -> TelegramInfo:
    """Is a token stored, who is paired, when did the bot last poll. Never the token itself."""
    configured, user_id = False, None
    if secrets is not None:
        try:
            configured = secrets.get(TOKEN_KEY) is not None
            binding = load_binding(secrets)
            user_id = None if binding is None else binding.user_id
        except PaError:
            configured = False
    return _telegram_info(TelegramFiles(data_dir), configured, user_id, health_lines)


def gather_app_telegram_info(data_dir: Path, health_lines: Sequence[str]) -> TelegramInfo:
    """The same, for the app's idle poll, without the keyring: a poll stamp or a bot name on disk
    proves a token was stored, and a poll proves the pairing. The account is not known here."""
    files = TelegramFiles(data_dir)
    info = _telegram_info(files, False, None, health_lines)
    seen = info.last_poll_at is not None
    return replace(info, configured=seen or info.bot_username is not None, paired_by_poll=seen)


def _telegram_info(
    files: TelegramFiles, configured: bool, user_id: int | None, health_lines: Sequence[str]
) -> TelegramInfo:
    polled = files.read_last_poll()
    last_poll: datetime | None = None
    if polled and polled != "unknown":
        try:
            last_poll = datetime.fromisoformat(polled)
        except ValueError:
            last_poll = None
    channel = next((line for line in health_lines if line.startswith("owner_channel:")), "")
    token_rejected = "stopped: permission_denied" in channel
    conflict = "409 conflict" in channel
    problem: str | None = None
    item = _health_item(channel) if channel else None
    if item is not None and item[1] and not token_rejected and not conflict:
        # Any other failing line (a failed open, a network error): shown as written, so the
        # owner and a bug report both see the cause without a log.
        problem = item[2]
    return TelegramInfo(
        configured=configured,
        bot_username=files.read_bot_username(),
        user_id=user_id,
        last_poll_at=last_poll,
        token_rejected=token_rejected,
        conflict=conflict,
        channel_problem=problem,
    )


def _interval_s(registry: SourceRegistry, provider: str) -> int:
    return int(registry.interval(provider).total_seconds())


def search_degraded(settings: Settings, health: Sequence[str], ollama: OllamaProbe | None) -> bool:
    """Is the dense lane missing where the owner chose it? The worker says so in its health lines;
    with the Claude API the search model is the only thing Ollama is for, so Ollama not answering
    marks the search row too (and nothing else)."""
    if any(line.startswith("index_missing_personal:") for line in health):
        return True
    return (
        settings.model_provider is ModelProvider.ANTHROPIC
        and settings.retrieval_profile is RetrievalProfile.HYBRID
        and ollama is not None
        and not ollama.reachable
    )


def gather_status_inputs(
    settings: Settings,
    store: Store,
    ctx: TrustedContext,
    now: datetime,
    db_path: Path,
    runtime: RuntimeView,
    *,
    ollama: OllamaProbe | None,
    telegram: TelegramInfo | None,
    env_path: Path | None = None,
    heartbeat: bool = False,
    web_search: WebSearchState | None = None,
    hosted_key: bool | None = None,
    hosted_key_checked: bool = True,
) -> StatusInputs:
    snapshot: StatusSnapshot = read_status(store, ctx, now)
    obligations = [o for o in ObligationService(store).list_obligations(ctx) if is_open(o.state)]
    providers: dict[str, str] = {}
    with store.db.reader() as conn:
        for row in conn.execute(
            "SELECT connection_id, provider FROM connections WHERE owner_id = ?", (ctx.owner_id,)
        ):
            providers[row["connection_id"]] = row["provider"]
        unconfirmed = conn.execute(
            "SELECT obligation_id FROM actions WHERE owner_id = ? AND state = ?"  # noqa: S608 - fixed fragment
            f" AND NOT {UNCHECKABLE_ACTION_SQL} ORDER BY updated_at, action_id",
            (ctx.owner_id, ActionState.UNKNOWN.value),
        ).fetchall()
    health = runtime.lines
    registry = SourceRegistry(settings)
    hosted = settings.model_provider is ModelProvider.ANTHROPIC
    hybrid = settings.retrieval_profile is RetrievalProfile.HYBRID
    mail_counts, mail_senders = mail_filter_summary(
        gmail_dir(settings.data_dir), SystemClock(), now
    )
    runs_week, runs_week_hosted = model_runs_week(store, ctx, now, settings.claude_model)
    return StatusInputs(
        runs_week=runs_week,
        runs_week_hosted=runs_week_hosted,
        waiting_others=sum(1 for o in obligations if o.state is ObligationState.WAITING_EXTERNAL),
        mode=settings.mode.value,
        owner=ctx.owner_id,
        now=now,
        db_path=str(db_path),
        runtime=runtime,
        sources=tuple(
            SourceInfo(
                connection_id=c.connection_id,
                provider=providers.get(c.connection_id, "source"),
                state=c.state.value,
                last_published_at=c.last_published_at,
                quarantined=c.quarantined,
                oldest_gap_at=c.oldest_gap_at,
                coverage_gaps=c.coverage_gaps,
                unapplied_deletes=c.unapplied_deletes,
                sync_failures=c.sync_failures,
                last_failure=None if c.last_failure is None else c.last_failure.value,
                next_due_at=c.next_due_at,
                generation=c.generation,
                interval_s=_interval_s(registry, providers.get(c.connection_id, "source")),
                filtered_today=(
                    tuple(sorted(mail_counts.items()))
                    if providers.get(c.connection_id) == "gmail"
                    else ()
                ),
                excluded_senders=mail_senders if providers.get(c.connection_id) == "gmail" else 0,
            )
            for c in snapshot.connections
        ),
        open_tasks=sum(1 for o in obligations if o.state is not ObligationState.PROPOSED),
        proposed_tasks=sum(1 for o in obligations if o.state is ObligationState.PROPOSED),
        approvals_waiting=snapshot.awaiting_approval,
        approvals_expired=snapshot.expired_approvals,
        unconfirmed=len(unconfirmed),
        unconfirmed_by_hand=snapshot.unknown_by_hand,
        unconfirmed_obligation=next(
            (r["obligation_id"] for r in unconfirmed if r["obligation_id"]), None
        ),
        queued_jobs=snapshot.pending_jobs,
        running_jobs=snapshot.leased_jobs,
        ollama=ollama,
        telegram=telegram,
        agent_model=settings.agent_model,
        num_ctx=settings.agent_num_ctx,
        ollama_url=display_url(settings.ollama_url),
        hybrid_search=hybrid,
        search_degraded=search_degraded(settings, health, ollama),
        env_path=None if env_path is None else str(env_path),
        heartbeat=heartbeat,
        web_search=web_search,
        hosted=hosted,
        claude_model=settings.claude_model if hosted else "",
        hosted_key=hosted_key if hosted else None,
        hosted_key_checked=hosted_key_checked,
        hosted_problem=hosted_model_problem(settings.claude_model) if hosted else None,
        evidence=load_evidence(),
        usage=month_summary(
            settings.data_dir, VirtualClock(now), settings.claude_monthly_budget_usd_cents
        )
        if hosted
        else None,
    )


# --- the banner -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BannerRow:
    marker: Marker
    text: str
    extra: str = ""  # muted facts after the text
    fix: str | None = None  # inline, after an arrow, copy


@dataclass(frozen=True, slots=True)
class BannerView:
    mode: str
    owner: str
    rows: tuple[BannerRow, ...]
    env_path: str | None
    now: datetime | None = None  # for the clock beside the banner art
    hosted: bool = False  # the Claude API is the provider: the banner does not say "local"


def build_banner_view(i: StatusInputs) -> BannerView:
    """Three rows from the database only (never Ollama or Telegram), so it appears at once."""
    rows: list[BannerRow] = []
    run = i.runtime
    if run.running:
        tick = "" if run.updated_at is None else f"last tick {fmt_ago(run.updated_at, i.now)}"
        rows.append(BannerRow(Marker.DONE, "John AI is running", tick))
    else:
        rows.append(
            BannerRow(
                Marker.TODO_REQUIRED,
                "John AI is not running",
                "start it in another window: `john run`",
            )
        )
    if i.open_tasks:
        extra = (
            f"{plural(i.proposed_tasks, voice.PROPOSED + ' task')} to review"
            if i.proposed_tasks
            else ""
        )
        rows.append(BannerRow(Marker.DONE, plural(i.open_tasks, "open task"), extra))
    else:
        extra = (
            f"{plural(i.proposed_tasks, voice.PROPOSED + ' task')} to review"
            if i.proposed_tasks
            else ""
        )
        rows.append(BannerRow(Marker.DONE, "no open tasks", extra))
    if i.approvals_waiting:
        rows.append(
            BannerRow(
                Marker.ATTENTION,
                plural(i.approvals_waiting, "approval") + " waiting",
                fix="`/inbox`",
            )
        )
    if i.unconfirmed:
        rows.append(
            BannerRow(
                Marker.ATTENTION,
                plural(i.unconfirmed, "action") + " with outcome unknown",
                fix="`/inbox`",
            )
        )
    if i.unconfirmed_by_hand:
        rows.append(
            BannerRow(
                Marker.ATTENTION,
                plural(i.unconfirmed_by_hand, "action") + " unknown, check by hand",
                fix="`/inbox`",
            )
        )
    connected = any(s.provider != "telegram" and s.state == "active" for s in i.sources)
    if i.mode != "fixture" and not connected:
        # P9: an owner who connected nothing is told what John AI cannot see (D11.7). The row
        # appears only then, so someone who chose not to connect WhatsApp is not nagged.
        rows.append(
            BannerRow(
                Marker.TODO_OPTIONAL,
                "John AI cannot see your mail, calendar or chats",
                fix=fix_copy("google"),
            )
        )
    return BannerView(i.mode, i.owner, tuple(rows), i.env_path, i.now, i.hosted)


# --- doctor -----------------------------------------------------------------------------------

DOCTOR_NAMES = {
    "python": "Python",
    "time zone": "Time zones",
    "sqlite": "SQLite",
    "mode": "Mode",
    "data dir": "Data folder",
    "secret store": "Secret store",
    "storage": "Storage",
    "autostart": "Autostart",
    "installed command": "Command",
    "hosted model": "Claude API",
    "hosted usage": "Usage",
    "ollama host": "Ollama address",
    "ollama server": "Ollama",
    "agent model": "Model",
    "model num_ctx": "Context size",
    "model capabilities": "Tool calling",
    "loaded model": "Model loads",
    "loaded context": "Context in memory",
    "gpu placement": "GPU",
    "resident models": "Other models",
}
DOCTOR_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("This computer", ("python", "time zone", "sqlite", "installed command", "autostart")),
    ("Storage and secrets", ("data dir", "secret store", "storage")),
    ("Claude API", ("hosted model", "hosted usage")),
    (
        "Local model",
        ("ollama host", "ollama server", "agent model", "model num_ctx", "model capabilities"),
    ),
    ("Model in memory", ("loaded model", "loaded context", "gpu placement", "resident models")),
)
# Rows that exist only where they apply (autostart is Windows only): when the check was not made
# there is no row at all, not a "not checked" one. When it was made, a skip is shown ("not
# installed" is an answer, not a gap).
_WHERE_IT_APPLIES = frozenset({"autostart", "installed command"})
_NOT_CHECKED_BECAUSE = (
    ("ollama host", "the address is not local"),
    ("ollama server", "Ollama is not reachable"),
    ("agent model", "the model is missing"),
)


@dataclass(frozen=True, slots=True)
class DoctorRow:
    status: Status
    label: str
    detail: str
    fix: tuple[str, ...]
    name: str


@dataclass(frozen=True, slots=True)
class DoctorView:
    groups: tuple[tuple[str, tuple[DoctorRow, ...]], ...]
    problems: int
    warnings: int
    loaded: bool
    mode: str
    hosted: bool = False


def build_doctor_view(
    checks: Sequence[Check], *, load: bool, mode: str, hosted: bool = False
) -> DoctorView:
    """The checks in four groups. A check that could not run because an earlier one failed shows
    as skipped with the reason, never as a pass."""
    by_name = {c.name: c for c in checks}
    # With the Claude API nothing about the local model is asked, so nothing is "not checked
    # because Ollama is down"; the checks are rows of their own or are not applicable.
    failed_early = (
        None
        if hosted
        else next(
            (reason for name, reason in _NOT_CHECKED_BECAUSE if _failed(by_name.get(name))), None
        )
    )
    groups: list[tuple[str, tuple[DoctorRow, ...]]] = []
    for title, names in DOCTOR_GROUPS:
        if title == "Model in memory" and (not load or hosted):
            continue
        if title == "Claude API" and not hosted:
            continue
        rows: list[DoctorRow] = []
        for name in names:
            check = by_name.get(name)
            if check is None:
                if name in _WHERE_IT_APPLIES:
                    continue
                if (
                    name in {"loaded model", "loaded context", "gpu placement", "resident models"}
                    and failed_early is None
                ):
                    continue
                if failed_early is None:
                    continue
                rows.append(
                    DoctorRow(
                        Status.SKIP, DOCTOR_NAMES[name], f"not checked: {failed_early}", (), name
                    )
                )
                continue
            if check.status is Status.SKIP and name not in _WHERE_IT_APPLIES:
                continue
            rows.append(
                DoctorRow(
                    check.status,
                    DOCTOR_NAMES.get(name, name.capitalize()),
                    _doctor_detail(check),
                    () if check.fix is None else tuple(check.fix.split("\n")),
                    name,
                )
            )
        if rows:
            groups.append(
                ("Search model" if hosted and title == "Local model" else title, tuple(rows))
            )
    return DoctorView(
        groups=tuple(groups),
        problems=sum(c.status is Status.FAIL for c in checks),
        warnings=sum(c.status is Status.WARN for c in checks),
        loaded=load,
        mode=mode,
        hosted=hosted,
    )


def _failed(check: Check | None) -> bool:
    return check is not None and check.status is Status.FAIL


def _doctor_detail(check: Check) -> str:
    """The check's own detail with the first letter capitalised for a failure, as in the spec
    ("Not verified for the data folder")."""
    detail = safe_text(check.detail)
    if check.name == "ollama server" and detail.startswith("not reachable at"):
        return "The Ollama app is not running."  # not "[Errno 111] Connection refused"
    prefix = f"{check.name}: "
    if detail.lower().startswith(prefix):  # the row's label already says it
        detail = detail[len(prefix) :]
        detail = detail[:1].upper() + detail[1:]
    return detail


# --- logs -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogEntry:
    at: datetime
    area: str
    marker: Marker
    phrase: str
    ref: str = ""


@dataclass(frozen=True, slots=True)
class LogsView:
    entries: tuple[LogEntry, ...]
    total: int
    lines: int


def build_logs_view(entries: Sequence[LogEntry], lines: int) -> LogsView:
    """The last `lines` entries (1 to 200), oldest first, newest last."""
    lines = max(1, min(lines, 200))
    ordered = sorted(entries, key=lambda e: (e.at, e.area, e.ref))
    return LogsView(entries=tuple(ordered[-lines:]), total=len(ordered), lines=lines)


# The log file's area codes, in words the owner reads: a "job" is a message being checked.
LOG_AREA_LABELS = {"job": "check"}


def activity_entries(records: Sequence[ActivityRecord]) -> list[LogEntry]:
    """Log-file records as entries. The phrase comes from the closed table; a record whose
    (area, code) is not in it is dropped, so no unknown text reaches the screen."""
    out: list[LogEntry] = []
    for record in records:
        spec = voice.ACTIVITY_PHRASES.get((record.area, record.code))
        if spec is None:
            continue
        marker, template = spec
        source = voice.source_name(record.source) if record.source else "A source"
        tool = "a tool"
        if record.area == "mcp":  # a server name the owner chose, and the tool it answered
            source = record.source or "A program"
            if record.ref is not None and record.ref.startswith("tool_"):
                tool = record.ref.removeprefix("tool_")
        count = record.count or 0
        phrase = template.format(src=source, n=count, tool=tool).replace(
            "1 new items", "1 new item"
        )
        # A work item has no owner name, and an MCP line already names its server and tool.
        ref = "" if record.area in {"job", "mcp"} else record.ref or ""
        out.append(
            LogEntry(record.at, LOG_AREA_LABELS.get(record.area, record.area), marker, phrase, ref)
        )
    return out


def gather_log_entries(
    store: Store, ctx: TrustedContext, data_dir: Path, now: datetime
) -> list[LogEntry]:
    """The log file plus action, task and job states of the last week, merged without repeats."""
    entries = activity_entries(read_activity(log_path(data_dir)))
    entries += db_log_entries(store, ctx, now - timedelta(days=7))
    seen: set[tuple[str, str, str]] = set()
    unique: list[LogEntry] = []
    for entry in sorted(entries, key=lambda e: e.at):
        key = (entry.area, entry.ref, entry.phrase)
        if entry.ref and key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique


def log_time(entry: LogEntry) -> str:
    return fmt_clock_time(entry.at)


def db_log_entries(store: Store, ctx: TrustedContext, since: datetime) -> list[LogEntry]:
    """Action, task and job states from the database as log entries, with IDs only. The phrase
    comes from a closed table keyed by the state; no text from any row is used."""
    entries: list[LogEntry] = []
    with store.db.reader() as conn:
        actions = conn.execute(
            "SELECT action_id, state, updated_at FROM actions WHERE owner_id = ?"
            " AND updated_at >= ? AND redacted = 0 ORDER BY updated_at",
            (ctx.owner_id, to_text(since)),
        ).fetchall()
        tasks = conn.execute(
            "SELECT obligation_id, state, created_at FROM obligations WHERE owner_id = ?"
            " AND created_at >= ? ORDER BY created_at",
            (ctx.owner_id, to_text(since)),
        ).fetchall()
        jobs = conn.execute(
            "SELECT job_id, state, run_at FROM jobs WHERE owner_id = ? AND state IN (?, ?)"
            " AND run_at >= ? ORDER BY run_at",
            (ctx.owner_id, "succeeded", "failed", to_text(since)),
        ).fetchall()
    for row in actions:
        marker, phrase = voice.ACTION_LOG.get(row["state"], (None, None))
        if marker is not None and phrase is not None:
            entries.append(
                LogEntry(from_text(row["updated_at"]), "action", marker, phrase, row["action_id"])
            )
    for row in tasks:
        marker, phrase = voice.TASK_LOG.get(row["state"], (Marker.DONE, "task created"))
        entries.append(
            LogEntry(from_text(row["created_at"]), "task", marker, phrase, row["obligation_id"])
        )
    for row in jobs:
        marker, phrase = voice.JOB_LOG[row["state"]]
        entries.append(LogEntry(from_text(row["run_at"]), "check", marker, phrase, ""))
    return entries


# --- onboarding sections (john onboard --non-interactive) ---------------------------------------


class SectionLike(Protocol):
    """D3.18's `SectionStatus`, as far as this package needs it."""

    @property
    def name(self) -> str: ...
    @property
    def done(self) -> bool: ...
    @property
    def detail(self) -> str: ...
    @property
    def next_action(self) -> str | None: ...
    @property
    def required(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class SectionRow:
    name: str
    title: str
    done: bool
    required: bool
    detail: str
    fix: tuple[str, ...]
    step: int | None = None  # "Step 6 of 8": the position among the numbered steps
    of: int | None = None
    consequence: str | None = None  # what John AI cannot do while the step is not done
    needs_keyboard: bool = False


@dataclass(frozen=True, slots=True)
class SectionsView:
    rows: tuple[SectionRow, ...]
    missing_required: int
    first_required: str | None  # the command of the first missing required section
    sees: Mapping[str, bool | int] | None = None


_KEYBOARD = {"telegram": "  (needs you at the keyboard)", "google": "  (needs you at the keyboard)"}


_CONSEQUENCE = {
    "model": "John AI cannot read your sources until the model answers",
    "sources": "John AI cannot see your mail, calendar or chats",
    "whatsapp": "John AI cannot see your chats",
    "web": "John AI cannot answer from web sites or search the web",
    "autostart": "John AI only notices things while it runs",
}
_NEEDS_KEYBOARD = frozenset(
    {"telegram", "google", "sources", "whatsapp", "web", "claude", "autostart", "settings"}
)


def build_sections_view(
    statuses: Sequence[SectionLike],
    *,
    numbered: Sequence[str] = (),
    sees: Mapping[str, bool | int] | None = None,
) -> SectionsView:
    rows: list[SectionRow] = []
    for status in statuses:
        if status.name == "next":
            continue
        title = voice.STEP_TITLES.get(status.name, status.name.capitalize())
        fix: tuple[str, ...] = ()
        if not status.done:
            fix = (f"`john onboard {status.name}`{_KEYBOARD.get(status.name, '')}",)
            if status.name == "model":
                fix = (
                    "Start the Ollama app, then run `john onboard model`"
                    if "reach" in status.detail or "running" in status.detail
                    else f"`john onboard {status.name}`",
                )
                if (status.next_action or "").startswith("john onboard claude"):
                    fix = (f"`{status.next_action}`",)  # the Claude API is the provider
        rows.append(
            SectionRow(
                status.name,
                title,
                status.done,
                status.required,
                safe_text(status.detail),
                fix,
                step=numbered.index(status.name) + 1 if status.name in numbered else None,
                of=len(numbered) if status.name in numbered else None,
                consequence=None if status.done else _CONSEQUENCE.get(status.name),
                needs_keyboard=not status.done and status.name in _NEEDS_KEYBOARD,
            )
        )
    missing = [r for r in rows if not r.done and r.required]
    return SectionsView(
        rows=tuple(rows),
        missing_required=len(missing),
        first_required=None if not missing else f"onboard {missing[0].name}",
        sees=sees,
    )


def sections_to_json(view: SectionsView) -> dict[str, object]:
    """Schema 1 only grows keys (spec 3.7): `sees` and, per section, `step`, `of`, `consequence`
    and `needs_keyboard`."""
    out: dict[str, object] = {
        "schema": 1,
        "complete": view.missing_required == 0,
        "missing_required": view.missing_required,
        "sections": [
            {
                "name": r.name,
                "title": r.title,
                "step": r.step,
                "of": r.of,
                "done": r.done,
                "required": r.required,
                "detail": r.detail,
                "consequence": r.consequence,
                "needs_keyboard": r.needs_keyboard,
                "fix": [plain_fix(line).strip() for line in r.fix],
            }
            for r in view.rows
        ],
    }
    if view.sees is not None:
        out["sees"] = dict(view.sees)
    return out


# --- helpers shared by screens -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Resolved:
    """Result of resolving what the owner typed to one ID."""

    full: str | None
    candidates: tuple[str, ...] = ()
    label: str = ""
    reason: Literal["ok", "none", "ambiguous", "too_short"] = "ok"


def resolve_prefix(typed: str, ids: Sequence[str]) -> Resolved:
    """A full ID, a short ID (`obl_3f2a9c`), a task handle (`#` and the start of the ID) or any
    unique prefix of at least six characters after the type prefix resolves to one full ID.
    Ambiguity is reported, never guessed."""
    typed = typed.strip()
    if typed in ids:
        return Resolved(typed)
    prefix, separator, rest = typed.partition("_")
    if typed.startswith("#"):  # the handle of D11.10: `#` and the start of the ID, no type prefix
        prefix, rest = "", typed[1:]
    elif not separator:
        prefix, rest = "", typed
    if len(rest) < MIN_PREFIX:
        return Resolved(None, reason="too_short")
    matches = [
        full
        for full in ids
        if (not prefix or full.startswith(prefix + "_"))
        and (full.partition("_")[2] or full).lower().startswith(rest.lower())
    ]
    if len(matches) == 1:
        return Resolved(matches[0])
    if not matches:
        return Resolved(None, reason="none")
    return Resolved(None, tuple(matches), reason="ambiguous")
