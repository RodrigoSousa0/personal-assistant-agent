"""Static capability registry and action policy (AD-9, H-3, H-12; plan sections 9, 24.2, 24.8).

Policy v1, owned by the integration owner and implemented for Andrei's review. Code decides what
an operation may do; a model, a source, a skill or an MCP annotation never does. There is no
payment, generic send, generic HTTP or arbitrary recipient capability. Hidden retries are off:
only the gateway may repeat a `known_not_sent` attempt, and only where the spec allows it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

from pa.core.models import ApprovalRule, CapabilityId, EffectClass
from pa.core.results import ErrorCategory, PaError

# 2: calendar_create_event added (D4.15). An action stored under revision 1 expires on upgrade,
# because consent is never carried across a policy change (plan 24.8).
POLICY_REVISION = 2

# Default from plan section 9 ("approval lifetime ten minutes"); configurable later through a
# reviewed policy change, never by a model.
APPROVAL_LIFETIME = timedelta(minutes=10)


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
        ),
        CapabilityId.CALENDAR_MOVE_EVENT: CapabilitySpec(
            capability=CapabilityId.CALENDAR_MOVE_EVENT,
            capability_version=1,
            payload_schema_version=1,
            effect_class=EffectClass.PROVIDER_WRITE,
            approval=ApprovalRule.OWNER_APPROVAL,
            lifetime=APPROVAL_LIFETIME,
            # A stale If-Match (HTTP 412) is known_not_sent but needs a new preview and approval,
            # never a blind retry with a refreshed ETag (plan section 8).
            retry_known_not_sent=False,
            verifier="calendar.readback",
            arguments=frozenset({"calendar_id", "event_id", "etag", "start", "end"}),
            target_required=True,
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
        ),
    }
)


def spec_for(capability: CapabilityId) -> CapabilitySpec:
    spec = CAPABILITIES.get(capability)
    if spec is None or spec.approval is ApprovalRule.NEVER:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "capability is not registered")
    return spec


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
