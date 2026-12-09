"""H1c: commands across the three interfaces (AD-38 R4, R7, S2, N3, N5).

Starlette's `TestClient` (and httpx over the ASGI app for the concurrent cases) drives the real
guard, the real chat route, the real `CommandRunner` and the real confirmation desk over the real
SQLite store of the D6 synthetic world, with an injected clock. Every test name starts with the
brief's item (C3 to C17; C1, C2 and the Telegram halves of C8 and C14 are in
`test_command_parity.py`). Synthetic data only; no model, no network, no provider.
"""

from __future__ import annotations

import ast
import dataclasses
import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, SessionOrigin, Sessions
from pa.appserver.chat import ChatDeps, ChatRecords, InterfaceConnection, InterfaceState
from pa.appserver.codes import AnsweredRecords, AppCodes, session_key
from pa.appserver.confirm import ConfirmDeps
from pa.appserver.server import create_app
from pa.appserver.views import ViewDeps
from pa.channel import api_commands
from pa.channel.api_commands import CommandRunner
from pa.channel.commands import ConversationCommands, OwnerCommandHandler
from pa.channel.edit_confirm import ChatEdits
from pa.channel.held_changes import ConfirmationDesk, Refusal
from pa.channel.held_commands import (
    ERASING,
    CommandHolds,
    HeldCommand,
    HeldCommandKind,
)
from pa.channel.inbound import MEMORY_POINTER, REFUSAL_TEXT
from pa.channel.owner_router import DurableSeenMessages
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tools_commands import ToolsService
from pa.core.ids import ConnectionId
from pa.core.models import (
    Connection,
    ConnectionState,
    EntityKind,
    OwnerInterface,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory.identity import IdentityService
from pa.memory.owner_profile import OwnerProfile
from pa.ops.forget_preview import ErasureScope, ScopeKind
from pa.ops.onboarding import OWNER_ENTITY_NAME
from pa.ops.run_status import RuntimeView
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.ops.source_admin import SourceActions
from pa.ops.sources import SourceRegistry
from pa.web.commands import SitesService
from pa.web.confirm import ConfirmationBook
from pa.web.registry import SiteRegistry
from tests.integration.chat_support import ChatRig, make_rig
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    count,
    move_payload,
    rows,
)
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.test_appserver_api import settings_for

PORT = 48768
BASE = f"http://127.0.0.1:{PORT}"
APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
CODE = "K7Q4MZ"
SHOWN = "K7Q-4MZ"
SITE_BOOK_CODE = "QWERTY23"  # the book code of a site proposal: must never reach the app
TOOLS_BOOK_CODE = "ASDFGH45"  # the book code of a disconnect: must never reach the app
HEX = "ab" * 32
CHAT = d6_ctx(OWNER, TrustedChannel.OWNER_CHAT)
CLI = d6_ctx(OWNER, TrustedChannel.CLI)
ROUNDS = 50
# Tables whose rows an accepted line may add or change without it being a state change.
BOOKKEEPING = frozenset({"owner_command_receipts"})


def draws(*codes: str) -> Callable[[], str]:
    queue = list(codes)
    return lambda: queue.pop(0) if len(queue) > 1 else queue[0]


class SpyRunner:
    """The route's one port, spied: every call is recorded, then passed on."""

    def __init__(self, inner: CommandRunner) -> None:
        self.inner = inner
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run(self, line: str, **kwargs: Any) -> Any:
        self.calls.append((line, kwargs))
        return self.inner.run(line, **kwargs)


@dataclass
class CRig:
    chat: ChatRig
    desk: ConfirmationDesk
    sites: SitesService
    tools: ToolsService
    undos: SkillUndos
    runner: CommandRunner
    spy: SpyRunner
    codes: AppCodes
    answered: AnsweredRecords
    sessions: Sessions
    cdeps: ChatDeps
    confirm: ConfirmDeps
    view: ViewDeps
    app: Starlette
    tmp: Path
    entity: Any
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def store(self) -> Any:
        return self.chat.world.store

    @property
    def clock(self) -> Any:
        return self.chat.clock

    @property
    def edits(self) -> ChatEdits:
        return self.undos.edits

    def client(
        self,
        interface: OwnerInterface = APP,
        origin: SessionOrigin = SessionOrigin.LOOPBACK,
        app: Starlette | None = None,
    ) -> TestClient:
        client = TestClient(app or self.app, base_url=BASE, raise_server_exceptions=False)
        token = self.sessions.open(interface=interface, origin=origin)
        client.headers["Authorization"] = f"Bearer {token}"
        client.token = token  # type: ignore[attr-defined]  # a test handle
        return client

    def async_client(self, interface: OwnerInterface = APP) -> httpx.AsyncClient:
        token = self.sessions.open(interface=interface)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=BASE,
            headers={"Authorization": f"Bearer {token}"},
        )

    def rebuild(self, **changes: Any) -> Starlette:
        """The same server over the same database with other deps (a restart, minimal replies)."""
        cdeps = dataclasses.replace(self.cdeps, **changes)
        return create_app(
            deps=self.view,
            logins=LoginCodes(self.tmp / "app" / "login2.json", self.clock),
            sessions=self.sessions,
            port=PORT,
            chat=cdeps,
            confirm=self.confirm,
        )


