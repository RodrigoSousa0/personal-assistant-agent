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
from datetime import datetime, timedelta

from pydantic import TypeAdapter

from pa.actions.calendar_events import PreparedDelete
from pa.actions.notice_buttons import (
    BUTTONS_ARGUMENT,
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    buttons_of,
)
from pa.actions.policy import (
    OWNER_CHAT_WRITE_CAPABILITIES,
    OWNER_CHAT_WRITE_WINDOW,
    OWNER_CHAT_WRITES_PER_DAY,
    OWNER_CHAT_WRITES_PER_TURN,
    POLICY_REVISION,
    CapabilitySpec,
    approval_mode_for,
    default_origin,
    spec_for,
)
from pa.channel.previews import render_preview
from pa.core.canonical import payload_hash as hash_payload
from pa.core.ids import ActionId, ConnectionId, ObligationId, OwnerId, new_id
from pa.core.models import (
    ActionPayload,
    ActionProposal,
    ActionState,
    ApprovalMode,
    CapabilityId,
    ConnectionState,
    EvidenceRef,
    ProposalOrigin,
    RetentionState,
    TrustedChannel,
    TrustedContext,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.obligations.service import is_open

# The owner's own surfaces: a Telegram chat turn and the John AI CLI session.
_OWNER_CHAT_CHANNELS = frozenset({TrustedChannel.OWNER_CHAT, TrustedChannel.CLI})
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


def _without_text(payload: ActionPayload) -> ActionPayload:
    """A notice without its wording: what the voice may change and nothing else."""
    kept = {k: v for k, v in payload.arguments.items() if k not in {"text", "format"}}
    return payload.model_copy(update={"arguments": kept})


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


# A source request lives as long as its code (`pa.web.confirm.CODE_TTL`); after that its notice
# only holds a dead code.
SOURCE_REQUEST_TTL = timedelta(minutes=10)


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
    # How the action is approved (policy revision 3), fixed when it was stored (migration 029).
    origin: ProposalOrigin
    turn_id: str | None
    tainted: bool
    has_other_attendees: bool
    approval_mode: ApprovalMode
    # The task a notice is about (defaults to the obligation the payload names), kept without
    # pinning the notice to that task's revision.
    task_ref: str | None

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
        origin=ProposalOrigin(row["origin"]),
        turn_id=row["turn_id"],
        tainted=bool(row["tainted"]),
        has_other_attendees=bool(row["has_other_attendees"]),
        approval_mode=ApprovalMode(row["approval_mode"]),
        task_ref=row["task_ref"],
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


def mode_problem(action: StoredAction) -> PaError | None:
    """Whether the stored approval mode is the one policy derives from the stored facts.

    The mode is written once with its inputs (the row's CHECKs and a trigger forbid a later
    change), so a disagreement means the row was altered outside the service. Dispatch and every
    approval path refuse it instead of trusting the column."""
    spec = spec_for(action.capability)
    expected = approval_mode_for(
        spec,
        action.origin,
        tainted=action.tainted,
        has_other_attendees=action.has_other_attendees,
    )
    if action.approval_mode is not expected:
        return PaError(
            ErrorCategory.PERMISSION_DENIED, "the stored approval mode does not match its basis"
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
        origin: ProposalOrigin | None = None,
        tainted: bool | None = None,
        has_other_attendees: bool | None = None,
        turn_id: str | None = None,
        task_ref: str | None = None,
        prepared_delete: PreparedDelete | None = None,
    ) -> ProposedAction:
        """Store one intent. `target_connection_id` is the connection the effect acts on (a
        calendar move: the calendar connection; an owner notice: the control-channel
        connection), supplied by the caller's trusted configuration, never by a model. Its
        state and generation are recorded here, so dispatch can tell later that the consent was
        given for a connection that has since changed. None leaves the action untargeted.

        `origin`, `tainted`, `has_other_attendees` and `turn_id` say how the action is approved
        (policy revision 3). The calling code path sets them from trusted state: a model never
        supplies any of them. `origin=owner_chat` needs a context from the owner's own channel
        and a `turn_id`; without an origin the proposal is the worker's (a notice is the
        notification path's) and needs the exact approval as before. The mode is derived here
        and stored in the same transaction as the action; nothing updates it afterwards.

        For `origin=owner_chat` the safety facts are not defaulted, because a default would be
        the unsafe answer: `tainted` must be stated (True when third-party text entered the turn;
        `None` is refused), a move must state `has_other_attendees`, and a delete must come with
        the `PreparedDelete` of the live read of its event (a payload built without that read can
        never become a direct delete); its guests flag is used, and a caller's True only adds to
        it. Other origins need none of these (the exact approval does not depend on them).

        `task_ref` is the task a notice is about, for a tap or a reply to find; it defaults to the
        obligation the payload names and, unlike that pin, never cancels the notice."""
        spec = self._check_payload(ctx, payload)
        payload = self._voiced(ctx, payload, intent_key)
        origin = default_origin(spec) if origin is None else origin
        if origin is ProposalOrigin.OWNER_CHAT and ctx.channel not in _OWNER_CHAT_CHANNELS:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "only the owner's own chat turn can propose as the owner",
            )
        if origin is ProposalOrigin.OWNER_CHAT and spec.owner_chat_writes:
            if tainted is None:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "an owner-chat write states whether third-party text entered the turn",
                )
            if payload.capability is CapabilityId.CALENDAR_DELETE_EVENT:
                if prepared_delete is None or not prepared_delete.matches(payload):
                    raise PaError(
                        ErrorCategory.INVALID_INPUT,
                        "a delete from the owner's chat is built from a live read of its event",
                    )
                has_other_attendees = prepared_delete.has_other_attendees or bool(
                    has_other_attendees
                )
            elif has_other_attendees is None:
                if payload.capability is CapabilityId.CALENDAR_MOVE_EVENT:
                    raise PaError(
                        ErrorCategory.INVALID_INPUT,
                        "an owner-chat move states whether the event has other attendees",
                    )
                has_other_attendees = False  # a create has no event yet, so no guests
        if prepared_delete is not None and not evidence:
            evidence = prepared_delete.evidence
        tainted = bool(tainted)
        has_other_attendees = bool(has_other_attendees)
        mode = approval_mode_for(
            spec, origin, tainted=tainted, has_other_attendees=has_other_attendees
        )
        if mode in (ApprovalMode.DIRECT, ApprovalMode.CONFIRM_TOKEN) and not turn_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "an owner-chat write names its turn")
        if turn_id is not None and not 1 <= len(turn_id) <= 128:
            raise PaError(ErrorCategory.INVALID_INPUT, "the turn id must be 1-128 characters")
        task_ref = payload.obligation_id if task_ref is None else task_ref
        if task_ref is not None and not 1 <= len(task_ref) <= 128:
            raise PaError(ErrorCategory.INVALID_INPUT, "the task ref must be 1-128 characters")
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
                    if row["origin"] != origin.value or row["approval_mode"] != mode.value:
                        # The same change is already stored on another route (for example waiting
                        # for the exact approval line). Linking would hand the caller an action
                        # it cannot drive, or spend one route's consent on another.
                        raise PaError(
                            ErrorCategory.AMBIGUOUS,
                            "the same change is already pending by another route; "
                            "resolve that one first",
                        )
                    if (
                        origin is ProposalOrigin.OWNER_CHAT
                        and ActionState(row["state"]) is ActionState.UNKNOWN
                        and row["turn_id"] != turn_id
                    ):
                        raise PaError(
                            ErrorCategory.UNKNOWN_AFTER_DISPATCH,
                            "an earlier attempt of this change has an unknown outcome; "
                            "check Google Calendar before asking again",
                        )
                    return self._linked(row, payload, target_connection_id)
            for row in existing:
                if ActionState(row["state"]) in _RESERVED:
                    raise PaError(
                        ErrorCategory.AMBIGUOUS,
                        "another action for the same effect is already reserved with different "
                        "content; resolve it first",
                    )

            target_generation = self._target_generation(conn, ctx, target_connection_id)
            if origin is ProposalOrigin.OWNER_CHAT and spec.owner_chat_writes:
                self._require_write_room(conn, ctx, turn_id, now)
            # Automatic and direct actions are stored ready: nothing waits for the owner.
            ready = mode in (ApprovalMode.AUTOMATIC, ApprovalMode.DIRECT)
            state = ActionState.READY if ready else ActionState.AWAITING_APPROVAL
            # A confirm-token action stores the hash of a nonce nobody is shown, only to satisfy
            # the awaiting-approval constraint: the exact approval line can never match it.
            nonce = None if ready else new_nonce()
            shown_nonce = nonce if mode is ApprovalMode.EXACT else None
            action_id = ActionId(new_id("act"))
            try:
                conn.execute(
                    "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
                    " payload_schema_version, policy_revision, logical_effect_key,"
                    " effect_occurrence, payload_hash, payload_json, preview, evidence_json,"
                    " obligation_id, obligation_revision, state, nonce_hash, attempts, redacted,"
                    " created_at, expires_at, updated_at, target_connection_id,"
                    " target_connection_generation, origin, turn_id, tainted,"
                    " has_other_attendees, approval_mode, task_ref)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, ?, ?)",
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
                        origin.value,
                        turn_id,
                        int(tainted),
                        int(has_other_attendees),
                        mode.value,
                        task_ref,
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
            origin=origin,
            tainted=tainted,
            has_other_attendees=has_other_attendees,
            turn_id=turn_id,
            approval_mode=mode,
            task_ref=task_ref,
        )
        return ProposedAction(proposal=proposal, state=state, nonce=shown_nonce, linked=False)

    def get(self, ctx: TrustedContext, action_id: str) -> StoredAction | None:
        with self._store.db.reader() as conn:
            return load_action(conn, ctx.owner_id, action_id)

    def find_by_button(
        self, ctx: TrustedContext, token_id: str, *, connection_id: str, now: datetime
    ) -> tuple[StoredAction, NoticeButton] | None:
        """The delivered notice and the button a tap's `callback_data` names, or None.

        Looks only at this owner's notices sent through `connection_id` (the chat the tap came
        from), that were delivered (`confirmed`, or `unknown`: the send may have landed), still
        hold their payload and have not expired. A settled-but-undelivered notice (denied,
        cancelled, expired), an erased one and an old one answer None. Tokens are deterministic
        per notice and kind (`new_button_token`), so two different notices holding one token is
        a fault: `ambiguous`, never a guess. What the tap means comes from the stored notice,
        never from the token's text."""
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT a.* FROM actions a WHERE a.owner_id = ? AND a.capability = ?"
                " AND a.target_connection_id = ? AND a.state IN (?, ?) AND a.redacted = 0"
                " AND a.expires_at > ? AND json_extract(a.payload_json, '$.arguments.buttons')"
                " IS NOT NULL AND EXISTS (SELECT 1 FROM json_each("
                "json_extract(a.payload_json, '$.arguments.buttons')) b"
                " WHERE json_extract(b.value, '$.token_id') = ?) ORDER BY a.rowid DESC",
                (
                    ctx.owner_id,
                    CapabilityId.NOTIFY_OWNER.value,
                    connection_id,
                    ActionState.CONFIRMED.value,
                    ActionState.UNKNOWN.value,
                    to_text(now),
                    token_id,
                ),
            ).fetchall()
        found: list[tuple[StoredAction, NoticeButton]] = []
        for row in rows:
            action = action_from_row(row)
            payload = action.payload
            if payload is None:
                continue
            found.extend(
                (action, button) for button in buttons_of(payload) if button.token_id == token_id
            )
        if len({action.action_id for action, _ in found}) > 1:
            raise PaError(ErrorCategory.AMBIGUOUS, "more than one notice holds that button")
        return found[0] if found else None

    def confirmation_of(
        self, ctx: TrustedContext, token_id: str
    ) -> tuple[StoredAction, bool] | None:
        """The action a confirmation token was issued for and whether the token is spent (used,
        declined, expired or superseded), or None for a token this owner never had. Reads only;
        the token itself is checked and spent by `ApprovalService`."""
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT action_id, outcome FROM confirmation_tokens"
                " WHERE token_hash = ? AND owner_id = ?",
                (nonce_digest(token_id), ctx.owner_id),
            ).fetchone()
            action = None if row is None else load_action(conn, ctx.owner_id, row["action_id"])
        if row is None or action is None:
            return None
        return action, row["outcome"] is not None

    def redact_confirmation_notice(
        self, ctx: TrustedContext, notice_id: str, now: datetime
    ) -> bool:
        """Drop the stored text and buttons of a confirmation notice whose confirmation has ended.

        The notice holds a preview of a pending change (an event title) and the clear
        confirmation token. Once the confirmation is used, declined, superseded or expired, or its
        action is no longer waiting, or the notice itself has expired, nothing needs them: the
        payload, the preview and the token go (`redacted = 1`, `payload_hash` stays so a replayed
        proposal still finds the row), and a late tap finds no notice. A notice that was never
        delivered is cancelled too, so it cannot be sent later. Returns whether it redacted."""
        with self._store.writer.transaction() as conn:
            return self._redact_if_ended(conn, ctx, notice_id, now)

    def redact_source_notice(self, ctx: TrustedContext, notice_id: str) -> bool:
        """Drop the buttons of a source request notice whose request is over (Yes, No, replaced
        or expired). Its tokens hold the one-use code of the disconnect, which nothing needs
        afterwards, so the payload and preview go and a late tap finds no notice."""
        with self._store.writer.transaction() as conn:
            return self._redact_source(conn, ctx, notice_id)

    def redact_ended_source_notices(
        self, ctx: TrustedContext, now: datetime, *, ttl: timedelta
    ) -> int:
        """The sweep for source request notices older than the request's life (nobody tapped
        them, or a newer request replaced them)."""
        with self._store.db.reader() as conn:
            found = conn.execute(
                "SELECT action_id FROM actions WHERE owner_id = ? AND capability = ?"
                " AND redacted = 0 AND created_at <= ?"
                " AND (json_extract(payload_json, '$.arguments.buttons') LIKE ?"
                " OR json_extract(payload_json, '$.arguments.buttons') LIKE ?"
                " OR json_extract(payload_json, '$.arguments.buttons') LIKE ?"
                " OR json_extract(payload_json, '$.arguments.buttons') LIKE ?)"
                " ORDER BY rowid LIMIT 500",
                (
                    ctx.owner_id,
                    CapabilityId.NOTIFY_OWNER.value,
                    to_text(now - ttl),
                    f'%"kind":"{ButtonKind.SOURCE_YES.value}"%',
                    f'%"kind":"{ButtonKind.SKILL_UNDO.value}"%',
                    f'%"kind":"{ButtonKind.WF_ON.value}"%',
                    f'%"kind":"{ButtonKind.EDIT_YES.value}"%',
                ),
            ).fetchall()
        if not found:
            return 0
        with self._store.writer.transaction() as conn:
            return sum(self._redact_source(conn, ctx, row["action_id"]) for row in found)

    @staticmethod
    def _redact_source(conn: sqlite3.Connection, ctx: TrustedContext, notice_id: str) -> bool:
        notice = load_action(conn, ctx.owner_id, notice_id)
        if (
            notice is None
            or notice.redacted
            or notice.capability is not CapabilityId.NOTIFY_OWNER
            or notice.payload is None
            or not any(
                b.kind
                in {
                    ButtonKind.SOURCE_YES,
                    ButtonKind.SOURCE_NO,
                    ButtonKind.SKILL_UNDO,
                    ButtonKind.WF_ON,
                    ButtonKind.WF_NO,
                    ButtonKind.EDIT_YES,
                    ButtonKind.EDIT_NO,
                }
                for b in buttons_of(notice.payload)
            )
        ):
            return False
        conn.execute(
            "UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1,"
            " state = CASE WHEN state IN (?, ?, ?, ?) THEN ? ELSE state END"
            " WHERE owner_id = ? AND action_id = ? AND redacted = 0",
            (
                ActionState.PROPOSED.value,
                ActionState.AWAITING_APPROVAL.value,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                ActionState.CANCELLED.value,
                ctx.owner_id,
                notice_id,
            ),
        )
        return True

    def redact_ended_confirmation_notices(self, ctx: TrustedContext, now: datetime) -> int:
        """The supervisor's sweep: every confirmation notice of this owner whose confirmation has
        ended (see `redact_confirmation_notice`), including those nobody tapped. Returns the
        number redacted."""
        with self._store.db.reader() as conn:
            found = conn.execute(
                "SELECT action_id FROM actions WHERE owner_id = ? AND capability = ?"
                " AND redacted = 0 AND json_extract(payload_json, '$.arguments.template') = ?"
                " ORDER BY rowid LIMIT 500",
                (ctx.owner_id, CapabilityId.NOTIFY_OWNER.value, CONFIRMATION_TEMPLATE),
            ).fetchall()
        redacted = self.redact_ended_source_notices(ctx, now, ttl=SOURCE_REQUEST_TTL)
        if not found:
            return redacted
        with self._store.writer.transaction() as conn:
            for row in found:
                redacted += self._redact_if_ended(conn, ctx, row["action_id"], now)
        return redacted

    @staticmethod
    def _redact_if_ended(
        conn: sqlite3.Connection, ctx: TrustedContext, notice_id: str, now: datetime
    ) -> bool:
        notice = load_action(conn, ctx.owner_id, notice_id)
        if (
            notice is None
            or notice.redacted
            or notice.capability is not CapabilityId.NOTIFY_OWNER
            or notice.payload is None
            or notice.payload.arguments.get("template") != CONFIRMATION_TEMPLATE
        ):
            return False
        ended = now >= notice.expires_at
        confirm = next(
            (b for b in buttons_of(notice.payload) if b.kind is ButtonKind.CONFIRM), None
        )
        if not ended and confirm is not None:
            token = conn.execute(
                "SELECT action_id, outcome, expires_at FROM confirmation_tokens"
                " WHERE token_hash = ? AND owner_id = ?",
                (nonce_digest(confirm.token_id), ctx.owner_id),
            ).fetchone()
            waiting = None if token is None else load_action(conn, ctx.owner_id, token["action_id"])
            ended = (
                token is None
                or token["outcome"] is not None
                or now >= from_text(token["expires_at"])
                or waiting is None
                or waiting.state is not ActionState.AWAITING_APPROVAL
            )
        elif confirm is None:
            ended = True  # a confirmation notice with no confirm button has nothing to wait for
        if not ended:
            return False
        conn.execute(
            "UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1,"
            " state = CASE WHEN state IN (?, ?, ?, ?) THEN ? ELSE state END"
            " WHERE owner_id = ? AND action_id = ? AND redacted = 0",
            (
                ActionState.PROPOSED.value,
                ActionState.AWAITING_APPROVAL.value,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                ActionState.CANCELLED.value,
                ctx.owner_id,
                notice_id,
            ),
        )
        return True

    def find_by_sent_message(
        self, ctx: TrustedContext, connection_id: str, chat_id: str, provider_message_id: str
    ) -> StoredAction | None:
        """The notice a chat message was sent as (a swipe-reply names its provider message ID),
        or None. Read from `sent_messages`, which the outbox fills when the send is confirmed."""
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT a.* FROM sent_messages m JOIN actions a ON a.owner_id = m.owner_id"
                " AND a.action_id = m.action_id WHERE m.owner_id = ? AND m.connection_id = ?"
                " AND m.chat_id = ? AND m.provider_message_id = ?",
                (ctx.owner_id, connection_id, chat_id, provider_message_id),
            ).fetchone()
        return None if row is None else action_from_row(row)

    # --- checks -----------------------------------------------------------------------------

    def _voiced(
        self, ctx: TrustedContext, payload: ActionPayload, intent_key: str
    ) -> ActionPayload:
        """An owner notice in the voice's words (D4.18), decided here, before the store and the
        claim, so the hash covers the text that is sent and no model runs after a claim.

        The rewrite differs on every call, so when this notice is already stored in its spoken
        form the stored payload is reused (a replay links to it instead of conflicting with its
        own earlier wording). A stored notice with other content, or with its text erased, is
        left to the usual checks, and the payload goes in as code wrote it. A rewrite the gateway
        would refuse falls back to the code text."""
        voice = self._store.notice_voice
        speak = None if voice is None else voice(payload)
        if speak is None:
            return payload
        try:
            key = logical_effect_key(payload, intent_key)
        except ValueError:
            return payload  # `propose` refuses it with its typed error
        with self._store.db.reader() as conn:
            stored = conn.execute(
                "SELECT payload_json FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
                " AND effect_occurrence = 1 AND payload_json IS NOT NULL ORDER BY rowid DESC"
                " LIMIT 1",
                (ctx.owner_id, key),
            ).fetchone()
        if stored is not None:
            earlier = ActionPayload.model_validate_json(stored["payload_json"])
            return earlier if _without_text(earlier) == _without_text(payload) else payload
        spoken = speak()  # outside any transaction: it may wait for the model
        try:
            spoken = ActionPayload.model_validate(spoken.model_dump())
            self._check_payload(ctx, spoken)
        except (ValueError, PaError):
            return payload
        if _without_text(spoken) != _without_text(payload):
            return payload  # the voice may change the wording only (SEC-250 F5)
        return spoken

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
        given = frozenset(payload.arguments)
        if not spec.arguments <= given or not given <= spec.arguments | spec.optional_arguments:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "payload arguments are not exactly the ones this capability declares",
            )
        if BUTTONS_ARGUMENT in given:
            buttons_of(payload)  # a malformed or oversized button list is refused here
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
    def _require_write_room(
        conn: sqlite3.Connection, ctx: TrustedContext, turn_id: str | None, now: datetime
    ) -> None:
        """At most `OWNER_CHAT_WRITES_PER_TURN` calendar writes in one chat turn and
        `OWNER_CHAT_WRITES_PER_DAY` per owner in any rolling 24 hours, else `rate_limited`.

        Counts what could still happen or did: a denied, expired or cancelled action, and one
        whose window passed unused, made no calendar write and takes no room. A `confirm_token`
        action is the exception and counts in every state, inside the window: asking is what the
        limit bounds there, and a model that proposes, is declined and proposes again must not be
        able to keep the owner's phone buzzing. The messages are literals that repeat the limits
        (a test pins them). Runs after the link check, so a replay of a write already stored is
        returned as it is and never refused."""
        marks = ",".join("?" for _ in OWNER_CHAT_WRITE_CAPABILITIES)
        live = (
            f"owner_id = ? AND origin = ? AND capability IN ({marks})"
            " AND (approval_mode = 'confirm_token' OR (state NOT IN"
            " ('denied', 'expired', 'cancelled') AND NOT (state IN ('ready', 'awaiting_approval')"
            " AND expires_at <= ?)))"
        )
        base = (ctx.owner_id, ProposalOrigin.OWNER_CHAT.value, *OWNER_CHAT_WRITE_CAPABILITIES)
        stamp = to_text(now)
        in_turn = conn.execute(
            f"SELECT COUNT(*) FROM actions WHERE {live} AND turn_id = ?",  # noqa: S608  # fixed text and one "?" per capability
            (*base, stamp, turn_id),
        ).fetchone()[0]
        if in_turn >= OWNER_CHAT_WRITES_PER_TURN:
            raise PaError(
                ErrorCategory.RATE_LIMITED,
                "at most 3 calendar changes in one turn",
            )
        today = conn.execute(
            f"SELECT COUNT(*) FROM actions WHERE {live} AND created_at > ?",  # noqa: S608  # fixed text and one "?" per capability
            (*base, stamp, to_text(now - OWNER_CHAT_WRITE_WINDOW)),
        ).fetchone()[0]
        if today >= OWNER_CHAT_WRITES_PER_DAY:
            raise PaError(
                ErrorCategory.RATE_LIMITED,
                "at most 20 calendar changes in 24 hours",
            )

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
            origin=stored.origin,
            tainted=stored.tainted,
            has_other_attendees=stored.has_other_attendees,
            turn_id=stored.turn_id,
            approval_mode=stored.approval_mode,
            task_ref=stored.task_ref,
        )
        return ProposedAction(proposal=proposal, state=stored.state, nonce=None, linked=True)
