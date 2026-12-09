"""`create_or_link_obligation`: the only path that allocates obligation IDs and writes obligation
state, history, link records and the reminders derived from them (plan sections 6-8, H-3).

The decision rules are pure functions over core records (`decide`, `plan_link`) so they are tested
without a database. `ObligationService` runs one command's reads and writes inside one writer
transaction, with no model call, network or file I/O in it. Similarity never merges: a
non-null `when_key` that differs from every stored key makes a new obligation, so Christmas and
Easter in one chat stay separate.
"""

from __future__ import annotations

import hashlib
import sqlite3
import unicodedata
import zoneinfo
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.canonical import content_hash, stable_key
from pa.core.clock import OWNER_TIMEZONE, ensure_utc
from pa.core.ids import ConnectionId, EventId, JobId, ObligationId, new_id
from pa.core.models import (
    CLOSURE_FOR_KIND,
    OWNER_TASK_PREFIX,
    ActionState,
    AnchorProvenance,
    CapabilityId,
    ClosurePredicate,
    ConnectionState,
    EventKind,
    EvidenceRef,
    Job,
    JobKind,
    JobState,
    LinkAuthor,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    ReceiptOrigin,
    ReceiptPhase,
    RetentionState,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TransitionCommand,
    TrustedChannel,
    TrustedContext,
    is_owner_authored,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.jobs import JobRepository
from pa.db.obligations import (
    ObligationEvent,
    ObligationRedaction,
    ObligationRepository,
    StoredLink,
)
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.obligations.reminders import (
    REMIND_KEY_PREFIX,
    carry_reminds,
    carry_snoozes,
    due_has_passed,
    follow_up_time,
    heads_up_time,
    pending_follow_ups,
    pending_reminds,
    pending_snoozes,
    reminder_time,
    write_follow_up,
)
from pa.obligations.steps import seed_template

_CLOSED_STATES = frozenset({ObligationState.CLOSED, ObligationState.CANCELLED})


# The provider receipt (capability, phase) that closes each predicate. Only verifiers that
# exist are listed; the others keep their obligations open rather than accept a weaker proof.
# calendar_create_event is deliberately absent: an event the owner asked for in chat is not
# evidence that any obligation is done, so a create receipt never closes one.
_RECEIPT_FOR_CLOSURE: dict[ClosurePredicate, tuple[str, str]] = {
    ClosurePredicate.CALENDAR_READBACK: (
        CapabilityId.CALENDAR_MOVE_EVENT.value,
        ReceiptPhase.DOMAIN_COMPLETED.value,
    ),
}


def is_open(state: ObligationState) -> bool:
    return state not in _CLOSED_STATES


# The states the owner can finish by saying so (D4.12): the transition table lets exactly these
# three reach `closed`. A proposed obligation is decided first (`/accept`), a blocked one is
# unblocked first, and a closed or cancelled one is already over.
COMPLETABLE_STATES = frozenset(
    {ObligationState.ACTIVE, ObligationState.WAITING_USER, ObligationState.WAITING_EXTERNAL}
)
OWNER_DONE_RECEIPT_PREFIX = "owner_done:"
# `OWNER_TASK_PREFIX` and `is_owner_authored` live in `pa.core.models` (DR1a-2), so the repository
# can store the rule as `obligations.origin`; they are imported above and stay importable from
# here for every existing caller.


@dataclass(frozen=True, slots=True)
class OwnerCreated:
    """The outcome of `create_owner_authored`: the obligation, and whether this call made it (a
    redelivery of the same message finds the one it made and creates nothing)."""

    obligation: Obligation
    created: bool


class Action(StrEnum):
    CREATE = "create"
    LINK = "link"
    REOPEN = "reopen"
    UNCHANGED = "unchanged"
    CANCEL = "cancel"
    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    target: Obligation | None


def decide(
    command: ObligationLinkCommand,
    same_key: Obligation | None,
    open_candidates: Sequence[Obligation],
    system_closed: bool = False,
    owner_closed: bool = False,
) -> Decision:
    """Pick what a command does, from the obligation sharing its creation key (any state) and
    the owner's open obligations of the same kind in the same chat. `system_closed` says the
    same-key obligation was closed by the system as stale, not by the owner: a later live message
    with the same key then brings it back, because the owner never said no. `owner_closed` says
    the owner finished or dismissed it (`/done`, `/dismiss`): that sticks, and no later window
    with the same key reopens it, because the owner did say no."""
    if command.intent is LinkIntent.CANCEL:
        if same_key is not None:
            # The key names the obligation, whoever wrote the cancel (an organiser calling off an
            # event). When it is already over there is nothing to cancel, and the words never
            # fall through to some other open task (deep review F5).
            return Decision(
                Action.CANCEL if is_open(same_key.state) else Action.UNCHANGED, same_key
            )
        # "Afinal no Natal..." quotes "no Natal", so its key never equals "Natal": with one
        # open candidate in the chat the owner's own cancel can only mean that one. A contact's
        # "X is cancelled" never reaches a task it does not name.
        # Only the owner's own wording counts; `mixed` (the owner and someone else) grants nothing.
        if len(open_candidates) == 1 and command.author is LinkAuthor.OWNER:
            return Decision(Action.CANCEL, open_candidates[0])
        return Decision(Action.AMBIGUOUS if len(open_candidates) > 1 else Action.NO_MATCH, None)
    if same_key is not None:
        if is_open(same_key.state):
            return Decision(Action.LINK, same_key)
        if owner_closed:
            return Decision(Action.UNCHANGED, same_key)
        if system_closed:
            return Decision(Action.REOPEN, same_key)
        # A proposed extraction may be a contact's invitation, not renewed owner commitment.
        return Decision(
            Action.REOPEN if command.state is ObligationState.ACTIVE else Action.UNCHANGED,
            same_key,
        )
    if command.when_key is None:
        if len(open_candidates) == 1:
            return Decision(Action.LINK, open_candidates[0])
        if open_candidates:
            return Decision(Action.AMBIGUOUS, None)
    elif command.kind in _RESTATED_KINDS and _is_dated(command.due):
        # The key carries the quoted words, so "15 January 2027" and "January 15, 2027" in one
        # thread differ even though they resolve to the same due window. For a deadline or a bill
        # (a reminder restates the date) exactly one open task of this kind with that window is
        # the same obligation; two or none never guess. Meetings, trips and the rest are left
        # apart: two dinners on one Friday in one chat are two plans.
        same_window = [c for c in open_candidates if _same_window(c.due, command.due)]
        if len(same_window) == 1:
            return Decision(Action.LINK, same_window[0])
    return Decision(Action.CREATE, None)


_RESTATED_KINDS = frozenset({ObligationKind.DEADLINE, ObligationKind.BILL})


def _window_span(window: TimeWindow) -> tuple[object, ...]:
    return (window.start, window.end, window.start_day, window.end_day)


def _is_dated(window: TimeWindow) -> bool:
    return any(part is not None for part in _window_span(window))


def _same_window(left: TimeWindow, right: TimeWindow) -> bool:
    return _is_dated(left) and _window_span(left) == _window_span(right)


def _owner_engaged(conn: sqlite3.Connection, obligation: Obligation) -> bool:
    """Any sign the owner dealt with this obligation: a snooze or `/remind` job of any state, a
    step of their own or one they moved, an event the owner caused (their reasons start with
    `owner_`), or an approval or confirmation on an action tied to it. The tidy and the sweep
    never take such a task away from them."""
    owner, ident = obligation.owner_id, obligation.obligation_id
    snooze_prefix = "snooze:" + ident + ":"
    remind_prefix = f"{REMIND_KEY_PREFIX}{ident}:"
    checks = (
        (
            "SELECT 1 FROM jobs WHERE owner_id = ? AND obligation_id = ?"
            " AND substr(dedupe_key, 1, ?) = ? LIMIT 1",
            (owner, ident, len(remind_prefix), remind_prefix),
        ),
        (
            # A step the owner added, or one they ticked off or skipped (AD-37 1.3): template and
            # planner steps that are still to do say nothing about the owner.
            "SELECT 1 FROM obligation_steps WHERE owner_id = ? AND obligation_id = ?"
            " AND (origin = 'owner' OR state <> 'todo') LIMIT 1",
            (owner, ident),
        ),
        (
            "SELECT 1 FROM jobs WHERE owner_id = ? AND obligation_id = ?"
            " AND substr(dedupe_key, 1, ?) = ? LIMIT 1",
            (owner, ident, len(snooze_prefix), snooze_prefix),
        ),
        (
            "SELECT 1 FROM obligation_events WHERE owner_id = ? AND obligation_id = ?"
            " AND substr(reason, 1, 6) = 'owner_' LIMIT 1",
            (owner, ident),
        ),
        (
            "SELECT 1 FROM approval_decisions d JOIN actions a ON a.owner_id = d.owner_id"
            " AND a.action_id = d.action_id WHERE a.owner_id = ? AND a.obligation_id = ? LIMIT 1",
            (owner, ident),
        ),
        (
            "SELECT 1 FROM confirmation_tokens t JOIN actions a ON a.owner_id = t.owner_id"
            " AND a.action_id = t.action_id WHERE a.owner_id = ? AND a.obligation_id = ? LIMIT 1",
            (owner, ident),
        ),
    )
    return any(conn.execute(sql, args).fetchone() is not None for sql, args in checks)


MAX_TITLE_CHARS = 200  # the record's own limit


def clean_owner_title(text: str) -> str:
    """The owner's own title (`/rename`): one single-spaced line of 1 to 200 characters. A line
    break, control or format character (a bidi override hides text on display) is refused, so no
    title can split or disguise a list line. Nothing reads the words."""
    if any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in text):
        raise PaError(ErrorCategory.INVALID_INPUT, "a title is one line of plain text")
    clean = " ".join(text.split())
    if not clean or len(clean) > MAX_TITLE_CHARS:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"a title is one line of 1 to {MAX_TITLE_CHARS} characters"
        )
    return clean


