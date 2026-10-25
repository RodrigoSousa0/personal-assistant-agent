"""Append-only, source-backed valid/known-time facts with bounded snapshot queries."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from pydantic import ValidationError

from pa.core.canonical import canonical_json, payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, FactId, new_id
from pa.core.models import (
    EntityReference,
    FactAssertion,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQueryResult,
    FactQueryStatus,
    FactReceipt,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory import predicates
from pa.memory.evidence import entity_in, require_owner_channel, validate_evidence
from pa.memory.temporal import match_window, uncertain_window

MAX_KNOWN_MUTATIONS = 256
MAX_CONTEXT_FACT_BYTES = 32768


class FactService:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def apply(self, ctx: TrustedContext, delta: FactDelta) -> FactReceipt:
        with self._store.writer.transaction() as conn:
            return self.apply_in(conn, ctx, delta)

    def apply_in(
        self, conn: sqlite3.Connection, ctx: TrustedContext, delta: FactDelta
    ) -> FactReceipt:
        """Join the caller's short writer transaction; keep feedback and facts atomic."""
        if not conn.in_transaction:
            raise RuntimeError("fact publication needs an existing writer transaction")
        if delta.authority is FactAuthority.OWNER:
            require_owner_channel(ctx)
        digest = payload_hash(delta)
        now = ensure_utc(self._clock.now())
        stamp = to_text(now)
        previous = conn.execute(
            "SELECT fact_id, revision, payload_hash FROM fact_changes"
            " WHERE owner_id=? AND mutation_key=?",
            (ctx.owner_id, delta.mutation_key),
        ).fetchone()
        if previous is not None:
            if previous["payload_hash"] != digest:
                raise PaError(ErrorCategory.INVALID_INPUT, "mutation key has different content")
            return FactReceipt(fact_id=FactId(previous["fact_id"]), revision=previous["revision"])
        if delta.observed_at != max(ref.observed_at for ref in delta.evidence):
            raise PaError(ErrorCategory.INVALID_INPUT, "fact observation does not match support")
        if delta.observed_at > now:
            raise PaError(ErrorCategory.INVALID_INPUT, "fact observation is in the future")
        subject = entity_in(conn, ctx, delta.subject_id)
        if subject is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "subject is unavailable")
        target = None
        if isinstance(delta.value, EntityReference):
            target = entity_in(conn, ctx, delta.value.entity_id)
            if target is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "relation identity is unavailable")
        spec = predicates.DEFAULT_REGISTRY.require(delta.predicate)
        spec.validate(subject.kind, delta.value, delta.authority, target.kind if target else None)
        for ref in delta.evidence:
            validate_evidence(conn, ctx, ref)
        slot = conn.execute(
            "SELECT revision, updated_at FROM fact_slots"
            " WHERE owner_id=? AND subject_id=? AND predicate=?",
            (ctx.owner_id, delta.subject_id, delta.predicate),
        ).fetchone()
        revision = 0 if slot is None else slot["revision"]
        if delta.expected_revision != revision:
            raise PaError(ErrorCategory.STALE_REVISION, "fact slot revision changed")
        if slot is not None and slot["updated_at"] > stamp:
            raise PaError(ErrorCategory.STALE_REVISION, "fact record clock moved backwards")
        for target in delta.supersedes:
            self._require_target(conn, ctx, delta, target, revision, stamp, spec)
        conn.execute(
            "INSERT INTO fact_slots (owner_id, subject_id, predicate, revision, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (owner_id, subject_id, predicate) DO UPDATE"
            " SET revision=excluded.revision, updated_at=excluded.updated_at",
            (ctx.owner_id, delta.subject_id, delta.predicate, revision + 1, stamp),
        )
        fact_id = FactId(new_id("fact"))
        conn.execute(
            "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
            " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json,"
            " contract_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fact_id,
                ctx.owner_id,
                delta.subject_id,
                delta.predicate,
                revision + 1,
                delta.mutation_key,
                digest,
                delta.operation.value,
                to_text(delta.observed_at),
                stamp,
                canonical_json(delta).decode("utf-8"),
                predicates.CONTRACT_VERSION,
            ),
        )
        conn.executemany(
            "INSERT INTO fact_supports (owner_id, fact_id, source_event_id) VALUES (?, ?, ?)",
            (
                (ctx.owner_id, fact_id, event)
                for event in dict.fromkeys(ref.source_event_id for ref in delta.evidence)
            ),
        )
        conn.executemany(
            "INSERT INTO fact_supersessions (owner_id, fact_id, target_fact_id) VALUES (?, ?, ?)",
            ((ctx.owner_id, fact_id, target) for target in delta.supersedes),
        )
        return FactReceipt(fact_id=fact_id, revision=revision + 1)

    @staticmethod
    def _require_target(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        delta: FactDelta,
        target: FactId,
        revision: int,
        stamp: str,
        spec: predicates.PredicateSpec,
    ) -> None:
        row = conn.execute(
            "SELECT subject_id, predicate, revision, operation, recorded_at, payload_json"
            " FROM fact_changes"
            " WHERE owner_id=? AND fact_id=?",
            (ctx.owner_id, target),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "target assertion is unavailable")
        if (
            row["subject_id"] != delta.subject_id
            or row["predicate"] != delta.predicate
            or row["operation"] != FactOperation.ASSERT.value
            or row["revision"] > revision
            or row["recorded_at"] > stamp
        ):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "target is not a prior assertion in this slot"
            )
        if (
            spec.cardinality is predicates.Cardinality.SET
            and delta.operation is FactOperation.ASSERT
        ):
            if row["payload_json"] is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "target member is unavailable")
            try:
                previous = FactDelta.model_validate_json(row["payload_json"])
            except ValidationError as exc:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "target member is unavailable"
                ) from exc
            if canonical_json(previous.value) != canonical_json(delta.value):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "set assertion cannot supersede another member"
                )

    def can_traverse(self, ctx: TrustedContext, assertion: FactAssertion) -> bool:
        """Only a known current contract may turn a value into a discovery edge."""
        spec = predicates.DEFAULT_REGISTRY.get(assertion.predicate)
        if (
            spec is None
            or not spec.traversable
            or assertion.owner_id != ctx.owner_id
            or assertion.authority is FactAuthority.CANDIDATE
        ):
            return False
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT contract_version FROM fact_changes WHERE owner_id=? AND fact_id=?"
                " AND subject_id=? AND predicate=? AND operation='assert'"
                " AND erased=0 AND payload_json IS NOT NULL",
                (ctx.owner_id, assertion.fact_id, assertion.subject_id, assertion.predicate),
            ).fetchone()
        return row is not None and row[0] == predicates.CONTRACT_VERSION

    def query(
        self,
        ctx: TrustedContext,
        subject_id: EntityId,
        predicate: str,
        *,
        valid_at: datetime,
        known_at: datetime,
        connection_ids: tuple[ConnectionId, ...] | None = None,
    ) -> FactQueryResult:
        """Optionally project only bounded, current support from selected context sources.

        Unscoped D4.2 historical queries retain their original uncertainty semantics.
        Scoped omissions remain visible and cannot uncover superseded values.
        """
        if connection_ids is not None and (
            not 1 <= len(connection_ids) <= 8 or len(set(connection_ids)) != len(connection_ids)
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "fact context requires 1-8 unique sources")
        try:
            valid_at, known_at = ensure_utc(valid_at), ensure_utc(known_at)
        except ValueError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "fact query requires aware cutoffs") from exc
        cutoff = to_text(known_at)
        with self._store.db.reader() as conn:
            # A single snapshot keeps payloads, support and tombstones coherent while a
            # concurrent writer erases content. Later output admission must fence again.
            conn.execute("BEGIN")
            if connection_ids is not None:
                sizes = conn.execute(
                    "SELECT length(CAST(payload_json AS BLOB)) FROM fact_changes"
                    " WHERE owner_id=? AND subject_id=? AND predicate=?"
                    " AND recorded_at<=? AND observed_at<=? ORDER BY revision LIMIT ?",
                    (ctx.owner_id, subject_id, predicate, cutoff, cutoff, MAX_KNOWN_MUTATIONS + 1),
                ).fetchall()
                if len(sizes) > MAX_KNOWN_MUTATIONS or any(
                    (row[0] or 0) > MAX_CONTEXT_FACT_BYTES for row in sizes
                ):
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED,
                        "fact context exceeds bounded payload or mutation limits",
                    )
            rows = conn.execute(
                "SELECT * FROM fact_changes WHERE owner_id=? AND subject_id=? AND predicate=?"
                " AND recorded_at<=? AND observed_at<=? ORDER BY revision LIMIT ?",
                (ctx.owner_id, subject_id, predicate, cutoff, cutoff, MAX_KNOWN_MUTATIONS + 1),
            ).fetchall()
            if len(rows) > MAX_KNOWN_MUTATIONS:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED, "fact slot query exceeds mutation limit"
                )
            return self._project(conn, ctx, rows, valid_at, connection_ids)

    @staticmethod
    def _project(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        rows: list[sqlite3.Row],
        valid_at: datetime,
        connection_ids: tuple[ConnectionId, ...] | None = None,
    ) -> FactQueryResult:
        assertions: list[FactAssertion] = []
        definite: dict[FactId, bytes] = {}
        suppressed: set[FactId] = set()
        uncertain_changes: set[FactId] = set()
        revision = 0
        truncated = False
        slot_spec = predicates.DEFAULT_REGISTRY.get(rows[0]["predicate"]) if rows else None
        for row in rows:
            revision = max(revision, row["revision"])
            fact_id = FactId(row["fact_id"])
            targets = tuple(
                FactId(edge[0])
                for edge in conn.execute(
                    "SELECT target_fact_id FROM fact_supersessions WHERE owner_id=? AND fact_id=?",
                    (ctx.owner_id, fact_id),
                )
            )
            if row["erased"] or row["payload_json"] is None:
                # Effective bounds were private content too. Once this change is known,
                # suppress all of its targets at every valid time to prevent resurrection.
                suppressed.update(targets)
                uncertain_changes.add(fact_id)
                continue
            if slot_spec is None or row["contract_version"] not in {
                predicates.LEGACY_VERSION,
                predicates.CONTRACT_VERSION,
            }:
                suppressed.update(targets)
                uncertain_changes.add(fact_id)
                continue
            delta = FactDelta.model_validate_json(row["payload_json"])
            fresh = True
            try:
                for ref in delta.evidence:
                    _, source_fresh = validate_evidence(
                        conn, ctx, ref, publishing=False, connection_ids=connection_ids
                    )
                    fresh = fresh and source_fresh
            except PaError:
                truncated = truncated or connection_ids is not None
                suppressed.update(targets)
                uncertain_changes.add(fact_id)
                continue
            membership = match_window(delta.effective, valid_at)
            if membership is False:
                continue
            # Legacy names describe scalar history, never newly introduced set semantics.
            contract_supported = (
                row["contract_version"] != predicates.LEGACY_VERSION
                or slot_spec.cardinality is predicates.Cardinality.SCALAR
            )
            if contract_supported:
                subject = entity_in(conn, ctx, delta.subject_id)
                target = (
                    entity_in(conn, ctx, delta.value.entity_id)
                    if isinstance(delta.value, EntityReference)
                    else None
                )
                try:
                    if subject is None:
                        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "subject is unavailable")
                    slot_spec.validate(
                        subject.kind, delta.value, delta.authority, target.kind if target else None
                    )
                except PaError:
                    contract_supported = False
            if not contract_supported:
                uncertain_changes.add(fact_id)
            if membership is True:
                suppressed.update(targets)
            if membership is None or not fresh:
                uncertain_changes.add(fact_id)
            if delta.operation is FactOperation.RETRACT or delta.value is None:
                continue
            value_uncertain = isinstance(delta.value, TimeWindow) and uncertain_window(delta.value)
            supported = (
                delta.authority is not FactAuthority.CANDIDATE
                and membership is True
                and fresh
                and not value_uncertain
                and contract_supported
            )
            if not supported:
                uncertain_changes.add(fact_id)
            assertions.append(
                FactAssertion(
                    fact_id=fact_id,
                    owner_id=ctx.owner_id,
                    subject_id=delta.subject_id,
                    predicate=delta.predicate,
                    value=delta.value,
                    effective=delta.effective,
                    authority=delta.authority,
                    evidence=delta.evidence,
                    observed_at=delta.observed_at,
                    recorded_at=from_text(row["recorded_at"]),
                    revision=row["revision"],
                )
            )
            if supported:
                definite[fact_id] = canonical_json(delta.value)
        selected = tuple(item for item in assertions if item.fact_id not in suppressed)
        distinct_values = {value for key, value in definite.items() if key not in suppressed}
        if len(distinct_values) > 1 and (
            slot_spec is None or slot_spec.cardinality is predicates.Cardinality.SCALAR
        ):
            status = FactQueryStatus.CONFLICT
        elif uncertain_changes - suppressed:
            status = FactQueryStatus.UNCERTAIN
        elif selected:
            status = FactQueryStatus.SUPPORTED
        else:
            status = FactQueryStatus.MISSING
        return FactQueryResult(
            status=status, assertions=selected, revision=revision, truncated=truncated
        )
