"""H1a part E: the chat routes of the app API (AD-38, `docs/slices/APP-api-v1.md`, "Chat").

Starlette's `TestClient` (and httpx over the ASGI app for the concurrent cases) drives the real
guard and routes over the real SQLite store of the D6 synthetic world, with an injected clock. The
control connection, the recovery state and the ask path are injected through `ChatDeps`; the two
tests at the end run the real supervisor (`Supervisor.chat_deps`) so the route and the ask step
meet. Synthetic data only.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, SessionOrigin, Sessions
from pa.appserver.chat import (
    SESSION_POSTS_PER_MINUTE,
    ChatDeps,
    InterfaceConnection,
    InterfaceState,
)
from pa.appserver.server import create_app
from pa.appserver.views import ViewDeps
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId
from pa.core.models import OwnerInterface, RuntimeMode, TrustedChannel, issue_trusted_context
from pa.memory.conversation import (
    API_APP_PREFIX,
    API_TERMINAL_PREFIX,
    APP_CHAT_ID,
    CLI_CHAT_ID,
    LAN_APP_PREFIX,
    ConversationLog,
)
from pa.ops.run_status import RuntimeView
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    SOURCE_CONN,
    World,
    build_world,
)
from tests.integration.test_appserver_api import settings_for

PORT = 48766
BASE = f"http://127.0.0.1:{PORT}"
HEX = "ab" * 32
QUESTION = "When is my flight to Lisbon?"
SECRET_LINES = [
    f"please do /approve act_1 sha256:{HEX} nonce_value_123 now",
    f"sha256:{HEX}",
    f"sha256:{HEX.upper()}",
    "/sites confirm ABCD-EFGH",
    "/sources confirm ABC123",
    "first\n/sites confirm ABCD-EFGH\nlast",
]
EXACT_APPROVE = f"/approve act_1 sha256:{HEX} nonce_value_123"


def owner_ctx() -> Any:
    """The terminal's context, as the app server holds it: the app acts as `cli`."""
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def other_ctx() -> Any:
    return issue_trusted_context(OTHER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def cid() -> str:
    return str(uuid.uuid4())


@dataclass
class Chat:
    w: World
    app: Starlette
    sessions: Sessions
    deps: ChatDeps
    wakes: list[int] = field(default_factory=list)
    languages: dict[str, str | None] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    deps_for_view: ViewDeps | None = None

    @property
    def log(self) -> ConversationLog:
        return self.deps.log

    def client(
        self,
        interface: OwnerInterface = OwnerInterface.APP,
        origin: SessionOrigin = SessionOrigin.LOOPBACK,
    ) -> TestClient:
        client = TestClient(self.app, base_url=BASE, raise_server_exceptions=False)
        token = self.sessions.open(interface=interface, origin=origin)
        client.headers["Authorization"] = f"Bearer {token}"
        return client

    def async_client(self, interface: OwnerInterface = OwnerInterface.APP) -> httpx.AsyncClient:
        token = self.sessions.open(interface=interface)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=BASE,
            headers={"Authorization": f"Bearer {token}"},
        )

    def turns(self) -> int:
        return self.log.count(owner_ctx())

    def counts(self) -> tuple[int, int, int]:
        with self.w.store.db.reader() as conn:
            return (
                conn.execute("SELECT count(*) FROM conversation_turns").fetchone()[0],
                conn.execute("SELECT count(*) FROM source_events").fetchone()[0],
                conn.execute("SELECT count(*) FROM jobs").fetchone()[0],
            )


def make_chat(
    tmp: Path,
    *,
    per_hour: int = 20,
    connection: InterfaceConnection | None = None,
    ask_wired: bool = True,
    minimal: bool = False,
) -> Chat:
    tmp.mkdir(parents=True, exist_ok=True)
    w = build_world(tmp)
    clock: VirtualClock = w.clock
    log = ConversationLog(w.store, clock)
    state: dict[str, Any] = {
        "connection": connection or InterfaceConnection(InterfaceState.OK, CONTROL_CONN),
        "recovering": False,
        "minimal": minimal,
        "fail": False,
    }
    wakes: list[int] = []
    languages: dict[str, str | None] = {}

    def connection_now() -> InterfaceConnection:
        if state["fail"]:
            raise sqlite3.OperationalError("database is locked")
        return state["connection"]

    cdeps = ChatDeps(
        log=log,
        store=w.store,
        ctx=issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
        clock=clock,
        connection=connection_now,
        recovering=lambda: bool(state["recovering"]),
        wake=lambda: wakes.append(1),
        note_language=languages.__setitem__,
        minimal=lambda: bool(state["minimal"]),
        per_hour=per_hour,
        cap_window=timedelta(hours=1),
        queue_window=timedelta(minutes=10),
        stale_after=timedelta(minutes=10),
        expired_after=timedelta(days=1),
        ask_wired=ask_wired,
    )
    view_deps = ViewDeps(
        store=w.store,
        ctx=cdeps.ctx,
        clock=clock,
        settings=settings_for(tmp),
        db_path=tmp / "pa.db",
        runtime=lambda: RuntimeView(True, "running", None, ()),
        minimal=lambda: bool(state["minimal"]),
        roles={},
    )
    sessions = Sessions(clock)
    app = create_app(
        deps=view_deps,
        logins=LoginCodes(tmp / "app" / "login.json", clock),
        sessions=sessions,
        port=PORT,
        chat=cdeps,
    )
    return Chat(w, app, sessions, cdeps, wakes, languages, state, view_deps)


@pytest.fixture
def chat(tmp_path: Path) -> Iterator[Chat]:
    made = make_chat(tmp_path)
    yield made
    made.w.store.close()


def post(
    client: TestClient,
    text: str = QUESTION,
    *,
    client_id: str | None = None,
    language: str | None = None,
) -> Any:
    return client.post(
        "/api/v1/chat/messages",
        json={"client_id": client_id or cid(), "text": text, "language": language},
    )


def error_of(response: Any) -> dict[str, Any]:
    return response.json()["error"]


def answer(chat: Chat, turn_id: str, text: str, outcome: str = "answered", **plan: Any) -> None:
    """What the supervisor does: store the reply to a stored question."""
    seq = int(turn_id.removeprefix("turn_"))
    view = chat.log.turn_view(chat.deps.ctx, seq)
    assert view is not None
    chat.log.record_reply(owner_ctx(), view.owner, text, plan={"outcome": outcome, **plan})


# --- E1, E14, E17: a question, no Telegram, features -------------------------------------------


