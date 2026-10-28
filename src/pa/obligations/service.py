"""`create_or_link_obligation`: the only path that allocates obligation IDs and writes obligation
state, history, link records and the reminders derived from them (plan sections 6-8, H-3).

The decision rules are pure functions over core records (`decide`, `plan_link`) so they are tested
without a database. `ObligationService` runs one command's reads and writes inside one writer
transaction, with no model call, network or file I/O in it. Similarity never merges: a
non-null `when_key` that differs from every stored key makes a new obligation, so Christmas and
Easter in one chat stay separate.
"""

from __future__ import annotations

import sqlite3
import zoneinfo
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.canonical import stable_key
from pa.core.clock import OWNER_TIMEZONE
from pa.core.ids import JobId, ObligationId, new_id
from pa.core.models import (
    CLOSURE_FOR_KIND,
    ActionState,
    CapabilityId,
    ClosurePredicate,
    EvidenceRef,
    Job,
    JobKind,
    JobState,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    Obligation,
    ObligationLinkCommand,
    ObligationState,
    ReceiptOrigin,
    ReceiptPhase,
    RetentionState,
    TransitionCommand,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.obligations import (
    ObligationEvent,
    ObligationRedaction,
    ObligationRepository,
    StoredLink,
)
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.obligations.reminders import heads_up_time, reminder_time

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
) -> Decision:
    """Pick what a command does, from the obligation sharing its creation key (any state) and
    the owner's open obligations of the same kind in the same chat."""
    if command.intent is LinkIntent.CANCEL:
        if same_key is not None and is_open(same_key.state):
            return Decision(Action.CANCEL, same_key)
        # "Afinal no Natal..." quotes "no Natal", so its key never equals "Natal": with one
        # open candidate in the chat the cancel can only mean that one.
        if len(open_candidates) == 1:
            return Decision(Action.CANCEL, open_candidates[0])
        return Decision(Action.NO_MATCH if not open_candidates else Action.AMBIGUOUS, None)
    if same_key is not None:
        if is_open(same_key.state):
            return Decision(Action.LINK, same_key)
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
    return Decision(Action.CREATE, None)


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
        decision = decide(
            command,
            repo.by_creation_key(conn, ctx.owner_id, command.creation_key),
            repo.open_candidates(
                conn, ctx.owner_id, command.connection_id, command.resource_id, command.kind
            ),
        )
        if decision.target is not None:
            # Cancelling may rest on support that was since erased: it removes work and cannot
            # resurrect content. Link and reopen keep failing closed (plan 24.8).
            repo.require_evidence(
                conn,
                command,
                decision.target.evidence,
                allow_erased=decision.action is Action.CANCEL,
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

    def _derive_reminder(
        self,
        conn: sqlite3.Connection,
        obligation: Obligation,
        requested_at: datetime,
    ) -> None:
        active = obligation.state is ObligationState.ACTIVE
        self._repo.cancel_reminders(
            conn,
            obligation.owner_id,
            obligation.obligation_id,
            obligation.revision if active else None,
        )
        if not active or self._repo.has_reminder(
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
