"""Typed action proposals and the stored-action record (plan sections 6 and 9; AD-9, H-15).

Code, not a model, computes the payload hash, the logical effect key, the preview and the
expiry. One writer transaction checks the payload against the registry and policy, the pinned
obligation and the refusal controls, then either links to an equivalent stored intent or
inserts a new one. An automatic capability is stored `ready` (which reserves the effect); an
owner-approval capability is stored `awaiting_approval` with the SHA-256 of a one-use nonce, and
the clear nonce is returned once for the owner preview.

`intent_key` must name the domain occurrence of the effect (a reminder occurrence, a calendar
event plus the ETag it was planned against). A finished effect keeps its reservation, so an
`intent_key` shared by two genuinely different later effects would make the second `ambiguous`.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import TypeAdapter

from pa.actions.policy import POLICY_REVISION, CapabilitySpec, spec_for
from pa.channel.previews import render_preview
from pa.core.canonical import payload_hash as hash_payload
from pa.core.ids import ActionId, ConnectionId, ObligationId, OwnerId, new_id
from pa.core.models import (
    ActionPayload,
    ActionProposal,
    ActionState,
    ApprovalRule,
    CapabilityId,
    ConnectionState,
    EvidenceRef,
    RetentionState,
    TrustedContext,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.obligations.service import is_open

MAX_PAYLOAD_BYTES = 32768  # the table's CHECK; refuse here with a typed error instead
_EVIDENCE = TypeAdapter(tuple[EvidenceRef, ...])
# An equivalent stored intent in one of these states is linked to instead of duplicated.
_LINKABLE = frozenset(
    {
        ActionState.PROPOSED,
        ActionState.AWAITING_APPROVAL,
        ActionState.READY,
        ActionState.DISPATCHING,
        ActionState.UNKNOWN,
        ActionState.CONFIRMED,
        ActionState.KNOWN_NOT_SENT,
    }
)
# States the partial unique index reserves: a different payload for the same effect conflicts.
_RESERVED = frozenset(
    {
        ActionState.READY,
        ActionState.DISPATCHING,
        ActionState.KNOWN_NOT_SENT,
        ActionState.UNKNOWN,
        ActionState.CONFIRMED,
    }
)


def new_nonce() -> str:
    """A one-use approval nonce that never starts with "-".

    The owner types it as the last argument of `pa approve`, and argparse reads a leading dash as
    an option, so about one nonce in 64 could not be approved from the CLI (seen in CI, 27 Oct).
    Redrawing costs a negligible fraction of a bit of the 144."""
    while (nonce := secrets.token_urlsafe(18)).startswith("-"):
        pass
    return nonce


def nonce_digest(nonce: str) -> str:
    """How a nonce is stored: only its SHA-256 is in the database (the preview holds the rest)."""
    return "sha256:" + hashlib.sha256(nonce.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredAction:
    """One `actions` row. `payload_json` and `preview` are None once erasure redacted them."""

    owner_id: OwnerId
    action_id: ActionId
    capability: CapabilityId
    capability_version: int
    payload_schema_version: int
    policy_revision: int
    logical_effect_key: str
    effect_occurrence: int
    payload_hash: str
    payload_json: str | None
    preview: str | None
    evidence: tuple[EvidenceRef, ...]
    obligation_id: ObligationId | None
    obligation_revision: int | None
    state: ActionState
    nonce_hash: str | None
    attempts: int
    redacted: bool
    created_at: datetime
    expires_at: datetime
    updated_at: datetime
    # The connection this action acts on and its generation when it was proposed (migration
    # 020); both None for a capability with no connection. `cancel_reason` is set when the
    # connection going away cancelled the action.
    target_connection_id: ConnectionId | None
    target_connection_generation: int | None
    cancel_reason: str | None

    @property
    def payload(self) -> ActionPayload | None:
        if self.payload_json is None:
            return None
        return ActionPayload.model_validate_json(self.payload_json)


def action_from_row(row: sqlite3.Row) -> StoredAction:
    obligation_id = row["obligation_id"]
    target = row["target_connection_id"]
    return StoredAction(
        owner_id=OwnerId(row["owner_id"]),
        action_id=ActionId(row["action_id"]),
        capability=CapabilityId(row["capability"]),
        capability_version=row["capability_version"],
        payload_schema_version=row["payload_schema_version"],
        policy_revision=row["policy_revision"],
        logical_effect_key=row["logical_effect_key"],
        effect_occurrence=row["effect_occurrence"],
        payload_hash=row["payload_hash"],
        payload_json=row["payload_json"],
        preview=row["preview"],
        evidence=_EVIDENCE.validate_json(row["evidence_json"]),
        obligation_id=None if obligation_id is None else ObligationId(obligation_id),
        obligation_revision=row["obligation_revision"],
        state=ActionState(row["state"]),
        nonce_hash=row["nonce_hash"],
        attempts=row["attempts"],
        redacted=bool(row["redacted"]),
        created_at=from_text(row["created_at"]),
        expires_at=from_text(row["expires_at"]),
        updated_at=from_text(row["updated_at"]),
        target_connection_id=None if target is None else ConnectionId(target),
        target_connection_generation=row["target_connection_generation"],
        cancel_reason=row["cancel_reason"],
    )


def load_action(conn: sqlite3.Connection, owner_id: OwnerId, action_id: str) -> StoredAction | None:
    """The owner's action, or None: another owner's action is indistinguishable from a
    missing one."""
    row = conn.execute(
        "SELECT * FROM actions WHERE owner_id = ? AND action_id = ?", (owner_id, action_id)
    ).fetchone()
    return None if row is None else action_from_row(row)


def set_state(
    conn: sqlite3.Connection,
    action: StoredAction,
    expected: ActionState,
    new: ActionState,
    now: datetime,
) -> None:
    """Compare-and-set on the state, inside the caller's writer transaction."""
    cursor = conn.execute(
        "UPDATE actions SET state = ?, updated_at = ? WHERE owner_id = ? AND action_id = ?"
        " AND state = ?",
        (new.value, to_text(now), action.owner_id, action.action_id, expected.value),
    )
    if cursor.rowcount != 1:
        raise PaError(ErrorCategory.STALE_REVISION, "the action changed while being updated")


