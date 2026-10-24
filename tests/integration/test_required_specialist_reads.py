from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.agents.runtime import NextStepService
from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode, SpecialistDraft, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow


@pytest.mark.anyio
async def test_native_output_cannot_skip_the_code_required_context_read(tmp_path: Path) -> None:
    choices: list[object] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        choice = (info.model_settings or {}).get("tool_choice")
        choices.append(choice)
        if "ask_specialist" in names:
            return (
                ModelResponse(parts=[TextPart("Delegated.")])
                if returns
                else ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "delegate")])
            )
        if (
            not returns
            and choice == ["current_context"]
            and info.model_request_parameters.output_object is None
        ):
            return ModelResponse(parts=[ToolCallPart("current_context", {}, "context")])
        data: Any = returns[0].content if returns else {"sources": []}
        if isinstance(data, dict) and "result" in data:
            data = data["result"]
        if isinstance(data, str):
            data = json.loads(data)
        return ModelResponse(
            parts=[
                TextPart(
                    SpecialistDraft(
                        next_step="Prepare from the observed source.",
                        source_event_ids=tuple(item["id"] for item in data["sources"]),
                    ).model_dump_json()
                )
            ]
        )

    path = tmp_path / "required.db"
    h = await seed_d5_workflow(path)
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    model = FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )
    with open_store(path) as store:
        output = await NextStepService(store, VirtualClock(FIXTURE_NOW), model).prepare(ctx, h)
    assert output.trace.called_tools == ("current_context",)
    assert choices == [["ask_specialist"], ["current_context"], "none", "none"]


@pytest.mark.anyio
async def test_output_serialization_cannot_publish_after_the_active_budget_expires(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from pa.agents import runtime
    from pa.core.models import SpecialistPublication
    from pa.core.results import ErrorCategory, PaError
    from pa.ops.d5_fixture import fixture_role_model

    path = tmp_path / "final-time.db"
    h = await seed_d5_workflow(path)
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    original = runtime.canonical_json
    with open_store(path) as store:

        def delayed(value: object) -> bytes:
            if isinstance(value, SpecialistPublication):
                with store.writer.transaction() as conn:
                    conn.execute("UPDATE episodes SET max_active_ms=active_ms_used+10")
                time.sleep(0.025)
            return original(value)

        monkeypatch.setattr(runtime, "canonical_json", delayed)
        with pytest.raises(PaError) as denied:
            await NextStepService(store, VirtualClock(FIXTURE_NOW), fixture_role_model()).prepare(
                ctx, h
            )
        assert denied.value.category is ErrorCategory.BUDGET_EXHAUSTED
        with store.db.reader() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM specialist_runs WHERE state='completed'"
                ).fetchone()[0]
                == 0
            )
            assert conn.execute("SELECT state,payload_json FROM preparations").fetchone()[:] == (
                "invalidated",
                None,
            )


@pytest.mark.anyio
async def test_clock_only_fact_expiry_denies_cached_output_without_more_inference(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from pa.core.models import FactAuthority, FactDelta, FactOperation, FactQuery, TimeWindow
    from pa.core.results import PaError
    from pa.memory.facts import FactService
    from pa.memory.identity import IdentityService
    from pa.obligations.service import ObligationService
    from pa.ops.d5_fixture import fixture_role_model

    path = tmp_path / "expires.db"
    h = await seed_d5_workflow(path)
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    clock = VirtualClock(FIXTURE_NOW)
    with open_store(path) as store:
        entity = IdentityService(store, clock).resolve_handle(
            ctx, h.context.connection_ids[0], "fixture_owner_handle"
        )
        obligation = ObligationService(store).get_obligation(ctx, h.obligation_id)
        assert entity is not None and obligation is not None
        ref = obligation.evidence[0]
        FactService(store, clock).apply(
            ctx,
            FactDelta(
                mutation_key="expires",
                subject_id=entity.entity_id,
                predicate="deadline.due",
                operation=FactOperation.ASSERT,
                value=TimeWindow(start=FIXTURE_NOW + timedelta(days=1), uncertain=False),
                effective=TimeWindow(
                    start=FIXTURE_NOW, end=FIXTURE_NOW + timedelta(hours=1), uncertain=False
                ),
                observed_at=ref.observed_at,
                evidence=(ref,),
                authority=FactAuthority.OWNER,
                expected_revision=0,
            ),
        )
        with store.db.reader() as conn:
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()[0]
        h = h.model_copy(
            update={
                "owner_epoch": epoch,
                "context": h.context.model_copy(
                    update={
                        "fact_queries": (
                            FactQuery(subject_id=entity.entity_id, predicate="deadline.due"),
                        ),
                    }
                ),
            }
        )
        service = NextStepService(store, clock, fixture_role_model())
        first = await service.prepare(ctx, h)
        assert first.result.status == "proposed"
        clock.advance(timedelta(hours=2))
        with pytest.raises(PaError):
            await service.prepare(ctx, h)
        with store.db.reader() as conn:
            assert conn.execute("SELECT calls_used FROM episodes").fetchone()[0] == 5
            assert conn.execute("SELECT state,output_json FROM specialist_runs").fetchone()[:] == (
                "invalidated",
                None,
            )


@pytest.mark.anyio
@pytest.mark.parametrize("on_replay", [False, True])
async def test_episode_cancellation_denies_final_and_cached_publication(
    tmp_path: Path,
    on_replay: bool,
) -> None:
    from pa.core.results import ErrorCategory, PaError
    from pa.ops.d5_fixture import fixture_role_model

    path = tmp_path / "cancel-episode.db"
    h = await seed_d5_workflow(path)
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    original = fixture_role_model().function
    assert original is not None
    with open_store(path) as store:

        def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if not on_replay and any(
                isinstance(p, ToolReturnPart) and p.tool_name == "ask_specialist"
                for m in messages
                for p in m.parts
            ):
                with store.writer.transaction() as conn:
                    conn.execute("UPDATE episodes SET cancelled=1")
            response = original(messages, info)
            assert isinstance(response, ModelResponse)
            return response

        model = FunctionModel(
            answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
        )
        service = NextStepService(store, VirtualClock(FIXTURE_NOW), model)
        if on_replay:
            await service.prepare(ctx, h)
            with store.writer.transaction() as conn:
                conn.execute("UPDATE episodes SET cancelled=1")
        with pytest.raises(PaError) as denied:
            await service.prepare(ctx, h)
        assert denied.value.category is ErrorCategory.BUDGET_EXHAUSTED
        with store.db.reader() as conn:
            assert conn.execute("SELECT state,output_json FROM specialist_runs").fetchone()[:] == (
                "invalidated",
                None,
            )
            assert (
                conn.execute("SELECT count(*) FROM preparations WHERE state='ready'").fetchone()[0]
                == 0
            )
