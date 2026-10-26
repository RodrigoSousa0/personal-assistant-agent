"""D2.3 acceptance 1-9 and 13: migration, intake, identity, owner scope, atomic writes, times.

Synthetic data only. Each test names the brief's acceptance item it proves.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash, stable_key
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    JobKind,
    JobState,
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
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect
from pa.db.repositories import EventRepository, body_ref_for
from pa.db.store import Store, open_store

OWNER_A = OwnerId("owner_a")
OWNER_B = OwnerId("owner_b")
CHAT = ConnectionId("conn_chat")
T0 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)
CANONICAL_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")


def ctx(owner: OwnerId = OWNER_A) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def add_connection(
    store: Store,
    owner: OwnerId = OWNER_A,
    connection_id: ConnectionId = CHAT,
    generation: int = 1,
) -> Connection:
    connection = Connection(
        connection_id=connection_id,
        owner_id=owner,
        provider="chat_fixture",
        provider_principal="principal_1",
        state=ConnectionState.ACTIVE,
        generation=generation,
    )
    store.connections.register_connection(ctx(owner), connection, T0)
    return connection


def make_event(
    provider_id: str = "msg_1",
    revision: str = "1",
    *,
    owner: OwnerId = OWNER_A,
    connection_id: ConnectionId = CHAT,
    generation: int = 1,
    body: str | None = None,
    observed_at: datetime = T0,
    event_id: str | None = None,
    source_created_at: datetime | None = None,
    anchor_zone: str | None = "Europe/Brussels",
) -> tuple[SourceEvent, str]:
    text = body if body is not None else f"synthetic text for {provider_id} revision {revision}"
    event = SourceEvent(
        event_id=EventId(event_id or f"evt_{provider_id}_{revision}_{observed_at.timestamp()}"),
        owner_id=owner,
        connection_id=connection_id,
        connection_generation=generation,
        provider_id=provider_id,
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_1",
        resource_id="thread_1",
        source_created_at=source_created_at,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=observed_at,
            zone=anchor_zone,
        ),
        observed_at=observed_at,
        content_hash=content_hash(text),
    )
    return event, text


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db")
    add_connection(opened)
    yield opened
    opened.close()


def count(store: Store, table: str) -> int:
    # Table names come from this file's literals, never from input.
    with store.db.reader() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - table names come from a fixed tuple in this test


# --- 1. Migration -------------------------------------------------------------------------------


def test_migration_applies_to_empty_database_and_reopening_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "pa.db"
    first = open_store(path)
    with first.db.reader() as conn:
        rows = conn.execute("SELECT version, applied_at FROM schema_version").fetchall()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    first.close()
    assert [r["version"] for r in rows] == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert {
        "schema_version",
        "owners",
        "connections",
        "source_bodies",
        "source_events",
        "jobs",
        "job_watermarks",
    } <= tables

    second = open_store(path)
    with second.db.reader() as conn:
        again = conn.execute("SELECT version, applied_at FROM schema_version").fetchall()
    second.close()
    assert [tuple(r) for r in again] == [tuple(r) for r in rows]


def test_newer_schema_is_refused_before_any_read_or_write(tmp_path: Path) -> None:
    path = tmp_path / "pa.db"
    open_store(path).close()
    raw = sqlite3.connect(path)
    raw.execute("INSERT INTO schema_version VALUES (99, '2026-10-22T09:00:00.000000Z')")
    raw.commit()
    raw.close()
    before = path.read_bytes()

    with pytest.raises(PaError) as refused:
        open_store(path)
    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert "99" in str(refused.value)

    # The low-level connect used for readers refuses too, and nothing was modified.
    with pytest.raises(PaError):
        connect(path)
    assert path.read_bytes() == before


def test_newer_schema_is_refused_before_switching_the_file_to_wal(tmp_path: Path) -> None:
    # A rollback-journal file: if connect() set WAL before checking the version, the header's
    # write/read format bytes (offsets 18-19) would change from 1 to 2.
    path = tmp_path / "newer.db"
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA journal_mode = DELETE")
    raw.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT)")
    raw.execute("INSERT INTO schema_version VALUES (99, '2026-10-22T09:00:00.000000Z')")
    raw.commit()
    raw.close()
    before = path.read_bytes()
    assert before[18:20] == bytes([1, 1])

    with pytest.raises(PaError):
        connect(path)
    assert path.read_bytes() == before


def test_reused_event_id_with_another_identity_is_a_typed_error(store: Store) -> None:
    first, body = make_event("msg_1", event_id="evt_shared")
    store.events.record_source_event(ctx(), first, body)
    clash, clash_body = make_event("msg_2", event_id="evt_shared")
    with pytest.raises(PaError) as caught:
        store.events.record_source_event(ctx(), clash, clash_body)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_check_constraints_match_the_core_vocabularies(store: Store) -> None:
    from pa.core.models import ConnectionState, EventKind, RetentionState, RevisionAuthority

    with store.db.reader() as conn:
        schema = " ".join(r[0] for r in conn.execute("SELECT sql FROM sqlite_master") if r[0])
    for enum in (
        ConnectionState,
        JobState,
        JobKind,
        EventKind,
        RevisionAuthority,
        RetentionState,
    ):
        for member in enum:
            assert f"'{member.value}'" in schema, f"{enum.__name__}.{member.name} not in schema"
    for stale in ("'queued'", "'running'"):
        assert stale not in schema

    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state = 'sleeping' WHERE connection_id = ?", (str(CHAT),)
        )


# --- 2. Connection settings and foreign keys ----------------------------------------------------


def test_every_connection_has_foreign_keys_on_and_the_database_is_wal(store: Store) -> None:
    with store.writer.transaction() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0
    with store.db.reader() as reader:
        assert reader.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("DELETE FROM jobs")  # readers cannot write
    extra = connect(store.db.path)
    try:
        assert extra.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        extra.close()


def test_job_for_a_missing_event_breaks_a_foreign_key(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, source_event_id, run_at,"
            " state, created_at) VALUES ('job_x', ?, 'triage_source_event', 'k', 'evt_missing',"
            " '2026-10-22T09:00:00.000000Z', 'pending', '2026-10-22T09:00:00.000000Z')",
            (str(OWNER_A),),
        )
    assert count(store, "jobs") == 0


def test_event_cannot_point_at_another_owners_connection(store: Store) -> None:
    store.connections.register_connection(
        ctx(OWNER_B),
        Connection(
            connection_id=ConnectionId("conn_b"),
            owner_id=OWNER_B,
            provider="chat_fixture",
            provider_principal="principal_b",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    event, body = make_event(owner=OWNER_B, connection_id=CHAT)  # A's connection, B's owner
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(OWNER_B), event, body)
    assert err.value.category is ErrorCategory.INVALID_INPUT  # not revealed as "A's connection"


# --- 3. Duplicate delivery ----------------------------------------------------------------------


def test_duplicate_delivery_is_one_event_and_one_job(store: Store) -> None:
    first, body = make_event(event_id="evt_first", observed_at=T0)
    again, _ = make_event(event_id="evt_second", observed_at=T0 + timedelta(minutes=5))

    assert store.events.record_source_event(ctx(), first, body) is True
    assert store.events.record_source_event(ctx(), again, body) is False

    assert count(store, "source_events") == 1
    assert count(store, "source_bodies") == 1
    stored = store.events.get_event(ctx(), first.event_id)
    assert stored is not None
    assert stored.event_id == "evt_first"
    assert stored.observed_at == T0  # the first observation wins

    jobs = store.jobs.materialize_jobs(ctx(), T0)
    assert len(jobs) == 1
    assert store.jobs.materialize_jobs(ctx(), T0) == ()
    (job,) = store.jobs.list_jobs(ctx())
    assert job.source_event_id == "evt_first"
    assert job.dedupe_key == stable_key(JobKind.TRIAGE_SOURCE_EVENT, OWNER_A, CHAT, "msg_1", "1")
    assert job.connection_generation == 1
    assert job.state is JobState.PENDING


# --- 4. Same identity, different content --------------------------------------------------------


def test_same_identity_with_different_content_is_rejected_and_changes_nothing(
    store: Store,
) -> None:
    original, body = make_event(body="original synthetic text")
    store.events.record_source_event(ctx(), original, body)
    changed, other_body = make_event(body="silently edited synthetic text", event_id="evt_other")

    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(), changed, other_body)
    assert err.value.category is ErrorCategory.INVALID_INPUT

    stored = store.events.get_event(ctx(), original.event_id)
    assert stored == original.model_copy(
        update={"body_ref": body_ref_for(OWNER_A, original.content_hash)}
    )
    assert store.events.get_body(ctx(), original.event_id) == "original synthetic text"
    assert count(store, "source_events") == 1
    assert count(store, "source_bodies") == 1  # the rejected body was not stored either


def test_body_must_match_the_event_content_hash(store: Store) -> None:
    event, _ = make_event(body="what the hash covers")
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(), event, "some other text")
    assert err.value.category is ErrorCategory.INVALID_INPUT
    assert count(store, "source_events") == 0
    assert count(store, "source_bodies") == 0


# --- 5. New revision ----------------------------------------------------------------------------


def test_an_edit_is_a_new_event_with_its_own_job(store: Store) -> None:
    v1, body1 = make_event("msg_1", "1")
    v2, body2 = make_event("msg_1", "2", body="edited synthetic text")
    assert store.events.record_source_event(ctx(), v1, body1) is True
    assert store.events.record_source_event(ctx(), v2, body2) is True

    jobs = store.jobs.materialize_jobs(ctx(), T0)
    assert len(jobs) == 2
    assert len({j.dedupe_key for j in jobs}) == 2
    assert {j.source_event_id for j in jobs} == {v1.event_id, v2.event_id}
    assert count(store, "source_events") == 2


# --- 6. Wrong owner -----------------------------------------------------------------------------


def test_recording_an_event_for_another_owner_is_denied(store: Store) -> None:
    store.connections.register_connection(
        ctx(OWNER_B),
        Connection(
            connection_id=ConnectionId("conn_b"),
            owner_id=OWNER_B,
            provider="chat_fixture",
            provider_principal="principal_b",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    event_for_a, body = make_event(owner=OWNER_A)
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(OWNER_B), event_for_a, body)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(store, "source_events") == 0


def test_one_owner_cannot_read_another_owners_events_or_jobs(store: Store) -> None:
    event, body = make_event()
    store.events.record_source_event(ctx(), event, body)
    (job,) = store.jobs.materialize_jobs(ctx(), T0)

    b = ctx(OWNER_B)
    assert store.events.get_event(b, event.event_id) is None
    assert store.events.find_event(b, CHAT, "msg_1", "1") is None
    assert store.events.list_events(b) == ()
    assert store.events.get_body(b, event.event_id) is None
    assert store.jobs.get_job(b, job.job_id) is None
    assert store.jobs.list_jobs(b) == ()
    assert store.connections.get_connection(b, CHAT) is None
    assert store.jobs.lease_next(b, "worker_b", T0, timedelta(minutes=1)) is None
    assert store.jobs.materialize_jobs(b, T0) == ()
    # ...and owner A still sees everything.
    seen = store.events.get_event(ctx(), event.event_id)
    assert seen is not None
    assert seen.event_id == event.event_id
    assert store.jobs.get_job(ctx(), job.job_id) == job


def test_bodies_are_never_shared_across_owners(store: Store) -> None:
    add_connection(store, OWNER_B, ConnectionId("conn_b"))
    shared_text = "the same synthetic words"
    a, body = make_event(body=shared_text)
    b, _ = make_event(
        owner=OWNER_B, connection_id=ConnectionId("conn_b"), body=shared_text, event_id="evt_b"
    )
    store.events.record_source_event(ctx(), a, body)
    store.events.record_source_event(ctx(OWNER_B), b, body)
    assert count(store, "source_bodies") == 2
    assert store.events.get_body(ctx(OWNER_A), a.event_id) == shared_text
    assert store.events.get_body(ctx(OWNER_B), a.event_id) is None


# --- 7. Stale generation and paused connection (intake half; the queue half is in
#       test_job_queue.py) -------------------------------------------------------------------------


def test_event_with_an_old_generation_is_stale(store: Store) -> None:
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.ACTIVE, T0)
    current = store.connections.get_connection(ctx(), CHAT)
    assert current is not None
    assert current.generation == 3

    old, body = make_event(generation=1)
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(), old, body)
    assert err.value.category is ErrorCategory.STALE_REVISION
    assert count(store, "source_events") == 0

    fresh, body = make_event(generation=3)
    assert store.events.record_source_event(ctx(), fresh, body) is True


@pytest.mark.parametrize(
    "state", [ConnectionState.PAUSED, ConnectionState.REVOKED, ConnectionState.FORGOTTEN]
)
def test_event_for_a_connection_that_is_not_active_is_denied(
    store: Store, state: ConnectionState
) -> None:
    store.connections.set_connection_state(ctx(), CHAT, state, T0)
    paused = store.connections.get_connection(ctx(), CHAT)
    assert paused is not None
    event, body = make_event(generation=paused.generation)
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(), event, body)
    assert err.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(store, "source_events") == 0


def test_event_for_an_unknown_connection_is_invalid(store: Store) -> None:
    event, body = make_event(connection_id=ConnectionId("conn_missing"))
    with pytest.raises(PaError) as err:
        store.events.record_source_event(ctx(), event, body)
    assert err.value.category is ErrorCategory.INVALID_INPUT


# --- 8. Interrupted transactions ----------------------------------------------------------------


def test_exception_in_a_raw_write_transaction_leaves_no_rows(store: Store) -> None:
    with pytest.raises(RuntimeError, match="boom"), store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES ('owner_tx', ?)",
            ("2026-10-22T09:00:00.000000Z",),
        )
        assert conn.execute("SELECT COUNT(*) FROM owners").fetchone()[0] == 2  # visible inside
        raise RuntimeError("boom")
    assert count(store, "owners") == 1
    # The writer is usable afterwards: the lock was released and no transaction is left open.
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES ('owner_ok', ?)",
            ("2026-10-22T09:00:00.000000Z",),
        )
    assert count(store, "owners") == 2


def test_fault_between_body_and_event_insert_commits_neither(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    event, body = make_event()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected fault after the body insert")

    monkeypatch.setattr(EventRepository, "_insert_event_row", fail)
    with pytest.raises(RuntimeError, match="injected fault"):
        store.events.record_source_event(ctx(), event, body)
    assert count(store, "source_bodies") == 0
    assert count(store, "source_events") == 0

    monkeypatch.undo()
    assert store.events.record_source_event(ctx(), event, body) is True
    assert count(store, "source_bodies") == 1
    assert count(store, "source_events") == 1


# --- 9. No I/O inside a transaction -------------------------------------------------------------


def test_writer_rejects_a_coroutine_function(store: Store) -> None:
    async def slow_write(conn: sqlite3.Connection) -> None:
        conn.execute("SELECT 1")

    with pytest.raises(TypeError, match="coroutine"):
        _ = store.writer.run(slow_write)
    # A sync function that hands back an awaitable is refused too, and rolled back.
    import asyncio

    def sneaky(conn: sqlite3.Connection) -> Any:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES ('owner_s', ?)",
            ("2026-10-22T09:00:00.000000Z",),
        )
        return asyncio.sleep(0)

    with pytest.raises(TypeError, match="awaitable"):
        store.writer.run(sneaky)
    assert count(store, "owners") == 1


def test_writer_rejects_a_nested_transaction_and_stays_usable(store: Store) -> None:
    with (
        pytest.raises(RuntimeError, match="nested"),
        store.writer.transaction() as conn,
    ):
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES ('owner_n', ?)",
            ("2026-10-22T09:00:00.000000Z",),
        )
        with store.writer.transaction():
            pass
    assert count(store, "owners") == 1  # the outer transaction rolled back with the error

    # Repositories use the writer, so a repository call inside a transaction is nested too.
    event, body = make_event()
    with pytest.raises(RuntimeError, match="nested"), store.writer.transaction():
        store.events.record_source_event(ctx(), event, body)
    assert count(store, "source_events") == 0


def test_writes_from_several_threads_are_serialised(store: Store) -> None:
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for i in range(20):
                event, body = make_event(f"msg_{n}_{i}")
                store.events.record_source_event(ctx(), event, body)
        except BaseException as exc:  # collected so the main thread can fail the test
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert count(store, "source_events") == 80


# --- 13. Times ----------------------------------------------------------------------------------


def test_timestamps_round_trip_as_aware_utc_across_the_dst_change(store: Store) -> None:
    # 25 Oct 2026: Brussels falls back at 01:00Z. 00:30Z is 02:30 CEST and 01:30Z is 02:30 CET,
    # the same wall-clock text an hour apart; only the stored instant tells them apart.
    before = datetime(2026, 10, 25, 0, 30, 0, 123456, tzinfo=UTC)
    after = datetime(2026, 10, 25, 1, 30, 0, 654321, tzinfo=UTC)
    created = datetime(2026, 10, 25, 1, 29, 59, 999999, tzinfo=UTC)
    # Recorded out of order on purpose.
    for provider_id, when in (("msg_late", after), ("msg_early", before)):
        event, body = make_event(provider_id, observed_at=when, source_created_at=created)
        store.events.record_source_event(ctx(), event, body)

    early = store.events.find_event(ctx(), CHAT, "msg_early", "1")
    late = store.events.find_event(ctx(), CHAT, "msg_late", "1")
    assert early is not None
    assert late is not None
    assert early.observed_at == before
    assert late.observed_at == after
    assert early.observed_at.tzinfo is not None
    assert early.observed_at.utcoffset() == timedelta(0)
    assert early.source_created_at == created
    assert early.anchor.at == before
    assert early.anchor.zone == "Europe/Brussels"
    assert early.anchor.local_date() == datetime(2026, 10, 25, tzinfo=UTC).date()

    with store.db.reader() as conn:
        by_text = [
            r[0] for r in conn.execute("SELECT provider_id FROM source_events ORDER BY observed_at")
        ]
        texts = [r[0] for r in conn.execute("SELECT observed_at FROM source_events")]
        created_text = conn.execute("SELECT source_created_at FROM source_events").fetchone()[0]
    assert by_text == ["msg_early", "msg_late"]  # text order equals time order
    assert all(CANONICAL_TIME.match(t) for t in texts)
    assert sorted(texts) == ["2026-10-25T00:30:00.123456Z", "2026-10-25T01:30:00.654321Z"]
    assert created_text == "2026-10-25T01:29:59.999999Z"


def test_the_database_rejects_a_timestamp_in_another_spelling(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO owners (owner_id, created_at) VALUES ('owner_t', '2026-10-25 01:30:00')"
        )


def test_expected_state_makes_a_connection_change_a_compare_and_set(store: Store) -> None:
    # An owner's /resume read "paused"; a revoke landed before the write. The resume must not
    # overwrite it.
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.PAUSED, T0)
    store.connections.set_connection_state(ctx(), CHAT, ConnectionState.REVOKED, T0)
    before = store.connections.get_connection(ctx(), CHAT)
    with pytest.raises(PaError) as caught:
        store.connections.set_connection_state(
            ctx(), CHAT, ConnectionState.ACTIVE, T0, expected=ConnectionState.PAUSED
        )
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert store.connections.get_connection(ctx(), CHAT) == before
    # Without an expectation, trusted re-consent from revoked stays possible.
    resumed = store.connections.set_connection_state(ctx(), CHAT, ConnectionState.ACTIVE, T0)
    assert resumed.state is ConnectionState.ACTIVE


def test_the_owner_command_provider_prefix_is_reserved(store: Store) -> None:
    # A provider message must not be able to label itself an owner command: such events are
    # left out of search, so a forged prefix would hide source evidence.
    forged, body = make_event("owner_command:forged")
    with pytest.raises(PaError) as caught:
        store.events.record_source_event(ctx(), forged, body)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert store.events.list_events(ctx()) == ()
