"""Offering an Undo or a switch-on to the owner as a held item (AD-35 section 11.1; D7.6c body).

A `reads` workflow switches itself on and the owner gets an Undo (a `skill_undo` tap). A `changes`
workflow is offered (`workflow_on`, the typed one-use code). Where the interface that asked cannot
hold an item (a terminal turn before H2a), the result is `unavailable` and the workflow stays
`checked`; `/workflows on` issues the item later.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pa.core.action_workflows import StoredActionWorkflow
from pa.core.models import OwnerInterface, TrustedContext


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
