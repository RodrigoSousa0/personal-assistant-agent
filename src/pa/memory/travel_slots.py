"""The destination and origin of a trip, as typed facts bound to one obligation (D6.8).

Why facts. A slot could also be a typed field of the obligation, but that is a change of the core
record and of the schema, which only the integration owner makes. A fact reuses what a slot needs
anyway: the closed predicate registry (`obligation.travel.destination` and `.origin`, an airport
code and nothing else), evidence that code checks word for word in a retained source revision,
erasure that follows the source, and `/why`.

What a fact cannot do alone is belong to one obligation: a fact slot is one per subject and
predicate, so a second trip would replace the first trip's destination. `read_slots` therefore
answers only from a fact whose evidence is one of the obligation's own evidence spans (the same
event, revision and span), so the destination of the Christmas trip is never read as the
destination of Easter. A slot is a lookup of a quote that code verified (triage) or that the owner
typed (chat), through the closed place table; no model output reaches it any other way.

A triage slot needs the owner's entity (the subject of every temporal fact), which exists once
the owner has written in that source. Until then the obligation stands without slots and no
search is built; the notice says why.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from pydantic import ValidationError

from pa.core.canonical import stable_key
from pa.core.clock import Clock
from pa.core.ids import EntityId
from pa.core.models import (
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    Obligation,
    ObligationLinkCommand,
    Record,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel, validate_evidence
from pa.memory.facts import FactService
from pa.memory.places import is_airport_code

__all__ = [
    "DESTINATION_PREDICATE",
    "ORIGIN_PREDICATE",
    "SlotFact",
    "TravelCommand",
    "TravelSlots",
    "read_slots",
    "record_owner_slots",
    "slots_of",
]

DESTINATION_PREDICATE = "obligation.travel.destination"
ORIGIN_PREDICATE = "obligation.travel.origin"
_PREDICATES = (DESTINATION_PREDICATE, ORIGIN_PREDICATE)
_MAX_CANDIDATES = 16


class SlotFact(Record):
    """One verified slot: the fact's predicate, the airport code, and the exact span of the
    quote it was looked up from."""

    predicate: str
    code: str
    evidence: EvidenceRef


class TravelCommand(ObligationLinkCommand):
    """The triage command of a travel obligation whose destination or origin was verified.

    The core command stays as it is: this adds only the slots, and only when there are some, so a
    command that carries none is exactly the core record. A linker that knows slots (the fact
    publisher) reads them; one that does not (the plain service) sees an ordinary command."""

    slots: tuple[SlotFact, ...] = ()


def slots_of(command: ObligationLinkCommand) -> tuple[SlotFact, ...]:
    return command.slots if isinstance(command, TravelCommand) else ()


@dataclass(frozen=True, slots=True)
class TravelSlots:
    destination: str | None = None
    origin: str | None = None


def _span(ref: EvidenceRef) -> tuple[str, str, int, int]:
    return ref.source_event_id, ref.revision, ref.span_start, ref.span_end


def read_slots(store: Store, ctx: TrustedContext, obligation: Obligation) -> TravelSlots:
    """The slots of this obligation, or empty ones. Blocking.

    A fact counts only when it is still supported (its evidence retained and unchanged) and cites
    a span the obligation itself cites. The newest such fact of each predicate wins."""
    if obligation.owner_id != ctx.owner_id or not obligation.evidence:
        return TravelSlots()
    spans = {_span(ref) for ref in obligation.evidence}
    events = tuple(dict.fromkeys(ref.source_event_id for ref in obligation.evidence))[:32]
    found: dict[str, str] = {}
    with store.db.reader() as conn:
        for predicate in _PREDICATES:
            rows = conn.execute(
                "SELECT c.payload_json FROM fact_changes c JOIN fact_supports s"  # noqa: S608 - placeholders only
                " ON s.owner_id = c.owner_id AND s.fact_id = c.fact_id"
                " WHERE c.owner_id = ? AND c.predicate = ? AND c.erased = 0"
                " AND c.operation = ? AND c.payload_json IS NOT NULL"
                " AND NOT EXISTS (SELECT 1 FROM fact_supersessions x"
                " WHERE x.owner_id = c.owner_id AND x.target_fact_id = c.fact_id)"
                f" AND s.source_event_id IN ({','.join('?' for _ in events)})"
                " ORDER BY c.revision DESC LIMIT ?",
                (ctx.owner_id, predicate, FactOperation.ASSERT.value, *events, _MAX_CANDIDATES),
            ).fetchall()
            for row in rows:
                code = _supported_code(conn, ctx, row["payload_json"], spans)
                if code is not None:
                    found[predicate] = code
                    break
    return TravelSlots(found.get(DESTINATION_PREDICATE), found.get(ORIGIN_PREDICATE))


def _supported_code(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    payload: str,
    spans: set[tuple[str, str, int, int]],
) -> str | None:
    try:
        delta = FactDelta.model_validate_json(payload)
    except ValidationError:
        return None
    value = delta.value
    if not isinstance(value, str) or not is_airport_code(value):
        return None
    if not any(_span(ref) in spans for ref in delta.evidence):
        return None
    try:
        for ref in delta.evidence:
            validate_evidence(conn, ctx, ref, publishing=False)
    except PaError:
        return None
    return value


def record_owner_slots(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    owner_entity: EntityId,
    obligation: Obligation,
    *,
    destination: str | None = None,
    origin: str | None = None,
) -> None:
    """Set the slots of a task the owner made in chat, directly (owner authority).

    The codes are the closed place table's answer to what the owner typed, looked up by the
    caller; the support is the owner's own task text, which the obligation already cites. Only an
    owner channel may write them, and the same call twice changes nothing. Blocking."""
    require_owner_channel(ctx)
    if obligation.owner_id != ctx.owner_id or not obligation.evidence:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the task is not this owner's")
    ref = obligation.evidence[0]
    facts = FactService(store, clock)
    for predicate, code in ((DESTINATION_PREDICATE, destination), (ORIGIN_PREDICATE, origin)):
        if code is None:
            continue
        if not is_airport_code(code):
            raise PaError(ErrorCategory.INVALID_INPUT, "a slot is an airport code of the table")
        key = "owner_slot:" + stable_key(ctx.owner_id, obligation.obligation_id, predicate, code)
        with store.writer.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM fact_changes WHERE owner_id = ? AND mutation_key = ?",
                (ctx.owner_id, key[:200]),
            ).fetchone():
                continue  # written by an earlier attempt: the slot's revision has moved on since
            slot = conn.execute(
                "SELECT revision FROM fact_slots WHERE owner_id = ? AND subject_id = ?"
                " AND predicate = ?",
                (ctx.owner_id, owner_entity, predicate),
            ).fetchone()
            facts.apply_in(
                conn,
                ctx,
                FactDelta(
                    mutation_key=key[:200],
                    subject_id=owner_entity,
                    predicate=predicate,
                    operation=FactOperation.ASSERT,
                    value=code,
                    effective=TimeWindow(start=ref.observed_at, uncertain=False),
                    observed_at=ref.observed_at,
                    evidence=(ref,),
                    authority=FactAuthority.OWNER,
                    expected_revision=0 if slot is None else int(slot["revision"]),
                ),
            )
