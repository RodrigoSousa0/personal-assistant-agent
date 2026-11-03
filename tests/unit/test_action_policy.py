"""D6 acceptance 13: the static capability registry is the only source of what may be done."""

from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
from typing import Any, cast

import pytest

from pa.actions import policy
from pa.actions.policy import APPROVAL_LIFETIME, CAPABILITIES, POLICY_REVISION, spec_for
from pa.core.models import ApprovalRule, CapabilityId, EffectClass
from pa.core.results import ErrorCategory, PaError


def test_every_capability_id_has_a_spec_and_nothing_else_is_registered() -> None:
    assert set(CAPABILITIES) == set(CapabilityId)
    for capability in CapabilityId:
        spec = spec_for(capability)
        assert spec.capability is capability
        assert spec.capability_version >= 1 and spec.payload_schema_version >= 1


def test_there_is_no_payment_or_generic_send_capability() -> None:
    assert {c.value for c in CapabilityId} == {
        "notify_owner",
        "calendar_move_event",
        "calendar_create_event",
        "calendar_delete_event",
    }


def test_an_unregistered_capability_is_refused() -> None:
    with pytest.raises(PaError) as caught:
        spec_for(cast(CapabilityId, "pay_bill"))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_never_capability_is_refused_even_when_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked = replace(CAPABILITIES[CapabilityId.NOTIFY_OWNER], approval=ApprovalRule.NEVER)
    monkeypatch.setattr(
        policy, "CAPABILITIES", MappingProxyType({CapabilityId.NOTIFY_OWNER: blocked})
    )
    with pytest.raises(PaError) as caught:
        spec_for(CapabilityId.NOTIFY_OWNER)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_the_owner_notice_is_automatic_with_a_fixed_destination_effect_class() -> None:
    spec = spec_for(CapabilityId.NOTIFY_OWNER)
    assert spec.approval is ApprovalRule.AUTOMATIC
    assert spec.effect_class is EffectClass.OWNER_NOTICE
    assert spec.retry_known_not_sent is True
    assert spec.arguments == frozenset({"template", "text"})
    assert spec.verifier == "owner_channel.accepted"


def test_the_calendar_move_needs_approval_and_is_never_retried_blindly() -> None:
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    assert spec.approval is ApprovalRule.OWNER_APPROVAL
    assert spec.effect_class is EffectClass.PROVIDER_WRITE
    assert spec.retry_known_not_sent is False
    assert spec.arguments == frozenset({"calendar_id", "event_id", "etag", "title", "start", "end"})
    assert spec.verifier == "calendar.readback"


def test_the_calendar_create_needs_approval_and_is_never_retried_blindly() -> None:
    spec = spec_for(CapabilityId.CALENDAR_CREATE_EVENT)
    assert spec.approval is ApprovalRule.OWNER_APPROVAL
    assert spec.effect_class is EffectClass.PROVIDER_WRITE
    assert spec.retry_known_not_sent is False
    assert spec.target_required is True
    assert spec.lifetime == APPROVAL_LIFETIME
    # No attendees, location, description, recipient or URL slot exists to fill.
    assert spec.arguments == frozenset({"calendar_id", "event_key", "title", "start", "end"})
    assert spec.verifier == "calendar.readback_created"


def test_the_calendar_delete_needs_approval_and_is_never_retried_blindly() -> None:
    spec = spec_for(CapabilityId.CALENDAR_DELETE_EVENT)
    assert spec.approval is ApprovalRule.OWNER_APPROVAL
    assert spec.effect_class is EffectClass.PROVIDER_WRITE
    assert spec.retry_known_not_sent is False
    assert spec.target_required is True
    # The event, the precondition and the two words the owner sees. No attendee, recipient or URL.
    assert spec.arguments == frozenset({"calendar_id", "event_key", "etag", "title", "start"})
    assert spec.verifier == "calendar.readback_deleted"


def test_the_policy_revision_moved_with_the_delete_capability() -> None:
    assert POLICY_REVISION == 4


def test_the_registry_cannot_be_changed_at_runtime() -> None:
    registry = cast(Any, CAPABILITIES)
    with pytest.raises(TypeError):
        registry[CapabilityId.NOTIFY_OWNER] = CAPABILITIES[CapabilityId.CALENDAR_MOVE_EVENT]
    assert POLICY_REVISION >= 1
