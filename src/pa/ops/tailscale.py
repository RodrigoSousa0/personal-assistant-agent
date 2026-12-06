"""The Tailscale CLI as the app's "away from home" switch (AD-41 item 4).

Only fixed commands run, with no shell: the program is one of two known install paths and the
arguments are literals plus the remote port the supervisor chose. Nothing a request, a model or a
setting names ever reaches the program, its arguments or the port. The app is never put on the
internet: the forward is a tailnet-only HTTPS forward to a loopback port.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_S = 20.0
_WINDOWS_PATH = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Tailscale"
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True, slots=True)
class Ran:
    """What a run of the CLI gave: its exit code and standard output. 127: no program."""

    code: int
    out: str


Runner = Callable[[tuple[str, ...]], Ran]


@dataclass(frozen=True, slots=True)
class TailscaleStatus:
    installed: bool
    signed_in: bool
    https_enabled: bool
    name: str | None  # this PC's tailnet HTTPS name, no trailing dot

    @property
    def ready(self) -> bool:
        return self.installed and self.signed_in and self.https_enabled and self.name is not None


def serve_on_args(port: int) -> tuple[str, ...]:
    return ("serve", "--bg", "--https=443", f"http://127.0.0.1:{port}")


def serve_off_args() -> tuple[str, ...]:
    return ("serve", "--https=443", "off")


def command_text(args: tuple[str, ...]) -> str:
    """The exact command the confirmation card shows."""
    return " ".join(("tailscale", *args))


def system_runner(args: tuple[str, ...]) -> Ran:
    """Runs `tailscale <args>` from a known install path (never a PATH lookup of anything else)."""
    program = shutil.which("tailscale") or (
        str(_WINDOWS_PATH / "tailscale.exe")
        if (_WINDOWS_PATH / "tailscale.exe").is_file()
        else None
    )
    if program is None:
        return Ran(127, "")
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, fixed arguments, no shell
            [program, *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return Ran(127, "")
    return Ran(done.returncode, done.stdout)


def _host_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().rstrip(".").lower()
    labels = text.split(".")
    if len(text) > 253 or len(labels) < 3 or not all(_LABEL.fullmatch(x) for x in labels):
        return None
    return text


def read_status(run: Runner) -> TailscaleStatus:
    """`tailscale status --json`: installed, signed in, HTTPS certificates enabled for the tailnet
    (the name is one of `CertDomains`), and this machine's name."""
    ran = run(("status", "--json"))
    if ran.code == 127:
        return TailscaleStatus(False, False, False, None)
    try:
        data = json.loads(ran.out)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return TailscaleStatus(True, False, False, None)
    signed_in = data.get("BackendState") == "Running"
    domains = data.get("CertDomains")
    certs = {n for n in map(_host_name, domains) if n} if isinstance(domains, list) else set()
    me = data.get("Self")
    own = _host_name(me.get("DNSName")) if isinstance(me, dict) else None
    https = own is not None and own in certs
    return TailscaleStatus(True, signed_in, https, own)


def turn_on(run: Runner, port: int) -> bool:
    return run(serve_on_args(port)).code == 0


def turn_off(run: Runner) -> bool:
    return run(serve_off_args()).code == 0


__all__ = [
    "Ran",
    "Runner",
    "TailscaleStatus",
    "command_text",
    "read_status",
    "serve_off_args",
    "serve_on_args",
    "system_runner",
    "turn_off",
    "turn_on",
]
