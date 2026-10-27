"""Row <-> core record mapping and the one stored timestamp spelling.

Every timestamp is TEXT `YYYY-MM-DDTHH:MM:SS.ffffffZ` in UTC, so comparing the text compares
the instants (including across the autumn DST change, where local wall times repeat).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from pa.core.clock import ensure_utc
from pa.core.ids import (
    ActionId,
    BatchId,
    ConnectionId,
    EpisodeId,
    EventId,
    JobId,
    ObligationId,
    OwnerId,
)
from pa.core.models import (
    BatchState,
    Connection,
    ConnectionState,
    CursorCoverage,
    EventKind,
    Job,
    JobKind,
    JobState,
    RetentionState,
    RevisionAuthority,
    SourceCursor,
    SourceEvent,
    SourceHead,
    StagedEvent,
    SyncBatch,
    SyncMode,
    TemporalAnchor,
)

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def to_text(value: datetime) -> str:
    """Canonical stored form. A naive datetime raises ValueError rather than being guessed."""
    return ensure_utc(value).strftime(TIME_FORMAT)


def from_text(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=UTC)


def opt_to_text(value: datetime | None) -> str | None:
    return None if value is None else to_text(value)


def opt_from_text(value: str | None) -> datetime | None:
    return None if value is None else from_text(value)


def connection_from_row(row: sqlite3.Row) -> Connection:
    return Connection(
        connection_id=ConnectionId(row["connection_id"]),
        owner_id=OwnerId(row["owner_id"]),
        provider=row["provider"],
        provider_principal=row["provider_principal"],
        state=ConnectionState(row["state"]),
        generation=row["generation"],
    )


def event_from_row(row: sqlite3.Row) -> SourceEvent:
    return SourceEvent(
        event_id=EventId(row["event_id"]),
        owner_id=OwnerId(row["owner_id"]),
        connection_id=ConnectionId(row["connection_id"]),
        connection_generation=row["connection_generation"],
        provider_id=row["provider_id"],
        revision=row["revision"],
        revision_authority=RevisionAuthority(row["revision_authority"]),
        event_kind=EventKind(row["event_kind"]),
        provider_principal=row["provider_principal"],
        resource_id=row["resource_id"],
        author_handle=row["author_handle"],
        occurrence_key=row["occurrence_key"],
        source_created_at=opt_from_text(row["source_created_at"]),
        source_revision_at=opt_from_text(row["source_revision_at"]),
        anchor=TemporalAnchor.model_validate_json(row["anchor_json"]),
        observed_at=from_text(row["observed_at"]),
        content_hash=row["content_hash"],
        body_ref=row["body_ref"],
        retention=RetentionState(row["retention"]),
        origin_action_id=None
        if row["origin_action_id"] is None
        else ActionId(row["origin_action_id"]),
        from_me=bool(row["from_me"]),
        forwarded=bool(row["forwarded"]),
        quoted_message_id=row["quoted_message_id"],
    )


def head_from_row(row: sqlite3.Row) -> SourceHead:
    return SourceHead(
        owner_id=OwnerId(row["owner_id"]),
        connection_id=ConnectionId(row["connection_id"]),
        provider_id=row["provider_id"],
        event_id=EventId(row["event_id"]),
        event_kind=EventKind(row["event_kind"]),
        revision_authority=RevisionAuthority(row["revision_authority"]),
        source_revision_at=opt_from_text(row["source_revision_at"]),
        head_seq=row["head_seq"],
        observed_at=from_text(row["observed_at"]),
    )


def job_from_row(row: sqlite3.Row) -> Job:
    return Job(
        job_id=JobId(row["job_id"]),
        owner_id=OwnerId(row["owner_id"]),
        kind=JobKind(row["kind"]),
        dedupe_key=row["dedupe_key"],
        source_event_id=None if row["source_event_id"] is None else EventId(row["source_event_id"]),
        connection_id=None if row["connection_id"] is None else ConnectionId(row["connection_id"]),
        connection_generation=row["connection_generation"],
        run_at=from_text(row["run_at"]),
        state=JobState(row["state"]),
        lease_owner=row["lease_owner"],
        lease_until=opt_from_text(row["lease_until"]),
        attempt=row["attempt"],
        episode_id=None if row["episode_id"] is None else EpisodeId(row["episode_id"]),
        obligation_id=(
            None if row["obligation_id"] is None else ObligationId(row["obligation_id"])
        ),
        obligation_revision=row["obligation_revision"],
        created_at=from_text(row["created_at"]),
    )


def cursor_from_row(row: sqlite3.Row) -> SourceCursor:
    return SourceCursor(
        owner_id=OwnerId(row["owner_id"]),
        connection_id=ConnectionId(row["connection_id"]),
        connection_generation=row["connection_generation"],
        query_fingerprint=row["query_fingerprint"],
        version=row["version"],
        token=row["token"],
        coverage=CursorCoverage(row["coverage"]),
        published_at=from_text(row["published_at"]),
    )


def batch_from_row(row: sqlite3.Row) -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId(row["batch_id"]),
        owner_id=OwnerId(row["owner_id"]),
        connection_id=ConnectionId(row["connection_id"]),
        connection_generation=row["connection_generation"],
        query_fingerprint=row["query_fingerprint"],
        mode=SyncMode(row["mode"]),
        base_version=row["base_version"],
        state=BatchState(row["state"]),
        staged_items=row["staged_items"],
        staged_bytes=row["staged_bytes"],
        next_page=row["next_page"],
        final_token=row["final_token"],
        published_version=row["published_version"],
        created_at=from_text(row["created_at"]),
        updated_at=from_text(row["updated_at"]),
    )


def staged_event_from_row(row: sqlite3.Row) -> StagedEvent:
    """Rebuilds the staged revision; `StagedEvent` re-checks that the body matches its hash."""
    return StagedEvent(event=SourceEvent.model_validate_json(row["event_json"]), body=row["body"])
