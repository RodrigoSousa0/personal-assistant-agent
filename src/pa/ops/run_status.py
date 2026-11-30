"""The `pa run` status file and whether it can be believed (D3.14 item 6).

`pa run` keeps `<database>.run-status.json` beside the database (state plus content-free health
lines). A process that dies leaves `state: running` behind, so the file alone proves nothing: the
only proof that a supervisor is alive is that it holds the instance lock. `read_run_view` pairs
the two and says "running" only while the lock is held; otherwise whatever the file says is
reported as stale.

The lock is probed by trying to take it for an instant. That also answers correctly from inside
`pa run` itself (the owner's `/status` is answered by that process): the probe uses a second file
handle, and both Windows byte-range locks and `flock` refuse it while the first holds the lock.
A lock file that does not exist is never created by a probe: nothing has ever run there.

This module imports neither the supervisor nor the channel, so both can use it.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pa.core.results import PaError
from pa.ops.backup import LOCK_SUFFIX, instance_lock

__all__ = [
    "MODEL_STATES",
    "STATUS_FILE_SUFFIX",
    "RuntimeView",
    "lock_is_held",
    "pid_alive",
    "read_run_status",
    "read_run_view",
    "status_file_path",
]

STATUS_FILE_SUFFIX = ".run-status.json"
_MAX_LINES = 40  # a damaged file must not become a huge reply
_MAX_LINE_CHARS = 200
MAX_STATUS_BYTES = 64 * 1024  # a real file is a few hundred bytes
# The only states the supervisor writes. Anything else in the file is damage or tampering and is
# shown as "unknown", never echoed.
KNOWN_STATES = frozenset({"starting", "running", "stopped"})
# What the supervisor may record of the local model (`RuntimeHealth.set_model` writes them).
MODEL_STATES = frozenset({"resident", "loading", "unavailable"})


def status_file_path(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + STATUS_FILE_SUFFIX)


def read_run_status(db_path: Path) -> dict[str, object] | None:
    """The status file `pa run` keeps beside the database, or None when absent or unreadable."""
    try:
        with status_file_path(db_path).open("rb") as stream:
            raw = stream.read(MAX_STATUS_BYTES + 1)
        if len(raw) > MAX_STATUS_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def lock_is_held(db_path: Path) -> bool:
    """True while some process (this one included) holds the instance lock of `db_path`."""
    try:
        resolved = db_path.resolve()
    except OSError:
        return False
    if not resolved.with_name(resolved.name + LOCK_SUFFIX).exists():
        return False
    try:
        with instance_lock(db_path):
            return False
    except PaError:
        return True
    except OSError:
        return False  # cannot tell: never claim a run that was not proven


def pid_alive(pid: int) -> bool:
    """Is there a live process with this ID? (`os.kill(pid, 0)` would end it on Windows.)"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = getattr(ctypes, "windll").kernel32  # noqa: B009 - absent off Windows
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


@dataclass(frozen=True, slots=True)
class RuntimeView:
    """What `/status` may say about the supervisor. `lines` are content-free health lines and
    are empty unless `running` (a stale file's lines describe a process that is gone)."""

    running: bool
    state: str | None  # what the file says, even when stale
    updated_at: datetime | None
    lines: tuple[str, ...]
    # What the supervisor last found of the local model (`resident`, `loading`, `unavailable`)
    # and when: a record of its own model steps, never a live probe (D11.9c seam c).
    model: str | None = None
    model_checked_at: datetime | None = None


def read_run_view(db_path: Path) -> RuntimeView:
    held = lock_is_held(db_path)
    data = read_run_status(db_path)
    state: str | None = None
    updated: datetime | None = None
    lines: tuple[str, ...] = ()
    if data is not None:
        raw_state = data.get("state")
        if isinstance(raw_state, str):
            state = raw_state if raw_state in KNOWN_STATES else "unknown"
        raw_time = data.get("updated_at")
        if isinstance(raw_time, str):
            try:
                parsed = datetime.fromisoformat(raw_time)
            except ValueError:
                parsed = None
            updated = parsed if parsed is not None and parsed.tzinfo is not None else None
        raw_lines = data.get("lines")
        if isinstance(raw_lines, list):
            lines = tuple(
                item[:_MAX_LINE_CHARS] for item in raw_lines[:_MAX_LINES] if isinstance(item, str)
            )
    model, model_at = _model_of(data)
    return RuntimeView(held, state, updated, lines if held else (), model, model_at)


def _model_of(data: dict[str, object] | None) -> tuple[str | None, datetime | None]:
    """The model record of the status file; anything else in it is damage and reads as unknown."""
    raw = None if data is None else data.get("model")
    if not isinstance(raw, dict):
        return None, None
    state = raw.get("state")
    if state not in MODEL_STATES:
        return None, None
    checked: datetime | None = None
    stamp = raw.get("checked_at")
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError:
            parsed = None
        checked = parsed if parsed is not None and parsed.tzinfo is not None else None
    return str(state), checked
