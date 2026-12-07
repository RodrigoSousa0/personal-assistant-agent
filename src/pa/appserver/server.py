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

APP-4 (AD-39) adds `LanListener`: the same app on this PC's RFC 1918 address and the same port,
open while a phone is paired or a pairing is live. Which listener a request came in on is read from
the socket uvicorn accepted it on (`scope["server"]`), never from a header: the network listener
takes only device tokens, serves `POST /api/v1/pair` and never the sign-in or device routes, and
every other write there must be signed by the phone (`Devices.verify`), else a fixed 401 before any
route runs; a signed write stands as loopback for that request. So no unsigned `lan` turn is ever
stored, and none can reach recall (AD-38 S5, closed here by the integration owner's decision).
"""

from __future__ import annotations

import contextlib
import errno
import ipaddress
import logging
import socket
import sqlite3
import sys
from collections.abc import Callable, Collection, Generator, Mapping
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
    SessionInfo,
    SessionOrigin,
    Sessions,
    bearer_token,
    host_allowed,
    origin_allowed,
    request_session,
)
from pa.appserver.chat import ChatDeps
from pa.appserver.confirm import ConfirmDeps
from pa.appserver.devices import PAIR_PATH, SIGNED_HEADERS, Devices, device_routes
from pa.appserver.discovery import Announcer
from pa.appserver.files import (
    HOST,
    RFC1918,
    is_rfc1918,
    listening_file,
    login_file,
    read_listening,
    terminal_login_file,
    write_listening,
)
from pa.appserver.remote import (
    RemoteControl,
    remote_host_allowed,
    remote_origin_allowed,
    remote_routes,
)
from pa.appserver.setup import SETUP_PREFIX, SetupDeps
from pa.appserver.views import ViewDeps
from pa.core.clock import Clock
from pa.core.models import OwnerInterface
from pa.ops.logging import log_activity

_LOG = logging.getLogger(__name__)

MAX_CONNECTIONS = 64
MAX_HEADER_BYTES = 16384
BODY_TIMEOUT_S = 10.0  # the whole body must arrive within this; `create_app` can shorten it
STATIC_DIR = Path(__file__).with_name("static")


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


REMOTE = "remote"  # `_where` for the tailnet listener (AD-41); no address can be this text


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
        devices: Devices | None = None,
        lan: LanListener | None = None,
        remote: RemoteListener | None = None,
    ) -> None:
        self.remote = remote
        self.app = app
        self.port = port
        self.sessions = sessions
        self.ready = ready
        self.body_timeout_s = body_timeout_s
        self.devices = devices
        self.lan = lan

    def _where(self, scope: Scope) -> str | None:
        """`HOST` for the loopback listener, the network listener's address for that one, None
        for a socket this server does not know (refused)."""
        server = scope.get("server")
        address = server[0] if server else None
        remote = self.remote
        # AD-41: the remote listener is loopback too, told apart by the port it accepted on.
        if remote is not None and address == HOST and server and server[1] == remote.port:
            return REMOTE
        if address == HOST:
            return HOST
        lan = self.lan
        if lan is not None and lan.address is not None and address == lan.address:
            return address
        return None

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
            where = self._where(scope)
            lan = None if where == HOST else where
            refusal = self._refuse(scope, path, is_api, lan)
            device: str | None = None
            token = bearer_token(header_values(scope, b"authorization"))
            if refusal is None and lan is not None and is_api and path != PAIR_PATH:
                devices = self.devices
                if devices is not None:  # `_refuse` already answered a listener without them
                    device = await anyio.to_thread.run_sync(lambda: devices.authenticate(token))
                if device is None:
                    refusal = error_response(401, "signin")
            if refusal is None:
                body = await self._read_body(receive)
                if isinstance(body, Response):
                    await body(scope, receive, guarded_send)
                elif body is not None:  # None: the client left mid-body, nobody to answer
                    if device is None or token is None:
                        await self.app(scope, _replay(body, receive), guarded_send)
                        return
                    since = self.remote if where == REMOTE else self.lan
                    info = await self._device_session(
                        scope, device, body, since.started_at if since is not None else None
                    )
                    if info is None:
                        await error_response(401, "signature")(scope, receive, guarded_send)
                        return
                    with request_session(token, info):
                        await self.app(scope, _replay(body, receive), guarded_send)
                return
            await refusal(scope, receive, guarded_send)
        except Exception as exc:
            _LOG.warning("a request failed (%s)", type(exc).__name__)
            if not started:
                kind = "busy" if isinstance(exc, sqlite3.Error) else "failed"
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

    async def _device_session(
        self, scope: Scope, device: str, body: bytes, since: datetime | None
    ) -> SessionInfo | None:
        """A paired phone's standing for this request: `lan` for a read it signed, `loopback` for a
        write it signed, None (the fixed 401) for anything unsigned or badly signed: an unsigned
        request never reaches a route, so no unsigned `lan` turn is stored or recalled."""
        lan_only = SessionInfo(OwnerInterface.APP, SessionOrigin.LAN)
        headers: dict[bytes, list[bytes]] = {}
        for name, value in scope["headers"]:
            if name in SIGNED_HEADERS:
                headers.setdefault(name, []).append(value)
        devices = self.devices
        if not headers or devices is None:  # only a network listener has devices
            return None
        # A read is signed too, so a token sniffed on plain HTTP reads nothing; its nonce is not
        # kept, since replaying a read within the skew window returns only what was on the wire.
        read = scope["method"] in {"GET", "HEAD"}
        raw_path: bytes = scope.get("raw_path") or scope["path"].encode("utf-8")
        query: bytes = scope.get("query_string", b"")
        signed_path = (raw_path + (b"?" + query if query else b"")).decode("latin-1")
        good = await anyio.to_thread.run_sync(
            lambda: devices.verify(
                device, scope["method"], signed_path, headers, body, since, remember=not read
            )
        )
        if not good:
            return None
        if read:
            return lan_only
        log_activity("app", "device_write", ref=device)
        return SessionInfo(OwnerInterface.APP, SessionOrigin.LOOPBACK)

    def _refuse(
        self, scope: Scope, path: str, is_api: bool, lan: str | None = None
    ) -> Response | None:
        if self._where(scope) is None:
            return error_response(421, "host")
        remote = self.remote
        if lan == REMOTE:
            host_ok = remote_host_allowed(header_values(scope, b"host"), remote and remote.name)
        else:
            host_ok = host_allowed(header_values(scope, b"host"), self.port, lan)
        if not host_ok:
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
        origins, fetch_site = (
            header_values(scope, b"origin"),
            header_values(scope, b"sec-fetch-site"),
        )
        if lan == REMOTE:
            origin_ok = remote_origin_allowed(origins, fetch_site, remote and remote.name)
        else:
            origin_ok = origin_allowed(origins, fetch_site, self.port, lan)
        if not origin_ok:
            return error_response(403, "origin")
        if not self.ready():
            return error_response(503, "starting")
        if lan is not None:
            # AD-40: setup is the computer's, whatever the request carries. Decided here, on the
            # listener, so a signed phone write (which stands as loopback) never reaches it.
            if path == SETUP_PREFIX or path.startswith(SETUP_PREFIX + "/"):
                return error_response(403, "desktop_only")
            # The network listener: pairing without a token; sign-in and device management never
            # (they stay on loopback); everything else needs a device token, checked by the caller.
            local_only = (
                path == SESSION_PATH
                or path.startswith("/api/v1/devices")
                or path.startswith("/api/v1/setup")
            )
            if self.devices is None or local_only:
                return error_response(404, "not_found")
            return None
        if path == PAIR_PATH:
            return error_response(404, "not_found")  # pairing is the network listener's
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
    terminal_logins: LoginCodes | None = None,
    devices: Devices | None = None,
    lan: LanListener | None = None,
    remote: RemoteControl | None = None,
    setup: SetupDeps | None = None,
) -> Starlette:
    """The app. `deps` holds every read handle; `logins` and `sessions` the sign-in state;
    `devices` and `lan` the paired phones and their listener (None: no phone can pair); `setup`
    the desktop-only setup routes (None: none are served)."""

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
        terminal_logins=terminal_logins,
        setup=setup,
    )
    routes += device_routes(
        devices=devices,
        lan=lan,
        sessions=sessions,
        blocking=blocking,
        port=port,
        remote=remote.listener if remote is not None else None,
    )
    routes += remote_routes(
        control=remote,
        sessions=sessions,
        blocking=blocking,
        holds=setup.holds if setup is not None else None,
    )
    routes.append(Route("/{path:path}", static, methods=["GET"]))
    app = Starlette(routes=routes, exception_handlers={HTTPException: _http_error})
    app.add_middleware(
        _Guard,
        port=port,
        sessions=sessions,
        ready=ready,
        body_timeout_s=body_timeout_s,
        devices=devices,
        lan=lan,
        remote=remote.listener if remote is not None else None,
    )
    return app


def _file(target: Path) -> Response:
    media = MIME_TYPES.get(target.suffix.lower())
    if media is None:
        media = "application/octet-stream"
    # The page names hashed asset files: a cached copy after an update asks for files that are gone.
    fresh = {"Cache-Control": "no-cache"} if target.suffix.lower() == ".html" else None
    return FileResponse(target, media_type=media, headers=fresh)


# --- the uvicorn lifecycle --------------------------------------------------------------------


class _SupervisedServer(uvicorn.Server):
    """uvicorn's server without its signal handling: the supervisor owns SIGINT, SIGTERM and
    SIGBREAK, and uvicorn's `capture_signals` would replace them and re-raise one on exit."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield


def private_address(
    route_probe: Callable[[], str | None] | None = None,
    host_addresses: Callable[[], list[str]] | None = None,
) -> str | None:
    """This PC's RFC 1918 address for the phone, or None when it has none. First the address the
    default route leaves from (a UDP `connect` sends no packet); else the host's own addresses,
    192.168/16 first (home Wi-Fi), then 10/8, then 172.16/12 (often a virtual adapter)."""
    probed = (route_probe or _route_address)()
    if probed is not None and is_rfc1918(probed):
        return probed
    found = [a for a in (host_addresses or _host_addresses)() if is_rfc1918(a)]
    for net in RFC1918:
        for address in found:
            if ipaddress.IPv4Address(address) in net:
                return address
    return None


def _route_address() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # TEST-NET-1: never a real host, and UDP sends nothing
            return str(probe.getsockname()[0])
    except OSError:
        return None


def _host_addresses() -> list[str]:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return [str(info[4][0]) for info in infos]


def bind_loopback(port: int) -> socket.socket:
    return bind_listener(HOST, port)


def bind_listener(host: str, port: int) -> socket.socket:
    """A listening socket on 127.0.0.1 or one RFC 1918 address, never a wildcard or public one
    (`ValueError`). Raises `OSError` when the port is taken. On Windows the port is taken
    exclusively (`SO_EXCLUSIVEADDRUSE`), so no other program can share it; on other systems
    `SO_REUSEADDR` lets a quick restart skip the old connections' wait."""
    if host != HOST and not is_rfc1918(host):
        raise ValueError("the app listens only on loopback or a private address")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.set_inheritable(False)
    except OSError:
        sock.close()
        raise
    return sock


def server_config(app: ASGIApp, port: int, shutdown_grace_s: float) -> uvicorn.Config:
    """The uvicorn settings, in one place so a test can read them. `access_log=False` and
    `log_config=None` keep request paths out of every log and leave the project's logging in
    charge; no proxy header is trusted; the graceful-shutdown wait stays inside the supervisor's
    grace so a stop is never held by an idle keep-alive connection. `host` is the loopback literal
    for both listeners: uvicorn never binds (`serve_app` hands it the socket), so the network
    listener's address lives only in `bind_listener`."""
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
    host: str = HOST,
) -> None:
    """Serve until `stop` is set or the task is cancelled. Never raises for a port that is taken
    or a server that dies: `report` is called with the one line to show (None once listening), and
    the other tasks of the supervisor keep running. Only cancellation passes through."""
    try:
        sock = bind_listener(host, port)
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
        # No cap: a slow start-up (a cold disk, a long migration) must still announce.
        # `run_server` cancels the group when it ends, so this cannot outlive the server.
        while not (server.started or server.should_exit):  # noqa: ASYNC110 - uvicorn has flags, no event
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


