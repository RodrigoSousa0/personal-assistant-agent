"""H2a: the terminal as a client of the running harness (AD-38 R7).

Part A (server): the terminal login slot, the labels of a session, the S10 limits. Later parts
drive the real `pa.cli.harness_client` against the real app routes over an in-process transport,
and a few over real loopback sockets (a squatter, a refused connection). Synthetic data only.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, Sessions
from pa.appserver.files import login_file, terminal_login_file
from pa.appserver.server import create_app
from pa.core.models import OwnerInterface
from tests.integration.test_confirmation_routes import (
    PORT,
    Rig,
    ask_code,
    hold_site,
    make,
)

BASE = f"http://127.0.0.1:{PORT}"
TERMINAL = OwnerInterface.TERMINAL


class Harness:
    """The confirmation rig's server with the two login slots wired, as `Supervisor._build_app`
    wires them."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        data = rig.tmp / "data"
        self.app_slot = LoginCodes(login_file(data), rig.clock)
        self.terminal_slot = LoginCodes(terminal_login_file(data), rig.clock)
        self.sessions: Sessions = rig.sessions
        self.app: Starlette = create_app(
            deps=rig.view,
            logins=self.app_slot,
            terminal_logins=self.terminal_slot,
            sessions=rig.sessions,
            port=PORT,
            chat=rig.cdeps,
            confirm=rig.confirm,
        )

    def web(self) -> TestClient:
        return TestClient(self.app, base_url=BASE, raise_server_exceptions=False)

    def sign_in(self, code: str, **extra: Any) -> Any:
        return self.web().post("/api/v1/session", json={"code": code, **extra})


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = make(tmp_path)
    yield made
    made.store.close()


@pytest.fixture
def harness(rig: Rig) -> Harness:
    return Harness(rig)


# --- A1: the slot that holds the code sets the interface -----------------------------------------


