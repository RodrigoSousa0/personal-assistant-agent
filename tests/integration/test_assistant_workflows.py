from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa import app
from pa.agents.runtime import NextStepService
from pa.core.clock import VirtualClock
from pa.core.ids import EventId, JobId, OwnerId
from pa.core.models import (
    Commitment,
    ContextCondition,
    ContextRequest,
    ObligationKind,
    RuntimeMode,
    SpecialistDomain,
    SpecialistDraft,
    SpecialistHandoff,
    TriageExtraction,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 10, 24, 9, tzinfo=UTC)
STUDY = Path(__file__).resolve().parents[2] / "sim/fixtures/chat/d4-study.json"


def scripted_model(calls: list[str], *, forged: bool = False) -> FunctionModel:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        if "ask_specialist" in names:
            calls.append("orchestrator")
            if any(
                isinstance(p, ToolReturnPart) and p.tool_name == "ask_specialist"
                for m in messages
                for p in m.parts
            ):
                return ModelResponse(parts=[TextPart("Preparation delegated.")])
            return ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "handoff")])
        calls.append("specialist")
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(name, {}, name) for name in sorted(names)])
        content: Any = next(p.content for p in returns if p.tool_name == "current_context")
        if isinstance(content, dict):
            content = content.get("result", content)
        payload = json.loads(content) if isinstance(content, str) else content
        ids = (
            (EventId("evt_forged"),)
            if forged
            else tuple(EventId(s["id"]) for s in payload["sources"])
        )
        return ModelResponse(
            parts=[
                TextPart(
                    SpecialistDraft(
                        next_step="Prepare the sourced study outline; keep submission open.",
                        source_event_ids=ids,
                    ).model_dump_json()
                )
            ]
        )

    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


@dataclass
class World:
    store: Store
    clock: VirtualClock
    handoff: SpecialistHandoff


async def seed(path: Path) -> None:
    def triage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                TextPart(
                    TriageExtraction(
                        kind=ObligationKind.DEADLINE,
                        commitment=Commitment.CONFIRMED,
                        owner_must_act=True,
                        when_quote="2026-10-26",
                        destination_quote=None,
                        origin_airport_quote=None,
                        title="Prepare synthetic study report",
                    ).model_dump_json()
                )
            ]
        )

    model = FunctionModel(
        triage, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )
    fixture = STUDY
    assert await app.run_fixture_triage(path, model, fixture_path=fixture)


def handoff(store: Store, key: str = "deadline") -> SpecialistHandoff:
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    obligation = ObligationService(store).list_obligations(ctx)[0]
    with store.db.reader() as conn:
        job = conn.execute("SELECT job_id FROM jobs WHERE kind='triage_window'").fetchone()[0]
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()[0]
    event = store.events.get_event(ctx, obligation.evidence[0].source_event_id)
    assert event is not None
    return SpecialistHandoff(
        request_key=key,
        owner_id=ctx.owner_id,
        job_id=JobId(job),
        obligation_id=obligation.obligation_id,
        obligation_revision=obligation.revision,
        owner_epoch=epoch,
        domain=SpecialistDomain.DEADLINE,
        context=ContextRequest(
            condition=ContextCondition.B1,
            connection_ids=(event.connection_id,),
            trigger_event_ids=(event.event_id,),
            cutoff=NOW,
            valid_at=NOW,
        ),
    )


async def test_separate_specialist_mcp_budget_and_completed_replay(tmp_path: Path) -> None:
    path = tmp_path / "workflow.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls))
        request = handoff(store)
        first = await service.prepare(ctx, request)
        assert first.result.status == "needs_context"
        assert first.trace.orchestrator_calls == first.trace.specialist_calls == 2
        assert first.trace.called_tools == ("current_context",)
        assert first.trace.protocol_version and first.trace.budget.calls_used == 5
        assert ObligationService(store).list_obligations(ctx)[0].state.value == "active"
        assert await service.prepare(ctx, request) == first
        assert len(calls) == 4


async def test_wrong_owner_and_forged_citation_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "denied.db"
    await seed(path)
    ctx = issue_trusted_context(app.FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    calls: list[str] = []
    with open_store(path) as store:
        service = NextStepService(store, VirtualClock(NOW), scripted_model(calls, forged=True))
        request = handoff(store)
        other = issue_trusted_context(
            OwnerId("owner_other"), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE
        )
        with pytest.raises(PaError) as denied:
            await service.prepare(other, request)
        assert denied.value.category is ErrorCategory.PERMISSION_DENIED and not calls
        with pytest.raises(PaError) as forged:
            await service.prepare(ctx, request)
        assert forged.value.category is ErrorCategory.INVALID_INPUT
        with store.db.reader() as conn:
            assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0


def test_d5_fixture_command_runs_both_core_workflows_without_a_real_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("offline D5 fixture must never build a real model")

    monkeypatch.setattr(app, "build_agent_model", forbidden)
    assert app.main(["fixture", "d5", "--db", str(tmp_path / "d5.db")]) == 0
    report = json.loads(capsys.readouterr().out.split("D5_DEMO ")[-1])
    assert report["deadline_status"] == "needs_context"
    assert report["schedule_status"] == report["repair_state"] == "proposed"
    assert report["episode_calls"] == [5, 5]
    assert report["separate_specialist"] and report["replay_no_new_inference"]
    assert report["correction_invalidates_preparation"] and report["correction_purges_output"]
    assert report["cancellation_retires_obligation"] and report["cancellation_retires_reminder"]
    assert report["schedule_obligation_remains_open"] and report["effects_dispatched"] == 0
