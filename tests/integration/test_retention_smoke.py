"""D2.4 acceptance 8: erasure removes the body, keeps the event as a tombstone, repeats safely.

Synthetic data only; every store lives under `tmp_path`.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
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
from pa.db import retention
from pa.db.retention import erase_event_body, run_retention_smoke
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_a")
OTHER = OwnerId("owner_b")
T0 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def add_event(store: Store, event_id: str, body: str, owner: OwnerId = OWNER) -> SourceEvent:
    chat = ConnectionId(f"conn_{owner}")
    if store.connections.get_connection(ctx(owner), chat) is None:
        store.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=chat,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    event = SourceEvent(
        event_id=EventId(event_id),
        owner_id=owner,
        connection_id=chat,
        connection_generation=1,
        provider_id=event_id,
        revision="1",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id="thread_1",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=T0,
            zone="Europe/Brussels",
        ),
        observed_at=T0,
        content_hash=content_hash(body),
    )
    assert store.events.record_source_event(ctx(owner), event, body)
    return event


def body_rows(store: Store) -> int:
    with store.db.reader() as conn:
        return conn.execute("SELECT COUNT(*) FROM source_bodies").fetchone()[0]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db")
    yield opened
    opened.close()


def test_erasure_removes_the_body_and_keeps_a_tombstone(store: Store) -> None:
    event = add_event(store, "evt_1", "synthetic body one")
    assert store.events.get_body(ctx(), event.event_id) == "synthetic body one"

    assert erase_event_body(store, ctx(), event.event_id) is True

    assert body_rows(store) == 0
    assert store.events.get_body(ctx(), event.event_id) is None
    tombstone = store.events.get_event(ctx(), event.event_id)
    assert tombstone is not None
    assert tombstone.retention is RetentionState.ERASED
    assert tombstone.content_hash == event.content_hash


def test_a_second_erasure_is_harmless(store: Store) -> None:
    event = add_event(store, "evt_1", "synthetic body one")
    assert erase_event_body(store, ctx(), event.event_id) is True
    assert erase_event_body(store, ctx(), event.event_id) is False
    tombstone = store.events.get_event(ctx(), event.event_id)
    assert tombstone is not None
    assert tombstone.retention is RetentionState.ERASED
    assert body_rows(store) == 0


def test_a_shared_body_survives_until_its_last_retained_event_is_erased(store: Store) -> None:
    first = add_event(store, "evt_1", "the same words")
    second = add_event(store, "evt_2", "the same words")
    assert body_rows(store) == 1

    assert erase_event_body(store, ctx(), first.event_id) is False
    assert store.events.get_body(ctx(), second.event_id) == "the same words"
    # The shared text is kept for the retained event only; the erased one no longer serves it.
    assert store.events.get_body(ctx(), first.event_id) is None

    assert erase_event_body(store, ctx(), second.event_id) is True
    assert body_rows(store) == 0


def test_erasure_does_not_touch_another_owners_identical_body(store: Store) -> None:
    mine = add_event(store, "evt_1", "the same words", OWNER)
    theirs = add_event(store, "evt_9", "the same words", OTHER)
    assert erase_event_body(store, ctx(), mine.event_id) is True
    assert store.events.get_body(ctx(OTHER), theirs.event_id) == "the same words"


def test_erasing_an_unknown_or_foreign_event_is_a_typed_error(store: Store) -> None:
    foreign = add_event(store, "evt_9", "their words", OTHER)
    for event_id in (EventId("evt_missing"), foreign.event_id):
        with pytest.raises(PaError) as caught:
            erase_event_body(store, ctx(), event_id)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert store.events.get_body(ctx(OTHER), foreign.event_id) == "their words"


def test_redelivery_after_erasure_does_not_bring_the_body_back(store: Store) -> None:
    event = add_event(store, "evt_1", "synthetic body one")
    erase_event_body(store, ctx(), event.event_id)
    assert store.events.record_source_event(ctx(), event, "synthetic body one") is False
    assert store.events.get_body(ctx(), event.event_id) is None


def test_the_smoke_passes_on_a_throwaway_store_and_leaves_no_files(tmp_path: Path) -> None:
    run_retention_smoke(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_smoke_uses_the_system_temp_directory_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMP", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr("tempfile.tempdir", None)
    run_retention_smoke()
    assert list(tmp_path.iterdir()) == []


def test_the_smoke_fails_when_erasure_leaves_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "erase_event_body", lambda store, ctx, event_id: False)
    with pytest.raises(PaError) as caught:
        run_retention_smoke(tmp_path)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "body" in str(caught.value)
    assert list(tmp_path.iterdir()) == []


def test_the_smoke_fails_when_the_tombstone_is_not_marked_erased(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    def delete_body_only(store: Store, context: TrustedContext, event_id: EventId) -> bool:
        with store.writer.transaction() as conn:
            conn.execute("DELETE FROM source_bodies")
        return True

    monkeypatch.setattr(retention, "erase_event_body", delete_body_only)
    with pytest.raises(PaError) as caught:
        run_retention_smoke(tmp_path)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "tombstone" in str(caught.value)
