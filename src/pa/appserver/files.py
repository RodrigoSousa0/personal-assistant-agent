"""Where the app server leaves its marks on disk, and the one test that says "John is running with
its app on" (H2a design 2).

Light on imports, on purpose: the terminal's client (`pa.cli.harness_client`) reads these files on
every question, and importing `pa.appserver.server` for them would load uvicorn and Starlette into
a session that may never ask. The files are `listening.json` (written by `john run` once the
socket is bound), `login.json` (the app's one-time sign-in code, minted by `john app`) and
`login-terminal.json` (the terminal's own slot, so opening the app never spoils a terminal's
sign-in and the reverse).
"""

from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from pa.connectors.whatsapp import write_private
from pa.ops.run_status import lock_is_held, pid_alive

__all__ = [
    "HOST",
    "RFC1918",
    "find_running_app",
    "is_rfc1918",
    "listening_file",
    "login_file",
    "read_listening",
    "terminal_login_file",
    "write_listening",
]

HOST = "127.0.0.1"  # a literal: no setting can name another address (APP-4 adds the LAN listener)

# 192.168/16, 10/8 and 172.16/12, in the order `private_address` prefers them. Written as
# (first address as a number, prefix) so no text here looks like a wildcard address.
RFC1918 = tuple(
    ipaddress.IPv4Network((first, prefix))
    for first, prefix in ((0xC0A80000, 16), (0x0A000000, 8), (0xAC100000, 12))
)


def is_rfc1918(address: str) -> bool:
    """True only for a dotted IPv4 address in 10/8, 172.16/12 or 192.168/16."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return str(ip) == address and any(ip in net for net in RFC1918)


class _AppSettings(Protocol):
    @property
    def app_enabled(self) -> bool: ...

    @property
    def app_port(self) -> int: ...

    @property
    def data_dir(self) -> Path: ...


def listening_file(data_dir: Path) -> Path:
    """Written by `john run` once the socket is bound, removed when it stops: what `john app` and
    the terminal read to know that the app is really there, and on which port."""
    return data_dir / "app" / "listening.json"


def write_listening(
    data_dir: Path, port: int, now: datetime, lan_address: str | None = None
) -> None:
    """`lan_address` is the phone listener's bound private address, present only while it serves:
    what a notice's "On your phone" link is built from (SF-c, `pa.channel.phone_link`)."""
    document: dict[str, object] = {
        "port": port,
        "pid": os.getpid(),
        "bound_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if lan_address is not None:
        document["lan_address"] = lan_address
    write_private(listening_file(data_dir), json.dumps(document))


def read_listening(data_dir: Path) -> tuple[int, int] | None:
    """`(port, pid)` from the file, or None for no file or anything damaged."""
    try:
        data = json.loads(listening_file(data_dir).read_text(encoding="utf-8"))
        port, pid = data["port"], data["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(port, int) or not isinstance(pid, int) or isinstance(port, bool):
        return None
    return port, pid


def login_file(data_dir: Path) -> Path:
    """The app's login slot: the one live code `john app` minted."""
    return data_dir / "app" / "login.json"


def terminal_login_file(data_dir: Path) -> Path:
    """The terminal's login slot. The slot that holds a code decides the session's interface."""
    return data_dir / "app" / "login-terminal.json"


def find_running_app(
    settings: _AppSettings,
    db: Path,
    *,
    held: Callable[[Path], bool] | None = None,
    alive: Callable[[int], bool] | None = None,
) -> int | None:
    """The port of the running app, or None. True only when the app is on, `john run` holds the
    instance lock of `db`, `listening.json` names the configured port and the process in it is
    alive. One predicate for `john app` and for the terminal, so they cannot disagree."""
    if not settings.app_enabled:
        return None
    listening = read_listening(settings.data_dir)
    if listening is None or listening[0] != settings.app_port:
        return None
    if not (held or lock_is_held)(db) or not (alive or pid_alive)(listening[1]):
        return None
    return listening[0]
