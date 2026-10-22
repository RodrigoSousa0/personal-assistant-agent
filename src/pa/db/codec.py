"""Row <-> core record mapping and the one stored timestamp spelling.

Every timestamp is TEXT `YYYY-MM-DDTHH:MM:SS.ffffffZ` in UTC, so comparing the text compares
the instants (including across the autumn DST change, where local wall times repeat).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from pa.core.clock import ensure_utc
from pa.core.ids import ActionId, ConnectionId, EpisodeId, EventId, JobId, ObligationId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    EventKind,
    Job,
    JobKind,
    JobState,
    RetentionState,
    RevisionAuthority,
    SourceEvent,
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
