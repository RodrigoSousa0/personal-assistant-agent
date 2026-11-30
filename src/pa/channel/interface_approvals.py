"""What the app's approval routes read about one background proposal (AD-38 H1b-D).

A background proposal is an `exact` action: John prepared it, and only the owner's exact one-use
approval of its ID, payload hash and nonce makes it `ready`. The app never holds the nonce. It
shows the card here, and the decision itself is `ApprovalService.approve_exact_by_code`, called by
`pa.appserver.approve` with a proof of a spent app code. This module only reads the stored action
(every SQL on `actions` for the approval routes lives here, never in `pa.appserver`) and, for one
case, closes an action whose approval window has passed.

It decides nothing and never reads or writes a nonce, a stored approval line or a reissue. A
`confirm_token` action (a calendar write held for a tap) is not an approval here: it is unknown to
every function below, so mode separation holds at the read.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.actions.proposals import StoredAction, load_action, set_state
from pa.channel.card_parts import Origin, Part, action_label, action_parts
from pa.core.models import ActionState, ApprovalMode, CapabilityId, TrustedContext
from pa.core.results import PaError
from pa.db.store import Store
from pa.ops.recovery import connection_hold_refusal, hold_refusal


class ApprovalState(StrEnum):
    LIVE = "live"  # awaiting the owner's exact approval, window open
    DECIDED = "decided"  # a decision was recorded, or the action is no longer awaiting
    EXPIRED = "expired"  # the approval window has passed
    UNKNOWN = "unknown"  # no such action for this owner, redacted, or not an exact action


@dataclass(frozen=True, slots=True)
class Lookup:
    state: ApprovalState
    payload_hash: str = ""
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Card:
    """The approval card of one action: a closed label and typed parts, never a model's prose."""

    action_id: str
    label: str
    task_id: str | None
    preview: tuple[Part, ...]
    payload_hash: str
    expires_at: datetime


class InterfaceApprovals:
    def __init__(self, store: Store) -> None:
        self._store = store

    def lookup(self, ctx: TrustedContext, action_id: str, now: datetime) -> Lookup:
        """Where an action stands, without changing anything. An unknown action, another
        owner's, a redacted one and a `confirm_token` one are all `UNKNOWN`."""
        action, decided = self._read(ctx, action_id)
        if action is None or action.redacted or action.approval_mode is not ApprovalMode.EXACT:
            return Lookup(ApprovalState.UNKNOWN)
        if decided:
            return Lookup(ApprovalState.DECIDED)
        if action.state is ActionState.EXPIRED or (
            action.state is ActionState.AWAITING_APPROVAL and now >= action.expires_at
        ):
            return Lookup(ApprovalState.EXPIRED, expires_at=action.expires_at)
        if action.state is not ActionState.AWAITING_APPROVAL:
            return Lookup(ApprovalState.DECIDED)
        return Lookup(ApprovalState.LIVE, action.payload_hash, action.expires_at)

    def card(self, ctx: TrustedContext, action_id: str, now: datetime) -> Card | None:
        """The card of a live action, or None for any other (the route answers `404`). An action
        whose arguments cannot be drawn as parts is left out, not guessed."""
        action, decided = self._read(ctx, action_id)
        if (
            action is None
            or action.redacted
            or decided
            or action.approval_mode is not ApprovalMode.EXACT
            or action.state is not ActionState.AWAITING_APPROVAL
            or now >= action.expires_at
        ):
            return None
        # A created event's title is a model's; a moved or deleted event's title was copied from
        # the calendar, where another person may have written it. Unknown takes the lower origin.
        origin = (
            Origin.MODEL
            if action.capability is CapabilityId.CALENDAR_CREATE_EVENT
            else Origin.THIRD_PARTY
        )
        try:
            payload = action.payload  # may raise on a stored document that does not validate
            if payload is None:
                return None
            label = action_label(action.capability)
            parts = action_parts(action.capability, payload.arguments, title_origin=origin)
        except (PaError, ValueError):
            return None
        task = action.task_ref or (
            None if action.obligation_id is None else str(action.obligation_id)
        )
        return Card(
            action_id=str(action.action_id),
            label=label,
            task_id=task,
            preview=tuple(parts),
            payload_hash=action.payload_hash,
            expires_at=action.expires_at,
        )

    def close_if_late(self, ctx: TrustedContext, action_id: str, now: datetime) -> None:
        """Mark an undecided exact action whose window has passed as `expired`, as the decision
        methods do when they meet one. Never during a recovery hold (nothing is written then) and
        never an action that moved on meanwhile (a compare-and-set on the state)."""
        with self._store.writer.transaction() as conn:
            action = load_action(conn, ctx.owner_id, action_id)
            if (
                action is None
                or action.redacted
                or action.approval_mode is not ApprovalMode.EXACT
                or action.state is not ActionState.AWAITING_APPROVAL
                or now < action.expires_at
            ):
                return
            held = hold_refusal(conn, action.owner_id, action.obligation_id) is not None
            if not held and action.target_connection_id is not None:
                held = (
                    connection_hold_refusal(conn, action.owner_id, action.target_connection_id)
                    is not None
                )
            if held or _decision_exists(conn, action):
                return
            try:
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            except PaError:
                return  # it changed while being read: whoever changed it decided

    def _read(self, ctx: TrustedContext, action_id: str) -> tuple[StoredAction | None, bool]:
        with self._store.db.reader() as conn:
            action = load_action(conn, ctx.owner_id, action_id)
            if action is None:
                return None, False
            return action, _decision_exists(conn, action)


def _decision_exists(conn: sqlite3.Connection, action: StoredAction) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
            (action.owner_id, action.action_id),
        ).fetchone()
        is not None
    )


__all__ = ["ApprovalState", "Card", "InterfaceApprovals", "Lookup"]
