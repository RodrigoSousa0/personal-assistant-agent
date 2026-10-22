from __future__ import annotations

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from pa.agents.llm import build_agent_model
from pa.ops.config import Settings

pytestmark = pytest.mark.anyio


class Reply(BaseModel):
    text: str


def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_agent_model_targets_local_openai_endpoint() -> None:
    model = build_agent_model(settings())
    assert model.model_name == "pa-qwen3.5-4b:8k"
    assert model.base_url.rstrip("/") == "http://127.0.0.1:11434/v1"


async def test_agent_runs_on_test_model() -> None:
    agent = Agent(build_agent_model(settings()), output_type=Reply)
    with agent.override(model=TestModel()):
        result = await agent.run("ping")
    assert isinstance(result.output, Reply)


async def test_real_model_requests_are_blocked_in_tests() -> None:
    agent = Agent(build_agent_model(settings()))
    with pytest.raises(RuntimeError, match="ALLOW_MODEL_REQUESTS"):
        await agent.run("ping")
