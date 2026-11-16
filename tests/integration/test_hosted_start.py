"""D1.7e items 5 and 9: a start with no key, and the fixture and probe paths stay local.

The wiring is the production one (`pa.app._runtime_parts`). The keyring read is the
`hosted_llm.read_api_key` seam; nothing reaches a network.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa import app
from pa.agents import hosted_llm
from pa.agents.hosted_wait import LateHostedModel, WaitReason
from pa.agents.llm import close_agent_model, is_guarded_model, model_wait
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.ops.config import ModelProvider, RuntimeMode
from tests.integration.d6_support import ProcessDied  # noqa: F401  (keeps the support import graph)
from tests.integration.telegram_support import memory_secrets
from tests.integration.test_run_supervisor import OWNER, inline, settings_for
from tests.unit.test_hosted_llm import KEY

T0 = datetime(2026, 11, 16, 9, tzinfo=UTC)
pytestmark = pytest.mark.anyio


def wired(tmp_path: Path, clock: VirtualClock) -> Any:
    cfg = settings_for(tmp_path, model_provider="anthropic")
    parts, close = app._runtime_parts(  # pyright: ignore[reportPrivateUsage] - the production wiring
        cfg, OWNER, app.RuntimeSeams(secrets=memory_secrets(), clock=clock)
    )
    parts.blocking, parts.rng = inline, random.Random(7)  # noqa: S311 - seeded
    return cfg, parts, close


async def test_a_start_with_no_key_builds_a_model_that_waits_and_builds_it_when_a_key_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[str | None] = [None]
    reads: list[int] = []

    def read() -> str | None:
        reads.append(1)
        return keys[0]

    monkeypatch.setattr(hosted_llm, "read_api_key", read)
    clock = VirtualClock(T0)
    cfg, parts, close = wired(tmp_path, clock)
    with open_store(tmp_path / "pa.db") as store:
        assert parts.triage is not None
        deps = parts.triage(store)  # does not raise: `john run` starts
    model = deps.model
    assert isinstance(model, LateHostedModel) and is_guarded_model(model)
    first = model_wait(model)
    assert first is not None and first.reason is WaitReason.NO_KEY
    for _ in range(20):
        assert model_wait(model) is not None
    assert len(reads) <= 2  # the start's look, and at most one more inside the first minute
    clock.advance(timedelta(minutes=1))
    keys[0] = KEY
    assert model_wait(model) is None  # the key is stored: the next pass builds the model
    assert cfg.model_provider is ModelProvider.ANTHROPIC
    await close()


async def test_a_model_the_hosted_class_does_not_admit_still_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a missing key waits: a configuration the class refuses is the owner's to fix."""
    monkeypatch.setattr(hosted_llm, "read_api_key", lambda: KEY)
    cfg = settings_for(tmp_path, model_provider="anthropic", claude_model="claude-opus-4-8-x")
    monkeypatch.setattr(
        hosted_llm,
        "_admit_profile",
        lambda model: (_ for _ in ()).throw(PaError(ErrorCategory.INVALID_INPUT, "not admitted")),
    )
    clock = VirtualClock(T0)
    parts, close = app._runtime_parts(  # pyright: ignore[reportPrivateUsage]
        cfg, OWNER, app.RuntimeSeams(secrets=memory_secrets(), clock=clock)
    )
    with open_store(tmp_path / "pa.db") as store:
        assert parts.triage is not None
        with pytest.raises(PaError) as caught:
            parts.triage(store)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    await close()


# --- item 9: the fixture run and the probe stay local ---------------------------------------------


def test_the_triage_fixture_builds_the_local_model_whatever_the_environment_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    seen: list[ModelProvider] = []

    def build(settings: Any) -> Any:
        seen.append(settings.model_provider)
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "stop here")

    monkeypatch.setattr(app, "build_agent_model", build, raising=False)
    assert app.main(["fixture", "run", "--triage", "--db", str(tmp_path / "f.db")]) == 1
    assert seen == [ModelProvider.OLLAMA]


def test_the_fixture_runner_pins_the_provider_even_when_handed_a_hosted_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[ModelProvider] = []

    def build(settings: Any) -> Any:
        seen.append(settings.model_provider)
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "stop here")

    monkeypatch.setattr(app, "build_agent_model", build, raising=False)
    hosted = settings_for(tmp_path, model_provider="anthropic", mode=RuntimeMode.FIXTURE)
    import asyncio

    with pytest.raises(PaError):
        asyncio.run(
            app._run_owned_fixture_triage(  # pyright: ignore[reportPrivateUsage]
                tmp_path / "f.db", hosted, fixture_path=app.FIXTURE_CHAT
            )
        )
    assert seen == [ModelProvider.OLLAMA]


def test_a_probe_is_handed_local_settings_whatever_the_environment_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    seen: list[ModelProvider] = []

    def probe(settings: Any, args: Any) -> dict[str, object]:
        seen.append(settings.model_provider)
        return {}

    monkeypatch.setattr(app, "_probe", probe)
    assert app.main(["probe", "tokens"]) == 0
    assert seen == [ModelProvider.OLLAMA]


async def test_close_agent_model_closes_a_late_model_that_was_never_built(
    tmp_path: Path,
) -> None:
    model = LateHostedModel(
        lambda: (_ for _ in ()).throw(AssertionError("no")), VirtualClock(T0), "m"
    )
    await close_agent_model(model)


def test_the_probe_client_ignores_proxy_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """16 November review: three Ollama helper clients read proxy settings from the environment
    (and, on Windows, from the system proxy), so a probe prompt meant for loopback could go
    through another host. This is the one in `pa.app`; doctor and status were fixed in D1.7c."""
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:9999")
    seen: list[dict[str, Any]] = []

    class Reached(Exception):
        pass

    def client(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise Reached

    monkeypatch.setattr(app.httpx, "Client", client)
    with pytest.raises(Reached):
        app.main(["probe", "runtime"])
    assert len(seen) == 1 and seen[0]["trust_env"] is False
