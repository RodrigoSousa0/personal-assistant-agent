"""The owner's travel preferences, written by one typed service with owner authority (D6.8).

Three predicates exist in the closed registry (plan 24.10): `preference.travel.departure_airport`,
`.max_price` and `.max_stops`. Nothing wrote them until this module. It is a service, not a tool
the model reaches by itself: `john onboard` calls it, and the chat agent's memory tool will call
the same methods later, with the same checks.

- Validation is code's. The departure airport must be one the research can start from (the owner
  is told at once, not when a search quietly returns nothing); a price is integer minor units and
  a supported currency; stops are 0 to 3.
- The support of a value is the owner's own command text (`owner_command:` events, the path
  `/correct` uses), stored once with a cancelled triage job so no model ever reads it as a
  message. The fact has owner authority, so only an owner channel writes one.
- A later value supersedes the earlier one in the same transaction as its support.

`read_preferences` answers from storage whichever connection the support sits on: the specialist
and the research read the owner's stated preferences even though the trigger is a WhatsApp chat
and the preference was typed in the control chat. Only a value that is still owner authority with
retained, unchanged support counts.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from pa.core.canonical import content_hash, stable_key
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, EventId, FactId, JobId, new_id
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    AnchorProvenance,
    EntityKind,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactReceipt,
    Job,
    JobKind,
    JobState,
    Money,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel, validate_evidence
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService
from pa.memory.places import airport_for, supported_departure, supported_departure_codes

__all__ = [
    "DEPARTURE_PREDICATE",
    "MAX_PRICE_PREDICATE",
    "MAX_STOPS_PREDICATE",
    "PREFERENCE_PREDICATES",
    "TravelPreferences",
    "TravelPrefs",
    "read_preferences",
]

DEPARTURE_PREDICATE = "preference.travel.departure_airport"
MAX_PRICE_PREDICATE = "preference.travel.max_price"
MAX_STOPS_PREDICATE = "preference.travel.max_stops"
PREFERENCE_PREDICATES = (DEPARTURE_PREDICATE, MAX_PRICE_PREDICATE, MAX_STOPS_PREDICATE)
SUBJECT_NAME = "Travel preferences"
CURRENCIES = ("EUR", "USD", "GBP")  # what a flight search can be made in
MAX_PRICE_MINOR = 10_000_000  # 100,000.00: far above any ticket, below any overflow


@dataclass(frozen=True, slots=True)
class TravelPrefs:
    departure_airport: str | None = None
    max_price: Money | None = None
    max_stops: int | None = None


def _subject(conn: sqlite3.Connection, ctx: TrustedContext) -> EntityId | None:
    row = conn.execute(
        "SELECT entity_id FROM entities WHERE owner_id = ? AND kind = ? AND display_name = ?"
        " ORDER BY created_at, entity_id LIMIT 1",
        (ctx.owner_id, EntityKind.CONTEXT.value, SUBJECT_NAME),
    ).fetchone()
    return None if row is None else EntityId(row["entity_id"])


def _heads(
    conn: sqlite3.Connection, ctx: TrustedContext, subject: EntityId, predicate: str
) -> tuple[sqlite3.Row, ...]:
    """The assertions of the slot that no later fact supersedes, newest first."""
    return tuple(
        conn.execute(
            "SELECT c.fact_id, c.revision, c.payload_json FROM fact_changes c"
            " WHERE c.owner_id = ? AND c.subject_id = ? AND c.predicate = ?"
            " AND c.operation = ? AND NOT EXISTS (SELECT 1 FROM fact_supersessions s"
            " WHERE s.owner_id = c.owner_id AND s.target_fact_id = c.fact_id)"
            " ORDER BY c.revision DESC LIMIT 16",
            (ctx.owner_id, subject, predicate, FactOperation.ASSERT.value),
        ).fetchall()
    )


def read_preferences(store: Store, ctx: TrustedContext) -> TravelPrefs:
    """The owner's current travel preferences, or empty ones. Blocking."""
    found: dict[str, object] = {}
    with store.db.reader() as conn:
        subject = _subject(conn, ctx)
        if subject is None:
            return TravelPrefs()
        for predicate in PREFERENCE_PREDICATES:
            for row in _heads(conn, ctx, subject, predicate):
                value = _supported_value(conn, ctx, row["payload_json"])
                if value is not None:
                    found[predicate] = value
                    break
    departure = found.get(DEPARTURE_PREDICATE)
    price = found.get(MAX_PRICE_PREDICATE)
    stops = found.get(MAX_STOPS_PREDICATE)
    return TravelPrefs(
        departure_airport=departure if isinstance(departure, str) else None,
        max_price=price if isinstance(price, Money) else None,
        max_stops=int(stops) if isinstance(stops, str) and stops in {"0", "1", "2", "3"} else None,
    )


def _supported_value(
    conn: sqlite3.Connection, ctx: TrustedContext, payload: str | None
) -> str | Money | None:
    if payload is None:  # erased
        return None
    try:
        delta = FactDelta.model_validate_json(payload)
    except ValidationError:
        return None
    if delta.authority is not FactAuthority.OWNER or not isinstance(delta.value, str | Money):
        return None
    try:
        for ref in delta.evidence:
            validate_evidence(conn, ctx, ref, publishing=False)
    except PaError:
        return None
    return delta.value


