"""Where John AI keeps and finds its files, without importing the runtime.

The runtime pulls in the model libraries (seconds at start-up); `john --version`, `john --help` and
the not-set-up card need only these paths, so they live here and `pa.ops.runtime` re-exports them.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pa.core.models import RuntimeMode
from pa.core.results import PaError
from pa.ops.config import Settings, default_data_dir

__all__ = [
    "DB_FILE_NAME",
    "ENV_FILE_NAME",
    "RUN_ACTIVE_MESSAGE",
    "RUN_BUSY_MESSAGE",
    "InstanceBusy",
    "data_dir_in_effect",
    "database_path",
    "default_env_path",
    "env_search_paths",
]

DB_FILE_NAME = "pa.db"
ENV_FILE_NAME = ".env"
RUN_ACTIVE_MESSAGE = "john run is active; it will sync on its own"  # for `sync --now` only
# Refusals of onboard, setup, connect and consent: they need the lock, and sync is beside the point.
RUN_BUSY_MESSAGE = "john run is running; stop it first (Ctrl-C in its window)"


class InstanceBusy(PaError):
    """Another process holds the instance lock (a running `pa run`, or a restore)."""


def database_path(settings: Settings) -> Path:
    base = settings.fixture_dir if settings.mode is RuntimeMode.FIXTURE else settings.data_dir
    return base / DB_FILE_NAME


def data_dir_in_effect(environ: Mapping[str, str] | None = None) -> Path:
    """The data directory before any `.env` is read: `PA_DATA_DIR` when the environment sets it,
    else the per-user default. A `PA_DATA_DIR` written inside a `.env` cannot move the place that
    `.env` is looked for."""
    source = os.environ if environ is None else environ
    chosen = source.get("PA_DATA_DIR")
    return Path(chosen) if chosen else default_data_dir()


def env_search_paths(
    environ: Mapping[str, str] | None = None, cwd: Path | None = None
) -> tuple[Path, Path]:
    """The two places a `.env` is read, in order: the data directory (so it is found from any
    folder), then the current folder, whose values win."""
    return (
        data_dir_in_effect(environ) / ENV_FILE_NAME,
        (cwd if cwd is not None else Path.cwd()) / ENV_FILE_NAME,
    )


def default_env_path(environ: Mapping[str, str] | None = None, cwd: Path | None = None) -> Path:
    """The `.env` that `john onboard` reads and extends: the current folder's when it has one,
    else the data directory's when it has one, else a new one in the current folder (the data
    directory is created later, by its own step, with the right permissions)."""
    in_data_dir, in_cwd = env_search_paths(environ, cwd)
    if in_cwd.is_file() or not in_data_dir.is_file():
        return in_cwd
    return in_data_dir