def build(tmp: Path, *, code_source: Callable[[], str] | None = None, wait_s: float = 0.3) -> CRig:
    tmp.mkdir(parents=True, exist_ok=True)
    chat = make_rig(tmp)
    store, clock = chat.world.store, chat.clock
    undos = SkillUndos(clock)
    sites = SitesService(SiteRegistry(store), clock, code_source=draws(SITE_BOOK_CODE))
    tools = ToolsService(
        store,
        clock,
        mode="fixture",
        actions=SourceActions(
            store, clock, book=ConfirmationBook(clock, code_source=draws(TOOLS_BOOK_CODE))
        ),
    )
    desk = ConfirmationDesk(store, clock, OWNER, skill_undos=undos, sites=sites, tools=tools)
    codes = AppCodes(clock, code_source=code_source or draws(CODE))
    answered = AnsweredRecords(clock)
    desk.add_listener(codes.purge_subjects)
    entity = (
        IdentityService(store, clock)
        .create_entity(chat.ctx, OWNER_ENTITY_NAME, kind=EntityKind.PERSON)
        .entity_id
    )
    profile = OwnerProfile(
        store, clock, chat.log, control_connection_id=CONTROL_CONN, owner_entity=entity
    )
    state: dict[str, Any] = {"connection": CONTROL_CONN}
    runner = CommandRunner(
        store,
        OWNER,
        clock,
        RuntimeMode.FIXTURE,
        desk=desk,
        conversation=ConversationCommands(chat.log, profile),
        connection=lambda: state["connection"],
        owner_entity=lambda: entity,
    )
    spy = SpyRunner(runner)
    cdeps = ChatDeps(
        log=chat.log,
        store=store,
        ctx=issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
        clock=clock,
        connection=lambda: InterfaceConnection(InterfaceState.OK, CONTROL_CONN),
        recovering=lambda: False,
        wake=lambda: None,
        note_language=lambda *_: None,
        minimal=lambda: False,
        per_hour=500,
        cap_window=timedelta(hours=1),
        queue_window=timedelta(minutes=10),
        stale_after=timedelta(minutes=10),
        expired_after=timedelta(days=1),
        commands=spy,
    )
    confirm = ConfirmDeps(
        desk=desk,
        ctx=cdeps.ctx,
        clock=clock,
        codes=codes,
        answered=answered,
        rates=cdeps.rates,
        wait_s=wait_s,
    )
    view = ViewDeps(
        store=store,
        ctx=cdeps.ctx,
        clock=clock,
        settings=settings_for(tmp),
        db_path=tmp / "pa.db",
        runtime=lambda: RuntimeView(True, "running", None, ()),
        minimal=lambda: False,
        roles={},
    )
    sessions = Sessions(clock)
    app = create_app(
        deps=view,
        logins=LoginCodes(tmp / "app" / "login.json", clock),
        sessions=sessions,
        port=PORT,
        chat=cdeps,
        confirm=confirm,
    )
    return CRig(
        chat,
        desk,
        sites,
        tools,
        undos,
        runner,
        spy,
        codes,
        answered,
        sessions,
        cdeps,
        confirm,
        view,
        app,
        tmp,
        entity,
        state,
    )


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[CRig]:
    made = build(tmp_path)
    yield made
    made.store.close()


# --- helpers ------------------------------------------------------------------------------------


def post(client: TestClient, line: str, *, client_id: str | None = None, **extra: Any) -> Any:
    body: dict[str, Any] = {"client_id": client_id or str(uuid.uuid4()), "text": line}
    body.setdefault("language", None)
    body.update(extra)
    return client.post("/api/v1/chat/messages", json=body)


def dump(rig: CRig) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every table but the replay bookkeeping: equal before and after means nothing
    was written."""
    result: dict[str, list[tuple[Any, ...]]] = {}
    with rig.store.db.reader() as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                " AND name NOT LIKE '%_fts%' ORDER BY name"
            )
        ]
        for name in names:
            if name in BOOKKEEPING:
                continue
            found = conn.execute(f"SELECT * FROM {name}").fetchall()  # noqa: S608  # table names from sqlite_master
            result[name] = sorted((tuple(r) for r in found), key=repr)
    return result


def listed(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/v1/confirmations")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def ask_code(client: TestClient, item_id: str, digest: str) -> Any:
    return client.post(f"/api/v1/confirmations/{item_id}/code", json={"digest": digest})


def answer(
    client: TestClient,
    item_id: str,
    digest: str,
    verdict: str = "yes",
    *,
    code: str | None = None,
) -> Any:
    body: dict[str, Any] = {"answer": verdict, "digest": digest}
    if code is not None:
        body["code"] = code
    return client.post(f"/api/v1/confirmations/{item_id}", json=body)


def digest_of(client: TestClient, item_id: str) -> str:
    (found,) = [i for i in listed(client) if i["id"] == item_id]
    return found["digest"]


def held(client: TestClient, line: str, **extra: Any) -> str:
    """Post `line`, expect `held`, and return the item's ID."""
    response = post(client, line, **extra)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "held" and body["repeated"] is False, body
    return body["confirmation_id"]


def yes(client: TestClient, item_id: str, rig: CRig | None = None) -> Any:
    digest = digest_of(client, item_id)
    minted = ask_code(client, item_id, digest)
    assert minted.status_code == 200, minted.text
    return answer(client, item_id, digest, code=minted.json()["code"])


def seed_skill(rig: CRig, name: str = "tea-notes", *, enabled: bool = True) -> None:
    rig.chat.seed_skill(name, "Brews tea", "Boil water.")
    if not enabled:
        rig.chat.skills.set_chat_skill_enabled(rig.chat.ctx, name, False)


def skill_on(rig: CRig, name: str = "tea-notes") -> bool:
    found = rig.chat.skills.get_chat_skill(rig.chat.ctx, name)
    assert found is not None
    return found.disabled_at is None


def owner_turn(rig: CRig, key: str = "m1", chat_id: str = CONTROL_CHAT) -> Any:
    return rig.chat.log.record_owner_message(
        rig.chat.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=chat_id,
        provider_message_id=f"om_{key}",
        text="I like tea",
    )


def seed_note(rig: CRig, text: str = "Likes green tea") -> tuple[str, str]:
    turn = owner_turn(rig, "n1")
    note_id = rig.chat.seed_note(text, turn.event_id)
    return note_id, note_id.partition("_")[2][:8]


