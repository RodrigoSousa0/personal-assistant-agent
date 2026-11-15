"""Real-model tests run against the local Ollama only (AD-34 section 5).

The session fails, it does not skip, when the environment selects the hosted provider: a skipped
suite looks green, and a prompt in these tests must never leave the machine."""

from __future__ import annotations

import os

import pytest

from pa.ops.config import ModelProvider, Settings


def assert_local_provider() -> None:
    # _env_file is a runtime-only pydantic-settings argument, absent from the typed signature.
    provider = Settings(_env_file=None).model_provider  # pyright: ignore[reportCallIssue]
    if provider is not ModelProvider.OLLAMA:
        pytest.fail(
            f"tests/local run on the local model only, but PA_MODEL_PROVIDER={provider.value!r} "
            f"(environment value {os.environ.get('PA_MODEL_PROVIDER')!r}); unset it or set it to "
            "ollama",
            pytrace=False,
        )


@pytest.fixture(scope="session", autouse=True)
def _local_provider_only() -> None:
    assert_local_provider()
