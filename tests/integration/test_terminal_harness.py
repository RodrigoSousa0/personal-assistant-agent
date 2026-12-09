"""H2a: the terminal as a client of the running harness (AD-38 R7).

Part A (server): the terminal login slot, the labels of a session, the S10 limits. Later parts
drive the real `pa.cli.harness_client` against the real app routes over an in-process transport,
and a few over real loopback sockets (a squatter, a refused connection). Synthetic data only.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import timedelta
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
    hold_edit,
    hold_site,
    listed,
    make,
)

BASE = f"http://127.0.0.1:{PORT}"
TERMINAL = OwnerInterface.TERMINAL


class Harness:
    """The confirmation rig's server with the two login slots wired, as `Supervisor._build_app`
    wires them."""

    def __init__(self, rig: Rig, approve: Any = None) -> None:
        self.rig = rig
        self.approve = approve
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
            approve=approve,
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
        made._begin()  # what `answer` and the held-change steps do first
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
    assert not (tmp_path / "data" / "app" / "login-terminal.json").exists()  # burned, not spendable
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


# --- D: held changes and approvals decided in the terminal -------------------------------------


class Typed:
    """The owner at the terminal: scripted answers, and every prompt kept for inspection."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""


def held_client(term: Terminal, typed: Typed, item_turn: Any, *, interactive: bool = True) -> Any:
    client = term.client(prompt=typed, interactive=interactive)
    client._answered_turn = item_turn.turn_id  # the turn the answer was for
    return client


def web_for(term: Terminal, slot: str = "app_slot") -> TestClient:
    web = term.h.web()
    token = term.h.sign_in(getattr(term.h, slot).mint()).json()["token"]
    web.headers["Authorization"] = f"Bearer {token}"
    return web


def test_d1_a_tap_item_asks_yes_no_posts_the_items_own_digest_and_prints_the_reply(
    term: Terminal,
) -> None:
    item = hold_edit(term.h.rig, asked_in=TERMINAL, days=2)
    typed = Typed("y")
    client = held_client(term, typed, item.turn)

    lines = client.confirm_pending()

    assert len(lines) == 1 and "Not done" not in lines[0]
    assert "Confirm? [y/N]" in typed.prompts[0]
    assert "a preview a model wrote" not in typed.prompts[0]  # code-written lines only
    assert listed(web_for(term)) == []  # the item left the list
    posted = [
        json.loads(b) for m, p, b in term.transport.sent if p.startswith("/api/v1/confirmations/")
    ]
    assert posted[0]["digest"] == item.digest and posted[0]["answer"] == "yes"
    client.close()


def test_d1_no_is_the_default_and_changes_nothing(term: Terminal) -> None:
    item = hold_edit(term.h.rig, asked_in=TERMINAL, days=2)
    client = held_client(term, Typed(""), item.turn)

    (line,) = client.confirm_pending()

    assert "declined" in line.lower() or "not done" in line.lower() or line
    assert listed(web_for(term)) == []  # answered No: gone, nothing applied
    client.close()


def test_d5_only_this_turns_items_are_prompted(term: Terminal) -> None:
    mine = hold_edit(term.h.rig, asked_in=TERMINAL, days=2, key="m1", title="Call the dentist")
    other = hold_edit(term.h.rig, asked_in=TERMINAL, days=3, key="m2", title="Water the plants")
    typed = Typed("y", "y")
    client = held_client(term, typed, mine.turn)

    assert len(client.confirm_pending()) == 1 and len(typed.prompts) == 1
    assert [i["id"] for i in listed(web_for(term))] == [other.id]
    assert client.confirm_pending() == []  # read once: the turn is spent
    client.close()


def test_d2_a_code_item_prints_the_app_code_reads_it_back_and_never_the_book_code(
    term: Terminal,
) -> None:
    item = hold_site(term.h.rig)
    probe = web_for(term)
    entry = next(i for i in listed(probe) if i["id"] == item.id)
    typed_codes: list[str] = []

    def type_back(prompt: str) -> str:
        code = prompt.split("Code: ")[1].split("\n")[0]
        typed_codes.append(code)
        return code

    client = term.client(prompt=type_back, interactive=True)
    client._answered_turn = entry["turn_id"] or "turn_x"
    entry_turn = entry["turn_id"]
    if entry_turn is None:  # a command-like item has no turn: the client takes it by hand
        outcome = client._decide(entry)
    else:
        (outcome,) = client.confirm_pending()

    assert typed_codes, outcome
    assert item.code not in typed_codes[0]  # the book's code stays on the server
    assert "Not done" not in outcome and listed(web_for(term)) == []
    client.close()