class TravelPreferences:
    """Writes the three preferences. `control_connection_id` and `control_chat_id` are the owner's
    paired control chat (trusted wiring): the owner's command text is stored on it as support."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        control_connection_id: ConnectionId,
        control_chat_id: str,
    ) -> None:
        self._store = store
        self._clock = clock
        self._connection = control_connection_id
        self._chat = control_chat_id
        self._facts = FactService(store, clock)

    def subject_id(self, ctx: TrustedContext) -> EntityId | None:
        return self.subject_of(self._store, ctx)

    @staticmethod
    def subject_of(store: Store, ctx: TrustedContext) -> EntityId | None:
        """The travel-preferences entity, once the owner has set anything; None before."""
        with store.db.reader() as conn:
            return _subject(conn, ctx)

    # --- the three writers --------------------------------------------------------------

    def set_departure_airport(self, ctx: TrustedContext, place: str) -> FactReceipt:
        """The airport trips start from: a code or a place name of the closed table, and one the
        research can search from (`BRU`, `LIS`)."""
        code = airport_for(place)
        if code is None or not supported_departure(code):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "the departure airport must be one of: " + ", ".join(supported_departure_codes()),
            )
        return self._write(ctx, DEPARTURE_PREDICATE, code, code)

    def set_max_price(self, ctx: TrustedContext, amount_minor: int, currency: str) -> FactReceipt:
        if (
            isinstance(amount_minor, bool)
            or not isinstance(amount_minor, int)
            or not 0 < amount_minor <= MAX_PRICE_MINOR
            or currency not in CURRENCIES
        ):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "a price limit is a positive whole number of minor units in "
                + ", ".join(CURRENCIES),
            )
        return self._write(
            ctx,
            MAX_PRICE_PREDICATE,
            Money(amount_minor=amount_minor, currency=currency),
            f"{amount_minor} {currency}",
        )

    def set_max_stops(self, ctx: TrustedContext, stops: int) -> FactReceipt:
        if isinstance(stops, bool) or not isinstance(stops, int) or not 0 <= stops <= 3:
            raise PaError(ErrorCategory.INVALID_INPUT, "the most stops is 0 to 3")
        return self._write(ctx, MAX_STOPS_PREDICATE, str(stops), str(stops))

    # --- one fact -----------------------------------------------------------------------

    def _write(
        self, ctx: TrustedContext, predicate: str, value: str | Money, shown: str
    ) -> FactReceipt:
        require_owner_channel(ctx)
        subject = self.subject_id(ctx)
        if subject is None:
            subject = (
                IdentityService(self._store, self._clock)
                .create_entity(ctx, SUBJECT_NAME, kind=EntityKind.CONTEXT)
                .entity_id
            )
        now = ensure_utc(self._clock.now())
        text = f"{predicate}={shown}"
        with self._store.writer.transaction() as conn:
            heads = _heads(conn, ctx, subject, predicate)
            revision = conn.execute(
                "SELECT revision FROM fact_slots WHERE owner_id = ? AND subject_id = ?"
                " AND predicate = ?",
                (ctx.owner_id, subject, predicate),
            ).fetchone()
            current = 0 if revision is None else int(revision["revision"])
            # The slot's revision is part of the identity, so writing an old value again later is
            # a new statement that supersedes the one in force, never a clash with the first.
            digest = hashlib.sha256(
                stable_key("owner_pref", ctx.owner_id, predicate, text, current).encode()
            ).hexdigest()[:32]
            event = self._event(ctx, digest, text, now)
            self._store.events.record_owner_command_event(conn, ctx, event, text)
            JobRepository.insert_job(
                conn,
                Job(
                    job_id=JobId(new_id("job")),
                    owner_id=ctx.owner_id,
                    kind=JobKind.TRIAGE_SOURCE_EVENT,
                    dedupe_key=stable_key(
                        JobKind.TRIAGE_SOURCE_EVENT,
                        ctx.owner_id,
                        event.connection_id,
                        event.provider_id,
                        event.revision,
                    ),
                    source_event_id=event.event_id,
                    connection_id=event.connection_id,
                    connection_generation=event.connection_generation,
                    run_at=now,
                    state=JobState.CANCELLED,
                    created_at=now,
                ),
            )
            ref = EvidenceRef(
                source_event_id=event.event_id,
                revision=event.revision,
                provider_id=event.provider_id,
                span_start=0,
                span_end=len(text),
                observed_at=event.observed_at,
            )
            return self._facts.apply_in(
                conn,
                ctx,
                FactDelta(
                    mutation_key=f"owner_pref:{digest}",
                    subject_id=subject,
                    predicate=predicate,
                    operation=FactOperation.ASSERT,
                    value=value,
                    effective=TimeWindow(start=now, uncertain=False),
                    observed_at=event.observed_at,
                    evidence=(ref,),
                    authority=FactAuthority.OWNER,
                    supersedes=tuple(FactId(h["fact_id"]) for h in heads),
                    expected_revision=current,
                ),
            )

    def _event(self, ctx: TrustedContext, digest: str, text: str, moment: datetime) -> SourceEvent:
        connection = self._store.connections.get_connection(ctx, self._connection)
        if connection is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the control connection is unavailable")
        return SourceEvent(
            event_id=EventId(f"evt_ownerpref_{digest}"),
            owner_id=ctx.owner_id,
            connection_id=connection.connection_id,
            connection_generation=connection.generation,
            provider_id=f"{OWNER_COMMAND_PROVIDER_PREFIX}pref:{digest}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal=connection.provider_principal,
            resource_id=self._chat,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.TRANSPORT_RECEIVED,
                at=moment,
                zone=OWNER_TIMEZONE,
            ),
            observed_at=moment,
            content_hash=content_hash(text),
        )
