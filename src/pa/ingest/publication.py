"""Publish validated triage candidates and obligations together, after inference is durable."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable

from pydantic import ValidationError

from pa.core.canonical import payload_hash, stable_key
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, EventId
from pa.core.models import (
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    LinkIntent,
    LinkOutcome,
    LinkResult,
    ObligationLinkCommand,
    ObligationState,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text
from pa.db.store import Store
from pa.memory.evidence import validate_evidence
from pa.memory.facts import MAX_CONTEXT_FACT_BYTES, FactService
from pa.memory.flags import is_owner_authored, label_overlaps_strong
from pa.memory.identity import IdentityService
from pa.memory.travel_slots import SlotFact, slots_of
from pa.obligations.service import ObligationService

logger = logging.getLogger(__name__)


def seed_fixture_owner(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    connection_id: ConnectionId,
    handle: str,
) -> EntityId | None:
    """Trusted fixture configuration confirms one evidenced handle, never a model inference."""
    if ctx.mode is not RuntimeMode.FIXTURE or ctx.channel is not TrustedChannel.FIXTURE:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "identity bootstrap is fixture-only")
    identities = IdentityService(store, clock)
    existing = identities.resolve_handle(ctx, connection_id, handle)
    if existing is not None:
        return existing.entity_id
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT e.event_id,e.provider_id,e.revision,e.observed_at FROM source_events e"
            " JOIN connections c ON c.owner_id=e.owner_id AND c.connection_id=e.connection_id"
            " JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " WHERE e.owner_id=? AND e.connection_id=? AND e.author_handle=?"
            " AND e.retention='retained' AND e.body_ref IS NOT 'dropped' AND c.state='active'"
            " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)"
            " AND c.generation=e.connection_generation"
            " AND c.provider_principal=e.provider_principal"
            " AND length(b.body) BETWEEN 1 AND 16384 AND length(CAST(b.body AS BLOB))<=65536"
            " AND instr(b.body,char(0))=0 ORDER BY e.seq LIMIT 1",
            (ctx.owner_id, connection_id, handle),
        ).fetchone()
    if row is None:
        return None
    evidence = EvidenceRef(
        source_event_id=EventId(row["event_id"]),
        provider_id=row["provider_id"],
        revision=row["revision"],
        observed_at=from_text(row["observed_at"]),
        span_start=0,
        span_end=1,
    )
    subject = identities.create_entity(ctx, "Synthetic fixture owner")
    identities.confirm_alias(ctx, subject.entity_id, connection_id, handle, evidence)
    return subject.entity_id


class FactPublishingLinker:
    """Code-owned fact mapping; no extra inference, source-selected identity or effect."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        owner_handle: str,
        slot_subject: Callable[[TrustedContext], EntityId | None] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._owner_handle = owner_handle
        # Where a trip's destination goes when the owner has not written in this source yet (an
        # invitation they have only been sent), so there is no confirmed alias: the owner's own
        # entity. A slot says where the trip is, not who the sender is, so it needs no alias.
        self._slot_subject = slot_subject
        self._facts = FactService(store, clock)
        self._obligations = ObligationService(store)
        # Candidate facts not published because their label overlaps flagged text (D4.14b).
        self.skipped_flagged = 0

    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand) -> LinkResult:
        # Frozen records can be copied without validation: check the core record again, and keep
        # the verified travel slots (a subclass the core record would refuse) beside it.
        slots = slots_of(command)
        try:
            command = ObligationLinkCommand.model_validate(
                command.model_dump(exclude={"slots"} if slots else None)
            )
            slots = tuple(SlotFact.model_validate(slot.model_dump()) for slot in slots)
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid publication command") from exc
        if ctx.owner_id != command.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "publication belongs to another owner")
        if len(command.evidence) > 32:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "publication evidence exceeds its limit")
        with self._store.writer.transaction() as conn:
            for ref in command.evidence:
                validate_evidence(conn, ctx, ref, connection_ids=(command.connection_id,))
            result = self._obligations.create_or_link_in(conn, ctx, command)
            # After the link, so the obligation (and the windows that already mention it) is
            # known: the same label for the same obligation is not published twice (DR1d).
            if (
                command.intent is LinkIntent.UPSERT
                and command.due.label is not None
                and (subject := self._subject(conn, ctx, command.connection_id)) is not None
            ):
                self._publish_candidate(conn, ctx, command, subject, result)
            # A trip's destination is set by whoever creates the trip or by the owner's own
            # commitment (an ACTIVE command: triage only makes one from the owner's words). A
            # proposed command that merely links to an existing trip, a third party's line, is
            # never allowed to move it.
            if (
                slots
                and command.intent is LinkIntent.UPSERT
                and (
                    result.outcome is LinkOutcome.CREATED or command.state is ObligationState.ACTIVE
                )
            ):
                subject = self._subject(conn, ctx, command.connection_id)
                if subject is None and self._slot_subject is not None:
                    subject = self._slot_subject(ctx)
                if subject is not None:
                    for slot in slots:
                        if slot.evidence not in command.evidence:
                            raise PaError(
                                ErrorCategory.INVALID_INPUT, "a travel slot cites no command span"
                            )
                        self._publish_slot(conn, ctx, command, subject, slot)
            return result

    def _subject(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        connection_id: ConnectionId,
    ) -> EntityId | None:
        row = conn.execute(
            "SELECT entity_id,evidence_json FROM identity_aliases"
            " WHERE owner_id=? AND connection_id=? AND handle=?",
            (ctx.owner_id, connection_id, self._owner_handle),
        ).fetchone()
        if row is None:
            return None
        for item in json.loads(row["evidence_json"]):
            event, _ = validate_evidence(
                conn, ctx, EvidenceRef.model_validate(item), connection_ids=(connection_id,)
            )
            if event.author_handle != self._owner_handle:
                raise PaError(ErrorCategory.STALE_REVISION, "confirmed handle evidence changed")
        return EntityId(row["entity_id"])

    def _publish_candidate(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        command: ObligationLinkCommand,
        subject: EntityId,
        result: LinkResult,
    ) -> None:
        label = command.due.label
        refs: list[EvidenceRef] = []
        flagged = False
        for ref in command.evidence:
            row = conn.execute(
                "SELECT b.body, e.provider_id FROM source_events e JOIN source_bodies b"
                " ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
                " WHERE e.owner_id=? AND e.event_id=? AND e.body_ref IS NOT 'dropped'",
                (ctx.owner_id, ref.source_event_id),
            ).fetchone()
            if row is not None and ref.quote(row[0]) == label:
                refs.append(ref)
                # Only a strong match that touches the label's own span stops the fact; the
                # owner's own words are never flagged.
                flagged = not is_owner_authored(row[1]) and label_overlaps_strong(
                    row[0], ref.span_start, ref.span_end
                )
                break
        if not refs:
            raise PaError(ErrorCategory.INVALID_INPUT, "candidate label lacks an exact source span")
        if flagged:
            # The text that supports the label looks like an instruction (D4.14b): no fact is
            # published from it. The obligation itself is still created for the owner to see.
            # Content-free marker: a count and a log line, never the text.
            self.skipped_flagged += 1
            logger.info(
                "candidate fact skipped: its label overlaps text that looks like instructions"
            )
            return
        predicate = f"obligation.{command.kind.value}.when"
        if (
            result.obligation_id is not None
            and label is not None
            and self._label_already_live(
                conn, ctx, command.window_id, result.obligation_id, subject, predicate, label
            )
        ):
            return
        self._publish_fact(
            conn,
            ctx,
            command,
            subject,
            predicate,
            TimeWindow(label=label, uncertain=True),
            TimeWindow(uncertain=True),
            refs,
        )

    @staticmethod
    def _candidate_key(window_id: str, subject: EntityId, predicate: str) -> str:
        return "triage-" + stable_key(window_id, subject, predicate).removeprefix("sha256:")

    def _label_already_live(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        window_id: str,
        obligation_id: str,
        subject: EntityId,
        predicate: str,
        label: str,
    ) -> bool:
        """Whether an earlier window of this obligation already published this exact label.

        Only a live row counts (an erased one never does), and only identical label text: a new
        phrasing of the same day writes a new row. No clock is read. A window that already has
        its own row is never skipped here, so a replay still reaches the changed-content check.
        A row too large to read or that is not valid JSON is not a match."""
        own = self._candidate_key(window_id, subject, predicate)
        if conn.execute(
            "SELECT 1 FROM fact_changes WHERE owner_id=? AND mutation_key=?", (ctx.owner_id, own)
        ).fetchone():
            return False
        keys = [
            self._candidate_key(row[0], subject, predicate)
            for row in conn.execute(
                "SELECT window_id FROM obligation_links WHERE owner_id=? AND obligation_id=?",
                (ctx.owner_id, obligation_id),
            )
        ]
        for start in range(0, len(keys), 400):
            chunk = keys[start : start + 400]
            marks = ",".join("?" * len(chunk))
            query = (
                "SELECT 1 FROM fact_changes WHERE owner_id=? AND erased=0"  # noqa: S608
                f" AND mutation_key IN ({marks})"
                " AND CASE WHEN length(CAST(payload_json AS BLOB))<=? AND json_valid(payload_json)"
                " THEN json_extract(payload_json, '$.value.label') END = ? LIMIT 1"
            )
            found = conn.execute(
                query, (ctx.owner_id, *chunk, MAX_CONTEXT_FACT_BYTES, label)
            ).fetchone()
            if found is not None:
                return True
        return False

    def _publish_slot(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        command: ObligationLinkCommand,
        subject: EntityId,
        slot: SlotFact,
    ) -> None:
        """The destination or origin as a candidate fact about the owner. It cites the quote's
        own span, and like the date label it is not published from text that looks like
        instructions (D4.14b); the obligation itself still stands."""
        ref = slot.evidence
        row = conn.execute(
            "SELECT b.body, e.provider_id FROM source_events e JOIN source_bodies b"
            " ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " WHERE e.owner_id=? AND e.event_id=? AND e.body_ref IS NOT 'dropped'",
            (ctx.owner_id, ref.source_event_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "travel slot lacks an exact source span")
        if not is_owner_authored(row[1]) and label_overlaps_strong(
            row[0], ref.span_start, ref.span_end
        ):
            self.skipped_flagged += 1
            logger.info("travel slot skipped: its quote overlaps text that looks like instructions")
            return
        self._publish_fact(
            conn,
            ctx,
            command,
            subject,
            slot.predicate,
            slot.code,
            # In force from when it was said: a definite window makes the fact supported, so the
            # specialist does not list a known place among the open questions.
            TimeWindow(start=ref.observed_at, uncertain=False),
            [ref],
        )

    def _publish_fact(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        command: ObligationLinkCommand,
        subject: EntityId,
        predicate: str,
        value: TimeWindow | str,
        effective: TimeWindow,
        refs: list[EvidenceRef],
    ) -> None:
        key = self._candidate_key(command.window_id, subject, predicate)
        prior = conn.execute(
            "SELECT erased,length(CAST(payload_json AS BLOB)) AS bytes,"
            " CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END AS payload_json"
            " FROM fact_changes WHERE owner_id=? AND mutation_key=?",
            (MAX_CONTEXT_FACT_BYTES, ctx.owner_id, key),
        ).fetchone()
        previous: FactDelta | None = None
        if prior is not None:
            if prior["erased"]:
                raise PaError(ErrorCategory.STALE_REVISION, "candidate memory was erased")
            if prior["payload_json"] is None:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "candidate memory exceeds byte limit")
            previous = FactDelta.model_validate_json(prior["payload_json"])
            expected_revision = previous.expected_revision
        else:
            slot = conn.execute(
                "SELECT revision FROM fact_slots WHERE owner_id=? AND subject_id=? AND predicate=?",
                (ctx.owner_id, subject, predicate),
            ).fetchone()
            expected_revision = 0 if slot is None else slot[0]
        delta = FactDelta(
            mutation_key=key,
            subject_id=subject,
            predicate=predicate,
            operation=FactOperation.ASSERT,
            value=value,
            effective=effective,
            observed_at=max(r.observed_at for r in refs),
            evidence=tuple(dict.fromkeys(refs)),
            authority=FactAuthority.CANDIDATE,
            expected_revision=expected_revision,
        )
        if previous is not None and payload_hash(previous) != payload_hash(delta):
            raise PaError(ErrorCategory.INVALID_INPUT, "triage candidate replay changed content")
        self._facts.apply_in(conn, ctx, delta)
