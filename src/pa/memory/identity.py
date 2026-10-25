"""Owner-confirmed entities and exact connection-scoped provider handles."""

from __future__ import annotations

import json

from pydantic import ValidationError

from pa.core.canonical import canonical_json
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, new_id
from pa.core.models import Entity, EntityKind, EvidenceRef, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import entity_in, require_owner_channel, validate_evidence


class IdentityService:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def create_entity(
        self, ctx: TrustedContext, display_name: str, *, kind: EntityKind = EntityKind.GENERIC
    ) -> Entity:
        require_owner_channel(ctx)
        try:
            entity = Entity(
                entity_id=EntityId(new_id("entity")),
                owner_id=ctx.owner_id,
                display_name=display_name,
                created_at=ensure_utc(self._clock.now()),
                kind=kind,
            )
        except (ValidationError, ValueError) as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid entity fields") from exc
        if not display_name.strip():
            raise PaError(ErrorCategory.INVALID_INPUT, "display name is empty")
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, to_text(entity.created_at)),
            )
            conn.execute(
                "INSERT INTO entities (owner_id, entity_id, display_name, created_at, kind)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    entity.entity_id,
                    entity.display_name,
                    to_text(entity.created_at),
                    entity.kind.value,
                ),
            )
        return entity

    def get_entity(self, ctx: TrustedContext, entity_id: EntityId) -> Entity | None:
        with self._store.db.reader() as conn:
            return entity_in(conn, ctx, entity_id)

    def confirm_alias(
        self,
        ctx: TrustedContext,
        entity_id: EntityId,
        connection_id: ConnectionId,
        handle: str,
        evidence: EvidenceRef,
    ) -> Entity:
        require_owner_channel(ctx)
        if not 1 <= len(handle) <= 200:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid provider handle length")
        now = ensure_utc(self._clock.now())
        if evidence.observed_at > now:
            raise PaError(ErrorCategory.INVALID_INPUT, "evidence observation is in the future")
        with self._store.writer.transaction() as conn:
            entity = entity_in(conn, ctx, entity_id)
            if entity is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "identity is unavailable")
            event, _ = validate_evidence(conn, ctx, evidence)
            if event.connection_id != connection_id or event.author_handle != handle:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "handle does not match source provenance"
                )
            existing = conn.execute(
                "SELECT entity_id, evidence_json FROM identity_aliases"
                " WHERE owner_id=? AND connection_id=? AND handle=?",
                (ctx.owner_id, connection_id, handle),
            ).fetchone()
            refs: tuple[EvidenceRef, ...] = ()
            if existing is not None:
                if existing["entity_id"] != entity_id:
                    raise PaError(
                        ErrorCategory.AMBIGUOUS, "handle already identifies another entity"
                    )
                for item in json.loads(existing["evidence_json"]):
                    prior = EvidenceRef.model_validate(item)
                    try:
                        validate_evidence(conn, ctx, prior)
                    except PaError:
                        continue
                    refs += (prior,)
            if evidence not in refs:
                refs += (evidence,)
            conn.execute(
                "INSERT INTO identity_aliases"
                " (owner_id, connection_id, handle, entity_id, evidence_json, confirmed_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (owner_id, connection_id, handle) DO UPDATE"
                " SET evidence_json=excluded.evidence_json, confirmed_at=excluded.confirmed_at",
                (
                    ctx.owner_id,
                    connection_id,
                    handle,
                    entity_id,
                    canonical_json(refs).decode("utf-8"),
                    to_text(now),
                ),
            )
            # A new authenticated confirmation can replace stale-generation support. Keep
            # every still-current source, so its later erasure continues to purge the alias.
            conn.execute(
                "DELETE FROM alias_sources WHERE owner_id=? AND connection_id=? AND handle=?",
                (ctx.owner_id, connection_id, handle),
            )
            conn.executemany(
                "INSERT INTO alias_sources"
                " (owner_id, connection_id, handle, source_event_id) VALUES (?, ?, ?, ?)",
                (
                    (ctx.owner_id, connection_id, handle, source_id)
                    for source_id in dict.fromkeys(ref.source_event_id for ref in refs)
                ),
            )
            return entity

    def resolve_handle(
        self, ctx: TrustedContext, connection_id: ConnectionId, handle: str
    ) -> Entity | None:
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT entity_id, evidence_json FROM identity_aliases"
                " WHERE owner_id=? AND connection_id=? AND handle=?",
                (ctx.owner_id, connection_id, handle),
            ).fetchone()
            if row is None:
                return None
            for item in json.loads(row["evidence_json"]):
                ref = EvidenceRef.model_validate(item)
                try:
                    event, fresh = validate_evidence(conn, ctx, ref, publishing=False)
                except PaError:
                    return None
                if (
                    not fresh
                    or event.connection_id != connection_id
                    or event.author_handle != handle
                ):
                    return None
            return entity_in(conn, ctx, EntityId(row["entity_id"]))