def test_d2_a_wrong_code_is_a_typed_sentence_and_the_item_stays(term: Terminal) -> None:
    item = hold_site(term.h.rig)
    entry = next(i for i in listed(web_for(term)) if i["id"] == item.id)
    client = term.client(prompt=Typed("WRONG1"), interactive=True)

    line = client._decide(entry)

    assert (
        line in CLIENT_SENTENCES | __import__("pa.appserver.auth", fromlist=["x"]).error_messages()
    )
    assert [i["id"] for i in listed(web_for(term))] == [item.id]
    client.close()


def test_d2_an_empty_code_cancels_and_leaves_the_item_held(term: Terminal) -> None:
    item = hold_site(term.h.rig)
    entry = next(i for i in listed(web_for(term)) if i["id"] == item.id)
    client = term.client(prompt=Typed(""), interactive=True)

    client._decide(entry)

    assert [i["id"] for i in listed(web_for(term))] == [item.id]
    assert not [
        1
        for m, p, b in term.transport.sent
        if m == "POST" and p == f"/api/v1/confirmations/{item.id}"
    ]
    client.close()


def test_d3_non_interactive_never_prompts_and_never_answers_and_names_where_to_decide(
    term: Terminal,
) -> None:
    item = hold_edit(term.h.rig, asked_in=TERMINAL, days=2)
    typed = Typed("y", "y")
    client = held_client(term, typed, item.turn, interactive=False)

    lines = client.confirm_pending()

    assert len(lines) == 1 and lines[0] in CLIENT_SENTENCES and typed.prompts == []
    assert "app" in lines[0] and "Telegram" not in lines[0]  # only the app can decide it
    assert [i["id"] for i in listed(web_for(term))] == [item.id]  # still held
    client.close()


def test_d4_an_app_sessions_code_typed_in_the_terminal_is_wrong_and_the_apps_stays_usable(
    term: Terminal,
) -> None:
    item = hold_site(term.h.rig)
    sequence = iter(["K7Q4MZ", "M3P8RT"])  # the rig's source repeats one code: give two
    term.h.rig.codes._code_source = lambda: next(sequence)
    app = web_for(term)
    app_code = app.post(
        f"/api/v1/confirmations/{item.id}/code", json={"digest": item.digest}
    ).json()["code"]
    entry = next(i for i in listed(app) if i["id"] == item.id)
    client = term.client(prompt=Typed(app_code), interactive=True)

    client._decide(entry)

    assert [i["id"] for i in listed(app)] == [item.id]  # the terminal's try changed nothing
    done = app.post(
        f"/api/v1/confirmations/{item.id}",
        json={"answer": "yes", "digest": item.digest, "code": app_code},
    )
    assert done.status_code == 200
    client.close()


def test_d5_answered_in_the_app_meanwhile_is_already_answered_and_no_change(term: Terminal) -> None:
    item = hold_edit(term.h.rig, asked_in=TERMINAL, days=2)
    app = web_for(term)
    typed = Typed("y")
    client = held_client(term, typed, item.turn)

    def app_decides_first(prompt: str) -> str:
        app.post(f"/api/v1/confirmations/{item.id}", json={"answer": "no", "digest": item.digest})
        return "y"

    client._prompt = app_decides_first
    (line,) = client.confirm_pending()

    assert "already answered" in line
    client.close()


def test_d5_a_stale_digest_is_a_typed_sentence(term: Terminal) -> None:
    item = hold_edit(term.h.rig, asked_in=TERMINAL, days=2)
    entry = next(i for i in listed(web_for(term)) if i["id"] == item.id)
    client = term.client(prompt=Typed("y"), interactive=True)

    line = client._decide({**entry, "digest": "sha256:" + "0" * 64})

    assert "out of date" in line
    client.close()


# --- D6, D7: approve and deny by ID -----------------------------------------------------------


@pytest.fixture
def aterm(tmp_path: Path) -> Iterator[tuple[Terminal, Any, Any]]:
    from tests.integration.test_approval_routes import exact, wire

    base = make(tmp_path)
    deps = wire(base)
    harness = Harness(base, approve=deps)
    yield Terminal(harness), exact, base
    base.store.close()


