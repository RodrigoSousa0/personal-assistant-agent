from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pa.core.models import RuntimeMode
from pa.ops.config import (
    APP_DIR_NAME,
    HOSTED_KEY_NAME,
    HOSTED_MODEL_HOST,
    ModelProvider,
    Settings,
    default_data_dir,
)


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


# --- opt-in hosted model (AD-34) ----------------------------------------------------------------


def test_the_model_provider_defaults_to_the_local_model() -> None:
    settings = make_settings()
    assert settings.model_provider is ModelProvider.OLLAMA
    assert settings.claude_model == "claude-haiku-5-5"
    assert settings.claude_calls_per_day == 2000


def test_the_hosted_provider_is_chosen_by_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    monkeypatch.setenv("PA_CLAUDE_MODEL", "claude-opus-5-5")
    settings = make_settings()
    assert settings.model_provider is ModelProvider.ANTHROPIC
    assert settings.claude_model == "claude-opus-5-5"


@pytest.mark.parametrize("value", ["openai", "claude", "Anthropic ", "", "ollama,anthropic"])
def test_an_unknown_model_provider_is_rejected(value: str) -> None:
    """A typo must stop the start: guessing a provider would decide where personal text goes."""
    with pytest.raises(ValidationError):
        make_settings(model_provider=value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "gpt-5",
        "Claude-Haiku-5-5",
        "claude haiku",
        "claude-haiku-5-5/../x",
        "https://example.test/claude-haiku-5-5",
        "claude-" + "a" * 64,
    ],
)
def test_a_malformed_claude_model_id_is_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(claude_model=value)


@pytest.mark.parametrize("value", [0, -1, 100_001])
def test_the_hosted_daily_call_cap_has_bounds(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(claude_calls_per_day=value)


def test_the_hosted_host_and_key_name_are_fixed_constants() -> None:
    """Neither is a setting: a setting could point the key at another host."""
    assert HOSTED_MODEL_HOST == "api.anthropic.com"
    assert HOSTED_KEY_NAME == "anthropic_api_key"
    assert not {"hosted_model_host", "hosted_key_name", "anthropic_api_key"} & set(
        Settings.model_fields
    )


def test_the_hosted_monthly_budget_defaults_to_one_hundred_dollars_in_cents() -> None:
    """Integer minor units and the currency in the name: the provider bills in US dollars."""
    assert make_settings().claude_monthly_budget_usd_cents == 10_000


@pytest.mark.parametrize("value", [0, -5, 10_000_001])
def test_the_hosted_monthly_budget_has_bounds(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(claude_monthly_budget_usd_cents=value)


def test_the_hosted_monthly_budget_is_a_whole_number_of_cents() -> None:
    with pytest.raises(ValidationError):
        make_settings(claude_monthly_budget_usd_cents=99.5)


def test_the_hosted_limits_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """An owner sets these in `.env`, where every value is text."""
    monkeypatch.setenv("PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS", "2500")
    monkeypatch.setenv("PA_CLAUDE_CALLS_PER_DAY", "300")
    settings = make_settings()
    assert settings.claude_monthly_budget_usd_cents == 2500
    assert settings.claude_calls_per_day == 300


@pytest.mark.parametrize("value", ["99.5", "ten", ""])
def test_a_hosted_budget_that_is_not_whole_cents_is_rejected(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS", value)
    with pytest.raises(ValidationError):
        make_settings()


def test_a_test_never_reads_the_real_default_data_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard points the data directory at a temp folder, so the owner's real `.env` cannot
    reach a settings read: a file planted at the real default location is not seen."""
    import tempfile
    from pathlib import Path

    from pa.channel.telegram import TelegramEnvironment, minimal_replies_setting
    from pa.ops.paths import data_dir_in_effect

    # Resolved: a Windows runner's temp folder can be an 8.3 short name (RUNNER~1).
    assert Path(tempfile.gettempdir()).resolve() in data_dir_in_effect().resolve().parents
    real = default_data_dir()
    monkeypatch.setattr("pa.ops.paths.default_data_dir", lambda: real)  # same place, no env
    assert data_dir_in_effect() != real
    assert minimal_replies_setting(TelegramEnvironment(data_dir=data_dir_in_effect())) is False
