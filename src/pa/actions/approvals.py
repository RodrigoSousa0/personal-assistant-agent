"""Exact, one-use owner approval (plan sections 6 and 9; AD-9, H-5, H-11).

An approval names the action ID, the payload hash from the preview and the one-use nonce. It is
recorded and the action moves to `ready` in one writer transaction, so a crash cannot leave a
consumed approval with no ready action or the reverse. Every refusal leaves the approval
unconsumed unless the action itself can no longer be approved, in which case the action is
closed (`expired`, `cancelled`) in the same transaction as the refusal. Foreign and missing
action IDs give the same `invalid_input`, so an ID reveals nothing about another owner.
"""

from __future__ import annotations

import hmac
import sqlite3
from datetime import datetime

from pa.actions.proposals import (
    StoredAction,
    load_action,
    nonce_digest,
    obligation_pin_problem,
    set_state,
    spec_problem,
)
from pa.core.models import (
    ActionState,
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalReceipt,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store

# Only the owner's own control surfaces decide; the worker and source text never do.
_DECIDING_CHANNELS = frozenset(
    {TrustedChannel.OWNER_CHAT, TrustedChannel.CLI, TrustedChannel.FIXTURE}
)
_MISMATCH = "the approval does not match the previewed action"


class ApprovalService:
    def __init__(self, store: Store) -> None:
        self._store = store

    def record(
        self, ctx: TrustedContext, decision: ApprovalDecision, now: datetime
    ) -> ApprovalReceipt:
        if ctx.channel not in _DECIDING_CHANNELS or decision.channel not in _DECIDING_CHANNELS:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this channel cannot decide actions")
        if decision.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the decision is for another owner")
        with self._store.writer.transaction() as conn:
            outcome = self._decide(conn, ctx, decision, now)
        # Refusals that also closed the action are returned, not raised inside the
        # transaction, so the closing write commits before the caller sees the error.
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    def _decide(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        decision: ApprovalDecision,
        now: datetime,
    ) -> ApprovalReceipt | PaError:
        action = load_action(conn, ctx.owner_id, decision.action_id)
        if action is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action")
        if action.state is not ActionState.AWAITING_APPROVAL or action.redacted:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "already decided or not awaiting approval"
            )
        if now >= action.expires_at:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return PaError(ErrorCategory.APPROVAL_EXPIRED, "the approval window has passed")
        if conn.execute(
            "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
            (ctx.owner_id, action.action_id),
        ).fetchone():
            raise PaError(ErrorCategory.PERMISSION_DENIED, "a decision was already recorded")

        if decision.decision is ApprovalDecisionKind.DENY:
            return self._deny(conn, action, decision, now)
        return self._approve(conn, action, decision, now)

    @staticmethod
    def _deny(
        conn: sqlite3.Connection, action: StoredAction, decision: ApprovalDecision, now: datetime
    ) -> ApprovalReceipt:
        _insert_decision(conn, action, decision)
        set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.DENIED, now)
        # A refusal is remembered by exact intent and payload (H-11), so a retry, a new action
        # ID or an unrelated later message does not ask again. A changed payload hashes
        # differently and is a new proposal.
        conn.execute(
            "INSERT INTO rejection_controls (owner_id, logical_effect_key, payload_hash,"
            " action_id, rejected_at, until) VALUES (?, ?, ?, ?, ?, NULL)"
            " ON CONFLICT (owner_id, logical_effect_key, payload_hash) DO UPDATE SET"
            " action_id = excluded.action_id, rejected_at = excluded.rejected_at, until = NULL",
            (
                action.owner_id,
                action.logical_effect_key,
                action.payload_hash,
                action.action_id,
                to_text(now),
            ),
        )
        return ApprovalReceipt(
            action_id=action.action_id,
            decision=ApprovalDecisionKind.DENY,
            state=ActionState.DENIED,
            recorded_at=now,
        )

    @staticmethod
    def _approve(
        conn: sqlite3.Connection, action: StoredAction, decision: ApprovalDecision, now: datetime
    ) -> ApprovalReceipt | PaError:
        # Compared as bytes in constant time; one message for both so a guess learns nothing.
        hash_ok = hmac.compare_digest(
            (decision.payload_hash or "").encode(), action.payload_hash.encode()
        )
        nonce_ok = action.nonce_hash is not None and hmac.compare_digest(
            nonce_digest(decision.nonce or "").encode(), action.nonce_hash.encode()
        )
        if not (hash_ok and nonce_ok):
            raise PaError(ErrorCategory.PERMISSION_DENIED, _MISMATCH)

        spec_error = spec_problem(action)
        if spec_error is not None:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return spec_error
        pin_error = obligation_pin_problem(
            conn, action.owner_id, action.obligation_id, action.obligation_revision
        )
        if pin_error is not None:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.CANCELLED, now)
            return pin_error

        _insert_decision(conn, action, decision)
        try:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.READY, now)
        except sqlite3.IntegrityError:
            # The partial unique index reserves one intent per logical effect: an equivalent
            # action is already ready or beyond. This one can never dispatch.
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.CANCELLED, now)
            return PaError(
                ErrorCategory.AMBIGUOUS, "an equivalent action is already reserved for this effect"
            )
        return ApprovalReceipt(
            action_id=action.action_id,
            decision=ApprovalDecisionKind.APPROVE,
            state=ActionState.READY,
            recorded_at=now,
        )


def _insert_decision(
    conn: sqlite3.Connection, action: StoredAction, decision: ApprovalDecision
) -> None:
    conn.execute(
        "INSERT INTO approval_decisions (owner_id, action_id, decision, channel,"
        " provider_message_id, payload_hash, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            action.owner_id,
            action.action_id,
            decision.decision.value,
            decision.channel.value,
            decision.provider_message_id,
            decision.payload_hash,
            to_text(decision.received_at),
        ),
    )
