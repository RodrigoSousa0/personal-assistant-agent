"""DR1a-2: `ObligationRepository` owns `obligations.origin` (migration 040).

`insert` writes it from `is_owner_authored`, and `update` refuses an evidence change that would
flip it, atomically (`AND origin = ?` next to the revision compare-and-set), with
`stale_revision` taking precedence over `invalid_input`. The owner's own verbs on their tasks
never trip the guard, and a triage window that would trip it ends as a failed run that is not
retried. Acceptance items 8-11 and the insert half of item 14 of the DR1a-2 brief; the migration's
half is in `test_migration_040.py`. Every fixture is synthetic.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    JobState,
    Obligation,
    ObligationKind,
    ObligationState,
    RevisionAuthority,
    RunStatus,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    is_owner_authored,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import connect
from pa.db.obligations import ObligationRepository, obligation_from_row, origin_of
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.ingest.publication import FactPublishingLinker
from pa.ingest.retraction import retract_object_in
from pa.ingest.triage_job import requeue_lost_call_windows, requeue_unfitted_windows
from pa.memory.identity import IdentityService
from pa.obligations.flight_tasks import create_flight_task
from pa.obligations.service import ObligationService
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    DUE,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    build_world,
)
from tests.integration.test_migration_040 import LOOKALIKES
from tests.integration.test_obligation_decisions import DecisionSession
from tests.integration.test_owner_commands import owner_ctx

TASK_TITLE = "Call the dentist"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def owner_task(w: World, message_id: str = "m_task_1") -> Obligation:
    return w.obligations.create_owner_authored(
        owner_ctx(),
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        message_id=message_id,
        title=TASK_TITLE,
        due=TimeWindow(
            end=DUE + timedelta(days=3), zone="Europe/Brussels", label="Friday", uncertain=False
        ),
        at=T0,
        now=T0,
    ).obligation


def stored(w: World, obligation_id: str) -> tuple[object, ...]:
    """The whole row, `origin` included."""
    with w.store.db.reader() as conn:
        row = conn.execute(
            "SELECT * FROM obligations WHERE obligation_id = ?", (obligation_id,)
        ).fetchone()
    return tuple(row)


def origin(w: World, obligation_id: str) -> str:
    with w.store.db.reader() as conn:
        return conn.execute(
            "SELECT origin FROM obligations WHERE obligation_id = ?", (obligation_id,)
        ).fetchone()[0]


def read(w: World, obligation_id: str) -> Obligation:
    with w.store.db.reader() as conn:
        row = conn.execute(
            "SELECT * FROM obligations WHERE obligation_id = ?", (obligation_id,)
        ).fetchone()
    return obligation_from_row(row)


def ref(provider_id: str, event: str = "evt_1") -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(event),
        revision="1",
        provider_id=provider_id,
        span_start=0,
        span_end=5,
        observed_at=T0,
    )


def bare(obligation_id: str, *refs: EvidenceRef) -> Obligation:
    """An obligation that only the repository writes: no events, jobs or links depend on it."""
    return Obligation(
        obligation_id=ObligationId(obligation_id),
        owner_id=OWNER,
        creation_key=content_hash(obligation_id),
        kind=ObligationKind.OTHER,
        title="Synthetic task",
        state=ObligationState.ACTIVE,
        due=TimeWindow(label="someday", uncertain=True),
        tentative=False,
        evidence=refs,
        revision=1,
        closure=CLOSURE_FOR_KIND[ObligationKind.OTHER],
        created_at=T0,
        updated_at=T0,
    )


def insert(w: World, obligation: Obligation) -> None:
    with w.store.writer.transaction() as conn:
        ObligationRepository.insert(conn, obligation, SOURCE_CONN, "chat_family")


def update(w: World, obligation: Obligation, expected_revision: int) -> None:
    with w.store.writer.transaction() as conn:
        ObligationRepository.update(conn, obligation, expected_revision)


OWNER_REF = ref("owner_command:task:aa")
CHAT_REF = ref("msg_1")


# --- item 8: the insert path ------------------------------------------------------------------


def test_an_owner_task_and_an_owner_flight_task_are_owner_and_an_extracted_one_is_source(
    w: World,
) -> None:
    task = owner_task(w)
    entity = IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner")
    flight = create_flight_task(
        w.store,
        w.clock,
        owner_ctx(),
        owner_entity=entity.entity_id,
        control_connection_id=CONTROL_CONN,
        control_chat_id=CONTROL_CHAT,
        message_id="m_flight_1",
        destination_code="LIS",
        day=date(2026, 12, 20),
        title="Find flights to Lisbon",
        at=T0,
    )
    assert flight.created and is_owner_authored(flight.obligation)
    assert origin(w, task.obligation_id) == "owner"
    assert origin(w, flight.obligation.obligation_id) == "owner"
    assert origin(w, w.obligation_id) == "source"  # extracted by `create_or_link`


@pytest.mark.parametrize("provider_id", LOOKALIKES)
def test_a_provider_id_that_imitates_the_owner_task_prefix_is_inserted_as_source(
    w: World, provider_id: str
) -> None:
    """Acceptance item 14: a third party cannot reach `origin = 'owner'` by a provider ID that
    looks like the prefix, with or without invisible characters."""
    insert(w, bare("obl_lookalike", ref(provider_id)))
    assert origin(w, "obl_lookalike") == "source"


@pytest.mark.parametrize(
    ("refs", "expected"),
    [
        ((OWNER_REF,), "owner"),
        ((OWNER_REF, ref("owner_command:task:bb", "evt_2")), "owner"),
        ((OWNER_REF, CHAT_REF), "source"),
        ((CHAT_REF, OWNER_REF), "source"),
        ((ref("owner_command:chat:m1"),), "source"),
    ],
)
def test_insert_takes_the_origin_from_the_evidence(
    w: World, refs: tuple[EvidenceRef, ...], expected: str
) -> None:
    insert(w, bare("obl_insert", *refs))
    assert origin(w, "obl_insert") == expected == origin_of(bare("x", *refs))


def test_a_raw_insert_without_the_column_is_source(w: World) -> None:
    """A known bypass outside production code: no caller passes `origin`, and the column's
    default is the cautious one."""
    with w.store.writer.transaction() as conn:
        _raw_insert(conn, "obl_raw", [OWNER_REF])
    assert origin(w, "obl_raw") == "source"


def _raw_insert(conn: sqlite3.Connection, obligation_id: str, refs: list[EvidenceRef]) -> None:
    conn.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
        " next_action, closure, receipt_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'chat_family', 'other', 'Synthetic task', 'active', 0, ?, ?, 1,"
        " NULL, 'owner_verified', NULL, ?, ?)",
        (
            obligation_id,
            OWNER,
            content_hash(obligation_id),
            SOURCE_CONN,
            json.dumps({"label": "someday", "uncertain": True}),
            json.dumps([r.model_dump(mode="json") for r in refs]),
            "2026-10-24T17:05:00.000000Z",
            "2026-10-24T17:05:00.000000Z",
        ),
    )


# --- item 9: the guard's precedence and atomicity ----------------------------------------------


def test_a_stale_revision_with_an_origin_flipping_change_is_stale_revision(w: World) -> None:
    insert(w, bare("obl_guarded", OWNER_REF))
    moved = read(w, "obl_guarded").model_copy(update={"tentative": True, "revision": 2})
    update(w, moved, 1)
    before = stored(w, "obl_guarded")
    flipped = moved.model_copy(update={"evidence": (OWNER_REF, CHAT_REF), "revision": 2})

    with pytest.raises(PaError) as caught:
        update(w, flipped, 1)

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert stored(w, "obl_guarded") == before


def test_adding_a_non_owner_reference_to_an_owner_task_is_invalid_input(w: World) -> None:
    task = owner_task(w)
    before = stored(w, task.obligation_id)
    flipped = task.model_copy(update={"evidence": (*task.evidence, CHAT_REF), "revision": 2})

    with pytest.raises(PaError) as caught:
        update(w, flipped, task.revision)

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert stored(w, task.obligation_id) == before


def test_a_source_rows_evidence_becoming_all_owner_task_events_is_invalid_input(
    w: World,
) -> None:
    extracted = read(w, w.obligation_id)
    before = stored(w, w.obligation_id)
    flipped = extracted.model_copy(update={"evidence": (OWNER_REF,), "revision": 2})

    with pytest.raises(PaError) as caught:
        update(w, flipped, extracted.revision)

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert stored(w, w.obligation_id) == before


class _Interleaved:
    """The repository's connection, with a second connection's write run just before the
    repository's `UPDATE obligations` reaches SQLite: the race window between whatever the
    caller read and the compare-and-set."""

    def __init__(self, conn: sqlite3.Connection, between: Callable[[], None]) -> None:
        self._conn = conn
        self._between: Callable[[], None] | None = between

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        if sql.startswith("UPDATE obligations") and self._between is not None:
            between, self._between = self._between, None
            between()
        return self._conn.execute(sql, params)


def _race(w: World, obligation: Obligation, expected: int, between: Callable[[], None]) -> PaError:
    """`update` on an autocommit connection, so a second connection can write in between."""
    first = connect(w.store.db.path)
    try:
        with pytest.raises(PaError) as caught:
            ObligationRepository.update(
                cast(sqlite3.Connection, _Interleaved(first, between)), obligation, expected
            )
        return caught.value
    finally:
        first.close()


def test_a_revision_that_moves_between_the_read_and_the_update_is_stale_revision(
    w: World,
) -> None:
    insert(w, bare("obl_race", OWNER_REF))
    read_first = read(w, "obl_race")

    def second_writer() -> None:
        second = connect(w.store.db.path)
        try:
            ObligationRepository.update(
                second, read_first.model_copy(update={"tentative": True, "revision": 2}), 1
            )
        finally:
            second.close()

    closing_it = read_first.model_copy(
        update={"state": ObligationState.WAITING_USER, "revision": 2}
    )
    error = _race(w, closing_it, 1, second_writer)

    assert error.category is ErrorCategory.STALE_REVISION
    after = read(w, "obl_race")
    assert (after.revision, after.tentative, after.state) == (2, True, ObligationState.ACTIVE)


def test_an_origin_that_changes_between_the_read_and_the_update_is_invalid_input(
    w: World,
) -> None:
    """The row is replaced (a DELETE and an INSERT, the bypass the write-once trigger cannot see)
    at the same revision with the other origin: the `UPDATE` carries `AND origin = ?`, so it
    writes nothing, and the re-read in the same call reports the mismatch."""
    insert(w, bare("obl_race", OWNER_REF))
    read_first = read(w, "obl_race")

    def second_writer() -> None:
        second = connect(w.store.db.path)
        try:
            second.execute("DELETE FROM obligations WHERE obligation_id = 'obl_race'")
            _raw_insert(second, "obl_race", [OWNER_REF])  # no `origin`: `source`
        finally:
            second.close()

    unchanged_evidence = read_first.model_copy(
        update={"state": ObligationState.WAITING_USER, "revision": 2}
    )
    error = _race(w, unchanged_evidence, 1, second_writer)

    assert error.category is ErrorCategory.INVALID_INPUT
    after = read(w, "obl_race")
    assert (after.revision, after.state, origin(w, "obl_race")) == (
        1,
        ObligationState.ACTIVE,
        "source",
    )


def test_a_stored_source_row_with_owner_task_evidence_hits_the_guard_on_its_next_update(
    w: World,
) -> None:
    """A raw fixture inserted after 040 without `origin`: its evidence says owner, its column says
    source, so the first update through the repository (here the owner's `/dismiss` path) is
    refused rather than silently keeping a mismatch."""
    with w.store.writer.transaction() as conn:
        _raw_insert(conn, "obl_raw", [OWNER_REF])
    before = stored(w, "obl_raw")

    with pytest.raises(PaError) as caught:
        w.obligations.dismiss_open_task(
            owner_ctx(), "obl_raw", expected_revision=1, now=w.clock.now()
        )

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert stored(w, "obl_raw") == before


# --- item 10: the owner's own verbs never trip the guard ---------------------------------------


def test_done_dismiss_and_snooze_on_an_owner_task_go_through(w: World) -> None:
    session = DecisionSession(w)
    done, dismissed, snoozed = (owner_task(w, f"m_task_{n}") for n in (1, 2, 3))

    assert session.run(f"/done {done.obligation_id}").executed is True
    assert session.run(f"/dismiss {dismissed.obligation_id}").executed is True
    assert session.run(f"/snooze {snoozed.obligation_id} tomorrow 9am").executed is True

    assert read(w, done.obligation_id).state is ObligationState.CLOSED
    assert read(w, dismissed.obligation_id).state is ObligationState.CANCELLED
    assert read(w, snoozed.obligation_id) == snoozed  # a snooze moves the reminder, not the task
    for task in (done, dismissed, snoozed):
        assert origin(w, task.obligation_id) == "owner"
        assert read(w, task.obligation_id).evidence == task.evidence


def test_a_retraction_flags_an_owner_task_without_tripping_the_guard(w: World) -> None:
    """`retraction._flag_obligations` moves an open task that cites a retracted revision to
    `waiting_user` through `ObligationRepository.update`; the evidence does not change, so the
    owner's task stays `owner`."""
    task = owner_task(w)
    cited = task.evidence[0]
    delete = SourceEvent(
        event_id=EventId("evt_ownertask_delete"),
        owner_id=OWNER,
        connection_id=CONTROL_CONN,
        connection_generation=1,
        provider_id=cited.provider_id,
        revision="2",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.DELETE,
        provider_principal="principal_1",
        resource_id=CONTROL_CHAT,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=T0 + timedelta(minutes=5),
            zone="Europe/Brussels",
        ),
        observed_at=T0 + timedelta(minutes=5),
        content_hash=content_hash(""),
    )
    with w.store.writer.transaction() as conn:
        w.store.events.record_owner_command_event(conn, owner_ctx(), delete, "")
        result = retract_object_in(conn, delete)

    assert result.flagged_obligation_ids == (task.obligation_id,)
    after = read(w, task.obligation_id)
    assert (after.state, after.revision, after.evidence) == (
        ObligationState.WAITING_USER,
        2,
        task.evidence,
    )
    assert origin(w, task.obligation_id) == "owner"


