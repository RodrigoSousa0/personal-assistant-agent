"""Erasure of source bodies and the retention smoke test (uses the existing schema only).

Erasing an event deletes its text from `source_bodies` and marks the event row `erased`; the row
stays as a tombstone so identity, dedup and job history keep working and a redelivery of the same
revision is still recognised as a duplicate instead of bringing the text back. Bodies are stored
once per (owner, content hash), so the text goes only when no other retained event of that owner
shares it. This is not the full deletion manifest across derivative stores (D4/D11).
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId, new_id
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RetentionState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store

SMOKE_BODY = "synthetic retention smoke text"


def erase_event_body(store: Store, ctx: TrustedContext, event_id: EventId) -> bool:
    """Erase one event's body and keep the event as a tombstone, and every other revision of the
    same provider object with it.

    A provider can edit or re-add a message as a new revision (Gmail `readded:<historyId>`), and
    the manifest lists the object as a whole, so the siblings go in the same flow: one
    transaction, the scrub, then the manifest lines. Nothing waits for the next open.

    Returns True when this call removed a body row, False when there was nothing to remove
    (already erased, or the text is still needed by another retained event). Repeating it is
    harmless. An event that does not exist for this owner is `invalid_input`.
    """
    removed = 0
    with store.writer.transaction() as conn:
        row = conn.execute(
            "SELECT connection_id, provider_id FROM source_events"
            " WHERE owner_id = ? AND event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown event for this owner")
        # The named event is always listed (even if already erased, so the manifest line is
        # still written); the siblings only when still retained.
        group = conn.execute(
            "SELECT content_hash, revision FROM source_events WHERE owner_id = ?"
            " AND connection_id = ? AND provider_id = ? AND (event_id = ? OR retention = ?)",
            (
                ctx.owner_id,
                row["connection_id"],
                row["provider_id"],
                event_id,
                RetentionState.RETAINED.value,
            ),
        ).fetchall()
        conn.execute(
            "UPDATE source_events SET retention = ? WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND retention <> ?",
            (
                RetentionState.ERASED.value,
                ctx.owner_id,
                row["connection_id"],
                row["provider_id"],
                RetentionState.ERASED.value,
            ),
        )
        # Rows an adapter set aside for this object (a poison edit, a revoke it could not read)
        # name it by provider ID and carry no hash or real revision, so the trigger that removes
        # the rows of the erased revision cannot match them. They would keep recording that the
        # erased message existed (D3.20b).
        conn.execute(
            "DELETE FROM sync_quarantine WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND content_hash IS NULL",
            (ctx.owner_id, row["connection_id"], row["provider_id"]),
        )
        # What a site showed for a request built from the owner's words is a cache that costs
        # one browser run to rebuild: an erase empties it (D5.6f). The workflow index holds
        # code-owned text no message produced, so it stays. Vectors cascade, the FTS copy goes
        # by trigger.
        conn.execute(
            "DELETE FROM retrieval_chunks WHERE owner_id = ? AND corpus = 'observation'",
            (ctx.owner_id,),
        )
        for content_hash in {g["content_hash"] for g in group}:
            removed += conn.execute(
                "DELETE FROM source_bodies WHERE owner_id = ? AND content_hash = ?"
                " AND NOT EXISTS (SELECT 1 FROM source_events WHERE owner_id = ?"
                " AND content_hash = ? AND retention = ?)",
                (
                    ctx.owner_id,
                    content_hash,
                    ctx.owner_id,
                    content_hash,
                    RetentionState.RETAINED.value,
                ),
            ).rowcount
    # A busy result is recorded by the writer (maintenance flag) and retried at close.
    store.writer.checkpoint()
    # After the commit and the scrub, so a failure here never leaves text readable. The lines are
    # only the external record: a crash before they are written is repaired by reconcile on open.
    if store.deletion_manifest is not None:
        stamp = datetime.now(UTC)
        for revision in sorted({g["revision"] for g in group}):
            store.deletion_manifest.record_event_erased(
                ctx.owner_id, row["connection_id"], row["provider_id"], revision, stamp
            )
    return removed > 0


def _smoke_event(owner: OwnerId, connection_id: ConnectionId, now: datetime) -> SourceEvent:
    return SourceEvent(
        event_id=EventId(new_id("evt")),
        owner_id=owner,
        connection_id=connection_id,
        connection_generation=1,
        provider_id="smoke_message",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="smoke_principal",
        resource_id="smoke_thread",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=now,
            zone="Europe/Brussels",
        ),
        observed_at=now,
        content_hash=content_hash(SMOKE_BODY),
    )


def _smoke(store: Store) -> None:
    owner = OwnerId(new_id("owner"))
    connection_id = ConnectionId(new_id("conn"))
    now = datetime.now(UTC)
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    store.connections.register_connection(
        ctx,
        Connection(
            connection_id=connection_id,
            owner_id=owner,
            provider="smoke",
            provider_principal="smoke_principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        now,
    )
    event = _smoke_event(owner, connection_id, now)
    store.events.record_source_event(ctx, event, SMOKE_BODY)
    if store.events.get_body(ctx, event.event_id) != SMOKE_BODY:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body was not stored")

    erase_event_body(store, ctx, event.event_id)
    if store.events.get_body(ctx, event.event_id) is not None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body survived erasure")
    tombstone = store.events.get_event(ctx, event.event_id)
    if tombstone is None or tombstone.retention is not RetentionState.ERASED:
        raise PaError(
            ErrorCategory.VERIFIER_FAILED, "retention smoke: tombstone missing or not erased"
        )
    erase_event_body(store, ctx, event.event_id)  # repeating must not raise or resurrect
    if store.events.get_body(ctx, event.event_id) is not None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body returned on repeat")


def run_retention_smoke(directory: Path | None = None) -> None:
    """Record, erase and re-erase one synthetic event in a throwaway store; raise if it fails.

    The store lives in a temporary directory (under `directory` when given, for tests) and is
    deleted afterwards. Any unexpected error counts as a failed smoke, never a pass.
    """
    with tempfile.TemporaryDirectory(dir=directory, prefix="pa-retention-smoke-") as tmp:
        try:
            with open_store(Path(tmp) / "smoke.db") as store:
                _smoke(store)
        except PaError:
            raise
        except Exception as exc:
            raise PaError(
                ErrorCategory.VERIFIER_FAILED, f"retention smoke crashed ({type(exc).__name__})"
            ) from None