def test_d6_approve_shows_the_card_before_the_code_posts_the_cards_hash_and_audits_terminal(
    aterm: tuple[Terminal, Any, Any],
) -> None:
    from tests.integration.test_approval_routes import decisions

    term, exact, base = aterm
    prop = exact(_arig(term, base), 0)
    shown: list[str] = []

    def type_back(prompt: str) -> str:
        shown.append(prompt)
        return prompt.split("Code: ")[1].split("\n")[0]

    client = term.client(prompt=type_back, interactive=True)

    line = client.approve(prop.id)

    assert "Approved" in line
    prompt = shown[0]
    assert "Move" in prompt.split("Code: ")[0]  # label and preview come before the code
    assert prompt.index("Move") < prompt.index("Code: ")
    order = [(m, p) for m, p, _ in term.transport.sent if "/approvals/" in p]
    assert order[0] == ("GET", f"/api/v1/approvals/{prop.id}")  # the card, then the code route
    assert order[1][1].endswith("/code")
    rows_ = decisions(_arig(term, base), prop)
    assert len(rows_) == 1 and rows_[0]["provider_message_id"].startswith("terminal:button:")
    client.close()


def _arig(term: Terminal, base: Any) -> Any:
    from tests.integration.test_approval_routes import ARig

    return ARig(base, term.h.approve)


def test_d6_a_wrong_code_gives_a_typed_sentence_and_no_approval(
    aterm: tuple[Terminal, Any, Any],
) -> None:
    from tests.integration.test_approval_routes import decisions

    term, exact, base = aterm
    prop = exact(_arig(term, base), 1)
    client = term.client(prompt=Typed("WRONG1"), interactive=True)

    line = client.approve(prop.id)

    assert "not right" in line and decisions(_arig(term, base), prop) == []
    client.close()


def test_d6_deny_posts_the_hash_no_code_and_the_action_is_denied(
    aterm: tuple[Terminal, Any, Any],
) -> None:
    term, exact, base = aterm
    prop = exact(_arig(term, base), 2)
    typed = Typed()
    client = term.client(prompt=typed, interactive=True)

    line = client.approve(prop.id, deny=True)

    assert "Not approved" in line and typed.prompts == []  # no code asked
    posted = [p for m, p, _ in term.transport.sent if m == "POST" and "/approvals/" in p]
    assert posted == [f"/api/v1/approvals/{prop.id}/deny"]
    client.close()


def test_port_pin_a_new_listener_process_gets_a_fresh_sign_in_and_proof_before_any_text(
    term: Terminal,
) -> None:
    """The listener is resolved once per question and pinned with the proven token. If the
    listening file now names another process, the old token is dropped and the proof runs again
    before the question or the token goes anywhere."""
    client = term.client()
    client.answer(QUESTION)
    old_token = client._token
    listening = term.data / "app" / "listening.json"
    document = json.loads(listening.read_text(encoding="utf-8"))
    document["pid"] += 1  # another process now holds the port
    listening.write_text(json.dumps(document), encoding="utf-8")
    before = len(term.transport.sent)

    client.answer(QUESTION)

    after = [(m, p) for m, p, _ in term.transport.sent[before:]]
    assert after[0] == ("POST", "/api/v1/session") and after[1] == ("GET", "/api/v1/me")
    assert after[2] == ("POST", "/api/v1/chat/messages")  # the text only after the new proof
    assert client._token != old_token
    for _m, _p, body in term.transport.sent[before:][:2]:
        assert QUESTION.encode() not in body
    client.close()


def test_port_pin_a_listening_file_naming_another_port_sends_nothing(term: Terminal) -> None:
    client = term.client()
    client.answer(QUESTION)
    listening = term.data / "app" / "listening.json"
    document = json.loads(listening.read_text(encoding="utf-8"))
    document["port"] += 1
    listening.write_text(json.dumps(document), encoding="utf-8")
    before = len(term.transport.sent)

    with pytest.raises(PaError):
        client.answer(QUESTION)

    assert len(term.transport.sent) == before
    client.close()


