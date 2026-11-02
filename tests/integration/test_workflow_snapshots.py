"""Stored step regions for honing: capture bounds, owner scope and erasure (D5.6c).

Store-level and offline. The interpreter's capture itself needs the browser and is in
tests/contract/test_workflow_replay.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import ConnectionState, TrustedChannel
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.db.store import open_store
from pa.ops.honing_run import run_curator
from pa.workflows.model import (
    FingerprintState,
    Workflow,
    WorkflowRunResult,
    WorkflowStop,
)
from pa.workflows.store import MAX_SNAPSHOT_BYTES, SNAPSHOT_RUNS_KEPT
from tests.integration.test_workflow_erasure import ALPHA, ALPHA_CONN, BETA, NOW, World, ctx
from tests.integration.workflow_support import (
    OTHER,
    Env,
    approve,
    make_env,
    workflow_b,
)
from tests.integration.workflow_support import ctx as env_ctx

FORM = '- form:\n  - textbox "From"\n  - button "Search flights"\n'


def _run(env: Env, workflow: Workflow, run_id: str, regions: dict[int, str]) -> None:
    result = WorkflowRunResult(
        run_id=run_id,
        workflow_id=workflow.workflow_id,
        version=workflow.version,
        stop=WorkflowStop.COMPLETED,
        started_at=env.clock.now(),
        finished_at=env.clock.now(),
    )
    env.workflows.record_run(
        env_ctx(), result, {i: (text, FingerprintState.MATCH) for i, text in regions.items()}
    )
    env.clock.advance(timedelta(minutes=1))


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return make_env(tmp_path)


def test_a_run_keeps_the_region_of_each_step_it_names(env: Env) -> None:
    workflow = approve(env, workflow_b())
    _run(env, workflow, "r1", {1: FORM, 4: '- button "Search flights"\n'})
    kept = env.workflows.regions(env_ctx(), workflow.workflow_id, 1)
    assert [(k.step_index, k.region) for k in kept] == [
        (1, FORM),
        (4, '- button "Search flights"\n'),
    ]
    assert all(k.fingerprint_state is FingerprintState.MATCH for k in kept)


def test_an_oversized_region_is_not_kept_and_the_run_still_is(env: Env) -> None:
    workflow = approve(env, workflow_b())
    _run(env, workflow, "r1", {1: "x" * (MAX_SNAPSHOT_BYTES + 1), 2: '- textbox "a"\n' * 400})
    assert env.workflows.regions(env_ctx(), workflow.workflow_id, 1) == ()
    assert len(env.workflows.runs(env_ctx(), workflow.workflow_id)) == 1


def test_only_the_newest_runs_keep_their_regions(env: Env) -> None:
    workflow = approve(env, workflow_b())
    for n in range(SNAPSHOT_RUNS_KEPT + 3):
        _run(env, workflow, f"r{n:02d}", {1: FORM})
    runs = [k.run_id for k in env.workflows.regions(env_ctx(), workflow.workflow_id, 1)]
    assert len(runs) == SNAPSHOT_RUNS_KEPT and runs[0] == "r03" and runs[-1] == "r22"


def test_regions_are_scoped_to_their_owner(env: Env) -> None:
    workflow = approve(env, workflow_b())
    _run(env, workflow, "r1", {1: FORM})
    assert env.workflows.regions(env_ctx(OTHER), workflow.workflow_id, 1) == ()
    assert env.workflows.erase_snapshots(env_ctx(OTHER)) == 0
    assert len(env.workflows.regions(env_ctx(), workflow.workflow_id, 1)) == 1


def test_erasing_a_workflow_or_retiring_its_version_erases_its_regions(env: Env) -> None:
    first = approve(env, workflow_b())
    _run(env, first, "r1", {1: FORM})
    assert env.workflows.erase_snapshots(env_ctx(), first.workflow_id) == 1
    assert env.workflows.regions(env_ctx(), first.workflow_id, 1) == ()
    _run(env, first, "r2", {1: FORM})
    env.workflows.retire(env_ctx(channel=TrustedChannel.OWNER_CHAT), first.workflow_id, 1)
    assert env.workflows.regions(env_ctx(), first.workflow_id, 1) == ()


def test_the_curator_archive_erases_the_regions_of_what_it_retires(env: Env) -> None:
    workflow = approve(env, workflow_b())
    _run(env, workflow, "r1", {1: FORM})
    env.clock.advance(timedelta(days=120))
    verdict = env.workflows.archive_idle(
        env_ctx(), workflow.workflow_id, 1, cutoff=env.clock.now() - timedelta(days=90)
    )
    assert verdict.value == "archived_stale"
    assert env.workflows.regions(env_ctx(), workflow.workflow_id, 1) == ()


def test_the_curator_drops_regions_older_than_thirty_days_and_keeps_newer_ones(
    env: Env,
) -> None:
    workflow = approve(env, workflow_b())
    _run(env, workflow, "old", {1: FORM})
    env.clock.advance(timedelta(days=20))
    _run(env, workflow, "newer", {1: FORM})
    env.clock.advance(timedelta(days=15))  # "old" is 35 days old, "newer" 15
    run_curator(env_ctx(), env.store, env.clock)
    kept = env.workflows.regions(env_ctx(), workflow.workflow_id, 1)
    assert [r.run_id for r in kept] == ["newer"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    store = open_store(tmp_path / "pa.db", now=NOW)
    with store.writer.transaction() as conn:
        for owner in (ALPHA, BETA):
            conn.execute(
                "INSERT INTO owners (owner_id, created_at) VALUES (?, ?)", (owner, to_text(NOW))
            )
    built = World(store)
    for owner in (ALPHA, BETA):
        result = WorkflowRunResult(
            run_id=f"run_{owner}",
            workflow_id="flights_a",
            version=1,
            stop=WorkflowStop.COMPLETED,
            started_at=NOW,
            finished_at=NOW,
        )
        built.workflows.record_run(ctx(owner), result, {0: (FORM, FingerprintState.MATCH)})
    yield built
    store.close()


def _regions(world: World, owner: str) -> int:
    return world.count("SELECT count(*) FROM workflow_step_snapshots WHERE owner_id = ?", owner)


def test_forgetting_a_connection_erases_the_owners_regions_only(world: World) -> None:
    assert _regions(world, ALPHA) == _regions(world, BETA) == 1
    world.store.connections.set_connection_state(
        ctx(ALPHA), ALPHA_CONN, ConnectionState.FORGOTTEN, NOW
    )
    assert _regions(world, ALPHA) == 0 and _regions(world, BETA) == 1


def test_an_event_erase_and_an_observation_forget_erase_the_regions(world: World) -> None:
    erase_event_body(world.store, ctx(ALPHA), world.event)
    assert _regions(world, ALPHA) == 0 and _regions(world, BETA) == 1
    world.cache.forget_all(ctx(BETA))
    assert _regions(world, BETA) == 0


def test_forgetting_the_workflow_index_erases_the_regions(world: World) -> None:
    world.memory.forget_all(ctx(ALPHA))
    assert _regions(world, ALPHA) == 0 and _regions(world, BETA) == 1
