"""The Starlette app and the uvicorn lifecycle of the John AI app server (AD-36 sections 2-4).

`create_app` builds the app from injected read handles, so a test needs no supervisor. Every
request passes one guard, in this order: the `Host` check (421), the body-size cap by
`Content-Length` (413), the origin rule for `/api` (403), the readiness check (503), authentication
(401), then the body read (413 by bytes counted, 408 when it is too slow; a disconnect ends the
request unanswered), then the route on the buffered body. The same guard
adds the security headers to every response, including its own refusals and a crashed route, and
answers a crash with a fixed body: nothing a request or an exception said is echoed or logged.

`serve_app` runs one uvicorn server on `127.0.0.1` inside the caller's event loop. uvicorn must
not touch the process's signal handlers or its event loop (the supervisor owns both), so the
server class turns signal capture off and the socket is bound here, not by uvicorn.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import socket
import sys
from collections.abc import Callable, Generator, Mapping
from datetime import datetime
from pathlib import Path

import anyio
import anyio.abc
import anyio.to_thread
import uvicorn
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pa.appserver.api import (
    SESSION_PATH,
    BlockingRunner,
    api_routes,
    error_response,
    header_values,
)
from pa.appserver.approve import ApprovalDeps
from pa.appserver.auth import (
    API_PREFIX,
    MAX_BODY_BYTES,
    SECURITY_HEADERS,
    LoginCodes,
    Sessions,
    bearer_token,
    host_allowed,
    origin_allowed,
)
from pa.appserver.chat import ChatDeps
from pa.appserver.confirm import ConfirmDeps
from pa.appserver.views import ViewDeps
from pa.connectors.whatsapp import write_private

_LOG = logging.getLogger(__name__)

MAX_CONNECTIONS = 64
MAX_HEADER_BYTES = 16384
BODY_TIMEOUT_S = 10.0  # the whole body must arrive within this; `create_app` can shorten it
HOST = "127.0.0.1"  # a literal: no setting can name another address (APP-4 adds the LAN listener)
STATIC_DIR = Path(__file__).with_name("static")


def listening_file(data_dir: Path) -> Path:
    """Written by `john run` once the socket is bound, removed when it stops: what `john app`
    reads to know that the app is really there, and on which port."""
    return data_dir / "app" / "listening.json"


def write_listening(data_dir: Path, port: int, now: datetime) -> None:
    document = {"port": port, "pid": os.getpid(), "bound_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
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
    """Where the one live login code is kept: the same place for `john run` and `john app`."""
    return data_dir / "app" / "login.json"


# The `Content-Type` of every file the build ships, written down so the answer never depends on
# the Windows registry (which can map `.js` to `text/plain` and, under `nosniff`, break the app).
MIME_TYPES: Mapping[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}


async def _in_thread(fn: Callable[[], object]) -> object:
    return await anyio.to_thread.run_sync(fn)


class _Guard:
    """The one ASGI wrapper every request goes through (see the module text)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        port: int,
        sessions: Sessions,
        ready: Callable[[], bool],
        body_timeout_s: float = BODY_TIMEOUT_S,
    ) -> None:
        self.app = app
        self.port = port
        self.sessions = sessions
        self.ready = ready
        self.body_timeout_s = body_timeout_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return  # no WebSocket, no lifespan state: nothing else is served
        path: str = scope["path"]
        is_api = path == API_PREFIX or path.startswith(API_PREFIX + "/")
        started = False

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                names = {name for name, _ in SECURITY_HEADERS}
                if is_api:
                    names.add(b"cache-control")
                kept = [(k, v) for k, v in message["headers"] if k.lower() not in names]
                kept.extend(SECURITY_HEADERS)
                if is_api:
                    kept.append((b"cache-control", b"no-store"))
                message = {**message, "headers": kept}
            await send(message)

        try:
            refusal = self._refuse(scope, path, is_api)
            if refusal is None:
                body = await self._read_body(receive)
                if isinstance(body, Response):
                    await body(scope, receive, guarded_send)
                elif body is not None:  # None: the client left mid-body, nobody to answer
                    await self.app(scope, _replay(body, receive), guarded_send)
                return
            await refusal(scope, receive, guarded_send)
        except Exception as exc:
            _LOG.warning("a request failed (%s)", type(exc).__name__)
            if not started:
                kind = "busy" if type(exc).__module__ == "sqlite3" else "failed"
                status = 503 if kind == "busy" else 500
                await error_response(status, kind)(scope, receive, guarded_send)

    async def _read_body(self, receive: Receive) -> bytes | Response | None:
        """The whole body, counted as it arrives (a chunked body has no `Content-Length` to trust)
        and within `body_timeout_s`. A route therefore never runs on a partial or oversized body.
        Returns the bytes, a refusal (413, 408), or None when the client disconnected first."""
        chunks: list[bytes] = []
        received = 0
        outcome: bytes | Response | None = error_response(408, "slow")
        with anyio.move_on_after(self.body_timeout_s):
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    outcome = None  # http.disconnect: the client is gone
                    break
                part: bytes = message.get("body", b"")
                received += len(part)
                if received > MAX_BODY_BYTES:
                    outcome = error_response(413, "large")
                    break
                chunks.append(part)
                if not message.get("more_body", False):
                    outcome = b"".join(chunks)
                    break
        return outcome

    def _refuse(self, scope: Scope, path: str, is_api: bool) -> Response | None:
        if not host_allowed(header_values(scope, b"host"), self.port):
            return error_response(421, "host")
        lengths = header_values(scope, b"content-length")
        try:
            too_big = any(int(v) > MAX_BODY_BYTES for v in lengths)
        except ValueError:
            too_big = True
        if too_big:
            return error_response(413, "large")
        if not is_api:
            return None
        if not origin_allowed(
            header_values(scope, b"origin"), header_values(scope, b"sec-fetch-site"), self.port
        ):
            return error_response(403, "origin")
        if not self.ready():
            return error_response(503, "starting")
        if path == SESSION_PATH and scope["method"] == "POST":
            return None  # signing in needs a code, not a token
        if not self.sessions.valid(bearer_token(header_values(scope, b"authorization"))):
            return error_response(401, "signin")
        return None


