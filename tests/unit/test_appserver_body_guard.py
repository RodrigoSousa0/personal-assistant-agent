"""The guard reads the whole body itself (AD-38 S9, H1a part A).

The guard is driven as a bare ASGI app with a stub route behind it, so a test can send a chunked
body with no `Content-Length`, stall it, or disconnect in the middle, and a spy proves whether the
route ran. The real clock only paces the timeout test (0.2 s)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import anyio
import pytest
from starlette import types as starlette_types
from starlette.types import Receive, Scope, Send

from pa.appserver import auth
from pa.appserver.auth import MAX_BODY_BYTES, Sessions
from pa.appserver.server import _Guard
from pa.core.clock import VirtualClock
from pa.core.models import ErrorCategory

PORT = 49123
Message = starlette_types.Message


class Stub:
    """The route behind the guard: records what it received and answers 204."""

    def __init__(self) -> None:
        self.calls = 0
        self.body = b""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.calls += 1
        chunks = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        self.body = b"".join(chunks)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})


def make(timeout: float = 10.0) -> tuple[_Guard, Stub, str]:
    clock = VirtualClock(datetime(2026, 11, 27, 8, 0, tzinfo=UTC))
    sessions = Sessions(clock)
    token = sessions.open()
    stub = Stub()
    guard = _Guard(stub, port=PORT, sessions=sessions, ready=lambda: True, body_timeout_s=timeout)
    return guard, stub, token


def scope(token: str, *, length: int | None = None, method: str = "POST") -> dict[str, Any]:
    headers = [
        (b"host", f"127.0.0.1:{PORT}".encode()),
        (b"authorization", f"Bearer {token}".encode()),
    ]
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    return {
        "type": "http",
        "path": "/api/v1/chat/messages",
        "method": method,
        "headers": headers,
        "server": ("127.0.0.1", PORT),  # the loopback socket, as uvicorn reports it
    }


async def drive(
    guard: _Guard, the_scope: dict[str, Any], incoming: list[Message | None]
) -> list[Message]:
    """Feed `incoming` to the guard in order (None stalls until cancelled); return what it sent."""
    queue = list(incoming)
    sent: list[Message] = []

    async def receive() -> Message:
        if not queue:
            await anyio.sleep_forever()
        item = queue.pop(0)
        if item is None:
            await anyio.sleep_forever()
        assert item is not None
        return item

    async def send(message: Message) -> None:
        sent.append(message)

    await guard(the_scope, receive, send)
    return sent


def status_of(sent: list[Message]) -> int:
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


def body_of(sent: list[Message]) -> dict[str, Any]:
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return json.loads(raw)


def chunk(data: bytes, more: bool) -> Message:
    return {"type": "http.request", "body": data, "more_body": more}


@pytest.mark.anyio
async def test_a1_a_chunked_body_over_the_cap_is_refused_without_content_length() -> None:
    guard, stub, token = make()
    half = b"x" * (MAX_BODY_BYTES // 2)
    sent = await drive(
        guard, scope(token), [chunk(half, True), chunk(half, True), chunk(b"y", False)]
    )

    assert status_of(sent) == 413
    assert body_of(sent)["error"]["category"] == "invalid_input"
    assert stub.calls == 0


@pytest.mark.anyio
async def test_a1_exactly_the_cap_passes_and_the_route_gets_the_whole_body() -> None:
    guard, stub, token = make()
    half = b"x" * (MAX_BODY_BYTES // 2)
    sent = await drive(guard, scope(token), [chunk(half, True), chunk(half, False)])

    assert status_of(sent) == 204
    assert stub.calls == 1
    assert len(stub.body) == MAX_BODY_BYTES


@pytest.mark.anyio
async def test_a1_content_length_stays_the_early_refusal() -> None:
    guard, stub, token = make()
    sent = await drive(guard, scope(token, length=MAX_BODY_BYTES + 1), [])

    assert status_of(sent) == 413
    assert stub.calls == 0


@pytest.mark.anyio
async def test_a1_a_get_with_no_body_still_reaches_its_route() -> None:
    guard, stub, token = make()
    sent = await drive(guard, scope(token, method="GET"), [chunk(b"", False)])

    assert status_of(sent) == 204
    assert stub.calls == 1


@pytest.mark.anyio
async def test_a2_a_body_that_never_completes_is_refused_as_too_slow() -> None:
    guard, stub, token = make(timeout=0.2)
    sent = await drive(guard, scope(token), [chunk(b'{"a":', True), None])

    assert status_of(sent) == 408
    assert body_of(sent) == {
        "schema": 1,
        "error": {"category": "invalid_input", "message": "That request took too long."},
    }
    assert stub.calls == 0


@pytest.mark.anyio
async def test_a2_a_body_that_trickles_inside_the_timeout_and_never_completes_is_408() -> None:
    """Bytes keep arriving, so no single read stalls: only the whole-body limit ends it."""
    guard, stub, token = make(timeout=0.3)
    sent: list[Message] = []

    async def receive() -> Message:
        await anyio.sleep(0.05)
        return chunk(b"x", True)

    async def send(message: Message) -> None:
        sent.append(message)

    await guard(scope(token), receive, send)

    assert status_of(sent) == 408
    assert stub.calls == 0


@pytest.mark.anyio
async def test_a3_a_disconnect_mid_body_sends_nothing_and_runs_nothing() -> None:
    guard, stub, token = make()
    sent = await drive(guard, scope(token), [chunk(b'{"a":', True), {"type": "http.disconnect"}])

    assert sent == []
    assert stub.calls == 0


@pytest.mark.anyio
async def test_the_body_is_read_only_after_authentication() -> None:
    """A stranger's oversized chunked body is a 401, so no body is read for them."""
    guard, stub, _ = make()
    sent = await drive(guard, scope("not-a-token"), [chunk(b"x" * (MAX_BODY_BYTES + 5), False)])

    assert status_of(sent) == 401
    assert stub.calls == 0


