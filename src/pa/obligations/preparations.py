"""Bounded local next-step drafts, fenced by canonical evidence and owner epochs.

These records have no action, approval or obligation-completion authority. Epoch triggers
clear their buffered content in the same writer transaction as a correction or forget.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from pa.core.canonical import canonical_json, payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, new_id
from pa.core.models import (
    EvidenceRef,
    FactDelta,
    FactOperation,
    FactQueryResult,
    PreparationRequest,
    PreparedProposal,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import validate_evidence
from pa.memory.facts import MAX_KNOWN_MUTATIONS, FactService

_MAX_PAYLOAD_BYTES = 32768
_MAX_CANONICAL_BYTES = 32768
_MAX_EVIDENCE_REFS = 64
_EVIDENCE = TypeAdapter(tuple[EvidenceRef, ...])


class PreparationService:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock
        self._facts = FactService(store, clock)

    def prepare(self, ctx: TrustedContext, request: PreparationRequest) -> PreparedProposal:
        try:
            request = PreparationRequest.model_validate(request.model_dump())
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid preparation request") from exc
        digest = payload_hash(request)
        now = ensure_utc(self._clock.now())
        with self._store.writer.transaction() as conn:
            previous = conn.execute(
                "SELECT * FROM preparations WHERE owner_id=? AND request_key=?",
                (ctx.owner_id, request.request_key),
            ).fetchone()
            if previous is not None:
                if previous["payload_hash"] != digest:
                    raise PaError(
                        ErrorCategory.INVALID_INPUT, "preparation key has different content"
                    )
                if previous["state"] != "ready" or previous["payload_json"] is None:
                    raise PaError(ErrorCategory.STALE_REVISION, "preparation was invalidated")
                proposal = self._proposal(previous, ctx)
                self._validate(conn, ctx, proposal.request, now)
                return proposal
            proposal = PreparedProposal(
                proposal_id=new_id("preparation"),
                owner_id=ctx.owner_id,
                request=request,
                created_at=now,
            )
            encoded = canonical_json(proposal)
            if len(encoded) > _MAX_PAYLOAD_BYTES:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation exceeds buffer limit")
            self._validate(conn, ctx, request, now)
            conn.execute(
                "INSERT INTO preparations (proposal_id,owner_id,request_key,obligation_id,"
                "obligation_revision,owner_epoch,payload_hash,payload_json,state,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,'ready',?)",
                (
                    proposal.proposal_id,
                    ctx.owner_id,
                    request.request_key,
                    request.obligation_id,
                    request.expected_obligation_revision,
                    request.owner_epoch,
                    digest,
                    encoded.decode(),
                    to_text(now),
                ),
            )
            return proposal

    def get(self, ctx: TrustedContext, proposal_id: str) -> PreparedProposal | None:
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM preparations WHERE owner_id=? AND proposal_id=?",
                (ctx.owner_id, proposal_id),
            ).fetchone()
            if row is None or row["state"] != "ready" or row["payload_json"] is None:
                return None
            try:
                proposal = self._proposal(row, ctx)
                self._validate(conn, ctx, proposal.request, ensure_utc(self._clock.now()))
            except PaError:
                conn.execute(
                    "UPDATE preparations SET state='invalidated',payload_json=NULL"
                    " WHERE owner_id=? AND proposal_id=?",
                    (ctx.owner_id, proposal_id),
                )
                return None
            return proposal

    @staticmethod
    def _proposal(row: sqlite3.Row, ctx: TrustedContext) -> PreparedProposal:
        try:
            proposal = PreparedProposal.model_validate_json(row["payload_json"])
        except ValidationError as exc:
            raise PaError(
                ErrorCategory.STALE_REVISION, "preparation payload is unavailable"
            ) from exc
        request = proposal.request
        if (
            proposal.owner_id != ctx.owner_id
            or proposal.proposal_id != row["proposal_id"]
            or request.request_key != row["request_key"]
            or request.owner_epoch != row["owner_epoch"]
            or request.obligation_id != row["obligation_id"]
            or request.expected_obligation_revision != row["obligation_revision"]
            or to_text(proposal.created_at) != row["created_at"]
            or payload_hash(request) != row["payload_hash"]
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "preparation pins changed")
        return proposal

    def validate_in(
        self, conn: sqlite3.Connection, ctx: TrustedContext, request: PreparationRequest
    ) -> None:
        """Revalidate a buffered request inside the caller's publication/replay fence."""
        if not conn.in_transaction:
            raise RuntimeError("preparation validation requires a writer transaction")
        self._validate(conn, ctx, request, ensure_utc(self._clock.now()))

    def _validate(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        request: PreparationRequest,
        now: datetime,
    ) -> None:
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()
        if epoch is None or epoch[0] != request.owner_epoch:
            raise PaError(ErrorCategory.STALE_REVISION, "preparation context changed")
        row = conn.execute(
            "SELECT revision,state,length(CAST(evidence_json AS BLOB)) AS evidence_bytes"
            " FROM obligations WHERE owner_id=? AND obligation_id=?",
            (ctx.owner_id, request.obligation_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "obligation is unavailable")
        if row["revision"] != request.expected_obligation_revision:
            raise PaError(ErrorCategory.STALE_REVISION, "obligation revision changed")
        if row["state"] in ("closed", "cancelled"):
            raise PaError(ErrorCategory.STALE_REVISION, "obligation is no longer open")
        if row["evidence_bytes"] > _MAX_CANONICAL_BYTES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "obligation evidence exceeds limit")
        # Only the checked evidence is needed; due/title/next_action are not hydrated here.
        evidence_json = conn.execute(
            "SELECT evidence_json FROM obligations WHERE owner_id=? AND obligation_id=?",
            (ctx.owner_id, request.obligation_id),
        ).fetchone()[0]
        try:
            obligation_evidence = _EVIDENCE.validate_json(evidence_json)
        except ValidationError as exc:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "obligation is unavailable") from exc
        refs = (*request.evidence, *obligation_evidence)
        work = len(refs)
        if work > _MAX_EVIDENCE_REFS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation evidence work exceeds limit")
        connection_ids = tuple(
            dict.fromkeys(self._source_connection(conn, ctx, ref) for ref in request.evidence)
        )
        if len(connection_ids) > 8:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation source scope exceeds limit")
        self._validate_refs(conn, ctx, refs, now, connection_ids)
        if len({pin.fact_id for pin in request.fact_pins}) != len(request.fact_pins):
            raise PaError(ErrorCategory.INVALID_INPUT, "preparation fact pins must be unique")
        declared = {ref.source_event_id for ref in request.evidence}
        current_slots: dict[tuple[EntityId, str], FactQueryResult] = {}
        for pin in request.fact_pins:
            fact = conn.execute(
                "SELECT revision,erased,subject_id,predicate,payload_hash,"
                "length(CAST(payload_json AS BLOB)) AS payload_bytes"
                " FROM fact_changes WHERE owner_id=? AND fact_id=?",
                (ctx.owner_id, pin.fact_id),
            ).fetchone()
            if fact is None or fact["erased"] or fact["payload_bytes"] is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "preparation fact is unavailable")
            if fact["revision"] != pin.revision:
                raise PaError(ErrorCategory.STALE_REVISION, "preparation fact revision changed")
            if fact["payload_bytes"] > _MAX_CANONICAL_BYTES:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation fact exceeds limit")
            payload = conn.execute(
                "SELECT payload_json FROM fact_changes WHERE owner_id=? AND fact_id=?",
                (ctx.owner_id, pin.fact_id),
            ).fetchone()[0]
            try:
                delta = FactDelta.model_validate_json(payload)
            except ValidationError as exc:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "preparation fact is unavailable"
                ) from exc
            if (
                payload_hash(delta) != fact["payload_hash"]
                or delta.subject_id != fact["subject_id"]
                or delta.predicate != fact["predicate"]
                or delta.operation is not FactOperation.ASSERT
            ):
                raise PaError(ErrorCategory.INVALID_INPUT, "preparation fact pins do not match")
            work += len(delta.evidence)
            if work > _MAX_EVIDENCE_REFS:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED, "preparation evidence work exceeds limit"
                )
            support_rows = conn.execute(
                "SELECT source_event_id FROM fact_supports WHERE owner_id=? AND fact_id=? LIMIT ?",
                (ctx.owner_id, pin.fact_id, _MAX_EVIDENCE_REFS + 1),
            ).fetchall()
            if len(support_rows) > _MAX_EVIDENCE_REFS:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED, "preparation fact support exceeds limit"
                )
            support = {r[0] for r in support_rows}
            if (
                support != {ref.source_event_id for ref in delta.evidence}
                or not support <= declared
            ):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "preparation omits canonical fact support"
                )
            self._validate_refs(conn, ctx, delta.evidence, now, connection_ids)
            # No writes have occurred. The writer excludes mutations while a bounded
            # canonical projection reads the same committed state. Older assertions can
            # remain current after partial or conflicting updates.
            slot = (delta.subject_id, delta.predicate)
            if slot not in current_slots:
                self._preflight_slot(conn, ctx, delta, now)
                current_slots[slot] = self._facts.query(
                    ctx,
                    delta.subject_id,
                    delta.predicate,
                    valid_at=now,
                    known_at=now,
                    connection_ids=connection_ids,
                )
            current = current_slots[slot]
            if not any(
                a.fact_id == pin.fact_id and a.revision == pin.revision for a in current.assertions
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "preparation fact is no longer current")

    @staticmethod
    def _source_connection(
        conn: sqlite3.Connection, ctx: TrustedContext, ref: EvidenceRef
    ) -> ConnectionId:
        metadata = conn.execute(
            "SELECT e.connection_id,length(b.body) AS chars,length(CAST(b.body AS BLOB)) AS bytes"
            " FROM source_events e LEFT JOIN source_bodies b"
            " ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " AND e.body_ref IS NOT 'dropped'"
            " WHERE e.owner_id=? AND e.event_id=?",
            (ctx.owner_id, ref.source_event_id),
        ).fetchone()
        if metadata is None or metadata["chars"] is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "preparation source is unavailable")
        if metadata["chars"] > 16384 or metadata["bytes"] > 65536:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation source exceeds limit")
        return ConnectionId(metadata["connection_id"])

    @classmethod
    def _validate_refs(
        cls,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        refs: tuple[EvidenceRef, ...],
        now: datetime,
        connection_ids: tuple[ConnectionId, ...],
    ) -> None:
        for ref in refs:
            if ref.observed_at > now:
                raise PaError(ErrorCategory.INVALID_INPUT, "preparation evidence is in the future")
            if cls._source_connection(conn, ctx, ref) not in connection_ids:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "preparation source is outside scope"
                )
            validate_evidence(conn, ctx, ref, connection_ids=connection_ids, observed_ok=True)

    @staticmethod
    def _preflight_slot(
        conn: sqlite3.Connection, ctx: TrustedContext, delta: FactDelta, now: datetime
    ) -> None:
        # Apply the scoped FactService caps before its payload read, including on checkouts
        # predating that service's own equivalent same-snapshot metadata guard.
        cutoff = to_text(now)
        metadata = conn.execute(
            "SELECT length(CAST(payload_json AS BLOB)) AS bytes FROM fact_changes"
            " WHERE owner_id=? AND subject_id=? AND predicate=? AND recorded_at<=?"
            " AND observed_at<=? ORDER BY revision LIMIT ?",
            (
                ctx.owner_id,
                delta.subject_id,
                delta.predicate,
                cutoff,
                cutoff,
                MAX_KNOWN_MUTATIONS + 1,
            ),
        ).fetchall()
        if len(metadata) > MAX_KNOWN_MUTATIONS or any(
            row["bytes"] is not None and row["bytes"] > _MAX_CANONICAL_BYTES for row in metadata
        ):
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "preparation fact slot exceeds limit")
