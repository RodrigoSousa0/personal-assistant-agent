"""D1.7b (AD-34 section 5): evaluation, the system-under-test freeze, the probes and the
local-model suite never run against the hosted provider, whatever the environment says."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.core.results import ErrorCategory, PaError
from pa.evaluation.local_only import require_local_provider
from pa.evaluation.runner import _run_command, add_run_arguments, pinned_settings  # pyright: ignore[reportPrivateUsage]  # the exit-code wrapper would hide the typed error
from pa.evaluation.sut_freeze import (
    EVALUATION_ROLES,
    build_sut_freeze,
    check_run,
    live_sut_freeze,
    require_sut_freeze,
)
from pa.ops import probes
from pa.ops.config import ModelProvider, Settings

REPO = Path(__file__).resolve().parents[2]


def _settings(provider: ModelProvider) -> Settings:
    # No `.env`: an offline test must not depend on what the developer keeps in the checkout.
    # _env_file is a runtime-only pydantic-settings argument, absent from the typed signature.
    return Settings(_env_file=None, model_provider=provider)  # pyright: ignore[reportCallIssue]


HOSTED = _settings(ModelProvider.ANTHROPIC)


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError("a refused probe must not send a request")


CLIENT = httpx.Client(transport=httpx.MockTransport(_no_network))


def test_pinned_settings_pin_the_local_provider_whatever_the_environment_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    args = argparse.Namespace(model="m", ollama_url="http://127.0.0.1:11434")
    assert pinned_settings(args).model_provider is ModelProvider.OLLAMA


def test_the_guard_refuses_a_hosted_provider_and_accepts_the_local_one() -> None:
    with pytest.raises(PaError) as caught:
        require_local_provider(HOSTED)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    require_local_provider(_settings(ModelProvider.OLLAMA))


def test_the_run_command_refuses_a_hosted_provider_before_it_builds_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pa.agents.llm as llm

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no model may be built for a hosted provider")

    monkeypatch.setattr(llm, "build_agent_model", boom)
    monkeypatch.setattr("pa.evaluation.runner.pinned_settings", lambda _args: HOSTED)
    parser = argparse.ArgumentParser()
    add_run_arguments(parser)
    development = REPO / "sim" / "development"
    args = parser.parse_args(
        [
            str(REPO / "does-not-matter"),
            "--manifests",
            str(development / "manifests.json"),
            "--sources",
            str(development / "sources"),
            "--out",
            str(REPO / "does-not-matter"),
        ]
    )
    with pytest.raises(PaError) as caught:
        _run_command(args)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def _prompts() -> dict[str, str]:
    return {role: role for role in EVALUATION_ROLES}


def test_building_a_freeze_refuses_a_hosted_provider() -> None:
    with pytest.raises(PaError) as caught:
        build_sut_freeze(
            prompts=_prompts(),
            tool_schemas={},
            retrieval={},
            model_name="m",
            policy_revision=1,
            model_provider=ModelProvider.ANTHROPIC,
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "digest" in str(caught.value)


@pytest.mark.parametrize("value", ["anthropic", "bogus"])
def test_a_freeze_built_without_a_provider_never_reads_the_environment(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The builders hash what they are given. Reading `PA_*` here made the record depend on the
    shell, and an invalid value surfaced as an untyped pydantic error."""
    plain = live_sut_freeze(model_name="m", model_digest=None, retrieval_profile="lexical")
    monkeypatch.setenv("PA_MODEL_PROVIDER", value)
    with_variable = live_sut_freeze(model_name="m", model_digest=None, retrieval_profile="lexical")
    assert with_variable.content_hash == plain.content_hash


class _ReachedTheBatch(Exception):
    pass


def _run_arguments(tmp_path: Path) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_run_arguments(parser)
    development = REPO / "sim" / "development"
    return parser.parse_args(
        [
            str(tmp_path / "work"),
            "--manifests",
            str(development / "manifests.json"),
            "--sources",
            str(development / "sources"),
            "--out",
            str(tmp_path / "runs.json"),
        ]
    )


def test_a_run_goes_on_locally_when_the_environment_names_the_hosted_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stray variable must not change the run: not what it talks to, and not whether it starts.
    The runner is pinned to the local model, so the freeze check gets the pinned provider."""
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    seen: dict[str, Any] = {}

    def stop_at_the_batch(*_a: Any, **_k: Any) -> Any:
        raise _ReachedTheBatch

    import pa.evaluation.runner as runner_module

    real_check = runner_module.check_run

    def recording_check(*args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        real_check(*args, **kwargs)

    monkeypatch.setattr(runner_module, "check_run", recording_check)
    monkeypatch.setattr(runner_module, "run_batch", stop_at_the_batch)
    with pytest.raises(_ReachedTheBatch):
        _run_command(_run_arguments(tmp_path))
    assert seen["model_provider"] is ModelProvider.OLLAMA


def test_requiring_a_freeze_and_checking_a_run_refuse_a_hosted_provider() -> None:
    frozen = live_sut_freeze(model_name="m", model_digest="d", retrieval_profile="lexical")
    with pytest.raises(PaError) as caught:
        require_sut_freeze(frozen, frozen, model_provider=ModelProvider.ANTHROPIC)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as caught:
        check_run(set(), None, frozen, say=lambda _t: None, model_provider=ModelProvider.ANTHROPIC)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


PROBES = [
    probes.context_probe,
    probes.thinking_probe,
    probes.runtime_probe,
    probes.tokens_probe,
    probes.tools_probe,
    probes.vision_probe,
    probes.context_compare_probe,
    probes.embeddings_probe,
]


@pytest.mark.parametrize("probe", PROBES, ids=lambda p: p.__name__)
def test_every_model_probe_refuses_a_hosted_settings_naming_the_variable(probe: Any) -> None:
    with pytest.raises(PaError) as caught:
        probe(CLIENT, HOSTED)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "PA_MODEL_PROVIDER" in str(caught.value)


def test_the_workload_probe_refuses_a_hosted_settings_naming_the_variable() -> None:
    with pytest.raises(PaError) as caught:
        probes.workload_probe(CLIENT, HOSTED, minutes=0.0)
    assert "PA_MODEL_PROVIDER" in str(caught.value)


def _local_conftest() -> Any:
    spec = importlib.util.spec_from_file_location(
        "local_conftest", REPO / "tests" / "local" / "conftest.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_local_suite_fails_rather_than_skips_when_the_environment_is_hosted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = _local_conftest().assert_local_provider
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    with pytest.raises(pytest.fail.Exception, match="PA_MODEL_PROVIDER"):
        check()
    monkeypatch.setenv("PA_MODEL_PROVIDER", "ollama")
    check()
    monkeypatch.delenv("PA_MODEL_PROVIDER")
    check()


def test_the_local_suite_fails_when_only_the_env_file_names_the_hosted_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The owner opts in through `.env`, and several local tests build `Settings()` from it
    (`test_digest_local.py`, `test_ollama_live.py`), so the check must read it too."""
    check = _local_conftest().assert_local_provider
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("PA_MODEL_PROVIDER=anthropic\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match="PA_MODEL_PROVIDER"):
        check()
    (tmp_path / ".env").write_text("PA_MODEL_PROVIDER=ollama\n", encoding="utf-8")
    check()