def test_e1_a_question_is_stored_queued_and_read_back_answered(chat: Chat) -> None:
    client = chat.client()
    response = post(client, language="pt")

    assert response.status_code == 202
    body = response.json()
    assert body["kind"] == "question" and body["state"] == "queued" and body["repeated"] is False
    assert body["poll_after_ms"] == 1000 and chat.wakes == [1]
    assert list(chat.languages.values()) == ["pt"]
    turn_id = body["turn_id"]
    first = client.get(f"/api/v1/chat/turns/{turn_id}").json()
    assert first["state"] == "queued" and first["reply"] is None and first["interface"] == "app"
    assert first["question"] == QUESTION
    # Not the one being answered (this rig has no supervisor): waiting, nothing else known (H2b).
    assert first["activity"] == {
        "stage": "waiting", "tool": None, "calls_used": None, "calls_cap": None,
        "seconds": None, "since": None,
    }  # fmt: skip
    answer(chat, turn_id, "Your flight leaves on 23 December.")
    done = client.get(f"/api/v1/chat/turns/{turn_id}").json()
    assert done["state"] == "answered" and done["category"] is None
    assert done["reply"]["text"] == "Your flight leaves on 23 December."
    assert done["poll_after_ms"] is None


def test_e14_no_telegram_connection_stores_nothing_and_features_is_empty(tmp_path: Path) -> None:
    made = make_chat(tmp_path, connection=InterfaceConnection(InterfaceState.NONE))
    try:
        client = made.client()
        before = made.counts()
        response = post(client)

        assert response.status_code == 503
        assert error_of(response)["message"] == "Pair Telegram first: john onboard telegram."
        assert made.counts() == before and made.wakes == []
        assert client.get("/api/v1/me").json()["features"] == []
        assert client.get("/api/v1/chat/turns").status_code == 200
    finally:
        made.w.store.close()


def test_e17_features_lists_chat_when_a_question_would_be_accepted(
    chat: Chat, tmp_path: Path
) -> None:
    client = chat.client()
    assert client.get("/api/v1/me").json()["features"] == ["chat"]
    chat.state["connection"] = InterfaceConnection(InterfaceState.PAUSED)
    assert client.get("/api/v1/me").json()["features"] == []
    chat.state["connection"] = InterfaceConnection(InterfaceState.OK, CONTROL_CONN)
    assert client.get("/api/v1/me").json()["features"] == ["chat"]
    unwired = make_chat(tmp_path / "unwired", ask_wired=False)
    try:
        assert unwired.client().get("/api/v1/me").json()["features"] == []
    finally:
        unwired.w.store.close()
    features = client.get("/api/v1/me").json()["features"]
    allowed = ["chat", "commands", "confirmations", "approvals", "activity"]
    assert features == [f for f in allowed if f in features]  # closed set, in order
    for name in features:  # every listed feature's routes answer neither 404 nor 405
        assert name == "chat"
        assert client.get("/api/v1/chat/turns").status_code not in {404, 405}
        assert client.get("/api/v1/chat/turns/turn_1").status_code != 405
        assert post(client).status_code not in {404, 405}


# --- E2, E3, E4: secrets and commands ----------------------------------------------------------


@pytest.mark.parametrize("line", SECRET_LINES)
def test_e2_a_secret_shaped_line_is_refused_before_storage_and_leaves_no_trace(
    chat: Chat, line: str, caplog: pytest.LogCaptureFixture
) -> None:
    client = chat.client()
    before = chat.counts()
    key = cid()
    with caplog.at_level(logging.DEBUG):
        first = post(client, line, client_id=key)
        again = post(client, line, client_id=key)

    for response in (first, again):
        assert response.status_code == 403
        assert error_of(response)["reason"] == "secret_shaped"
        assert "repeated" not in response.text
    assert chat.counts() == before and chat.wakes == []
    assert len(chat.deps.records) == 0  # not even a hash
    assert HEX not in caplog.text and "ABCD-EFGH" not in caplog.text


def test_e2_a_terminal_sessions_bare_approve_passes_to_the_command_reply(chat: Chat) -> None:
    client = chat.client(OwnerInterface.TERMINAL)
    before = chat.counts()
    response = post(client, EXACT_APPROVE)

    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "command" and body["executed"] is False
    assert chat.counts() == before and chat.wakes == []


def test_e3_an_app_sessions_exact_approve_line_is_refused_by_step_4(
    chat: Chat, caplog: pytest.LogCaptureFixture
) -> None:
    client = chat.client()
    before = chat.counts()
    with caplog.at_level(logging.DEBUG):
        response = post(client, EXACT_APPROVE)

    assert response.status_code == 200
    assert response.json() == {
        "schema": 1,
        "kind": "command",
        "executed": False,
        "category": "permission_denied",
        "reason": None,
        "repeated": False,
        "reply": "Approve it with the code on the approval card.",
    }
    assert chat.counts() == before and len(chat.deps.records) == 0
    assert HEX not in caplog.text


@pytest.mark.parametrize("line", ["/done obl_x", "/rename obl_x New", "/new"])
def test_e4_a_parsed_command_on_a_server_with_no_runner_is_a_fixed_reply_never_a_question(
    chat: Chat, line: str
) -> None:
    client = chat.client()
    before = chat.counts()
    key = cid()
    response = post(client, line, client_id=key)

    body = response.json()
    assert response.status_code == 200 and body["executed"] is False
    assert body["category"] == "source_unavailable" and body["repeated"] is False
    assert body["reply"] == "Commands are not available here."
    assert chat.counts() == before and chat.wakes == []


@pytest.mark.parametrize("line", ["/frobnicate", "  /done obl_x"])
def test_e4_an_unparseable_line_gets_the_routers_sentence(chat: Chat, line: str) -> None:
    from pa.channel.inbound import refusal_for
    from pa.core.results import ErrorCategory, PaError

    client = chat.client()
    body = post(client, line).json()

    assert body["category"] == "invalid_input" and body["executed"] is False
    assert body["reply"] == refusal_for(PaError(ErrorCategory.INVALID_INPUT, "x"))
    assert chat.turns() == 0 and chat.wakes == []


def test_e4_a_sites_confirm_line_is_refused_by_step_5_first(chat: Chat) -> None:
    response = post(chat.client(), "/sites confirm X1Y2-Z3W4")

    assert response.status_code == 403 and error_of(response)["reason"] == "secret_shaped"


# --- E5, E6: replays and the caps' freshness ---------------------------------------------------