def _replay(body: bytes, receive: Receive) -> Receive:
    """A `receive` that hands the app the buffered body once, then the real one (so a response
    that waits for a disconnect still hears it)."""
    sent = False

    async def replayed() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replayed


async def _http_error(_: Request, exc: Exception) -> Response:
    """Starlette's own 404 and 405 as the API's fixed bodies (no `Allow`, no echo)."""
    status = exc.status_code if isinstance(exc, HTTPException) else 500
    if status == 404:
        return error_response(404, "not_found")
    if status == 405:
        return error_response(405, "method")
    return error_response(500, "failed")


def _confined(root: Path, relative: str) -> Path | None:
    """`relative` under `root`, or None. Resolved first, then checked against the resolved root,
    so a symlink, `..`, a drive or a sibling folder that shares the prefix cannot leave it."""
    if not relative or "\\" in relative or "\0" in relative or ":" in relative:
        return None
    parts = relative.split("/")
    for part in parts:
        if not part or part.startswith(".") or part != part.rstrip(". "):
            return None
    try:
        base = root.resolve()
        target = (base / relative).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(base):
        return None
    return target


def create_app(
    *,
    deps: ViewDeps,
    logins: LoginCodes,
    sessions: Sessions,
    port: int,
    static_dir: Path = STATIC_DIR,
    ready: Callable[[], bool] = lambda: True,
    blocking: BlockingRunner = _in_thread,  # type: ignore[assignment]  # returns the thunk's value
    body_timeout_s: float = BODY_TIMEOUT_S,
    chat: ChatDeps | None = None,
    confirm: ConfirmDeps | None = None,
    approve: ApprovalDeps | None = None,
) -> Starlette:
    """The app. `deps` holds every read handle; `logins` and `sessions` the sign-in state."""

    async def static(request: Request) -> Response:
        path: str = request.scope["path"]
        if path == API_PREFIX or path.startswith(API_PREFIX + "/"):
            return error_response(404, "not_found")
        relative = path.lstrip("/")
        target = _confined(static_dir, relative) if relative else None
        if target is not None and target.suffix.lower() in MIME_TYPES and target.is_file():
            return _file(target)
        if "." in relative.rsplit("/", 1)[-1]:  # a missing asset is a 404, never the page
            return error_response(404, "not_found")
        index = _confined(static_dir, "index.html")
        if index is not None and index.is_file():
            return _file(index)
        return error_response(404, "not_found")

    routes: list[Route] = api_routes(
        deps=deps,
        logins=logins,
        sessions=sessions,
        port=port,
        blocking=blocking,
        chat=chat,
        confirm=confirm,
        approve=approve,
    )
    routes.append(Route("/{path:path}", static, methods=["GET"]))
    app = Starlette(routes=routes, exception_handlers={HTTPException: _http_error})
    app.add_middleware(
        _Guard, port=port, sessions=sessions, ready=ready, body_timeout_s=body_timeout_s
    )
    return app