SYSTEM_CLOSE_REASONS = frozenset({"expired_unanswered", "stale_on_arrival"})


def _latest_reason(conn: sqlite3.Connection, obligation: Obligation) -> str | None:
    row = conn.execute(
        "SELECT reason FROM obligation_events WHERE owner_id = ? AND obligation_id = ?"
        " ORDER BY revision DESC LIMIT 1",
        (obligation.owner_id, obligation.obligation_id),
    ).fetchone()
    return None if row is None else str(row["reason"])


def _closed_by_system(conn: sqlite3.Connection, obligation: Obligation) -> bool:
    """Whether the obligation's latest event is the stale-suggestion sweep or tidy cancelling it
    (not the owner dismissing it, and not a cancellation read from a message)."""
    if obligation.state is not ObligationState.CANCELLED:
        return False
    return _latest_reason(conn, obligation) in SYSTEM_CLOSE_REASONS


def _closed_by_owner(conn: sqlite3.Connection, obligation: Obligation) -> bool:
    """Whether the owner ended it: `/done` (closed by `owner_completed`, with the `owner_done:`
    receipt the command wrote) or a dismissal (cancelled by `owner_dismissed`, a proposal's
    included). A close by a verified receipt, or a cancel read from a message, is not the owner's
    word and can be undone by a later commitment."""
    reason = _latest_reason(conn, obligation)
    if obligation.state is ObligationState.CANCELLED:
        return reason == "owner_dismissed"
    if obligation.state is ObligationState.CLOSED:
        return reason == "owner_completed" and (obligation.receipt_id or "").startswith(
            OWNER_DONE_RECEIPT_PREFIX
        )
    return False


