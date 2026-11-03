"""Static capability registry and action policy (AD-9, H-3, H-12; plan sections 9, 24.2, 24.8).

Policy v1, owned by the integration owner and implemented for Andrei's review. Code decides what
an operation may do; a model, a source, a skill or an MCP annotation never does. There is no
payment, generic send, generic HTTP or arbitrary recipient capability. Hidden retries are off:
only the gateway may repeat a `known_not_sent` attempt, and only where the spec allows it.

Revision 3 (AD-30 5.2) adds how an action is approved. `approval_mode_for` derives it from the
capability, the proposal's source path and two facts the caller states (third-party text entered
the turn; the event has guests). The owner's own chat request for a calendar write runs directly,
asks with a one-use token when it is tainted or the event has guests, and every other path keeps
the exact one-use approval, so the evaluated pipeline is unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

from pa.core.models import (
    ApprovalMode,
    ApprovalRule,
    CapabilityId,
    EffectClass,
    ProposalOrigin,
)
from pa.core.results import ErrorCategory, PaError

# 2: calendar_create_event added (D4.15). An action stored under revision 1 expires on upgrade,
# because consent is never carried across a policy change (plan 24.8).
# 3: calendar_delete_event, the proposal origin and the direct and confirm-token approval modes
# (S0b, AD-30). A pending revision-2 action expires on upgrade for the same reason.
# 4: the calendar move carries the event title (payload schema 2), so the words on the button are
# covered by the payload hash (review B, M3). A pending revision-3 move expires on upgrade.
POLICY_REVISION = 4

# Default from plan section 9 ("approval lifetime ten minutes"); configurable later through a
# reviewed policy change, never by a model.
APPROVAL_LIFETIME = timedelta(minutes=10)
# A confirmation token (the Yes button of a `confirm_token` action) lives as long as an approval.
CONFIRMATION_LIFETIME = timedelta(minutes=10)
# A No on a Yes/No button silences the same exact change for this long, not for ever: the
# owner who changes their mind simply asks again after it (H-11 keeps a refusal of the
# exact-approval kind indefinitely, because that one is a standing decision about a
# proposal; a button is a question put in passing).
DECLINE_COOLDOWN = timedelta(minutes=10)
# Limits on calendar writes that come from the owner's chat (AD-30 5.2). Counted when the
# proposal is stored, so a refused write leaves nothing that could be dispatched.
OWNER_CHAT_WRITES_PER_TURN = 3
OWNER_CHAT_WRITES_PER_DAY = 20
OWNER_CHAT_WRITE_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    capability: CapabilityId
    capability_version: int
    payload_schema_version: int
    effect_class: EffectClass
    approval: ApprovalRule
    # A proposal not dispatched within this lifetime expires (approval lifetime for consent).
    lifetime: timedelta
    # Whether a provably-not-sent attempt may be repeated as a new attempt of the same intent.
    retry_known_not_sent: bool
    # Name of the receipt check that must pass before the effect counts as done.
    verifier: str
    # Argument names the payload must carry, exactly (no extra keys).
    arguments: frozenset[str]
    # Whether a proposal must name the connection it acts on. Fail-closed: an effect with no
    # target connection could never be stopped by pausing, revoking or holding one (D6.6).
    target_required: bool
    # Whether the owner's own chat turn may change the calendar with this capability without the
    # exact approval line (revision 3). Never true for a capability that reaches other people.
    owner_chat_writes: bool = False
    # Arguments a payload may carry in addition to `arguments`. Anything else is refused.
    optional_arguments: frozenset[str] = frozenset()


CAPABILITIES: Mapping[CapabilityId, CapabilitySpec] = MappingProxyType(
    {
        CapabilityId.NOTIFY_OWNER: CapabilitySpec(
            capability=CapabilityId.NOTIFY_OWNER,
            capability_version=1,
            payload_schema_version=1,
            effect_class=EffectClass.OWNER_NOTICE,
            # The destination is fixed trusted configuration (the owner's own control chat), so
            # the notice is automatic; it is still a durable, deduplicated, receipted effect.
            approval=ApprovalRule.AUTOMATIC,
            lifetime=timedelta(hours=24),
            retry_known_not_sent=True,
            verifier="owner_channel.accepted",
            arguments=frozenset({"template", "text"}),
            target_required=True,
            # Up to three inline buttons, built by code (`pa.actions.notice_buttons`), and the
            # compact `format` of the text's styled spans (`pa.channel.owner_text`, D11.8). Both
            # are part of the payload hash, so a stored or approved notice cannot gain style or
            # buttons later. A malformed `format` is sent as plain text, never as a failure.
            # No POLICY_REVISION bump for `format`: an optional argument is backward compatible.
            optional_arguments=frozenset({"buttons", "format"}),
        ),
        CapabilityId.CALENDAR_MOVE_EVENT: CapabilitySpec(
            capability=CapabilityId.CALENDAR_MOVE_EVENT,
            capability_version=1,
            payload_schema_version=2,
            effect_class=EffectClass.PROVIDER_WRITE,
            approval=ApprovalRule.OWNER_APPROVAL,
            lifetime=APPROVAL_LIFETIME,
            # A stale If-Match (HTTP 412) is known_not_sent but needs a new preview and approval,
            # never a blind retry with a refreshed ETag (plan section 8).
            retry_known_not_sent=False,
            verifier="calendar.readback",
            arguments=frozenset({"calendar_id", "event_id", "etag", "title", "start", "end"}),
            target_required=True,
            owner_chat_writes=True,
        ),
        CapabilityId.CALENDAR_CREATE_EVENT: CapabilitySpec(
            capability=CapabilityId.CALENDAR_CREATE_EVENT,
            capability_version=1,
            payload_schema_version=1,
            effect_class=EffectClass.PROVIDER_WRITE,
            approval=ApprovalRule.OWNER_APPROVAL,
            lifetime=APPROVAL_LIFETIME,
            # The event id is derived from the effect's identity, so a repeat of the same insert
            # is HTTP 409, never a second event. A provable non-send still needs a new preview
            # and approval, not a silent second attempt.
            retry_known_not_sent=False,
            verifier="calendar.readback_created",
            # `event_key` is the provider event id, chosen by code and never by a model.
            arguments=frozenset({"calendar_id", "event_key", "title", "start", "end"}),
            target_required=True,
            owner_chat_writes=True,
        ),
        CapabilityId.CALENDAR_DELETE_EVENT: CapabilitySpec(
            capability=CapabilityId.CALENDAR_DELETE_EVENT,
            capability_version=1,
            payload_schema_version=1,
            effect_class=EffectClass.PROVIDER_WRITE,
            approval=ApprovalRule.OWNER_APPROVAL,
            lifetime=APPROVAL_LIFETIME,
            # A stale If-Match (HTTP 412) or an event that is already gone is known_not_sent and
            # needs a new look at the calendar, never a blind retry.
            retry_known_not_sent=False,
            verifier="calendar.readback_deleted",
            # `event_key` is the provider's ID of the event to delete and `etag` the precondition
            # it was read at. `title` and `start` are what the owner is shown: they are in the
            # payload so the hash the owner confirms covers the words on the button.
            arguments=frozenset({"calendar_id", "event_key", "etag", "title", "start"}),
            target_required=True,
            owner_chat_writes=True,
        ),
    }
)

# The capabilities whose owner-chat writes are counted against the per-turn and per-day limits.
OWNER_CHAT_WRITE_CAPABILITIES = tuple(
    sorted(c.value for c, s in CAPABILITIES.items() if s.owner_chat_writes)
)


def spec_for(capability: CapabilityId) -> CapabilitySpec:
    spec = CAPABILITIES.get(capability)
    if spec is None or spec.approval is ApprovalRule.NEVER:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "capability is not registered")
    return spec


def default_origin(spec: CapabilitySpec) -> ProposalOrigin:
    """The origin of a proposal whose caller named none: an automatic owner notice is the
    notification path, anything else the worker. Never `owner_chat`, which a caller must claim
    explicitly with a context from the owner's own channel."""
    if spec.approval is ApprovalRule.AUTOMATIC:
        return ProposalOrigin.NOTIFICATION
    return ProposalOrigin.WORKER