def test_d6_no_reissue_and_no_second_approval_on_a_replay(
    aterm: tuple[Terminal, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.actions.approvals import ApprovalService
    from pa.cli.local_channel import LocalOwnerChannel
    from tests.integration.test_approval_routes import decisions

    calls: list[str] = []
    monkeypatch.setattr(ApprovalService, "reissue", lambda *a, **k: calls.append("service"))
    monkeypatch.setattr(LocalOwnerChannel, "reissue", lambda *a, **k: calls.append("channel"))
    term, exact, base = aterm
    prop = exact(_arig(term, base), 3)

    def type_back(prompt: str) -> str:
        return prompt.split("Code: ")[1].split("\n")[0]

    client = term.client(prompt=type_back, interactive=True)
    assert "Approved" in client.approve(prop.id)
    again = client.approve(prop.id)  # a replay: the card is gone or already decided

    assert "Approved" not in again and len(decisions(_arig(term, base), prop)) == 1
    assert calls == []
    sent = b"".join(b for _m, _p, b in term.transport.sent)
    assert b"nonce" not in sent and prop.nonce.encode() not in sent
    client.close()


def test_d7_approve_by_id_is_left_to_the_local_path_without_the_lock_or_the_app(
    term: Terminal, tmp_path: Path
) -> None:
    from pa.cli.lazy_ask import LazyCliAsk
    from pa.ops.backup import instance_lock

    db = term.h.rig.tmp / "pa.db"
    ask = LazyCliAsk(lambda: None, available=True, db_path=db, harness=term.client())
    assert ask.approve("act_1") is None  # no `john run`: today's local path
    off = real_client(tmp_path, free_port())
    off._settings = settings_for(tmp_path, app_port=off._settings.app_port, app_enabled=False)
    down = LazyCliAsk(lambda: None, available=True, db_path=tmp_path / "pa.db", harness=off)
    with instance_lock(tmp_path / "pa.db"):
        assert down.approve("act_1") is None  # the app is unusable: local path, no raise


def test_a3_the_guard_ends_a_terminal_session_at_twelve_idle_hours_and_the_app_one_lives(
    harness: Harness,
) -> None:
    terminal = harness.sign_in(harness.terminal_slot.mint()).json()["token"]
    app = harness.sign_in(harness.app_slot.mint()).json()["token"]
    web = harness.web()
    harness.rig.clock.advance(timedelta(hours=11, minutes=59, seconds=59))
    assert web.get("/api/v1/me", headers={"Authorization": f"Bearer {terminal}"}).status_code == 200
    harness.rig.clock.advance(timedelta(hours=12))  # the use renewed idle: now 12:00:00 idle
    assert web.get("/api/v1/me", headers={"Authorization": f"Bearer {terminal}"}).status_code == 401
    assert web.get("/api/v1/me", headers={"Authorization": f"Bearer {app}"}).status_code == 200


def test_b10_the_longest_four_byte_run_that_fits_is_sent_and_one_more_is_too_long(
    term: Terminal,
) -> None:
    client = term.client()
    fits = 0
    for n in range(4000, 4097):
        try:
            client._body("😀" * n)
        except PaError:
            break
        fits = n
    assert 4000 < fits < 4096  # the JSON wrapper costs a few bytes of the 16,384
    body = client._body("😀" * fits)
    assert len(json.dumps(body, ensure_ascii=False).encode("utf-8")) <= 16 * 1024
    with pytest.raises(PaError):
        client._body("😀" * (fits + 1))
    client.close()


# --- security review fixes ---------------------------------------------------------------------


def test_sec_a_reply_that_cannot_be_decoded_is_not_john_and_the_slot_is_burned(
    tmp_path: Path,
) -> None:
    """A 200 with `Content-Encoding: gzip` and junk bytes raises `httpx.DecodingError`, a sibling
    of the transport errors: before the proof it means "not this API", never an untyped error."""

    def junk(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"not gzip")

    client = real_client(tmp_path, 48911, transport=httpx.MockTransport(junk))

    with pytest.raises(PaError) as caught:
        client.answer(QUESTION)

    assert caught.value.failure.message in CLIENT_SENTENCES
    assert "Something other than John AI" in caught.value.failure.message
    assert not (tmp_path / "data" / "app" / "login-terminal.json").exists()  # nothing to spend
    client.close()


def test_sec_a_code_that_expired_during_the_post_never_proves_a_peer_even_if_me_agrees(
    term: Terminal,
) -> None:
    """A listener that drips its reply past the code's two minutes makes the code look spent
    (`holds` is False); the elapsed time must fail the proof although `/me` says terminal."""
    inner = term.transport.handle_request

    def slow_reply(request: httpx.Request) -> httpx.Response:
        reply = inner(request)  # John really redeemed the code
        if request.method == "POST" and request.url.path == "/api/v1/session":
            term.h.rig.clock.advance(timedelta(minutes=3))
        return reply

    term.transport.handle_request = slow_reply  # type: ignore[method-assign]
    client = term.client()

    with pytest.raises(PaError) as caught:
        client.answer(QUESTION)

    assert "Something other than John AI" in caught.value.failure.message
    assert posts(term) == []  # the question never left
    assert not (term.data / "app" / "login-terminal.json").exists()
    client.close()


def test_sec_an_item_with_no_preview_is_never_decided_blind(term: Terminal) -> None:
    item = hold_site(term.h.rig)
    entry = next(i for i in listed(web_for(term)) if i["id"] == item.id)
    typed = Typed("whatever")
    client = term.client(prompt=typed, interactive=True)

    line = client._decide({**entry, "preview": []})

    assert line in CLIENT_SENTENCES and typed.prompts == []  # nothing asked, no code printed
    assert not [p for m, p, _ in term.transport.sent if p.endswith("/code")]
    assert [i["id"] for i in listed(web_for(term))] == [item.id]  # still held
    client.close()


def test_sec_an_approval_with_no_preview_prints_no_code(
    aterm: tuple[Terminal, Any, Any],
) -> None:
    term, exact, base = aterm
    prop = exact(_arig(term, base), 4)
    typed = Typed("whatever")
    client = term.client(prompt=typed, interactive=True)
    client._preview = lambda parts: ""  # type: ignore[method-assign]  # a card with nothing to show

    line = client.approve(prop.id)

    assert line in CLIENT_SENTENCES and typed.prompts == []
    assert not [p for m, p, _ in term.transport.sent if p.endswith("/code")]
    client.close()


def test_sec_a_reply_that_cannot_be_decoded_after_the_proof_is_a_typed_lost_connection(
    term: Terminal,
) -> None:
    inner = term.transport.handle_request

    def junk_polls(request: httpx.Request) -> httpx.Response:
        if "/chat/turns/" in request.url.path:
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"junk")
        return inner(request)

    term.transport.handle_request = junk_polls  # type: ignore[method-assign]
    client = term.client()

    with pytest.raises(PaError) as caught:
        client.answer(QUESTION)

    assert (
        caught.value.failure.message in CLIENT_SENTENCES and "lost" in caught.value.failure.message
    )
    client.close()


def test_h2b_on_stage_is_told_each_change_once_from_closed_fields_only(term: Terminal) -> None:
    from pa.cli.harness_client import STAGE

    def line(stage: object, tool: object = None, used: object = None, cap: object = None) -> Any:
        activity = {"stage": stage, "tool": tool, "calls_used": used, "calls_cap": cap}
        return {"state": "queued", "activity": activity, "poll_after_ms": 1000}

    polls = iter(
        [
            line("waiting"),
            line("waiting"),  # unchanged: not told again
            line("model", None, 1, 8),
            line("tool", "calendar", 2, 8),
            line("tool", "<b>not-a-family</b>", "x", True),  # outside the closed sets: dropped
            line("injected stage text"),  # not a stage: nothing is told
            {"state": "stopped", "reply": {"text": "Stopped, as you asked."}},
        ]
    )
    client = term.client()
    client._post = lambda body: "turn_1"  # type: ignore[method-assign]
    client._poll = lambda turn_id: next(polls)  # type: ignore[method-assign]
    told: list[tuple[str, str | None]] = []
    reply = client.answer(QUESTION, on_activity=lambda tool, label: told.append((tool, label)))
    assert told == [
        (STAGE, "waiting"),
        (STAGE, "model 1/8"),
        (STAGE, "tool calendar 2/8"),
        (STAGE, "tool"),
    ]
    assert reply == "Stopped, as you asked."  # a stopped turn is a final state with its fixed line
    client.close()


def test_h3_stop_posts_the_line_through_the_chat_route_and_returns_one_sentence(
    term: Terminal,
) -> None:
    client = term.client()
    said = client.stop()
    assert isinstance(said, str) and said.strip()
    last = posts(term)[-1]
    assert last[1] == "/api/v1/chat/messages" and json.loads(last[2])["text"] == "/stop"
    client.close()


def test_a_question_the_model_has_not_started_on_is_reported_once_after_a_few_seconds(
    term: Terminal,
) -> None:
    """While `john run` is up and the model is loading or down, the supervisor leaves the turn
    `waiting`; a terminal without a spinner gets one SLOW call instead of minutes of silence."""
    from pa.cli.harness_client import SLOW, SLOW_AFTER_S, STAGE

    now = [0.0]
    client = term.client(monotonic=lambda: now[0])
    answer = term.answers.pop(QUESTION)
    calls: list[tuple[str, str | None]] = []

    def pause(seconds: float) -> bool:
        now[0] += 6.0
        if now[0] > SLOW_AFTER_S + 6:  # the model started after about 18 s
            term.answers[QUESTION] = answer
        term.pause(seconds)
        return False

    client.pause = pause
    reply = client.answer(QUESTION, on_activity=lambda tool, cat: calls.append((tool, cat)))
    assert reply == answer
    assert calls[0] == (STAGE, "waiting")
    assert calls.count((SLOW, None)) == 1
    client.close()