def obligation_pin_problem(
    conn: sqlite3.Connection,
    owner_id: OwnerId,
    obligation_id: str | None,
    revision: int | None,
) -> PaError | None:
    """Why the pinned obligation no longer supports an action, or None when it still does.

    A missing obligation and another owner's are the same `invalid_input`; a closed, cancelled
    or revised one is `stale_revision`, so the caller can tell "re-plan" from "malformed".
    """
    if obligation_id is None:
        return None
    obligation = ObligationRepository.get(conn, owner_id, obligation_id)
    if obligation is None:
        return PaError(ErrorCategory.INVALID_INPUT, "the pinned obligation does not exist")
    if not is_open(obligation.state):
        return PaError(ErrorCategory.STALE_REVISION, "the pinned obligation is no longer open")
    if obligation.revision != revision:
        return PaError(ErrorCategory.STALE_REVISION, "the pinned obligation was revised")
    return None


def spec_problem(action: StoredAction) -> PaError | None:
    """Whether the stored versions still match the registry and the current policy. A mismatch
    expires consent (plan 24.8: an incompatible upgrade never reuses an old approval)."""
    spec = spec_for(action.capability)
    if (
        action.policy_revision != POLICY_REVISION
        or action.capability_version != spec.capability_version
        or action.payload_schema_version != spec.payload_schema_version
    ):
        return PaError(
            ErrorCategory.APPROVAL_EXPIRED,
            "the policy or capability version changed since this action was proposed",
        )
    return None


@dataclass(frozen=True, slots=True)
class ProposedAction:
    """`nonce` is the clear one-use approval nonce, present only on the call that created an
    owner-approval action; a linked proposal never returns one."""

    proposal: ActionProposal
    state: ActionState
    # Excluded from the repr so a log line or traceback never carries the live nonce.
    nonce: str | None = field(repr=False)
    linked: bool


