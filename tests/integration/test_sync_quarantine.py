"""D3.9: poison quarantine. One bad revision no longer stalls a source.

Synthetic data only. Pages are built directly (the adapter is not involved), so each test shows
what the repository alone guarantees; the runner is exercised where the brief asks for a run.
Marker strings are planted in the poison content so an absence assertion is evidence.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.approvals import ApprovalService
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import OwnerChannelConfig
from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.connectors.sync import SyncRunner
from pa.core.canonical import content_hash, payload_hash
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    BatchState,
    Connection,
    ConnectionState,
    CursorCoverage,
    OwnerCommand,
    OwnerCommandKind,
    ProviderPage,
    QuarantineReason,
    RejectedItem,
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
from pa.db.sync import COVERAGE_GAP_PREFIX, DELETE_REJECT_PREFIX
from pa.memory.feedback import FeedbackService
from pa.ops.deletion_manifest import DeletionManifest

OWNER = OwnerId("owner_quarantine")
OTHER = OwnerId("owner_other")
CONN = ConnectionId("conn_quarantine")
CLEAN = ConnectionId("conn_clean")
CONTROL = ConnectionId("conn_control")
FP = payload_hash({"query": "inbox"})
T0 = datetime(2026, 10, 26, 8, tzinfo=UTC)
T1 = T0 + timedelta(minutes=1)
T2 = T0 + timedelta(minutes=2)
T3 = T0 + timedelta(days=3, hours=2)
MARKER = "POISON-MARKER-7f3a"


def ctx_for(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def register(store: Store, connection_id: ConnectionId, owner: OwnerId = OWNER) -> None:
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
    with open_store(tmp_path / "quarantine.db") as opened:
        register(opened, CONN)
        yield opened


def items(batch: SyncBatch, *specs: tuple[str, str] | tuple[str, str, str]):
    """Staged events from (provider_id, text[, revision]) tuples."""
    return tuple(
        FakeProvider.stage_item(
            batch,
            FakeItem(provider_id=spec[0], text=spec[1], revision=spec[2] if len(spec) > 2 else "1"),
        )
        for spec in specs
    )


def complete(
    store: Store,
    *specs: tuple[str, str] | tuple[str, str, str],
    final: str,
    at: datetime,
    rejected: tuple[RejectedItem, ...] = (),
) -> SyncBatch:
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, at)
    return store.sync.stage_page(
        ctx_for(),
        batch.batch_id,
        ProviderPage(items=items(batch, *specs), final_token=final, rejected=rejected),
        at,
        requested_page=None,
    )


def seed(store: Store) -> None:
    """Version 1 holds msg_a revision 1 with the text 'a'."""
    batch = complete(store, ("msg_a", "a"), final="tok-1", at=T0)
    store.sync.publish_batch(ctx_for(), batch.batch_id, T0)


def provider_ids(store: Store) -> list[str]:
    return [e.provider_id for e in store.events.list_events(ctx_for())]


def quarantine(store: Store, connection: ConnectionId | None = None):
    return store.sync.list_quarantine(ctx_for(), connection)


def poison_batch(store: Store, at: datetime = T1, final: str = "tok-2") -> SyncBatch:
    """Good b, c and d around a poison revision: msg_a revision 1 again with other content."""
    return complete(
        store,
        ("msg_b", "b"),
        ("msg_c", "c"),
        ("msg_a", f"a changed {MARKER}"),
        ("msg_d", "d"),
        final=final,
        at=at,
    )


# --- 1. one poison revision among good ones ------------------------------------------------


def test_a_conflicting_revision_is_quarantined_and_every_other_event_publishes(
    store: Store,
) -> None:
    seed(store)
    batch = poison_batch(store)

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert (receipt.events_new, receipt.events_duplicate, receipt.quarantined_count) == (3, 0, 1)
    assert provider_ids(store) == ["msg_a", "msg_b", "msg_c", "msg_d"]  # order is unchanged
    assert (receipt.cursor.version, receipt.cursor.token) == (2, "tok-2")  # the cursor advanced
    rows = quarantine(store)
    assert len(rows) == 1
    only = rows[0]
    assert (only.provider_id, only.revision, only.reason) == (
        "msg_a",
        "1",
        QuarantineReason.CONFLICTING_CONTENT,
    )
    assert only.error_category is ErrorCategory.INVALID_INPUT
    assert only.content_hash == content_hash(f"a changed {MARKER}")
    assert (only.batch_id, only.connection_generation, only.times_seen) == (batch.batch_id, 1, 1)
    assert only.released_at is None
    published = store.sync.get_batch(ctx_for(), batch.batch_id)
    assert published is not None and published.state is BatchState.PUBLISHED
    # The stored revision keeps its original text: the poison never replaced it.
    original = store.events.list_events(ctx_for())[0]
    assert original.content_hash == content_hash("a")


@pytest.mark.anyio
async def test_the_run_after_a_quarantine_does_not_fail_on_it_again(store: Store) -> None:
    runner = SyncRunner(store.sync, store.jobs)
    first = FakeProvider({None: FakePage((FakeItem("m1", "first"),), final_token="tok-1")})
    await runner.run_once(ctx_for(), first, CONN, T0)
    poisoned = FakeProvider(
        {None: FakePage((FakeItem("m1", "rewritten"), FakeItem("m2", "second")), final_token="t2")}
    )

    receipt = await runner.run_once(ctx_for(), poisoned, CONN, T1)  # used to raise forever
    assert receipt is not None and (receipt.events_new, receipt.quarantined_count) == (1, 1)

    quiet = FakeProvider({None: FakePage((FakeItem("m3", "third"),), final_token="tok-3")})
    later = await runner.run_once(ctx_for(), quiet, CONN, T2)  # the next run is healthy
    assert later is not None and (later.events_new, later.quarantined_count) == (1, 0)
    assert later.cursor.version == 3
    assert provider_ids(store) == ["m1", "m2", "m3"]
    assert len(quarantine(store)) == 1


# --- 2. the same poison delivered again -----------------------------------------------------


def test_the_same_poison_delivered_again_updates_times_seen_and_adds_no_row(store: Store) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    again = complete(store, ("msg_a", f"a changed {MARKER}"), final="tok-3", at=T2)

    receipt = store.sync.publish_batch(ctx_for(), again.batch_id, T2)

    assert (receipt.events_new, receipt.quarantined_count) == (0, 1)
    (row,) = quarantine(store)
    assert row.times_seen == 2
    assert row.first_seen_at == T1 and row.last_seen_at == T2
    assert row.batch_id == again.batch_id  # the latest sighting


# --- 3. a healthy later revision releases the gap --------------------------------------------


def test_a_later_healthy_revision_of_the_same_object_releases_the_quarantine(
    store: Store,
) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    (open_row,) = quarantine(store)
    assert open_row.released_at is None

    healthy = complete(store, ("msg_a", "a, edited", "2"), final="tok-3", at=T2)
    store.sync.publish_batch(ctx_for(), healthy.batch_id, T2)

    (released,) = quarantine(store)
    assert released.released_at == T2
    assert "msg_a" in provider_ids(store)


def test_a_healthy_revision_of_another_object_does_not_release_the_gap(store: Store) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    other = complete(store, ("msg_e", "e"), final="tok-3", at=T2)
    store.sync.publish_batch(ctx_for(), other.batch_id, T2)

    assert quarantine(store)[0].released_at is None


def test_a_healthy_revision_published_before_the_poison_in_one_batch_does_not_release_it(
    store: Store,
) -> None:
    seed(store)
    batch = complete(
        store,
        ("msg_a", "a, edited", "2"),
        ("msg_a", f"a changed {MARKER}"),  # revision 1 again, after revision 2 in page order
        final="tok-2",
        at=T1,
    )
    store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    (row,) = quarantine(store)
    assert row.revision == "1" and row.released_at is None


# --- 4. any other error still aborts everything ----------------------------------------------


def tamper_generation(store: Store, ordinal: int) -> None:
    """Make one staged event carry another connection generation, as a race would."""
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE sync_staged_events SET event_json = json_set(event_json,"
            " '$.connection_generation', 99) WHERE ordinal = ?",
            (ordinal,),
        )


def test_a_stale_revision_during_publication_rolls_back_events_quarantine_and_cursor(
    store: Store,
) -> None:
    seed(store)
    batch = poison_batch(store)  # ordinals: b, c, poison(a), d
    tamper_generation(store, 3)  # d fails with stale_revision after the poison was set aside

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert err.value.category is ErrorCategory.STALE_REVISION
    assert provider_ids(store) == ["msg_a"]  # b and c were recorded first; gone now
    assert quarantine(store) == ()  # the poison row was written first; gone now
    cursor = store.sync.get_cursor(ctx_for(), CONN, FP)
    assert cursor is not None and (cursor.version, cursor.token) == (1, "tok-1")
    still = store.sync.get_batch(ctx_for(), batch.batch_id)
    assert still is not None and still.state is BatchState.COMPLETE


@pytest.mark.parametrize(
    "category",
    [
        ErrorCategory.STALE_REVISION,
        ErrorCategory.PERMISSION_DENIED,
        ErrorCategory.SOURCE_UNAVAILABLE,
        ErrorCategory.BUDGET_EXHAUSTED,
    ],
)
def test_only_invalid_input_is_quarantined(
    store: Store, monkeypatch: pytest.MonkeyPatch, category: ErrorCategory
) -> None:
    seed(store)
    batch = poison_batch(store)
    real = store.events._record_in

    def failing(conn, ctx, event, body, **kwargs):
        if event.provider_id == "msg_d":
            raise PaError(category, "synthetic failure")
        return real(conn, ctx, event, body, **kwargs)

    monkeypatch.setattr(store.events, "_record_in", failing)

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert err.value.category is category
    assert provider_ids(store) == ["msg_a"] and quarantine(store) == ()


# --- 5. no content in quarantine or sync state -----------------------------------------------


def dump_text(store: Store, table: str) -> str:
    with store.db.reader() as conn:
        conn.row_factory = sqlite3.Row
        return json.dumps([dict(row) for row in conn.execute(f"SELECT * FROM {table}")])  # noqa: S608 - fixed table names in this test


@pytest.mark.anyio
async def test_quarantine_and_sync_state_hold_no_content_marker(store: Store) -> None:
    runner = SyncRunner(store.sync, store.jobs)
    await runner.run_once(
        ctx_for(),
        FakeProvider({None: FakePage((FakeItem("m1", "first"),), final_token="tok-1")}),
        CONN,
        T0,
    )
    poisoned = FakeProvider(
        {
            None: FakePage(
                (FakeItem("m1", f"rewritten {MARKER}"), FakeItem("m2", f"second {MARKER}")),
                final_token="tok-2",
            )
        }
    )
    await runner.run_once(ctx_for(), poisoned, CONN, T1)
    failing = FakeProvider({}, fail_with=ConnectionError(f"provider echoed {MARKER}"))
    with pytest.raises(PaError):
        await runner.run_once(ctx_for(), failing, CONN, T2)

    assert len(quarantine(store)) == 1  # the run really quarantined something
    assert store.sync.get_sync_state(ctx_for(), CONN, poisoned.query_fingerprint()) is not None
    for table in ("sync_quarantine", "source_sync_state"):
        text = dump_text(store, table)
        assert MARKER not in text, table
        assert "rewritten" not in text and "second" not in text, table
    # The one place the marker legitimately lives is the stored, untouched event body.
    assert MARKER in dump_text(store, "source_bodies")


def test_a_quarantine_row_can_name_an_identifier_and_nothing_else(store: Store) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    with store.db.reader() as conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(sync_quarantine)")]
    assert not {"body", "subject", "sender", "message", "error_message", "text"} & set(columns)


# --- adapter-rejected items --------------------------------------------------------------------


def test_an_item_the_adapter_rejected_is_quarantined_and_the_batch_still_publishes(
    store: Store,
) -> None:
    rejected = (
        RejectedItem(provider_id="msg_x", revision="1", reason=QuarantineReason.INVALID_ITEM),
        RejectedItem(
            provider_id="msg_y",
            revision="3",
            reason=QuarantineReason.OVER_SIZE,
            content_hash=content_hash("too big"),
        ),
    )
    batch = complete(store, ("msg_b", "b"), final="tok-1", at=T0, rejected=rejected)
    # Events stay invisible until publication. The rejected rows are written when the page is
    # staged, because there is nothing staged to keep them in; they hold no content.
    assert provider_ids(store) == []
    assert len(quarantine(store)) == 2

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert (receipt.events_new, receipt.quarantined_count) == (1, 2)
    by_id = {row.provider_id: row for row in quarantine(store)}
    assert (
        by_id["msg_x"].reason is QuarantineReason.INVALID_ITEM
        and by_id["msg_x"].content_hash is None
    )
    assert by_id["msg_y"].reason is QuarantineReason.OVER_SIZE
    assert receipt.cursor.version == 1


def test_an_adapter_cannot_report_a_conflict_it_has_no_way_to_see() -> None:
    with pytest.raises(ValueError):
        RejectedItem(provider_id="msg_x", revision="1", reason=QuarantineReason.CONFLICTING_CONTENT)


# --- 6. forget and erase -----------------------------------------------------------------------


def test_forgetting_the_connection_deletes_its_quarantine_and_sync_state(store: Store) -> None:
    register(store, CLEAN)
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    store.sync.record_sync_success(ctx_for(), CONN, FP, T1, published_version=2)
    store.sync.record_sync_success(ctx_for(), CLEAN, FP, T1, published_version=1)
    assert store.sync.get_sync_state(ctx_for(), CONN, FP) is not None

    store.connections.set_connection_state(ctx_for(), CONN, ConnectionState.FORGOTTEN, T2)

    assert quarantine(store) == ()
    assert store.sync.get_sync_state(ctx_for(), CONN, FP) is None
    assert store.sync.get_sync_state(ctx_for(), CLEAN, FP) is not None  # others are untouched


def test_erasing_the_event_removes_its_quarantine_row_but_not_a_same_text_neighbour(
    store: Store,
) -> None:
    seed(store)
    batch = complete(
        store,
        ("msg_a", f"a changed {MARKER}"),  # conflicts with msg_a revision 1
        ("msg_n", "n"),
        ("msg_n", "n changed", "1"),  # a second, unrelated poison with other text
        final="tok-2",
        at=T1,
    )
    store.sync.publish_batch(ctx_for(), batch.batch_id, T1)
    assert {row.provider_id for row in quarantine(store)} == {"msg_a", "msg_n"}
    stored_a = next(e for e in store.events.list_events(ctx_for()) if e.provider_id == "msg_a")

    assert erase_event_body(store, ctx_for(), stored_a.event_id) is True

    assert {row.provider_id for row in quarantine(store)} == {"msg_n"}


def test_erasing_an_event_leaves_a_quarantine_row_that_only_shares_its_text(store: Store) -> None:
    # Migration 014's lesson: identity, not text. msg_n's poison has the same hash as msg_a's
    # stored text but is another object, so erasing msg_a must not drop it.
    seed(store)
    batch = complete(
        store,
        ("msg_n", "n"),
        ("msg_n", "a", "1"),  # poison for msg_n with the text of the event about to be erased
        final="tok-2",
        at=T1,
    )
    store.sync.publish_batch(ctx_for(), batch.batch_id, T1)
    (row,) = quarantine(store)
    assert row.provider_id == "msg_n" and row.content_hash == content_hash("a")
    stored_a = next(e for e in store.events.list_events(ctx_for()) if e.provider_id == "msg_a")

    erase_event_body(store, ctx_for(), stored_a.event_id)

    assert [r.provider_id for r in quarantine(store)] == ["msg_n"]


def test_quarantine_is_scoped_to_its_owner(store: Store) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    assert len(quarantine(store)) == 1
    assert store.sync.list_quarantine(ctx_for(OTHER), None) == ()


# --- 9. a crash between per-event savepoints ---------------------------------------------------


def test_a_crash_between_savepoints_publishes_nothing_and_a_rerun_publishes_once(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(store)
    batch = poison_batch(store)  # b, c, poison(a), d
    real = store.events._record_in
    calls: list[str] = []

    def crashing(conn, ctx, event, body, **kwargs):
        calls.append(event.provider_id)
        if event.provider_id == "msg_d":  # after the poison's savepoint was rolled back and kept
            raise RuntimeError("simulated crash")
        return real(conn, ctx, event, body, **kwargs)

    monkeypatch.setattr(store.events, "_record_in", crashing)
    with pytest.raises(RuntimeError):
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert calls == ["msg_b", "msg_c", "msg_a", "msg_d"]
    assert provider_ids(store) == ["msg_a"] and quarantine(store) == ()  # nothing published
    cursor = store.sync.get_cursor(ctx_for(), CONN, FP)
    assert cursor is not None and cursor.version == 1

    monkeypatch.undo()
    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T2)

    assert (receipt.events_new, receipt.quarantined_count) == (3, 1)
    assert provider_ids(store) == ["msg_a", "msg_b", "msg_c", "msg_d"]
    (row,) = quarantine(store)
    assert row.times_seen == 1  # the rolled-back first attempt left no trace
    with pytest.raises(PaError) as again:  # and a third try cannot publish twice
        store.sync.publish_batch(ctx_for(), batch.batch_id, T2)
    assert again.value.category is ErrorCategory.STALE_REVISION
    assert provider_ids(store).count("msg_b") == 1


# --- 8. /status --------------------------------------------------------------------------------


class _Clock:
    def now(self) -> datetime:
        return T0

    def monotonic(self) -> float:
        return 0.0


def status_reply(store: Store, now: datetime) -> str:
    owner_ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    services = OwnerCommandServices(
        store=store,
        feedback=FeedbackService(store, _Clock()),
        channel=OwnerChannelConfig(
            owner_id=OWNER,
            owner_handle="owner_handle",
            control_chat_id="chat_control",
            control_connection_id=CONTROL,
        ),
        owner_entity=EntityId("entity_x"),
    )
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.STATUS,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_status",
        received_at=now,
    )
    return (
        OwnerCommandHandler(ApprovalService(store), services).handle(owner_ctx, command, now).reply
    )


def problem_lines(reply: str) -> list[str]:
    """The `Problems:` lines `/status` puts under a source that needs attention."""
    return [line.strip() for line in reply.splitlines() if line.strip().startswith("Problems:")]


def test_status_shows_the_quarantine_count_and_the_oldest_gap_only_for_that_source(
    store: Store,
) -> None:
    register(store, CLEAN)
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)

    reply = status_reply(store, T3)  # three days and two hours after T0, T1 + 3 d

    (quarantined,) = problem_lines(reply)  # one source has a problem line, the clean one none
    assert "1 quarantined" in quarantined
    assert "oldest gap 3 d" in quarantined
    assert reply.count("needs attention") == 1
    for leak in (MARKER, "msg_a", "a changed"):
        assert leak not in reply


def test_status_drops_the_gap_text_once_the_quarantine_is_released(store: Store) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    healthy = complete(store, ("msg_a", "a, edited", "2"), final="tok-3", at=T2)
    store.sync.publish_batch(ctx_for(), healthy.batch_id, T2)

    reply = status_reply(store, T3)

    assert "quarantined" not in reply and "gap" not in reply


# --- schema ------------------------------------------------------------------------------------


def test_the_schema_refuses_an_unknown_reason_and_a_second_row_for_one_revision(
    store: Store,
) -> None:
    stamp = "2026-10-26T08:00:00.000000Z"

    def insert(reason: str) -> None:
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO sync_quarantine (owner_id, connection_id, connection_generation,"
                " batch_id, query_fingerprint, provider_id, revision, reason, error_category,"
                " first_seen_at, last_seen_at, times_seen)"
                " VALUES (?, ?, 1, 'batch_x', ?, 'msg_z', '1', ?, 'invalid_input', ?, ?, 1)",
                (OWNER, CONN, FP, reason, stamp, stamp),
            )

    with pytest.raises(sqlite3.IntegrityError):
        insert("because_i_said_so")
    insert("invalid_item")
    with pytest.raises(sqlite3.IntegrityError):
        insert("over_size")  # same (owner, connection, provider id, revision)


# --- review round: release rules ---------------------------------------------------------------


def test_a_healthy_revision_after_the_poison_in_one_batch_does_not_release_it(
    store: Store,
) -> None:
    seed(store)
    batch = complete(
        store,
        ("msg_a", f"a changed {MARKER}"),  # revision 1 again: refused
        ("msg_a", "a, edited", "2"),  # a healthy revision of the same object, after it
        final="tok-2",
        at=T1,
    )
    store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    (row,) = quarantine(store)
    assert row.revision == "1" and row.released_at is None  # the batch itself shows a live gap
    assert "1 quarantined" in status_reply(store, T3)


@pytest.mark.parametrize("text", [f"a changed {MARKER}", "a changed in another way"])
def test_a_re_sighting_after_release_reopens_the_gap_and_status_shows_it(
    store: Store, text: str
) -> None:
    seed(store)
    store.sync.publish_batch(ctx_for(), poison_batch(store).batch_id, T1)
    healthy = complete(store, ("msg_a", "a, edited", "2"), final="tok-3", at=T2)
    store.sync.publish_batch(ctx_for(), healthy.batch_id, T2)
    assert quarantine(store)[0].released_at == T2
    assert "quarantined" not in status_reply(store, T3)

    again = complete(store, ("msg_a", text), final="tok-4", at=T3)  # the old poison, redelivered
    store.sync.publish_batch(ctx_for(), again.batch_id, T3)

    (row,) = quarantine(store)
    assert row.released_at is None
    assert (row.times_seen, row.last_seen_at) == (2, T3)
    assert row.content_hash == content_hash(text)  # the latest sighting's hash
    assert "1 quarantined, oldest gap" in status_reply(store, T3)


def test_a_revision_that_later_publishes_cleanly_closes_its_own_rejected_gap(
    store: Store,
) -> None:
    rejected = (
        RejectedItem(provider_id="msg_o", revision="1", reason=QuarantineReason.INVALID_ITEM),
    )
    first = complete(store, ("msg_b", "b"), final="tok-1", at=T0, rejected=rejected)
    store.sync.publish_batch(ctx_for(), first.batch_id, T0)
    assert quarantine(store)[0].released_at is None

    healthy = complete(store, ("msg_o", "o, usable this time"), final="tok-2", at=T1)
    store.sync.publish_batch(ctx_for(), healthy.batch_id, T1)

    (row,) = quarantine(store)
    assert (row.provider_id, row.revision, row.released_at) == ("msg_o", "1", T1)


def test_the_same_revision_twice_in_one_batch_is_two_sightings_and_one_row(store: Store) -> None:
    seed(store)
    batch = complete(store, ("msg_a", "x one"), ("msg_a", "x two"), final="tok-2", at=T1)

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert receipt.quarantined_count == 1  # rows, not sightings
    (row,) = quarantine(store)
    assert row.times_seen == 2  # one increment per sighting, documented on `_quarantine_in`
    assert row.content_hash == content_hash("x two")


# --- review round: the circuit breaker ----------------------------------------------------------


def seed_many(store: Store, count: int) -> None:
    batch = complete(
        store, *[(f"msg_p{n:02d}", f"p{n}") for n in range(count)], final="tok-1", at=T0
    )
    store.sync.publish_batch(ctx_for(), batch.batch_id, T0)


def mixed_batch(store: Store, poison: int, total: int) -> SyncBatch:
    specs = [(f"msg_p{n:02d}", f"p{n} changed") for n in range(poison)]
    specs += [(f"msg_g{n:03d}", f"g{n}") for n in range(total - poison)]
    return complete(store, *specs, final="tok-2", at=T1)


def test_a_few_poison_items_among_many_good_ones_still_publish(store: Store) -> None:
    seed_many(store, 6)
    batch = mixed_batch(store, poison=6, total=100)  # at the minimum count, far below a quarter

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert (receipt.events_new, receipt.quarantined_count) == (94, 6)


def test_adapter_rejects_never_trip_the_breaker_however_large_their_share(store: Store) -> None:
    """D3.20b: six items the adapter could not use among fourteen good ones is over a quarter of
    the staged events, and used to stop the publication of the fourteen for good."""
    rejected = tuple(
        RejectedItem(provider_id=f"msg_r{n}", revision="1", reason=QuarantineReason.INVALID_ITEM)
        for n in range(6)
    )
    batch = complete(
        store,
        *[(f"msg_g{n:02d}", f"g{n}") for n in range(14)],
        final="tok-1",
        at=T0,
        rejected=rejected,
    )

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T0)

    assert (receipt.events_new, receipt.quarantined_count) == (14, 6)
    assert len(quarantine(store)) == 6  # still visible as open rows


def test_adapter_rejects_do_not_hide_a_store_refusal_from_the_breaker(store: Store) -> None:
    """The breaker still counts what the store itself refuses, whatever the adapter set aside."""
    seed_many(store, 5)
    rejected = tuple(
        RejectedItem(provider_id=f"msg_r{n}", revision="1", reason=QuarantineReason.INVALID_ITEM)
        for n in range(3)
    )
    specs = [(f"msg_p{n:02d}", f"p{n} changed") for n in range(5)]
    specs += [(f"msg_g{n:02d}", f"g{n}") for n in range(14)]
    batch = complete(store, *specs, final="tok-2", at=T1, rejected=rejected)

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert "too many refused items" in str(err.value)


def test_a_quarter_of_the_batch_refused_stops_the_publication(store: Store) -> None:
    seed_many(store, 5)
    batch = mixed_batch(store, poison=5, total=19)  # 5 of 19 is over a quarter

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert err.value.category is ErrorCategory.INVALID_INPUT
    assert "too many refused items" in str(err.value)
    assert len(provider_ids(store)) == 5 and quarantine(store) == ()  # all rolled back
    cursor = store.sync.get_cursor(ctx_for(), CONN, FP)
    assert cursor is not None and cursor.version == 1


def test_the_absolute_threshold_stops_a_publication_even_in_a_large_batch(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pa.db.sync.QUARANTINE_BREAKER_MAX", 2)
    seed_many(store, 3)
    batch = mixed_batch(store, poison=3, total=100)  # under the minimum count and the share

    with pytest.raises(PaError) as err:
        store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert err.value.category is ErrorCategory.INVALID_INPUT
    assert quarantine(store) == ()


@pytest.mark.anyio
async def test_a_mass_refusal_publishes_nothing_and_shows_as_a_failing_sync(store: Store) -> None:
    runner = SyncRunner(store.sync, store.jobs)
    originals = tuple(FakeItem(f"m{n:02d}", f"text {n}") for n in range(20))
    healthy = FakeProvider({None: FakePage(originals, final_token="tok-1")})
    await runner.run_once(ctx_for(), healthy, CONN, T0)
    rewritten = FakeProvider(
        {
            None: FakePage(
                tuple(FakeItem(i.provider_id, i.text + " changed") for i in originals),
                final_token="tok-2",
            )
        }
    )

    with pytest.raises(PaError) as err:  # twenty of twenty conflict: a fault, not twenty poisons
        await runner.run_once(ctx_for(), rewritten, CONN, T1)

    assert err.value.category is ErrorCategory.INVALID_INPUT
    cursor = store.sync.get_cursor(ctx_for(), CONN, healthy.query_fingerprint())
    assert cursor is not None and (cursor.version, cursor.token) == (1, "tok-1")
    assert len(provider_ids(store)) == 20 and quarantine(store) == ()
    state = store.sync.get_sync_state(ctx_for(), CONN, healthy.query_fingerprint())
    assert state is not None
    assert (state.consecutive_failures, state.last_failure_category) == (
        1,
        ErrorCategory.INVALID_INPUT,
    )
    assert "sync failing (that was not valid, x1)" in status_reply(store, T2)


# --- review round: the rejected-item path -------------------------------------------------------


def test_a_rejected_item_for_an_erased_identity_leaves_no_row(tmp_path: Path) -> None:
    manifest = DeletionManifest(tmp_path / "manifest.jsonl", bytes.fromhex("11" * 32))
    with open_store(tmp_path / "manifest.db", deletion_manifest=manifest) as store:
        register(store, CONN)
        manifest.record_event_erased(OWNER, CONN, "msg_gone", "1", T0)
        rejected = (
            RejectedItem(
                provider_id="msg_gone", revision="1", reason=QuarantineReason.INVALID_ITEM
            ),
            RejectedItem(
                provider_id="msg_live", revision="1", reason=QuarantineReason.INVALID_ITEM
            ),
        )

        batch = complete(store, ("msg_b", "b"), final="tok-1", at=T0, rejected=rejected)

        assert store.sync.suppressed_count(batch.batch_id) == 1
        assert [row.provider_id for row in quarantine(store)] == ["msg_live"]


def test_a_rejected_item_is_matched_to_an_erased_object_whatever_its_revision(
    tmp_path: Path,
) -> None:
    """D3.20b: an adapter's reject carries a revision it made up, so the manifest's per-revision
    line can never match it; the object line does."""
    manifest = DeletionManifest(tmp_path / "object.jsonl", bytes.fromhex("22" * 32))
    with open_store(tmp_path / "object.db", deletion_manifest=manifest) as store:
        register(store, CONN)
        manifest.record_event_erased(OWNER, CONN, "chat/m1", "msg:abc", T0)
        rejected = (
            RejectedItem(
                provider_id="chat/m1", revision="rejected:9", reason=QuarantineReason.INVALID_ITEM
            ),
            RejectedItem(
                provider_id="chat/m2", revision="rejected:10", reason=QuarantineReason.INVALID_ITEM
            ),
        )

        batch = complete(store, ("msg_b", "b"), final="tok-1", at=T0, rejected=rejected)

        assert store.sync.suppressed_count(batch.batch_id) == 1
        assert [row.provider_id for row in quarantine(store)] == ["chat/m2"]


def test_a_rejected_item_cannot_use_the_owner_command_prefix(store: Store) -> None:
    rejected = (
        RejectedItem(
            provider_id=f"{OWNER_COMMAND_PROVIDER_PREFIX}x",
            revision="1",
            reason=QuarantineReason.INVALID_ITEM,
        ),
    )
    with pytest.raises(PaError) as err:
        complete(store, ("msg_b", "b"), final="tok-1", at=T0, rejected=rejected)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED
    assert quarantine(store) == ()


def test_the_rejected_item_cap_is_budget_exhausted_and_rolls_the_new_rows_back(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pa.db.sync.SYNC_BATCH_MAX_ITEMS", 2)
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, T0)
    rejected = tuple(
        RejectedItem(provider_id=f"msg_r{n}", revision="1", reason=QuarantineReason.INVALID_ITEM)
        for n in range(3)
    )

    with pytest.raises(PaError) as err:
        store.sync.stage_page(
            ctx_for(),
            batch.batch_id,
            ProviderPage(items=(), final_token="tok-1", rejected=rejected),
            T0,
            requested_page=None,
        )

    assert err.value.category is ErrorCategory.BUDGET_EXHAUSTED
    assert quarantine(store) == ()  # the failed transaction took the new rows with it
    ended = store.sync.get_batch(ctx_for(), batch.batch_id)
    assert ended is not None and ended.state is BatchState.ABANDONED


# --- review round: what the savepoint is really for ---------------------------------------------


def tamper_body(store: Store, ordinal: int, text: str) -> None:
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE sync_staged_events SET body = ? WHERE ordinal = ?",
            (text, ordinal),
        )


def test_a_body_that_does_not_match_its_hash_is_an_invalid_item_not_a_conflict(
    store: Store,
) -> None:
    seed(store)
    batch = complete(store, ("msg_b", "b"), ("msg_a", "a changed"), final="tok-2", at=T1)
    tamper_body(store, 1, "text that is not what was hashed")  # also a clash with stored msg_a

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert (receipt.events_new, receipt.quarantined_count) == (1, 1)
    (row,) = quarantine(store)
    assert row.provider_id == "msg_a" and row.reason is QuarantineReason.INVALID_ITEM


def test_a_reused_event_id_quarantines_the_loser_and_leaves_none_of_its_text(
    store: Store,
) -> None:
    batch = store.sync.begin_batch(ctx_for(), CONN, FP, T0)
    first = items(batch, ("msg_p", "text one"))[0]
    second = items(batch, ("msg_q", f"text two {MARKER}"))[0]
    second = second.model_copy(
        update={"event": second.event.model_copy(update={"event_id": first.event.event_id})}
    )
    staged = store.sync.stage_page(
        ctx_for(),
        batch.batch_id,
        ProviderPage(items=(first, second), final_token="tok-1"),
        T0,
        requested_page=None,
    )

    receipt = store.sync.publish_batch(ctx_for(), staged.batch_id, T0)

    assert (receipt.events_new, receipt.quarantined_count) == (1, 1)
    (row,) = quarantine(store)
    assert (row.provider_id, row.reason) == ("msg_q", QuarantineReason.INVALID_ITEM)
    # The body row was inserted before the event insert failed: the savepoint took it back.
    assert MARKER not in dump_text(store, "source_bodies")
    with store.db.reader() as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM source_bodies WHERE content_hash = ?",
            (content_hash(f"text two {MARKER}"),),
        ).fetchone()[0]
    assert left == 0


# --- review round: /status for a failing source -------------------------------------------------


@pytest.mark.anyio
async def test_status_shows_a_failing_source_and_nothing_extra_for_a_healthy_one(
    store: Store,
) -> None:
    register(store, CLEAN)
    runner = SyncRunner(store.sync, store.jobs)
    broken = FakeProvider({}, fail_with=ConnectionError(f"provider echoed {MARKER}"))
    for minutes in (0, 10):
        with pytest.raises(PaError):
            await runner.run_once(ctx_for(), broken, CONN, T0 + timedelta(minutes=minutes))
    await runner.run_once(
        ctx_for(),
        FakeProvider({None: FakePage((FakeItem("m1", "first"),), final_token="tok-1")}),
        CLEAN,
        T0,
    )

    reply = status_reply(store, T2)

    (failing,) = problem_lines(reply)
    assert failing.endswith("sync failing (I cannot reach the service right now, x2)")
    assert reply.count("needs attention") == 1  # the healthy source shows nothing extra
    assert MARKER not in reply


# --- D3.20b: a coverage gap and an unapplied delete are not poison items -------------------------


def reject_page(store: Store, *rejected: RejectedItem, at: datetime = T0) -> None:
    batch = complete(store, ("msg_ok", "ok"), final="tok-1", at=at, rejected=rejected)
    store.sync.publish_batch(ctx_for(), batch.batch_id, at)


def source_line(store: Store) -> str:
    """The one source's problems, as the owner reads them."""
    (line,) = problem_lines(status_reply(store, T1))
    return line