def _span(ref: EvidenceRef) -> tuple[str, str, int, int]:
    return (ref.source_event_id, ref.revision, ref.span_start, ref.span_end)


def merge_evidence(
    existing: Sequence[EvidenceRef], incoming: Sequence[EvidenceRef]
) -> tuple[EvidenceRef, ...]:
    """`existing` followed by the incoming refs not already there (same event, revision and
    span), in arrival order."""
    seen = {_span(ref) for ref in existing}
    merged = list(existing)
    for ref in incoming:
        if _span(ref) not in seen:
            seen.add(_span(ref))
            merged.append(ref)
    return tuple(merged)


def _move(
    obligation: Obligation,
    command: ObligationLinkCommand,
    to_state: ObligationState,
    reason: str,
) -> Obligation:
    """A real state transition, through `Obligation.transitioned` so illegal moves and stale
    revisions raise their typed errors. `updated_at` never goes backwards when windows are
    processed out of order."""
    new_evidence = merge_evidence(obligation.evidence, command.evidence)[len(obligation.evidence) :]
    return obligation.transitioned(
        TransitionCommand(
            obligation_id=obligation.obligation_id,
            expected_revision=obligation.revision,
            to_state=to_state,
            reason=reason,
            evidence=new_evidence,
            requested_at=max(command.requested_at, obligation.updated_at),
        )
    )


def plan_link(obligation: Obligation, command: ObligationLinkCommand) -> Obligation | None:
    """The obligation after linking `command` to it, or None when the link would change
    nothing. Keeps the original title; appends evidence not already present; moves proposed to
    active when the command is active; takes the command's tentative flag."""
    evidence = merge_evidence(obligation.evidence, command.evidence)
    state = (
        ObligationState.ACTIVE
        if obligation.state is ObligationState.PROPOSED and command.state is ObligationState.ACTIVE
        else obligation.state
    )
    if (
        evidence == obligation.evidence
        and state is obligation.state
        and command.tentative == obligation.tentative
    ):
        return None
    if state is not obligation.state:
        moved = _move(obligation, command, state, "linked")
        return moved.model_copy(update={"tentative": command.tentative})
    # Same state, new revision: a link is not a transition, so it does not go through
    # `transitioned` (which only allows moves between different states).
    return obligation.model_copy(
        update={
            "revision": obligation.revision + 1,
            "evidence": evidence,
            "tentative": command.tentative,
            "updated_at": max(command.requested_at, obligation.updated_at),
        }
    )