class ActionService:
    def __init__(self, store: Store) -> None:
        self._store = store

    def propose(
        self,
        ctx: TrustedContext,
        payload: ActionPayload,
        *,
        intent_key: str,
        evidence: tuple[EvidenceRef, ...] = (),
        now: datetime,
        target_connection_id: ConnectionId | None = None,
    ) -> ProposedAction:
        """Store one intent. `target_connection_id` is the connection the effect acts on (a
        calendar move: the calendar connection; an owner notice: the control-channel
        connection), supplied by the caller's trusted configuration, never by a model. Its
        state and generation are recorded here, so dispatch can tell later that the consent was
        given for a connection that has since changed. None leaves the action untargeted."""
        spec = self._check_payload(ctx, payload)
        if spec.target_required and target_connection_id is None:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "this capability must name its target connection"
            )
        try:
            effect_key = logical_effect_key(payload, intent_key)
        except ValueError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "an effect needs an intent key") from exc
        digest = hash_payload(payload)
        payload_json = payload.model_dump_json()
        if len(payload_json.encode()) > MAX_PAYLOAD_BYTES:
            raise PaError(ErrorCategory.INVALID_INPUT, "the action payload is too large")
        preview = render_preview(payload)
        created_at = now
        expires_at = now + spec.lifetime

        with self._store.writer.transaction() as conn:
            # A stored intent whose lifetime has passed can no longer be approved or sent, so it
            # must not be linked to: its nonce was shown once and will not be shown again. It
            # expires here and a fresh proposal (new action, new nonce) takes its place.
            conn.execute(
                "UPDATE actions SET state = ?, updated_at = ? WHERE owner_id = ?"
                " AND logical_effect_key = ? AND state IN (?, ?) AND expires_at <= ?",
                (
                    ActionState.EXPIRED.value,
                    to_text(now),
                    ctx.owner_id,
                    effect_key,
                    ActionState.AWAITING_APPROVAL.value,
                    ActionState.READY.value,
                    to_text(now),
                ),
            )
            self._require_evidence(conn, ctx, evidence)
            problem = obligation_pin_problem(
                conn, ctx.owner_id, payload.obligation_id, payload.obligation_revision
            )
            if problem is not None:
                raise problem
            if self._is_rejected(conn, ctx, effect_key, digest, now):
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED, "the owner already refused this exact action"
                )
            existing = conn.execute(
                "SELECT * FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
                " AND effect_occurrence = 1 ORDER BY rowid",
                (ctx.owner_id, effect_key),
            ).fetchall()
            for row in existing:
                if ActionState(row["state"]) in _LINKABLE and row["payload_hash"] == digest:
                    return self._linked(row, payload, target_connection_id)
            for row in existing:
                if ActionState(row["state"]) in _RESERVED:
                    raise PaError(
                        ErrorCategory.AMBIGUOUS,
                        "another action for the same effect is already reserved with different "
                        "content; resolve it first",
                    )

            target_generation = self._target_generation(conn, ctx, target_connection_id)
            automatic = spec.approval is ApprovalRule.AUTOMATIC
            state = ActionState.READY if automatic else ActionState.AWAITING_APPROVAL
            nonce = None if automatic else new_nonce()
            action_id = ActionId(new_id("act"))
            try:
                conn.execute(
                    "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
                    " payload_schema_version, policy_revision, logical_effect_key,"
                    " effect_occurrence, payload_hash, payload_json, preview, evidence_json,"
                    " obligation_id, obligation_revision, state, nonce_hash, attempts, redacted,"
                    " created_at, expires_at, updated_at, target_connection_id,"
                    " target_connection_generation)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)",
                    (
                        ctx.owner_id,
                        action_id,
                        payload.capability.value,
                        payload.capability_version,
                        payload.payload_schema_version,
                        payload.policy_revision,
                        effect_key,
                        digest,
                        payload_json,
                        preview,
                        _EVIDENCE.dump_json(evidence).decode(),
                        payload.obligation_id,
                        payload.obligation_revision,
                        state.value,
                        None if nonce is None else nonce_digest(nonce),
                        to_text(created_at),
                        to_text(expires_at),
                        to_text(created_at),
                        target_connection_id,
                        target_generation,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(
                    ErrorCategory.AMBIGUOUS, "an equivalent action is already reserved"
                ) from exc
        proposal = ActionProposal(
            action_id=action_id,
            owner_id=ctx.owner_id,
            payload=payload,
            payload_hash=digest,
            logical_effect_key=effect_key,
            effect_occurrence=1,
            evidence=evidence,
            preview=preview,
            created_at=created_at,
            expires_at=expires_at,
        )
        return ProposedAction(proposal=proposal, state=state, nonce=nonce, linked=False)

    def get(self, ctx: TrustedContext, action_id: str) -> StoredAction | None:
        with self._store.db.reader() as conn:
            return load_action(conn, ctx.owner_id, action_id)

    # --- checks -----------------------------------------------------------------------------

    @staticmethod
    def _check_payload(ctx: TrustedContext, payload: ActionPayload) -> CapabilitySpec:
        if payload.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "payload is for another owner")
        spec = spec_for(payload.capability)
        if (
            payload.capability_version != spec.capability_version
            or payload.payload_schema_version != spec.payload_schema_version
        ):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "capability or payload schema version is not current"
            )
        if payload.policy_revision != POLICY_REVISION:
            raise PaError(ErrorCategory.INVALID_INPUT, "payload was built for another policy")
        if frozenset(payload.arguments) != spec.arguments:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "payload arguments are not exactly the ones this capability declares",
            )
        return spec

    @staticmethod
    def _target_generation(
        conn: sqlite3.Connection, ctx: TrustedContext, target: ConnectionId | None
    ) -> int | None:
        """The target connection's current generation, or None for an untargeted action.

        A missing connection and another owner's are the same `invalid_input`. Nothing is
        proposed against a connection that is not active: it could not be dispatched, and the
        consent would be for a provider the owner has paused, revoked or forgotten."""
        if target is None:
            return None
        row = conn.execute(
            "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (ctx.owner_id, target),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown connection")
        if row["state"] != ConnectionState.ACTIVE.value:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the target connection is not active")
        return int(row["generation"])

    @staticmethod
    def _require_evidence(
        conn: sqlite3.Connection, ctx: TrustedContext, evidence: tuple[EvidenceRef, ...]
    ) -> None:
        """Cited source text must still exist for this owner; erased or foreign is the same."""
        for ref in evidence:
            row = conn.execute(
                "SELECT retention, revision, provider_id, EXISTS (SELECT 1 FROM"
                " source_retractions r WHERE r.owner_id = source_events.owner_id AND"
                " r.event_id = source_events.event_id) AS retracted FROM source_events"
                " WHERE owner_id = ? AND event_id = ?",
                (ctx.owner_id, ref.source_event_id),
            ).fetchone()
            # A revision of a deleted provider object is never support for a new action.
            if row is None or row["retention"] != RetentionState.RETAINED.value or row["retracted"]:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "supporting evidence is unavailable"
                )
            if row["revision"] != ref.revision or row["provider_id"] != ref.provider_id:
                raise PaError(ErrorCategory.INVALID_INPUT, "evidence does not match its source")

    @staticmethod
    def _is_rejected(
        conn: sqlite3.Connection, ctx: TrustedContext, effect_key: str, digest: str, now: datetime
    ) -> bool:
        row = conn.execute(
            "SELECT 1 FROM rejection_controls WHERE owner_id = ? AND logical_effect_key = ?"
            " AND payload_hash = ? AND (until IS NULL OR until > ?)",
            (ctx.owner_id, effect_key, digest, to_text(now)),
        ).fetchone()
        return row is not None

    @staticmethod
    def _linked(
        row: sqlite3.Row, payload: ActionPayload, target_connection_id: ConnectionId | None
    ) -> ProposedAction:
        """The stored intent for an equivalent proposal. The caller's payload has the same
        hash, so it stands in for stored content that erasure may have redacted. The first
        row's evidence is kept as it is: a linked proposal does not merge the caller's evidence
        into it, because evidence is part of what the owner saw and consented to.

        The stored target must be the one asked for: the same intent and payload aimed at another
        connection is a conflict, not a link, or consent given for one connection could be spent
        on another."""
        if row["target_connection_id"] != target_connection_id:
            raise PaError(
                ErrorCategory.AMBIGUOUS,
                "an equivalent action already exists for a different target connection",
            )
        stored = action_from_row(row)
        proposal = ActionProposal(
            action_id=stored.action_id,
            owner_id=stored.owner_id,
            payload=payload,
            payload_hash=stored.payload_hash,
            logical_effect_key=stored.logical_effect_key,
            effect_occurrence=stored.effect_occurrence,
            evidence=stored.evidence,
            preview=stored.preview if stored.preview is not None else render_preview(payload),
            created_at=stored.created_at,
            expires_at=stored.expires_at,
        )
        return ProposedAction(proposal=proposal, state=stored.state, nonce=None, linked=True)
