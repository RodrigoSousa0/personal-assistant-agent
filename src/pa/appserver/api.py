"""The routes of the app API (`docs/slices/APP-api-v1.md`): nine reads, the two session writes
and the three chat routes (`pa.appserver.chat`).

A handler does no work of its own. It runs one function of `pa.appserver.views` in a worker
thread (the views block on SQLite; the supervisor's event loop must not) and answers its JSON, or
a fixed error. The owner is never read from a request: `ViewDeps` carries the one context.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import Scope

from pa.appserver import views
from pa.appserver.auth import (
    LoginCodes,
    SessionOrigin,
    Sessions,
    bearer_token,
    error_body,
)
from pa.appserver.views import ViewDeps
from pa.core.models import OwnerInterface

if TYPE_CHECKING:
    from pa.appserver.approve import ApprovalDeps
    from pa.appserver.chat import ChatDeps
    from pa.appserver.confirm import ConfirmDeps
    from pa.appserver.setup import SetupDeps

_LOG = logging.getLogger(__name__)

SESSION_PATH = "/api/v1/session"
JSON_TYPE = "application/json; charset=utf-8"
MAX_ID_CHARS = 80
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

BlockingRunner = Callable[[Callable[[], Any]], Awaitable[Any]]

# The AD-38 capabilities `/me.features` may list, in this order. Each slice adds its entry
# where it registers its routes; the closed list lives here and not in `chat.py`.
FEATURES = ("chat", "commands", "confirmations", "approvals", "activity")

# The read routes, by their path under /api/v1 and the name of the view that answers. The only table
# of them; the view is looked up when a request arrives, so a test can replace one.
READ_VIEWS: tuple[str, ...] = (
    "me",
    "status",
    "today",
    "tasks",
    "inbox",
    "memory",
    "agents",
    "sources",
)


def id_ok(text: str) -> bool:
    """An action or confirmation ID in a path: 1 to 80 characters of `A-Z a-z 0-9 _ -`. A bad shape
    and an unknown ID give the same `404`, with no read."""
    return bool(text) and len(text) <= MAX_ID_CHARS and set(text) <= _ID_CHARS


def json_response(status: int, body: bytes) -> Response:
    return Response(body, status_code=status, media_type=JSON_TYPE)


def error_response(status: int, kind: str) -> Response:
    return json_response(status, error_body(kind))


def header_values(scope: Scope, name: bytes) -> list[bytes]:
    return [v for k, v in scope["headers"] if k == name]


def json_document(body: dict[str, object]) -> bytes:
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_object(raw: bytes) -> dict[str, object] | None:
    """A JSON object from a request body, else None (bad bytes, bad JSON, or not an object)."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def api_routes(
    *,
    deps: ViewDeps,
    logins: LoginCodes,
    sessions: Sessions,
    port: int,
    blocking: BlockingRunner,
    chat: ChatDeps | None = None,
    confirm: ConfirmDeps | None = None,
    approve: ApprovalDeps | None = None,
    terminal_logins: LoginCodes | None = None,
    setup: SetupDeps | None = None,
) -> list[Route]:
    # Imported here: `chat`, `confirm`, `approve` and `setup` import this module's helpers.
    from pa.appserver.approve import approval_routes
    from pa.appserver.chat import InterfaceState, SessionRates, chat_routes
    from pa.appserver.codes import session_key
    from pa.appserver.confirm import confirm_routes
    from pa.appserver.setup import SetupDesk, setup_routes

    if setup is not None and confirm is not None:
        # AD-40 rule 4: a held setup change is listed and decided by the confirmation routes,
        # with their code store, beside the desk's own items.
        confirm = replace(confirm, desk=SetupDesk(setup.holds, confirm.desk))

    def features() -> list[str]:
        """What this server serves now, from the closed list (a store read: worker thread)."""
        found: set[str] = set()
        if chat is not None and chat.ask_wired and chat.connection().state is InterfaceState.OK:
            found.add("chat")
        if chat is not None and chat.commands is not None:
            found.add("commands")
        if confirm is not None:
            found.add("confirmations")
        if approve is not None:
            found.add("approvals")
        return [name for name in FEATURES if name in found]

    async def me(request: Request) -> Response:
        # The session's own labels, set by the server when it opened (H2a, S10).
        info = sessions.info(bearer_token(header_values(request.scope, b"authorization")))
        labels = (
            {} if info is None else {"interface": info.interface.value, "origin": info.origin.value}
        )
        return await answer(lambda: {**views.me(deps), **labels, "features": features()})

    async def answer(read: Callable[[], dict[str, object] | None]) -> Response:
        try:
            body = await blocking(read)
        except Exception as exc:
            _LOG.warning("a read failed (%s)", type(exc).__name__)
            if type(exc).__module__ == "sqlite3":
                return error_response(503, "busy")
            return error_response(500, "failed")
        if body is None:
            return error_response(404, "not_found")
        return json_response(200, json_document(body))

    def reader(name: str) -> Callable[[Request], Awaitable[Response]]:
        async def handler(_: Request) -> Response:
            return await answer(lambda: getattr(views, name)(deps))

        return handler

    async def task(request: Request) -> Response:
        task_id: str = request.path_params["task_id"]
        if not id_ok(task_id):
            return error_response(404, "not_found")  # not a task ID: no read, the same answer
        return await answer(lambda: views.task_detail(deps, task_id))

    async def trail(request: Request) -> Response:
        task_id: str = request.path_params["task_id"]
        if not id_ok(task_id):
            return error_response(404, "not_found")  # not a task ID: no read, the same answer
        return await answer(lambda: views.task_trail(deps, task_id))

    async def sign_in(request: Request) -> Response:
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind != "application/json":
            return error_response(415, "type")
        # The body guard in `server.py` already capped the body and replays it here.
        try:
            document = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, RecursionError):  # a deeply nested body is a bad body like any other
            return error_response(401, "signin")
        code = document.get("code") if isinstance(document, dict) else None
        if not isinstance(code, str):
            return error_response(401, "signin")
        # The slot that holds the code decides the session's interface; nothing the request says
        # (a field such as `interface`, `slot` or `origin`) is read. A terminal session is always
        # loopback: this listener is.
        slot = terminal_logins
        if await blocking(lambda: logins.redeem(code)):
            interface = OwnerInterface.APP
        elif slot is not None and await blocking(lambda: slot.redeem(code)):
            interface = OwnerInterface.TERMINAL
        else:
            return error_response(401, "signin")
        origin = SessionOrigin.LOOPBACK
        token = sessions.open(interface=interface, origin=origin)
        # The token is in the body only: no cookie, so nothing is sent by the browser on its own.
        body = {"schema": 1, "token": token, "interface": interface.value, "origin": origin.value}
        return json_response(200, json_document(body))

    async def sign_out(request: Request) -> Response:
        token = bearer_token(header_values(request.scope, b"authorization"))
        sessions.close(token)
        if chat is not None:
            chat.rates.forget(token)
        if token:
            # Sign-out: the session's codes, budgets and answered records go with it. The
            # approval routes share the confirmation routes' stores: forget each store once.
            key = session_key(token)
            stores = {id(x): x for d in (confirm, approve) if d for x in (d.codes, d.answered)}
            for store in stores.values():
                store.forget_session(key)
        return Response(status_code=204)

    routes = [
        Route(f"/api/v1/{name}", me if name == "me" else reader(name), methods=["GET"])
        for name in READ_VIEWS
    ]
    routes += [
        Route("/api/v1/tasks/{task_id}", task, methods=["GET"]),
        Route("/api/v1/tasks/{task_id}/trail", trail, methods=["GET"]),
        Route(SESSION_PATH, sign_in, methods=["POST"]),
        Route(SESSION_PATH, sign_out, methods=["DELETE"]),
    ]
    routes += chat_routes(deps=chat, sessions=sessions, blocking=blocking)
    routes += confirm_routes(deps=confirm, sessions=sessions, blocking=blocking)
    routes += approval_routes(deps=approve, sessions=sessions, blocking=blocking)
    rates = confirm.rates if confirm is not None else chat.rates if chat is not None else None
    routes += setup_routes(
        deps=setup,
        sessions=sessions,
        blocking=blocking,
        rates=rates if rates is not None else SessionRates(),
        confirmable=confirm is not None,
    )
    return routes


__all__ = [
    "FEATURES",
    "BlockingRunner",
    "api_routes",
    "error_response",
    "header_values",
    "json_response",
]