def test_e5_a_replay_is_the_same_turn_and_other_text_is_a_409(chat: Chat) -> None:
    client = chat.client()
    key = cid()
    first = post(client, client_id=key).json()
    again = post(client, client_id=key)

    assert again.status_code == 202
    assert again.json()["turn_id"] == first["turn_id"] and again.json()["repeated"] is True
    assert chat.turns() == 1
    other = post(client, "something else", client_id=key)
    assert other.status_code == 409 and error_of(other)["category"] == "ambiguous"


def test_e5_after_a_restart_the_log_still_finds_the_turn(chat: Chat) -> None:
    client = chat.client()
    key = cid()
    first = post(client, client_id=key).json()
    chat.deps.records._seen.clear()  # pyright: ignore[reportPrivateUsage]  # the memory a restart loses
    again = post(client, client_id=key)

    assert again.json()["turn_id"] == first["turn_id"] and again.json()["repeated"] is True
    assert chat.turns() == 1
    assert chat.wakes == [1]  # the replay did not wake the ask step again


def test_e5_an_app_and_a_terminal_session_with_one_client_id_make_two_turns(chat: Chat) -> None:
    key = cid()
    app = post(chat.client(), client_id=key).json()
    terminal = post(chat.client(OwnerInterface.TERMINAL), client_id=key).json()

    assert app["turn_id"] != terminal["turn_id"] and chat.turns() == 2
    interfaces = [t["interface"] for t in chat.client().get("/api/v1/chat/turns").json()["turns"]]
    assert interfaces == ["app", "terminal"]


def test_e5_a_lan_session_stores_the_lan_transport_id(chat: Chat) -> None:
    key = cid()
    post(chat.client(origin=SessionOrigin.LAN), client_id=key)
    post(chat.client(), client_id=key)

    with chat.w.store.db.reader() as conn:
        ids = sorted(
            r[0] for r in conn.execute("SELECT provider_message_id FROM conversation_turns")
        )
    assert ids == sorted([f"{LAN_APP_PREFIX}{key}", f"{API_APP_PREFIX}{key}"])


def test_e5_after_a_repair_a_new_turn_is_stored_on_the_new_connection(chat: Chat) -> None:
    client = chat.client()
    key = cid()
    first = post(client, client_id=key).json()
    chat.deps.records._seen.clear()  # pyright: ignore[reportPrivateUsage]
    chat.state["connection"] = InterfaceConnection(InterfaceState.OK, SOURCE_CONN)  # a new bot
    second = post(client, client_id=key).json()

    assert second["turn_id"] != first["turn_id"] and second["repeated"] is False
    assert client.get(f"/api/v1/chat/turns/{first['turn_id']}").status_code == 200  # still there


@pytest.mark.anyio
async def test_e5_two_identical_posts_at_once_make_one_turn(chat: Chat) -> None:
    key = cid()
    results: list[httpx.Response] = []
    async with chat.async_client() as client:

        async def one() -> None:
            results.append(
                await client.post(
                    "/api/v1/chat/messages",
                    json={"client_id": key, "text": QUESTION, "language": None},
                )
            )

        async with anyio.create_task_group() as tg:
            tg.start_soon(one)
            tg.start_soon(one)
    assert [r.status_code for r in results] == [202, 202]
    assert len({r.json()["turn_id"] for r in results}) == 1
    assert sorted(r.json()["repeated"] for r in results) == [False, True]
    assert chat.turns() == 1


def test_e6_a_replayed_cap_refusal_is_evaluated_fresh(tmp_path: Path) -> None:
    made = make_chat(tmp_path)
    try:
        client = made.client(OwnerInterface.TERMINAL)
        ids = [post(client).json()["turn_id"] for _ in range(5)]
        key = cid()
        full = post(client, client_id=key)
        assert full.status_code == 429 and error_of(full)["reason"] == "queue_full"
        again = post(client, client_id=key)
        assert again.status_code == 429 and "repeated" not in again.text  # not a cached answer
        answer(made, ids[0], "done")
        freed = post(client, client_id=key)
        assert freed.status_code == 202 and freed.json()["state"] == "queued"
        assert freed.json()["repeated"] is False
    finally:
        made.w.store.close()


# --- E8, E9: turn reads ------------------------------------------------------------------------


def test_e8_only_this_owners_owner_turns_are_readable(chat: Chat) -> None:
    client = chat.client()
    turn_id = post(client).json()["turn_id"]
    answer(chat, turn_id, "fine")
    with chat.w.store.db.reader() as conn:
        reply_seq = conn.execute(
            "SELECT seq FROM conversation_turns WHERE role = 'assistant'"
        ).fetchone()[0]
    other = ConversationLog(chat.w.store, chat.w.clock).record_owner_message(
        other_ctx(),
        connection_id="conn_other_owner",
        chat_id=APP_CHAT_ID,
        provider_message_id="x",
        text="another owner's words",
    )

    assert client.get(f"/api/v1/chat/turns/turn_{reply_seq}").status_code == 404
    assert client.get(f"/api/v1/chat/turns/{other.turn_id}").status_code == 404
    assert client.get("/api/v1/chat/turns/turn_99999").status_code == 404
    assert client.get(f"/api/v1/chat/turns/{turn_id}").status_code == 200


def test_e8_a_bad_turn_id_is_a_404_with_no_store_read(chat: Chat) -> None:
    client = chat.client()
    reads: list[int] = []
    original = ConversationLog.turn_view

    def spy(self: ConversationLog, *args: Any, **kwargs: Any) -> Any:
        reads.append(1)
        return original(self, *args, **kwargs)

    ConversationLog.turn_view = spy  # type: ignore[method-assign,assignment]  # a counting wrapper
    try:
        for bad in ("turn_x", "turn_", "turn_" + "1" * 19, "turn_-1", "t_5"):
            assert client.get(f"/api/v1/chat/turns/{bad}").status_code == 404
        assert reads == []
        client.get("/api/v1/chat/turns/turn_1")
        assert reads == [1]
    finally:
        ConversationLog.turn_view = original  # type: ignore[method-assign]


OUTCOMES = [
    ("answered", "answered", None),
    ("budget_exhausted", "refused", "budget_exhausted"),
    ("model_unavailable", "refused", "source_unavailable"),
    ("unreliable", "refused", "verifier_failed"),
    ("expired", "expired", None),
    ("stopped", "stopped", None),
    ("erased", "erased", None),
    ("something_older", "answered", None),
]