class ObligationService:
    """Implements `pa.core.ports.ObligationLinker` over a `Store`, plus owner-scoped reads."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._repo = ObligationRepository(store.db)

    # --- the one write path ----------------------------------------------------------------

    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        with self._store.writer.transaction() as conn:
            return self.create_or_link_in(conn, ctx, command)

    def create_or_link_in(
        self, conn: sqlite3.Connection, ctx: TrustedContext, command: ObligationLinkCommand
    ) -> LinkResult:
        """Join source/fact publication under the same short writer transaction."""
        if not conn.in_transaction:
            raise RuntimeError("obligation publication needs an existing writer transaction")
        if command.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "command is for another owner")
        repo = self._repo
        stored = repo.link_row(conn, ctx.owner_id, command.window_id)
        if stored is not None:
            return self._replay(conn, ctx, stored)
        chat = repo.window_chat(conn, ctx.owner_id, command.window_id)
        if chat != (command.connection_id, command.resource_id):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "window is unknown or belongs to another chat than the command",
            )
        repo.require_evidence(conn, command, command.evidence)
        same_key = repo.by_creation_key(conn, ctx.owner_id, command.creation_key)
        decision = decide(
            command,
            same_key,
            repo.open_candidates(
                conn, ctx.owner_id, command.connection_id, command.resource_id, command.kind
            ),
            system_closed=same_key is not None and _closed_by_system(conn, same_key),
            owner_closed=same_key is not None and _closed_by_owner(conn, same_key),
        )
        if decision.target is not None:
            # Cancelling may rest on support that was since erased: it removes work and cannot
            # resurrect content, and an unchanged obligation is not written at all (a closure
            # that sticks must not wedge on erased support). Link and reopen keep failing closed
            # (plan 24.8).
            repo.require_evidence(
                conn,
                command,
                decision.target.evidence,
                allow_erased=decision.action in {Action.CANCEL, Action.UNCHANGED},
            )
        return self._apply(conn, ctx, command, decision)

    def _replay(
        self, conn: sqlite3.Connection, ctx: TrustedContext, stored: StoredLink
    ) -> LinkResult:
        if stored.obligation_id is None:
            return LinkResult(outcome=stored.outcome)
        current = self._repo.get(conn, ctx.owner_id, stored.obligation_id)
        if current is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "stored link has no obligation")
        return LinkResult(
            outcome=LinkOutcome.UNCHANGED,
            obligation_id=current.obligation_id,
            revision=current.revision,
        )

    def _apply(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        command: ObligationLinkCommand,
        decision: Decision,
    ) -> LinkResult:
        before = decision.target
        current: Obligation | None = None
        changed = False
        outcome = LinkOutcome.UNCHANGED
        if decision.action is Action.CREATE:
            current = Obligation(
                obligation_id=ObligationId(new_id("obl")),
                owner_id=ctx.owner_id,
                creation_key=command.creation_key,
                kind=command.kind,
                title=command.title,
                state=command.state,
                due=command.due,
                tentative=command.tentative,
                evidence=merge_evidence((), command.evidence),
                revision=1,
                closure=CLOSURE_FOR_KIND[command.kind],
                created_at=command.requested_at,
                updated_at=command.requested_at,
            )
            self._repo.insert(conn, current, command.connection_id, command.resource_id)
            outcome, changed = LinkOutcome.CREATED, True
        elif decision.action in {Action.LINK, Action.REOPEN, Action.CANCEL}:
            if before is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "decision has no target obligation")
            if decision.action is Action.LINK:
                current = plan_link(before, command)
                outcome = LinkOutcome.LINKED if current is not None else LinkOutcome.UNCHANGED
            else:
                state = (
                    ObligationState.ACTIVE
                    if decision.action is Action.REOPEN
                    else ObligationState.CANCELLED
                )
                outcome = (
                    LinkOutcome.REOPENED
                    if decision.action is Action.REOPEN
                    else LinkOutcome.CANCELLED
                )
                if decision.action is Action.REOPEN and command.state is not state:
                    # A system-closed suggestion comes back as what the new message is (it may
                    # be only invited again); the transition table has no cancelled to proposed.
                    evidence = merge_evidence(before.evidence, command.evidence)
                    current = before.model_copy(
                        update={
                            "state": command.state,
                            "revision": before.revision + 1,
                            "evidence": evidence,
                            "receipt_id": None,
                            "updated_at": max(command.requested_at, before.updated_at),
                        }
                    )
                else:
                    current = _move(before, command, state, outcome.value)
                if decision.action is Action.REOPEN:
                    current = current.model_copy(update={"tentative": command.tentative})
            changed = current is not None
            if current is not None:
                self._repo.update(conn, current, before.revision)
            else:
                current = before
        elif decision.action is Action.UNCHANGED:
            current = before
        else:
            outcome = (
                LinkOutcome.NO_MATCH
                if decision.action is Action.NO_MATCH
                else LinkOutcome.AMBIGUOUS
            )

        if changed and current is not None:
            new_evidence = (
                current.evidence if before is None else current.evidence[len(before.evidence) :]
            )
            self._repo.insert_event(
                conn,
                current,
                None if before is None else before.state,
                outcome.value,
                command.window_id,
                new_evidence,
            )
            self._derive_reminder(conn, current, command.requested_at)

        result = LinkResult(
            outcome=outcome,
            obligation_id=None if current is None else current.obligation_id,
            revision=None if current is None else current.revision,
        )
        self._repo.insert_link(
            conn,
            ctx.owner_id,
            command.window_id,
            command.intent,
            result.outcome,
            result.obligation_id,
            result.revision,
            command.requested_at,
        )
        return result

    @staticmethod
    def _derive_reminder(
        conn: sqlite3.Connection,
        obligation: Obligation,
        requested_at: datetime,
    ) -> None:
        """What every new revision leaves behind, in the transaction that wrote it: the kind's
        template steps when the task is active (AD-37 1.2), and its reminders. The reminders of an
        older revision are cancelled and the ones this revision needs are derived; the owner's own
        pending jobs are carried over, because they are their instruction and not derived text:
        a snooze and a `/remind` job of an active task, a `/remind` job and the follow-up of one
        that waits for someone else."""
        active = obligation.state is ObligationState.ACTIVE
        waiting = obligation.state is ObligationState.WAITING_EXTERNAL
        seed_template(conn, obligation, requested_at)  # a no-op unless the task is active
        carried = pending_snoozes(conn, obligation)  # the owner's snoozes of the older revision
        carried_reminds = pending_reminds(conn, obligation) if active or waiting else ()
        carried_follow_ups = pending_follow_ups(conn, obligation) if waiting else ()
        ObligationRepository.cancel_reminders(
            conn,
            obligation.owner_id,
            obligation.obligation_id,
            obligation.revision if active or waiting else None,
        )
        if waiting:
            # The task waits for someone else: no derived reminder (the normal ones are only for a
            # task on the owner's list), but its follow-up and the owner's `/remind` jobs go on.
            carry_reminds(conn, obligation, carried_reminds, requested_at)
            for follow_up in carried_follow_ups:
                write_follow_up(
                    conn,
                    obligation,
                    follow_up_time(requested_at, obligation.due, follow_up.run_at),
                    requested_at,
                )
            return
        if not active or ObligationRepository.has_reminder(
            conn, obligation.owner_id, obligation.obligation_id, obligation.revision
        ):
            return
        zone = zoneinfo.ZoneInfo(OWNER_TIMEZONE)
        times = [(reminder_time(requested_at, obligation.due, zone), "reminder")]
        # A certain due more than 30 days away also gets a heads-up seven days before, derived in
        # the same transaction: `has_reminder` above would otherwise hide it on every later pass.
        heads_up = heads_up_time(requested_at, obligation.due, zone)
        if heads_up is not None:
            times.append((heads_up, "heads_up"))
        for run_at, role in times:
            JobRepository.insert_job(
                conn,
                Job(
                    job_id=JobId(new_id("job")),
                    owner_id=obligation.owner_id,
                    kind=JobKind.OBLIGATION_REMINDER,
                    # The role keeps the key of the due-day reminder as it was before the
                    # heads-up existed; the heads-up has its own key and its own action.
                    dedupe_key=stable_key(
                        JobKind.OBLIGATION_REMINDER,
                        obligation.owner_id,
                        obligation.obligation_id,
                        obligation.revision,
                        run_at,
                        *(() if role == "reminder" else (role,)),
                    ),
                    run_at=run_at,
                    state=JobState.PENDING,
                    obligation_id=obligation.obligation_id,
                    obligation_revision=obligation.revision,
                    created_at=requested_at,
                ),
            )
        carry_snoozes(conn, obligation, carried, requested_at)
        carry_reminds(conn, obligation, carried_reminds, requested_at)

    # --- the owner's decision on a proposed obligation ---------------------------------------

    def decide_proposed(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        accept: bool,
        expected_revision: int,
        now: datetime,
    ) -> Obligation:
        """The owner accepts (`proposed` to `active`, which derives its reminder) or dismisses
        (`proposed` to `cancelled`) an obligation that was only invited.

        `expected_revision` is the revision the caller read just before deciding: a change made
        since (a link, a retraction, another decision) is `stale_revision`, never a silent
        overwrite. Only a `proposed` obligation can be decided here; any other state is
        `invalid_input`. The transition is the table-driven one on `Obligation`, so nothing else
        is reachable.

        Accepting is refused (`invalid_input`) when the obligation's support was erased or
        retracted: activating it would give an erased invitation a live reminder, which
        `create_or_link` already refuses (plan 24.8). Dismissing stays allowed, because it only
        removes work. Only the owner's own channel decides."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                # Another owner's obligation looks the same as one that does not exist.
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.state is not ObligationState.PROPOSED:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"only a proposed obligation can be decided, this one is {current.state.value}",
                )
            if accept:
                self._require_live_support(conn, ctx.owner_id, current)
            target = ObligationState.ACTIVE if accept else ObligationState.CANCELLED
            reason = "owner_accepted" if accept else "owner_dismissed"
            decided = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=target,
                    reason=reason,
                    requested_at=max(now, current.updated_at),
                )
            )
            self._repo.update(conn, decided, current.revision)
            self._repo.insert_event(conn, decided, current.state, reason, None, ())
            if accept:
                self._derive_reminder(conn, decided, decided.updated_at)
            else:
                self._repo.cancel_reminders(conn, ctx.owner_id, decided.obligation_id, None)
            return decided

    @staticmethod
    def _require_live_support(
        conn: sqlite3.Connection, owner_id: str, obligation: Obligation
    ) -> None:
        """The obligation's text is still its own: no redaction row, and every cited revision is
        retained and not retracted. Read in the transaction that writes the decision, so an
        erasure cannot land in between."""
        redacted = conn.execute(
            "SELECT 1 FROM obligation_redactions WHERE owner_id = ? AND obligation_id = ? LIMIT 1",
            (owner_id, obligation.obligation_id),
        ).fetchone()
        if redacted is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "the source of this obligation was erased")
        for ref in obligation.evidence:
            row = conn.execute(
                "SELECT e.retention, EXISTS (SELECT 1 FROM source_retractions r"
                " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id) AS retracted"
                " FROM source_events e WHERE e.owner_id = ? AND e.event_id = ?",
                (owner_id, ref.source_event_id),
            ).fetchone()
            if row is None or row["retention"] != RetentionState.RETAINED.value or row["retracted"]:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "the source of this obligation is no longer there"
                )

    # --- the owner's own words (D4.12) -------------------------------------------------------

    def create_owner_authored(
        self,
        ctx: TrustedContext,
        *,
        connection_id: ConnectionId,
        chat_id: str,
        message_id: str,
        title: str,
        due: TimeWindow,
        at: datetime,
        now: datetime,
    ) -> OwnerCreated:
        """Create an active task the owner asked for in their own control chat ("remind me to
        call the dentist Friday at 10"), with its reminder.

        The owner's words are the evidence: the title is stored once as an owner-command event
        (the path `/correct` uses, and apart from the conversation, so `/forget chat` does not
        silently delete a task the owner made), cited by a span over it. The creation key names
        the transport message, so the same message delivered again finds the task it made and
        creates nothing. The title and the due are code's (the due is resolved by the temporal
        resolver, never by a model). A task made this way is of kind `other` and closes when the
        owner says it is done. Only the owner's own channel creates one."""
        require_owner_channel(ctx)
        if not message_id or not title.strip() or not chat_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "an owner-created task names its message")
        key = stable_key("owner_task", ctx.owner_id, connection_id, message_id)
        digest = hashlib.sha256(f"{connection_id}\x1f{message_id}".encode()).hexdigest()[:32]
        at = min(ensure_utc(at), ensure_utc(now))
        with self._store.writer.transaction() as conn:
            earlier = self._repo.by_creation_key(conn, ctx.owner_id, key)
            if earlier is not None:
                return OwnerCreated(earlier, created=False)
            connection = conn.execute(
                "SELECT state, generation, provider_principal FROM connections"
                " WHERE owner_id = ? AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
            if connection is None or connection["state"] != ConnectionState.ACTIVE.value:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "the control connection is unavailable"
                )
            event = SourceEvent(
                event_id=EventId(f"evt_ownertask_{digest}"),
                owner_id=ctx.owner_id,
                connection_id=connection_id,
                connection_generation=connection["generation"],
                provider_id=f"{OWNER_TASK_PREFIX}{digest}",
                revision="1",
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal=connection["provider_principal"],
                resource_id=chat_id,
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                    at=at,
                    zone=OWNER_TIMEZONE,
                ),
                observed_at=now,
                content_hash=content_hash(title),
            )
            self._store.events.record_owner_command_event(conn, ctx, event, title)
            # Like a correction, the text is evidence and never source content to triage: a
            # cancelled job with the dedupe key triage would use keeps it from ever running.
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
            created = Obligation(
                obligation_id=ObligationId(new_id("obl")),
                owner_id=ctx.owner_id,
                creation_key=key,
                kind=ObligationKind.OTHER,
                title=title,
                state=ObligationState.ACTIVE,
                due=due,
                tentative=False,
                evidence=(
                    EvidenceRef(
                        source_event_id=event.event_id,
                        revision=event.revision,
                        provider_id=event.provider_id,
                        span_start=0,
                        span_end=len(title),
                        # As stored: validation compares the reference with the event row, whose
                        # `observed_at` is when it was handled; the message time is the anchor's.
                        observed_at=event.observed_at,
                    ),
                ),
                revision=1,
                closure=CLOSURE_FOR_KIND[ObligationKind.OTHER],
                created_at=now,
                updated_at=now,
            )
            self._repo.insert(conn, created, connection_id, chat_id)
            # Not "created": the new-task notice scan keys on that reason, and the owner was
            # just told in the reply to their own message.
            self._repo.insert_event(conn, created, None, "owner_created", None, created.evidence)
            self._derive_reminder(conn, created, now)
            return OwnerCreated(created, created=True)

    def ensure_owner_trigger(self, ctx: TrustedContext, obligation_id: str, now: datetime) -> bool:
        """Give the owner's own task the chain a preparation reads (D5.6f). True when this call
        wrote it, False when it was already there. A task with no usable trigger (not the
        owner's own, its message erased, or a reference that does not match its event) is
        `invalid_input`, so the caller can stop trying instead of trying again for ever.

        A preparation starts from a linked conversation window, its events and a `TRIAGE_WINDOW`
        job (`HandoffBuilder`, and `NextStepService._job` re-checks the same chain). A task the
        owner made in chat has none: its only evidence is the owner's task event and a cancelled
        triage job. So one closed window holds exactly that event, a `created` link joins the task
        to it, and its job is written **cancelled**, like the task's own: no worker leases it, so
        triage never reads the owner's task and no model is called for it here. The owner's own
        message is the trigger; nothing a third party wrote can be in this window.

        Idempotent (ids come from the owner and the task), one short transaction, no model or
        network call. A task whose evidence is anything but the owner's task event, or whose event
        was erased, gets nothing."""
        task = self._repo.get_obligation(ctx, obligation_id)
        if task is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
        if not is_owner_authored(task) or len(task.evidence) != 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "the task is not the owner's own request")
        event_id = task.evidence[0].source_event_id
        digest = hashlib.sha256(f"{ctx.owner_id}\x1f{task.obligation_id}".encode()).hexdigest()
        window_id = f"win_ownertask_{digest[:32]}"
        stamp = to_text(now)
        with self._store.writer.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM obligation_links WHERE owner_id = ? AND obligation_id = ? LIMIT 1",
                (ctx.owner_id, task.obligation_id),
            ).fetchone():
                return False
            event = conn.execute(
                "SELECT connection_id, connection_generation, resource_id, observed_at"
                " FROM source_events WHERE owner_id = ? AND event_id = ? AND retention = ?",
                (ctx.owner_id, event_id, RetentionState.RETAINED.value),
            ).fetchone()
            if event is None or event["observed_at"] != to_text(task.evidence[0].observed_at):
                # Erased, or a task made before the reference matched its event (the time the
                # message was handled): a preparation would fail validating it, so none is begun.
                raise PaError(ErrorCategory.INVALID_INPUT, "the owner's task has no usable trigger")
            opened = min(event["observed_at"], stamp)  # text order is time order (fixed width)
            try:
                conn.execute(
                    "INSERT INTO conversation_windows (window_id, owner_id, connection_id,"
                    " resource_id, state, opened_at, last_event_at, total_bytes, closed_at,"
                    " close_reason) VALUES (?, ?, ?, ?, 'closed', ?, ?, ?, ?, 'quiet')",
                    (
                        window_id,
                        ctx.owner_id,
                        event["connection_id"],
                        event["resource_id"],
                        opened,
                        opened,
                        len(task.title.encode()),
                        opened,
                    ),
                )
                conn.execute(
                    "INSERT INTO window_events (window_id, owner_id, position, event_id)"
                    " VALUES (?, ?, 0, ?)",
                    (window_id, ctx.owner_id, event_id),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "the owner's task event is already in a window"
                ) from exc
            dedupe = stable_key(JobKind.TRIAGE_WINDOW, ctx.owner_id, window_id)
            JobRepository.insert_job(
                conn,
                Job(
                    job_id=JobId("job_" + dedupe[7:39]),
                    owner_id=ctx.owner_id,
                    kind=JobKind.TRIAGE_WINDOW,
                    dedupe_key=dedupe,
                    source_event_id=event_id,
                    connection_id=ConnectionId(event["connection_id"]),
                    connection_generation=event["connection_generation"],
                    run_at=from_text(opened),
                    state=JobState.CANCELLED,
                    created_at=from_text(opened),
                ),
            )
            self._repo.insert_link(
                conn,
                ctx.owner_id,
                window_id,
                LinkIntent.UPSERT,
                LinkOutcome.CREATED,
                task.obligation_id,
                task.revision,
                now,
            )
            return True

    def complete_by_owner(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        expected_revision: int,
        receipt_key: str,
        now: datetime,
    ) -> Obligation:
        """The owner says an active task is done (`/done <id>`, or the same in plain words).

        The owner is the authority on their own task, so their command is the closing proof:
        the receipt recorded is the owner's command (`owner_done:` plus the transport message
        they sent), not a provider receipt, and the database's rule that a closed obligation
        names one is kept. Only an `active`, `waiting_user` or `waiting_external` task closes
        (the transition table); a proposed one is decided with `/accept` first. A revision that
        moved since the caller read it is `stale_revision`. Pending reminders are cancelled, and
        any action still pinned to the task can no longer be approved or sent (the pin is
        checked against an open obligation)."""
        require_owner_channel(ctx)
        if not receipt_key:
            raise PaError(ErrorCategory.INVALID_INPUT, "completing a task names the command")
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.state not in COMPLETABLE_STATES:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"only an active task can be completed, this one is {current.state.value}",
                )
            closed = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=ObligationState.CLOSED,
                    reason="owner_completed",
                    receipt_id=f"{OWNER_DONE_RECEIPT_PREFIX}{receipt_key}",
                    requested_at=max(now, current.updated_at),
                )
            )
            self._repo.update(conn, closed, current.revision)
            self._repo.insert_event(conn, closed, current.state, "owner_completed", None, ())
            self._repo.cancel_reminders(conn, ctx.owner_id, closed.obligation_id, None)
            return closed

    def dismiss_open_task(
        self, ctx: TrustedContext, obligation_id: str, *, expected_revision: int, now: datetime
    ) -> Obligation:
        """The owner dismisses an open task that is not merely proposed: `/dismiss <id>`, the
        Dismiss button and the chat all reach it here. It takes back a task the owner asked for
        (the undo every plain-language "remind me" reply offers) and an extracted one the owner no
        longer wants (deep review F6; before this, only `/done` was left for it, and a later
        message with the same key reopened it).

        It moves to `cancelled` with the reason `owner_dismissed`, which makes the closure stick
        (`decide`'s `owner_closed`), and cancels its pending reminders under the same revision
        compare-and-set. Pending actions are not written to: the pin check refuses an action
        pinned to an obligation that is not open, so they can no longer be approved or sent. A
        proposed obligation is decided with `decide_proposed`; a closed or cancelled one is
        `invalid_input`; a revision behind the caller's read is `stale_revision`."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.state is ObligationState.PROPOSED or not is_open(current.state):
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"only an open task is dismissed here, this one is {current.state.value}",
                )
            cancelled = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=ObligationState.CANCELLED,
                    reason="owner_dismissed",
                    requested_at=max(now, current.updated_at),
                )
            )
            self._repo.update(conn, cancelled, current.revision)
            self._repo.insert_event(conn, cancelled, current.state, "owner_dismissed", None, ())
            self._repo.cancel_reminders(conn, ctx.owner_id, cancelled.obligation_id, None)
            return cancelled

    # --- the owner edits a task (AD-37 section 2) --------------------------------------------

    def reschedule(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        due: TimeWindow,
        expected_revision: int,
        now: datetime,
    ) -> Obligation:
        """`/due`: a new due from the owner's words, which the caller read with the temporal
        resolver. Any open state; the reason is `owner_rescheduled`, the revision moves by one (a
        new due is material: pending approvals were made for the old one) and the reminders are
        derived again for the new revision. The due is the same as it was: nothing is written."""
        return self._edit_details(
            ctx,
            obligation_id,
            expected_revision=expected_revision,
            now=now,
            reason="owner_rescheduled",
            due=due,
        )

    def rename(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        title: str,
        expected_revision: int,
        now: datetime,
    ) -> Obligation:
        """`/rename`: the owner's own title, one line of 1 to 200 characters. Any open state; the
        reason is `owner_renamed` and the revision moves by one. The old title's entry in the
        memory index is dropped by the schema (migration 026). A title that is not one clean line
        is `invalid_input` and writes nothing."""
        return self._edit_details(
            ctx,
            obligation_id,
            expected_revision=expected_revision,
            now=now,
            reason="owner_renamed",
            title=clean_owner_title(title),
        )

    def _edit_details(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        expected_revision: int,
        now: datetime,
        reason: str,
        title: str | None = None,
        due: TimeWindow | None = None,
    ) -> Obligation:
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.revision != expected_revision:
                raise PaError(ErrorCategory.STALE_REVISION, "the task changed since it was read")
            if not is_open(current.state):
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"a {current.state.value} task cannot be edited",
                )
            if due is not None and due != current.due and due_has_passed(due, now):
                # A held change tapped late must not store a due that is already over.
                raise PaError(ErrorCategory.INVALID_INPUT, "that time has passed")
            if (title is None or title == current.title) and (due is None or due == current.due):
                return current  # the same words again: nothing to write, no new revision
            edited = current.model_copy(
                update={
                    "title": current.title if title is None else title,
                    "due": current.due if due is None else due,
                    "revision": current.revision + 1,
                    "updated_at": max(ensure_utc(now), current.updated_at),
                }
            )
            self._repo.update_details(conn, edited, current.revision)
            self._repo.insert_event(conn, edited, current.state, reason, None, ())
            self._derive_reminder(conn, edited, edited.updated_at)
            return edited

    def wait_external(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        follow_up_at: datetime | None,
        expected_revision: int,
        now: datetime,
    ) -> Obligation:
        """`/wait`: the task waits for someone else. An active or `waiting_user` task moves to
        `waiting_external` (reason `owner_waiting`, revision +1).

        The earlier revision's derived reminders and snoozes are cancelled and the normal
        reminders are not derived while it waits. Pending `/remind` jobs are kept, carried to the
        new revision. One follow-up job is written for the new revision: at `follow_up_at` (an
        instant the caller read from the owner's words) or else three days after `now` at the
        digest hour, and never later than the due's own reminder when the due is certain. A time
        that is not ahead is `invalid_input`. A proposed, blocked, finished or already waiting
        task is `invalid_input`."""
        require_owner_channel(ctx)
        if follow_up_at is not None and ensure_utc(follow_up_at) <= ensure_utc(now):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "a follow-up is for a time that has not come"
            )
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.revision != expected_revision:
                raise PaError(ErrorCategory.STALE_REVISION, "the task changed since it was read")
            if current.state not in {ObligationState.ACTIVE, ObligationState.WAITING_USER}:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"a {current.state.value} task cannot wait for someone else",
                )
            waiting = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=ObligationState.WAITING_EXTERNAL,
                    reason="owner_waiting",
                    requested_at=max(ensure_utc(now), current.updated_at),
                )
            )
            self._repo.update(conn, waiting, current.revision)
            self._repo.insert_event(conn, waiting, current.state, "owner_waiting", None, ())
            self._derive_reminder(conn, waiting, waiting.updated_at)
            write_follow_up(
                conn, waiting, follow_up_time(ensure_utc(now), waiting.due, follow_up_at), now
            )
            return waiting

    def resume(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        expected_revision: int,
        now: datetime,
    ) -> Obligation:
        """`/resume #h`: a task that waits for someone else is back on the owner's list
        (`waiting_external` to `active`, reason `owner_resumed`, revision +1). The follow-up is
        cancelled and the normal reminders are derived again; a snooze that `/wait` cancelled does
        not come back, and pending `/remind` jobs are carried. Any other state is
        `invalid_input`."""
        require_owner_channel(ctx)
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            if current.revision != expected_revision:
                raise PaError(ErrorCategory.STALE_REVISION, "the task changed since it was read")
            if current.state is not ObligationState.WAITING_EXTERNAL:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    f"a {current.state.value} task is not waiting for someone else",
                )
            resumed = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=ObligationState.ACTIVE,
                    reason="owner_resumed",
                    requested_at=max(ensure_utc(now), current.updated_at),
                )
            )
            self._repo.update(conn, resumed, current.revision)
            self._repo.insert_event(conn, resumed, current.state, "owner_resumed", None, ())
            self._derive_reminder(conn, resumed, resumed.updated_at)
            return resumed

    def cancel_unattended(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        expected_revision: int,
        reason: str,
        now: datetime,
    ) -> bool:
        """Cancel a suggestion nobody decided (the stale-suggestion sweep and the one-time tidy).

        Only the worker does this, and only to an extracted obligation that is still proposed or
        active: never to one the owner wrote. Returns False, changing nothing, when the
        obligation is gone, not eligible or changed since it was read (`stale_revision`): the
        sweep skips it and never forces."""
        if ctx.channel is not TrustedChannel.WORKER:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only the worker expires suggestions")
        if reason not in {"expired_unanswered", "stale_on_arrival"}:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown expiry reason")
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if (
                current is None
                or current.state not in {ObligationState.PROPOSED, ObligationState.ACTIVE}
                or is_owner_authored(current)
                or _owner_engaged(conn, current)
            ):
                return False
            try:
                cancelled = current.transitioned(
                    TransitionCommand(
                        obligation_id=current.obligation_id,
                        expected_revision=expected_revision,
                        to_state=ObligationState.CANCELLED,
                        reason=reason,
                        requested_at=max(now, current.updated_at),
                    )
                )
            except PaError as exc:
                if exc.category is ErrorCategory.STALE_REVISION:
                    return False
                raise
            self._repo.update(conn, cancelled, current.revision)
            self._repo.insert_event(conn, cancelled, current.state, reason, None, ())
            self._repo.cancel_reminders(conn, ctx.owner_id, cancelled.obligation_id, None)
            return True

    # --- receipt-driven closure (D6.4) ------------------------------------------------------

    def close_on_receipt(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        *,
        expected_revision: int,
        receipt_id: str,
        now: datetime,
    ) -> Obligation:
        """Close an obligation only on the phase receipt its kind requires (plan section 8).

        The receipt must be this owner's, recorded by the gateway's verifier for a confirmed
        action pinned to this obligation, with the capability and phase the closure predicate
        names, pinned to the obligation's current revision. A finished run, a sent message or
        a model claim is never a receipt. Kinds whose
        verifier does not exist yet (booking, payment, submission) stay open: `verifier_failed`.
        """
        with self._store.writer.transaction() as conn:
            current = self._repo.get(conn, ctx.owner_id, obligation_id)
            if current is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown obligation")
            expected = _RECEIPT_FOR_CLOSURE.get(current.closure)
            if expected is None:
                raise PaError(
                    ErrorCategory.VERIFIER_FAILED,
                    "no verified receipt can close this kind of obligation yet",
                )
            if current.state is ObligationState.CLOSED and current.receipt_id == receipt_id:
                return current  # a retry after a crash: already closed on this very receipt
            row = conn.execute(
                "SELECT r.capability, r.phase, r.origin, r.payload_hash, a.state,"
                " a.obligation_id, a.obligation_revision, a.payload_hash AS action_hash"
                " FROM action_receipts r"
                " JOIN actions a ON a.owner_id = r.owner_id AND a.action_id = r.action_id"
                " WHERE r.owner_id = ? AND r.receipt_id = ?",
                (ctx.owner_id, receipt_id),
            ).fetchone()
            if (
                row is None
                or (row["capability"], row["phase"]) != expected
                or row["origin"] != ReceiptOrigin.ACTION_CAUSED.value
                or row["payload_hash"] != row["action_hash"]
                or row["state"] != ActionState.CONFIRMED.value
                or row["obligation_id"] != current.obligation_id
                # The effect must have been planned against the obligation as it is now: a move
                # approved for revision 1 is no proof for a meeting revised since (review, 26 Oct).
                or row["obligation_revision"] != current.revision
            ):
                raise PaError(
                    ErrorCategory.VERIFIER_FAILED, "the receipt does not establish this closure"
                )
            closed = current.transitioned(
                TransitionCommand(
                    obligation_id=current.obligation_id,
                    expected_revision=expected_revision,
                    to_state=ObligationState.CLOSED,
                    reason="receipt verified",
                    receipt_id=receipt_id,
                    requested_at=max(now, current.updated_at),
                )
            )
            self._repo.update(conn, closed, current.revision)
            self._repo.insert_event(conn, closed, current.state, "receipt_verified", None, ())
            self._repo.cancel_reminders(conn, ctx.owner_id, closed.obligation_id, None)
            return closed

    # --- reads -----------------------------------------------------------------------------

    def get_obligation(self, ctx: TrustedContext, obligation_id: str) -> Obligation | None:
        return self._repo.get_obligation(ctx, obligation_id)

    def list_obligations(
        self, ctx: TrustedContext, state: ObligationState | None = None
    ) -> tuple[Obligation, ...]:
        return self._repo.list_obligations(ctx, state)

    def history(self, ctx: TrustedContext, obligation_id: str) -> tuple[ObligationEvent, ...]:
        return self._repo.history(ctx, obligation_id)

    def link_for_window(self, ctx: TrustedContext, window_id: str) -> StoredLink | None:
        return self._repo.link_for_window(ctx, window_id)

    def redactions(
        self, ctx: TrustedContext, obligation_id: str
    ) -> tuple[ObligationRedaction, ...]:
        return self._repo.redactions(ctx, obligation_id)


# The reminder derivation for code that writes an obligation revision in its own transaction
# (a watched site's deadline, AD-42): the same rule as every revision written here.
derive_reminder_in = ObligationService._derive_reminder
