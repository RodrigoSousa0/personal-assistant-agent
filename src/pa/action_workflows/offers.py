"""Offering an Undo or a switch-on to the owner as a held item (AD-35 section 11.1; D7.6c body).

A `reads` workflow switches itself on and the owner gets an Undo (a `skill_undo` tap). A `changes`
workflow is offered (`workflow_on`, the typed one-use code). Where the interface that asked cannot
hold an item (a terminal turn before H2a), the result is `unavailable` and the workflow stays
`checked`; `/workflows on` issues the item later.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pa.action_workflows.held import ActionWorkflowOffer, ActionWorkflowUndo
from pa.core.action_workflows import StoredActionWorkflow
from pa.core.models import OwnerInterface, TrustedContext

_LOG = logging.getLogger(__name__)


class OfferStatus(StrEnum):
    HELD = "held"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class OfferResult:
    status: OfferStatus
    item_id: str | None = None  # the desk's item ID when held
    reason: str | None = None  # a code, never text


class WorkflowOffers(Protocol):
    def offer_undo(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult: ...

    def offer_switch_on(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult: ...


class UnbuiltOffers:
    """Until D7.6c: nothing is held, and the caller is told so."""

    def offer_undo(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        return OfferResult(OfferStatus.UNAVAILABLE, reason="not_built")

    def offer_switch_on(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        return OfferResult(OfferStatus.UNAVAILABLE, reason="not_built")


# --- the held-item implementation (D7.6c) --------------------------------------------------------


class _Issued(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def item_id(self) -> str: ...


class UndoBook(Protocol):
    """`SkillUndos`, as far as offering goes (the channel package is not imported here)."""

    def offer_item(
        self,
        principal: str,
        channel: str,
        chat_ref: str,
        payload: ActionWorkflowUndo,
        *,
        asked_in: OwnerInterface,
    ) -> _Issued: ...


class SwitchOnBook(Protocol):
    """`SkillUndos.workflows`, as far as offering goes."""

    def offer_action(
        self,
        principal: str,
        channel: str,
        chat_ref: str,
        offer: ActionWorkflowOffer,
        *,
        asked_in: OwnerInterface,
    ) -> _Issued: ...


class LearnedNotifier(Protocol):
    """Shows the learned notice on the interface that asked. `token` is the Undo's button code, or
    None when the notice has no button. Never raises into the check pass."""

    def present(
        self, stored: StoredActionWorkflow, asked_in: OwnerInterface, token: str | None
    ) -> None: ...


class HeldOffers:
    """Holds the Undo of a workflow that switched itself on and the offer to switch on one that
    changes things, bound to the owner and the interface that asked. A terminal turn cannot hold
    an item (H2a), so the result there is `unavailable` and nothing is made."""

    def __init__(
        self, undos: UndoBook, switch_ons: SwitchOnBook, notifier: LearnedNotifier | None = None
    ) -> None:
        self._undos = undos
        self._switch_ons = switch_ons
        self._notifier = notifier

    def offer_undo(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        if asked_in is OwnerInterface.TERMINAL:
            self._notify(stored, asked_in, None)  # the notice names `/workflows off`; no Undo
            return OfferResult(OfferStatus.UNAVAILABLE, reason="terminal_cannot_hold")
        undo = ActionWorkflowUndo(stored.workflow_id, stored.version, stored.payload_hash)
        issued = self._undos.offer_item(
            str(ctx.owner_id), asked_in.value, resource_id, undo, asked_in=asked_in
        )
        self._notify(stored, asked_in, issued.code)
        return OfferResult(OfferStatus.HELD, item_id=issued.item_id)

    def offer_switch_on(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        asked_in: OwnerInterface,
        resource_id: str,
    ) -> OfferResult:
        if asked_in is OwnerInterface.TERMINAL:
            return OfferResult(OfferStatus.UNAVAILABLE, reason="terminal_cannot_hold")
        offer = ActionWorkflowOffer(
            stored.workflow_id, stored.version, stored.payload_hash, stored.workflow.effect_class
        )
        issued = self._switch_ons.offer_action(
            str(ctx.owner_id), asked_in.value, resource_id, offer, asked_in=asked_in
        )
        self._notify(stored, asked_in, None)  # no button: the typed code is spent in the app
        return OfferResult(OfferStatus.HELD, item_id=issued.item_id)

    def _notify(
        self, stored: StoredActionWorkflow, asked_in: OwnerInterface, token: str | None
    ) -> None:
        if self._notifier is None:
            return
        try:
            self._notifier.present(stored, asked_in, token)
        except Exception as exc:  # a notice that fails leaves the item held; the desk lists it
            _LOG.warning("action workflow notice not shown (%s)", type(exc).__name__)
