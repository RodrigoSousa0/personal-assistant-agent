from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pa.ops.config import APP_DIR_NAME, Settings, default_data_dir


def make_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def test_defaults_point_at_local_ollama_and_pinned_model() -> None:
    settings = make_settings()
    assert settings.ollama_url == "http://127.0.0.1:11434"
    assert settings.ollama_openai_url == "http://127.0.0.1:11434/v1"
    assert settings.agent_model == "pa-qwen3.5-4b:8k"
    assert settings.agent_num_ctx == 8192


def test_default_data_dir_is_per_user() -> None:
    assert default_data_dir().name == APP_DIR_NAME


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PA_AGENT_NUM_CTX", "16384")
    settings = make_settings()
    assert settings.data_dir == tmp_path
    assert settings.agent_num_ctx == 16384


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1", "127.0.0.1:11434"])
def test_rejects_malformed_ollama_url(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(ollama_url=url)


def test_trailing_slash_is_removed() -> None:
    assert (
        make_settings(ollama_url="http://localhost:11434/").ollama_url == "http://localhost:11434"
    )
