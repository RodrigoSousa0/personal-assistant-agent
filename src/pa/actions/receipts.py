"""Receipt verifiers: evidence that an effect really happened (plan sections 6 and 8; AD-11).

A dispatch outcome says what the adapter reported; a receipt says a check against the provider
agrees. The verifier named by the capability spec decides which phase the evidence supports:
an owner notice is only `accepted` (the chat provider took it), a calendar move or create is
`domain_completed` once a read-back shows the requested event, a delete once a read-back
shows it gone. A receipt never closes an
obligation; that is a separate, later transition.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pa.actions.adapters import AdapterAck, EffectAdapter, GoneCheckAdapter, ReadbackAdapter
from pa.actions.calendar_events import parse_create, parse_delete
from pa.actions.policy import spec_for
from pa.core.canonical import payload_hash as hash_payload
from pa.core.clock import ensure_utc
from pa.core.ids import ActionId, new_id
from pa.core.models import (
    ActionPayload,
    ActionReceipt,
    ReceiptOrigin,
    ReceiptPhase,
)
from pa.core.results import ErrorCategory, PaError

_Verifier = Callable[[ActionPayload, AdapterAck, EffectAdapter], ReceiptPhase]


def _owner_channel_accepted(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter
) -> ReceiptPhase:
    if not ack.provider_reference or ack.chat_id != payload.target or not ack.connection_id:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED,
            "the provider acknowledgement does not name the configured owner channel",
        )
    return ReceiptPhase.ACCEPTED


def _calendar_readback(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter
) -> ReceiptPhase:
    if not isinstance(adapter, ReadbackAdapter):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "this adapter cannot read the event back")
    event_id = payload.arguments.get("event_id")
    try:
        want_start = _argument_time(payload, "start")
        want_end = _argument_time(payload, "end")
        found = adapter.readback(str(event_id))
    except PaError:
        raise
    except Exception as exc:  # any read-back failure means the move is unverified
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the event could not be read back") from exc
    if found is None or found.start != want_start or found.end != want_end:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, "the event read back does not show the requested times"
        )
    return ReceiptPhase.DOMAIN_COMPLETED


def _calendar_readback_created(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter
) -> ReceiptPhase:
    """A create is done only when reading the event ID back shows the approved title and times.

    A different event under the same ID (a conflict) or an adapter that cannot report the title
    is not proof, so both fail the check rather than count as done."""
    if not isinstance(adapter, ReadbackAdapter):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "this adapter cannot read the event back")
    try:
        request = parse_create(payload)
        found = adapter.readback(request.event_key)
    except Exception as exc:  # any failure to read it back means the create is unverified
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the event could not be read back") from exc
    if (
        found is None
        or found.summary != request.title
        or found.start != request.start
        or found.end != request.end
    ):
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, "the event read back does not match the approved event"
        )
    return ReceiptPhase.DOMAIN_COMPLETED


def _calendar_readback_deleted(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter
) -> ReceiptPhase:
    """A delete is done only when reading the event ID back shows it gone: not found (404), gone
    (410) or `status=cancelled`. An event that is still there, or a read that fails or cannot be
    told apart from "absent" (an adapter without `is_gone`), is not proof."""
    if not isinstance(adapter, GoneCheckAdapter):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "this adapter cannot read the event back")
    try:
        request = parse_delete(payload)
        gone = adapter.is_gone(request.event_key)
    except Exception as exc:  # any failure to read it back means the delete is unverified
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the event could not be read back") from exc
    if gone is not True:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the event read back is still on the calendar")
    return ReceiptPhase.DOMAIN_COMPLETED


def _argument_time(payload: ActionPayload, name: str) -> datetime:
    value = payload.arguments.get(name)
    if not isinstance(value, str):
        raise PaError(ErrorCategory.VERIFIER_FAILED, f"argument '{name}' is not a timestamp")
    try:
        return ensure_utc(datetime.fromisoformat(value))
    except ValueError as exc:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, f"argument '{name}' is not an aware timestamp"
        ) from exc


VERIFIERS: dict[str, _Verifier] = {
    "owner_channel.accepted": _owner_channel_accepted,
    "calendar.readback": _calendar_readback,
    "calendar.readback_created": _calendar_readback_created,
    "calendar.readback_deleted": _calendar_readback_deleted,
}


def verify(
    payload: ActionPayload, ack: AdapterAck, adapter: EffectAdapter, *, action_id: ActionId
) -> ActionReceipt:
    """Run the capability's verifier and build the receipt, or raise `verifier_failed`.

    Called outside any database transaction: a read-back is provider I/O.
    """
    spec = spec_for(payload.capability)
    if not ack.provider_reference:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "the provider gave no reference")
    verifier = VERIFIERS.get(spec.verifier)
    if verifier is None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "no verifier is registered for this action")
    phase = verifier(payload, ack, adapter)
    return ActionReceipt(
        receipt_id=new_id("rcpt"),
        owner_id=payload.owner_id,
        action_id=action_id,
        payload_hash=hash_payload(payload),
        capability=payload.capability,
        phase=phase,
        origin=ReceiptOrigin.ACTION_CAUSED,
        provider_reference=ack.provider_reference,
        verifier=spec.verifier,
        observed_at=ack.observed_at,
    )
