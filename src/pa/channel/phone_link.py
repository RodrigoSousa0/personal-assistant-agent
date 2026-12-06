"""The "On your phone" link of a task notice (SF-c idea 11).

Code builds the URL from the app server's own record (`app/listening.json`, which names the
home-network address only while that listener serves) and the task's ID. No model or source text
is in it. Anything doubtful gives None, so a notice goes out without the line instead of with a
wrong one: no paired phone, no listener, a stale record, or an address that is not RFC 1918
(a public or loopback address is never linked).

Read only: this module never starts or opens a listener.
"""

from __future__ import annotations

import json
from pathlib import Path

from pa.appserver.files import listening_file
from pa.ops.run_status import pid_alive

__all__ = ["phone_task_link"]


# `pa.appserver.devices.devices_file`, written again because that module imports this layer
# (`tests/unit/test_phone_link.py` pins the two equal).
_DEVICES = ("app", "devices.json")


def _json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def phone_task_link(data_dir: Path | None, obligation_id: str) -> str | None:
    """`http://<address>:<port>/#/tasks/<id>` when a phone is paired and the home-network
    listener is serving, else None."""
    if data_dir is None:
        return None
    devices = _json(data_dir.joinpath(*_DEVICES))
    paired = isinstance(devices, dict) and bool(devices.get("devices"))
    record = _json(listening_file(data_dir))
    if not paired or not isinstance(record, dict):
        return None
    address, port, pid = record.get("lan_address"), record.get("port"), record.get("pid")
    if not isinstance(address, str) or not isinstance(port, int) or isinstance(port, bool):
        return None
    if not isinstance(pid, int) or isinstance(pid, bool) or not pid_alive(pid):
        return None  # a record left by a run that died
    from pa.appserver.server import is_rfc1918  # lazy: the server module is heavy

    if not is_rfc1918(address) or not 0 < port < 65536:
        return None
    return f"http://{address}:{port}/#/tasks/{obligation_id}"
