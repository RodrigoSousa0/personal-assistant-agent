"""One source validation path for identity confirmation and fact publication.

Callers provide their existing database transaction/snapshot. Publication checks therefore
cannot race source erasure or connection-generation changes on the single writer.
"""

from __future__ import annotations

import sqlite3

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EntityId
from pa.core.models import (
    ConnectionState,
    Entity,
    EntityKind,
    EvidenceRef,
    RetentionState,
    RuntimeMode,
    SourceEvent,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import event_from_row, from_text, to_text

# Events the application stores about what a site showed (D5.6f): a staged search and read. They
# are observed web data: never the owner's words, never support for a fact, an alias or an
# obligation, and never a search hit; only the preparation that pinned them reads them.
OBSERVED_PROVIDER_PREFIX = "pa_research:"
OBSERVED_LABEL = "observed web data"


def is_observed(provider_id: str) -> bool:
    return provider_id.startswith(OBSERVED_PROVIDER_PREFIX)


def require_owner_channel(ctx: TrustedContext) -> None:
    if ctx.channel in (TrustedChannel.CLI, TrustedChannel.OWNER_CHAT):
        return
    if ctx.channel is TrustedChannel.FIXTURE and ctx.mode is RuntimeMode.FIXTURE:
        return
    raise PaError(ErrorCategory.PERMISSION_DENIED, "this mutation requires an owner channel")


def entity_in(conn: sqlite3.Connection, ctx: TrustedContext, entity_id: EntityId) -> Entity | None:
    row = conn.execute(
        "SELECT * FROM entities WHERE owner_id = ? AND entity_id = ?",
        (ctx.owner_id, entity_id),
    ).fetchone()
    if row is None:
        return None
    return Entity(
        entity_id=entity_id,
        owner_id=ctx.owner_id,
        display_name=row["display_name"],
        created_at=from_text(row["created_at"]),
        kind=EntityKind(row["kind"]),
    )


def validate_evidence(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    ref: EvidenceRef,
    *,
    publishing: bool = True,
    connection_ids: tuple[ConnectionId, ...] | None = None,
    observed_ok: bool = False,
    text_dropped_ok: bool | None = None,
) -> tuple[SourceEvent, bool]:
    """Return the retained event and freshness; failures never include source content.

    A retained event whose text retention dropped (D3.21, AD-31: no body row) is still valid
    support for what was derived from it, when the caller only reads (`publishing=False`, or
    `text_dropped_ok=True`): the span and hash checks need the text and are skipped, the identity
    checks (revision, provider ID, observation time, connection) still run. A caller that
    publishes new support or quotes the text still needs the text and is refused.

    Historical reads may retain paused/old-generation evidence as uncertain. Revoked and
    forgotten connections cannot hydrate a payload even for historical queries.

    Observed web data (`pa_research:`) is refused unless the caller says `observed_ok`: only the
    specialist run and the preparation that pins it do. A fact, an alias or an obligation can
    never rest on it.
    """
    dropped_ok = (not publishing) if text_dropped_ok is None else text_dropped_ok
    if connection_ids is not None:
        # Context reads must reject unavailable/unbounded support before it crosses into
        # Python. The caller's snapshot keeps this preflight coherent with hydration.
        metadata = conn.execute(
            "SELECT e.connection_id, e.retention, e.connection_generation, e.provider_principal,"
            " e.provider_id, e.revision, e.observed_at, c.state, c.generation,"
            " c.provider_principal AS principal, length(b.body) AS chars,"
            " length(CAST(b.body AS BLOB)) AS bytes, instr(b.body, char(0)) AS has_nul"
            " FROM source_events e"
            " JOIN connections c ON c.owner_id=e.owner_id AND c.connection_id=e.connection_id"
            " LEFT JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " AND e.body_ref IS NOT 'dropped'"
            " WHERE e.owner_id=? AND e.event_id=?"
            " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)",
            (ctx.owner_id, ref.source_event_id),
        ).fetchone()
        if (
            metadata is None
            or metadata["connection_id"] not in connection_ids
            or metadata["retention"] != RetentionState.RETAINED.value
            or metadata["state"] != ConnectionState.ACTIVE.value
            or metadata["connection_generation"] != metadata["generation"]
            or metadata["provider_principal"] != metadata["principal"]
            or metadata["provider_id"] != ref.provider_id
            or metadata["revision"] != ref.revision
            or metadata["observed_at"] != to_text(ref.observed_at)
            or (
                metadata["chars"] is None
                and not dropped_ok  # the text is gone and the caller needs it
            )
            or (
                metadata["chars"] is not None
                and (
                    not 1 <= metadata["chars"] <= 16384
                    or metadata["bytes"] > 65536
                    or metadata["has_nul"]
                    or ref.span_end > metadata["chars"]
                )
            )
        ):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "support is outside bounded context")
    row = conn.execute(
        "SELECT e.*, b.body, c.state AS current_state, c.generation AS current_generation,"
        " c.provider_principal AS current_principal"
        " FROM source_events e"
        " JOIN connections c ON c.owner_id=e.owner_id AND c.connection_id=e.connection_id"
        " LEFT JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
        " AND e.body_ref IS NOT 'dropped'"
        " WHERE e.owner_id=? AND e.event_id=?"
        " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
        " WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)",
        (ctx.owner_id, ref.source_event_id),
    ).fetchone()
    if (
        row is None
        or row["retention"] != RetentionState.RETAINED.value
        or (row["body"] is None and not dropped_ok)
    ):
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "evidence is not retained for this owner")
    text = row["body"]  # None: retention dropped it, and the caller can do without
    if not observed_ok and is_observed(row["provider_id"]):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "observed web data is not the owner's evidence"
        )
    if (
        row["revision"] != ref.revision
        or row["provider_id"] != ref.provider_id
        or row["observed_at"] != to_text(ref.observed_at)
        or ref.span_start < 0
        or ref.span_end <= ref.span_start
        or (text is not None and ref.span_end > len(text))
        or (text is not None and content_hash(text) != row["content_hash"])
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "evidence does not match the retained revision")
    fresh = (
        row["current_state"] == ConnectionState.ACTIVE.value
        and row["current_generation"] == row["connection_generation"]
        and row["current_principal"] == row["provider_principal"]
    )
    if publishing and not fresh:
        raise PaError(ErrorCategory.STALE_REVISION, "evidence connection is no longer current")
    if not publishing and row["current_state"] in (
        ConnectionState.REVOKED.value,
        ConnectionState.FORGOTTEN.value,
    ):
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "evidence connection is unavailable")
    return event_from_row(row), fresh
