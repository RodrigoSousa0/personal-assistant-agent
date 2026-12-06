"""The follow-through trail (AD-38 section 2, slice H4a): everything John recorded about how one
task came to be and what happened to it, as one typed, read-only view model.

The trail joins, in the order John recorded them, the quoted message, the link and revision
history, the model runs that touched the task (with their role, calls and seconds), the steps,
reminders, proposed actions, approvals, dispatch attempts and receipts, and how the task closed.
It names the roles that keep no run record as gaps instead of inventing runs for them.

Rules this module keeps (the slice brief is the authority):

- Read only. No write, no cache, no "last viewed" mark, no model call. One read transaction.
- Owner scoped. Every query filters on `owner_id`; every text key (a run stage, a request key, a
  task reference, a cited reference) is matched exactly and only among this owner's rows. Prefixes
  are compared with `substr`, never `LIKE` (an ID holds `_`, a `LIKE` wildcard).
- Erasure is never undone. An erased or retracted source has no quote, even when another retained
  event shares its content hash (the body is read only for an event found retained, by that
  event's own hash). A redacted action is "content erased".
- No secret leaves a table: the SQL here selects no payload, preview, nonce or token hash, claim
  token, provider reference, run output or conversation text. `tests/policy/test_trail_boundaries`
  scans this file's SQL for those columns.
- Code tables read only code-written values (run labels, reason codes, key prefixes, template
  codes). Nothing here routes or checks the owner's or a source's words.

Where importing the owner of a constant would pull model code into the read path, the constant is
copied here and `tests/unit/test_trail_tables.py` pins it equal to the owner's.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import ClassVar

from pa.core.ids import OwnerId
from pa.core.models import (
    ERASED_STEP_LABEL,
    OWNER_COMMAND_PROVIDER_PREFIX,
    ActionState,
    ApprovalMode,
    CapabilityId,
    EvidenceRef,
    LinkAuthor,
    LinkIntent,
    LinkOutcome,
    ObligationState,
    OwnerInterface,
    RunStatus,
    StepKind,
    StepOrigin,
    StepState,
    TemporalAnchor,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import PaError
from pa.db.codec import from_text, opt_from_text
from pa.db.obligation_steps import StepRepository
from pa.db.obligations import ObligationRepository, origin_of
from pa.db.runs import episode_id_for_key
from pa.db.store import Store
from pa.ingest.retraction import RETRACTION_REASON
from pa.memory.conversation import interface_of
from pa.memory.evidence import require_owner_channel, validate_evidence
from pa.obligations.reminders import FOLLOW_UP_KEY_PREFIX, REMIND_KEY_PREFIX, SNOOZE_KEY_PREFIX
from pa.obligations.service import OWNER_DONE_RECEIPT_PREFIX, SYSTEM_CLOSE_REASONS, is_open

# --- caps (decision D6) -------------------------------------------------------------------------

MAX_TRAIL_READ = 500  # rows read per table, newest first
MAX_TRAIL_ENTRIES = 400  # entries in the view model
TRAIL_HEAD = 10  # of those, the oldest kept when the cap bites; the rest are the newest
MAX_QUOTE_CHARS = 200
HASH_SHOWN = 12  # hex digits of a payload hash that are shown
# A provider timestamp outside this band is shown as "time out of range" and never converted.
TIME_YEARS = range(1970, 2201)

# --- code tables ----------------------------------------------------------------------------------

# Copied from `pa.ops.prepare`, `pa.agents.planner`, `pa.agents.handoff` and
# `pa.ingest.triage_prompt`, which pull model code in; the unit test pins every copy.
PREPARE_LABEL = "prepare-v1"
PLAN_LABEL = "plan-v1"
TRIAGE_LABEL_PREFIX = "triage-"
MAX_PREPARE_ATTEMPTS = 3
_RETRY_STAGE = "prepare-retry"
_RESEARCH_STAGE = "research-retry"
_REQUEST_KEY_CHARS = 90

# The role of a run, from its label. Any other label has no role and is rendered "a model run".
RUN_LABEL_ROLES: dict[str, str] = {PREPARE_LABEL: "specialist", PLAN_LABEL: "planner"}
TRIAGE_ROLE = "triage"

# `RoleName` values of the roles that keep no run record (AD-38): chat answers, owner facts, the
# skill learner and the briefing. Present on every trail, whether or not the role touched the task.
GAP_ROLES = ("chat", "owner_facts", "skill_learner", "briefer")
NO_RUN_RECORD = "no_run_record"
# Facts no table keeps: who wrote a link (migration 041 was not adopted, decision D2), a step's
# earlier states (AD-37 1.3), and the interface an owner edit came from (decision D1).
NOT_RECORDED = ("link_author", "step_history", "edit_interface")

# The template code of a `notify_owner` action to the kind of notice it was. A code not listed
# has no kind (None), never a guess.
NOTICE_KINDS: dict[str, str] = {
    "reminder": "reminder",
    "reminder_digest": "reminder_digest",
    "briefing_item": "follow_up",
    "briefing": "briefing",
    "next_step": "next_step",
    "new_task": "new_task",
    "new_task_overflow": "new_task",
    "prepared": "prepared",
    "approval_request": "approval_request",
}


class EntryKind(StrEnum):
    SOURCE = "source"
    LINK = "link"
    REVISION = "revision"
    REDACTION = "redaction"
    RUN = "run"
    PREPARATION = "preparation"
    STEP = "step"
    REMINDER = "reminder"
    ACTION = "action"
    DECISION = "decision"
    DISPATCH = "dispatch"
    RECEIPT = "receipt"
    CLOSURE = "closure"
    CHAT_REPLY = "chat_reply"


# The order of kinds that share an instant.
_RANK = {kind: index for index, kind in enumerate(EntryKind)}


class TextState(StrEnum):
    """What can be said about a source's words, from stored facts only (design 3)."""

    KEPT = "kept"
    ERASED = "erased"
    RETRACTED = "retracted"
    SOURCE_REMOVED = "source_removed"
    DROPPED = "dropped"
    UNQUOTABLE = "unquotable"