def _file(target: Path) -> Response:
    media = MIME_TYPES.get(target.suffix.lower())
    if media is None:
        media = "application/octet-stream"
    return FileResponse(target, media_type=media)


# --- the uvicorn lifecycle --------------------------------------------------------------------


class _SupervisedServer(uvicorn.Server):
    """uvicorn's server without its signal handling: the supervisor owns SIGINT, SIGTERM and
    SIGBREAK, and uvicorn's `capture_signals` would replace them and re-raise one on exit."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield


def bind_loopback(port: int) -> socket.socket:
    """A listening socket on 127.0.0.1 only. Raises `OSError` when the port is taken. On Windows
    the port is taken exclusively (`SO_EXCLUSIVEADDRUSE`), so no other program can share it; on
    other systems `SO_REUSEADDR` lets a quick restart skip the old connections' wait."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.set_inheritable(False)
    except OSError:
        sock.close()
        raise
    return sock


def server_config(app: ASGIApp, port: int, shutdown_grace_s: float) -> uvicorn.Config:
    """The uvicorn settings, in one place so a test can read them. `access_log=False` and
    `log_config=None` keep request paths out of every log and leave the project's logging in
    charge; no proxy header is trusted; the graceful-shutdown wait stays inside the supervisor's
    grace so a stop is never held by an idle keep-alive connection."""
    return uvicorn.Config(
        app,
        host=HOST,
        port=port,
        loop="none",
        http="h11",  # the only parser whose header-size cap below applies
        ws="none",
        lifespan="off",
        interface="asgi3",
        log_config=None,
        access_log=False,
        proxy_headers=False,
        server_header=False,
        timeout_keep_alive=5,
        limit_concurrency=MAX_CONNECTIONS,
        h11_max_incomplete_event_size=MAX_HEADER_BYTES,
        timeout_graceful_shutdown=max(1, int(shutdown_grace_s // 2)),
    )


def _bind_failure(port: int, exc: OSError) -> str:
    taken = {errno.EADDRINUSE, errno.EACCES, 10048, 10013}  # the last two are Windows' own
    return f"port {port} in use" if exc.errno in taken else f"could not listen on port {port}"


async def serve_app(
    app: ASGIApp,
    *,
    port: int,
    shutdown_grace_s: float,
    stop: anyio.Event,
    report: Callable[[str | None], None],
) -> None:
    """Serve until `stop` is set or the task is cancelled. Never raises for a port that is taken
    or a server that dies: `report` is called with the one line to show (None once listening), and
    the other tasks of the supervisor keep running. Only cancellation passes through."""
    try:
        sock = bind_loopback(port)
    except OSError as exc:
        report(_bind_failure(port, exc))
        return
    server = _SupervisedServer(server_config(app, port, shutdown_grace_s))
    ended: str | None = None
    finished = False

    async def watch_for_stop() -> None:
        await stop.wait()
        server.should_exit = True

    async def announce_when_listening() -> None:
        for _ in range(100):
            if server.started or server.should_exit:
                break
            await anyio.sleep(0.05)
        if server.started:
            report(None)

    async def run_server(tg: anyio.abc.TaskGroup) -> None:
        nonlocal ended, finished
        try:
            await server.serve(sockets=[sock])
            finished = True
            if not stop.is_set():
                ended = "stopped; restart john run"
        except SystemExit:  # uvicorn's own failure path (a lifespan or a start error)
            finished = True
            ended = "could not start"
        except Exception as exc:
            finished = True
            _LOG.warning("the app server stopped (%s)", type(exc).__name__)
            ended = "stopped; restart john run"
        finally:
            tg.cancel_scope.cancel()

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(watch_for_stop)
            tg.start_soon(announce_when_listening)
            await run_server(tg)
        if ended is not None:
            report(ended)
    finally:
        with anyio.CancelScope(shield=True):
            if server.started and not finished:  # cancelled mid-serve: close it here
                with anyio.move_on_after(shutdown_grace_s):
                    await server.shutdown(sockets=[sock])
            sock.close()


__all__ = [
    "HOST",
    "STATIC_DIR",
    "create_app",
    "listening_file",
    "login_file",
    "read_listening",
    "serve_app",
    "server_config",
    "write_listening",
]
