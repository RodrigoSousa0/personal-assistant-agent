"""SyncRepository: staged pages, compare-and-set publication and every way a batch can end.

Synthetic data only. The adapter is never involved here: pages are built directly, so each test
shows what the repository alone guarantees (the runner's behaviour is in
tests/contract/test_sync_runner.py).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.connectors.fake_provider import FakeItem, FakeProvider
from pa.core.canonical import payload_hash
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    SYNC_PAGE_MAX_ITEMS,
    BatchState,
    Connection,
    ConnectionState,
    CursorCoverage,
    ProviderPage,
    RuntimeMode,
    SyncBatch,
    SyncMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store

OWNER = OwnerId("owner_sync")
OTHER = OwnerId("owner_other")
CONN = ConnectionId("conn_sync")
FP = payload_hash({"query": "inbox"})
T0 = datetime(2026, 10, 26, 8, tzinfo=UTC)
T1 = T0 + timedelta(minutes=1)


def ctx_for(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def register(store: Store, owner: OwnerId, connection_id: ConnectionId) -> None:
    store.connections.register_connection(
        ctx_for(owner),
        Connection(
            connection_id=connection_id,
            owner_id=owner,
            provider="fake_mail",
            provider_principal="principal_fake",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )


@pytest.fixture
def store(tmp_path: Path):
    with open_store(tmp_path / "sync.db") as opened:
        register(opened, OWNER, CONN)
        yield opened


def page(batch: SyncBatch, *texts: str, final: str | None = None, nxt: str | None = None):
    """A provider page of synthetic emails stamped for `batch`; the last page names `final`."""
    items = tuple(
        FakeProvider.stage_item(batch, FakeItem(provider_id=f"msg_{text}", text=text))
        for text in texts
    )
    return ProviderPage(items=items, final_token=final, next_page=None if final else nxt or "p2")


def staged_count(store: Store) -> int:
    with store.db.reader() as conn:
        return conn.execute("SELECT COUNT(*) FROM sync_staged_events").fetchone()[0]


def event_ids(store: Store) -> list[str]:
    return [e.provider_id for e in store.events.list_events(ctx_for())]


def batch_state(store: Store, batch: SyncBatch) -> BatchState:
    found = store.sync.get_batch(ctx_for(), batch.batch_id)
    assert found is not None
    return found.state


def complete_batch(store: Store, *texts: str, final: str = "tok-1") -> SyncBatch:
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, T0)
    return store.sync.stage_page(
        ctx_for(), batch.batch_id, page(batch, *texts, final=final), T0, requested_page=None
    )


# --- acceptance 1: nothing visible before publication; one transaction after ---------------


def test_staged_pages_are_invisible_until_publication_then_cursor_advances(store: Store) -> None:
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    assert (batch.mode, batch.base_version, batch.state) == (
        SyncMode.REBUILD,
        0,
        BatchState.STAGING,
    )

    one = store.sync.stage_page(
        ctx, batch.batch_id, page(batch, "a", "b", nxt="p2"), T0, requested_page=None
    )
    assert (one.state, one.next_page, one.staged_items) == (BatchState.STAGING, "p2", 2)
    two = store.sync.stage_page(
        ctx, batch.batch_id, page(batch, "c", final="tok-1"), T0, requested_page="p2"
    )
    assert (two.state, two.next_page, two.final_token) == (BatchState.COMPLETE, None, "tok-1")
    assert two.staged_items == 3
    assert two.staged_bytes > 3  # body plus event JSON, not the body alone

    assert event_ids(store) == []
    assert store.sync.get_cursor(ctx, CONN, FP) is None

    receipt = store.sync.publish_batch(ctx, batch.batch_id, T1)
    assert (receipt.events_new, receipt.events_duplicate) == (3, 0)
    assert (receipt.cursor.version, receipt.cursor.token) == (1, "tok-1")
    assert receipt.cursor.coverage is CursorCoverage.COMPLETE
    assert event_ids(store) == ["msg_a", "msg_b", "msg_c"]  # page and ordinal order
    assert staged_count(store) == 0
    published = store.sync.get_batch(ctx, batch.batch_id)
    assert published is not None
    assert (published.state, published.published_version) == (BatchState.PUBLISHED, 1)


def test_staged_rows_keep_the_content_hash_column_for_erasure(store: Store) -> None:
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, T0)
    staged = page(batch, "hello")
    store.sync.stage_page(ctx_for(), batch.batch_id, staged, T0, requested_page=None)
    with store.db.reader() as conn:
        row = conn.execute("SELECT content_hash, ordinal FROM sync_staged_events").fetchone()
    assert (row["content_hash"], row["ordinal"]) == (staged.items[0].event.content_hash, 0)


def test_erasing_staged_text_before_publication_keeps_it_out_of_the_store(store: Store) -> None:
    # Migration 013 deletes the staged copy when an event with the same text is erased; a batch
    # published later must not bring that text back through source_bodies.
    ctx = ctx_for()
    seed = complete_batch(store, "keep", "secret")
    twin = FakeProvider.stage_item(seed, FakeItem(provider_id="msg_secret", text="secret"))
    store.events.record_source_event(ctx, twin.event, twin.body)
    erase_event_body(store, ctx, twin.event.event_id)
    assert staged_count(store) == 1  # "secret" left the batch with its erased twin

    receipt = store.sync.publish_batch(ctx, seed.batch_id, T1)
    assert receipt.events_new == 1  # only "keep"
    assert event_ids(store) == ["msg_secret", "msg_keep"]  # msg_secret is the erased shell


# --- acceptance 2: redelivery --------------------------------------------------------------


def test_redelivered_revisions_count_as_duplicates_and_the_cursor_still_advances(
    store: Store,
) -> None:
    ctx = ctx_for()
    first = complete_batch(store, "a", "b", final="tok-1")
    store.sync.publish_batch(ctx, first.batch_id, T0)
    again = store.sync.begin_batch(ctx, CONN, FP, T1)
    assert (again.mode, again.base_version) == (SyncMode.INCREMENTAL, 1)
    store.sync.stage_page(
        ctx, again.batch_id, page(again, "a", "b", "c", final="tok-2"), T1, requested_page=None
    )
    receipt = store.sync.publish_batch(ctx, again.batch_id, T1)
    assert (receipt.events_new, receipt.events_duplicate) == (1, 2)
    assert (receipt.cursor.version, receipt.cursor.token) == (2, "tok-2")
    assert event_ids(store) == ["msg_a", "msg_b", "msg_c"]


# --- acceptance 4: competing batches -------------------------------------------------------


def test_competing_batch_loses_is_abandoned_and_its_text_is_gone(store: Store) -> None:
    ctx = ctx_for()
    first = store.sync.begin_batch(ctx, CONN, FP, T0)
    second = store.sync.begin_batch(ctx, CONN, FP, T0)
    assert first.base_version == second.base_version == 0
    store.sync.stage_page(
        ctx, first.batch_id, page(first, "a", final="tok-a"), T0, requested_page=None
    )
    store.sync.stage_page(
        ctx, second.batch_id, page(second, "z", final="tok-z"), T0, requested_page=None
    )

    store.sync.publish_batch(ctx, first.batch_id, T1)
    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx, second.batch_id, T1)
    assert err.value.category is ErrorCategory.STALE_REVISION

    loser = store.sync.get_batch(ctx, second.batch_id)
    assert loser is not None and loser.state is BatchState.ABANDONED
    assert staged_count(store) == 0
    assert event_ids(store) == ["msg_a"]
    cursor = store.sync.get_cursor(ctx, CONN, FP)
    assert cursor is not None and (cursor.version, cursor.token) == (1, "tok-a")


# --- acceptance 5: pause during fetch ------------------------------------------------------


def test_pausing_the_connection_ends_the_batch_and_nothing_publishes(store: Store) -> None:
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    staged = store.sync.stage_page(
        ctx, batch.batch_id, page(batch, "a", nxt="p2"), T0, requested_page=None
    )
    store.connections.set_connection_state(ctx, CONN, ConnectionState.PAUSED, T1)

    ended = store.sync.get_batch(ctx, batch.batch_id)
    assert ended is not None and ended.state is BatchState.ABANDONED  # by the trigger
    assert staged_count(store) == 0
    with pytest.raises(PaError) as err:
        store.sync.stage_page(
            ctx, batch.batch_id, page(staged, "b", final="tok-1"), T1, requested_page="p2"
        )
    assert err.value.category is ErrorCategory.STALE_REVISION
    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx, batch.batch_id, T1)
    assert err.value.category is ErrorCategory.STALE_REVISION
    assert event_ids(store) == []
    assert store.sync.get_cursor(ctx, CONN, FP) is None


def test_a_resumed_connection_cannot_publish_a_batch_from_the_old_generation(
    store: Store,
) -> None:
    ctx = ctx_for()
    done = complete_batch(store, "a")
    store.connections.set_connection_state(ctx, CONN, ConnectionState.PAUSED, T1)
    store.connections.set_connection_state(ctx, CONN, ConnectionState.ACTIVE, T1)
    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx, done.batch_id, T1)
    assert err.value.category is ErrorCategory.STALE_REVISION
    assert event_ids(store) == []


# --- acceptance 7: wrong owner, connection or generation -----------------------------------


@pytest.mark.parametrize(
    ("update", "category"),
    [
        ({"owner_id": OTHER}, ErrorCategory.PERMISSION_DENIED),
        ({"connection_id": ConnectionId("conn_elsewhere")}, ErrorCategory.PERMISSION_DENIED),
        ({"connection_generation": 7}, ErrorCategory.STALE_REVISION),
    ],
)
def test_an_item_that_does_not_match_the_batch_stages_nothing(
    store: Store, update: dict[str, object], category: ErrorCategory
) -> None:
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    good = page(batch, "ok", "bad", nxt="p2")
    bad_item = good.items[1].model_copy(
        update={"event": good.items[1].event.model_copy(update=update)}
    )
    mixed = ProviderPage(items=(good.items[0], bad_item), next_page="p2")
    with pytest.raises(PaError) as err:
        store.sync.stage_page(ctx, batch.batch_id, mixed, T0, requested_page=None)
    assert err.value.category is category
    assert staged_count(store) == 0  # the good item before the bad one was rolled back too
    unchanged = store.sync.get_batch(ctx, batch.batch_id)
    assert unchanged is not None and (unchanged.staged_items, unchanged.state) == (
        0,
        BatchState.STAGING,
    )


def test_another_owner_cannot_see_or_publish_a_batch(store: Store) -> None:
    register(store, OTHER, ConnectionId("conn_other"))
    done = complete_batch(store, "a")
    intruder = ctx_for(OTHER)
    assert store.sync.get_batch(intruder, done.batch_id) is None
    with pytest.raises(PaError) as err:
        store.sync.publish_batch(intruder, done.batch_id, T1)
    assert err.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError) as err:
        store.sync.begin_batch(intruder, CONN, FP, T0)  # someone else's connection looks absent
    assert err.value.category is ErrorCategory.INVALID_INPUT
    assert event_ids(store) == []


# --- acceptance 8: caps ---------------------------------------------------------------------


@pytest.mark.parametrize("cap", ["SYNC_BATCH_MAX_ITEMS", "SYNC_BATCH_MAX_BYTES"])
def test_a_batch_over_its_cap_is_abandoned_with_no_staged_rows(
    store: Store, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    # The real caps (10,000 items, 100 MiB) are the migration's CHECK limits too; lowering the
    # constant here exercises the repository's own check without staging 100 MiB.
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    first = store.sync.stage_page(
        ctx, batch.batch_id, page(batch, "a", "b", nxt="p2"), T0, requested_page=None
    )
    monkeypatch.setattr(
        f"pa.db.sync.{cap}", 3 if cap.endswith("ITEMS") else first.staged_bytes + 10
    )
    with pytest.raises(PaError) as err:
        store.sync.stage_page(
            ctx, batch.batch_id, page(batch, "c", "d", "e", final="t"), T0, requested_page="p2"
        )
    assert err.value.category is ErrorCategory.BUDGET_EXHAUSTED
    ended = store.sync.get_batch(ctx, batch.batch_id)
    assert ended is not None and ended.state is BatchState.ABANDONED
    assert staged_count(store) == 0
    assert store.sync.get_cursor(ctx, CONN, FP) is None and event_ids(store) == []


def test_a_full_page_stages_within_the_page_cap(store: Store) -> None:
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, T0)
    texts = [f"m{i}" for i in range(SYNC_PAGE_MAX_ITEMS)]
    staged = store.sync.stage_page(
        ctx_for(), batch.batch_id, page(batch, *texts, nxt="p2"), T0, requested_page=None
    )
    assert staged.staged_items == SYNC_PAGE_MAX_ITEMS


# --- acceptance 9: conflicting content (quarantined since D3.9) ---------------------------


def test_conflicting_content_is_quarantined_not_rolled_back(store: Store) -> None:
    ctx = ctx_for()
    seed = store.sync.begin_batch(ctx, CONN, FP, T0)
    store.sync.stage_page(
        ctx, seed.batch_id, page(seed, "a", final="tok-1"), T0, requested_page=None
    )
    store.sync.publish_batch(ctx, seed.batch_id, T0)

    batch = store.sync.begin_batch(ctx, CONN, FP, T1)
    fresh = page(batch, "b", final="tok-2").items[0]
    clash_event = FakeProvider.stage_item(
        batch, FakeItem(provider_id="msg_a", text="a changed after the fact")
    )
    store.sync.stage_page(
        ctx,
        batch.batch_id,
        ProviderPage(items=(fresh, clash_event), final_token="tok-2"),
        T1,
        requested_page=None,
    )
    # D3.9: this used to roll the whole publication back with invalid_input. The conflicting
    # revision is quarantined instead; test_sync_quarantine.py holds the full behaviour, and
    # keeps the roll-back for every error that is not invalid_input.
    receipt = store.sync.publish_batch(ctx, batch.batch_id, T1)

    assert (receipt.events_new, receipt.quarantined_count) == (1, 1)
    assert event_ids(store) == ["msg_a", "msg_b"]
    cursor = store.sync.get_cursor(ctx, CONN, FP)
    assert cursor is not None and (cursor.version, cursor.token) == (2, "tok-2")
    done = store.sync.get_batch(ctx, batch.batch_id)
    assert done is not None and done.state is BatchState.PUBLISHED


# --- acceptance 10: forget ------------------------------------------------------------------


def test_forgetting_drops_cursor_and_staged_rows_and_reregistration_rebuilds(
    store: Store,
) -> None:
    ctx = ctx_for()
    first = complete_batch(store, "a", final="tok-1")
    store.sync.publish_batch(ctx, first.batch_id, T0)
    open_batch = store.sync.begin_batch(ctx, CONN, FP, T1)
    store.sync.stage_page(
        ctx, open_batch.batch_id, page(open_batch, "b", nxt="p2"), T1, requested_page=None
    )

    store.connections.set_connection_state(ctx, CONN, ConnectionState.FORGOTTEN, T1)
    assert store.sync.get_cursor(ctx, CONN, FP) is None
    assert staged_count(store) == 0
    with pytest.raises(PaError) as err:
        store.sync.begin_batch(ctx, CONN, FP, T1)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED

    again = ConnectionId("conn_sync_again")
    register(store, OWNER, again)
    fresh = store.sync.begin_batch(ctx, again, FP, T1)
    assert (fresh.mode, fresh.base_version) == (SyncMode.REBUILD, 0)


# --- cursor expiry, abandon, recovery -------------------------------------------------------


def test_mark_rebuild_required_keeps_token_version_and_events_and_blocks_incremental_publish(
    store: Store,
) -> None:
    ctx = ctx_for()
    first = complete_batch(store, "a", final="tok-1")
    store.sync.publish_batch(ctx, first.batch_id, T0)
    in_flight = store.sync.begin_batch(ctx, CONN, FP, T1)
    store.sync.stage_page(
        ctx, in_flight.batch_id, page(in_flight, "b", final="tok-2"), T1, requested_page=None
    )

    store.sync.mark_rebuild_required(ctx, CONN, FP, T1, base_version=1)
    cursor = store.sync.get_cursor(ctx, CONN, FP)
    assert cursor is not None
    assert (cursor.coverage, cursor.token, cursor.version) == (
        CursorCoverage.REBUILD_REQUIRED,
        "tok-1",
        1,
    )
    assert event_ids(store) == ["msg_a"]
    ended = store.sync.get_batch(ctx, in_flight.batch_id)
    assert ended is not None and ended.state is BatchState.ABANDONED  # incremental, now unsafe

    rebuild = store.sync.begin_batch(ctx, CONN, FP, T1)
    assert (rebuild.mode, rebuild.base_version) == (SyncMode.REBUILD, 1)
    store.sync.stage_page(
        ctx, rebuild.batch_id, page(rebuild, "a", "b", final="tok-9"), T1, requested_page=None
    )
    receipt = store.sync.publish_batch(ctx, rebuild.batch_id, T1)
    assert (receipt.cursor.coverage, receipt.cursor.version) == (CursorCoverage.COMPLETE, 2)
    assert receipt.cursor.token == "tok-9"


def test_abandon_is_idempotent_and_never_unpublishes(store: Store) -> None:
    ctx = ctx_for()
    done = complete_batch(store, "a")
    store.sync.abandon_batch(ctx, done.batch_id, T1)
    store.sync.abandon_batch(ctx, done.batch_id, T1)
    ended = store.sync.get_batch(ctx, done.batch_id)
    assert ended is not None and ended.state is BatchState.ABANDONED and staged_count(store) == 0

    ok = complete_batch(store, "b", final="tok-b")
    store.sync.publish_batch(ctx, ok.batch_id, T1)
    store.sync.abandon_batch(ctx, ok.batch_id, T1)
    kept = store.sync.get_batch(ctx, ok.batch_id)
    assert kept is not None and kept.state is BatchState.PUBLISHED
    assert event_ids(store) == ["msg_b"]


def test_recover_abandons_stale_generation_and_aged_batches_only(store: Store) -> None:
    ctx = ctx_for()
    aged = store.sync.begin_batch(ctx, CONN, FP, T0)
    store.sync.stage_page(ctx, aged.batch_id, page(aged, "old", nxt="p2"), T0, requested_page=None)
    now = T0 + timedelta(hours=3)
    fresh = store.sync.begin_batch(ctx, CONN, payload_hash({"query": "sent"}), now)
    store.sync.stage_page(
        ctx, fresh.batch_id, page(fresh, "new", nxt="p2"), now, requested_page=None
    )

    assert store.sync.recover(ctx, now, timedelta(hours=1)) == 1
    assert batch_state(store, aged) is BatchState.ABANDONED
    assert batch_state(store, fresh) is BatchState.STAGING
    assert staged_count(store) == 1
    assert store.sync.recover(ctx, now, timedelta(hours=1)) == 0
    with pytest.raises(PaError):
        store.sync.recover(ctx, now, timedelta(0))


# --- page position, publish of a staging batch, resume preference, rebuild guard ------------


def test_a_page_fetched_for_another_position_is_refused_and_changes_nothing(store: Store) -> None:
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    first_page = page(batch, "a", nxt="p2")
    with pytest.raises(PaError) as err:
        store.sync.stage_page(ctx, batch.batch_id, first_page, T0, requested_page="p9")
    assert err.value.category is ErrorCategory.STALE_REVISION

    store.sync.stage_page(ctx, batch.batch_id, first_page, T0, requested_page=None)
    with pytest.raises(PaError) as err:  # the same first page again, as a second runner would
        store.sync.stage_page(ctx, batch.batch_id, first_page, T0, requested_page=None)
    assert err.value.category is ErrorCategory.STALE_REVISION
    same = store.sync.get_batch(ctx, batch.batch_id)
    assert same is not None and (same.staged_items, same.state) == (1, BatchState.STAGING)
    assert staged_count(store) == 1


def test_publishing_a_batch_that_is_still_staging_is_stale_and_leaves_it_alone(
    store: Store,
) -> None:
    ctx = ctx_for()
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    store.sync.stage_page(ctx, batch.batch_id, page(batch, "a", nxt="p2"), T0, requested_page=None)
    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx, batch.batch_id, T1)
    assert err.value.category is ErrorCategory.STALE_REVISION
    assert batch_state(store, batch) is BatchState.STAGING and staged_count(store) == 1


def test_resume_prefers_a_complete_batch_then_the_most_progress_then_the_newest(
    store: Store,
) -> None:
    ctx = ctx_for()
    thin = store.sync.begin_batch(ctx, CONN, FP, T0)
    store.sync.stage_page(ctx, thin.batch_id, page(thin, "a", nxt="p2"), T0, requested_page=None)
    done = store.sync.begin_batch(ctx, CONN, FP, T0)
    store.sync.stage_page(
        ctx, done.batch_id, page(done, "b", final="tok-b"), T0, requested_page=None
    )
    newest_empty = store.sync.begin_batch(ctx, CONN, FP, T1)

    kept = store.sync.resume_batch(ctx, CONN, FP, T1)
    assert kept is not None and kept.batch_id == done.batch_id  # COMPLETE beats a newer empty one
    assert batch_state(store, thin) is BatchState.ABANDONED
    assert batch_state(store, newest_empty) is BatchState.ABANDONED
    assert staged_count(store) == 1

    store.sync.abandon_batch(ctx, done.batch_id, T1)
    most = store.sync.begin_batch(ctx, CONN, FP, T1)
    store.sync.stage_page(
        ctx, most.batch_id, page(most, "x", "y", nxt="p2"), T1, requested_page=None
    )
    fewer = store.sync.begin_batch(ctx, CONN, FP, T1)
    store.sync.stage_page(ctx, fewer.batch_id, page(fewer, "z", nxt="p2"), T1, requested_page=None)
    store.sync.begin_batch(ctx, CONN, FP, T1)  # newest, empty
    again = store.sync.resume_batch(ctx, CONN, FP, T1)
    assert again is not None and again.batch_id == most.batch_id
    assert batch_state(store, fewer) is BatchState.ABANDONED


def test_an_incremental_batch_cannot_publish_over_a_cursor_that_needs_a_rebuild(
    store: Store,
) -> None:
    # The guard in publish_batch is reachable when coverage changes while a COMPLETE
    # incremental batch waits (mark_rebuild_required abandons such batches, so set it by SQL).
    ctx = ctx_for()
    first = complete_batch(store, "a", final="tok-1")
    store.sync.publish_batch(ctx, first.batch_id, T0)
    waiting = store.sync.begin_batch(ctx, CONN, FP, T1)
    store.sync.stage_page(
        ctx, waiting.batch_id, page(waiting, "b", final="tok-2"), T1, requested_page=None
    )
    assert waiting.mode is SyncMode.INCREMENTAL
    with store.writer.transaction() as conn:
        conn.execute("UPDATE source_cursors SET coverage = 'rebuild_required'")

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx, waiting.batch_id, T1)
    assert err.value.category is ErrorCategory.STALE_REVISION
    assert batch_state(store, waiting) is BatchState.ABANDONED
    assert event_ids(store) == ["msg_a"]
    cursor = store.sync.get_cursor(ctx, CONN, FP)
    assert cursor is not None and cursor.version == 1


def test_erasure_is_per_message_redelivery_cannot_revive_it(store: Store) -> None:
    # Migration 014 keys staged erasure on event identity. The erased message itself can never
    # come back: a redelivery is the same identity, so it is a duplicate and no body is stored.
    # A different message that happens to carry the same text is new data the owner has not
    # erased, and is stored like any other (source_bodies keeps shared text the same way).
    ctx = ctx_for()
    first = complete_batch(store, "secret", final="tok-1")
    store.sync.publish_batch(ctx, first.batch_id, T0)
    erased = next(e for e in store.events.list_events(ctx) if e.provider_id == "msg_secret")
    erase_event_body(store, ctx, erased.event_id)

    again = store.sync.begin_batch(ctx, CONN, FP, T1)
    redelivered = FakeProvider.stage_item(again, FakeItem(provider_id="msg_secret", text="secret"))
    other = FakeProvider.stage_item(again, FakeItem(provider_id="msg_other", text="secret"))
    store.sync.stage_page(
        ctx,
        again.batch_id,
        ProviderPage(items=(redelivered, other), final_token="tok-2"),
        T1,
        requested_page=None,
    )
    receipt = store.sync.publish_batch(ctx, again.batch_id, T1)
    assert (receipt.events_new, receipt.events_duplicate) == (1, 1)
    assert store.events.get_body(ctx, erased.event_id) is None
    kept = next(e for e in store.events.list_events(ctx) if e.provider_id == "msg_other")
    assert store.events.get_body(ctx, kept.event_id) == "secret"


def test_staging_and_publication_open_no_connection_per_event(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The forgotten-item check opened a new read connection for every event, inside the one write
    transaction (one per event while staging, two while publishing). An open costs milliseconds,
    so a 2,000-event publication held the single writer for 20 to 48 s and a second process got
    "database is locked". The check now reads through the transaction's own connection."""
    from pa.db import connection

    opened: list[bool] = []
    real_connect = connection.connect

    def counting(path: Path, *, read_only: bool = False):  # type: ignore[no-untyped-def]  # a pass-through wrapper
        opened.append(read_only)
        return real_connect(path, read_only=read_only)

    monkeypatch.setattr(connection, "connect", counting)
    ctx = ctx_for()
    events = 30
    batch = store.sync.begin_batch(ctx, CONN, FP, T0)
    opened.clear()
    staged = store.sync.stage_page(
        ctx,
        batch.batch_id,
        page(batch, *(f"synthetic-{n}" for n in range(events)), final="tok-1"),
        T0,
        requested_page=None,
    )
    while_staging = len(opened)
    opened.clear()
    receipt = store.sync.publish_batch(ctx, staged.batch_id, T0)

    assert receipt.events_new == events
    assert while_staging < events and len(opened) < events, (while_staging, len(opened))