def test_a1_a_terminal_slot_code_signs_in_as_terminal_loopback_and_me_agrees(
    harness: Harness,
) -> None:
    answer = harness.sign_in(harness.terminal_slot.mint())

    assert answer.status_code == 200
    body = answer.json()
    assert body["interface"] == "terminal" and body["origin"] == "loopback"
    me = harness.web().get("/api/v1/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json()["interface"] == "terminal" and me.json()["origin"] == "loopback"


def test_a1_an_app_slot_code_signs_in_as_app(harness: Harness) -> None:
    body = harness.sign_in(harness.app_slot.mint()).json()

    assert (body["interface"], body["origin"]) == ("app", "loopback")
    me = harness.web().get("/api/v1/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json()["interface"] == "app"


@pytest.mark.parametrize("slot", ["app_slot", "terminal_slot"])
def test_a1_body_fields_interface_slot_and_origin_change_nothing(
    harness: Harness, slot: str
) -> None:
    """A label from a request field is the defect: the slot decides, whatever the body says."""
    expected = "app" if slot == "app_slot" else "terminal"
    lie = "terminal" if expected == "app" else "app"
    code = getattr(harness, slot).mint()

    body = harness.sign_in(code, interface=lie, slot=lie, origin="lan").json()

    assert body["interface"] == expected and body["origin"] == "loopback"
    info = harness.sessions.info(body["token"])
    assert info is not None and info.interface.value == expected and info.origin.value == "loopback"


def test_a1_a_wrong_code_is_401_and_burns_no_live_code_in_either_slot(harness: Harness) -> None:
    app_code = harness.app_slot.mint()
    terminal_code = harness.terminal_slot.mint()

    assert harness.sign_in("not-a-code").status_code == 401
    assert harness.sign_in(app_code).json()["interface"] == "app"
    assert harness.sign_in(terminal_code).json()["interface"] == "terminal"
    assert harness.sign_in(terminal_code).status_code == 401  # once


# --- A6: sign-out; a terminal turn is the terminal's ---------------------------------------


def test_a6_sign_out_ends_the_token_and_forgets_its_codes_and_answers(harness: Harness) -> None:
    rig = harness.rig
    token = harness.sign_in(harness.terminal_slot.mint()).json()["token"]
    web = harness.web()
    web.headers["Authorization"] = f"Bearer {token}"
    item = hold_site(rig)
    assert ask_code(web, item).status_code == 200
    from pa.appserver.codes import session_key

    assert rig.codes.live(session_key(token)) == 1

    assert web.delete("/api/v1/session").status_code == 204
    assert web.get("/api/v1/me").status_code == 401
    assert rig.codes.live(session_key(token)) == 0


def test_a6_a_terminal_turn_is_the_terminals_and_an_app_turn_is_the_apps(
    harness: Harness,
) -> None:
    """The interface of a turn comes from the session's slot, through the stored resource
    (`CLI_CHAT_ID` or `APP_CHAT_ID`); the reply is never sent to Telegram (R2)."""
    for slot, expected, client_id in (
        (harness.terminal_slot, "terminal", "a0000000-0000-4000-8000-000000000001"),
        (harness.app_slot, "app", "b0000000-0000-4000-8000-000000000001"),
    ):
        token = harness.sign_in(slot.mint()).json()["token"]
        web = harness.web()
        web.headers["Authorization"] = f"Bearer {token}"
        posted = web.post(
            "/api/v1/chat/messages",
            json={"client_id": client_id, "text": "What is on today?", "language": "en"},
        )
        assert posted.status_code == 202, posted.text
        read = web.get(f"/api/v1/chat/turns/{posted.json()['turn_id']}").json()
        assert read["interface"] == expected


# --- B: the client against the real routes ------------------------------------------------------

import json  # noqa: E402
import logging  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402

import httpx  # noqa: E402

from pa.appserver.files import write_listening  # noqa: E402
from pa.cli.harness_client import CLIENT_SENTENCES, HarnessClient  # noqa: E402
from pa.core.results import PaError  # noqa: E402
from tests.integration.test_appserver_api import settings_for  # noqa: E402
from tests.integration.test_chat_routes import owner_ctx  # noqa: E402

QUESTION = "When is my flight to Lisbon?"


class AppTransport(httpx.BaseTransport):
    """The app served in process, as a real socket would: it can drop one response after the
    server handled the request (a lost reply) and keeps a log of what was sent."""

    def __init__(self, web: TestClient) -> None:
        self.web = web
        self.sent: list[tuple[str, str, bytes]] = []
        self.drop_next: list[str] = []  # path prefixes whose next response is lost
        self.deaf = False  # chat routes answer 401

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.sent.append((request.method, request.url.path, body))
        if self.deaf and "/chat/" in request.url.path:
            return httpx.Response(
                401,
                json={
                    "schema": 1,
                    "error": {"category": "permission_denied", "message": "Sign in with john app."},
                },
            )
        reply = self.web.request(
            request.method, request.url.path, content=body, headers=dict(request.headers)
        )
        for prefix in list(self.drop_next):
            if request.url.path.startswith(prefix):
                self.drop_next.remove(prefix)
                raise httpx.ReadTimeout("lost reply", request=request)
        return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)


class Terminal:
    def __init__(self, harness: Harness) -> None:
        self.h = harness
        rig = harness.rig
        self.data = rig.tmp / "data"
        write_listening(self.data, PORT, rig.clock.now())
        self.transport = AppTransport(harness.web())
        self.answers: dict[str, str] = {}  # question -> reply the "supervisor" gives
        self.pauses: list[float] = []

    def client(self, **kw: Any) -> HarnessClient:
        cfg = settings_for(self.h.rig.tmp, app_port=PORT)
        made = HarnessClient(
            cfg,
            self.h.rig.tmp / "pa.db",
            clock=self.h.rig.clock,
            transport=self.transport,
            held=lambda _: True,
            alive=lambda _: True,
            **kw,
        )
        made.pause = self.pause
        return made

    def pause(self, seconds: float) -> bool:
        self.pauses.append(seconds)
        self.answer_queued()
        return False

    def answer_queued(self) -> None:
        rig = self.h.rig
        view = self.h.web()
        token = self.h.sign_in(self.h.app_slot.mint()).json()["token"]
        view.headers["Authorization"] = f"Bearer {token}"
        for item in view.get("/api/v1/chat/turns").json()["turns"]:
            if item["state"] == "queued" and item["question"] in self.answers:
                seq = int(item["turn_id"].removeprefix("turn_"))
                turn = rig.chat.log.turn_view(owner_ctx(), seq)
                assert turn is not None
                rig.chat.log.record_reply(
                    owner_ctx(),
                    turn.owner,
                    self.answers[item["question"]],
                    plan={"outcome": "answered"},
                )


@pytest.fixture
def term(harness: Harness) -> Terminal:
    made = Terminal(harness)
    made.answers[QUESTION] = "Your flight leaves on 23 December."
    return made


def posts(term: Terminal) -> list[tuple[str, str, bytes]]:
    return [s for s in term.transport.sent if s[0] == "POST" and "chat" in s[1]]


def test_b6_one_post_clamped_polls_and_the_answer_is_drawn(term: Terminal) -> None:
    client = term.client()
    reply = client.answer(QUESTION)

    assert reply == "Your flight leaves on 23 December." and reply.model == reply
    assert len(posts(term)) == 1 and term.pauses == [1.0]  # the first poll_after_ms, clamped
    last = term.transport.sent[-1]
    assert last[1].startswith("/api/v1/chat/turns/")  # no request after the final state
    body = json.loads(posts(term)[0][2])
    assert set(body) == {"client_id", "text", "language"} and body["text"] == QUESTION
    client.close()


def test_b5_the_proof_order_and_the_slot_is_empty_after_sign_in(term: Terminal) -> None:
    client = term.client()
    client.answer(QUESTION)

    paths = [(m, p) for m, p, _ in term.transport.sent]
    assert paths[0] == ("POST", "/api/v1/session") and paths[1] == ("GET", "/api/v1/me")
    assert not (term.data / "app" / "login-terminal.json").exists()
    client.close()


def test_b13_close_signs_out_and_a_gone_server_does_not_raise(term: Terminal) -> None:
    client = term.client()
    client.answer(QUESTION)
    token = client._token
    assert token is not None
    client.close()

    assert term.transport.sent[-1][:2] == ("DELETE", "/api/v1/session")
    assert (
        term.h.web().get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 401
    )
    gone = term.client()
    gone._token = "stale"
    gone._transport = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")))
    gone.close()  # no raise


def test_b7_a_lost_reply_is_repeated_once_with_the_same_client_id_and_stores_one_turn(
    term: Terminal,
) -> None:
    term.transport.drop_next.append("/api/v1/chat/messages")
    client = term.client()

    assert client.answer(QUESTION) == "Your flight leaves on 23 December."
    sent = posts(term)
    assert (
        len(sent) == 2
        and json.loads(sent[0][2])["client_id"] == json.loads(sent[1][2])["client_id"]
    )
    assert term.h.rig.chat.log.count(owner_ctx()) == 2  # one question and its one reply
    client.close()


def test_b7_two_lost_replies_are_not_received_and_never_a_third_try(term: Terminal) -> None:
    term.transport.drop_next.extend(["/api/v1/chat/messages"] * 2)
    client = term.client()

    with pytest.raises(PaError) as caught:
        client.answer(QUESTION)

    assert "did not confirm" in caught.value.failure.message and len(posts(term)) == 2
    client.close()


def test_b8_a_session_that_ends_mid_poll_signs_in_again_for_the_same_turn(term: Terminal) -> None:
    """The server forgot the session (a restart replaces `Sessions`); the 24 h total is A4's."""
    client = term.client()
    original = term.pause

    def forget_session(seconds: float) -> bool:
        term.h.sessions.close(client._token)  # the old token is now a 401
        client.pause = original
        return original(seconds)

    client.pause = forget_session
    old_token = None

    reply = client.answer(QUESTION)

    assert reply == "Your flight leaves on 23 December."
    assert len(posts(term)) == 1  # the question was not asked again
    signins = [s for s in term.transport.sent if s[1] == "/api/v1/session" and s[0] == "POST"]
    assert len(signins) == 2 and old_token is None
    client.close()


def test_b8_a_second_401_is_signin_refused_and_does_not_loop(term: Terminal) -> None:
    client = term.client()
    term.transport.deaf = True  # every chat route answers 401, whatever the token
    before = len(term.transport.sent)

    with pytest.raises(PaError) as caught:
        client.answer(QUESTION)

    assert "could not sign in" in caught.value.failure.message
    assert len(term.transport.sent) - before <= 8  # one fresh sign-in and one repeat, no loop
    client.close()


def test_b9_stopping_ends_the_wait_without_a_request_and_the_late_answer_shows_once(
    term: Terminal,
) -> None:
    client = term.client()
    term.answers.clear()

    def stop(seconds: float) -> bool:
        client.stop_waiting()
        return True

    client.pause = stop
    with pytest.raises(KeyboardInterrupt):
        client.answer(QUESTION)
    count = len(term.transport.sent)
    assert client._token is not None and len(posts(term)) == 1
    assert client.late_answers() == []  # still unanswered: read once, forgotten
    assert len(term.transport.sent) == count + 1

    term.answers[QUESTION] = "Late."
    client.pause = stop
    with pytest.raises(KeyboardInterrupt):
        client.answer(QUESTION)  # a repeat of the text is a new line, a new turn
    term.answer_queued()
    assert client.late_answers() == ["Late."] and client.late_answers() == []
    client.close()


def test_b9_at_most_five_late_turns_are_kept(term: Terminal) -> None:
    client = term.client()
    for n in range(7):
        client._late.append(f"turn_{n}")

    assert list(client._late) == [f"turn_{n}" for n in range(2, 7)]


def test_b10_sizes_and_languages(term: Terminal) -> None:
    client = term.client()
    term.answers.update({"é" * 4096: "ok", "x": "ok"})
    assert client.answer("é" * 4096) == "ok"  # 4,096 two-byte characters
    with pytest.raises(PaError):
        client.answer("x" * 4097)  # too long, no request
    sent = len(term.transport.sent)
    with pytest.raises(PaError):
        client.answer("😀" * 4096)  # four bytes each: over the body cap
    with pytest.raises(PaError):
        client.answer("a\ud800b")  # a lone surrogate
    assert len(term.transport.sent) == sent
    for code, wanted in (("pt", "pt"), ("en", "en"), ("nl", None), (None, None)):
        client._language = lambda code=code: code  # type: ignore[misc]
        body = client._body("hi")
        assert body["language"] == wanted
    client.close()


def test_b11_every_server_refusal_is_one_typed_result_with_no_traceback(term: Terminal) -> None:
    client = term.client()
    for status, message, category in (
        (429, "Too many requests. Wait a minute.", "rate_limited"),
        (403, "That text holds a code or a hash, so it was not sent.", "permission_denied"),
        (503, "John is starting or stopping.", "source_unavailable"),
        (400, "words the server never says", "invalid_input"),
    ):
        refusal = {"schema": 1, "error": {"category": category, "message": message}}
        response = httpx.Response(status, json=refusal)
        error = client._refusal(response)
        assert isinstance(error, PaError) and error.category.value == category
        assert error.failure.message in CLIENT_SENTENCES | {message, category}
    assert (
        client._refusal(httpx.Response(400, json=refusal)).failure.message == "invalid_input"
    )  # replaced
    assert client._refusal(httpx.Response(413, content=b"x")).failure.message in CLIENT_SENTENCES
    client.close()


# --- B1 to B4: no file, a squatter, redirects, proxies, over real sockets -----------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Squatter:
    """A listener that answers every request with one canned response and records the bytes."""

    def __init__(self, response: bytes) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = int(self.sock.getsockname()[1])
        self.response = response
        self.received = b""
        self.done = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        self.sock.settimeout(5)
        while not self.done.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(1)
                with contextlib.suppress(OSError):
                    self.received += conn.recv(65536)
                conn.sendall(self.response)
                conn.shutdown(socket.SHUT_WR)
                try:  # drain the rest of the request so closing is not a reset
                    while chunk := conn.recv(65536):
                        self.received += chunk
                except OSError:
                    pass

    def close(self) -> None:
        self.done.set()
        self.sock.close()


def http(status: str, body: bytes = b"", extra: str = "") -> bytes:
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n{extra}\r\n"
    return head.encode() + body


def real_client(tmp: Path, port: int, **kw: Any) -> HarnessClient:
    from pa.core.clock import SystemClock

    data = tmp / "data"
    write_listening(data, port, SystemClock().now())
    cfg = settings_for(tmp, app_port=port)
    return HarnessClient(cfg, tmp / "pa.db", held=lambda _: True, alive=lambda _: True, **kw)


@pytest.mark.parametrize(
    "response",
    [
        http(
            "200 OK",
            b'{"schema":1,"token":"squat-token","interface":"terminal","origin":"loopback"}',
        ),
        http("200 OK", b"<html>hello</html>"),
        http("421 Misdirected Request", b""),
        http("307 Temporary Redirect", b"", "Location: http://127.0.0.1:1/\r\n"),
    ],
)
def test_b3_a_squatter_gets_no_question_and_keeps_the_code_in_the_slot(
    tmp_path: Path, response: bytes
) -> None:
    squat = Squatter(response)
    try:
        client = real_client(tmp_path, squat.port)
        with pytest.raises(PaError) as caught:
            client.answer(QUESTION)
    finally:
        squat.close()

    assert "Something other than John AI" in caught.value.failure.message
    assert b"Lisbon" not in squat.received and b"chat/messages" not in squat.received
    assert (tmp_path / "data" / "app" / "login-terminal.json").exists()  # no one took the code
    client.close()


def test_b1_no_file_dead_pid_and_app_off_send_nothing(tmp_path: Path) -> None:
    squat = Squatter(http("200 OK", b"{}"))
    try:
        cfg = settings_for(tmp_path, app_port=squat.port)
        none = HarnessClient(cfg, tmp_path / "pa.db", held=lambda _: True, alive=lambda _: True)
        with pytest.raises(PaError, match="not answering"):
            none.answer(QUESTION)
        write_listening(
            tmp_path / "data",
            squat.port,
            __import__("datetime").datetime.now(__import__("datetime").UTC),
        )
        dead = HarnessClient(cfg, tmp_path / "pa.db", held=lambda _: True, alive=lambda _: False)
        with pytest.raises(PaError, match="not answering"):
            dead.answer(QUESTION)
        off = settings_for(tmp_path, app_port=squat.port, app_enabled=False)
        with pytest.raises(PaError, match="app is off"):
            HarnessClient(off, tmp_path / "pa.db", held=lambda _: True).answer(QUESTION)
    finally:
        squat.close()

    assert squat.received == b""  # zero bytes


def test_b1_a_refused_connection_before_sign_in_is_not_listening(tmp_path: Path) -> None:
    client = real_client(tmp_path, free_port())

    with pytest.raises(PaError, match="not answering"):
        client.answer(QUESTION)


def test_b4_proxy_variables_do_not_matter_and_redirects_are_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    squat = Squatter(http("200 OK", b"{}"))
    try:
        client = real_client(tmp_path, squat.port)
        with pytest.raises(PaError):
            client.answer(QUESTION)  # reached the squatter, not the dead proxy
    finally:
        squat.close()

    assert squat.received.startswith(b"POST /api/v1/session")
    http_client = client._http()
    assert http_client.follow_redirects is False and http_client.trust_env is False


# --- B12: no secret on the terminal or in logs --------------------------------------------------


def test_b12_no_login_code_or_token_reaches_logs_files_or_repr(
    term: Terminal, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    client = term.client()
    client.answer(QUESTION)
    token = client._token
    assert token is not None
    seen = [
        json.loads(b)["code"]
        for m, p, b in term.transport.sent
        if p == "/api/v1/session" and m == "POST"
    ]
    secrets = [token, *seen]
    log_text = "\n".join(f"{r.getMessage()} {r.args} {r.exc_text}" for r in caplog.records)
    out = capsys.readouterr()
    haystack = log_text + out.out + out.err + repr(client) + repr(vars(client).get("_late"))
    for secret in secrets:
        assert secret not in haystack
    assert QUESTION not in log_text
    for path in term.h.rig.tmp.rglob("*"):
        if path.is_file() and path.suffix in {".json", ".lock", ".txt", ".log"}:
            data = path.read_bytes()
            assert all(secret.encode() not in data for secret in secrets), path
    client.close()


# --- B2, C1, C3: which path a question takes --------------------------------------------------


def lazy(term: Terminal, built: list[int], *, harness: HarnessClient | None) -> Any:
    from pa.cli.lazy_ask import LazyCliAsk

    def build() -> None:
        built.append(1)  # a model would be built here

    return LazyCliAsk(build, available=True, db_path=term.h.rig.tmp / "pa.db", harness=harness)


def test_c1_with_the_lock_held_the_question_goes_through_the_api_and_no_model_is_built(
    term: Terminal,
) -> None:
    from pa.ops.backup import instance_lock

    built: list[int] = []
    ask = lazy(term, built, harness=term.client())
    with instance_lock(term.h.rig.tmp / "pa.db"):
        assert ask.answer(QUESTION) == "Your flight leaves on 23 December."
        ask.stop_waiting()
        assert ask.late_answers() == []

    assert built == [] and len(posts(term)) == 1
    ask.close()
    assert term.transport.sent[-1][0] == "DELETE"


def test_c1_with_the_lock_held_and_the_api_down_it_is_a_typed_refusal_never_a_model(
    tmp_path: Path,
) -> None:
    from pa.cli.lazy_ask import LazyCliAsk
    from pa.ops.backup import instance_lock

    built: list[int] = []
    db = tmp_path / "pa.db"
    client = real_client(tmp_path, free_port())
    ask = LazyCliAsk(lambda: built.append(1), available=True, db_path=db, harness=client)  # type: ignore[arg-type,return-value]  # a spy
    with instance_lock(db), pytest.raises(PaError):
        ask.answer(QUESTION)

    assert built == []


def test_b2_a_stale_lock_answers_locally_and_the_squatter_gets_no_byte(tmp_path: Path) -> None:
    from pa.cli.lazy_ask import LazyCliAsk

    squat = Squatter(http("200 OK", b"{}"))
    built: list[int] = []
    try:
        client = real_client(tmp_path, squat.port)  # a listening file, but nobody holds the lock
        ask = LazyCliAsk(
            lambda: built.append(1),  # type: ignore[arg-type,return-value]  # a spy
            available=True,
            db_path=tmp_path / "pa.db",
            harness=client,
        )
        ask.answer(QUESTION)
    finally:
        squat.close()

    assert built == [1] and squat.received == b""
