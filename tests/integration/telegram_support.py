"""A fake Telegram Bot API behind `httpx.MockTransport` for the D3.13 tests.

Everything is synthetic: the token is made up and never leaves the process, and no request can
reach the network (`MockTransport` answers every call). The fake records each call so a test can
count real provider-side effects, and it fails the test if the bot addresses a chat other than
the allowed one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx

from pa.ops.secrets import SecretStore

BOT_ID = 123456789
# Synthetic: digits, a colon and 35 filler characters; it matches the real token shape only.
TOKEN = f"{BOT_ID}:" + "SYNTHETICtokenFILLER0123456789_-abc"
USER_ID = 555000111
OTHER_USER_ID = 555000222
GROUP_ID = -1001234567890
USERNAME = "synthetic_pa_bot"

Handler = Callable[[httpx.Request], httpx.Response]


class MemoryBackend:
    """A keyring backend in memory, so no test touches the Credential Manager."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.values.pop((service, username), None)


def memory_secrets() -> SecretStore:
    return SecretStore(MemoryBackend())


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def failure(
    status: int, description: str = "Synthetic failure", **parameters: Any
) -> httpx.Response:
    body: dict[str, Any] = {"ok": False, "error_code": status, "description": description}
    if parameters:
        body["parameters"] = parameters
    return httpx.Response(status, json=body)


def user(user_id: int = USER_ID, *, is_bot: bool = False) -> dict[str, Any]:
    return {"id": user_id, "is_bot": is_bot, "first_name": "Synthetic"}


def message(
    message_id: int,
    text: str | None,
    *,
    date: int,
    sender: dict[str, Any] | None = None,
    chat_id: int = USER_ID,
    chat_type: str = "private",
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "message_id": message_id,
        "from": sender if sender is not None else user(),
        "chat": {"id": chat_id, "type": chat_type},
        "date": date,
    }
    if text is not None:
        body["text"] = text
    body.update(extra)
    return body


def update(update_id: int, body: dict[str, Any], *, edited: bool = False) -> dict[str, Any]:
    return {"update_id": update_id, ("edited_message" if edited else "message"): body}


def callback(
    update_id: int,
    data: str,
    *,
    message_id: int = 9001,
    callback_id: str | None = None,
    sender: dict[str, Any] | None = None,
    chat_id: int = USER_ID,
    chat_type: str = "private",
) -> dict[str, Any]:
    """One `callback_query` update: a press on a button of the message `message_id`."""
    return {
        "update_id": update_id,
        "callback_query": {
            "id": callback_id or f"cb{update_id}",
            "from": sender if sender is not None else user(),
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id, "type": chat_type},
                "date": 1,
            },
            "chat_instance": "synthetic",
            "data": data,
        },
    }


class FakeTelegram:
    def __init__(self, *, allowed_chat: int | None = USER_ID) -> None:
        self.allowed_chat = allowed_chat
        self.pending: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[httpx.Request] = []
        self.sent: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []  # every sendChatAction body, as received
        self.menus: list[dict[str, Any]] = []  # every setMyCommands body, as received
        self.answers: list[dict[str, Any]] = []  # every answerCallbackQuery body
        self.keyboards: list[dict[str, Any]] = []  # every editMessageReplyMarkup body
        self.violations: list[int] = []
        self.on_poll: Callable[[FakeTelegram], None] | None = None
        # method -> one-shot override of the answer (a response, or an exception to raise)
        self.next: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        # method -> answers used in order, one per call, before the default behaviour
        self.script: dict[str, list[Handler]] = {}
        self._next_message_id = 9000

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def count(self, method: str) -> int:
        return sum(1 for name, _ in self.calls if name == method)

    def methods(self) -> set[str]:
        return {name for name, _ in self.calls}

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "api.telegram.org", "left the allow-listed host"
        assert request.url.path.startswith(f"/bot{TOKEN}/"), "unexpected path"
        method = request.url.path.rsplit("/", 1)[1]
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        self.calls.append((method, body))
        override = self.next.pop(method, None)
        if override is not None:
            return override(request)
        queued = self.script.get(method)
        if queued:
            return queued.pop(0)(request)
        match method:
            case "getMe":
                return ok({"id": BOT_ID, "is_bot": True, "username": USERNAME, "first_name": "B"})
            case "deleteWebhook":
                return ok(True)
            case "getUpdates":
                if self.on_poll is not None:
                    self.on_poll(self)
                offset = body.get("offset")
                if isinstance(offset, int):
                    self.pending = [u for u in self.pending if u["update_id"] >= offset]
                return ok(list(self.pending))
            case "sendMessage":
                chat = body["chat_id"]
                if chat != self.allowed_chat:
                    self.violations.append(chat)
                    return failure(400, "Bad Request: chat not found")
                self._next_message_id += 1
                self.sent.append(body)
                return ok(
                    {
                        "message_id": self._next_message_id,
                        "chat": {"id": chat, "type": "private"},
                        "date": 1,
                        "text": body["text"],
                    }
                )
            case "sendChatAction":
                chat = body["chat_id"]
                if chat != self.allowed_chat:
                    self.violations.append(chat)
                    return failure(400, "Bad Request: chat not found")
                self.actions.append(body)
                return ok(True)
            case "setMyCommands":
                scope = body.get("scope")
                if isinstance(scope, dict) and scope.get("chat_id") != self.allowed_chat:
                    self.violations.append(int(scope.get("chat_id") or 0))
                    return failure(400, "Bad Request: chat not found")
                self.menus.append(body)
                return ok(True)
            case "answerCallbackQuery":
                self.answers.append(body)
                return ok(True)
            case "editMessageReplyMarkup":
                if body.get("chat_id") != self.allowed_chat:
                    self.violations.append(int(body.get("chat_id") or 0))
                    return failure(400, "Bad Request: chat not found")
                self.keyboards.append(body)
                return ok(True)
        return failure(404, "Not Found")


def raise_error(factory: Callable[[httpx.Request], Exception]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise factory(request)

    return handler
