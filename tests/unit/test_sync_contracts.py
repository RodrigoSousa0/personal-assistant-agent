"""Contract v1.6 sync records reject inconsistent shapes before anything is stored (D3.1)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pa.core.canonical import content_hash
from pa.core.ids import BatchId, ConnectionId, EventId, OwnerId
from pa.core.models import (
    SYNC_ITEM_MAX_BYTES,
    SYNC_PAGE_MAX_BYTES,
    SYNC_PAGE_MAX_ITEMS,
    AnchorProvenance,
    BatchState,
    CursorCoverage,
    CursorExpired,
    EventKind,
    ProviderPage,
    RevisionAuthority,
    SourceCursor,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    SyncMode,
    TemporalAnchor,
    TemporalPrecision,
)

NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)
FP = "sha256:" + "b" * 64
BODY = "synthetic message about a meeting"


def _event(body: str = BODY, n: int = 1) -> SourceEvent:
    return SourceEvent(
        event_id=EventId(f"evt_{n}"),
        owner_id=OwnerId("owner_a"),
        connection_id=ConnectionId("conn_a"),
        connection_generation=1,
        provider_id=f"msg_{n}",
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.EMAIL,
        provider_principal="principal_a",
        resource_id="thread_a",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=NOW,
            zone="Europe/Brussels",
        ),
        observed_at=NOW,
        content_hash=content_hash(body),
    )


def _batch(**changes: object) -> SyncBatch:
    fields: dict[str, object] = {
        "batch_id": BatchId("batch_a"),
        "owner_id": OwnerId("owner_a"),
        "connection_id": ConnectionId("conn_a"),
        "connection_generation": 1,
        "query_fingerprint": FP,
        "mode": SyncMode.INCREMENTAL,
        "base_version": 2,
        "state": BatchState.STAGING,
        "staged_items": 0,
        "staged_bytes": 0,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return SyncBatch.model_validate(fields | changes)


def test_a_published_batch_advances_exactly_one_version() -> None:
    ok = _batch(state=BatchState.PUBLISHED, final_token="t3", published_version=3)
    assert ok.published_version == 3
    with pytest.raises(ValidationError):
        _batch(state=BatchState.PUBLISHED, final_token="t3", published_version=4)
    with pytest.raises(ValidationError):
        _batch(state=BatchState.PUBLISHED, final_token="t3")


def test_a_complete_batch_has_a_final_token_and_no_next_page() -> None:
    with pytest.raises(ValidationError):
        _batch(state=BatchState.COMPLETE)
    with pytest.raises(ValidationError):
        _batch(state=BatchState.COMPLETE, final_token="t3", next_page="p2")
    assert _batch(state=BatchState.STAGING, next_page="p2").next_page == "p2"


def test_a_complete_cursor_carries_a_token() -> None:
    fields = {
        "owner_id": "owner_a",
        "connection_id": "conn_a",
        "connection_generation": 1,
        "query_fingerprint": FP,
        "version": 1,
        "published_at": NOW,
    }
    with pytest.raises(ValidationError):
        SourceCursor.model_validate(fields | {"token": None, "coverage": CursorCoverage.COMPLETE})
    expired = SourceCursor.model_validate(
        fields | {"token": None, "coverage": CursorCoverage.REBUILD_REQUIRED}
    )
    assert expired.coverage is CursorCoverage.REBUILD_REQUIRED


def test_staged_body_must_match_the_event_hash() -> None:
    assert StagedEvent(event=_event(), body=BODY).body == BODY
    with pytest.raises(ValidationError):
        StagedEvent(event=_event(), body=BODY + " changed")


def test_a_page_continues_or_finishes_but_not_both() -> None:
    item = StagedEvent(event=_event(), body=BODY)
    assert ProviderPage(items=(item,), next_page="p2").final_token is None
    assert ProviderPage(items=(), final_token="t9").items == ()
    with pytest.raises(ValidationError):
        ProviderPage(items=(item,))
    with pytest.raises(ValidationError):
        ProviderPage(items=(item,), next_page="p2", final_token="t9")


def test_a_page_is_bounded() -> None:
    items = tuple(
        StagedEvent(event=_event(f"{BODY} {n}", n), body=f"{BODY} {n}")
        for n in range(SYNC_PAGE_MAX_ITEMS + 1)
    )
    with pytest.raises(ValidationError):
        ProviderPage(items=items, final_token="t9")


def test_cursor_expiry_is_a_client_error_status() -> None:
    assert CursorExpired(provider_status=410).provider_status == 410
    with pytest.raises(ValidationError):
        CursorExpired(provider_status=500)


def test_item_and_page_text_are_bounded() -> None:
    big = "x" * (SYNC_ITEM_MAX_BYTES + 1)
    with pytest.raises(ValidationError):
        StagedEvent(event=_event(big), body=big)
    # Eleven items of just under 1 MiB each exceed the 10 MiB page bound.
    near = SYNC_ITEM_MAX_BYTES - 64
    items = tuple(
        StagedEvent(event=_event(f"{n:02d}" + "y" * near, n), body=f"{n:02d}" + "y" * near)
        for n in range(11)
    )
    assert sum(len(i.body) for i in items) > SYNC_PAGE_MAX_BYTES
    with pytest.raises(ValidationError):
        ProviderPage(items=items, final_token="t9")
