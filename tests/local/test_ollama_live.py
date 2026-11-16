"""Checks against the real local model. Not run in CI.

Run on a machine with Ollama and the agent model: uv run pytest -m local_model
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastmcp import FastMCP
from pydantic import BaseModel
from pydantic_ai import Agent, capture_run_messages, models
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.output import NativeOutput
from pydantic_ai.settings import ModelSettings

from pa.agents.llm import build_local_model
from pa.ops.config import Settings
from pa.ops.doctor import Status, run_checks

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]


class City(BaseModel):
    city: str
    country: str


@pytest.fixture
def allow_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def test_doctor_passes_with_model_loaded() -> None:
    checks = run_checks(Settings(), load=True)
    failing = [c for c in checks if c.status is Status.FAIL]
    assert not failing, failing


@pytest.fixture
async def owned_model() -> AsyncIterator[OllamaModel]:
    model = build_local_model(Settings())
    try:
        yield model
    finally:
        await model.client.close()


async def test_structured_output_without_thinking(
    allow_model_requests: None, owned_model: OllamaModel
) -> None:
    agent = Agent(
        owned_model,
        output_type=NativeOutput(City),
        model_settings=ModelSettings(thinking=False, temperature=0),
    )
    result = await agent.run("Which city is the capital of Belgium? Answer with city and country.")
    assert result.output.city.lower() == "brussels"


async def test_local_model_calls_an_mcp_tool(
    allow_model_requests: None, owned_model: OllamaModel
) -> None:
    server = FastMCP("pa-smoke")

    @server.tool
    def fixture_event(event_id: str) -> dict[str, str]:
        """Return one synthetic source event by ID."""
        return {"event_id": event_id, "text": "Synthetic: dentist moved to Friday 10:00."}

    agent = Agent(
        owned_model,
        toolsets=[MCPToolset(server)],
        model_settings=ModelSettings(thinking=False, temperature=0),
    )
    with capture_run_messages() as messages:
        result = await agent.run(
            "Use the fixture_event tool for event evt-7, then say when the dentist is."
        )
    calls = [p for m in messages for p in m.parts if isinstance(p, ToolCallPart)]
    assert any(call.tool_name == "fixture_event" for call in calls)
    assert "friday" in str(result.output).lower()