KINDS = [
    "signin",
    "not_found",
    "method",
    "host",
    "origin",
    "type",
    "large",
    "starting",
    "busy",
    "failed",
    "slow",
    "bad_body",
    "forgotten",
    "secret_shaped",
    "ambiguous",
    "session_rate",
    "hourly_cap",
    "interface_cap",
    "queue_full",
    "no_telegram",
    "telegram_paused",
    "interface_paused",
    "recovery",
    "connection_moved",
    "no_ask",
    "store_busy",
    "no_confirmations",
    # H1b-C: the confirmation routes and the app confirmation code.
    "lan_read_only",
    "lan_approve",
    "tap_item",
    "already_decided",
    "hash_mismatch",
    "stale",
    "expired",
    "code_expired",
    "code_wrong",
    "too_many_codes",
    "code_rate",
    "not_applied",
    "recovery_hold",
    # H1b-D: a decision landed after the check, or the approval was replaced.
    "superseded_or_decided",
    # APP-4 (AD-39): paired phones.
    "signature",
    "pair_failed",
    "devices_full",
    "no_lan",
    "lan_down",
    "remote_not_ready",
    "remote_failed",
    # APP-7b (AD-40): the desktop-only setup routes
    "desktop_only",
    "job_not_found",
    "setup_failed",
    "claude_key_first",
    "use_setup_route",
    "job_running",
    "pairing_replace",
    # AUDIT-REL R2: the restart while a setup job runs (reason `job_running`)
    "restart_job_running",
    "restart_after_update",
]
# `APP-api-v1.md`, "Statuses and reasons": the closed set.
CONTRACT_REASONS = {
    "lan_read_only",
    "secret_shaped",
    "hourly_cap",
    "interface_cap",
    "queue_full",
    "session_rate",
    "code_rate",
    "too_many_codes",
    "already_decided",
    "hash_mismatch",
    "superseded_or_decided",
    "recovery_hold",
    "tap_item",
    "device_signature",
    # APP-7b: `APP-7-setup-contract.md` and the setup section of `APP-api-v1.md`
    "desktop_only",
    "job_not_found",
    "setup_failed",
    "use_setup_route",
    "job_running",
    "pairing_replace",
}


def test_a4_the_table_holds_exactly_the_listed_kinds() -> None:
    assert set(auth._ERRORS) == set(KINDS)


@pytest.mark.parametrize("kind", KINDS)
def test_a4_every_error_body_is_typed_and_closed(kind: str) -> None:
    document = json.loads(auth.error_body(kind))
    error = document["error"]

    assert document["schema"] == 1
    assert set(error) <= {"category", "message", "reason"}
    assert error["category"] in {c.value for c in ErrorCategory}
    assert "reason" not in error or error["reason"] in CONTRACT_REASONS
    assert error["message"].endswith(".") and "\n" not in error["message"]


def test_a4_the_reasons_the_cap_and_secret_kinds_carry() -> None:
    def reason(kind: str) -> object:
        return json.loads(auth.error_body(kind))["error"].get("reason")

    assert reason("secret_shaped") == "secret_shaped"
    assert reason("hourly_cap") == "hourly_cap"
    assert reason("interface_cap") == "interface_cap"
    assert reason("queue_full") == "queue_full"
    assert reason("session_rate") == "session_rate"
    assert reason("recovery") == "recovery_hold"
    assert reason("signature") == "device_signature"  # AD-39: the phone keeps its key on this one
    assert reason("claude_key_first") == "setup_failed"  # APP-7c keys on the contract reason
    assert reason("signin") is None and reason("slow") is None
    assert "reason" not in json.loads(auth.error_body("signin"))["error"]


def test_a4_the_sentences_are_the_briefs() -> None:
    queue_full = json.loads(auth.error_body("queue_full"))["error"]
    assert queue_full["message"] == "Five questions are already waiting. Wait for an answer first."
    assert queue_full["category"] == "rate_limited"
    no_telegram = json.loads(auth.error_body("no_telegram"))["error"]
    assert no_telegram["message"] == "Pair Telegram first: john onboard telegram."
    assert json.loads(auth.error_body("ambiguous"))["error"]["category"] == "ambiguous"
