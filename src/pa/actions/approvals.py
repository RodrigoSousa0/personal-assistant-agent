"""Exact, one-use owner approval (plan sections 6 and 9; AD-9, H-5, H-11).

An approval names the action ID, the payload hash from the preview and the one-use nonce. It is
recorded and the action moves to `ready` in one writer transaction, so a crash cannot leave a
consumed approval with no ready action or the reverse. Every refusal leaves the approval
unconsumed unless the action itself can no longer be approved, in which case the action is
closed (`expired`, `cancelled`) in the same transaction as the refusal. Foreign and missing
action IDs give the same `invalid_input`, so an ID reveals nothing about another owner.

`reissue` renews the approval of an action that is still awaiting it. The database keeps only
the nonce's hash and the notice that carried the clear nonce is redacted once sent, so a lost
approve line cannot be recovered; the owner asks the CLI for a new one. The old nonce stops
working, the window restarts, the action's content is unchanged and an audit row records the
hash that was replaced. It is a method of this service, never a chat command or a tool, and it
refuses every channel but the owner's CLI.

A `confirm_token` action (policy revision 3: the owner's chat turn asked for a calendar change
after third-party text entered the turn, or for the delete of an event with guests) is approved
another way. `issue_confirmation` mints a one-use token for the Yes/No buttons; only its SHA-256
is stored, it is bound to the action, its payload hash, the owner and the channel it was issued
for, and it lives ten minutes. `consume_confirmation` checks all of that and records the same
approval row the exact line would, in the same transaction that moves the action to `ready`.
The token is the button's `callback_data`; it never carries the payload hash, and the exact
approval line cannot approve such an action.

**One-tap background proposals (AD-30 12.2, D4.17d).** A proposal that John AI itself made (the
worker's preparation, the specialist, a schedule repair) is an `exact` action: it is approved by
the line `/approve <action> <hash> <nonce>`, and it still can be. `issue_proposal_button` also
mints a one-use button token for it, and the same `consume_confirmation` / `decline_confirmation`
answer it. The server-side row binds the token to the action ID and the payload hash, so a tap is
the exact owner approval: the same `approval_decisions` row the typed line writes, with the
payload hash and a `button:` provider message ID that names the button, and the action goes
`ready` in the same transaction. The nonce is stored only as a hash, so the token takes its place
as the one-use secret the owner holds: whichever of the typed line and the tap comes second finds
the action no longer awaiting and changes nothing. The proposal's origin and mode are untouched
(the evaluated pipeline still proposes `exact` actions from the `worker` path), the canonical
payload hash and the receipts are unchanged, and a Cancel is remembered like `/deny` (H-11), not
for ten minutes.

**Decisions from the app and the terminal (AD-38 R5.2, R5.3).** For the app, the one-use button
token of AD-30 12.2 is the app confirmation code: held in memory by `pa.appserver.codes`, bound to
the session, the subject and the digest. It is spent before an exact approve runs, and the proof
says so (`ProofVia.CODE`). A calendar Yes is a tap (R5.3, S2): the app's route builds a tap proof
(`ProofVia.TAP`) after it checked the authenticated loopback session, the live item and the
digest, so no caller approves on an ID and a hash alone, and a tap proof never approves an exact
action. A deny and a calendar No take no proof. `pa.appserver.codes` arrives with H1b-C; until
then nothing builds the proof.
`approve_exact_by_code`, `answer_confirmation_here` and `deny_exact_here` take the owner's `cli`
context (the app and the terminal both act as `cli`), re-check every stored fact in one writer
transaction and write the same `approval_decisions` row the line and the buttons write, with a
provider message ID that names the interface. They never read or write the nonce hash, never write
`approval_reissues` and touch no other token, so Telegram's button and the typed line keep working
until the decision is recorded; the first decision wins.
"""

from __future__ import annotations

