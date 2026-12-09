"""The "On your phone" link of a task notice (SF-c idea 11).

Code builds the URL from the app server's own record (`app/listening.json`, which names the
home-network address only while that listener serves) and the task's ID. No model or source text
is in it. Anything doubtful gives None, so a notice goes out without the line instead of with a
wrong one: no paired phone, no listener, a stale record, or an address that is not RFC 1918
(a public or loopback address is never linked).

Read only: this module never starts or opens a listener.
"""

from __future__ import annotations

import ctypes
import json
import re
from pathlib import Path

from pa.appserver.files import is_rfc1918, listening_file
from pa.ops.run_status import pid_alive

__all__ = ["phone_task_link", "phone_tasks_link"]


# `pa.appserver.devices.devices_file`, written again because that module imports this layer
# (`tests/unit/test_phone_link.py` pins the two equal).
_DEVICES = ("app", "devices.json")


# An obligation ID is `obl_` and hex; this is the shape of any ID that may enter a URL.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_PID = 2**31  # a larger value is damage, and `pid_alive` raises on it on Windows


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid < _MAX_PID:
        return False
    try:
        return pid_alive(pid)
    except (OverflowError, ValueError, ctypes.ArgumentError):
        return False


def _json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def phone_task_link(data_dir: Path | None, obligation_id: str) -> str | None:
    """`http://<address>:<port>/#/tasks/<id>` when a phone is paired and the home-network
    listener is serving, else None."""
    if _ID.fullmatch(obligation_id) is None:
        return None
    base = _app_base(data_dir)
    return None if base is None else f"{base}/#/tasks/{obligation_id}"


def phone_tasks_link(data_dir: Path | None) -> str | None:
    """`http://<address>:<port>/#/tasks`, the task list, under the same conditions."""
    base = _app_base(data_dir)
    return None if base is None else f"{base}/#/tasks"


def _app_base(data_dir: Path | None) -> str | None:
    if data_dir is None:
        return None
    devices = _json(data_dir.joinpath(*_DEVICES))
    paired = isinstance(devices, dict) and bool(devices.get("devices"))
    record = _json(listening_file(data_dir))
    if not paired or not isinstance(record, dict):
        return None
    address, port = record.get("lan_address"), record.get("port")
    if not isinstance(address, str) or not isinstance(port, int) or isinstance(port, bool):
        return None
    if not _alive(record.get("pid")):
        return None  # a record left by a run that died, or a damaged pid
    if not is_rfc1918(address) or not 0 < port < 65536:
        return None
    return f"http://{address}:{port}"