class Actor(StrEnum):
    OWNER = "owner"
    SWEEP = "sweep"
    RECEIPT = "receipt"
    SOURCE = "source"
    UNKNOWN = "unknown"


class ClosureHow(StrEnum):
    RECEIPT = "receipt"
    OWNER = "owner"
    SWEEP = "sweep"
    SOURCE = "source"
    UNREADABLE = "unreadable"


class ReminderKind(StrEnum):
    DERIVED = "derived"
    SNOOZE = "snooze"
    REMIND = "remind"
    FOLLOW_UP = "follow_up"


class ReminderState(StrEnum):
    PENDING = "pending"
    DONE = "done"
    CANCELLED = "cancelled"
    HELD = "held"


class DecisionHow(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"
    REISSUED = "reissued"
    AUTOMATIC = "automatic"
    DIRECT = "direct"


# The app's reminder states (`appserver.views._REMINDER_STATES`), written once more here because
# the app module is a different layer.
_REMINDER_STATES = {
    "pending": ReminderState.PENDING,
    "leased": ReminderState.PENDING,
    "succeeded": ReminderState.DONE,
    "cancelled": ReminderState.CANCELLED,
    "failed": ReminderState.HELD,
}
_TOKEN_HOW = {
    "approved": DecisionHow.CONFIRMED,
    "declined": DecisionHow.DECLINED,
    "expired": DecisionHow.EXPIRED,
    "superseded": DecisionHow.SUPERSEDED,
}


def role_of_label(run_label: str) -> str | None:
    """The role a run label stands for: the triage family by prefix, two labels by table, else
    None (a run with an unknown label is "a model run", never given a guessed role)."""
    if run_label.startswith(TRIAGE_LABEL_PREFIX):
        return TRIAGE_ROLE
    return RUN_LABEL_ROLES.get(run_label)


def actor_of(reason: str, window_id: str | None) -> Actor:
    """Who a revision came from, from code values only (design 4). The owner's reasons start
    with `owner_` (the rule `_owner_engaged` already uses); a window or the retraction reason
    means a message did it; anything else is not guessed."""
    if reason.startswith("owner_"):
        return Actor.OWNER
    if reason in SYSTEM_CLOSE_REASONS:
        return Actor.SWEEP
    if reason == "receipt_verified":
        return Actor.RECEIPT
    if window_id is not None or reason == RETRACTION_REASON:
        return Actor.SOURCE
    return Actor.UNKNOWN


def cancel_how(reason: str, window_id: str | None) -> ClosureHow:
    """Who cancelled a task. A contact's cancel is never shown as the owner's."""
    if reason == "owner_dismissed":
        return ClosureHow.OWNER
    if reason in SYSTEM_CLOSE_REASONS:
        return ClosureHow.SWEEP
    if window_id is not None or reason == RETRACTION_REASON:
        return ClosureHow.SOURCE
    return ClosureHow.UNREADABLE


def reminder_kind(dedupe_key: str) -> ReminderKind:
    """What a reminder job is, from the prefix its owner wrote into its key."""
    if dedupe_key.startswith(SNOOZE_KEY_PREFIX):
        return ReminderKind.SNOOZE
    if dedupe_key.startswith(REMIND_KEY_PREFIX):
        return ReminderKind.REMIND
    if dedupe_key.startswith(FOLLOW_UP_KEY_PREFIX):
        return ReminderKind.FOLLOW_UP
    return ReminderKind.DERIVED


def request_key(obligation_id: str, revision: int, attempt: int) -> str:
    """The key of one preparation attempt (`pa.agents.handoff.request_key`, which a test pins):
    the attempt suffix is never truncated."""
    return f"prep-{obligation_id}-r{revision}"[:_REQUEST_KEY_CHARS] + f"-a{attempt}"


def plan_stage(obligation_id: str, revision: int) -> str:
    """The stage of the one run a revision's planner gets (`pa.agents.planner.plan_stage`)."""
    return f"plan:{obligation_id}:{revision}"


def abbreviate_hash(value: str) -> str:
    """`sha256:` and the first 12 hex digits, then an ellipsis: never the whole hash."""
    prefix, _, digits = value.partition(":")
    return f"{prefix}:{digits[:HASH_SHOWN]}…" if digits else f"{value[:HASH_SHOWN]}…"


def displayable(value: datetime | date | None) -> bool:
    """Whether a time can be converted and shown. A provider value at year 9999 must not raise
    `OverflowError` in `/why` (lessons: range-check every untrusted date before arithmetic)."""
    if value is None:
        return False
    if isinstance(value, datetime) and value.tzinfo is None:
        return False
    return value.year in TIME_YEARS


def clean_quote(text: str, limit: int = MAX_QUOTE_CHARS) -> str:
    """One line of printable text clipped to `limit`: the rule of `commands.clean_line`, copied
    because the Telegram module imports this one (a test pins the two equal)."""
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    cleaned = " ".join("".join(kept).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


# --- records --------------------------------------------------------------------------------------
#
# Every record has `at` (an aware UTC instant: when John recorded it, which gives the order) and
# `ident`, an internal tie-break that is never rendered. Fields are code values, counts, times and
# the IDs the owner can act on. Outside words appear only in `quote` and `label`.


@dataclass(frozen=True, slots=True)
class SourceEntry:
    kind: ClassVar[EntryKind] = EntryKind.SOURCE
    at: datetime
    ident: str
    sent: datetime | date | None
    source_zone: str | None
    provider: str
    interface: OwnerInterface | None
    from_owner_account: bool
    forwarded: bool
    event_kind: str
    text: TextState
    quote: str | None
    added_in: int | None


@dataclass(frozen=True, slots=True)
class LinkEntry:
    kind: ClassVar[EntryKind] = EntryKind.LINK
    at: datetime
    ident: str
    intent: LinkIntent
    outcome: LinkOutcome
    revision: int | None
    author: LinkAuthor | None  # None: not recorded (decision D2)


@dataclass(frozen=True, slots=True)
class RevisionEntry:
    kind: ClassVar[EntryKind] = EntryKind.REVISION
    at: datetime
    ident: str
    revision: int
    from_state: ObligationState | None
    to_state: ObligationState
    reason: str
    actor: Actor
    from_message: bool
    evidence_added: int


@dataclass(frozen=True, slots=True)
class RedactionEntry:
    kind: ClassVar[EntryKind] = EntryKind.REDACTION
    at: datetime
    ident: str
    revision: int
    cause: str = "source_erased"


@dataclass(frozen=True, slots=True)
class RunBudget:
    calls_used: int
    max_calls: int
    active_seconds_used: int
    max_active_seconds: int


@dataclass(frozen=True, slots=True)
class RunEntry:
    kind: ClassVar[EntryKind] = EntryKind.RUN
    at: datetime
    ident: str
    role: str | None
    label: str
    model_id: str
    status: RunStatus
    failure: str | None
    model_calls: int
    seconds: int
    revision: int | None
    attempt: int | None
    budget: RunBudget | None


@dataclass(frozen=True, slots=True)
class PreparationEntry:
    kind: ClassVar[EntryKind] = EntryKind.PREPARATION
    at: datetime
    ident: str
    revision: int
    state: str  # `ready` or `invalidated`


@dataclass(frozen=True, slots=True)
class StepEntry:
    kind: ClassVar[EntryKind] = EntryKind.STEP
    at: datetime
    ident: str
    ordinal: int
    step_kind: StepKind
    origin: StepOrigin
    state: StepState
    label: str | None
    label_erased: bool
    added_in: int
    changed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReminderEntry:
    kind: ClassVar[EntryKind] = EntryKind.REMINDER
    at: datetime
    ident: str
    reminder: ReminderKind
    run_at: datetime
    state: ReminderState
    revision: int


@dataclass(frozen=True, slots=True)
class ActionEntry:
    kind: ClassVar[EntryKind] = EntryKind.ACTION
    at: datetime
    ident: str
    action_id: str
    capability: CapabilityId
    notice: str | None
    origin: str
    approval_mode: ApprovalMode
    state: ActionState
    payload_hash: str | None  # abbreviated; None once the action's content is erased
    revision: int | None
    redacted: bool
    cancel_reason: str | None
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DecisionEntry:
    kind: ClassVar[EntryKind] = EntryKind.DECISION
    at: datetime
    ident: str
    action_id: str
    how: DecisionHow
    channel: TrustedChannel | None
    for_this_payload: bool | None


@dataclass(frozen=True, slots=True)
class DispatchEntry:
    kind: ClassVar[EntryKind] = EntryKind.DISPATCH
    at: datetime
    ident: str
    action_id: str
    attempt: int
    outcome: str | None  # confirmed, known_not_sent, unknown; None while in flight
    failure: str | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReceiptEntry:
    kind: ClassVar[EntryKind] = EntryKind.RECEIPT
    at: datetime
    ident: str
    action_id: str
    capability: CapabilityId
    phase: str
    origin: str
    verifier: str


@dataclass(frozen=True, slots=True)
class ClosureEntry:
    kind: ClassVar[EntryKind] = EntryKind.CLOSURE
    at: datetime
    ident: str
    state: ObligationState  # closed or cancelled
    how: ClosureHow
    action_id: str | None
    capability: CapabilityId | None
    phase: str | None


@dataclass(frozen=True, slots=True)
class ChatReplyEntry:
    kind: ClassVar[EntryKind] = EntryKind.CHAT_REPLY
    at: datetime
    ident: str
    interface: OwnerInterface


TrailEntry = (
    SourceEntry
    | LinkEntry
    | RevisionEntry
    | RedactionEntry
    | RunEntry
    | PreparationEntry
    | StepEntry
    | ReminderEntry
    | ActionEntry
    | DecisionEntry
    | DispatchEntry
    | ReceiptEntry
    | ClosureEntry
    | ChatReplyEntry
)


@dataclass(frozen=True, slots=True)
class Gap:
    role: str
    reason: str = NO_RUN_RECORD


@dataclass(frozen=True, slots=True)
class Trail:
    obligation_id: str
    state: ObligationState
    kind: str
    origin: str  # `source` or `owner`
    revision: int
    titles_hidden: bool
    entries: tuple[TrailEntry, ...]
    # Entries the builder left out: those over `MAX_TRAIL_ENTRIES`, plus rows past a table's read
    # cap. A lower bound when `complete` is False.
    omitted: int
    complete: bool
    gaps: tuple[Gap, ...] = field(default_factory=lambda: tuple(Gap(r) for r in GAP_ROLES))
    not_recorded: tuple[str, ...] = NOT_RECORDED
    # The closure predicate the task waits for (`ClosurePredicate` value) while it is open.
    awaiting: str | None = None


# --- the builder ---------------------------------------------------------------------------------


@dataclass(slots=True)
class _Read:
    """What one build has read and left unread."""

    cap: int
    unread: int = 0
    complete: bool = True

    def at_least(self, missing: int) -> None:
        """Mark the build incomplete with at least `missing` unread, without adding to what a
        table already counted: the same revisions can be missed by two reads."""
        self.unread = max(self.unread, missing)
        self.complete = False

    def short(self, missing: int) -> None:
        self.unread += max(missing, 1)
        self.complete = False


def build_trail(
    store: Store,
    ctx: TrustedContext,
    obligation_id: str,
    now: datetime,
    *,
    minimal: bool,
    read_cap: int = MAX_TRAIL_READ,
    max_entries: int = MAX_TRAIL_ENTRIES,
) -> Trail | None:
    """The trail of one obligation, or None when it is unknown or another owner's.

    A `WORKER` context gets `permission_denied`: no background role reads the trail. `now` is
    accepted so every renderer takes the same pair of arguments; the builder does not use it.
    """
    del now
    require_owner_channel(ctx)
    owner = ctx.owner_id
    read = _Read(cap=read_cap)
    with store.db.reader() as conn:
        conn.execute("BEGIN")  # one snapshot for every table below
        obligation = ObligationRepository.get(conn, owner, obligation_id)
        if obligation is None:
            return None
        entries: list[TrailEntry] = []
        events = _events(conn, owner, obligation_id, read)
        links = _links(conn, owner, obligation_id, read)
        windows = {str(r["window_id"]) for r in links} | {
            str(r["window_id"]) for r in events if r["window_id"] is not None
        }
        entries += _revision_entries(events)
        entries += _link_entries(links)
        entries += _redactions(conn, owner, obligation_id, read)
        entries += _sources(conn, ctx, obligation.evidence, events, read, minimal)
        entries += _runs(conn, owner, obligation_id, obligation.revision, windows, read)
        entries += _preparations(conn, owner, obligation_id, read)
        entries += _steps(conn, owner, obligation_id, minimal)
        entries += _reminders(conn, owner, obligation_id, read)
        action_entries, action_rows = _actions(conn, owner, obligation_id, read)
        entries += action_entries
        entries += _action_records(conn, owner, action_rows, read)
        entries += _closure(conn, owner, obligation.state, obligation.receipt_id, events)
        entries += _chat_replies(conn, owner, obligation_id, read)
    ordered = sorted(entries, key=lambda e: (e.at, _RANK[e.kind], e.ident))
    cut = max(len(ordered) - max_entries, 0)
    if cut:
        head = min(TRAIL_HEAD, max_entries)
        ordered = ordered[:head] + ordered[head + cut :]
    return Trail(
        obligation_id=obligation.obligation_id,
        state=obligation.state,
        kind=obligation.kind.value,
        origin=origin_of(obligation),
        revision=obligation.revision,
        titles_hidden=minimal,
        entries=tuple(ordered),
        omitted=cut + read.unread,
        complete=read.complete,
        awaiting=obligation.closure.value if is_open(obligation.state) else None,
    )


def _capped(
    conn: sqlite3.Connection,
    read: _Read,
    select_sql: str,
    count_sql: str,
    params: tuple[object, ...],
) -> list[sqlite3.Row]:
    """The newest `read.cap` rows of a table (`select_sql` orders newest first). A table that has
    more marks the build incomplete and counts what was left."""
    rows = conn.execute(select_sql + " LIMIT ?", (*params, read.cap + 1)).fetchall()
    if len(rows) > read.cap:
        rows = rows[: read.cap]
        total = int(conn.execute(count_sql, params).fetchone()[0])
        read.short(total - read.cap)
    return rows


def _events(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[sqlite3.Row]:
    """The revisions, newest first. The first revision is always read."""
    where = " FROM obligation_events WHERE owner_id = ? AND obligation_id = ?"
    columns = "SELECT revision, from_state, to_state, reason, window_id, evidence_json, recorded_at"
    params = (owner, obligation_id)
    total = int(conn.execute("SELECT COUNT(*)" + where, params).fetchone()[0])
    if total <= read.cap:
        return conn.execute(columns + where + " ORDER BY revision DESC", params).fetchall()
    newest = conn.execute(
        columns + where + " ORDER BY revision DESC LIMIT ?", (*params, read.cap - 1)
    ).fetchall()
    first = conn.execute(columns + where + " AND revision = 1", params).fetchall()
    read.short(total - read.cap)
    return [*newest, *(r for r in first if all(r["revision"] != n["revision"] for n in newest))]


def _revision_entries(events: list[sqlite3.Row]) -> list[TrailEntry]:
    out: list[TrailEntry] = []
    for row in events:
        reason = str(row["reason"])
        window = row["window_id"]
        out.append(
            RevisionEntry(
                at=from_text(row["recorded_at"]),
                ident=f"{int(row['revision']):09d}",
                revision=int(row["revision"]),
                from_state=None
                if row["from_state"] is None
                else ObligationState(row["from_state"]),
                to_state=ObligationState(row["to_state"]),
                reason=reason,
                actor=actor_of(reason, window),
                from_message=window is not None,
                evidence_added=len(_evidence_ids(row["evidence_json"])),
            )
        )
    return out


def _evidence_ids(evidence_json: str) -> list[str]:
    try:
        refs = json.loads(evidence_json)
    except ValueError:
        return []
    if not isinstance(refs, list):
        return []
    return [str(ref["source_event_id"]) for ref in refs if isinstance(ref, dict)]


def _links(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[sqlite3.Row]:
    where = " FROM obligation_links WHERE owner_id = ? AND obligation_id = ?"
    return _capped(
        conn,
        read,
        "SELECT window_id, intent, outcome, revision, recorded_at"
        + where
        + " ORDER BY recorded_at DESC, window_id DESC",
        "SELECT COUNT(*)" + where,
        (owner, obligation_id),
    )


def _link_entries(links: list[sqlite3.Row]) -> list[TrailEntry]:
    return [
        LinkEntry(
            at=from_text(row["recorded_at"]),
            ident=str(row["window_id"]),
            intent=LinkIntent(row["intent"]),
            outcome=LinkOutcome(row["outcome"]),
            revision=row["revision"],
            author=None,  # the link author is not stored (decision D2)
        )
        for row in links
    ]


def _redactions(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[TrailEntry]:
    where = " FROM obligation_redactions WHERE owner_id = ? AND obligation_id = ?"
    rows = _capped(
        conn,
        read,
        "SELECT obligation_revision, source_event_id, recorded_at"
        + where
        + " ORDER BY recorded_at DESC, source_event_id DESC",
        "SELECT COUNT(*)" + where,
        (owner, obligation_id),
    )
    return [
        RedactionEntry(
            at=from_text(r["recorded_at"]),
            ident=str(r["source_event_id"]),
            revision=int(r["obligation_revision"]),
        )
        for r in rows
    ]


# One query for every cited event: retention, retraction, connection state and whether a body row
# exists are stored facts. The body itself is not selected here (see `_quote`).
_SOURCE_SQL = (
    "SELECT e.event_id, e.provider_id, e.event_kind, e.from_me, e.forwarded, e.retention,"
    " e.observed_at, e.anchor_json, e.resource_id, e.content_hash, c.provider,"
    " c.state AS connection_state,"
    " EXISTS (SELECT 1 FROM source_bodies b WHERE b.owner_id = e.owner_id"
    "  AND b.content_hash = e.content_hash AND e.body_ref IS NOT 'dropped') AS has_body,"
    " EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
    "  AND r.event_id = e.event_id) AS retracted"
    " FROM source_events e JOIN connections c ON c.owner_id = e.owner_id"
    "  AND c.connection_id = e.connection_id"
    " WHERE e.owner_id = ? AND e.event_id IN (SELECT value FROM json_each(?))"
)


def _sources(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    evidence: tuple[EvidenceRef, ...],
    events: list[sqlite3.Row],
    read: _Read,
    minimal: bool,
) -> list[TrailEntry]:
    first_ref: dict[str, EvidenceRef] = {}
    for ref in evidence:
        first_ref.setdefault(str(ref.source_event_id), ref)
    wanted = list(first_ref)
    if len(wanted) > read.cap:
        # The first evidence ref is always read; the newest fill the rest.
        read.short(len(wanted) - read.cap)
        wanted = [wanted[0], *wanted[-(read.cap - 1) :]] if read.cap > 1 else wanted[:1]
    added: dict[str, int] = {}
    for row in sorted(events, key=lambda r: int(r["revision"])):
        for event_id in _evidence_ids(row["evidence_json"]):
            added.setdefault(event_id, int(row["revision"]))
    found = {
        str(r["event_id"]): r
        for r in conn.execute(_SOURCE_SQL, (ctx.owner_id, json.dumps(wanted))).fetchall()
    }
    out: list[TrailEntry] = []
    for event_id in wanted:
        ref = first_ref[event_id]
        row = found.get(event_id)
        if row is None:
            # A citation this owner cannot read: shown, never guessed and never quoted.
            out.append(
                SourceEntry(
                    at=ref.observed_at,
                    ident=event_id,
                    sent=None,
                    source_zone=None,
                    provider="source",
                    interface=None,
                    from_owner_account=False,
                    forwarded=False,
                    event_kind="message",
                    text=TextState.UNQUOTABLE,
                    quote=None,
                    added_in=added.get(event_id),
                )
            )
            continue
        text, quote = _text_state(conn, ctx, ref, row, minimal)
        anchor = TemporalAnchor.model_validate_json(row["anchor_json"])
        sent = _anchor_time(anchor)
        out.append(
            SourceEntry(
                at=from_text(row["observed_at"]),
                ident=event_id,
                sent=sent,
                source_zone=anchor.zone,
                provider=str(row["provider"]),
                interface=interface_of(str(row["resource_id"]))
                if str(row["provider_id"]).startswith(OWNER_COMMAND_PROVIDER_PREFIX)
                else None,
                from_owner_account=bool(row["from_me"]),
                forwarded=bool(row["forwarded"]),
                event_kind=str(row["event_kind"]),
                text=text,
                quote=quote,
                added_in=added.get(event_id),
            )
        )
    return out


def _anchor_time(anchor: TemporalAnchor) -> datetime | date | None:
    """When the author sent it: the instant, the day, or None for an unknown anchor."""
    return anchor.at if anchor.at is not None else anchor.day


def _text_state(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    ref: EvidenceRef,
    row: sqlite3.Row,
    minimal: bool,
) -> tuple[TextState, str | None]:
    """Decided in this order, from stored facts: erased, retracted, source removed, dropped,
    unquotable, kept. Only `kept` ever has a quote (design 3)."""
    if row["retention"] == "erased":
        return TextState.ERASED, None
    if row["retracted"]:
        return TextState.RETRACTED, None
    if row["connection_state"] in ("revoked", "forgotten"):
        return TextState.SOURCE_REMOVED, None
    if not row["has_body"]:
        return TextState.DROPPED, None
    if minimal:
        # Stored facts only: a minimal build reads no body and runs no evidence check.
        return TextState.KEPT, None
    try:
        event, _ = validate_evidence(conn, ctx, ref, publishing=False)
        body = conn.execute(
            "SELECT b.body FROM source_events e JOIN source_bodies b"
            " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
            " WHERE e.owner_id = ? AND e.event_id = ? AND e.body_ref IS NOT 'dropped'",
            (ctx.owner_id, event.event_id),
        ).fetchone()
        if body is None:
            return TextState.DROPPED, None
        span = ref.quote(body["body"])
    except PaError:
        return TextState.UNQUOTABLE, None
    return TextState.KEPT, clean_quote(span)


# --- runs -----------------------------------------------------------------------------------------

_RUN_COLUMNS = (
    "SELECT r.run_id, r.status, r.prompt_version, r.model_id, r.model_calls, r.started_at,"
    " r.ended_at, r.failure_category, r.failure_stage, r.episode_id, e.calls_used,"
    " e.max_calls, e.active_ms_used, e.max_active_ms"
    " FROM runs r LEFT JOIN episodes e ON e.owner_id = r.owner_id AND e.episode_id = r.episode_id"
)
_RUN_ORDER = " ORDER BY r.started_at DESC, r.run_id DESC"
_RUN_COUNT = (
    "SELECT COUNT(*) FROM runs r LEFT JOIN episodes e ON e.owner_id = r.owner_id"
    " AND e.episode_id = r.episode_id"
)


def _digits(text: str) -> int | None:
    """An ASCII number from a key's tail, or None: a key that is not exactly this shape is not
    this task's."""
    return int(text) if text.isascii() and text.isdigit() else None


def _runs(
    conn: sqlite3.Connection,
    owner: str,
    obligation_id: str,
    revision: int,
    windows: set[str],
    read: _Read,
) -> list[TrailEntry]:
    runs: dict[str, tuple[sqlite3.Row, int | None, int | None]] = {}

    def fetch(where: str, params: tuple[object, ...]) -> list[sqlite3.Row]:
        return _capped(
            conn,
            read,
            _RUN_COLUMNS + " WHERE r.owner_id = ? AND " + where + _RUN_ORDER,
            _RUN_COUNT + " WHERE r.owner_id = ? AND " + where,
            (owner, *params),
        )

    # Triage: a run of one of this task's linked windows, in the triage label family. A digest
    # run of the same window is about the chat, not the task, so it is not selected.
    if windows:
        for row in fetch(
            "r.window_id IN (SELECT value FROM json_each(?))"
            " AND substr(r.prompt_version, 1, ?) = ?",
            (json.dumps(sorted(windows)), len(TRIAGE_LABEL_PREFIX), TRIAGE_LABEL_PREFIX),
        ):
            runs[str(row["run_id"])] = (row, None, None)
    # Preparation attempts run in the episode of their request key; a completed run has no stage.
    attempts = _attempt_episodes(conn, owner, obligation_id, revision, read)
    if attempts:
        for row in fetch(
            "r.prompt_version = ? AND r.episode_id IN (SELECT value FROM json_each(?))",
            (PREPARE_LABEL, json.dumps(sorted(attempts))),
        ):
            rev, attempt = attempts[str(row["episode_id"])]
            runs[str(row["run_id"])] = (row, rev, attempt)
    # Failed, stale and research attempts also carry a stage naming the task and revision.
    stages = (
        f"prepare:{obligation_id}:",
        f"{_RETRY_STAGE}:{obligation_id}:",
        f"{_RESEARCH_STAGE}:{obligation_id}:",
    )
    for row in fetch(
        "r.prompt_version = ? AND (substr(r.failure_stage, 1, ?) = ?"
        " OR substr(r.failure_stage, 1, ?) = ? OR substr(r.failure_stage, 1, ?) = ?)",
        (
            PREPARE_LABEL,
            *(item for stage in stages for item in (len(stage), stage)),
        ),
    ):
        parsed = _prepare_stage(str(row["failure_stage"]), obligation_id)
        if parsed is not None:
            runs[str(row["run_id"])] = (row, *parsed)
    # Planner: one run per revision and outcome, stage exactly `plan:<obligation>:<revision>`.
    plan_prefix = f"plan:{obligation_id}:"
    for row in fetch(
        "r.prompt_version = ? AND substr(r.failure_stage, 1, ?) = ?",
        (PLAN_LABEL, len(plan_prefix), plan_prefix),
    ):
        stage = str(row["failure_stage"])
        rev = _digits(stage[len(plan_prefix) :])
        if rev is not None and plan_stage(obligation_id, rev) == stage:
            runs[str(row["run_id"])] = (row, rev, None)
    out: list[TrailEntry] = []
    for run_id, (row, rev, attempt) in runs.items():
        budget = None
        if row["calls_used"] is not None:
            budget = RunBudget(
                calls_used=int(row["calls_used"]),
                max_calls=int(row["max_calls"]),
                active_seconds_used=int(row["active_ms_used"]) // 1000,
                max_active_seconds=int(row["max_active_ms"]) // 1000,
            )
        started, ended = from_text(row["started_at"]), from_text(row["ended_at"])
        label = str(row["prompt_version"])
        out.append(
            RunEntry(
                at=started,
                ident=run_id,
                role=role_of_label(label),
                label=label,
                model_id=str(row["model_id"]),
                status=RunStatus(row["status"]),
                failure=row["failure_category"],
                model_calls=int(row["model_calls"]),
                seconds=max(round((ended - started).total_seconds()), 0),
                revision=rev,
                attempt=attempt,
                budget=budget,
            )
        )
    return out


def _attempt_episodes(
    conn: sqlite3.Connection, owner: str, obligation_id: str, revision: int, read: _Read
) -> dict[str, tuple[int, int]]:
    """Episode ID to (revision, attempt) for the preparation attempts of this task. Two sources,
    unioned: the specialist claims whose key starts with this task's key, and the episodes every
    possible key of every revision would have (a failed attempt keeps no claim)."""
    episodes: dict[str, tuple[int, int]] = {}
    first_revision = max(revision - read.cap + 1, 1)
    if first_revision > 1:
        # The older revisions' attempts are not looked for: say so instead of claiming all.
        read.at_least(first_revision - 1)
    for rev in range(first_revision, revision + 1):
        for attempt in range(1, MAX_PREPARE_ATTEMPTS + 2):
            key = request_key(obligation_id, rev, attempt)
            episodes[str(episode_id_for_key(key))] = (rev, attempt)
    prefix = f"prep-{obligation_id}-r"
    where = " FROM specialist_runs WHERE owner_id = ? AND substr(request_key, 1, ?) = ?"
    for row in _capped(
        conn,
        read,
        "SELECT request_key, episode_id" + where + " ORDER BY request_key DESC",
        "SELECT COUNT(*)" + where,
        (owner, len(prefix), prefix),
    ):
        parsed = _claim_key(str(row["request_key"]), obligation_id)
        if parsed is not None:
            episodes[str(row["episode_id"])] = parsed
    return episodes


def _claim_key(key: str, obligation_id: str) -> tuple[int, int] | None:
    """(revision, attempt) of a claim key that is exactly this task's, else None."""
    tail = key[len(f"prep-{obligation_id}-r") :]
    revision_text, _, attempt_text = tail.partition("-a")
    revision, attempt = _digits(revision_text), _digits(attempt_text)
    if revision is None or attempt is None:
        return None
    return (revision, attempt) if request_key(obligation_id, revision, attempt) == key else None


def _prepare_stage(stage: str, obligation_id: str) -> tuple[int | None, int | None] | None:
    """(revision, attempt) of a preparation stage that names exactly this task, else None."""
    head = f"prepare:{obligation_id}:"
    if stage.startswith(head):
        revision = _digits(stage[len(head) :])
        return (revision, None) if revision is not None else None
    for name in (_RETRY_STAGE, _RESEARCH_STAGE):
        head = f"{name}:{obligation_id}:"
        if stage.startswith(head):
            revision_text, _, attempt_text = stage[len(head) :].partition(":")
            revision, attempt = _digits(revision_text), _digits(attempt_text)
            if revision is not None and attempt is not None:
                return revision, attempt
    return None


# --- preparations, steps, reminders ----------------------------------------------------------


def _preparations(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[TrailEntry]:
    where = " FROM preparations WHERE owner_id = ? AND obligation_id = ?"
    rows = _capped(
        conn,
        read,
        "SELECT proposal_id, obligation_revision, state, created_at"
        + where
        + " ORDER BY created_at DESC, proposal_id DESC",
        "SELECT COUNT(*)" + where,
        (owner, obligation_id),
    )
    return [
        PreparationEntry(
            at=from_text(r["created_at"]),
            ident=str(r["proposal_id"]),
            revision=int(r["obligation_revision"]),
            state=str(r["state"]),
        )
        for r in rows
    ]


def _steps(
    conn: sqlite3.Connection, owner: str, obligation_id: str, minimal: bool
) -> list[TrailEntry]:
    out: list[TrailEntry] = []
    for step in StepRepository.steps(conn, OwnerId(owner), obligation_id):  # at most 20
        erased = step.label == ERASED_STEP_LABEL
        out.append(
            StepEntry(
                at=step.created_at,
                ident=f"{step.ordinal:03d}",
                ordinal=step.ordinal,
                step_kind=step.kind,
                origin=step.origin,
                state=step.state,
                label=None if erased or minimal else clean_quote(step.label or ""),
                label_erased=erased,
                added_in=step.obligation_revision,
                changed_at=step.updated_at if step.updated_at > step.created_at else None,
            )
        )
    return out


def _reminders(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[TrailEntry]:
    where = " FROM jobs WHERE owner_id = ? AND obligation_id = ? AND kind = 'obligation_reminder'"
    rows = _capped(
        conn,
        read,
        "SELECT job_id, dedupe_key, run_at, state, obligation_revision, created_at"
        + where
        + " ORDER BY created_at DESC, job_id DESC",
        "SELECT COUNT(*)" + where,
        (owner, obligation_id),
    )
    return [
        ReminderEntry(
            at=from_text(r["created_at"]),
            ident=str(r["job_id"]),
            reminder=reminder_kind(str(r["dedupe_key"])),
            run_at=from_text(r["run_at"]),
            state=_REMINDER_STATES.get(str(r["state"]), ReminderState.HELD),
            revision=int(r["obligation_revision"]),
        )
        for r in rows
    ]


# --- the effects ledger ---------------------------------------------------------------------------


def _actions(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> tuple[list[TrailEntry], list[sqlite3.Row]]:
    # `task_ref` names the task a notice is about, exactly; the pinned `obligation_id` is the
    # other link. Neither is matched with LIKE.
    where = " FROM actions WHERE owner_id = ? AND (obligation_id = ? OR task_ref = ?)"
    rows = _capped(
        conn,
        read,
        "SELECT action_id, capability, json_extract(payload_json, '$.arguments.template')"
        " AS template, origin, approval_mode, state, payload_hash, obligation_revision,"
        " redacted, cancel_reason, created_at, expires_at"
        + where
        + " ORDER BY created_at DESC, action_id DESC",
        "SELECT COUNT(*)" + where,
        (owner, obligation_id, obligation_id),
    )
    out: list[TrailEntry] = []
    for r in rows:
        redacted = bool(r["redacted"])
        capability = CapabilityId(r["capability"])
        template = r["template"]
        out.append(
            ActionEntry(
                at=from_text(r["created_at"]),
                ident=str(r["action_id"]),
                action_id=str(r["action_id"]),
                capability=capability,
                notice=None
                if redacted or capability is not CapabilityId.NOTIFY_OWNER
                else NOTICE_KINDS.get(str(template)),
                origin=str(r["origin"]),
                approval_mode=ApprovalMode(r["approval_mode"]),
                state=ActionState(r["state"]),
                payload_hash=None if redacted else abbreviate_hash(str(r["payload_hash"])),
                revision=r["obligation_revision"],
                redacted=redacted,
                cancel_reason=r["cancel_reason"],
                expires_at=from_text(r["expires_at"]),
            )
        )
    return out, rows


def _ledger(
    conn: sqlite3.Connection,
    read: _Read,
    owner: str,
    ids: str,
    table: str,
    columns: str,
    order: str,
    extra: str = "",
) -> list[sqlite3.Row]:
    """The newest rows of one ledger table for the task's actions. Table and column names are
    fixed strings written in this module; the IDs travel as one bound JSON array."""
    where = f"owner_id = ? AND action_id IN (SELECT value FROM json_each(?)){extra}"  # noqa: S608 - extra is a fixed string
    return _capped(
        conn,
        read,
        f"SELECT {columns} FROM {table} WHERE {where} ORDER BY {order}",  # noqa: S608 - fixed names
        f"SELECT COUNT(*) FROM {table} WHERE {where}",  # noqa: S608 - fixed names
        (owner, ids),
    )


def _action_records(
    conn: sqlite3.Connection, owner: str, action_rows: list[sqlite3.Row], read: _Read
) -> list[TrailEntry]:
    """Decisions, dispatch attempts and receipts of the task's actions. Each table is read for
    the actions already found, by owner and action ID, and selects no secret column."""
    if not action_rows:
        return []
    ids = json.dumps([str(r["action_id"]) for r in action_rows])
    by_id = {str(r["action_id"]): r for r in action_rows}
    out: list[TrailEntry] = []
    for r in action_rows:  # derived: these modes write no decision row
        mode = ApprovalMode(r["approval_mode"])
        if mode in (ApprovalMode.AUTOMATIC, ApprovalMode.DIRECT):
            how = DecisionHow.AUTOMATIC if mode is ApprovalMode.AUTOMATIC else DecisionHow.DIRECT
            out.append(
                DecisionEntry(
                    at=from_text(r["created_at"]),
                    ident=f"{r['action_id']}:0",
                    action_id=str(r["action_id"]),
                    how=how,
                    channel=None,
                    for_this_payload=None,
                )
            )
    for r in _ledger(
        conn,
        read,
        owner,
        ids,
        "approval_decisions",
        "action_id, decision, channel, payload_hash, received_at",
        "received_at DESC",
    ):
        own_hash = by_id[str(r["action_id"])]["payload_hash"]
        out.append(
            DecisionEntry(
                at=from_text(r["received_at"]),
                ident=f"{r['action_id']}:1",
                action_id=str(r["action_id"]),
                how=DecisionHow.APPROVED if r["decision"] == "approve" else DecisionHow.DENIED,
                channel=TrustedChannel(r["channel"]),
                for_this_payload=None
                if r["payload_hash"] is None
                else r["payload_hash"] == own_hash,
            )
        )
    for r in _ledger(
        conn,
        read,
        owner,
        ids,
        "confirmation_tokens",
        "action_id, channel, payload_hash, issued_at, consumed_at, outcome",
        "consumed_at DESC",
        " AND outcome IS NOT NULL",
    ):
        own_hash = by_id[str(r["action_id"])]["payload_hash"]
        out.append(
            DecisionEntry(
                at=from_text(r["consumed_at"]),
                ident=f"{r['action_id']}:2:{r['issued_at']}",
                action_id=str(r["action_id"]),
                how=_TOKEN_HOW[str(r["outcome"])],
                channel=TrustedChannel(r["channel"]),
                for_this_payload=r["payload_hash"] == own_hash,
            )
        )
    for r in _ledger(
        conn,
        read,
        owner,
        ids,
        "approval_reissues",
        "reissue_id, action_id, channel, reissued_at",
        "reissued_at DESC",
    ):
        out.append(
            DecisionEntry(
                at=from_text(r["reissued_at"]),
                ident=f"{r['action_id']}:3:{int(r['reissue_id']):09d}",
                action_id=str(r["action_id"]),
                how=DecisionHow.REISSUED,
                channel=TrustedChannel(r["channel"]),
                for_this_payload=None,
            )
        )
    for r in _ledger(
        conn,
        read,
        owner,
        ids,
        "dispatch_attempts",
        "action_id, attempt, outcome, failure_category, claimed_at, finished_at",
        "claimed_at DESC",
    ):
        out.append(
            DispatchEntry(
                at=from_text(r["claimed_at"]),
                ident=f"{r['action_id']}:{int(r['attempt']):06d}",
                action_id=str(r["action_id"]),
                attempt=int(r["attempt"]),
                outcome=r["outcome"],
                failure=r["failure_category"],
                finished_at=opt_from_text(r["finished_at"]),
            )
        )
    for r in _ledger(
        conn,
        read,
        owner,
        ids,
        "action_receipts",
        "action_id, capability, phase, origin, verifier, observed_at",
        "observed_at DESC",
    ):
        out.append(
            ReceiptEntry(
                at=from_text(r["observed_at"]),
                ident=f"{r['action_id']}:{r['phase']}",
                action_id=str(r["action_id"]),
                capability=CapabilityId(r["capability"]),
                phase=str(r["phase"]),
                origin=str(r["origin"]),
                verifier=str(r["verifier"]),
            )
        )
    return out


def _closure(
    conn: sqlite3.Connection,
    owner: str,
    state: ObligationState,
    receipt_id: str | None,
    events: list[sqlite3.Row],
) -> list[TrailEntry]:
    """How the task ended, shown only for a closed or cancelled task and only from stored facts.
    A closure with a receipt names the action; the owner's `/done` key is never shown."""
    if state not in (ObligationState.CLOSED, ObligationState.CANCELLED):
        return []
    closing = next((r for r in events if r["to_state"] == state.value), None)
    if closing is None:
        return []  # the closing revision is older than the read cap: nothing to anchor on
    at = from_text(closing["recorded_at"])
    if state is ObligationState.CANCELLED:
        return [
            ClosureEntry(
                at=at,
                ident="closure",
                state=state,
                how=cancel_how(str(closing["reason"]), closing["window_id"]),
                action_id=None,
                capability=None,
                phase=None,
            )
        ]
    how, action_id, capability, phase = ClosureHow.UNREADABLE, None, None, None
    if receipt_id:
        row = conn.execute(
            "SELECT action_id, capability, phase FROM action_receipts"
            " WHERE owner_id = ? AND receipt_id = ?",
            (owner, receipt_id),
        ).fetchone()
        if row is not None:
            how = ClosureHow.RECEIPT
            action_id, capability, phase = (
                str(row["action_id"]),
                CapabilityId(row["capability"]),
                str(row["phase"]),
            )
        elif receipt_id.startswith(OWNER_DONE_RECEIPT_PREFIX):
            how = ClosureHow.OWNER
    return [
        ClosureEntry(
            at=at,
            ident="closure",
            state=state,
            how=how,
            action_id=action_id,
            capability=capability,
            phase=phase,
        )
    ]


def _chat_replies(
    conn: sqlite3.Connection, owner: str, obligation_id: str, read: _Read
) -> list[TrailEntry]:
    """John's chat replies that cited this task: their time and the interface of the question
    they answered, never their words. A reply blanked by erasure lost its references, so it is
    not listed and nothing of it comes back."""
    where = (
        " FROM conversation_turns a"
        " JOIN conversation_turns q ON q.owner_id = a.owner_id AND q.seq = a.reply_to_seq"
        " JOIN source_events qe ON qe.owner_id = q.owner_id AND qe.event_id = q.event_id"
        " WHERE a.owner_id = ? AND a.role = 'assistant' AND EXISTS ("
        "  SELECT 1 FROM json_each(a.cited_json) j WHERE j.value = ?)"
    )
    rows = _capped(
        conn,
        read,
        "SELECT a.seq, a.created_at, qe.resource_id" + where + " ORDER BY a.seq DESC",
        "SELECT COUNT(*)" + where,
        (owner, f"obligation:{obligation_id}"),
    )
    return [
        ChatReplyEntry(
            at=from_text(r["created_at"]),
            ident=f"{int(r['seq']):012d}",
            interface=interface_of(str(r["resource_id"])),
        )
        for r in rows
    ]


__all__ = [
    "GAP_ROLES",
    "MAX_TRAIL_ENTRIES",
    "MAX_TRAIL_READ",
    "NOT_RECORDED",
    "TRAIL_HEAD",
    "ActionEntry",
    "Actor",
    "ChatReplyEntry",
    "ClosureEntry",
    "ClosureHow",
    "DecisionEntry",
    "DecisionHow",
    "DispatchEntry",
    "EntryKind",
    "Gap",
    "LinkEntry",
    "PreparationEntry",
    "ReceiptEntry",
    "RedactionEntry",
    "ReminderEntry",
    "ReminderKind",
    "ReminderState",
    "RevisionEntry",
    "RunBudget",
    "RunEntry",
    "SourceEntry",
    "StepEntry",
    "TextState",
    "Trail",
    "TrailEntry",
    "abbreviate_hash",
    "actor_of",
    "build_trail",
    "cancel_how",
    "clean_quote",
    "displayable",
    "reminder_kind",
    "role_of_label",
]