@pytest.mark.parametrize(("outcome", "state", "category"), OUTCOMES)
def test_e9_each_plan_outcome_maps_to_the_contracts_state(
    chat: Chat, outcome: str, state: str, category: str | None
) -> None:
    client = chat.client()
    turn_id = post(client).json()["turn_id"]
    answer(chat, turn_id, "[erased]" if outcome == "erased" else "reply text", outcome)
    body = client.get(f"/api/v1/chat/turns/{turn_id}").json()

    assert body["state"] == state and body["category"] == category
    assert body["poll_after_ms"] is None
    assert (body["reply"] is None) is (state == "erased")
    if state in {"refused", "expired"}:
        assert body["reply"]["citations"] == []


def test_e9_polling_hints_and_orphans_follow_the_clock(chat: Chat) -> None:
    client = chat.client()
    turn_id = post(client).json()["turn_id"]
    clock = chat.w.clock

    def poll() -> dict[str, Any]:
        return client.get(f"/api/v1/chat/turns/{turn_id}").json()

    clock.advance(timedelta(minutes=1, seconds=59))
    assert poll()["poll_after_ms"] == 1000
    clock.advance(timedelta(seconds=2))
    assert poll()["poll_after_ms"] == 3000
    clock.advance(timedelta(minutes=7, seconds=58))  # 9 min 59 s
    assert poll()["poll_after_ms"] == 3000
    clock.advance(timedelta(seconds=2))
    assert poll()["poll_after_ms"] == 10000
    clock.advance(timedelta(hours=1))
    assert poll()["state"] == "queued"  # an app turn waits for the supervisor, up to a day
    clock.advance(timedelta(days=1))
    expired = poll()
    assert expired["state"] == "expired" and expired["reply"] is None
    assert expired["poll_after_ms"] is None


def test_e9_a_cli_orphan_reads_expired_after_ten_minutes_and_a_poll_stores_nothing(
    chat: Chat,
) -> None:
    clock = chat.w.clock
    turn = chat.log.record_owner_message(
        owner_ctx(),
        connection_id=str(CONTROL_CONN),
        chat_id=CLI_CHAT_ID,
        provider_message_id="cli_0123456789abcdef",
        text="a terminal question",
    )
    client = chat.client()
    clock.advance(timedelta(minutes=9))
    assert client.get(f"/api/v1/chat/turns/{turn.turn_id}").json()["state"] == "queued"
    clock.advance(timedelta(minutes=2))
    before = chat.counts()
    for _ in range(100):
        assert client.get(f"/api/v1/chat/turns/{turn.turn_id}").json()["state"] == "expired"
    assert client.get("/api/v1/chat/turns").status_code == 200
    assert chat.counts() == before and chat.wakes == []


# --- E10, E11: caps and the session rate -------------------------------------------------------


def test_e10_caps_apply_in_order_and_store_nothing_on_refusal(tmp_path: Path) -> None:
    made = make_chat(tmp_path, per_hour=20)
    try:
        client = made.client()
        terminal = made.client(OwnerInterface.TERMINAL)
        log, ctx = made.log, owner_ctx()
        for n in range(10):  # ten app and terminal questions, answered at once (no queue)
            sent = post(client if n % 2 else terminal, f"question {n}")
            assert sent.status_code == 202, sent.text
            answer(made, sent.json()["turn_id"], "ok")
        before = made.counts()
        capped = post(client)
        assert capped.status_code == 429 and error_of(capped)["reason"] == "interface_cap"
        assert made.counts() == before
        for n in range(10):  # Telegram can still ask, up to the hourly cap
            log.record_owner_message(
                ctx,
                connection_id=str(CONTROL_CONN),
                chat_id=CONTROL_CHAT,
                provider_message_id=f"tg_{n}",
                text=f"telegram {n}",
            )
        full = post(client)
        assert full.status_code == 429 and error_of(full)["reason"] == "hourly_cap"
        assert made.counts() == (before[0] + 10, before[1] + 10, before[2] + 10)
    finally:
        made.w.store.close()


@pytest.mark.anyio
async def test_e10_two_posts_at_the_last_free_slot_store_exactly_one(tmp_path: Path) -> None:
    made = make_chat(tmp_path, per_hour=20)
    try:
        client = made.client(OwnerInterface.TERMINAL)
        for n in range(4):
            post(client, f"queued {n}")
        results: list[httpx.Response] = []
        async with made.async_client(OwnerInterface.TERMINAL) as racing:

            async def one(n: int) -> None:
                results.append(
                    await racing.post(
                        "/api/v1/chat/messages",
                        json={"client_id": cid(), "text": f"race {n}", "language": None},
                    )
                )

            async with anyio.create_task_group() as tg:
                tg.start_soon(one, 1)
                tg.start_soon(one, 2)
        assert sorted(r.status_code for r in results) == [202, 429]
        assert made.turns() == 5
    finally:
        made.w.store.close()


def test_e11_the_session_rate_is_per_session_and_posts_only(chat: Chat) -> None:
    first = chat.client()
    second = chat.client()
    for _ in range(SESSION_POSTS_PER_MINUTE):
        assert post(first, "/frobnicate").status_code == 200
    limited = post(first, "/frobnicate")
    assert limited.status_code == 429 and error_of(limited)["reason"] == "session_rate"
    assert post(second, "/frobnicate").status_code == 200  # another session is unaffected
    for _ in range(30):
        assert first.get("/api/v1/chat/turns").status_code == 200  # GETs never count
    chat.w.clock.advance(timedelta(minutes=1, seconds=1))
    assert post(first, "/frobnicate").status_code == 200


