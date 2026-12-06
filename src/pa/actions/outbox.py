"""The dispatch outbox: atomic claim, one provider call, recorded outcome (plan sections 8, 24.2
and 24.8; AD-10, AD-11, H-2, H-15).

A dispatch is three steps with the provider call alone in the middle:

0. **Hold** (D11.3a): an adapter that says it must not send now (`SendHold`: a flood wait, a
   blocked chat) stops the dispatch with a `known_not_sent` `PaError` before anything is written.
1. **Claim** (one writer transaction): re-check that the action is `ready`, not redacted, not
   expired, still matches the registry and policy, its pinned obligation is unchanged and its
   target connection (if any) is still active, at the generation it was proposed against and not
   held by recovery (`known_not_sent` otherwise, with nothing written); then insert the attempt
   (with a random claim token) and move the action to `dispatching`.
2. **Call** the adapter outside any transaction, with the typed payload and the action ID as the
   correlation. No hidden retry exists at this layer: one call per claim.
3. **Settle** (one writer transaction): write the attempt outcome and the action state; on a
   confirmed outcome also the verified receipt and, for owner notices, the sent-message ID that
   lets the transport echo be recognised.

Outcomes are `confirmed`, `known_not_sent` (a typed `KnownNotSent`, provably nothing happened) and
`unknown` (anything else after the call began). An `unknown` action is never dispatched again by
code: only `reconcile` can resolve it, and only from provider evidence that matches exactly.
A crash between claim and settle leaves an attempt without an outcome; `recover_in_flight` turns
it into `unknown` at the next start.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pa.actions.adapters import (
    AdapterAck,
    EffectAdapter,
    KnownNotSent,
    effect_content_hash,
    send_hold,
)
from pa.actions.policy import CapabilitySpec, spec_for
from pa.actions.proposals import (
    StoredAction,
    load_action,
    mode_problem,
    obligation_pin_problem,
    set_state,
    spec_problem,
)
from pa.actions.receipts import verify
from pa.core.canonical import payload_hash as hash_payload
from pa.core.ids import ActionId, new_id
from pa.core.models import (
    ActionPayload,
    ActionReceipt,
    ActionState,
    ApprovalDecisionKind,
    ApprovalMode,
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    DispatchResult,
    EffectClass,
    TrustedContext,
)
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.db.writer import DatabaseBusy
from pa.ops.recovery import approval_expired_by_recovery, connection_hold_refusal, hold_refusal

CONNECTION_UNAVAILABLE = "connection_unavailable"  # `actions.cancel_reason`, migration 020
# The settle after a provider call is retried this many times while the database is busy, waiting
# `SETTLE_BACKOFF_S` times the try number in between. Database only: the provider is not asked
# again. Without it a send that went out stays `dispatching` and becomes `unknown` at restart.
SETTLE_TRIES = 4
SETTLE_BACKOFF_S = 0.25

_FAILURE_CATEGORY = {
    DispatchOutcome.KNOWN_NOT_SENT: ErrorCategory.KNOWN_NOT_SENT,
    DispatchOutcome.UNKNOWN: ErrorCategory.UNKNOWN_AFTER_DISPATCH,
}
_FAILED_STATE = {
    DispatchOutcome.KNOWN_NOT_SENT: ActionState.KNOWN_NOT_SENT,
    DispatchOutcome.UNKNOWN: ActionState.UNKNOWN,
}


@dataclass(frozen=True, slots=True)
class _Claim:
    action: StoredAction
    payload: ActionPayload
    spec: CapabilitySpec
    attempt: int
    token: str


class Outbox:
    def __init__(self, store: Store) -> None:
        self._store = store

    # --- dispatch ---------------------------------------------------------------------------

    def dispatch(
        self, ctx: TrustedContext, action_id: ActionId, adapter: EffectAdapter, now: datetime
    ) -> DispatchResult:
        """Send a `ready` action once. Raises a typed `PaError` when it may not be sent
        (`approval_expired`, `stale_revision`, `permission_denied`); a provider failure is a
        `DispatchResult` with `known_not_sent` or `unknown`, never an exception."""
        return self._run(ctx, action_id, adapter, now, retry=False)

    def discard_unsent_memory(
        self, ctx: TrustedContext, action_id: ActionId, now: datetime
    ) -> None:
        """Cancel a `/memory` piece that was not sent (a held channel stops it before any attempt)
        and drop its payload and preview: the owner asks again, and a note forgotten later must
        not live on in a view nobody will send. A piece that was sent or may have been is left
        to its own settle. Nothing here sends."""
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE actions SET state = ?, updated_at = ?, payload_json = NULL, preview = NULL,"
                " redacted = 1 WHERE owner_id = ? AND action_id = ? AND capability = ?"
                " AND json_extract(payload_json, '$.arguments.template') = ?"
                " AND state IN (?, ?, ?, ?)",
                (
                    ActionState.CANCELLED.value,
                    to_text(now),
                    ctx.owner_id,
                    action_id,
                    CapabilityId.NOTIFY_OWNER.value,
                    MEMORY_TEMPLATE,
                    ActionState.PROPOSED.value,
                    ActionState.AWAITING_APPROVAL.value,
                    ActionState.READY.value,
                    ActionState.KNOWN_NOT_SENT.value,
                ),
            )

    def retry_known_not_sent(
        self, ctx: TrustedContext, action_id: ActionId, adapter: EffectAdapter, now: datetime
    ) -> DispatchResult:
        """A new attempt of the same intent after a provable non-send, where the capability
        allows it. Every claim check runs again; no new action and no new consent exist."""
        return self._run(ctx, action_id, adapter, now, retry=True)

    def _run(
        self,
        ctx: TrustedContext,
        action_id: ActionId,
        adapter: EffectAdapter,
        now: datetime,
        *,
        retry: bool,
    ) -> DispatchResult:
        # Before the claim, so a held channel (Telegram's flood wait, a blocked chat) costs no
        # attempt row, no HTTP call and no state change: the action keeps its state and is tried
        # when the hold ends. `known_not_sent` is the category every caller already treats as
        # "nothing was sent, try later".
        held = send_hold(adapter)
        if held is not None:
            raise PaError(ErrorCategory.KNOWN_NOT_SENT, held)
        claim = self._claim(ctx, action_id, adapter, now, retry=retry)
        try:
            ack = adapter.execute(claim.payload, str(claim.action.action_id))
        except KnownNotSent as exc:
            return self._settle_failure(
                claim, DispatchOutcome.KNOWN_NOT_SENT, exc.stale, now, gone=exc.gone
            )
        except Exception:
            # A timeout, a crash after accept or any unexpected error: the provider may or may
            # not have acted. The message is fixed text; adapter errors can hold content.
            return self._settle_failure(claim, DispatchOutcome.UNKNOWN, False, now)
        if not ack.provider_reference:
            return self._settle_failure(claim, DispatchOutcome.UNKNOWN, False, now)

        receipt, verifier_error = _safe_verify(claim.payload, ack, adapter, claim.action.action_id)
        evidence_error = self._settle_confirmed(claim, ack, receipt, now)
        # The effect is recorded as confirmed first; a failed check is then reported, never
        # hidden and never turned into a second send.
        problem = verifier_error or evidence_error
        if problem is not None:
            raise problem
        return DispatchResult(
            action_id=claim.action.action_id,
            attempt=claim.attempt,
            outcome=DispatchOutcome.CONFIRMED,
            provider_reference=ack.provider_reference,
            observed_at=ack.observed_at,
        )

    # --- claim ------------------------------------------------------------------------------

    def _claim(
        self,
        ctx: TrustedContext,
        action_id: ActionId,
        adapter: EffectAdapter,
        now: datetime,
        *,
        retry: bool,
    ) -> _Claim:
        with self._store.writer.transaction() as conn:
            outcome = self._claim_in(conn, ctx, action_id, adapter, now, retry)
        # A refusal that also closed the action is returned so its write commits first.
        if isinstance(outcome, PaError):
            raise outcome
        return outcome

    @staticmethod
    def _claim_in(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        action_id: ActionId,
        adapter: EffectAdapter,
        now: datetime,
        retry: bool,
    ) -> _Claim | PaError:
        action = load_action(conn, ctx.owner_id, action_id)
        if action is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action")
        # Recovery fence (plan 24.7): first, so a held action never reaches any other check and
        # nothing here writes while the instance is held.
        held = hold_refusal(conn, action.owner_id, action.obligation_id)
        if held is not None:
            raise held
        expected = ActionState.KNOWN_NOT_SENT if retry else ActionState.READY
        if action.state is not expected:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "only a known-not-sent action can be retried"
                if retry
                else "the action is not ready to dispatch",
            )
        if approval_expired_by_recovery(conn, action.owner_id, action.action_id):
            # A restored approval is dead for good (one-use), and a retry would reuse it: close
            # the action so its effect reservation is released and a new proposal needs a new
            # approval.
            set_state(conn, action, expected, ActionState.EXPIRED, now)
            return PaError(
                ErrorCategory.APPROVAL_EXPIRED, "the approval was expired by restore recovery"
            )
        spec = spec_for(action.capability)
        if retry and not spec.retry_known_not_sent:
            # Nothing was sent, and a repeat would need fresh consent: close this intent so its
            # reservation is released and the same payload can be proposed again.
            set_state(conn, action, expected, ActionState.CANCELLED, now)
            return PaError(
                ErrorCategory.STALE_REVISION,
                "this capability is not retried; a new proposal and approval are required",
            )
        if action.redacted:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the action content was erased")
        if now >= action.expires_at:
            set_state(conn, action, expected, ActionState.EXPIRED, now)
            return PaError(ErrorCategory.APPROVAL_EXPIRED, "the action expired before dispatch")
        spec_error = spec_problem(action)
        if spec_error is not None:
            set_state(conn, action, expected, ActionState.EXPIRED, now)
            return spec_error
        mode_error = mode_problem(action)
        if mode_error is not None:
            raise mode_error  # the stored mode is not what policy derives: never dispatched
        # A direct action (the owner's own chat request) needs no approval row: the owner's
        # request is the consent, and the row's CHECKs bind that mode to an owner-chat origin, an
        # untainted turn and a calendar capability. Exact and confirm-token actions need the
        # recorded approval of exactly this payload.
        if action.approval_mode in (
            ApprovalMode.EXACT,
            ApprovalMode.CONFIRM_TOKEN,
        ) and not _approved(conn, action):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "no matching owner approval is recorded")
        pin_error = obligation_pin_problem(
            conn, action.owner_id, action.obligation_id, action.obligation_revision
        )
        if pin_error is not None:
            # The stale reminder or move is suppressed here, at the last moment before the call.
            set_state(conn, action, expected, ActionState.CANCELLED, now)
            return pin_error
        bound = _adapter_connection_problem(action, adapter)
        if bound is not None:
            raise bound  # no write: consent for one connection is never spent on another
        target = _target_connection_problem(conn, action)
        if target is not None:
            error, permanent = target
            if not permanent:
                # Transient (inactive connection, recovery hold): nothing is written, the action
                # keeps its state, no attempt row exists and the provider is never called.
                raise error
            # The generation moved: the owner's consent was for a connection that no longer
            # exists in that form, and it can never match again. Close the action (nothing was
            # sent) so its effect reservation is released and a fresh proposal can replace it.
            # The cancelling trigger (migration 020) normally did this already; this is the
            # guard for a change it did not see.
            set_state(conn, action, expected, ActionState.CANCELLED, now)
            conn.execute(
                "UPDATE actions SET cancel_reason = ? WHERE owner_id = ? AND action_id = ?",
                (CONNECTION_UNAVAILABLE, action.owner_id, action.action_id),
            )
            return error
        payload = action.payload
        if payload is None or hash_payload(payload) != action.payload_hash:
            raise PaError(ErrorCategory.INVALID_INPUT, "the stored payload does not match its hash")
        if spec.effect_class is EffectClass.OWNER_NOTICE and payload.target != _chat_of(adapter):
            # The destination is trusted adapter configuration; a stored target that disagrees
            # is never sent, and no attempt row exists for it.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the notice target is not the owner channel"
            )

        attempt = action.attempts + 1
        token = new_id("claim")
        conn.execute(
            "INSERT INTO dispatch_attempts (owner_id, action_id, attempt, claim_token, claimed_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (action.owner_id, action.action_id, attempt, token, to_text(now)),
        )
        conn.execute(
            "UPDATE actions SET attempts = ? WHERE owner_id = ? AND action_id = ?",
            (attempt, action.owner_id, action.action_id),
        )
        set_state(conn, action, expected, ActionState.DISPATCHING, now)
        return _Claim(action=action, payload=payload, spec=spec, attempt=attempt, token=token)

    # --- settle -----------------------------------------------------------------------------

    def _settle[T](self, write: Callable[[], T]) -> T:
        """Run one settle transaction, again after a short wait while the database is busy."""
        for attempt in range(1, SETTLE_TRIES):
            try:
                return write()
            except DatabaseBusy:
                time.sleep(SETTLE_BACKOFF_S * attempt)
        return write()

    def _settle_failure(
        self,
        claim: _Claim,
        outcome: DispatchOutcome,
        stale: bool,
        now: datetime,
        *,
        gone: bool = False,
    ) -> DispatchResult:
        category = _FAILURE_CATEGORY[outcome]
        if outcome is DispatchOutcome.UNKNOWN:
            message = "the outcome after dispatch is unknown; check before any retry"
        elif stale:
            message = "the provider reported a stale revision; nothing was changed"
        elif gone:
            message = "the event is already gone; nothing was changed"
        else:
            message = "the provider refused the request; nothing was sent"
        self._settle(lambda: self._write_failure(claim, outcome, category, now))
        return DispatchResult(
            action_id=claim.action.action_id,
            attempt=claim.attempt,
            outcome=outcome,
            failure=Failure(category=category, message=message),
            observed_at=now,
        )

    def _write_failure(
        self, claim: _Claim, outcome: DispatchOutcome, category: ErrorCategory, now: datetime
    ) -> None:
        with self._store.writer.transaction() as conn:
            _finish_attempt(conn, claim, outcome.value, None, category.value, now)
            memory_piece = claim.payload.arguments.get("template") == MEMORY_TEMPLATE
            # A `/memory` piece is never retried (the owner asks again) and keeps no text.
            set_state(
                conn,
                claim.action,
                ActionState.DISPATCHING,
                ActionState.CANCELLED
                if memory_piece and outcome is DispatchOutcome.KNOWN_NOT_SENT
                else _FAILED_STATE[outcome],
                now,
            )
            if (
                outcome is DispatchOutcome.UNKNOWN
                or memory_piece
                or claim.payload.capability is CapabilityId.CALENDAR_DELETE_EVENT
            ):
                # A delete is never retried, so a refused one keeps no text either.
                _forget_approval_nonce(conn, claim.action, claim.payload)

    def _settle_confirmed(
        self, claim: _Claim, ack: AdapterAck, receipt: ActionReceipt | None, now: datetime
    ) -> PaError | None:
        return self._settle(lambda: self._write_confirmed(claim, ack, receipt, now))

    def _write_confirmed(
        self, claim: _Claim, ack: AdapterAck, receipt: ActionReceipt | None, now: datetime
    ) -> PaError | None:
        with self._store.writer.transaction() as conn:
            _finish_attempt(
                conn, claim, DispatchOutcome.CONFIRMED.value, ack.provider_reference, None, now
            )
            set_state(conn, claim.action, ActionState.DISPATCHING, ActionState.CONFIRMED, now)
            _forget_approval_nonce(conn, claim.action, claim.payload)
            return _record_evidence(conn, claim.action, claim.spec, ack, receipt)

    # --- recovery ---------------------------------------------------------------------------

    def recover_in_flight(self, ctx: TrustedContext, now: datetime) -> int:
        """Turn every attempt that never recorded an outcome into `unknown`, and its action too.

        Call it at startup only, under exclusive admission (the single-instance lock held and
        no worker running): an attempt without an outcome is in flight only while a dispatch
        call is alive, so running this beside a live worker would mislabel its attempt. It
        never dispatches and never produces `known_not_sent`: a crash after the claim cannot
        prove the provider did nothing (plan 24.2). Returns the number of attempts recovered.
        """
        with self._store.writer.transaction() as conn:
            open_attempts = conn.execute(
                "SELECT action_id, attempt FROM dispatch_attempts"
                " WHERE owner_id = ? AND outcome IS NULL",
                (ctx.owner_id,),
            ).fetchall()
            for row in open_attempts:
                stranded = load_action(conn, ctx.owner_id, row["action_id"])
                conn.execute(
                    "UPDATE dispatch_attempts SET outcome = ?, failure_category = ?,"
                    " finished_at = ? WHERE owner_id = ? AND action_id = ? AND attempt = ?"
                    " AND outcome IS NULL",
                    (
                        DispatchOutcome.UNKNOWN.value,
                        ErrorCategory.UNKNOWN_AFTER_DISPATCH.value,
                        to_text(now),
                        ctx.owner_id,
                        row["action_id"],
                        row["attempt"],
                    ),
                )
                moved = conn.execute(
                    "UPDATE actions SET state = ?, updated_at = ? WHERE owner_id = ?"
                    " AND action_id = ? AND state = ?",
                    (
                        ActionState.UNKNOWN.value,
                        to_text(now),
                        ctx.owner_id,
                        row["action_id"],
                        ActionState.DISPATCHING.value,
                    ),
                )
                if moved.rowcount == 1 and stranded is not None and stranded.payload is not None:
                    # Same as a dispatch that ended unknown: an unknown action is never
                    # reconciled from a redacted payload, and must not keep its text for good.
                    _forget_approval_nonce(conn, stranded, stranded.payload)
        return len(open_attempts)

    def reconcile(
        self, ctx: TrustedContext, action_id: ActionId, adapter: EffectAdapter, now: datetime
    ) -> DispatchResult:
        """Resolve an `unknown` action from provider evidence, or leave it `unknown`.

        Exactly one provider record for the correlation whose content hash matches the payload
        confirms it (with its receipt). Zero, several or a mismatching record change nothing:
        absence of a record is not proof that nothing was sent, so this never produces
        `known_not_sent`. Nothing here sends.
        """
        with self._store.db.reader() as conn:
            action = load_action(conn, ctx.owner_id, action_id)
        if action is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action")
        if action.state is not ActionState.UNKNOWN:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only an unknown action is reconciled")
        payload = action.payload
        if payload is None:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the action content was erased; it stays unknown"
            )
        bound = _adapter_connection_problem(action, adapter)
        if bound is not None:
            raise bound  # as dispatch: another connection's adapter is never asked
        try:
            records = adapter.lookup(str(action.action_id))
        except Exception as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "provider lookup failed; the action stays unknown"
            ) from exc

        if len(records) != 1 or records[0].content_hash != effect_content_hash(payload):
            return DispatchResult(
                action_id=action.action_id,
                attempt=max(action.attempts, 1),
                outcome=DispatchOutcome.UNKNOWN,
                failure=Failure(
                    category=ErrorCategory.UNKNOWN_AFTER_DISPATCH,
                    message="no single matching provider record; the outcome is still unknown",
                ),
                observed_at=now,
            )
        ack = records[0]
        spec = spec_for(action.capability)
        receipt, verifier_error = _safe_verify(payload, ack, adapter, action.action_id)
        with self._store.writer.transaction() as conn:
            current = load_action(conn, ctx.owner_id, action_id)
            if current is None or current.state is not ActionState.UNKNOWN:
                raise PaError(ErrorCategory.STALE_REVISION, "the action changed during reconcile")
            # The attempt keeps its recorded `unknown` outcome (the history of what was known
            # then); the provider evidence is attached beside it.
            conn.execute(
                "UPDATE dispatch_attempts SET provider_reference = ? WHERE owner_id = ?"
                " AND action_id = ? AND attempt = ?",
                (ack.provider_reference, ctx.owner_id, action_id, current.attempts),
            )
            set_state(conn, current, ActionState.UNKNOWN, ActionState.CONFIRMED, now)
            _forget_approval_nonce(conn, current, payload)
            evidence_error = _record_evidence(conn, current, spec, ack, receipt)
        problem = verifier_error or evidence_error
        if problem is not None:
            raise problem
        return DispatchResult(
            action_id=action.action_id,
            attempt=max(action.attempts, 1),
            outcome=DispatchOutcome.CONFIRMED,
            provider_reference=ack.provider_reference,
            observed_at=ack.observed_at,
        )


def _adapter_connection_problem(action: StoredAction, adapter: EffectAdapter) -> PaError | None:
    """The adapter must be the one for the connection the action was proposed against.

    Fail-closed: an adapter that names no connection, or another one, is refused. Only an action
    with no target (a row from before migration 020) is not compared.
    """
    if action.target_connection_id is None:
        return None
    served = getattr(adapter, "connection_id", None)
    if served != action.target_connection_id:
        return PaError(
            ErrorCategory.PERMISSION_DENIED,
            "the adapter does not serve this action's target connection",
        )
    return None


def _target_connection_problem(
    conn: sqlite3.Connection, action: StoredAction
) -> tuple[PaError, bool] | None:
    """Why the connection an action was proposed against can no longer be written to, as
    `(error, permanent)`, or None.

    Always `known_not_sent`, because nothing was handed to a provider. Transient (the action
    keeps its state): the connection is not active, or recovery still holds it. Permanent: the
    connection is at another generation than when the owner consented (a pause, revoke or
    re-consent in between), which can never match again. An inactive connection is judged first,
    so a paused one is only transient until it resumes at a new generation.
    """
    if action.target_connection_id is None:
        return None
    row = conn.execute(
        "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
        (action.owner_id, action.target_connection_id),
    ).fetchone()
    if row is None or row["state"] != ConnectionState.ACTIVE.value:
        return (
            PaError(
                ErrorCategory.KNOWN_NOT_SENT,
                "the target connection is not active; nothing was sent",
            ),
            False,
        )
    if row["generation"] != action.target_connection_generation:
        return (
            PaError(
                ErrorCategory.KNOWN_NOT_SENT,
                "the target connection changed since this action was proposed; the action was "
                "cancelled and nothing was sent",
            ),
            True,
        )
    held = connection_hold_refusal(conn, action.owner_id, action.target_connection_id)
    return None if held is None else (held, False)


def _chat_of(adapter: EffectAdapter) -> str | None:
    """The owner chat an adapter is configured for, or None if it is not an owner-channel one."""
    chat = getattr(adapter, "chat_id", None)
    return chat if isinstance(chat, str) else None


def _safe_verify(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter, action_id: ActionId
) -> tuple[ActionReceipt | None, PaError | None]:
    """Run the verifier after the provider accepted. Whatever it raises is a failed check, so
    the caller still commits `confirmed` instead of leaving the action `dispatching`."""
    try:
        return verify(payload, ack, adapter, action_id=action_id), None
    except PaError as exc:
        return None, exc
    except Exception:
        return None, PaError(ErrorCategory.VERIFIER_FAILED, "the receipt check failed unexpectedly")


def _approved(conn: sqlite3.Connection, action: StoredAction) -> bool:
    """An owner approval of exactly this payload is on record (defence in depth: `ready` is
    only reachable through the approval service, but dispatch does not rely on that)."""
    row = conn.execute(
        "SELECT payload_hash FROM approval_decisions WHERE owner_id = ? AND action_id = ?"
        " AND decision = ?",
        (action.owner_id, action.action_id, ApprovalDecisionKind.APPROVE.value),
    ).fetchone()
    return row is not None and row["payload_hash"] == action.payload_hash


# The owner notice that carries an approval request holds the clear one-use nonce; only its
# hash is meant to be stored (review, 26 Oct). Once the notice is confirmed or may have been sent
# (unknown), nothing needs the text again, so it is redacted in the settling transaction. A
# known_not_sent request keeps its text so it can be retried before the approval expires.
_APPROVAL_REQUEST_TEMPLATE = "approval_request"
# John's answer to a free-text question (D4.11). The text is model output built from the owner's
# private data, so once the send has settled for good the action keeps no copy of it.
_OWNER_ANSWER_TEMPLATE = "owner_answer"
# A digest of reminders names tasks by ID, kind and due day (D11.3b review): no copy once settled.
# The `/memory` view (D11.12) holds the owner's saved notes: a forgotten note must not live on in
# the stored copy of a view that listed it.
MEMORY_TEMPLATE = "memory"
_REDACT_WHEN_SETTLED = frozenset(
    {_APPROVAL_REQUEST_TEMPLATE, _OWNER_ANSWER_TEMPLATE, "reminder_digest", MEMORY_TEMPLATE}
)


def _forget_approval_nonce(
    conn: sqlite3.Connection, action: StoredAction, payload: ActionPayload
) -> None:
    """Drop the payload and preview of a message whose content must not outlive its send: the
    approval request (it holds a one-use nonce), John's answer (it holds the owner's private
    data) and a calendar delete (its title and time are the owner's private data, and nothing
    retries or reconciles it). Called when the attempt is confirmed or unknown, and for a delete
    also when it was refused. A `known_not_sent` attempt keeps
    its text, because the gateway may retry it. `payload_hash` stays, so a replayed proposal still
    finds the row and sends nothing."""
    if (
        payload.arguments.get("template") not in _REDACT_WHEN_SETTLED
        and payload.capability is not CapabilityId.CALENDAR_DELETE_EVENT
    ):
        return
    conn.execute(
        "UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1"
        " WHERE owner_id = ? AND action_id = ? AND redacted = 0",
        (action.owner_id, action.action_id),
    )


def _finish_attempt(
    conn: sqlite3.Connection,
    claim: _Claim,
    outcome: str,
    provider_reference: str | None,
    failure_category: str | None,
    now: datetime,
) -> None:
    """Record the attempt outcome, fenced by the claim token and by `outcome IS NULL`."""
    cursor = conn.execute(
        "UPDATE dispatch_attempts SET outcome = ?, provider_reference = ?, failure_category = ?,"
        " finished_at = ? WHERE owner_id = ? AND action_id = ? AND attempt = ?"
        " AND claim_token = ? AND outcome IS NULL",
        (
            outcome,
            provider_reference,
            failure_category,
            to_text(now),
            claim.action.owner_id,
            claim.action.action_id,
            claim.attempt,
            claim.token,
        ),
    )
    if cursor.rowcount != 1:
        raise PaError(ErrorCategory.STALE_REVISION, "the dispatch claim was superseded")


def _record_evidence(
    conn: sqlite3.Connection,
    action: StoredAction,
    spec: CapabilitySpec,
    ack: AdapterAck,
    receipt: ActionReceipt | None,
) -> PaError | None:
    """Store the receipt and, for owner notices, the sent-message ID. Returns a problem to
    report after commit instead of raising, so the confirmed state is not rolled back."""
    if receipt is not None:
        conn.execute(
            "INSERT INTO action_receipts (receipt_id, owner_id, action_id, payload_hash,"
            " capability, phase, origin, provider_reference, verifier, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                receipt.receipt_id,
                receipt.owner_id,
                receipt.action_id,
                receipt.payload_hash,
                receipt.capability.value,
                receipt.phase.value,
                receipt.origin.value,
                receipt.provider_reference,
                receipt.verifier,
                to_text(receipt.observed_at),
            ),
        )
    if spec.effect_class is not EffectClass.OWNER_NOTICE:
        return None
    registered = (
        ack.connection_id is not None
        and ack.chat_id is not None
        and conn.execute(
            "SELECT 1 FROM connections WHERE owner_id = ? AND connection_id = ?",
            (action.owner_id, ack.connection_id),
        ).fetchone()
        is not None
    )
    if not registered:
        return PaError(
            ErrorCategory.VERIFIER_FAILED,
            "the sent message could not be registered, so its echo may not be recognised",
        )
    conn.execute(
        "INSERT INTO sent_messages (owner_id, connection_id, chat_id, provider_message_id,"
        " action_id, sent_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            action.owner_id,
            ack.connection_id,
            ack.chat_id,
            ack.provider_reference,
            action.action_id,
            to_text(ack.observed_at),
        ),
    )
    return None