# --- item 11: a triage window that would trip the guard ---------------------------------------

TRIAGE_OWNER = OwnerId("owner_a")


def _triage_ctx(channel: TrustedChannel = TrustedChannel.FIXTURE) -> TrustedContext:
    return issue_trusted_context(TRIAGE_OWNER, channel, RuntimeMode.FIXTURE)


@pytest.fixture
def triage_store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "triage.db") as opened:
        opened.connections.register_connection(
            _triage_ctx(),
            Connection(
                owner_id=TRIAGE_OWNER,
                connection_id=ConnectionId("conn_owner_a"),
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield opened


OTHER_ANSWER = json.dumps(
    {
        "kind": "other",
        "commitment": "confirmed",
        "owner_must_act": True,
        "when_quote": None,
        "destination_quote": None,
        "origin_airport_quote": None,
        "title": "Synthetic task",
    }
)


@pytest.mark.anyio
@pytest.mark.parametrize("linker_kind", ["service", "publication"])
async def test_a_triage_window_whose_link_trips_the_guard_fails_once_and_is_not_requeued(
    triage_store: Store, linker_kind: str
) -> None:
    """The owner's task sits in a chat where a contact's undated message of the same kind is
    triaged: `decide` links the window to the one open candidate, the link would add the
    contact's message to the owner's task, and the guard refuses it. The run fails at stage
    `link` with `invalid_input` (the publishing linker is the linker, so its path is `link` too),
    the job fails, no link row is written, and neither a requeue nor a later drain retries it."""
    from tests.integration.test_triage_job import add, records, run

    store = triage_store
    task = (
        ObligationService(store)
        .create_owner_authored(
            _triage_ctx(TrustedChannel.OWNER_CHAT),
            connection_id=ConnectionId("conn_owner_a"),
            chat_id="chat_a",
            message_id="m_task",
            title=TASK_TITLE,
            due=TimeWindow(label="someday", uncertain=True),
            at=T0 - timedelta(minutes=5),
            now=T0 - timedelta(minutes=5),
        )
        .obligation
    )
    window = add(store, "Can you look into it?", handle="contact", chat="chat_a")
    linker = (
        ObligationService(store)
        if linker_kind == "service"
        else FactPublishingLinker(store, _clock(), "owner_handle")
    )

    jobs, _, calls = await run(store, [OTHER_ANSWER], linker=linker)

    assert len(calls) == 1 and len(jobs) == 1
    assert jobs[0].state is JobState.FAILED
    failed = records(store)[-1].outcome
    assert failed.status is RunStatus.FAILED and failed.failure_stage == "link"
    assert failed.failure is not None
    assert failed.failure.category is ErrorCategory.INVALID_INPUT
    with store.db.reader() as conn:
        links = conn.execute(
            "SELECT COUNT(*) FROM obligation_links WHERE window_id = ?", (window.window_id,)
        ).fetchone()[0]
        row = conn.execute(
            "SELECT revision, evidence_json, origin FROM obligations WHERE obligation_id = ?",
            (task.obligation_id,),
        ).fetchone()
    assert links == 0
    assert (row["revision"], row["origin"]) == (1, "owner")
    assert len(json.loads(row["evidence_json"])) == 1

    later = T0 + timedelta(hours=2)
    assert requeue_unfitted_windows(_triage_ctx(), store, later) == 0
    assert requeue_lost_call_windows(_triage_ctx(), store, later) == 0
    again, _, more_calls = await run(store, [OTHER_ANSWER], linker=linker)
    assert again == () and more_calls == []
    (job,) = [j for j in store.jobs.list_jobs(_triage_ctx()) if j.job_id == jobs[0].job_id]
    assert job.state is JobState.FAILED
    assert len(RunRepository(store.db).list_runs(_triage_ctx())) == len(records(store))


def _clock() -> Any:
    from pa.core.clock import VirtualClock

    return VirtualClock(T0 + timedelta(hours=1))