import hmac
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pa.actions.policy import APPROVAL_LIFETIME, CONFIRMATION_LIFETIME, DECLINE_COOLDOWN
from pa.actions.proposals import (
    StoredAction,
    load_action,
    mode_problem,
    new_nonce,
    nonce_digest,
    obligation_pin_problem,
    set_state,
    spec_problem,
)
from pa.core.ids import ActionId
from pa.core.models import (
    ActionState,
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalMode,
    ApprovalReceipt,
    OwnerInterface,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.ops.recovery import connection_hold_refusal, hold_refusal

# Only the owner's own control surfaces decide; the worker and source text never do.
_DECIDING_CHANNELS = frozenset(
    {TrustedChannel.OWNER_CHAT, TrustedChannel.CLI, TrustedChannel.FIXTURE}
)
_MISMATCH = "the approval does not match the previewed action"
# Where a Yes/No button is shown: the Telegram chat and the John AI CLI (`y/N`). Never the worker.
_CONFIRMING_CHANNELS = frozenset({TrustedChannel.OWNER_CHAT, TrustedChannel.CLI})
# Who may put a background proposal's buttons in front of the owner: the worker that proposed it,
# or the owner's chat. Only the owner's chat answers them.
_BUTTON_ISSUERS = frozenset({TrustedChannel.WORKER, TrustedChannel.OWNER_CHAT})
# The modes a button answers: a chat write that needs a tap, and a background proposal.
_BUTTON_MODES = frozenset({ApprovalMode.CONFIRM_TOKEN, ApprovalMode.EXACT})
_UNKNOWN_CONFIRMATION = "unknown or unusable confirmation"


def _exact_mode_problem(action: StoredAction) -> PaError | None:
    """The exact approval line approves only an action stored for it. A direct action is never
    awaiting; a confirm-token one is approved by its token alone."""
    problem = mode_problem(action)
    if problem is not None:
        return problem
    if action.approval_mode is not ApprovalMode.EXACT:
        return PaError(ErrorCategory.PERMISSION_DENIED, "this action is approved another way")
    return None


class ProofVia(StrEnum):
    """How the owner's app or terminal session confirmed a subject and digest (AD-38 R5.3, S2).

    The two must never look alike: a `code` kind and the exact approval of a background proposal
    (R5.1 has no one-tap approve) accept `CODE` only."""

    CODE = "code"  # a typed app confirmation code matched in constant time and was spent
    TAP = "tap"  # an authenticated loopback session answered a tap kind; no code exists


@dataclass(frozen=True, slots=True)
class InterfaceCodeProof:
    """That the owner's authenticated app or terminal session confirmed this subject and digest.

    `via` says how. `ProofVia.CODE`: an app confirmation code matched in constant time for the
    session, the subject and the digest it was issued for, and was spent (one use).
    `ProofVia.TAP`: only that an authenticated loopback session answered a tap kind (a held edit,
    a calendar write, a skill undo) naming this subject and digest; no code exists. A `code` kind
    and `approve_exact_by_code` accept `CODE` only; `answer_confirmation_here` (a calendar write,
    a tap kind) accepts either.

    Built only by `pa.appserver.codes` (H1b-C adds the policy test that only that module builds
    it). `subject` is an action ID, or a confirmation ID; `digest` is the payload hash or the
    change digest it names."""

    subject: str
    digest: str
    interface: OwnerInterface
    via: ProofVia


class InterfaceRefusal(StrEnum):
    """Why an interface decision changed nothing (or only closed the action). A typed value, never
    an empty success; the route maps each to its own response."""

    UNKNOWN = "unknown"
    WRONG_MODE = "wrong_mode"
    ALREADY_DECIDED = "already_decided"
    EXPIRED = "expired"
    HASH_MISMATCH = "hash_mismatch"
    STALE = "stale"
    RECOVERY_HOLD = "recovery_hold"
    RESERVED = "reserved"


_INTERFACES = frozenset({OwnerInterface.APP, OwnerInterface.TERMINAL})


@dataclass(frozen=True, slots=True)
class ReissuedApproval:
    """A renewed approval. `nonce` is the clear value, handed to the caller once; only its
    SHA-256 is stored."""

    action_id: str
    payload_hash: str
    nonce: str = field(repr=False)
    expires_at: datetime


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

    def reissue(self, ctx: TrustedContext, action_id: str, now: datetime) -> ReissuedApproval:
        """A new one-use nonce and a fresh `APPROVAL_LIFETIME` window for an action awaiting
        approval; the previous nonce is dead from this commit on.

        CLI only: the new line is the owner's to read on a trusted surface, and no chat message,
        model or source text can ask for one. Refused for any other state, for an unknown or
        another owner's action, and while recovery holds the action's obligation, its source
        connection or its target connection. An action past its window is closed (`expired`),
        not renewed: a stale proposal needs a fresh one, not a longer life. Likewise for one
        whose obligation moved on (`cancelled`) or whose policy version changed.
        """
        if ctx.channel is not TrustedChannel.CLI:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only the owner's CLI can reissue")
        with self._store.writer.transaction() as conn:
            outcome = self._reissue_in(conn, ctx, action_id, now)
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    @staticmethod
    def _reissue_in(
        conn: sqlite3.Connection, ctx: TrustedContext, action_id: str, now: datetime
    ) -> ReissuedApproval | PaError:
        action = load_action(conn, ctx.owner_id, action_id)
        if action is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action")
        # Recovery fence first, as in the dispatch claim: while held, nothing here writes.
        held = hold_refusal(conn, action.owner_id, action.obligation_id)
        if (
            held is None
            and action.target_connection_id is not None
            and connection_hold_refusal(conn, action.owner_id, action.target_connection_id)
        ):
            held = PaError(
                ErrorCategory.PERMISSION_DENIED,
                "the instance is in recovery: the owner must release the target connection "
                "before this approval can be renewed",
            )
        if held is not None:
            raise held
        if action.state is not ActionState.AWAITING_APPROVAL or action.redacted:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "only an action awaiting approval can be reissued"
            )
        mode_error = _exact_mode_problem(action)
        if mode_error is not None:
            raise mode_error
        if (
            action.nonce_hash is None
            or conn.execute(
                "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
                (action.owner_id, action.action_id),
            ).fetchone()
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "a decision was already recorded")
        if now >= action.expires_at:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return PaError(ErrorCategory.APPROVAL_EXPIRED, "the approval window has passed")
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

        nonce = new_nonce()
        expires_at = now + APPROVAL_LIFETIME
        # Compare-and-set on the nonce that was read, so two concurrent reissues cannot both
        # win with a different hash each.
        cursor = conn.execute(
            "UPDATE actions SET nonce_hash = ?, expires_at = ?, updated_at = ?"
            " WHERE owner_id = ? AND action_id = ? AND state = ? AND nonce_hash = ?",
            (
                nonce_digest(nonce),
                to_text(expires_at),
                to_text(now),
                action.owner_id,
                action.action_id,
                ActionState.AWAITING_APPROVAL.value,
                action.nonce_hash,
            ),
        )
        if cursor.rowcount != 1:
            raise PaError(ErrorCategory.STALE_REVISION, "the action changed while being updated")
        # An open button token belongs to the approval just replaced.
        conn.execute(
            "UPDATE confirmation_tokens SET consumed_at = ?, outcome = 'superseded'"
            " WHERE owner_id = ? AND action_id = ? AND consumed_at IS NULL",
            (to_text(now), action.owner_id, action.action_id),
        )
        conn.execute(
            "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
            " new_expires_at, reissued_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                action.owner_id,
                action.action_id,
                ctx.channel.value,
                action.nonce_hash,
                to_text(expires_at),
                to_text(now),
            ),
        )
        return ReissuedApproval(
            action_id=action.action_id,
            payload_hash=action.payload_hash,
            nonce=nonce,
            expires_at=expires_at,
        )

    # --- confirmation tokens (policy revision 3) ------------------------------------------

    def issue_confirmation(self, ctx: TrustedContext, action_id: str, now: datetime) -> str:
        """The token for the Yes/No buttons of a `confirm_token` action awaiting its answer.

        Returned once; the database keeps only its hash. It is bound to this action, its payload
        hash, the owner and `ctx.channel` (the surface that shows the buttons), and expires after
        ten minutes or with the action, whichever is first. A second call replaces the first
        token, which stops working. Refused for any other mode or state, and for a channel that
        cannot show the owner a button."""
        if ctx.channel not in _CONFIRMING_CHANNELS:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this channel cannot ask the owner")
        with self._store.writer.transaction() as conn:
            outcome = self._issue_in(conn, ctx, action_id, now)
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    def issue_proposal_button(self, ctx: TrustedContext, action_id: str, now: datetime) -> str:
        """The token for the Confirm button of a background proposal (`exact` mode) awaiting the
        owner's approval, shown in the owner's Telegram chat.

        Like `issue_confirmation`, returned once, stored as a hash, bound to the action, its payload
        hash and the owner, valid ten minutes or until the action expires, and replacing an earlier
        token of the same action. It is for the owner's chat only (the row says `owner_chat`, so
        the terminal cannot spend it), and the worker that made the proposal may ask for it. A
        `confirm_token` action keeps its own entry point, and an automatic or direct one has no
        token."""
        if ctx.channel not in _BUTTON_ISSUERS:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this channel cannot ask the owner")
        with self._store.writer.transaction() as conn:
            outcome = self._issue_in(
                conn,
                ctx,
                action_id,
                now,
                mode=ApprovalMode.EXACT,
                channel=TrustedChannel.OWNER_CHAT,
            )
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    @staticmethod
    def _issue_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        action_id: str,
        now: datetime,
        *,
        mode: ApprovalMode = ApprovalMode.CONFIRM_TOKEN,
        channel: TrustedChannel | None = None,
    ) -> str | PaError:
        action = load_action(conn, ctx.owner_id, action_id)
        if action is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action")
        if action.state is not ActionState.AWAITING_APPROVAL or action.redacted:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the action is not awaiting an answer")
        mode_error = mode_problem(action)
        if mode_error is not None:
            raise mode_error
        if action.approval_mode is not mode:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this action does not use a token")
        if (
            mode is ApprovalMode.EXACT
            and conn.execute(
                "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
                (action.owner_id, action.action_id),
            ).fetchone()
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "a decision was already recorded")
        if now >= action.expires_at:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return PaError(ErrorCategory.APPROVAL_EXPIRED, "the approval window has passed")
        token = new_nonce()
        conn.execute(
            "UPDATE confirmation_tokens SET consumed_at = ?, outcome = 'superseded'"
            " WHERE owner_id = ? AND action_id = ? AND consumed_at IS NULL",
            (to_text(now), action.owner_id, action.action_id),
        )
        conn.execute(
            "INSERT INTO confirmation_tokens (token_hash, owner_id, action_id, payload_hash,"
            " channel, issued_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                nonce_digest(token),
                action.owner_id,
                action.action_id,
                action.payload_hash,
                (channel or ctx.channel).value,
                to_text(now),
                # A background proposal's button lives as long as the proposal: a late tap must
                # not be able to expire the action and take the typed `/approve` line with it.
                to_text(
                    action.expires_at
                    if mode is ApprovalMode.EXACT
                    else min(now + CONFIRMATION_LIFETIME, action.expires_at)
                ),
            ),
        )
        return token

    def consume_confirmation(
        self, ctx: TrustedContext, token_id: str, now: datetime
    ) -> ApprovalReceipt:
        """The owner pressed Yes: spend the token and move its action to `ready`.

        `ctx` carries the owner and the channel the answer came from. Every refusal raises a typed
        `PaError` and dispatches nothing: an unknown token or another owner's (`invalid_input`,
        the same for both), a token issued for another channel, a token already used
        (`permission_denied`), an expired one (`approval_expired`, which also expires the
        action). A refusal for the wrong owner or channel leaves the token unspent."""
        with self._store.writer.transaction() as conn:
            outcome = self._answer_in(conn, ctx, token_id, now, approve=True)
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    def decline_confirmation(
        self, ctx: TrustedContext, token_id: str, now: datetime
    ) -> ApprovalReceipt:
        """The owner pressed No: spend the token and deny the action. The refusal is remembered
        (H-11) for `DECLINE_COOLDOWN` only, so the same exact change is not put again at once but
        the owner can still ask for it a few minutes later."""
        with self._store.writer.transaction() as conn:
            outcome = self._answer_in(conn, ctx, token_id, now, approve=False)
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    def _answer_in(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        token_id: str,
        now: datetime,
        *,
        approve: bool,
    ) -> ApprovalReceipt | PaError:
        if ctx.channel not in _CONFIRMING_CHANNELS:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this channel cannot answer")
        digest = nonce_digest(token_id)
        row = conn.execute(
            "SELECT * FROM confirmation_tokens WHERE token_hash = ? AND owner_id = ?",
            (digest, ctx.owner_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, _UNKNOWN_CONFIRMATION)
        if row["channel"] != ctx.channel.value:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the confirmation was not issued for this channel"
            )
        if row["outcome"] is not None:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the confirmation was already used")
        action = load_action(conn, ctx.owner_id, row["action_id"])
        if action is None or action.state is not ActionState.AWAITING_APPROVAL or action.redacted:
            _spend(conn, digest, "expired", now)
            return PaError(ErrorCategory.PERMISSION_DENIED, "the action is no longer awaiting")
        if now >= from_text(row["expires_at"]):
            _spend(conn, digest, "expired", now)
            # Only a chat write's token ends its action; an exact action has its own window
            # and the typed line, which a stale tap must not close.
            if action.approval_mode is not ApprovalMode.EXACT:
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return PaError(ErrorCategory.APPROVAL_EXPIRED, "the confirmation has expired")
        # Defence in depth: the token names the payload it was issued for, and the stored mode
        # must still be the one policy derives. The comparison is constant-time like the nonce's.
        if not hmac.compare_digest(row["payload_hash"].encode(), action.payload_hash.encode()):
            raise PaError(ErrorCategory.PERMISSION_DENIED, _MISMATCH)
        mode_error = mode_problem(action)
        if mode_error is None and action.approval_mode not in _BUTTON_MODES:
            mode_error = PaError(
                ErrorCategory.PERMISSION_DENIED, "this action does not use a token"
            )
        if mode_error is not None:
            raise mode_error
        if approve:
            spec_error = spec_problem(action)
            if spec_error is not None:
                _spend(conn, digest, "expired", now)
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
                return spec_error
            pin_error = obligation_pin_problem(
                conn, action.owner_id, action.obligation_id, action.obligation_revision
            )
            if pin_error is not None:
                _spend(conn, digest, "expired", now)
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.CANCELLED, now)
                return pin_error
        _spend(conn, digest, "approved" if approve else "declined", now)
        # The receipt names the button: `button:` for a background proposal (the exact approval
        # given with a tap), `confirm:` for an owner-chat write that asked first.
        exact = action.approval_mode is ApprovalMode.EXACT
        message_id = ("button:" if exact else "confirm:") + digest.removeprefix("sha256:")[:24]
        if not approve:
            return self._deny(
                conn,
                action,
                ApprovalDecision(
                    owner_id=ctx.owner_id,
                    channel=ctx.channel,
                    provider_message_id=message_id,
                    action_id=ActionId(action.action_id),
                    decision=ApprovalDecisionKind.DENY,
                    received_at=now,
                ),
                now,
                # A No to a chat write is a question put in passing (ten minutes); a Cancel of a
                # background proposal is a standing decision about it, like `/deny` (H-11).
                until=None if exact else now + DECLINE_COOLDOWN,
            )
        _insert_decision_row(
            conn,
            action,
            ApprovalDecisionKind.APPROVE,
            ctx.channel,
            message_id,
            action.payload_hash,
            now,
        )
        return self._ready_or_cancel(conn, action, now)

    # --- decisions from the app and the terminal (AD-38 R5.2, R5.3) -----------------------

    def approve_exact_by_code(
        self, ctx: TrustedContext, proof: InterfaceCodeProof, now: datetime
    ) -> ApprovalReceipt | InterfaceRefusal:
        """The exact approval of a background proposal, given with a spent app code.

        `proof` names the action and the payload hash the code was issued for, and must record a
        spent code (`ProofVia.CODE`): R5.1 has no one-tap approve, so a tap proof is a programming
        error and raises `permission_denied` before anything is read or written. Every stored fact
        is checked again (order in `_decide_here_in`). The provider message ID is
        `<interface>:button:<hex24>`. The action goes `ready`; nothing is dispatched."""
        if proof.via is not ProofVia.CODE:
            # A programming error, never a response: a tap never approves a background proposal.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "an exact approval needs a spent app code"
            )
        return self._decide_here(
            ctx,
            action_id=proof.subject,
            payload_hash=proof.digest,
            interface=proof.interface,
            mode=ApprovalMode.EXACT,
            approve=True,
            label="button",
            now=now,
        )

    def answer_confirmation_here(
        self,
        ctx: TrustedContext,
        *,
        action_id: str,
        payload_hash: str,
        approve: bool,
        interface: OwnerInterface,
        proof: InterfaceCodeProof | None = None,
        now: datetime,
    ) -> ApprovalReceipt | InterfaceRefusal:
        """The Yes or No of a `confirm_token` action (a calendar write that needs a tap), given
        in the app or the terminal. A Yes needs a proof, a tap proof or a code proof (a calendar
        write is a tap kind, R5.3): its subject must name this action and its digest and interface
        must match, or the call is refused with `HASH_MISMATCH` and writes nothing (no caller can
        approve on an ID and hash alone). A No needs none and is remembered for `DECLINE_COOLDOWN`
        only, as a Telegram No is."""
        return self._decide_here(
            ctx,
            action_id=action_id,
            payload_hash=payload_hash,
            interface=interface,
            mode=ApprovalMode.CONFIRM_TOKEN,
            approve=approve,
            label="confirm",
            proof=proof,
            now=now,
        )

    def deny_exact_here(
        self,
        ctx: TrustedContext,
        *,
        action_id: str,
        payload_hash: str,
        interface: OwnerInterface,
        now: datetime,
    ) -> ApprovalReceipt | InterfaceRefusal:
        """The owner's No to a background proposal, from the app or the terminal. Checks the
        payload hash in constant time and remembers the refusal like `/deny` (H-11), with no end."""
        return self._decide_here(
            ctx,
            action_id=action_id,
            payload_hash=payload_hash,
            interface=interface,
            mode=ApprovalMode.EXACT,
            approve=False,
            label="deny",
            now=now,
        )

    def _decide_here(
        self,
        ctx: TrustedContext,
        *,
        action_id: str,
        payload_hash: str,
        interface: OwnerInterface,
        mode: ApprovalMode,
        approve: bool,
        label: str,
        now: datetime,
        proof: InterfaceCodeProof | None = None,
    ) -> ApprovalReceipt | InterfaceRefusal:
        if ctx.channel is not TrustedChannel.CLI or interface not in _INTERFACES:
            # A programming error, never a response: only the app and the terminal call this.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "only the app or the terminal can decide here"
            )
        with self._store.writer.transaction() as conn:
            return self._decide_here_in(
                conn,
                ctx,
                action_id=action_id,
                payload_hash=payload_hash,
                interface=interface,
                mode=mode,
                approve=approve,
                label=label,
                now=now,
                proof=proof,
            )

    def _decide_here_in(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        *,
        action_id: str,
        payload_hash: str,
        interface: OwnerInterface,
        mode: ApprovalMode,
        approve: bool,
        label: str,
        now: datetime,
        proof: InterfaceCodeProof | None = None,
    ) -> ApprovalReceipt | InterfaceRefusal:
        """The one transaction. Order: the owner's action; the recovery fence (stricter than a
        Telegram tap's, which has none: fail closed); mode; still awaiting and undecided; window;
        payload hash in constant time; for an approve, the spec and the obligation pin. Refusals
        are returned, not raised, so a closing write (`expired`, `cancelled`) commits with them."""
        action = load_action(conn, ctx.owner_id, action_id)
        if action is None:
            return InterfaceRefusal.UNKNOWN
        held = hold_refusal(conn, action.owner_id, action.obligation_id) is not None
        if not held and action.target_connection_id is not None:
            held = (
                connection_hold_refusal(conn, action.owner_id, action.target_connection_id)
                is not None
            )
        if held:
            return InterfaceRefusal.RECOVERY_HOLD
        if mode_problem(action) is not None or action.approval_mode is not mode:
            return InterfaceRefusal.WRONG_MODE
        if (
            action.state is not ActionState.AWAITING_APPROVAL
            or action.redacted
            or conn.execute(
                "SELECT 1 FROM approval_decisions WHERE owner_id = ? AND action_id = ?",
                (action.owner_id, action.action_id),
            ).fetchone()
        ):
            return InterfaceRefusal.ALREADY_DECIDED
        if now >= action.expires_at:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
            return InterfaceRefusal.EXPIRED
        if not hmac.compare_digest(payload_hash.encode(), action.payload_hash.encode()):
            return InterfaceRefusal.HASH_MISMATCH
        if (
            approve
            and mode is ApprovalMode.CONFIRM_TOKEN
            and not _proof_matches(proof, action, interface)
        ):
            # A calendar Yes is never approved on an ID and hash alone; same typed refusal.
            return InterfaceRefusal.HASH_MISMATCH
        if approve:
            if spec_problem(action) is not None:
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.EXPIRED, now)
                return InterfaceRefusal.EXPIRED
            if (
                obligation_pin_problem(
                    conn, action.owner_id, action.obligation_id, action.obligation_revision
                )
                is not None
            ):
                set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.CANCELLED, now)
                return InterfaceRefusal.STALE

        digest = _insert_spent_audit_token(conn, action, approve, now)
        message_id = f"{interface.value}:{label}:{digest.removeprefix('sha256:')[:24]}"
        if not approve:
            return self._deny(
                conn,
                action,
                ApprovalDecision(
                    owner_id=ctx.owner_id,
                    channel=ctx.channel,
                    provider_message_id=message_id,
                    action_id=ActionId(action.action_id),
                    decision=ApprovalDecisionKind.DENY,
                    payload_hash=action.payload_hash,
                    received_at=now,
                ),
                now,
                until=None if mode is ApprovalMode.EXACT else now + DECLINE_COOLDOWN,
            )
        _insert_decision_row(
            conn,
            action,
            ApprovalDecisionKind.APPROVE,
            ctx.channel,
            message_id,
            action.payload_hash,
            now,
        )
        result = self._ready_or_cancel(conn, action, now)
        return InterfaceRefusal.RESERVED if isinstance(result, PaError) else result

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
        conn: sqlite3.Connection,
        action: StoredAction,
        decision: ApprovalDecision,
        now: datetime,
        until: datetime | None = None,
    ) -> ApprovalReceipt:
        _insert_decision(conn, action, decision)
        set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.DENIED, now)
        # A refusal is remembered by exact intent and payload (H-11), so a retry, a new action
        # ID or an unrelated later message does not ask again. A changed payload hashes
        # differently and is a new proposal.
        conn.execute(
            "INSERT INTO rejection_controls (owner_id, logical_effect_key, payload_hash,"
            " action_id, rejected_at, until) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (owner_id, logical_effect_key, payload_hash) DO UPDATE SET"
            " action_id = excluded.action_id, rejected_at = excluded.rejected_at,"
            " until = excluded.until",
            (
                action.owner_id,
                action.logical_effect_key,
                action.payload_hash,
                action.action_id,
                to_text(now),
                None if until is None else to_text(until),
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
        mode_error = _exact_mode_problem(action)
        if mode_error is not None:
            raise mode_error
        pin_error = obligation_pin_problem(
            conn, action.owner_id, action.obligation_id, action.obligation_revision
        )
        if pin_error is not None:
            set_state(conn, action, ActionState.AWAITING_APPROVAL, ActionState.CANCELLED, now)
            return pin_error

        _insert_decision(conn, action, decision)
        return ApprovalService._ready_or_cancel(conn, action, now)

    @staticmethod
    def _ready_or_cancel(
        conn: sqlite3.Connection, action: StoredAction, now: datetime
    ) -> ApprovalReceipt | PaError:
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
    _insert_decision_row(
        conn,
        action,
        decision.decision,
        decision.channel,
        decision.provider_message_id,
        decision.payload_hash,
        decision.received_at,
    )


def _insert_decision_row(
    conn: sqlite3.Connection,
    action: StoredAction,
    kind: ApprovalDecisionKind,
    channel: TrustedChannel,
    provider_message_id: str,
    payload_hash: str | None,
    received_at: datetime,
) -> None:
    conn.execute(
        "INSERT INTO approval_decisions (owner_id, action_id, decision, channel,"
        " provider_message_id, payload_hash, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            action.owner_id,
            action.action_id,
            kind.value,
            channel.value,
            provider_message_id,
            payload_hash,
            to_text(received_at),
        ),
    )


def _proof_matches(
    proof: InterfaceCodeProof | None, action: StoredAction, interface: OwnerInterface
) -> bool:
    """Whether `proof` names this action, this payload and this interface. Either `via` passes:
    only a calendar Yes (a tap kind) calls this. Every comparison runs (no early exit on the first
    difference) and is constant-time."""
    if proof is None:
        return False
    subject_ok = hmac.compare_digest(proof.subject.encode(), action.action_id.encode())
    digest_ok = hmac.compare_digest(proof.digest.encode(), action.payload_hash.encode())
    return subject_ok and digest_ok and proof.interface is interface


def _insert_spent_audit_token(
    conn: sqlite3.Connection, action: StoredAction, approve: bool, now: datetime
) -> str:
    """Write the row that records an app code's spend, born spent, and return its hash.

    This row is an audit record of the app code's spend, not a secret the owner holds: nobody can
    present it, because its clear value is drawn and discarded here. It is born spent
    (`consumed_at` and `outcome` together, as migration 029 requires) on the `cli` channel, and it
    lives as long as the action, so `expires_at > issued_at` holds."""
    digest = nonce_digest(new_nonce())
    conn.execute(
        "INSERT INTO confirmation_tokens (token_hash, owner_id, action_id, payload_hash, channel,"
        " issued_at, expires_at, consumed_at, outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            digest,
            action.owner_id,
            action.action_id,
            action.payload_hash,
            TrustedChannel.CLI.value,
            to_text(now),
            to_text(action.expires_at),
            to_text(now),
            "approved" if approve else "declined",
        ),
    )
    return digest


def _spend(conn: sqlite3.Connection, digest: str, outcome: str, now: datetime) -> None:
    """Mark a token used. Compare-and-set on `consumed_at IS NULL`, so two presses of one button
    cannot both win."""
    cursor = conn.execute(
        "UPDATE confirmation_tokens SET consumed_at = ?, outcome = ?"
        " WHERE token_hash = ? AND consumed_at IS NULL",
        (to_text(now), outcome, digest),
    )
    if cursor.rowcount != 1:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the confirmation was already used")
