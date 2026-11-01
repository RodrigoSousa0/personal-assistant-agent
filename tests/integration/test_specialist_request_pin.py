"""S0a pin: the specialist's per-request settings and context fence do not change.

`ChargedRoleModel` (agents/role_tools.py) makes the orchestrator and specialist requests: a forced
`tool_choice` for the code-required read, then `"none"`, no parallel tool calls, and a fence that
refuses a request once the owner's context changed. D4.17 and the token meter must not alter
these; the evaluation runner runs through them.
"""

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
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops.d5_fixture import FIXTURE_NOW, seed_d5_workflow


def scripted(seen: list[dict[str, Any]], after_first: Any = None) -> Any:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        settings = dict(info.model_settings or {})
        seen.append(
            {
                "tool_choice": settings.get("tool_choice"),
                "parallel_tool_calls": settings.get("parallel_tool_calls"),
                "tools": sorted(tool.name for tool in info.function_tools),
                "output_object": info.model_request_parameters.output_object,
            }
        )
        if after_first is not None and len(seen) == 1:
            after_first()
        names = {tool.name for tool in info.function_tools}
        returns = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        choice = settings.get("tool_choice")
        if "ask_specialist" in names:
            return (
                ModelResponse(parts=[TextPart("Delegated.")])
                if returns
                else ModelResponse(parts=[ToolCallPart("ask_specialist", {}, "delegate")])
            )
        if not returns and choice == ["current_context"]:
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

    return answer


def model_for(answer: Any) -> FunctionModel:
    return FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )


@pytest.mark.anyio
async def test_every_specialist_request_forbids_parallel_calls_and_follows_the_tool_choice_script(
    tmp_path: Path,
) -> None:
    seen: list[dict[str, Any]] = []
    h = await seed_d5_workflow(tmp_path / "pin.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(tmp_path / "pin.db") as store:
        await NextStepService(store, VirtualClock(FIXTURE_NOW), model_for(scripted(seen))).prepare(
            ctx, h
        )
    # orchestrator forced to delegate, specialist forced to read, then tools closed twice
    assert [call["tool_choice"] for call in seen] == [
        ["ask_specialist"],
        ["current_context"],
        "none",
        "none",
    ]
    assert all(call["parallel_tool_calls"] is False for call in seen)
    # a forced call is never combined with a native output schema (Ollama would ignore the call)
    assert [call["output_object"] is None for call in seen[:2]] == [True, True]


@pytest.mark.anyio
async def test_a_context_change_fences_the_next_request(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    h = await seed_d5_workflow(tmp_path / "fence.db")
    ctx = issue_trusted_context(h.owner_id, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    with open_store(tmp_path / "fence.db") as store:

        def owner_context_changes() -> None:
            _bump_epoch(store, str(h.owner_id))

        service = NextStepService(
            store,
            VirtualClock(FIXTURE_NOW),
            model_for(scripted(seen, after_first=owner_context_changes)),
        )
        with pytest.raises(PaError) as caught:
            await service.prepare(ctx, h)
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert len(seen) == 1  # the fence stopped the second request before any model call


def _bump_epoch(store: Store, owner_id: str) -> None:
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = ?", (owner_id,)
        )