def connect_gmail(rig: CRig) -> None:
    rig.store.connections.register_connection(
        rig.chat.ctx,
        Connection(
            connection_id=ConnectionId("conn_gmail_1"),
            owner_id=OWNER,
            provider="gmail",
            provider_principal="gmail-principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        rig.clock.now(),
    )


def handler_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    original = OwnerCommandHandler.handle

    def spy(self: OwnerCommandHandler, ctx: Any, command: Any, now: Any) -> Any:
        calls.append(str(getattr(command, "kind", command)))
        return original(self, ctx, command, now)

    monkeypatch.setattr(OwnerCommandHandler, "handle", spy)
    return calls


def hold_lines(rig: CRig) -> dict[str, str]:
    """One line per held row, over a world where each one's target exists."""
    seed_skill(rig, enabled=False)
    _, short = seed_note(rig)
    return {
        "forget_chat": "/forget chat confirm",
        "forget_note": f"/memory forget {short} confirm",
        "forget_note_messages": f"/memory forget {short} messages confirm",
        "skill_enable": "/skills enable tea-notes",
        "skills_learning_on": "/skills learning on",
        "sites_refresh": "/sites refresh",
        "include_sender": "/sources include-sender a@b.example",
    }


# =================================================================================================
# C3. Hold by name
# =================================================================================================


def test_c3_every_held_row_answers_held_changes_nothing_and_is_listed_with_a_code(
    rig: CRig,
) -> None:
    lines = hold_lines(rig)
    assert set(lines) == {k.value for k in HeldCommandKind}  # one line per held kind
    client = rig.client()
    for kind, line in lines.items():
        before = dump(rig)
        response = post(client, line)
        body = response.json()
        assert response.status_code == 200 and body["kind"] == "held", (kind, body)
        assert body["repeated"] is False and body["confirmation_id"].startswith("cnf_")
        assert dump(rig) == before, kind  # nothing changed
        # Listed one at a time: a book holds at most five per interface.
        (item,) = [i for i in listed(client) if i["id"] == body["confirmation_id"]]
        assert item["kind"] == "command" and item["confirm_with"] == "code"
        assert item["asked_in"] == "app" and item["turn_id"] is None
        parts = item["preview"]
        assert parts and parts[0]["t"] == "fixed" and parts[0]["origin"] is None
        assert all(p["t"] == "quoted" and p["origin"] == "owner" for p in parts[1:])
    assert not skill_on(rig)


@pytest.mark.parametrize(
    "line",
    [
        "/skills disable tea-notes",
        "/skills learning off",
        "/sources exclude-sender a@b.example",
        "/memory forget abcdef",
        "/memory forget abcdef messages",
        "/memory pin abcdef",
        "/tasks",
        "/status",
        "/new",
        "/forget chat",
        "/mcp off server",
        "/mcp add",
    ],
)
def test_c3_the_narrowing_twins_and_views_run_at_once_and_are_not_held(
    rig: CRig, line: str
) -> None:
    seed_skill(rig)
    client = rig.client()
    response = post(client, line)

    assert response.status_code == 200 and response.json()["kind"] == "command", response.text
    assert listed(client) == []


def test_c3_a_terminal_session_holds_the_same_rows(rig: CRig) -> None:
    lines = hold_lines(rig)
    client = rig.client(TERMINAL)
    item_id = held(client, lines["skill_enable"])
    (item,) = [i for i in listed(client) if i["id"] == item_id]
    assert item["asked_in"] == "terminal" and item["confirm_with"] == "code"


# =================================================================================================
# C4. Approve runs once, as shown
# =================================================================================================


def test_c4_a_code_runs_the_held_command_once_and_a_second_answer_is_409(rig: CRig) -> None:
    seed_skill(rig, enabled=False)
    client = rig.client()
    item_id = held(client, "/skills enable tea-notes")
    digest = digest_of(client, item_id)

    first = yes(client, item_id)

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["outcome"] == "done" and body["reply"]
    assert skill_on(rig)
    # The reply is what the same line says through the command channel (Telegram's service).
    other = build(rig.tmp / "other")
    try:
        seed_skill(other, enabled=False)
        said = other.runner._channel(APP).run("/skills enable tea-notes")
        assert said.text == body["reply"]
    finally:
        other.store.close()
    again = answer(rig.client(), item_id, digest, code=SHOWN)  # another session
    assert again.status_code == 409 and again.json()["error"]["reason"] == "already_decided"
    assert again.json()["error"]["message"]  # already decided


def test_c4_a_changed_target_is_stale_and_nothing_runs(rig: CRig) -> None:
    seed_skill(rig, enabled=False)
    client = rig.client()
    item_id = held(client, "/skills enable tea-notes")
    digest = digest_of(client, item_id)
    minted = ask_code(client, item_id, digest).json()["code"]
    rig.chat.skills.remove_chat_skill(rig.chat.ctx, "tea-notes", turn_id="t")

    response = answer(client, item_id, digest, code=minted)

    assert response.status_code in {404, 409}
    assert rig.chat.skills.get_chat_skill(rig.chat.ctx, "tea-notes") is None
    assert listed(client) == []


def test_c4_a_no_applies_nothing(rig: CRig) -> None:
    seed_skill(rig, enabled=False)
    client = rig.client()
    item_id = held(client, "/skills enable tea-notes")
    response = answer(client, item_id, digest_of(client, item_id), "no")
    assert response.status_code == 200 and response.json()["outcome"] == "declined"
    assert not skill_on(rig)


def test_c4_a_typed_refusal_after_the_take_is_not_applied(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_skill(rig, enabled=False)
    client = rig.client()
    item_id = held(client, "/skills enable tea-notes")

    def refuse(*_: Any, **__: Any) -> Any:
        raise PaError(ErrorCategory.INVALID_INPUT, "synthetic refusal")

    monkeypatch.setattr(api_commands.LocalOwnerChannel, "execute", refuse)
    response = yes(client, item_id)

    assert response.status_code == 409 and not skill_on(rig)
    assert listed(client) == []  # the item is gone: a refusal after the take is "decided"


# =================================================================================================
# C5. Proposals drop the code
# =================================================================================================


@pytest.mark.parametrize("interface", [APP, TERMINAL])
def test_c5_a_site_proposal_answers_held_with_the_item_id_and_no_book_code(
    rig: CRig, interface: OwnerInterface, caplog: pytest.LogCaptureFixture
) -> None:
    client = rig.client(interface)
    with caplog.at_level(logging.DEBUG):
        add = post(client, "/sites add https://docs.example.org/docs")

    body = add.json()
    assert add.status_code == 200 and body["kind"] == "held" and body["repeated"] is False
    (site,) = rig.sites.held_items(str(OWNER))
    assert body["confirmation_id"] == site.item_id and site.asked_in is interface
    for text in (add.text, caplog.text):
        assert SITE_BOOK_CODE not in text and "/sites confirm" not in text
        assert "QWER" not in text
    (listed_item,) = listed(client)
    assert listed_item["kind"] == "site" and listed_item["asked_in"] == interface.value


def test_c5_a_site_remove_and_a_disconnect_do_the_same(
    rig: CRig, caplog: pytest.LogCaptureFixture
) -> None:
    from pa.web.urls import parse_site_url

    caller_ctx = rig.chat.ctx
    registry = SiteRegistry(rig.store)
    registry.add(
        caller_ctx,
        parse_site_url("https://docs.example.org/docs"),
        refresh_hours=24,
        now=rig.clock.now(),
        max_sites=10,
    )
    connect_gmail(rig)
    client = rig.client()
    with caplog.at_level(logging.DEBUG):
        removed = post(client, "/sites remove docs.example.org")
        cut = post(client, "/sources disconnect gmail")

    for response in (removed, cut):
        body = response.json()
        assert response.status_code == 200 and body["kind"] == "held", response.text
        assert TOOLS_BOOK_CODE not in response.text and SITE_BOOK_CODE not in response.text
        assert "confirm" not in (body["reply"] or "").lower().replace("confirm it", "")
    assert TOOLS_BOOK_CODE not in caplog.text and SITE_BOOK_CODE not in caplog.text
    kinds = sorted(i["kind"] for i in listed(client))
    assert kinds == ["site", "source_disconnect"]
    (tool_item,) = rig.tools.held(str(OWNER))
    assert tool_item.asked_in is APP


def test_c5_the_app_code_confirms_a_proposal_that_came_from_a_command(rig: CRig) -> None:
    client = rig.client()
    item_id = held(client, "/sites add https://docs.example.org/docs")
    done = yes(client, item_id)
    assert done.status_code == 200 and done.json()["outcome"] == "done"
    assert count(rig.store, "web_sites") == 1


# =================================================================================================
# C6. A lan session
# =================================================================================================


class Touched:
    """Everything the lan check must not reach, spied at once."""

    def __init__(self, rig: CRig, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        self.rig = rig

        def counting(label: str, original: Callable[..., Any]) -> Callable[..., Any]:
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                self.calls.append(label)
                return original(*args, **kwargs)

            return wrapper

        monkeypatch.setattr(
            DurableSeenMessages, "add_if_new", counting("router", DurableSeenMessages.add_if_new)
        )
        for name in ("items", "lookup", "sweep", "answer"):
            monkeypatch.setattr(
                ConfirmationDesk, name, counting(f"desk.{name}", getattr(ConfirmationDesk, name))
            )
        monkeypatch.setattr(CommandHolds, "hold", counting("hold", CommandHolds.hold))
        monkeypatch.setattr(rig.store.db, "reader", self._boom)

    def _boom(self, *_: Any, **__: Any) -> Any:
        self.calls.append("store")
        raise AssertionError("the store was read")


LAN_READ_ONLY = [
    "/status",
    "/tasks",
    "/why obl_none",
    "/plan obl_none",
    "/help",
    "/skills",
    "/skills tea-notes",
    "/sites",
    "/tools",
    "/sources",
    "/sources senders",
    "/sources gmail",
    "/mcp",
    "/mcp server",
    "/memory",
    "/workflows",
    "/workflows all",
    "/workflows some-flow",
]
LAN_REFUSED = [
    "/done obl_x",
    "/accept obl_x",
    "/new",
    "/forget chat",
    "/forget chat confirm",
    "/skills enable tea-notes",
    "/skills disable tea-notes",
    "/skills learning on",
    "/skills learning off",
    "/sites add https://docs.example.org/docs",
    "/sites refresh",
    "/sources disconnect gmail",
    "/sources include-sender a@b.example",
    "/sources exclude-sender a@b.example",
    "/sources test gmail",
    "/memory forget abcdef",
    "/memory pin abcdef",
    "/correct a note",
    "/pause conn_x",
    "/deny act_x",
    "/mcp off server",
    "/workflows off some-flow",
    "/workflows on some-flow",
    "/workflows delete some-flow",
    "/workflows pin some-flow",
    f"/approve act_1 sha256:{HEX} nonce_value_123",
    "/sites confirm ABCD-EFGH",
]


@pytest.mark.parametrize("line", LAN_REFUSED)
def test_c6_a_lan_session_is_refused_before_the_runner_the_router_the_store_or_the_desk(
    rig: CRig, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    client = rig.client(origin=SessionOrigin.LAN)
    before = dump(rig)
    touched = Touched(rig, monkeypatch)

    response = post(client, line)

    assert response.status_code == 403 and response.json()["error"]["reason"] == "lan_read_only"
    assert touched.calls == [] and rig.spy.calls == []
    monkeypatch.undo()
    assert dump(rig) == before and rig.desk.items(CLI, rig.clock.now()) == ()


@pytest.mark.parametrize("line", LAN_READ_ONLY)
def test_c6_the_read_only_set_runs_in_a_lan_session(rig: CRig, line: str) -> None:
    client = rig.client(origin=SessionOrigin.LAN)
    response = post(client, line)
    assert response.status_code == 200 and response.json()["kind"] == "command", response.text
    assert [c[0] for c in rig.spy.calls] == [line]
    assert rig.spy.calls[0][1]["origin"] == "lan"


def test_c6_an_unlisted_kind_is_refused_even_if_the_route_were_bypassed(rig: CRig) -> None:
    outcome = rig.runner.run(
        "/done obl_x",
        interface=APP,
        origin="lan",
        message_id="app:lan:x",
        language=None,
        minimal=False,
    )
    assert outcome.executed is False and outcome.category == "permission_denied"


# =================================================================================================
# C7. A tainted turn
# =================================================================================================


def test_c7_a_third_party_message_saying_forget_chat_confirm_makes_no_item_command_or_code(
    rig: CRig,
) -> None:
    from pa.channel.held_commands import Behaviour, behaviour
    from pa.channel.owner_router import OwnerChannelConfig, OwnerRouter, SourceContent
    from pa.connectors.base import InboundMessage

    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle="owner_handle",
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )
    foreign = InboundMessage(
        connection_id=CONTROL_CONN,
        provider_message_id="x1",
        chat_id=CONTROL_CHAT,
        sender_handle="somebody_else",
        sent_at=rig.clock.now(),
        text="/forget chat confirm",
    )
    routed = OwnerRouter(config, DurableSeenMessages(rig.store, OWNER, rig.clock), rig.clock).route(
        foreign
    )

    assert isinstance(routed, SourceContent)
    assert behaviour(routed).behaviour is Behaviour.REFUSE
    assert rig.spy.calls == [] and rig.desk.commands.held(str(OWNER)) == ()
    assert rig.codes.entries() == ()


def test_c7_a_quoted_command_is_a_question_and_a_model_reply_never_reaches_the_runner(
    rig: CRig,
) -> None:
    client = rig.client()
    response = post(client, "> /done obl_x")
    assert response.status_code == 202 and response.json()["kind"] == "question"
    turn = owner_turn(rig, "t7")
    rig.chat.log.record_reply(rig.chat.ctx, turn, "/forget chat confirm", cited=(), plan=None)
    assert client.get("/api/v1/chat/turns").status_code == 200
    assert rig.spy.calls == [] and rig.desk.commands.held(str(OWNER)) == ()


def source_tree() -> Path:
    return Path(__file__).resolve().parents[2] / "src" / "pa"


def test_c7_the_runner_and_the_hold_have_one_caller_each_by_ast() -> None:
    run_callers: set[str] = set()
    hold_callers: set[str] = set()
    for path in source_tree().rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(source_tree()).as_posix()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            receiver = ast.unparse(node.func.value)
            if node.func.attr == "run" and receiver in {"runner", "d.commands"}:
                run_callers.add(relative)
            if node.func.attr == "hold" and receiver.endswith("commands"):
                hold_callers.add(relative)
    assert run_callers == {"appserver/chat.py"}
    assert hold_callers == {"channel/api_commands.py"}


# =================================================================================================
# C8. Forwarded or quoted
# =================================================================================================


@pytest.mark.parametrize("field_name", ["forwarded", "quoted_message_id"])
def test_c8_a_body_with_a_forwarded_or_quote_field_is_400_and_runs_nothing(
    rig: CRig, field_name: str
) -> None:
    client = rig.client()
    before = dump(rig)
    body = {"client_id": str(uuid.uuid4()), "text": "/forget chat confirm", "language": None}
    response = client.post("/api/v1/chat/messages", json={**body, field_name: True})
    assert response.status_code == 400
    assert response.json()["error"]["category"] == "invalid_input"
    assert rig.spy.calls == [] and dump(rig) == before


# =================================================================================================
# C9. Replay
# =================================================================================================


def test_c9_the_same_client_id_and_text_runs_once_and_answers_repeated_without_a_reply(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = handler_calls(monkeypatch)
    client = rig.client()
    key = str(uuid.uuid4())

    first = post(client, "/why obl_none", client_id=key).json()
    again = post(client, "/why obl_none", client_id=key).json()
    other = post(client, "/status", client_id=key)

    assert len(calls) == 1
    assert first["repeated"] is False and first["reply"]
    assert again["repeated"] is True and again["reply"] is None
    assert (again["executed"], again["category"]) == (first["executed"], first["category"])
    assert other.status_code == 409 and other.json()["error"]["category"] == "ambiguous"


def test_c9_after_a_restart_the_replay_is_repeated_permission_denied_and_runs_once(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = handler_calls(monkeypatch)
    key = str(uuid.uuid4())
    first = post(rig.client(), "/why obl_none", client_id=key).json()
    assert first["repeated"] is False

    restarted = rig.rebuild(records=ChatRecords(), flights={})
    again = post(rig.client(app=restarted), "/why obl_none", client_id=key).json()

    assert len(calls) == 1
    assert again["repeated"] is True and again["category"] == "permission_denied"
    assert again["executed"] is False and again["reply"] is None


@pytest.mark.anyio
async def test_c9_two_simultaneous_posts_run_once_over_fifty_rounds(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = handler_calls(monkeypatch)
    for round_ in range(ROUNDS):
        async with rig.async_client() as client:  # a session per round: 20 posts a minute each
            key = str(uuid.uuid4())
            body = {"client_id": key, "text": "/why obl_none", "language": None}
            answers: list[httpx.Response] = []

            async def send(
                body: dict[str, Any] = body, answers: list[httpx.Response] = answers
            ) -> None:
                answers.append(await client.post("/api/v1/chat/messages", json=body))

            async with anyio.create_task_group() as group:
                group.start_soon(send)
                group.start_soon(send)
            assert sorted(r.json()["repeated"] for r in answers) == [False, True], round_
            assert len(calls) == round_ + 1


def test_c9_a_replay_after_the_telegram_connection_changed_still_runs_once(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The router's replay key held the control connection: unpairing after a restart made the
    same client_id look new and ran the command twice."""
    calls = handler_calls(monkeypatch)
    key = str(uuid.uuid4())
    first = post(rig.client(), "/why obl_none", client_id=key).json()
    assert first["repeated"] is False

    rig.state["connection"] = None  # Telegram unpaired
    restarted = rig.rebuild(records=ChatRecords(), flights={})
    again = post(rig.client(app=restarted), "/why obl_none", client_id=key).json()

    assert len(calls) == 1
    assert again["repeated"] is True and again["reply"] is None


class Blocking:
    """A runner that holds the first call until released, so a duplicate arrives in flight."""

    def __init__(self, inner: SpyRunner) -> None:
        self.inner = inner
        self.entered = threading.Event()
        self.release = threading.Event()

    def run(self, line: str, **kwargs: Any) -> Any:
        self.entered.set()
        assert self.release.wait(10)
        return self.inner.run(line, **kwargs)


@pytest.mark.anyio
async def test_c9_an_in_flight_duplicate_with_other_text_is_409_and_a_slow_one_is_503_not_repeated(
    rig: CRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.appserver import chat as chat_module

    monkeypatch.setattr(chat_module, "WAIT_SECONDS", 0.3)
    blocking = Blocking(rig.spy)
    app = rig.rebuild(commands=blocking)
    key = str(uuid.uuid4())
    token = rig.sessions.open(interface=APP)
    results: dict[str, httpx.Response] = {}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=BASE,
        headers={"Authorization": f"Bearer {token}"},
    ) as client:

        async def send(name: str, text: str) -> None:
            body = {"client_id": key, "text": text, "language": None}
            results[name] = await client.post("/api/v1/chat/messages", json=body)

        async with anyio.create_task_group() as group:
            group.start_soon(send, "first", "/why obl_none")
            for _ in range(200):  # bounded wait for the first call to be in the runner
                if blocking.entered.is_set():
                    break
                await anyio.sleep(0.01)
            assert blocking.entered.is_set()
            await send("other_text", "/status")
            await send("slow", "/why obl_none")
            blocking.release.set()

    assert results["other_text"].status_code == 409
    assert results["other_text"].json()["error"]["category"] == "ambiguous"
    assert results["slow"].status_code == 503 and "repeated" not in results["slow"].text
    assert results["first"].json()["repeated"] is False


class Raising(Blocking):
    """Holds the first call, then raises: nothing settles for a duplicate to repeat."""

    def run(self, line: str, **kwargs: Any) -> Any:
        self.entered.set()
        assert self.release.wait(10)
        raise RuntimeError("synthetic runner failure")


@pytest.mark.anyio
async def test_c9_a_waiter_of_a_first_that_raised_is_503_busy_not_a_settled_replay(
    rig: CRig,
) -> None:
    blocking = Raising(rig.spy)
    app = rig.rebuild(commands=blocking)
    key = str(uuid.uuid4())
    token = rig.sessions.open(interface=APP)
    results: dict[str, httpx.Response] = {}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=BASE,
        headers={"Authorization": f"Bearer {token}"},
    ) as client:

        async def send(name: str) -> None:
            body = {"client_id": key, "text": "/why obl_none", "language": None}
            results[name] = await client.post("/api/v1/chat/messages", json=body)

        async with anyio.create_task_group() as group:
            group.start_soon(send, "first")
            for _ in range(200):
                if blocking.entered.is_set():
                    break
                await anyio.sleep(0.01)
            assert blocking.entered.is_set()
            group.start_soon(send, "waiter")
            await anyio.sleep(0.1)
            blocking.release.set()

    assert results["first"].status_code == 500
    assert results["waiter"].status_code == 503
    assert results["waiter"].json()["error"]["category"] == "source_unavailable"
    assert "repeated" not in results["waiter"].text


def test_c9_a_held_replay_returns_the_first_item_id_and_makes_no_second_item(rig: CRig) -> None:
    client = rig.client()
    key = str(uuid.uuid4())
    first = post(client, "/skills learning on", client_id=key).json()
    again = post(client, "/skills learning on", client_id=key).json()

    assert first["kind"] == "held" and again["kind"] == "held"
    assert again["confirmation_id"] == first["confirmation_id"] and again["repeated"] is True
    assert len(rig.desk.commands.held(str(OWNER))) == 1


# =================================================================================================
# C10. Terminal /approve
# =================================================================================================


def exact(rig: CRig, n: int = 0) -> tuple[str, str, str]:
    w = rig.chat.world
    proposed = w.actions.propose(
        w.ctx, move_payload(w), intent_key=f"exact:{n}", now=rig.clock.now()
    )
    assert proposed.nonce
    return str(proposed.proposal.action_id), proposed.proposal.payload_hash, proposed.nonce


def decisions(rig: CRig) -> list[sqlite3.Row]:
    return rows(rig.store, "SELECT * FROM approval_decisions")


def test_c10_a_terminal_approve_decides_once_and_a_replay_or_another_id_decides_nothing_more(
    rig: CRig, caplog: pytest.LogCaptureFixture
) -> None:
    action, digest, nonce = exact(rig)
    line = f"/approve {action} {digest} {nonce}"
    client = rig.client(TERMINAL)
    key = str(uuid.uuid4())
    with caplog.at_level(logging.DEBUG):
        first = post(client, line, client_id=key)
        replay = post(client, line, client_id=key)
        other = post(client, line)

    assert first.json()["executed"] is True and first.json()["repeated"] is False
    assert replay.json()["repeated"] is True and replay.json()["reply"] is None
    assert other.json()["executed"] is False and other.json()["category"] is not None
    assert len(decisions(rig)) == 1
    assert len(rig.cdeps.records) == 0  # no digest of the line in memory
    for text in (first.text, replay.text, other.text, caplog.text):
        assert nonce not in text


def test_c10_two_terminal_approves_at_once_leave_one_decision(rig: CRig) -> None:
    action, digest, nonce = exact(rig)
    line = f"/approve {action} {digest} {nonce}"
    clients = [rig.client(TERMINAL), rig.client(TERMINAL)]
    barrier = threading.Barrier(2)
    answers: list[Any] = []

    def go(client: TestClient) -> None:
        barrier.wait()
        answers.append(post(client, line).json())

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(decisions(rig)) == 1
    assert sorted(a["executed"] for a in answers) == [False, True]


def test_c10_an_app_session_is_still_refused_and_records_nothing(rig: CRig) -> None:
    action, digest, nonce = exact(rig)
    response = post(rig.client(APP), f"/approve {action} {digest} {nonce}")
    assert response.json()["category"] == "permission_denied"
    assert response.json()["executed"] is False and decisions(rig) == []
    assert len(rig.cdeps.records) == 0 and rig.spy.calls == []


# =================================================================================================
# C11. Another owner
# =================================================================================================


def test_c11_another_owners_desk_and_runner_cannot_list_look_up_hold_or_decide(
    rig: CRig,
) -> None:
    client = rig.client()
    item_id = held(client, "/skills learning on")
    digest = digest_of(client, item_id)
    other = issue_trusted_context(OTHER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    now = rig.clock.now()

    assert rig.desk.commands.held(str(OTHER)) == ()
    assert rig.desk.lookup(other, item_id, now).state.value == "unknown"
    refused = rig.desk.answer(
        other, item_id, digest=digest, approve=False, interface=APP, proof=None, now=now
    )
    assert refused is Refusal.UNKNOWN
    with pytest.raises(PaError):
        rig.desk.commands.take(str(OTHER), item_id, digest, decider="app")
    assert len(rig.desk.commands.held(str(OWNER))) == 1  # still there, untouched


# =================================================================================================
# C12. A code from another session
# =================================================================================================


def test_c12_a_code_fails_in_another_session_a_terminal_one_another_digest_and_once_spent(
    rig: CRig,
) -> None:
    seed_skill(rig, enabled=False)
    a, b, terminal = rig.client(), rig.client(), rig.client(TERMINAL)
    item_id = held(a, "/skills enable tea-notes")
    digest = digest_of(a, item_id)
    code = ask_code(a, item_id, digest).json()["code"]

    in_b = answer(b, item_id, digest, code=code)
    in_terminal = answer(terminal, item_id, digest, code=code)
    other_digest = answer(a, item_id, "sha256:" + "0" * 64, code=code)

    assert in_b.status_code == 400 and in_b.json()["error"]["message"].startswith("That code")
    assert in_terminal.status_code == 400
    assert other_digest.status_code == 409  # stale: the card is another change
    assert not skill_on(rig)
    spent = answer(a, item_id, digest, code=code)
    assert spent.status_code == 200 and spent.json()["outcome"] == "done"
    assert answer(rig.client(), item_id, digest, code=code).status_code == 409
    assert skill_on(rig)


def test_c12_nine_wrong_codes_give_429_code_rate(rig: CRig) -> None:
    seed_skill(rig, enabled=False)
    client = rig.client()
    item_id = held(client, "/skills enable tea-notes")
    digest = digest_of(client, item_id)
    answers = []
    for _ in range(10):
        ask_code(client, item_id, digest)
        answers.append(answer(client, item_id, digest, code="AAAAAA").status_code)
    assert 429 in answers and not skill_on(rig)


# =================================================================================================
# C13. Erasure
# =================================================================================================


def test_c13_a_forget_chat_approved_in_the_app_sweeps_at_once_and_drops_the_chat_items(
    rig: CRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from pa.web.commands import SitesCaller

    turn = owner_turn(rig, "c13")
    caller = SitesCaller(rig.chat.ctx, "john-app", turn_id=turn.turn_id)
    proposal = rig.sites.add(caller, "https://docs.example.org/docs")
    (site,) = rig.sites.held_items(str(OWNER))
    client = rig.client()
    site_code = ask_code(client, site.item_id, site.digest)
    assert site_code.status_code == 200
    item_id = held(client, "/forget chat confirm")
    sweeps: list[str | None] = []
    original = ConfirmationDesk.sweep

    def spy(self: ConfirmationDesk, ctx: Any, now: Any, *, keep: str | None = None) -> Any:
        sweeps.append(keep)
        return original(self, ctx, now, keep=keep)

    monkeypatch.setattr(ConfirmationDesk, "sweep", spy)
    with caplog.at_level(logging.DEBUG):
        done = yes(client, item_id)

    assert done.status_code == 200, done.text
    assert (
        sweeps[-2:] == [item_id, None] and len(sweeps) == 3
    )  # the decision's own sweep, then the runner's, no heartbeat
    assert listed(client) == []  # the held site that came from the chat is gone
    assert rig.codes.live(session_key(client.token)) == 0  # type: ignore[attr-defined]
    assert proposal.host not in caplog.text and "forget" not in caplog.text.lower().replace(
        "forget_chat", ""
    ).replace("kind_command", "")


def test_c13_a_held_note_forget_whose_note_is_erased_elsewhere_is_dropped(rig: CRig) -> None:
    note_id, short = seed_note(rig)
    client = rig.client()
    item_id = held(client, f"/memory forget {short} confirm")
    digest = digest_of(client, item_id)
    assert rig.desk.count(ErasureScope(ScopeKind.NOTE, note_id=note_id)) == 1
    assert rig.desk.count(ErasureScope(ScopeKind.NOTE, note_id="note_other")) == 0
    assert rig.desk.count(ErasureScope(ScopeKind.CHAT)) == 0  # a command holds no chat text

    rig.chat.notes.forget(rig.chat.ctx, note_id, turn_id="t")

    assert listed(client) == []
    assert answer(client, item_id, digest, code=SHOWN).status_code == 404


def test_c13_a_forget_confirm_applies_through_the_runner_and_erases_the_note(
    rig: CRig,
) -> None:
    note_id, short = seed_note(rig)
    client = rig.client()
    item_id = held(client, f"/memory forget {short} confirm")
    assert yes(client, item_id).status_code == 200
    assert all(n.note_id != note_id for n in rig.chat.notes.list(rig.chat.ctx))


def test_audit5_the_apps_forget_sends_confirm_so_it_holds_a_card_and_erases_nothing_until_yes(
    rig: CRig,
) -> None:
    """The app's Forget used to send the bare line, a read-only preview: nothing was ever held."""
    note_id, short = seed_note(rig)
    client = rig.client()

    def present() -> bool:
        return any(n.note_id == note_id for n in rig.chat.notes.list(rig.chat.ctx))

    preview = post(client, f"/memory forget {short}").json()
    assert preview["kind"] == "command" and listed(client) == [] and present()

    item_id = held(client, f"/memory forget {short} confirm")
    assert [item["id"] for item in listed(client)] == [item_id] and present()

    assert yes(client, item_id).status_code == 200
    assert not present()


def test_c13_the_erasing_kinds_are_exactly_the_three_forgets() -> None:
    assert {
        HeldCommandKind.FORGET_CHAT,
        HeldCommandKind.FORGET_NOTE,
        HeldCommandKind.FORGET_NOTE_MESSAGES,
    } == ERASING
    assert (
        HeldCommand(HeldCommandKind.FORGET_CHAT).digest()
        == HeldCommand(HeldCommandKind.FORGET_CHAT).digest()
    )


# =================================================================================================
# C14. Fixed text, minimal replies
# =================================================================================================


def test_c14_a_refusal_is_telegrams_sentence_never_the_exception_text(rig: CRig) -> None:
    response = post(rig.client(), "/deny act_missing")
    body = response.json()
    assert body["executed"] is False and body["category"] is not None
    category = ErrorCategory(body["category"])
    assert body["reply"] == REFUSAL_TEXT.get(category, body["reply"])
    assert "act_missing" not in body["reply"]


def test_c14_memory_under_minimal_replies_is_the_pointer_and_other_replies_are_whole(
    rig: CRig,
) -> None:
    minimal = rig.rebuild(minimal=lambda: True)
    client = rig.client(app=minimal)
    pointer = post(client, "/memory").json()
    status = post(client, "/status").json()
    whole = post(rig.client(), "/status").json()
    assert pointer["reply"] == MEMORY_POINTER and pointer["executed"] is True
    assert status["reply"] == whole["reply"]


# =================================================================================================
# C15. No Telegram send, audit prefix
# =================================================================================================


@pytest.mark.parametrize(("interface", "prefix"), [(APP, "app:"), (TERMINAL, "terminal:")])
def test_c15_a_deny_carries_the_interface_prefix_and_an_api_command_sends_nothing(
    rig: CRig, interface: OwnerInterface, prefix: str
) -> None:
    action, _, _ = exact(rig)
    outbound = (count(rig.store, "actions"), count(rig.store, "sent_messages"))
    client = rig.client(interface)

    response = post(client, f"/deny {action}")

    assert response.json()["executed"] is True, response.text
    (decision,) = decisions(rig)
    assert decision["provider_message_id"].startswith(prefix)
    assert (count(rig.store, "actions"), count(rig.store, "sent_messages")) == outbound
    held(client, "/skills learning on")
    assert (count(rig.store, "actions"), count(rig.store, "sent_messages")) == outbound


# =================================================================================================
# C16. Supervisor wiring
# =================================================================================================


def test_c16_the_supervisor_runs_commands_through_one_runner_with_no_telegram(
    rig: CRig,
) -> None:
    parts = RuntimeParts(registry=SourceRegistry(settings_for(rig.tmp)), clock=rig.clock)
    sup = Supervisor(settings_for(rig.tmp), parts, owner=OWNER, db_path=rig.tmp / "pa.db")
    assert sup.command_runner() is None and sup.chat_deps() is None  # not started: no desk
    sup._desk = rig.desk  # pyright: ignore[reportPrivateUsage]  # what `_start` does
    sup._store = rig.store  # pyright: ignore[reportPrivateUsage]

    cdeps = sup.chat_deps()
    runner = sup.command_runner()

    assert cdeps is not None and runner is not None and cdeps.commands is runner
    assert sup.command_runner() is runner  # one runner, not a second command service
    assert cdeps.ask_wired is False  # no Telegram pairing, no model
    tasks = runner.run(
        "/tasks",
        interface=APP,
        origin="loopback",
        message_id="app:t1",
        language=None,
        minimal=False,
    )
    assert tasks.executed is True and tasks.category is None
    correct = runner.run(
        "/correct my dentist moved",
        interface=APP,
        origin="loopback",
        message_id="app:t2",
        language=None,
        minimal=False,
    )
    assert correct.executed is False and correct.category == "source_unavailable"
    # A question still answers `no_ask`: commands do not need a model, questions do.
    sessions = Sessions(rig.clock)
    app = create_app(
        deps=rig.view,
        logins=LoginCodes(rig.tmp / "app" / "login3.json", rig.clock),
        sessions=sessions,
        port=PORT,
        chat=cdeps,
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {sessions.open()}"
    assert post(client, "How are you?").status_code == 503
    assert post(client, "/tasks").json()["executed"] is True
    features = client.get("/api/v1/me").json()["features"]
    assert "commands" in features and "chat" not in features
    bare = create_app(
        deps=rig.view,
        logins=LoginCodes(rig.tmp / "app" / "login4.json", rig.clock),
        sessions=sessions,
        port=PORT,
        chat=dataclasses.replace(cdeps, commands=None),
    )
    other = TestClient(bare, base_url=BASE, raise_server_exceptions=False)
    other.headers["Authorization"] = f"Bearer {sessions.open()}"
    assert "commands" not in other.get("/api/v1/me").json()["features"]


# =================================================================================================
# C17. Boundaries
# =================================================================================================


def test_c17_nothing_model_facing_changed_and_the_app_package_imports_no_new_module() -> None:
    package = source_tree() / "appserver"
    chat = ast.parse((package / "chat.py").read_text(encoding="utf-8"))
    imported = {
        node.module for node in ast.walk(chat) if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "pa.channel.api_commands" not in imported and "pa.web.commands" not in imported
    assert not any(m.startswith("pa.actions") for m in imported)


def test_c17_the_held_kinds_and_the_card_labels_name_the_same_commands() -> None:
    from pa.channel.card_parts import COMMAND_KINDS, command_parts

    assert {k.value for k in HeldCommandKind} == COMMAND_KINDS
    for kind in HeldCommandKind:
        parts = command_parts(kind.value, "arg")
        assert parts and parts[0].t == "fixed"
        assert command_parts(kind.value, "arg", language="pt")[0].text != parts[0].text
    with pytest.raises(PaError):
        command_parts("nope", "")


def test_the_app_bare_pause_and_resume_list_the_connections_they_can_act_on(rig: CRig) -> None:
    # More → Sources sends the bare `/pause` and offers the `/pause <id> · <name>` lines it gets
    # back as buttons; a refusal there left the app saying no source was running.
    connect_gmail(rig)
    client = rig.client()

    pause = post(client, "/pause").json()
    resume = post(client, "/resume").json()

    assert pause["kind"] == "command" and pause["category"] is None, pause
    assert "/pause conn_gmail_1 · Gmail" in pause["reply"].splitlines()
    assert resume["category"] is None and "No connection is paused" in resume["reply"]
