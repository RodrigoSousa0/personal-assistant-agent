"""The app away from home, through the owner's tailnet (AD-41).

Three parts. (1) The `Host` and `Origin` rules of the remote listener: only the PC's tailnet HTTPS
name. (2) `RemoteControl`, the desktop switch: status, and "turn on / off" held behind a one-use
confirmation that shows the exact fixed command (`pa.ops.tailscale`). (3) The desktop-only routes
under `/api/v1/setup/remote`. A request that came in on the remote listener never reaches them:
the guard keeps `/api/v1/setup` off every network listener.

The held confirmation here is this module's own small book (one use, five minutes, the owner is
the desktop session). It is not yet a kind of the shared confirmation desk; see the slice report.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from pa.appserver.api import (
    BlockingRunner,
    error_response,
    header_values,
    json_document,
    json_response,
    load_object,
)
from pa.appserver.auth import SessionOrigin, Sessions, bearer_token
from pa.connectors.whatsapp import write_private
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.ops.logging import log_activity
from pa.ops.tailscale import (
    Runner,
    command_text,
    read_status,
    serve_off_args,
    serve_on_args,
    turn_off,
    turn_on,
)

if TYPE_CHECKING:
    from pa.appserver.server import RemoteListener

REMOTE_SETUP = "/api/v1/setup/remote"
HOLD_TTL = timedelta(minutes=5)
MAX_HELD = 4


def remote_host_allowed(values: Iterable[bytes], name: str | None) -> bool:
    """Exactly one `Host` header, equal to the tailnet name (case-insensitive, no port)."""
    found = list(values)
    if name is None or len(found) != 1:
        return False
    try:
        return found[0].decode("ascii").lower() == name
    except UnicodeDecodeError:
        return False


def remote_origin_allowed(origins: list[bytes], fetch_site: list[bytes], name: str | None) -> bool:
    """The `/api` rule of the loopback listener, with `https://<tailnet name>` as the one origin."""
    if name is None or len(origins) > 1 or len(fetch_site) > 1:
        return False
    if origins and origins[0].decode("ascii", "replace").lower() != f"https://{name}":
        return False
    return not fetch_site or fetch_site[0].decode("ascii", "replace").lower() in {
        "same-origin",
        "none",
    }


def remote_state_file(data_dir: Path) -> Path:
    return data_dir / "app" / "remote.json"


def pair_url(name: str, code: str, secret: str) -> str:
    return f"https://{name}/pair#c={code}&s={secret}"


@dataclass(slots=True)
class RemoteControl:
    """What the desktop switch needs. `listener` is the remote listener the runtime owns."""

    listener: RemoteListener
    clock: Clock
    state_file: Path
    run: Runner
    _held: dict[str, tuple[bool, datetime]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def wanted(self) -> bool:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and data.get("on") is True

    def _remember(self, on: bool) -> None:
        write_private(self.state_file, json.dumps({"on": on}))

    def restore(self) -> bool:
        """At start-up: listen again when remote access was left on and Tailscale still says so."""
        if not self.wanted():
            return False
        status = read_status(self.run)
        if not status.ready:
            return False
        self.listener.name = status.name
        self.listener.open()
        return True

    def status(self) -> dict[str, object]:
        s = read_status(self.run)
        port = self.listener.port
        return {
            "schema": 1,
            "installed": s.installed,
            "signed_in": s.signed_in,
            "https_enabled": s.https_enabled,
            "name": s.name,
            "on": self.listener.active,
            "command_on": command_text(serve_on_args(port)),
            "command_off": command_text(serve_off_args()),
        }

    def hold(self, on: bool) -> tuple[str, str] | None:
        """A confirmation id and the exact command, or None when the PC is not ready to turn on."""
        if on and not read_status(self.run).ready:
            return None
        args = serve_on_args(self.listener.port) if on else serve_off_args()
        now = self.clock.now()
        with self._lock:
            self._held = {k: v for k, v in self._held.items() if v[1] > now}
            if len(self._held) >= MAX_HELD:
                self._held.pop(next(iter(self._held)))
            key = secrets.token_urlsafe(16)
            self._held[key] = (on, now + HOLD_TTL)
        return key, command_text(args)

    def confirm(self, key: str) -> bool | None:
        """Run the held command once. Returns the new state, or None for an unknown, used or
        expired id, a failed command, or a PC that stopped being ready."""
        with self._lock:
            held = self._held.pop(key, None)
        if held is None or held[1] <= self.clock.now():
            return None
        if held[0]:
            status = read_status(self.run)
            if not status.ready or not turn_on(self.run, self.listener.port):
                return None
            self.listener.name = status.name
            self._remember(True)
            self.listener.open()
            log_activity("app", "remote_on")
            return True
        self.listener.close()  # closed first: a failed command never leaves the listener open
        self._remember(False)
        self.listener.name = None
        log_activity("app", "remote_off")
        return False if turn_off(self.run) else None


def remote_routes(
    *, control: RemoteControl | None, sessions: Sessions, blocking: BlockingRunner
) -> list[Route]:
    if control is None:
        return []

    def desktop(request: Request) -> bool:
        info = sessions.info(bearer_token(header_values(request.scope, b"authorization")))
        return (
            info is not None
            and info.origin is SessionOrigin.LOOPBACK
            and info.interface is OwnerInterface.APP
        )

    async def get_status(request: Request) -> Response:
        if not desktop(request):
            return error_response(403, "lan_read_only")
        return json_response(200, json_document(await blocking(control.status)))

    def held(on: bool) -> Callable[[Request], Coroutine[None, None, Response]]:
        async def handler(request: Request) -> Response:
            if not desktop(request):
                return error_response(403, "lan_read_only")
            made = await blocking(lambda: control.hold(on))
            if made is None:
                return error_response(409, "remote_not_ready")
            key, command = made
            body = {"schema": 1, "confirmation_id": key, "command": command}
            return json_response(202, json_document(body))

        return handler

    async def confirm(request: Request) -> Response:
        if not desktop(request):
            return error_response(403, "lan_read_only")
        document = load_object(await request.body()) or {}
        key = document.get("confirmation_id")
        if not isinstance(key, str) or not 1 <= len(key) <= 64:
            return error_response(409, "remote_failed")
        state = await blocking(lambda: control.confirm(key))
        if state is None:
            return error_response(409, "remote_failed")
        return json_response(200, json_document({"schema": 1, "on": state}))

    return [
        Route(REMOTE_SETUP, get_status, methods=["GET"]),
        Route(f"{REMOTE_SETUP}/on", held(True), methods=["POST"]),
        Route(f"{REMOTE_SETUP}/off", held(False), methods=["POST"]),
        Route(f"{REMOTE_SETUP}/confirm", confirm, methods=["POST"]),
    ]


__all__ = [
    "REMOTE_SETUP",
    "RemoteControl",
    "pair_url",
    "remote_host_allowed",
    "remote_origin_allowed",
    "remote_routes",
    "remote_state_file",
]