class LanListener:
    """The network listener's lifecycle (AD-39 items 1 and 5). `open` picks the address and asks
    for the listener; `close` stops it; `run`, one task of the supervisor, serves while asked.
    Everything but `run` is called on the event loop's thread, so the flags need no lock."""

    def __init__(
        self,
        *,
        port: int,
        clock: Clock,
        shutdown_grace_s: float,
        pick: Callable[[], str | None] | None = None,
        report: Callable[[str | None], None] = lambda _detail: None,
        stopped: Callable[[], None] = lambda: None,
        announcer: Announcer | None = None,
    ) -> None:
        self.port = port
        self.address: str | None = None
        self.started_at: datetime | None = None
        self._clock = clock
        self._grace = shutdown_grace_s
        self._pick = pick if pick is not None else private_address
        self._report = report
        self._stopped = stopped
        self._wanted = False
        self._close_at: tuple[datetime, Devices] | None = None
        self._move_to: str | None = None
        self._changed: anyio.Event | None = None
        self._announcer = announcer
        self._bound: anyio.Event | None = None

    def _kick(self) -> None:
        if self._changed is not None:
            self._changed.set()

    def open(self, allowed: Collection[str] | None = None) -> str | None:
        """The address the listener serves (or will), or None when this PC has no private one, or
        none in `allowed` (the networks a phone was paired on; None: any). The address is picked
        again on every call, so a laptop that moved from home to campus pairs on the campus
        address, and a listener still serving the old one moves to the new one."""
        picked = self._pick()
        if picked is None or not is_rfc1918(picked):
            return None
        if allowed is not None and picked not in allowed:
            return None
        if self.address is None:
            self.address = picked
        elif picked != self.address or self._move_to is not None:
            # `run` stops the old server and serves this address next; a pending move is always
            # replaced, even by the old address, so the server restarts and `started_at` returns.
            self._move_to = picked
            self.started_at = None  # `wait_listening` waits for the new address
        self._wanted = True
        self._close_at = None
        self._kick()
        return picked

    def close(self) -> None:
        self._wanted = False
        self._kick()

    def close_after(self, when: datetime, devices: Devices) -> None:
        """Stop at `when` unless a device is paired by then (an unused pairing code)."""
        self._close_at = (when, devices)
        self._kick()

    async def wait_listening(self, timeout_s: float = 5.0) -> bool:
        with anyio.move_on_after(timeout_s):
            while self._wanted and self.started_at is None:  # noqa: ASYNC110 - flags set by uvicorn's report
                await anyio.sleep(0.02)
        return self.started_at is not None

    def _on_report(self, detail: str | None) -> None:
        if detail is None:
            self.started_at = self._clock.now()
            log_activity("app", "lan_listening")
            if self._bound is not None:
                self._bound.set()
        else:
            self._wanted = False  # a taken port or a dead server: not retried until asked again
            log_activity("app", "lan_not_listening")
        self._report(detail)

    async def _until_changed(self, stop: anyio.Event, timeout_s: float | None) -> None:
        changed = self._changed = anyio.Event()
        async with anyio.create_task_group() as tg:
            if timeout_s is not None:
                tg.cancel_scope.deadline = anyio.current_time() + max(0.0, timeout_s)

            async def ended(event: anyio.Event) -> None:
                await event.wait()
                tg.cancel_scope.cancel()

            tg.start_soon(ended, changed)
            tg.start_soon(ended, stop)

    def _due_in(self) -> float | None:
        if self._close_at is None:
            return None
        when, devices = self._close_at
        if len(devices) > 0:
            self._close_at = None
            return None
        return (when - self._clock.now()).total_seconds()

    async def run(self, app: ASGIApp, stop: anyio.Event) -> None:
        while not stop.is_set():
            if not self._wanted or self.address is None:
                await self._until_changed(stop, None)
                continue
            server_stop = anyio.Event()
            bound = self._bound = anyio.Event()
            address = self.address

            async def announce(bound: anyio.Event, address: str, server_stop: anyio.Event) -> None:
                # Announce once the socket is bound; withdraw when this server stops or moves.
                if self._announcer is None:
                    return
                await bound.wait()
                try:
                    await self._announcer.announce(address, self.port)
                    await server_stop.wait()
                finally:
                    with anyio.CancelScope(shield=True):
                        await self._announcer.withdraw()

            async def watch(server_stop: anyio.Event) -> None:
                while self._wanted and self._move_to is None and not stop.is_set():
                    due = self._due_in()
                    if due is not None and due <= 0:
                        self._wanted = False
                        break
                    await self._until_changed(stop, due)
                server_stop.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(watch, server_stop)
                tg.start_soon(announce, bound, address, server_stop)
                await serve_app(
                    app,
                    port=self.port,
                    shutdown_grace_s=self._grace,
                    stop=server_stop,
                    report=self._on_report,
                    host=self.address,
                )
                tg.cancel_scope.cancel()
            self.address, self._move_to = self._move_to, None
            self.started_at = None
            self._close_at = None
            self._stopped()


class RemoteListener(LanListener):
    """The listener `tailscale serve` forwards the tailnet's HTTPS to (AD-41): `127.0.0.1` at its
    own port, so a request on it has the home-network listener's rights, told apart from the
    desktop by the port the socket accepted it on. `name` is the PC's tailnet name, the only Host
    and Origin it accepts; without one it answers nothing."""

    def __init__(
        self,
        *,
        port: int,
        clock: Clock,
        shutdown_grace_s: float,
        report: Callable[[str | None], None] = lambda _detail: None,
    ) -> None:
        super().__init__(port=port, clock=clock, shutdown_grace_s=shutdown_grace_s, report=report)
        self.name: str | None = None

    @property
    def active(self) -> bool:
        return self._wanted and self.name is not None

    def open(self, allowed: Collection[str] | None = None) -> str | None:
        self.address = HOST
        self._wanted = True
        self._close_at = None
        self._kick()
        return HOST


__all__ = [
    "HOST",
    "STATIC_DIR",
    "LanListener",
    "RemoteListener",
    "create_app",
    "listening_file",
    "login_file",
    "private_address",
    "read_listening",
    "serve_app",
    "server_config",
    "terminal_login_file",
    "write_listening",
]