def approval_mode_for(
    spec: CapabilitySpec, origin: ProposalOrigin, *, tainted: bool, has_other_attendees: bool
) -> ApprovalMode:
    """How an action with these facts is approved (policy revision 3). Pure and total.

    - an automatic capability stays automatic;
    - an owner-chat calendar write is `direct`, unless third-party text entered the turn or the
      event has guests, which makes it `confirm_token`;
    - everything else, every other origin included, is the exact one-use approval.
    """
    if spec.approval is ApprovalRule.AUTOMATIC:
        return ApprovalMode.AUTOMATIC
    if origin is ProposalOrigin.OWNER_CHAT and spec.owner_chat_writes:
        if tainted or has_other_attendees:
            return ApprovalMode.CONFIRM_TOKEN
        return ApprovalMode.DIRECT
    return ApprovalMode.EXACT


def is_effect_bearing(capabilities: tuple[CapabilityId, ...]) -> bool:
    """Whether a procedure declaring these capabilities is action-bearing (plan 3.6).

    Conservative on purpose: every registered capability, the fixed owner notice included,
    produces an external effect, so any declared capability needs the owner's activation
    consent. Only a procedure with no capability is non-effect. A model-written risk label
    never enters this decision; an unregistered capability is refused outright.
    """
    for capability in capabilities:
        spec_for(capability)
    return bool(capabilities)
