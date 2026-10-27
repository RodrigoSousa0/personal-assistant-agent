"""Fixtures and the `slow` marker for the seeded simulation tests (T1).

The 5,000-seed run is marked `slow` and is not collected by default (CI runs the 200 default
seeds). Select it with `uv run pytest tests/recovery -m slow`. The marker is registered here, not
in pyproject.toml, because the slice may not change shared configuration.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.recovery.sim_support import build_template, shared_reader_connections


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "slow: the 5,000-seed simulation (not run by default; run with: pytest -m slow)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if "slow" in (config.getoption("-m") or ""):
        return
    kept = [item for item in items if item.get_closest_marker("slow") is None]
    if len(kept) != len(items):
        config.hook.pytest_deselected(items=[i for i in items if i not in kept])
        items[:] = kept


@pytest.fixture(autouse=True)
def _cheap_readers() -> Iterator[None]:
    """Reuse one read connection per database (see `shared_reader_connections`)."""
    with shared_reader_connections():
        yield


@pytest.fixture(scope="session")
def sim_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("sim_template") / "template.db"
    build_template(path)
    return path


@pytest.fixture
def make_dir(tmp_path: Path) -> Callable[[], Path]:
    """A fresh working directory per call, for a test that replays a step list many times."""
    counter = itertools.count()
    return lambda: tmp_path / f"run{next(counter)}"
