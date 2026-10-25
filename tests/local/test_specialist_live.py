"""One serialized real-model delegation/MCP episode over synthetic source evidence."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic_ai import models

from pa.agents.llm import build_agent_model
from pa.core.clock import ModelReplayClock
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.obligations.service import ObligationService
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]


async def test_real_orchestrator_invokes_specialist_and_bound_mcp_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Imports remain inside this explicitly selected local test until the D5 slice lands.
    from pa.agents.runtime import NextStepService
    from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    path = tmp_path / "specialist.db"
    handoff = await seed_d5_workflow(path)
    ctx = issue_trusted_context(handoff.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    model = build_agent_model(settings)
    try:
        with open_store(path) as store:
            service = NextStepService(store, ModelReplayClock(FIXTURE_NOW), model)
            publication = await service.prepare(ctx, handoff)
            trace = publication.trace
            assert trace.orchestrator_calls >= 2 and trace.specialist_calls >= 2
            assert trace.protocol_version and "current_context" in trace.called_tools
            assert (
                len(trace.request_accounting) == trace.orchestrator_calls + trace.specialist_calls
            )
            assert trace.budget.calls_used == 1 + len(trace.request_accounting)
            assert trace.budget.calls_used <= 8 and trace.budget.active_ms_used <= 120_000
            assert (
                publication.result.source_event_ids
                and publication.preparation.owner_id == ctx.owner_id
            )
            obligation = ObligationService(store).get_obligation(ctx, handoff.obligation_id)
            assert obligation is not None and obligation.state.value == "active"
            replay = await service.prepare(ctx, handoff)
            assert replay == publication
    finally:
        await model.client.close()
