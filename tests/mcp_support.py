"""Shared helpers for the MCP client tests (D11.7e): the fake server's launch spec and process
checks. Synthetic; the fake server is `tests/fixtures/mcp/fake_server.py`."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from pa.mcp_client.launch import child_environment
from pa.mcp_client.runner import LaunchSpec

FAKE_SERVER = Path(__file__).parent / "fixtures" / "mcp" / "fake_server.py"


def fake_spec(
    folder: Path,
    *,
    env: Mapping[str, str] | None = None,
    secrets: Mapping[str, str] | None = None,
    name: str = "weather",
) -> LaunchSpec:
    return LaunchSpec(
        name=name,
        program=sys.executable,
        args=(str(FAKE_SERVER),),
        env=child_environment(env or {}, secrets or {}),
        folder=folder,
    )


def pid_alive(pid: int) -> bool:
    """Whether a process with this ID is running (a zombie that was never reaped counts as gone
    on Windows, where there are none)."""
    if sys.platform == "win32":  # pragma: no cover - exercised on the Windows runner
        import ctypes

        kernel32 = ctypes.windll.kernel32  # POSIX type checkers have no windll
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie answers signal 0 until it is reaped; read its state where /proc exists
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except OSError:
        return True
    return state != "Z"


def wait_until_gone(pids: list[int], seconds: float = 8.0) -> list[int]:
    """The pids still running after a bounded wait (50 checks over `seconds` at most)."""
    deadline = time.monotonic() + seconds
    alive = [p for p in pids if pid_alive(p)]
    while alive and time.monotonic() < deadline:
        time.sleep(0.1)
        alive = [p for p in alive if pid_alive(p)]
    return alive
