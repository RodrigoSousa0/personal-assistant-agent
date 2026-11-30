"""H2a design 2: the one predicate that says the app is running (`find_running_app`) and the files
it reads. Light on imports, so the terminal can use it without loading the server."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.appserver.files import (
    find_running_app,
    listening_file,
    login_file,
    read_listening,
    terminal_login_file,
    write_listening,
)
from pa.ops.run_status import pid_alive

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Cfg:
    app_enabled: bool
    app_port: int
    data_dir: Path


def settings(tmp_path: Path, *, enabled: bool = True, port: int = 48800) -> Cfg:
    return Cfg(app_enabled=enabled, app_port=port, data_dir=tmp_path)


def up(_: Path) -> bool:
    return True


def test_the_two_slots_are_two_files_beside_listening_json(tmp_path: Path) -> None:
    assert login_file(tmp_path).name == "login.json"
    assert terminal_login_file(tmp_path).name == "login-terminal.json"
    assert listening_file(tmp_path).parent == login_file(tmp_path).parent


def test_running_means_app_on_lock_held_file_on_the_configured_port_and_a_live_pid(
    tmp_path: Path,
) -> None:
    write_listening(tmp_path, 48800, NOW)
    pid = read_listening(tmp_path)
    assert pid is not None
    cfg = settings(tmp_path)

    assert find_running_app(cfg, tmp_path / "pa.db", held=up, alive=lambda _: True) == 48800
    assert (
        find_running_app(cfg, tmp_path / "pa.db", held=lambda _: False, alive=lambda _: True)
        is None
    )
    assert find_running_app(cfg, tmp_path / "pa.db", held=up, alive=lambda _: False) is None
    assert find_running_app(settings(tmp_path, enabled=False), tmp_path / "pa.db", held=up) is None
    other = settings(tmp_path, port=48801)  # the file names another port
    assert find_running_app(other, tmp_path / "pa.db", held=up, alive=lambda _: True) is None


@pytest.mark.parametrize(
    "content", ["", "not json", "[]", '{"port": "x", "pid": 1}', '{"port": 1}']
)
def test_a_missing_or_damaged_listening_file_is_not_running(tmp_path: Path, content: str) -> None:
    assert find_running_app(settings(tmp_path), tmp_path / "pa.db", held=up) is None
    listening_file(tmp_path).parent.mkdir(parents=True)
    listening_file(tmp_path).write_text(content, encoding="utf-8")

    assert read_listening(tmp_path) is None
    assert find_running_app(settings(tmp_path), tmp_path / "pa.db", held=up) is None


def test_a_bool_port_is_damage_not_a_port(tmp_path: Path) -> None:
    listening_file(tmp_path).parent.mkdir(parents=True)
    listening_file(tmp_path).write_text(json.dumps({"port": True, "pid": 4}), encoding="utf-8")

    assert read_listening(tmp_path) is None


def test_pid_alive_knows_this_process_and_not_a_finished_one() -> None:
    import os

    assert pid_alive(os.getpid()) is True
    assert pid_alive(0) is False and pid_alive(-5) is False
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    assert pid_alive(done.pid) is False


def test_the_predicate_module_loads_no_server_library() -> None:
    code = (
        "import sys, pa.appserver.files;"
        "print(any(m in sys.modules for m in ('uvicorn', 'starlette', 'pydantic_ai')))"
    )
    out = subprocess.run(  # noqa: S603 - this interpreter and a fixed program text
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert out.stdout.strip() == "False"
