"""Bounded local next-step drafts, fenced by canonical evidence and owner epochs.

These records have no action, approval or obligation-completion authority. Epoch triggers
clear their buffered content in the same writer transaction as a correction or forget.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from pydantic import ValidationError

from pa.core.canonical import canonical_json, payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import new_id
from pa.core.models import (
    FactDelta,
    FactOperation,
    PreparationRequest,
    PreparedProposal,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import obligation_from_row
from pa.db.store import Store
from pa.memory.evidence import validate_evidence
from pa.memory.facts import FactService

_MAX_PAYLOAD_BYTES = 32768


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
            "SELECT * FROM obligations WHERE owner_id=? AND obligation_id=?",
            (ctx.owner_id, request.obligation_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "obligation is unavailable")
        if row["revision"] != request.expected_obligation_revision:
            raise PaError(ErrorCategory.STALE_REVISION, "obligation revision changed")
        if row["state"] in ("closed", "cancelled"):
            raise PaError(ErrorCategory.STALE_REVISION, "obligation is no longer open")
        try:
            obligation = obligation_from_row(row)
        except ValidationError as exc:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "obligation is unavailable") from exc
        for ref in (*request.evidence, *obligation.evidence):
            if ref.observed_at > now:
                raise PaError(ErrorCategory.INVALID_INPUT, "preparation evidence is in the future")
            validate_evidence(conn, ctx, ref)
        if len({pin.fact_id for pin in request.fact_pins}) != len(request.fact_pins):
            raise PaError(ErrorCategory.INVALID_INPUT, "preparation fact pins must be unique")
        declared = {ref.source_event_id for ref in request.evidence}
        for pin in request.fact_pins:
            fact = conn.execute(
                "SELECT * FROM fact_changes WHERE owner_id=? AND fact_id=?",
                (ctx.owner_id, pin.fact_id),
            ).fetchone()
            if fact is None or fact["erased"] or fact["payload_json"] is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "preparation fact is unavailable")
            if fact["revision"] != pin.revision:
                raise PaError(ErrorCategory.STALE_REVISION, "preparation fact revision changed")
            try:
                delta = FactDelta.model_validate_json(fact["payload_json"])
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
            support = {
                r[0]
                for r in conn.execute(
                    "SELECT source_event_id FROM fact_supports WHERE owner_id=? AND fact_id=?",
                    (ctx.owner_id, pin.fact_id),
                )
            }
            if (
                support != {ref.source_event_id for ref in delta.evidence}
                or not support <= declared
            ):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "preparation omits canonical fact support"
                )
            for ref in delta.evidence:
                validate_evidence(conn, ctx, ref)
            # No writes have occurred in this writer transaction. The bounded canonical
            # projection sees the same committed state while the writer excludes mutations.
            # Older assertions can remain current after partial or conflicting updates.
            current = self._facts.query(
                ctx, delta.subject_id, delta.predicate, valid_at=now, known_at=now
            )
            if not any(
                a.fact_id == pin.fact_id and a.revision == pin.revision for a in current.assertions
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "preparation fact is no longer current")
