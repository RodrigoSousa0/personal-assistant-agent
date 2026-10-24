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
