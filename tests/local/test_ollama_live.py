"""Checks against the real local model. Not run in CI.

Run on a machine with Ollama and the agent model: uv run pytest -m local_model
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, models
from pydantic_ai.output import NativeOutput
from pydantic_ai.settings import ModelSettings

from pa.agents.llm import build_agent_model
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


async def test_structured_output_without_thinking(allow_model_requests: None) -> None:
    agent = Agent(
        build_agent_model(Settings()),
        output_type=NativeOutput(City),
        model_settings=ModelSettings(thinking=False, temperature=0),
    )
    result = await agent.run("Which city is the capital of Belgium? Answer with city and country.")
    assert result.output.city.lower() == "brussels"
