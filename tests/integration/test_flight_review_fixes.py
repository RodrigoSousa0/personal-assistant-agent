"""D5.6f security-review fixes F2, F3, N1, N3 and N4 (F1 is `test_observed_isolation.py`).

F2  a read that stopped for a reason that may not last is not stored for good; the task is looked
    at again, and the stop is stored only on the last of a few reads; an index a forget emptied is
    rebuilt without a restart.
F3  nothing is read that could not be kept, and the reads per revision are bounded across restarts.
N1  the research phase embeds nothing: it needs no GPU, so it needs no model lock.
N3  the store work of the model phase and the start-up index pass run off the event loop.
N4  a task that can never be prepared is marked once, not retried every few minutes.
Synthetic data; time is virtual.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.ids import ConnectionId
from pa.core.models import ConnectionState, RetentionState
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, FakeEmbedder
from pa.obligations.service import ObligationService
from pa.ops import prepare as prepare_module
from pa.ops.config import RetrievalProfile
from pa.ops.prepare import MAX_RESEARCH_ATTEMPTS, PREPARE_PROMPT_VERSION
from pa.ops.runtime import run_in_thread
from pa.workflows.memory import WorkflowMemory
from pa.workflows.store import WorkflowStore
from tests.integration.d6_support import CONTROL_CONN
from tests.integration.test_flight_preparation import (
    START,
    Flight,
    flight_world,
    query,
    running,
    seed,
    worker_ctx,
)
from tests.integration.test_run_supervisor import OWNER
from tests.integration.workflow_support import workflow_a

pytestmark = pytest.mark.anyio

RETRY = timedelta(minutes=6)  # a little over UNSERVABLE_RETRY (five minutes)


def research_rows(flight: Flight) -> list[tuple[Any, ...]]:
    return query(
        flight.rig.db,
        "SELECT count(*) FROM source_events WHERE provider_id LIKE 'pa_research:%'",
    )


def attempts(flight: Flight) -> int:
    return query(
        flight.rig.db,
        "SELECT count(*) FROM runs WHERE prompt_version = ?"
        " AND failure_stage LIKE 'research-retry:%'",
        PREPARE_PROMPT_VERSION,
    )[0][0]


# --- F2: a stop that may not last is not stored for good ------------------------------------


async def test_a_browser_fault_is_not_stored_and_the_next_try_gives_options(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path)
    flight.replay.failures = [OSError("browser crashed")]
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.rig.vt.run_for(timedelta(minutes=2))
        assert research_rows(flight) == [(0,)] and flight.notices() == []  # nothing kept for good
        assert flight.model.calls == []
        await flight.rig.vt.run_for(RETRY)
        await flight.until_notices(1)
    assert flight.replay.runs == 2
    assert "Options (one-way; observed" in flight.notices()[0]  # and not a "blocked" notice
    assert attempts(flight) == 1


async def test_no_approved_workflow_yet_is_retried_and_options_follow_the_approval(
    tmp_path: Path,
) -> None:
    flight = await flight_world(tmp_path, approved=False)
    flight.add_task()
    async with running(flight.supervisor()):
        await flight.rig.vt.run_for(timedelta(minutes=2))
    assert research_rows(flight) == [(0,)] and flight.notices() == []
    with open_store(flight.rig.db) as store:  # the owner approves a workflow meanwhile
        workflows = WorkflowStore(store, flight.rig.vt.clock)
        stored = workflows.save_candidate(worker_cli(), workflow_a())
        workflows.approve(worker_cli(), "flights_a", 1, expected_hash=stored.payload_hash)
    flight.rig.vt.clock.advance(RETRY)
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    assert "Options (one-way; observed" in flight.notices()[0]
    assert flight.replay.runs == 1


def worker_cli() -> Any:
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context

    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


async def test_the_last_of_a_few_reads_is_stored_so_the_owner_hears_of_it(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path, approved=False)
    flight.add_task()
    for _ in range(MAX_RESEARCH_ATTEMPTS + 2):
        async with running(flight.supervisor()):
            await flight.rig.vt.run_for(RETRY)
        flight.rig.vt.clock.advance(RETRY)
    assert research_rows(flight) == [(2,)]  # stored on the last read
    assert flight.notices() and "preparation is blocked" in flight.notices()[0]
    assert attempts(flight) == MAX_RESEARCH_ATTEMPTS - 1  # the last read is the stored one
    assert len(flight.notices()) == 1


async def test_a_workflow_index_a_forget_emptied_is_rebuilt_without_a_restart(
    tmp_path: Path,
) -> None:
    flight = await flight_world(tmp_path)
    seed(flight.rig.db, ("conn_extra", "chat_fixture"), owner=OWNER)
    flight.add_task(message="m1")
    async with running(flight.supervisor()):
        await flight.until_notices(1)
        with open_store(flight.rig.db) as store:  # an unrelated connection is forgotten
            store.connections.set_connection_state(
                worker_ctx(), ConnectionId("conn_extra"), ConnectionState.FORGOTTEN, START
            )
            assert not WorkflowMemory(
                store, WorkflowStore(store, flight.rig.vt.clock), flight.rig.vt.clock
            ).indexed(worker_ctx())
        flight.rig.vt.clock.advance(timedelta(minutes=45))  # the cache is over as well
        flight.add_task(message="m2")
        await flight.until_notices(2)
    assert flight.replay.runs == 2
    assert "Options (one-way; observed" in flight.notices()[1]  # the replay rung found its workflow


# --- F3: nothing is read that could not be kept ----------------------------------------------


async def test_a_paused_connection_means_no_read_at_all(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path)
    flight.add_task()
    with open_store(flight.rig.db) as store:
        store.connections.set_connection_state(
            worker_ctx(), ConnectionId(str(CONTROL_CONN)), ConnectionState.PAUSED, START
        )
    supervisor = flight.supervisor()
    async with running(supervisor):
        await flight.rig.vt.run_for(timedelta(minutes=30))
        assert not supervisor.health.failing("prepare")
    assert flight.replay.runs == 0 and flight.notices() == [] and flight.model.calls == []


async def test_staged_events_that_were_erased_mean_no_read_at_all(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path)
    task = flight.add_task()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    assert flight.replay.runs == 1
    # A later revision of the same request is a new task; erase the staged events of a fresh
    # task that has not been prepared yet and see that no read is made for it.
    second = flight.add_task(message="m2")
    flight.rig.vt.clock.advance(timedelta(minutes=45))
    with open_store(flight.rig.db) as store:
        from pa.core.models import BrowserReadResult, BrowserStop, FlightSearch
        from pa.workflows.research import stage_research
        from tests.integration.test_flight_preparation import OUTBOUND

        search = FlightSearch(
            departure_airport="BRU", arrival_airport="LIS", outbound_date=OUTBOUND
        )
        stopped = BrowserReadResult(
            workflow="flights",
            stop=BrowserStop.SOURCE_UNAVAILABLE,
            observed_at=flight.rig.vt.clock.now(),
            explanation="Synthetic stop.",
        )
        staged = stage_research(
            store, worker_ctx(), second, search, stopped, flight.rig.vt.clock.now()
        )
        erase_event_body(store, worker_ctx(), staged.browser_event_id)
        row = store.events.get_event(worker_ctx(), staged.browser_event_id)
        assert row is not None and row.retention is RetentionState.ERASED
    assert task.obligation_id != second.obligation_id
    async with running(flight.supervisor()):
        await flight.rig.vt.run_for(timedelta(minutes=30))
    assert flight.replay.runs == 1  # the erased staging was seen before the browser opened


async def test_reads_per_revision_are_bounded_across_restarts(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path)
    flight.replay.failures = [OSError("down")] * 20
    flight.add_task()
    for _ in range(8):  # eight restarts, each long enough for a retry
        async with running(flight.supervisor()):
            await flight.rig.vt.run_for(RETRY)
        flight.rig.vt.clock.advance(RETRY)
    assert flight.replay.runs == MAX_RESEARCH_ATTEMPTS
    assert len(flight.notices()) == 1 and "preparation is blocked" in flight.notices()[0]


# --- N1: the research needs no GPU, so no model lock -----------------------------------------


class SpyEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__(dimension=64)
        self.lock_held_at_query: list[bool] = []
        self.supervisor: Any = None

    def embed_query(self, text: str) -> Any:
        if self.supervisor is not None:
            self.lock_held_at_query.append(self.supervisor.model_lock.locked())
        return super().embed_query(text)


async def test_the_research_phase_embeds_nothing_so_no_embedding_runs_outside_the_model_lock(
    tmp_path: Path,
) -> None:
    flight = await flight_world(tmp_path, retrieval_profile=RetrievalProfile.HYBRID)
    embedder = SpyEmbedder()
    clock = flight.rig.vt.clock
    flight.rig.parts.index = lambda store: ChunkIndex(
        store, DenseIndex(store, embedder, clock=clock), embed_on_index=False
    )
    flight.add_task()
    supervisor = flight.supervisor()
    embedder.supervisor = supervisor
    await supervisor.model_lock.acquire()  # the GPU is busy with another job
    async with running(supervisor):
        await flight.rig.vt.run_for(timedelta(minutes=5))
        assert flight.replay.runs == 1  # the read went ahead...
        assert embedder.lock_held_at_query == []  # ...with no query embedding at all
        supervisor.model_lock.release()
        await flight.until_notices(1)
    # What was embedded afterwards (the specialist's own search) ran under the model lock.
    assert embedder.lock_held_at_query and all(embedder.lock_held_at_query)


# --- N3: the store work of the model phase and the index pass are off the loop ---------------


async def test_the_model_phase_store_work_and_the_index_pass_run_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flight = await flight_world(tmp_path)
    flight.rig.parts.blocking = run_in_thread  # real threads, as in production
    seen: dict[str, set[int]] = {}

    def spy(owner: object, name: str, label: str) -> None:
        original = getattr(owner, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            seen.setdefault(label, set()).add(threading.get_ident())
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    spy(ObligationService, "ensure_owner_trigger", "ensure")
    spy(prepare_module, "load_research", "load")
    spy(prepare_module.HandoffBuilder, "build", "build")
    spy(WorkflowMemory, "sync", "sync")
    flight.add_task()
    loop_thread = threading.get_ident()
    async with running(flight.supervisor()):
        await flight.until_notices(1)
    assert set(seen) == {"ensure", "load", "build", "sync"}
    for label, threads in seen.items():
        assert loop_thread not in threads, f"{label} ran on the event loop's thread"


# --- N4: a task that can never be prepared is marked once -------------------------------------


async def test_a_legacy_owner_task_is_marked_once_and_not_retried_for_ever(tmp_path: Path) -> None:
    flight = await flight_world(tmp_path)
    task = flight.add_task()
    assert task.kind.value == "other" and task.evidence  # an owner's task with a slot
    with open_store(flight.rig.db) as store, store.writer.transaction() as conn:
        # A task made before the evidence reference matched its event.
        conn.execute(
            "UPDATE obligations SET evidence_json = replace(evidence_json, ?, ?)"
            " WHERE obligation_id = ?",
            ("2026-10-28T09:00:00", "2026-10-28T08:59:57", task.obligation_id),
        )
    supervisor = flight.supervisor()
    async with running(supervisor):
        await flight.rig.vt.run_for(timedelta(minutes=40))
        note = "\n".join(supervisor.health.status_lines())
    assert flight.replay.runs == 0 and flight.model.calls == [] and flight.notices() == []
    marked = query(
        flight.rig.db,
        "SELECT status, failure_category, failure_stage FROM runs WHERE prompt_version = ?",
        PREPARE_PROMPT_VERSION,
    )
    assert [tuple(r) for r in marked] == [
        ("failed", "invalid_input", f"prepare:{task.obligation_id}:{task.revision}")
    ]
    assert "typed failure" in note  # the health line the supervisor already shows
    # A restart does not look again.
    async with running(flight.supervisor()):
        await flight.rig.vt.run_for(timedelta(minutes=40))
    assert query(
        flight.rig.db, "SELECT count(*) FROM runs WHERE prompt_version = ?", PREPARE_PROMPT_VERSION
    ) == [(1,)]
    assert query(flight.rig.db, "SELECT count(*) FROM obligation_links") == [(0,)]