def test_e11_the_rate_map_never_exceeds_its_bound(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.appserver.chat as chat_module

    monkeypatch.setattr(chat_module, "MAX_SESSIONS", 50)
    for _ in range(120):
        chat.deps.rates.exceeded(uuid.uuid4().hex, chat.w.clock.now())
    assert len(chat.deps.rates) == 50


# --- E12, E13: bodies and typed 503s -----------------------------------------------------------

BAD_BODIES: list[Any] = [
    {"client_id": cid(), "text": "hi", "language": None, "origin": "lan"},
    {"client_id": cid(), "text": "hi", "language": None, "interface": "terminal"},
    {"client_id": 5, "text": "hi", "language": None},
    {"client_id": cid(), "text": 5, "language": None},
    {"client_id": cid().upper(), "text": "hi", "language": None},
    {"client_id": cid().replace("-", "", 1), "text": "hi", "language": None},
    {"client_id": cid(), "text": "", "language": None},
    {"client_id": cid(), "text": "   ", "language": None},
    {"client_id": cid(), "text": "x" * 4097, "language": None},
    {"client_id": cid(), "text": "a\u0000b", "language": None},
    {"client_id": cid(), "text": "\ud800", "language": None},
    {"client_id": cid(), "text": "hi", "language": "fr"},
    {"client_id": cid(), "text": "hi"},
    ["not", "an", "object"],
]


@pytest.mark.parametrize("body", BAD_BODIES, ids=range(len(BAD_BODIES)))
def test_e12_a_bad_body_is_a_400_and_stores_nothing(chat: Chat, body: Any) -> None:
    import json

    client = chat.client()
    before = chat.counts()
    response = client.post(
        "/api/v1/chat/messages",
        content=json.dumps(body).encode("utf-8", "surrogatepass"),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400 and error_of(response)["category"] == "invalid_input"
    assert chat.counts() == before and chat.wakes == []


def test_e12_content_type_and_the_session_are_checked(chat: Chat) -> None:
    client = chat.client()
    plain = client.post(
        "/api/v1/chat/messages",
        content=b'{"client_id": "x"}',
        headers={"Content-Type": "text/plain"},
    )
    assert plain.status_code == 415
    token = client.headers["Authorization"].removeprefix("Bearer ")
    chat.sessions.close(token)  # signed out between the guard and the handler is the same path
    assert post(client).status_code == 401


def test_e12_a_loopback_session_never_stores_a_lan_transport_id(chat: Chat) -> None:
    key = cid()
    post(chat.client(), client_id=key)
    with chat.w.store.db.reader() as conn:
        (pmid,) = conn.execute("SELECT provider_message_id FROM conversation_turns").fetchone()
    assert pmid == f"{API_APP_PREFIX}{key}" and not pmid.startswith(LAN_APP_PREFIX)


def test_e13_each_store_failure_is_a_typed_503_with_its_sentence(chat: Chat) -> None:
    client = chat.client()
    before = chat.counts()
    cases: list[tuple[str, str | None, str]] = []

    chat.state["connection"] = InterfaceConnection(InterfaceState.NONE)
    cases.append(("no_telegram", None, "Pair Telegram first: john onboard telegram."))
    assert (r := post(client)).status_code == 503 and error_of(r)["message"] == cases[-1][2]
    chat.state["connection"] = InterfaceConnection(InterfaceState.PAUSED)
    r = post(client)
    assert r.status_code == 503 and "is not active" in error_of(r)["message"]
    chat.state["connection"] = InterfaceConnection(InterfaceState.OK, CONTROL_CONN)
    chat.state["recovering"] = True
    r = post(client)
    assert r.status_code == 503 and error_of(r)["reason"] == "recovery_hold"
    chat.state["recovering"] = False
    chat.state["fail"] = True
    r = post(client)
    assert r.status_code == 503 and error_of(r)["message"] == (
        "John could not store that. Try again."
    )
    chat.state["fail"] = False
    assert chat.counts() == before


def test_e13_no_ask_path_and_a_connection_that_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unwired = make_chat(tmp_path / "a", ask_wired=False)
    try:
        r = post(unwired.client())
        assert r.status_code == 503 and error_of(r)["message"] == (
            "John cannot answer questions in this setup."
        )
        assert unwired.counts()[0] == 0
    finally:
        unwired.w.store.close()
    moved = make_chat(tmp_path / "b")
    try:
        original = ConversationLog._owner_event  # pyright: ignore[reportPrivateUsage]

        def bump(self: ConversationLog, *args: Any, **kwargs: Any) -> Any:
            found = original(self, *args, **kwargs)
            with moved.w.store.writer.transaction() as conn:
                conn.execute("UPDATE connections SET generation = generation + 1")
            return found

        monkeypatch.setattr(ConversationLog, "_owner_event", bump)
        before = moved.counts()
        r = post(moved.client())
        assert r.status_code == 503 and error_of(r)["message"] == (
            "The Telegram connection just changed. Send it again."
        )
        assert moved.counts() == before
    finally:
        moved.w.store.close()


# --- E15, E16: history, masking, citations -----------------------------------------------------


def test_e15_history_pages_oldest_first_across_interfaces_and_validates_its_query(
    chat: Chat,
) -> None:
    app, terminal = chat.client(), chat.client(OwnerInterface.TERMINAL)
    ids = [
        post(app if n % 2 == 0 else terminal, f"question {n}").json()["turn_id"] for n in range(5)
    ]
    chat.log.record_owner_message(
        owner_ctx(),
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="tg_1",
        text="from telegram",
    )
    page = app.get("/api/v1/chat/turns", params={"limit": 3}).json()
    assert [t["question"] for t in page["turns"]] == ["question 3", "question 4", "from telegram"]
    assert [t["interface"] for t in page["turns"]] == ["terminal", "app", "telegram"]
    assert page["more"] is True and "activity" not in page["turns"][0]
    older = app.get(
        "/api/v1/chat/turns", params={"limit": 50, "before": page["turns"][0]["turn_id"]}
    ).json()
    assert [t["turn_id"] for t in older["turns"]] == ids[:3] and older["more"] is False
    chat.log.start_session(owner_ctx())  # `/new` empties the thread but deletes nothing
    assert app.get("/api/v1/chat/turns").json() == {"schema": 1, "turns": [], "more": False}
    assert len(app.get("/api/v1/chat/turns", params={"scope": "all"}).json()["turns"]) == 6
    assert app.get(f"/api/v1/chat/turns/{ids[0]}").status_code == 200
    for query in (
        {"limit": 0},
        {"limit": 51},
        {"limit": "x"},
        {"before": "turn_x"},
        {"before": "5"},
    ):
        assert app.get("/api/v1/chat/turns", params=query).status_code == 400


def test_e15_secret_shapes_in_a_stored_question_or_reply_read_as_hidden(chat: Chat) -> None:
    client = chat.client()
    line = f"remind me about /approve act_1 sha256:{HEX_UP} nonce_value_123 tomorrow"
    turn = chat.log.record_owner_message(
        owner_ctx(),
        connection_id=str(CONTROL_CONN),
        chat_id=CONTROL_CHAT,
        provider_message_id="tg_secret",
        text=line,
    )
    chat.log.record_reply(
        owner_ctx(),
        turn,
        f"Approve with sha256:{HEX} /sites confirm ABCD-EFGH",
        plan={"outcome": "answered"},
    )
    one = client.get(f"/api/v1/chat/turns/{turn.turn_id}")
    many = client.get("/api/v1/chat/turns")
    for blob in (one.text, many.text):
        assert HEX not in blob and HEX_UP not in blob and "ABCD-EFGH" not in blob
        assert "[hidden]" in blob
    assert one.json()["question"] == "remind me about [hidden] tomorrow"


HEX_UP = HEX.upper()


def put_source(chat: Chat, key: str, *, resource: str, author: str | None) -> str:
    """A message of another person in the D6 world, with a phone number or an email address as
    its chat and its sender: the label of a citation must show neither."""
    from pa.core.canonical import content_hash
    from pa.core.ids import EventId
    from pa.core.models import (
        AnchorProvenance,
        EventKind,
        RevisionAuthority,
        SourceEvent,
        TemporalAnchor,
        TemporalPrecision,
    )
    from tests.integration.d6_support import ctx as fixture_ctx

    event_id = EventId(f"evt_h1a_{key}")
    body = f"synthetic words {key}"
    chat.w.store.events.record_source_event(
        fixture_ctx(),
        SourceEvent(
            event_id=event_id,
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            connection_generation=1,
            provider_id=f"msg_h1a_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id=resource,
            author_handle=author,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=chat.w.clock.now(),
                zone="Europe/Brussels",
            ),
            observed_at=chat.w.clock.now(),
            content_hash=content_hash(body),
        ),
        body,
    )
    return f"event:{event_id}"


def stored_app_turn(chat: Chat, text: str = "what do you know") -> Any:
    return chat.log.record_owner_message(
        owner_ctx(),
        connection_id=str(CONTROL_CONN),
        chat_id=APP_CHAT_ID,
        provider_message_id=f"{API_APP_PREFIX}{cid()}",
        text=text,
    )


def test_e16_citations_keep_order_and_labels_show_no_phone_number_or_address(chat: Chat) -> None:
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    client = chat.client()
    owner = owner_ctx()
    phone = "+00 000 000 777"
    address = "someone@example.test"
    by_phone = put_source(chat, "phone", resource=phone, author=phone)
    by_mail = put_source(chat, "mail", resource=address, author=address)
    notes = OwnerNotes(chat.w.store, chat.w.clock)
    change = notes.save(
        owner,
        kind=NoteKind.NOTE,
        text="Prefers window seats",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_seed",
    )
    note_ref = f"note:{change.note.note_id}"
    turn = stored_app_turn(chat)
    cited = (by_phone, note_ref, by_mail, "obligation:" + str(chat.w.obligation_id))
    chat.log.record_reply(owner, turn, "Here.", cited=cited, plan={"outcome": "answered"})

    raw = client.get(f"/api/v1/chat/turns/{turn.turn_id}")
    reply = raw.json()["reply"]
    assert [c["kind"] for c in reply["citations"]] == ["message", "note", "message", "task"]
    labels = [c["label"] for c in reply["citations"]]
    assert labels[0].startswith("Demo chat, ") and labels[2].startswith("Demo chat, ")
    assert labels[1] == "Prefers window seats"
    assert reply["citations"][3]["task_id"] == str(chat.w.obligation_id)
    for blob in (raw.text, client.get("/api/v1/chat/turns").text):
        assert "000 000 777" not in blob and "someone@example.test" not in blob
    chat.state["minimal"] = True
    hidden = client.get(f"/api/v1/chat/turns/{turn.turn_id}").json()
    assert [c["label"] for c in hidden["reply"]["citations"]] == [None] * 4
    assert hidden["question"] == "what do you know" and hidden["reply"]["text"] == "Here."
    chat.state["minimal"] = False
    # Forgetting a note erases every reply that cited it (migration 030's trigger), so the turn
    # reads erased; a reply that cites only what remains keeps its citations.
    notes.forget(owner, str(change.note.note_id), turn_id="turn_forget")
    gone = client.get(f"/api/v1/chat/turns/{turn.turn_id}").json()
    assert gone["state"] == "erased" and gone["reply"] is None
    kept = stored_app_turn(chat, "and the others")
    chat.log.record_reply(
        owner, kept, "Others.", cited=(by_phone, by_mail), plan={"outcome": "answered"}
    )
    again = client.get(f"/api/v1/chat/turns/{kept.turn_id}").json()["reply"]["citations"]
    assert [c["kind"] for c in again] == ["message", "message"]


def test_e16_a_citation_whose_source_no_longer_exists_is_left_out_in_order(chat: Chat) -> None:
    owner = owner_ctx()
    first = put_source(chat, "one", resource="chat_a", author=None)
    second = put_source(chat, "two", resource="chat_b", author=None)
    turn = stored_app_turn(chat)
    cited = (first, "note:note_that_was_never_there", second)
    chat.log.record_reply(owner, turn, "Here.", cited=cited, plan={"outcome": "answered"})

    found = chat.client().get(f"/api/v1/chat/turns/{turn.turn_id}").json()["reply"]["citations"]
    assert [c["kind"] for c in found] == ["message", "message"]


def test_e16_a_label_that_holds_a_secret_shape_is_masked(chat: Chat) -> None:
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    owner = owner_ctx()
    text = f"keep sha256:{HEX} and /sites confirm ABCD-EFGH somewhere"
    change = OwnerNotes(chat.w.store, chat.w.clock).save(
        owner, kind=NoteKind.NOTE, text=text, source=NoteSource.OWNER_STATED, turn_id="turn_seed"
    )
    turn = stored_app_turn(chat)
    chat.log.record_reply(
        owner, turn, "Here.", cited=(f"note:{change.note.note_id}",), plan={"outcome": "answered"}
    )
    raw = chat.client().get(f"/api/v1/chat/turns/{turn.turn_id}")

    label = raw.json()["reply"]["citations"][0]["label"]
    assert label == "keep [hidden] and [hidden] somewhere"
    assert HEX not in raw.text and "ABCD-EFGH" not in raw.text


def test_e16_a_hash_cut_by_the_label_clip_or_split_by_a_hidden_character_is_masked(
    chat: Chat,
) -> None:
    """Masking runs before the clip and after the controls are gone: a hash that straddles the
    120-character clip, or one split by a zero-width character the cleaner removes, never shows a
    run of its digits (post-merge security review, 29 Nov 2026)."""
    from pa.appserver.chat import _owner_label  # pyright: ignore[reportPrivateUsage] - the seam under test
    from pa.memory.notes import NoteKind, NoteSource, OwnerNotes

    owner = owner_ctx()
    straddle = "x " * 50 + f"sha256:{HEX}"  # the hash starts at 107, the clip falls at 119
    change = OwnerNotes(chat.w.store, chat.w.clock).save(
        owner,
        kind=NoteKind.NOTE,
        text=straddle,
        source=NoteSource.OWNER_STATED,
        turn_id="turn_seed",
    )
    turn = stored_app_turn(chat)
    chat.log.record_reply(
        owner, turn, "Here.", cited=(f"note:{change.note.note_id}",), plan={"outcome": "answered"}
    )
    raw = chat.client().get(f"/api/v1/chat/turns/{turn.turn_id}")

    label = raw.json()["reply"]["citations"][0]["label"]
    assert "[hidden]" in label and HEX[:8] not in raw.text
    # Notes refuse a zero-width character, but a task title or a fact need not: the label rule
    # itself must hold for any stored text.
    split = _owner_label(f"code sha256:{HEX[:30]}​{HEX[30:]} end")
    assert split == "code [hidden] end"


def test_e16_at_most_twenty_citations_are_returned(chat: Chat) -> None:
    owner = owner_ctx()
    turn = chat.log.record_owner_message(
        owner,
        connection_id=str(CONTROL_CONN),
        chat_id=APP_CHAT_ID,
        provider_message_id=f"{API_APP_PREFIX}{cid()}",
        text="many",
    )
    refs = tuple(["event:evt_1", "event:evt_2", "event:evt_3"] * 10)
    chat.log.record_reply(owner, turn, "ok", cited=refs, plan={"outcome": "answered"})

    cites = chat.client().get(f"/api/v1/chat/turns/{turn.turn_id}").json()["reply"]["citations"]
    assert len(cites) == 20


def test_audit3_17_a_history_page_reads_citations_on_one_reader(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of turns with many citations opens a bounded number of reader connections, not one
    per citation (and per label)."""
    from pa.db.connection import Database

    owner = owner_ctx()
    refs = tuple(put_source(chat, f"p{i}", resource=f"chat_{i}", author=None) for i in range(4))
    for _ in range(5):
        turn = stored_app_turn(chat)
        chat.log.record_reply(owner, turn, "ok", cited=refs, plan={"outcome": "answered"})
    opened: list[int] = []
    real = Database.reader

    def counting(self: Database) -> Any:
        opened.append(1)
        return real(self)

    monkeypatch.setattr(Database, "reader", counting)

    body = chat.client().get("/api/v1/chat/turns").json()

    assert [len(t["reply"]["citations"]) for t in body["turns"]] == [4] * 5
    assert len(opened) <= 3  # the page's own reads, independent of the 20 citations


# --- E18: the boundaries -----------------------------------------------------------------------


def test_e18_the_chat_routes_are_the_only_new_surface(chat: Chat) -> None:
    from starlette.routing import Route

    table: dict[str, set[str]] = {}
    for route in chat.app.routes:
        assert isinstance(route, Route)
        table.setdefault(route.path, set()).update((route.methods or set()) - {"HEAD"})
    assert table["/api/v1/chat/messages"] == {"POST"}
    assert table["/api/v1/chat/turns"] == {"GET"}
    assert table["/api/v1/chat/turns/{turn_id}"] == {"GET"}


# --- E1 and E7 over the real supervisor --------------------------------------------------------


def supervisor_app(sup: Any, rig: Any) -> tuple[Starlette, Sessions]:
    """The app of one supervisor: its own `chat_deps`, the injected clock and a session store."""
    cdeps = sup.chat_deps()
    assert cdeps is not None
    clock = sup._clock  # pyright: ignore[reportPrivateUsage]
    sessions = Sessions(clock)
    view_deps = ViewDeps(
        store=sup.store,
        ctx=cdeps.ctx,
        clock=clock,
        settings=rig.settings,
        db_path=rig.db,
        runtime=lambda: RuntimeView(True, "running", None, ()),
        minimal=lambda: False,
        roles={},
    )
    app = create_app(
        deps=view_deps,
        logins=LoginCodes(rig.db.parent / "app" / "login.json", clock),
        sessions=sessions,
        port=PORT,
        chat=cdeps,
    )
    return app, sessions


def asgi(
    app: Starlette, sessions: Sessions, origin: SessionOrigin = SessionOrigin.LOOPBACK
) -> httpx.AsyncClient:
    token = sessions.open(origin=origin)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=BASE,
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.mark.anyio
async def test_e1_a_question_through_the_route_is_answered_in_the_app(tmp_path: Path) -> None:
    from tests.integration.test_interface_routing import routing_rig
    from tests.integration.test_run_supervisor import running

    q = routing_rig(tmp_path)
    async with running(q.supervisor()) as sup:
        app, sessions = supervisor_app(sup, q.rig)
        async with asgi(app, sessions) as client:
            posted = await client.post(
                "/api/v1/chat/messages",
                json={"client_id": cid(), "text": QUESTION, "language": "en"},
            )
            assert posted.status_code == 202 and posted.json()["state"] == "queued"
            turn_id = posted.json()["turn_id"]
            await q.rig.vt.run_for(timedelta(minutes=3))
            read = (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()
            assert read["state"] == "answered" and read["reply"]["text"].startswith(
                "It is at 14:00"
            )
            assert read["interface"] == "app"
            me = (await client.get("/api/v1/me")).json()
            assert me["features"] == ["chat"]  # a question would be accepted
        assert q.channel.adapter.log == []  # nothing reached the fake Telegram adapter


@pytest.mark.anyio
async def test_e7_a_stored_question_survives_a_restart_and_a_lan_turn_stays_read_only(
    tmp_path: Path,
) -> None:
    from tests.integration.test_interface_routing import Spy, ask_builder, routing_rig
    from tests.integration.test_run_supervisor import running

    release = anyio.Event()
    spy = Spy()
    spy.gate = release.wait  # the first supervisor never gets its answer: it stops first

    calls = {"n": 0}

    def after_restart(prompt: str, n: int) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return ("calendar_create", {"title": "Dentist", "start": "2026-10-30T15:00"})
        return "I could not add it."

    q = routing_rig(tmp_path, spy)
    q.rig.settings = q.rig.settings.model_copy(update={"run_shutdown_grace_s": 1})
    async with running(q.supervisor()) as first:
        app, sessions = supervisor_app(first, q.rig)
        async with asgi(app, sessions, SessionOrigin.LAN) as client:
            posted = await client.post(
                "/api/v1/chat/messages",
                json={
                    "client_id": cid(),
                    "text": "add a dentist visit friday 3pm",
                    "language": None,
                },
            )
            turn_id = posted.json()["turn_id"]
        await q.rig.vt.run_for(timedelta(seconds=30))
        assert spy.active == 1  # the model call is open and never finishes
    # A new supervisor over the same database answers it, inside the ten minutes.
    second_spy = Spy()
    q.rig.parts.ask = ask_builder(q.rig.vt, second_spy, after_restart)
    async with running(q.supervisor()) as second:
        app, sessions = supervisor_app(second, q.rig)
        async with asgi(app, sessions) as client:
            await q.rig.vt.run_for(timedelta(minutes=3))
            read = (await client.get(f"/api/v1/chat/turns/{turn_id}")).json()
    assert read["state"] == "answered"
    assert "not from here" in read["reply"]["text"]  # the write tool answered "unavailable here"
    with second.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
    assert q.channel.adapter.log == []


def test_a_server_built_without_chat_deps_still_registers_the_routes(chat: Chat) -> None:
    """E13 (no ask path): the three routes exist, a question answers `no_ask`, nothing is read."""
    assert chat.deps_for_view is not None
    app = create_app(
        deps=chat.deps_for_view,
        logins=LoginCodes(chat.w.store.db.path.parent / "app" / "login.json", chat.w.clock),
        sessions=chat.sessions,
        port=PORT,
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {chat.sessions.open()}"

    refused = post(client)
    assert refused.status_code == 503
    assert error_of(refused)["message"] == "John cannot answer questions in this setup."
    assert client.get("/api/v1/chat/turns").json() == {"schema": 1, "turns": [], "more": False}
    assert client.get("/api/v1/chat/turns/turn_1").status_code == 404
    assert client.get("/api/v1/me").json()["features"] == []
    assert post(client, text="").status_code == 400


# --- review fixes ------------------------------------------------------------------------------


def test_fix2_a_terminal_session_with_lan_origin_is_refused_by_both_layers(chat: Chat) -> None:
    from pa.appserver.auth import SessionInfo

    with pytest.raises(ValueError, match="terminal session is never a lan session"):
        chat.sessions.open(interface=OwnerInterface.TERMINAL, origin=SessionOrigin.LAN)
    client = chat.client(OwnerInterface.TERMINAL)
    token = client.headers["Authorization"].removeprefix("Bearer ")
    real_info = chat.sessions.info
    forged = SessionInfo(OwnerInterface.TERMINAL, SessionOrigin.LAN)  # a session that cannot exist
    chat.sessions.info = lambda t: forged if t == token else real_info(t)  # type: ignore[method-assign]
    before = chat.counts()
    response = post(client)

    assert response.status_code == 403 and chat.counts() == before and chat.wakes == []


def test_fix3_a_connection_that_vanishes_after_the_lookup_is_a_typed_503(chat: Chat) -> None:
    client = chat.client()
    before = chat.counts()
    chat.state["connection"] = InterfaceConnection(InterfaceState.OK, ConnectionId("conn_gone"))
    response = post(client)

    assert response.status_code == 503 and error_of(response)["category"] == "source_unavailable"
    assert error_of(response)["message"] == "The Telegram connection just changed. Send it again."
    assert chat.counts() == before and chat.wakes == []


def test_fix3_any_other_refusal_of_the_store_is_a_typed_busy_503(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.core.results import ErrorCategory, PaError

    def refuse(self: ConversationLog, *args: Any, **kwargs: Any) -> Any:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "synthetic refusal")

    monkeypatch.setattr(ConversationLog, "record_interface_question", refuse)
    response = post(chat.client())

    assert response.status_code == 503
    assert error_of(response)["message"] == "John could not store that. Try again."


def test_fix4_a_terminal_approve_leaves_no_record_and_its_replay_is_evaluated_again(
    chat: Chat,
) -> None:
    client = chat.client(OwnerInterface.TERMINAL)
    key = cid()
    first = post(client, EXACT_APPROVE, client_id=key).json()
    again = post(client, EXACT_APPROVE, client_id=key).json()

    assert len(chat.deps.records) == 0  # no digest of the id, hash and nonce in memory
    assert first["repeated"] is False and again["repeated"] is False
    assert first["category"] == again["category"]


def test_fix6_a_replay_of_a_stored_question_survives_a_paused_connection(chat: Chat) -> None:
    client = chat.client()
    key = cid()
    first = post(client, client_id=key).json()
    chat.state["connection"] = InterfaceConnection(InterfaceState.PAUSED)
    again = post(client, client_id=key)

    assert again.status_code == 202
    assert again.json()["turn_id"] == first["turn_id"] and again.json()["repeated"] is True
    fresh = post(client, "a new question")  # a new question still needs the connection
    assert fresh.status_code == 503 and "is not active" in error_of(fresh)["message"]


def test_fix9_a_replay_of_an_erased_question_is_400_forgotten(chat: Chat) -> None:
    from pa.db.retention import erase_event_body

    client = chat.client()
    key = cid()
    first = post(client, client_id=key).json()
    view = chat.log.turn_view(chat.deps.ctx, int(first["turn_id"].removeprefix("turn_")))
    assert view is not None and view.owner.event_id is not None
    erase_event_body(chat.w.store, chat.w.ctx, view.owner.event_id)
    again = post(client, client_id=key)

    assert again.status_code == 400
    assert error_of(again)["message"] == "That message was forgotten."


def test_fix9_the_replay_record_lives_exactly_24_hours() -> None:
    from pa.appserver.chat import ChatRecords, _Record  # pyright: ignore[reportPrivateUsage]

    start = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
    records = ChatRecords()
    records.put("app:x", _Record("digest", "question", None, "turn_1", start))

    assert records.get("app:x", start + timedelta(hours=24) - timedelta(seconds=1)) is not None
    assert records.get("app:x", start + timedelta(hours=24)) is None
    assert len(records) == 0  # and the expired entry is dropped


def test_fix9_the_queue_refuses_at_five_waiting_and_accepts_at_four(chat: Chat) -> None:
    from pa.memory.conversation import QuestionCaps, QuestionResult

    def ask(n: int) -> QuestionResult:
        caps = QuestionCaps(
            per_hour=50,
            cap_window=timedelta(hours=1),
            queue_window=timedelta(hours=1),
            queue_max=5,
            now=chat.w.clock.now(),
        )
        return chat.log.record_interface_question(
            owner_ctx(),
            connection_id=str(CONTROL_CONN),
            chat_id=CLI_CHAT_ID,
            provider_message_id=f"{API_TERMINAL_PREFIX}{cid()}",
            text=f"waiting {n}",
            caps=caps,
        ).result

    assert [ask(n) for n in range(5)] == [QuestionResult.STORED] * 5  # the fifth, with four waiting
    assert ask(5) is QuestionResult.QUEUE_FULL  # the sixth, with five waiting
    assert chat.turns() == 5
