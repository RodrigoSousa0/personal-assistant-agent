from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pa.core.models import RuntimeMode
from pa.ops.config import APP_DIR_NAME, Settings, default_data_dir


def make_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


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


# --- D2.4 acceptance 1: runtime mode ------------------------------------------------------------


def test_mode_defaults_to_fixture() -> None:
    assert make_settings().mode is RuntimeMode.FIXTURE


def test_mode_accepts_personal_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PA_MODE", "personal")
    assert make_settings().mode is RuntimeMode.PERSONAL


@pytest.mark.parametrize("value", ["prod", "Personal ", "", "live", "1"])
def test_mode_rejects_anything_else(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PA_MODE", value)
    with pytest.raises(ValidationError):
        make_settings()


def test_fixture_database_lives_under_its_own_directory(tmp_path: Path) -> None:
    settings = make_settings(data_dir=tmp_path)
    assert settings.fixture_dir == tmp_path / "fixture"


def test_the_new_task_notice_cap_defaults_to_ten_and_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert make_settings().new_task_notices_per_hour == 10
    monkeypatch.setenv("PA_NEW_TASK_NOTICES_PER_HOUR", "3")
    assert make_settings().new_task_notices_per_hour == 3


@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_the_new_task_notice_cap_must_be_a_positive_number(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_NEW_TASK_NOTICES_PER_HOUR", value)
    with pytest.raises(ValidationError):
        make_settings()
