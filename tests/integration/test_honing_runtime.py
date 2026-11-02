"""D5.6c through the supervisor: the honing step and the daily curator sweep (personal mode only).

Same harness as `test_run_supervisor` (a virtual clock, inline blocking calls). The labeller is a
scripted `FunctionModel` that records whether the supervisor's model lock was held at the call.
Synthetic data only.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.ops.runtime import HoningDeps, Supervisor
from pa.workflows.locators import named_digest
from pa.workflows.model import (
    FingerprintState,
    StepOutcome,
    WorkflowRunResult,
    WorkflowStop,
)
from pa.workflows.store import WorkflowStore
from tests.integration.test_run_supervisor import (
    OWNER,
    START,
    guard,
    make_rig,
    running,
    seed,
)
from tests.integration.workflow_support import workflow_a, workflow_b

FORM = '- form:\n  - textbox "From"\n  - textbox "To"\n'
FORM_RENAMED = '- form:\n  - textbox "Origin airport"\n  - textbox "To"\n'


def worker() -> object:
    return issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)


def owner_ctx() -> object:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)


def seed_workflows(db: Path) -> None:
    """flights_a: approved four months ago and never run (the curator's). flights_b: approved,
    ran an hour ago and the last run found its first field renamed (honing's)."""
    long_ago = START - timedelta(days=120)
    with open_store(db) as store:
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (OWNER, to_text(long_ago)),
            )
        ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
        old = WorkflowStore(store, VirtualClock(long_ago))
        pinned = workflow_b()
        steps = list(pinned.steps)
        steps[1] = steps[1].model_copy(update={"fingerprint": named_digest(FORM)})
        pinned = pinned.model_copy(update={"steps": tuple(steps)})
        for workflow in (workflow_a(), pinned):
            stored = old.save_candidate(ctx, workflow)
            old.approve(ctx, workflow.workflow_id, 1, expected_hash=stored.payload_hash)
        now = WorkflowStore(store, VirtualClock(START))
        hour_ago = START - timedelta(hours=1)
        result = WorkflowRunResult(
            run_id="run_recent",
            workflow_id="flights_b",
            version=1,
            stop=WorkflowStop.COMPLETED,
            steps=(StepOutcome(index=1, op="fill", fingerprint=FingerprintState.DRIFT),),
            started_at=hour_ago,
            finished_at=hour_ago,
        )
        now.record_run(ctx, result, {1: (FORM_RENAMED, FingerprintState.DRIFT)})


def states(db: Path) -> dict[tuple[str, int], str]:
    with open_store(db) as store:
        ctx = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)
        return {
            (v.workflow.workflow_id, v.workflow.version): v.state.value
            for v in WorkflowStore(store, VirtualClock(START)).list_versions(ctx)
        }


def personal_rig(tmp_path: Path, deps: HoningDeps | None):
    db = tmp_path / "data" / "personal" / "pa.db"
    db.parent.mkdir(parents=True)
    seed(db)
    seed_workflows(db)
    rig = make_rig(tmp_path, mode=RuntimeMode.PERSONAL, db=db)
    rig.parts.guard = guard(tmp_path, encrypted=True)
    calls: list[object] = []

    def factory(store: object) -> HoningDeps | None:
        calls.append(store)
        return deps

    rig.parts.honing = factory  # type: ignore[assignment] - the factory only counts its calls
    return rig, db, calls


@pytest.mark.anyio
async def test_personal_mode_hones_and_sweeps_without_activating_anything(tmp_path: Path) -> None:
    held: list[bool] = []
    holder: dict[str, Supervisor] = {}

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        held.append(holder["sup"].model_lock.locked())
        body = json.dumps({"assignments": [{"slot": "departure_airport", "element": "i1"}]})
        return ModelResponse(
            parts=[TextPart(body)], usage=RequestUsage(input_tokens=10, output_tokens=10)
        )

    model = FunctionModel(fn, model_name="honing-rt", profile={"supports_json_schema_output": True})
    rig, db, calls = personal_rig(tmp_path, HoningDeps(model=model))
    async with running(rig.supervisor()) as sup:
        holder["sup"] = sup
        await rig.vt.run_for(timedelta(minutes=2))
    assert len(calls) == 1 and held == [True]  # one labeller call, inside the model lock
    after = states(db)
    # The unused workflow was archived; the live one is still the live one; the honed version
    # is a candidate and nobody approved it.
    assert after[("flights_a", 1)] == "retired"
    assert after[("flights_b", 1)] == "approved" and after[("flights_b", 2)] == "candidate"


@pytest.mark.anyio
async def test_a_workflow_is_honed_once_a_day_across_the_six_hourly_steps(tmp_path: Path) -> None:
    held: list[bool] = []

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        held.append(True)
        body = json.dumps({"assignments": [{"slot": "departure_airport", "element": "i1"}]})
        return ModelResponse(
            parts=[TextPart(body)], usage=RequestUsage(input_tokens=10, output_tokens=10)
        )

    model = FunctionModel(fn, model_name="honing-rt", profile={"supports_json_schema_output": True})
    rig, db, _ = personal_rig(tmp_path, HoningDeps(model=model))
    async with running(rig.supervisor()):
        await rig.vt.fast_forward(timedelta(hours=20))
    assert len(held) == 1
    assert states(db)[("flights_b", 2)] == "candidate" and ("flights_b", 3) not in states(db)


@pytest.mark.anyio
async def test_fixture_mode_never_builds_or_runs_honing_or_the_curator(tmp_path: Path) -> None:
    db = tmp_path / "pa.db"
    seed(db)
    seed_workflows(db)
    rig = make_rig(tmp_path, db=db)  # fixture mode
    calls: list[object] = []
    rig.parts.honing = lambda store: calls.append(store) or HoningDeps(model=None)  # type: ignore[assignment,return-value] - counts calls
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(minutes=2))
    assert calls == []
    after = states(db)
    assert after == {("flights_a", 1): "approved", ("flights_b", 1): "approved"}


@pytest.mark.anyio
async def test_the_curator_sweeps_daily(tmp_path: Path) -> None:
    rig, db, _ = personal_rig(tmp_path, HoningDeps(model=None))
    async with running(rig.supervisor()):
        await rig.vt.run_for(timedelta(minutes=2))
        assert states(db)[("flights_a", 1)] == "retired"
        await rig.vt.fast_forward(timedelta(days=100), step=timedelta(hours=6))
    # Day 100: flights_b (run an hour before START, nothing since) is stale and goes too.
    assert states(db)[("flights_b", 1)] == "retired"
