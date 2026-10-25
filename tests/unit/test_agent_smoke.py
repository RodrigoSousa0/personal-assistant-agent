from __future__ import annotations

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from pa.agents.llm import build_agent_model, role_settings
from pa.ops.config import Settings

pytestmark = pytest.mark.anyio


class Reply(BaseModel):
    text: str


def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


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


def test_the_sdk_never_retries_on_its_own() -> None:
    model = build_agent_model(settings())
    assert model.client.max_retries == 0


def test_the_profile_lets_thinking_and_max_tokens_through() -> None:
    profile = build_agent_model(settings()).profile
    assert profile.get("supports_thinking") is True
    assert profile.get("openai_chat_supports_max_completion_tokens") is False
    assert profile.get("supports_json_schema_output") is True  # kept from the provider


def test_role_settings_are_explicit_and_bounded() -> None:
    chosen = role_settings(thinking=False, max_tokens=1024, timeout_s=30.0)
    assert chosen.get("thinking") is False
    assert chosen.get("max_tokens") == 1024
    assert chosen.get("max_retries") == 0
    with pytest.raises(ValueError):
        role_settings(thinking=False, max_tokens=0, timeout_s=30.0)
    with pytest.raises(ValueError):
        role_settings(thinking=False, max_tokens=10, timeout_s=0)
