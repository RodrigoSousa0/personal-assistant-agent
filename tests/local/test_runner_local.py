"""One development family through the real pipeline on the local model, under the real budgets.

Run from the integration owner's session only (one GPU job at a time):
`uv run pytest tests/local/test_runner_local.py -m local_model`. The harness calls the runner
synchronously, so this test is a plain function; the runner runs its own event loop per step.
The scoring side (gold) is deliberately absent: this checks that the runner drives the real
pipeline and keeps every run inside the 8-call / 120 s episode caps, nothing about correctness.
The one conditional check follows from that: on this announcement ("report is due <date>") the
real model's triage is borderline at temperature 0 (docs/probes/results.md), so the DEADLINE
obligation is asserted only for a run in which triage produced an obligation at all. Each run
prints one summary line, so the laptop log records which way triage went.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic_ai import models

from pa.agents.llm import build_agent_model
from pa.connectors.fixture_chat import load_fixture
from pa.core.models import ContextCondition, ObligationKind
from pa.evaluation.harness import MAX_ACTIVE_MS, MAX_MODEL_CALLS, CaseStatus
from pa.evaluation.manifest import load_manifest_file
from pa.evaluation.provenance import audit_condition
from pa.evaluation.runner import (
    OwnerChannelSpec,
    PipelineRunner,
    RunnerModels,
    run_batch,
)
from pa.ops.config import Settings

pytestmark = pytest.mark.local_model

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"


def test_the_deadline_family_runs_on_the_local_model_under_c0_and_b3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    manifests = [
        m
        for m in load_manifest_file(DEVELOPMENT / "manifests.json")
        if m.case_id == "dev-c02"  # the study-deadline family: triage, specialist, owner notice
    ]
    chats = {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }
    channels = {case_id: OwnerChannelSpec.from_chat(chat) for case_id, chat in chats.items()}
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    model = build_agent_model(settings)
    # One runner, one event loop for every step; closing it closes the model's client there.
    with PipelineRunner(RunnerModels(triage=model, specialist=model), channels) as runner:
        batch = run_batch(
            manifests,
            (ContextCondition.C0, ContextCondition.B3),
            runner,
            workdir=tmp_path / "runs",
            chats=chats,
            order_seed=7,
        )

    assert [r.condition for r in batch.runs] == list(batch.order["dev-c02"])
    for run in batch.runs:
        assert run.status is CaseStatus.COMPLETED, (run.condition, run.failure_reason)
        final = run.final_snapshot
        assert final is not None
        kinds = sorted({o.kind.value for o in final.obligations})
        print(  # noqa: T201 - the laptop log (run with -s) records which way triage went
            f"{run.condition.value}: llm_calls={run.llm_calls} obligation_kinds={kinds}"
        )
        if final.obligations:
            # Triage found something. If it labelled the announcement, it must be the deadline.
            assert any(o.kind is ObligationKind.DEADLINE for o in final.obligations), kinds
        # the real budgets: one episode per window, at most 8 calls and 120 s of active time
        assert 0 < run.llm_calls <= MAX_MODEL_CALLS
        assert run.active_ms <= MAX_ACTIVE_MS
        assert all(e.llm_calls <= MAX_MODEL_CALLS for e in run.episodes)
        # every model call reported its request, and each is clean for its condition
        assert len(run.provenance) == run.llm_calls
        for stage in run.provenance:
            assert audit_condition(run.condition, stage) == ()
    assert all(s.reset_verified for s in batch.summaries)
