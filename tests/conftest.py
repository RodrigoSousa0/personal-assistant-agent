from __future__ import annotations

import os

import pytest
from pydantic_ai import models

# No test may reach a real model by accident. The local_model suite opts back in.
models.ALLOW_MODEL_REQUESTS = False


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Keep a developer's PA_* variables out of unit tests (the local suite uses them)."""
    if request.node.get_closest_marker("local_model"):
        return
    for name in list(os.environ):
        if name.startswith("PA_"):
            monkeypatch.delenv(name)