def test_status_names_a_rebuild_cap_gap_apart_from_poison_counts(store: Store) -> None:
    reject_page(
        store,
        RejectedItem(
            provider_id=f"{COVERAGE_GAP_PREFIX}rebuild-cap",
            revision="rebuild-cap",
            reason=QuarantineReason.OVER_SIZE,
        ),
    )
    line = source_line(store)
    assert "older mail not ingested (rebuild cap reached)" in line
    assert "quarantined" not in line and "delete" not in line  # it is not a poison item


def test_status_says_a_delete_could_not_be_applied(store: Store) -> None:
    reject_page(
        store,
        RejectedItem(
            provider_id="evt_cancelled",
            revision=f"{DELETE_REJECT_PREFIX}etag-9",
            reason=QuarantineReason.INVALID_ITEM,
        ),
    )
    line = source_line(store)
    assert "1 delete not applied" in line and "quarantined" not in line


def test_status_counts_poison_apart_from_gaps_and_deletes(store: Store) -> None:
    reject_page(
        store,
        RejectedItem(provider_id="msg_bad", revision="1", reason=QuarantineReason.INVALID_ITEM),
        RejectedItem(
            provider_id=f"{COVERAGE_GAP_PREFIX}rebuild-cap",
            revision="rebuild-cap",
            reason=QuarantineReason.OVER_SIZE,
        ),
        RejectedItem(
            provider_id="msg_gone",
            revision=f"{DELETE_REJECT_PREFIX}7",
            reason=QuarantineReason.INVALID_ITEM,
        ),
    )
    line = source_line(store)
    assert "1 quarantined, oldest gap" in line  # only the real poison item
    assert "1 delete not applied" in line
    assert "older mail not ingested (rebuild cap reached)" in line


def test_a_rebuild_with_changed_extracted_text_does_not_trip_the_breaker(store: Store) -> None:
    """Audit4-1: an extractor change makes a Gmail rebuild present new text under the stored
    revision "1" for most of the window. Those conflicts are quarantined once and the cursor
    advances, so the source does not stay rebuild_required for good."""
    seed_many(store, 60)  # over QUARANTINE_BREAKER_MAX and over a quarter of the batch
    store.sync.mark_rebuild_required(ctx_for(), CONN, FP, T1, base_version=1)
    batch = mixed_batch(store, poison=60, total=70)
    assert batch.mode is SyncMode.REBUILD

    receipt = store.sync.publish_batch(ctx_for(), batch.batch_id, T1)

    assert (receipt.events_new, receipt.quarantined_count) == (10, 60)
    cursor = store.sync.get_cursor(ctx_for(), CONN, FP)
    assert cursor is not None and cursor.coverage is CursorCoverage.COMPLETE
