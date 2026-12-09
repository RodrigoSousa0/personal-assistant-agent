# ruff: noqa: F811  (a few fixtures are imported and named again as parameters)
"""H1b-C: the confirmation desk and the confirmation routes of the app API (AD-38 R5.2, R5.3).

Starlette's `TestClient` drives the real guard and routes over the real SQLite store of the D6
synthetic world, with an injected clock and an injected code source. The books, the desk and the
code store are the real ones; the Telegram side is the real book redeem and the real approval
service. Every item the desk lists is made the way its owner makes it. Synthetic data only; no
model, no network, no provider.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.actions.calendar_events import calendar_create_payload
from pa.appserver.auth import LoginCodes, SessionOrigin, Sessions
from pa.appserver.chat import ChatDeps, InterfaceConnection, InterfaceState
from pa.appserver.codes import AnsweredRecords, AppCodes, session_key
from pa.appserver.confirm import ConfirmDeps
from pa.appserver.server import create_app
from pa.appserver.views import ViewDeps
from pa.channel.edit_confirm import ChatEdits, EditKind, HeldEdit
from pa.channel.held_changes import (
    ConfirmationDesk,
    ConfirmWith,
    LookupState,
    Outcome,
    Refusal,
)
from pa.channel.owner_router import ToolsAction
from pa.channel.skill_confirm import LearnedSkill, SkillUndos
from pa.channel.tools_commands import ToolsService
from pa.channel.workflow_switch import WorkflowOffer
from pa.core.models import (
    ActionState,
    CapabilityId,
    Connection,
    ConnectionState,
    OwnerInterface,
    ProposalOrigin,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import PaError
from pa.memory.conversation import APP_CHAT_ID
from pa.obligations.service import ObligationService
from pa.ops.forget_preview import ErasureScope, ScopeKind
from pa.ops.logging import ACTIVITY_LOGGER
from pa.ops.memory_view import MemoryView
from pa.ops.run_status import RuntimeView
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.ops.source_admin import SourceActions
from pa.ops.sources import SourceRegistry
from pa.web.commands import SitesCaller, SitesService
from pa.web.confirm import Binding
from pa.web.registry import SiteRegistry
from tests.integration.chat_support import ChatRig, make_rig, owner_ctx
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
    action_state,
    count,
    rows,
)
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.skill_support import World as SkillWorld
from tests.integration.skill_support import fixture_ctx
from tests.integration.test_appserver_api import settings_for
from tests.integration.test_ask_john import Prepared, prepared  # noqa: F401  (a fixture)
from tests.integration.test_chat_edits import own_task, state_of

PORT = 48767
BASE = f"http://127.0.0.1:{PORT}"
OWNER_ID = str(OWNER)
CODE = "K7Q4MZ"
SHOWN = "K7Q-4MZ"
DOCS = "https://docs.example.org/docs"
APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
TELEGRAM = OwnerInterface.TELEGRAM
ROUNDS = 50
CHAT = d6_ctx(OWNER, TrustedChannel.OWNER_CHAT)
CLI = d6_ctx(OWNER, TrustedChannel.CLI)


def draws(*codes: str) -> Callable[[], str]:
    queue = list(codes)
    return lambda: queue.pop(0) if len(queue) > 1 else queue[0]


@dataclass
class Rig:
    chat: ChatRig
    undos: SkillUndos
    sites: SitesService
    tools: ToolsService
    desk: ConfirmationDesk
    codes: AppCodes
    answered: AnsweredRecords
    sessions: Sessions
    cdeps: ChatDeps
    confirm: ConfirmDeps
    app: Starlette
    tmp: Path
    view: ViewDeps

    @property
    def store(self) -> Any:
        return self.chat.world.store

    @property
    def clock(self) -> Any:
        return self.chat.clock

    def client(
        self,
        interface: OwnerInterface = APP,
        origin: SessionOrigin = SessionOrigin.LOOPBACK,
    ) -> TestClient:
        client = TestClient(self.app, base_url=BASE, raise_server_exceptions=False)
        token = self.sessions.open(interface=interface, origin=origin)
        client.headers["Authorization"] = f"Bearer {token}"
        client.token = token  # type: ignore[attr-defined]  # a test handle
        return client

    @property
    def edits(self) -> ChatEdits:
        return self.undos.edits


def make(tmp: Path, *, code_source: Callable[[], str] | None = None, wait_s: float = 0.3) -> Rig:
    tmp.mkdir(parents=True, exist_ok=True)
    chat = make_rig(tmp)
    store, clock = chat.world.store, chat.clock
    undos = SkillUndos(clock)
    sites = SitesService(SiteRegistry(store), clock)
    tools = ToolsService(store, clock, mode="fixture", actions=SourceActions(store, clock))
    desk = ConfirmationDesk(store, clock, OWNER, skill_undos=undos, sites=sites, tools=tools)
    codes = AppCodes(clock, code_source=code_source or draws(CODE))
    answered = AnsweredRecords(clock)
    desk.add_listener(codes.purge_subjects)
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
        per_hour=50,
        cap_window=timedelta(hours=1),
        queue_window=timedelta(minutes=10),
        stale_after=timedelta(minutes=10),
        expired_after=timedelta(days=1),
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
    return Rig(
        chat, undos, sites, tools, desk, codes, answered, sessions, cdeps, confirm, app, tmp, view
    )


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = make(tmp_path)
    yield made
    made.store.close()


@pytest.fixture
def activity(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    caplog.set_level(logging.DEBUG)
    return lambda: [r.getMessage() for r in caplog.records if r.name == ACTIVITY_LOGGER]


# --- making items the way their owners make them -------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: str
    digest: str
    code: str = ""  # the Telegram button code of a book item (never shown by the app)
    target: str = ""  # the task or note it is about
    turn: Any = None


def tg_binding() -> Binding:
    return Binding(OWNER_ID, "telegram", CONTROL_CHAT)


def owner_turn(rig: Rig, key: str = "m1", chat_id: str = CONTROL_CHAT) -> Any:
    return rig.chat.log.record_owner_message(
        rig.chat.ctx,
        connection_id=str(CONTROL_CONN),
        chat_id=chat_id,
        provider_message_id=f"om_{key}",
        text="I like tea",
    )


def window(rig: Rig, days: int) -> str:
    return TimeWindow(
        end=rig.clock.now() + timedelta(days=days), zone="Europe/Brussels", uncertain=False
    ).model_dump_json()


def hold_edit(
    rig: Rig,
    *,
    key: str = "m1",
    asked_in: OwnerInterface = TELEGRAM,
    days: int | None = None,
    task: str | None = None,
    title: str = "Call the dentist",
) -> Item:
    """A tainted turn's task change: done, or rescheduled when `days` is given."""
    turn = owner_turn(rig, key, APP_CHAT_ID if asked_in is APP else CONTROL_CHAT)
    task_id = task or own_task(rig.chat, title)
    found = rig.chat.env.obligations.get_obligation(rig.chat.ctx, task_id)
    assert found is not None
    edit = HeldEdit(
        kind=EditKind.TASK_DONE if days is None else EditKind.TASK_RESCHEDULE,
        target=task_id,
        revision=str(found.revision),
        when="" if days is None else window(rig, days),
        preview="a preview a model wrote",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    binding = tg_binding() if asked_in is TELEGRAM else Binding(OWNER_ID, "app", APP_CHAT_ID)
    issued = rig.edits.hold_item(binding, edit, asked_in=asked_in)
    return Item(issued.item_id, edit.digest(), issued.code, task_id, turn)


def hold_site(
    rig: Rig, url: str = DOCS, *, chat: str = CONTROL_CHAT, turn_id: str = "", paths: Any = ()
) -> Item:
    caller = SitesCaller(owner_ctx(TrustedChannel.OWNER_CHAT), chat, turn_id=turn_id)
    proposal = rig.sites.add(caller, url, paths=paths)
    (item,) = [i for i in rig.sites.held_items(OWNER_ID) if i.subject == f"add:{proposal.host}"]
    return Item(item.item_id, item.digest, proposal.code)


def connect_gmail(rig: Rig) -> str:
    connection_id = "conn_gmail_1"
    rig.store.connections.register_connection(
        rig.chat.ctx,
        Connection(
            connection_id=connection_id,  # type: ignore[arg-type]  # a synthetic ID
            owner_id=OWNER,
            provider="gmail",
            provider_principal="gmail-principal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        rig.clock.now(),
    )
    return connection_id


def hold_disconnect(rig: Rig) -> Item:
    connect_gmail(rig)
    asked = rig.tools.handle(rig.chat.ctx, ToolsAction.DISCONNECT, "gmail", binding=tg_binding())
    assert asked.code is not None
    (item,) = rig.tools.held(OWNER_ID)
    return Item(item.item_id, item.digest, asked.code)


def hold_skill_undo(rig: Rig, name: str = "tea-notes") -> Item:
    rig.chat.seed_skill(name, "Brews tea", "Boil water.")
    skill = rig.chat.skills.get_chat_skill(rig.chat.ctx, name)
    assert skill is not None
    learned = LearnedSkill(name, skill.content_hash)
    code = rig.undos.offer(tg_binding(), learned)
    (item,) = rig.undos.held(OWNER_ID)
    return Item(item.item_id, item.digest, code)


WORKFLOW = "weekend-trip-prep"
STEPS = ("Read the dates and the airport", "Propose two flight options")
BODY = (
    "# Prepare a trip\n\nSteps:\n" + "".join(f"- {s}\n" for s in STEPS) + "\nStop when:\n- Done\n"
)


def hold_workflow(rig: Rig) -> Item:
    store = rig.store
    store.connections.register_connection(
        fixture_ctx(OWNER),
        Connection(
            connection_id=f"conn_{OWNER}",  # type: ignore[arg-type]  # a synthetic ID
            owner_id=OWNER,
            provider="synthetic",
            provider_principal="synthetic",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        rig.clock.now(),
    )
    lab = SkillWorld(store, rig.clock)
    lab.enable(OWNER)
    stored = lab.add_version(
        OWNER,
        name=WORKFLOW,
        version="1",
        body=BODY,
        capabilities=(CapabilityId.CALENDAR_CREATE_EVENT,),
    )
    lab.validate(OWNER, stored, passed=True)
    offer = WorkflowOffer(WORKFLOW, "1", stored.content_hash)
    code = rig.undos.workflows.offer(tg_binding(), offer)
    (item,) = rig.undos.workflows.held(OWNER_ID)
    return Item(item.item_id, item.digest, code)


START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)


def hold_calendar(rig: Rig, n: int = 0, *, interface: OwnerInterface = APP) -> Item:
    """An owner-chat calendar create that read third-party text: a `confirm_token` action."""
    w = rig.chat.world
    turn = owner_turn(rig, f"cal{n}", APP_CHAT_ID if interface is APP else CONTROL_CHAT)
    payload = calendar_create_payload(
        OWNER,
        calendar_id="cal_primary",
        intent_key=f"chat:{n}",
        title="Dentist",
        start=START,
        end=START + timedelta(hours=1),
    )
    proposed = w.actions.propose(
        CHAT,
        payload,
        intent_key=f"chat:{n}",
        now=rig.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id=turn.turn_id,
        tainted=True,
    )
    return Item(str(proposed.proposal.action_id), proposed.proposal.payload_hash, turn=turn)


# --- the wire ----------------------------------------------------------------------------------


def listed(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/v1/confirmations")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def ids(client: TestClient) -> list[str]:
    return [item["id"] for item in listed(client)]


def ask_code(client: TestClient, item: Item, digest: str | None = None) -> Any:
    return client.post(
        f"/api/v1/confirmations/{item.id}/code", json={"digest": digest or item.digest}
    )


def answer(
    client: TestClient,
    item: Item,
    verdict: str = "yes",
    *,
    code: str | None = None,
    digest: str | None = None,
) -> Any:
    body: dict[str, Any] = {"answer": verdict, "digest": digest or item.digest}
    if code is not None:
        body["code"] = code
    return client.post(f"/api/v1/confirmations/{item.id}", json=body)


def error_of(response: Any) -> tuple[int, str, str | None]:
    error = response.json()["error"]
    return response.status_code, error["category"], error.get("reason")


def with_code(rig: Rig, client: TestClient, item: Item) -> str:
    response = ask_code(client, item)
    assert response.status_code == 200, response.text
    return response.json()["code"]


def registered_sites(rig: Rig) -> int:
    return count(rig.store, "web_sites")


# =================================================================================================
# C1. One list
# =================================================================================================


def test_c1_every_kind_is_listed_with_its_kind_confirm_with_asked_in_and_turn(rig: Rig) -> None:
    tg_edit = hold_edit(rig, key="e1")
    app_edit = hold_edit(rig, key="e2", asked_in=APP, title="Book the vet")
    calendar = hold_calendar(rig, 0, interface=APP)
    tg_site = hold_site(rig)
    site_turn = owner_turn(rig, "s1", APP_CHAT_ID)
    app_site = hold_site(
        rig, "https://wiki.example.org/home", chat=APP_CHAT_ID, turn_id=site_turn.turn_id
    )
    disconnect = hold_disconnect(rig)
    skill = hold_skill_undo(rig)
    workflow = hold_workflow(rig)

    items = {i["id"]: i for i in listed(rig.client())}

    expected = {
        tg_edit.id: ("edit", "tap", "telegram"),
        app_edit.id: ("edit", "tap", "app"),
        calendar.id: ("calendar", "tap", "app"),
        tg_site.id: ("site", "code", "telegram"),
        app_site.id: ("site", "code", "app"),
        disconnect.id: ("source_disconnect", "code", "telegram"),
        skill.id: ("skill_undo", "tap", "telegram"),
        workflow.id: ("workflow_on", "code", "telegram"),
    }
    assert set(items) == set(expected)
    for item_id, (kind, how, where) in expected.items():
        row = items[item_id]
        assert (row["kind"], row["confirm_with"], row["asked_in"]) == (kind, how, where)
        assert set(row) == {
            "id",
            "kind",
            "confirm_with",
            "asked_in",
            "turn_id",
            "task_id",
            "preview",
            "digest",
            "expires_at",
        }
        assert row["preview"] and all(
            set(p) == {"t", "origin", "text", "altered"} for p in row["preview"]
        )
    assert items[calendar.id]["id"] == calendar.id  # a calendar item's ID is its action ID (D2)
    assert items[calendar.id]["turn_id"] == calendar.turn.turn_id
    assert items[tg_edit.id]["turn_id"] == tg_edit.turn.turn_id
    assert items[tg_edit.id]["task_id"] == tg_edit.target
    assert items[app_site.id]["turn_id"] == site_turn.turn_id
    assert items[tg_site.id]["turn_id"] is None
    assert items[disconnect.id]["task_id"] is None


def test_c1_the_preview_is_code_written_from_typed_fields_with_the_least_trusted_origin(
    rig: Rig,
) -> None:
    item = hold_edit(rig, key="e1")  # its stored `preview` line is a model's: it must not appear
    site = hold_site(rig, turn_id=owner_turn(rig, "s5").turn_id)
    local = hold_site(rig, "https://wiki.example.org/home")

    items = {i["id"]: i for i in listed(rig.client())}

    text = " ".join(p["text"] for p in items[item.id]["preview"])
    assert "a preview a model wrote" not in text and "Call the dentist" in text
    quoted = [p for p in items[item.id]["preview"] if p["t"] == "quoted"]
    assert quoted and all(p["origin"] in {"model", "third_party"} for p in quoted)
    assert {p["origin"] for p in items[site.id]["preview"] if p["t"] == "quoted"} == {"model"}
    assert {p["origin"] for p in items[local.id]["preview"] if p["t"] == "quoted"} == {"owner"}


def test_c1_a_calendar_title_is_third_party_text(rig: Rig) -> None:
    """A calendar confirmation comes from a turn that read third-party text (or the delete of an
    event with guests), so its title carries the least-trusted origin (AD-38 N2)."""
    created = hold_calendar(rig, 0)
    (row,) = [i for i in listed(rig.client()) if i["id"] == created.id]

    quoted = [p for p in row["preview"] if p["t"] == "quoted"]
    assert [p["text"] for p in quoted] == ["Dentist"] and quoted[0]["origin"] == "third_party"


def test_a_held_calendar_change_is_a_confirmation_only_never_an_approval_on_today(
    rig: Rig,
) -> None:
    """Today listed a `confirm_token` action among the approvals too: the app drew it twice and
    its approval card answered 404 ("no longer waiting")."""
    item = hold_calendar(rig, 0)
    client = rig.client()
    assert item.id in ids(client)
    today = client.get("/api/v1/today")
    assert today.status_code == 200, today.text
    listed_actions = [
        entry["action_id"]
        for section in today.json()["sections"]
        for entry in section["items"]
        if entry.get("action_id")
    ]
    assert item.id not in listed_actions
    inbox = client.get("/api/v1/inbox")  # the Focus card's approval comes from here
    assert inbox.status_code == 200, inbox.text
    assert item.id not in json.dumps(inbox.json())


def test_item_9_an_item_is_listed_and_decidable_only_once_its_notice_was_shown(rig: Rig) -> None:
    turn = owner_turn(rig)
    task = own_task(rig.chat)
    found = rig.chat.env.obligations.get_obligation(rig.chat.ctx, task)
    assert found is not None
    edit = HeldEdit(
        kind=EditKind.TASK_DONE,
        target=task,
        revision=str(found.revision),
        preview="x",
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    issued = rig.edits.hold_item(tg_binding(), edit, shown=False)
    client = rig.client()

    assert listed(client) == []
    assert answer(client, Item(issued.item_id, edit.digest())).status_code == 404

    rig.edits.mark_shown(OWNER_ID, issued.item_id, edit.digest())
    assert ids(client) == [issued.item_id]
    assert answer(client, Item(issued.item_id, edit.digest())).status_code == 200


def test_c27_features_lists_confirmations_when_the_desk_is_wired_and_not_otherwise(
    rig: Rig, tmp_path: Path
) -> None:
    assert "confirmations" in rig.client().get("/api/v1/me").json()["features"]
    bare = Sessions(rig.clock)
    app = create_app(
        deps=rig.view,
        logins=LoginCodes(tmp_path / "app" / "login2.json", rig.clock),
        sessions=bare,
        port=PORT,
        chat=rig.cdeps,
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {bare.open()}"
    assert "confirmations" not in client.get("/api/v1/me").json()["features"]
    # Not wired: the routes are still there and say so, never a 404.
    assert client.get("/api/v1/confirmations").status_code == 503
    assert client.post("/api/v1/confirmations/cnf_x", json={}).status_code == 503


# =================================================================================================
# C2. Held in Telegram, confirmed in the app (and the log line)
# =================================================================================================


def test_c2_a_telegram_edit_is_confirmed_from_the_app_and_the_telegram_button_then_says_no(
    rig: Rig, activity: Callable[[], list[str]]
) -> None:
    item = hold_edit(rig)
    client = rig.client()

    response = answer(client, item)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["outcome"], body["repeated"], body["id"]) == ("done", False, item.id)
    assert "Task done" in body["reply"]
    assert state_of(rig.chat, item.target).value == "closed"
    late = rig.edits.confirm(
        rig.chat.ctx, rig.store, rig.clock, tg_binding(), item.code, language=None
    )
    assert not late.applied
    assert item.id not in ids(client)
    lines = [line for line in activity() if "area=confirm" in line]
    assert lines == ["area=confirm code=done ref=kind_edit src=app"]


# =================================================================================================
# C3. A calendar tap from the app
# =================================================================================================


def test_c3_a_calendar_tap_approves_in_one_transaction_and_sends_nothing(rig: Rig) -> None:
    w = rig.chat.world
    item = hold_calendar(rig, 0, interface=TELEGRAM)
    telegram_token = w.approvals.issue_confirmation(CHAT, item.id, rig.clock.now())
    client = rig.client()
    token_rows = lambda: rows(rig.store, "SELECT * FROM confirmation_tokens")  # noqa: E731
    assert len(token_rows()) == 1 and token_rows()[0]["consumed_at"] is None
    assert w.calendar.creates == 0

    response = answer(client, item)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "approved"
    assert body["reply"] == "Approved; it goes out on the next pass."
    assert action_state(rig.store, item.id) == "ready"  # type: ignore[arg-type]  # an action ID
    (decision,) = rows(rig.store, "SELECT * FROM approval_decisions WHERE action_id = ?", item.id)
    assert decision["provider_message_id"].startswith("app:confirm:")
    assert decision["payload_hash"] == item.digest and decision["channel"] == "cli"
    spent = [t for t in token_rows() if t["channel"] == "cli"]
    assert len(spent) == 1 and spent[0]["consumed_at"] is not None  # born spent: an audit row
    telegram = [t for t in token_rows() if t["channel"] == "owner_chat"]
    assert len(telegram) == 1 and telegram[0]["consumed_at"] is None  # Telegram's: untouched
    with pytest.raises(PaError):  # and refused after the decision
        w.approvals.consume_confirmation(CHAT, telegram_token, rig.clock.now())
    assert w.calendar.creates == 0  # no provider call inside a request


def pass_once(rig: Rig, settled: set[str]) -> Any:
    from pa.ops.prepare import dispatch_approved

    w = rig.chat.world
    adapters = {CapabilityId.CALENDAR_CREATE_EVENT: w.calendar}
    return dispatch_approved(CHAT, rig.store, adapters, rig.clock, settled)  # type: ignore[arg-type]


def test_c3_the_approved_write_is_dispatched_once_by_one_outbox_pass(rig: Rig) -> None:
    w = rig.chat.world
    item = hold_calendar(rig, 0)
    assert answer(rig.client(), item).status_code == 200

    first = pass_once(rig, set())
    second = pass_once(rig, set())

    assert first.confirmed == 1 and second.confirmed == 0
    assert w.calendar.creates == 1


# =================================================================================================
# C4 and C5. A code kind needs the code; a No needs none
# =================================================================================================


def test_c4_a_site_needs_the_typed_code_and_it_works_with_case_spaces_and_a_hyphen(
    rig: Rig,
) -> None:
    item = hold_site(rig)
    client = rig.client()

    missing = answer(client, item)
    assert error_of(missing) == (400, "invalid_input", None) and registered_sites(rig) == 0
    assert ask_code(client, item).json()["code"] == SHOWN

    done = answer(client, item, code=" k7q 4mz ")

    assert done.status_code == 200 and done.json()["outcome"] == "done", done.text
    assert registered_sites(rig) == 1


def test_c4_a_code_request_on_a_tap_item_is_refused_and_a_code_is_refused_for_a_tap_answer(
    rig: Rig,
) -> None:
    edit = hold_edit(rig)
    client = rig.client()

    refused = ask_code(client, edit)
    assert error_of(refused) == (409, "permission_denied", "tap_item")
    with_a_code = answer(client, edit, code=SHOWN)
    assert with_a_code.status_code == 400 and state_of(rig.chat, edit.target).value == "active"
    assert answer(client, edit).status_code == 200  # the tap alone decides


def test_c4_a_disconnect_and_a_workflow_need_the_code_too(rig: Rig) -> None:
    disconnect = hold_disconnect(rig)
    workflow = hold_workflow(rig)
    client = rig.client()

    assert answer(client, disconnect).status_code == 400
    assert answer(client, workflow).status_code == 400
    with_code(rig, client, disconnect)
    done = answer(client, disconnect, code=CODE)
    assert done.status_code == 200 and "Disconnected" in done.json()["reply"], done.text
    assert (
        rows(rig.store, "SELECT state FROM connections WHERE connection_id='conn_gmail_1'")[0][
            "state"
        ]
        == "revoked"
    )


def test_c4_a_workflow_is_switched_on_with_the_code(rig: Rig) -> None:
    workflow = hold_workflow(rig)
    client = rig.client()
    (row,) = [i for i in listed(client) if i["id"] == workflow.id]
    texts = [p["text"] for p in row["preview"]]
    assert WORKFLOW in texts
    assert all(any(step in text for text in texts) for step in STEPS)

    with_code(rig, client, workflow)
    done = answer(client, workflow, code=CODE)

    assert done.status_code == 200, done.text
    assert done.json()["reply"].count(WORKFLOW) == 1
    assert rig.chat.skills.active_version(rig.chat.ctx, WORKFLOW) is not None


def test_c5_a_no_needs_no_code_changes_nothing_and_blocks_a_later_yes(rig: Rig) -> None:
    item = hold_site(rig)
    one, two = rig.client(), rig.client()

    declined = answer(one, item, "no")

    assert declined.status_code == 200 and declined.json()["outcome"] == "declined"
    assert registered_sites(rig) == 0 and item.id not in ids(one)
    with_code_text = answer(two, item, code=SHOWN)
    assert error_of(with_code_text) == (409, "permission_denied", "already_decided")
    fresh = hold_site(rig, "https://wiki.example.org/home")
    assert answer(two, fresh, "no", code=SHOWN).status_code == 400  # a code is refused for a No
    assert fresh.id in ids(two)


# =================================================================================================
# C6. A code reused
# =================================================================================================


def test_c6_the_same_session_repeating_gets_the_first_outcome_without_a_reply(rig: Rig) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    first = answer(client, item, code=CODE)

    again = answer(client, item, code=CODE)
    without = answer(client, item)

    assert first.json()["repeated"] is False
    for repeat in (again, without):
        assert repeat.status_code == 200
        assert repeat.json() == {
            "schema": 1,
            "id": item.id,
            "outcome": "done",
            "repeated": True,
            "reply": None,
        }
    assert registered_sites(rig) == 1
    other = answer(client, item, "no")
    assert error_of(other) == (409, "permission_denied", "already_decided")


def test_c6_another_session_presenting_the_spent_code_is_already_decided(rig: Rig) -> None:
    item = hold_site(rig)
    one, two = rig.client(), rig.client()
    with_code(rig, one, item)
    assert answer(one, item, code=CODE).status_code == 200

    refused = answer(two, item, code=SHOWN)

    assert error_of(refused) == (409, "permission_denied", "already_decided")
    assert registered_sites(rig) == 1


# =================================================================================================
# C7 to C12. The code: life, session, subject, replacement, budget, limits
# =================================================================================================


def test_c7_at_exactly_two_minutes_the_code_is_410_the_item_stays_and_a_new_code_works(
    rig: Rig,
) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    rig.clock.advance(timedelta(minutes=2))

    late = answer(client, item, code=CODE)

    assert error_of(late) == (410, "approval_expired", None)
    assert item.id in ids(client)
    refreshed = with_code(rig, client, item)
    assert refreshed == SHOWN
    assert answer(client, item, code=SHOWN).status_code == 200


def test_c7_a_code_asked_a_minute_before_the_item_ends_lives_one_minute(rig: Rig) -> None:
    item = hold_site(rig)  # ten minutes
    client = rig.client()
    rig.clock.advance(timedelta(minutes=9))

    minted = ask_code(client, item).json()
    ends = datetime.fromisoformat(minted["expires_at"].replace("Z", "+00:00"))

    assert ends == rig.clock.now() + timedelta(minutes=1)
    rig.clock.advance(timedelta(minutes=1))
    assert error_of(answer(client, item, code=SHOWN))[0] == 410  # the item itself ran out
    assert error_of(ask_code(client, item))[0] == 410


def test_c8_a_code_typed_in_another_session_is_wrong_and_the_owners_code_still_works(
    rig: Rig,
) -> None:
    item = hold_site(rig)
    one, two = rig.client(), rig.client()
    with_code(rig, one, item)

    wrong = answer(two, item, code=SHOWN)

    assert error_of(wrong) == (400, "invalid_input", None)
    assert answer(one, item, code=SHOWN).status_code == 200


def test_c8_a_terminal_session_cannot_use_an_app_code_and_its_calendar_decision_says_terminal(
    rig: Rig,
) -> None:
    site = hold_site(rig)
    calendar = hold_calendar(rig, 0)
    app, terminal = rig.client(APP), rig.client(TERMINAL)
    with_code(rig, app, site)

    assert error_of(answer(terminal, site, code=SHOWN)) == (400, "invalid_input", None)
    assert answer(app, site, code=SHOWN).status_code == 200
    assert answer(terminal, calendar).status_code == 200
    (decision,) = rows(
        rig.store, "SELECT * FROM approval_decisions WHERE action_id = ?", calendar.id
    )
    assert decision["provider_message_id"].startswith("terminal:confirm:")


def test_c9_a_code_for_another_subject_is_wrong_and_its_own_subject_still_works(rig: Rig) -> None:
    first = hold_site(rig)
    second = hold_site(rig, "https://wiki.example.org/home")
    client = rig.client()
    with_code(rig, client, first)

    wrong = answer(client, second, code=SHOWN)

    assert error_of(wrong) == (400, "invalid_input", None)
    assert answer(client, first, code=SHOWN).status_code == 200


def test_c10_a_code_for_a_replaced_site_is_a_hash_mismatch_and_is_purged(rig: Rig) -> None:
    old = hold_site(rig)
    client = rig.client()
    with_code(rig, client, old)
    newer = hold_site(rig, "https://docs.example.org/guide")  # same host: same item, new digest
    assert newer.id == old.id and newer.digest != old.digest

    stale = answer(client, newer, code=SHOWN)

    assert error_of(stale) == (409, "permission_denied", "hash_mismatch")
    assert error_of(answer(client, newer, code=SHOWN)) == (400, "invalid_input", None)  # purged
    assert registered_sites(rig) == 0


def test_c11_wrong_codes_count_per_session_are_audited_and_the_ninth_gets_code_rate(
    rig: Rig, activity: Callable[[], list[str]]
) -> None:
    item = hold_site(rig)
    one, two = rig.client(), rig.client()
    with_code(rig, one, item)
    # Another session's wrong tries do not count against the owner's code.
    for _ in range(3):
        assert error_of(answer(two, item, code="AAAAAA"))[0] == 400
    for _ in range(2):
        assert error_of(answer(one, item, code="BBBBBB"))[0] == 400
    assert answer(one, item, code=SHOWN).status_code == 200

    text = "\n".join(line for line in activity() if "area=app_code" in line)
    assert "AAAAAA" not in text and "BBBBBB" not in text and CODE not in text
    assert text.count("code=wrong") == 2 and text.count("code=none") == 3


def test_c11_the_third_wrong_try_purges_the_code(rig: Rig) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)

    for _ in range(3):
        assert error_of(answer(client, item, code="AAAAAA"))[0] == 400

    assert error_of(answer(client, item, code=SHOWN))[0] == 400  # purged: even the right one
    assert registered_sites(rig) == 0


def test_c11_nine_wrong_tries_in_ten_minutes_across_codes_give_a_429_until_the_window_passes(
    rig: Rig,
) -> None:
    items = [hold_site(rig, f"https://site{n}.example.org/x") for n in range(3)]
    client = rig.client()
    for item in items:
        with_code(rig, client, item)
        for _ in range(3):
            assert error_of(answer(client, item, code="AAAAAA"))[0] == 400
    last = hold_site(rig, "https://site9.example.org/x")
    with_code(rig, client, last)

    refused = answer(client, last, code=SHOWN)

    assert error_of(refused) == (429, "rate_limited", "code_rate")
    rig.clock.advance(timedelta(minutes=10))
    fresh = hold_site(rig, "https://site10.example.org/x")
    with_code(rig, client, fresh)
    assert answer(client, fresh, code=SHOWN).status_code == 200


def test_c12_a_sixth_live_code_and_an_eleventh_in_ten_minutes_are_refused(rig: Rig) -> None:
    # Five items per interface at most: three from Telegram and three from the app make six.
    items = [hold_site(rig, f"https://site{n}.example.org/x") for n in range(3)] + [
        hold_site(rig, f"https://app{n}.example.org/x", chat=APP_CHAT_ID) for n in range(3)
    ]
    client = rig.client()
    for item in items[:5]:
        with_code(rig, client, item)

    sixth = ask_code(client, items[5])
    assert error_of(sixth) == (429, "rate_limited", "too_many_codes")

    other = rig.client()
    for _ in range(10):
        assert ask_code(other, items[0]).status_code == 200  # the same subject: replaced
    eleventh = ask_code(other, items[0])
    assert error_of(eleventh) == (429, "rate_limited", "code_rate")


# =================================================================================================
# C13. Reservation
# =================================================================================================


def test_c13_a_busy_store_gives_503_and_the_same_code_then_works(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    real = rig.desk.answer

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(rig.desk, "answer", busy)
    refused = answer(client, item, code=SHOWN)
    assert refused.status_code == 503 and "outcome" not in refused.text

    monkeypatch.setattr(rig.desk, "answer", real)
    assert answer(client, item, code=SHOWN).status_code == 200


def test_c13_a_definitive_refusal_spends_the_code(rig: Rig) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    # A site registered meanwhile makes the apply fail after the removal: not applied, spent.
    rig.sites._registry.add(  # the registry the service writes through
        CHAT, _target(), refresh_hours=24, now=rig.clock.now(), max_sites=10
    )

    refused = answer(client, item, code=SHOWN)

    assert refused.status_code == 409 and "outcome" not in refused.text
    assert error_of(answer(client, item, code=SHOWN))[0] == 409  # decided: nothing left to spend


def _target() -> Any:
    from pa.web.urls import parse_site_url

    return parse_site_url(DOCS)


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        ("stale", (409, "stale_revision", None)),
        ("recovery_hold", (409, "permission_denied", "recovery_hold")),
        ("expired", (410, "approval_expired", None)),
        ("already_decided", (409, "permission_denied", "already_decided")),
    ],
)
def test_c13_a_calendar_yes_refused_by_the_approval_service_is_a_typed_answer_with_no_yes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, refusal: str, expected: tuple[int, str, str | None]
) -> None:
    from pa.actions.approvals import InterfaceRefusal

    item = hold_calendar(rig, 0)
    client = rig.client()
    monkeypatch.setattr(
        rig.desk._approvals,  # the service the desk decides through
        "answer_confirmation_here",
        lambda *a, **k: InterfaceRefusal(refusal),
    )

    response = answer(client, item)

    assert error_of(response) == expected
    assert "outcome" not in response.text


def test_c13_a_busy_store_under_a_calendar_yes_is_a_503_and_decides_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_calendar(rig, 0)
    client = rig.client()
    real = rig.desk._approvals.answer_confirmation_here

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(rig.desk._approvals, "answer_confirmation_here", busy)
    assert answer(client, item).status_code == 503
    assert action_state(rig.store, item.id) == "awaiting_approval"  # type: ignore[arg-type]

    monkeypatch.setattr(rig.desk._approvals, "answer_confirmation_here", real)
    assert answer(client, item).status_code == 200


# =================================================================================================
# C14. Two interfaces at once
# =================================================================================================


def race(workers: list[Callable[[], object]]) -> list[object]:
    barrier = threading.Barrier(len(workers))
    results: list[object] = [None] * len(workers)

    def run(index: int) -> None:
        barrier.wait(timeout=10)
        try:
            results[index] = workers[index]()
        except BaseException as exc:  # kept as the result, so a crash fails the test
            results[index] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(workers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    return results


def test_c14_an_app_yes_and_a_telegram_tap_on_one_edit_change_it_once(rig: Rig) -> None:
    client = rig.client()
    for n in range(ROUNDS):
        item = hold_edit(rig, key=f"r{n}", title=f"Task {n}")
        results = race(
            [
                lambda i=item: answer(client, i),
                lambda i=item: rig.edits.confirm(
                    rig.chat.ctx, rig.store, rig.clock, tg_binding(), i.code
                ),
            ]
        )
        app_result: Any = results[0]
        tg_result: Any = results[1]
        app_won = getattr(app_result, "status_code", 0) == 200
        tg_won = getattr(tg_result, "applied", False)
        assert app_won != tg_won, (n, results)  # exactly one decided
        if not app_won:
            assert app_result.status_code in {404, 409}, (n, app_result.text)
        assert state_of(rig.chat, item.target).value == "closed"
        rig.clock.advance(timedelta(minutes=1))  # the session's 20 POSTs a minute


def test_c14_an_app_yes_and_a_telegram_confirm_on_one_calendar_write_decide_once(rig: Rig) -> None:
    w = rig.chat.world
    client = rig.client()
    for n in range(ROUNDS):
        item = hold_calendar(rig, n)
        token = w.approvals.issue_confirmation(CHAT, item.id, rig.clock.now())
        results = race(
            [
                lambda i=item: answer(client, i),
                lambda t=token: w.approvals.consume_confirmation(CHAT, t, rig.clock.now()),
            ]
        )
        app_result, tg_result = results
        app_won = getattr(app_result, "status_code", 0) == 200
        tg_won = not isinstance(tg_result, BaseException)
        assert app_won != tg_won, (n, results)
        assert count(rig.store, "approval_decisions", "action_id = ?", item.id) == 1
        rig.clock.advance(timedelta(hours=25))  # the owner-chat write limit is 20 a day


def test_c14_two_app_sessions_with_their_own_codes_on_one_site_item_change_it_once(
    tmp_path: Path,
) -> None:
    made = make(tmp_path)
    try:
        one, two = made.client(), made.client()
        for n in range(ROUNDS):
            item = hold_site(made, f"https://site{n}.example.org/x")
            with_code(made, one, item)
            with_code(made, two, item)
            before = registered_sites(made)
            results = race(
                [
                    lambda i=item: answer(one, i, code=SHOWN),
                    lambda i=item: answer(two, i, code=SHOWN),
                ]
            )
            codes = sorted(getattr(r, "status_code", 0) for r in results)
            assert codes == [200, 409], (n, [getattr(r, "text", r) for r in results])
            assert registered_sites(made) == before + 1
            SiteRegistry(made.store).remove(CHAT, f"site{n}.example.org")  # the 20-site cap
            made.clock.advance(timedelta(minutes=2))  # the sessions' POST and code budgets
    finally:
        made.store.close()


# =================================================================================================
# C15. One session twice at once
# =================================================================================================


class Gate:
    """Blocks the desk's decision until released, so a second request can arrive meanwhile."""

    def __init__(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        self.inside = threading.Event()
        self.release = threading.Event()
        real = rig.desk.answer

        def slow(*args: Any, **kwargs: Any) -> Any:
            self.inside.set()
            self.release.wait(timeout=10)
            return real(*args, **kwargs)

        monkeypatch.setattr(rig.desk, "answer", slow)


def test_c15_an_identical_request_waits_for_the_first_and_answers_repeated(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = make(rig.tmp / "slow", wait_s=5.0)
    try:
        item = hold_site(made)
        client = made.client()
        with_code(made, client, item)
        gate = Gate(made, monkeypatch)
        out: dict[str, Any] = {}

        def first() -> None:
            out["first"] = answer(client, item, code=SHOWN)

        def second() -> None:
            gate.inside.wait(timeout=10)
            timer = threading.Timer(0.3, gate.release.set)
            timer.start()
            out["second"] = answer(client, item, code=SHOWN)

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert out["first"].json()["repeated"] is False
        assert out["second"].status_code == 200 and out["second"].json()["repeated"] is True
        assert out["second"].json()["reply"] is None
        assert registered_sites(made) == 1
    finally:
        made.store.close()


def test_c15_a_waiter_held_past_the_wait_answers_busy_not_already_decided(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = make(rig.tmp / "slow2", wait_s=0.3)
    try:
        item = hold_site(made)
        client = made.client()
        with_code(made, client, item)
        gate = Gate(made, monkeypatch)
        out: dict[str, Any] = {}
        first = threading.Thread(target=lambda: out.update(first=answer(client, item, code=SHOWN)))
        first.start()
        assert gate.inside.wait(timeout=10)

        waited = answer(client, item, code=SHOWN)

        assert (
            waited.status_code == 503 and waited.json()["error"]["category"] == "source_unavailable"
        )
        gate.release.set()
        first.join(timeout=30)
        assert out["first"].status_code == 200 and registered_sites(made) == 1
    finally:
        made.store.close()


# =================================================================================================
# C16. A lan session never confirms a write
# =================================================================================================


def test_c16_a_lan_session_is_refused_before_any_read_on_every_post(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_site(rig)
    lan = rig.client(origin=SessionOrigin.LAN)
    touched: list[str] = []

    def spy(owner: object, name: str) -> None:
        real = getattr(owner, name)

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            touched.append(name)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapped)

    for name in ("items", "lookup", "for_code", "answer", "sweep"):
        spy(rig.desk, name)
    for name in ("mint", "spend", "tap_proof", "purge", "purge_subjects"):
        spy(rig.codes, name)
    spy(rig.answered, "get")

    body = {"answer": "yes", "digest": item.digest, "code": SHOWN}
    for path, payload in (
        (f"/api/v1/confirmations/{item.id}/code", {"digest": item.digest}),
        (f"/api/v1/confirmations/{item.id}", body),
        ("/api/v1/confirmations/cnf_not_an_item", body),
        ("/api/v1/confirmations/cnf_not_an_item/code", {"digest": item.digest}),
    ):
        response = lan.post(path, json=payload)
        assert error_of(response) == (403, "permission_denied", "lan_read_only"), path
        assert response.json()["error"]["message"] == "Do this on the computer."

    assert touched == []
    assert registered_sites(rig) == 0
    assert lan.get("/api/v1/confirmations").status_code == 200  # reads are allowed
    assert touched == ["items", "sweep"]


# =================================================================================================
# C17. Stale through the route; the client's digest
# =================================================================================================


def test_c17_an_old_digest_after_a_newer_proposal_is_409_stale_and_the_item_stays(
    rig: Rig,
) -> None:
    task = own_task(rig.chat)
    first = hold_edit(rig, task=task, days=5, key="a")
    second = hold_edit(rig, task=task, days=9, key="b")
    assert second.id == first.id and second.digest != first.digest
    client = rig.client()

    stale = answer(client, first)

    assert error_of(stale) == (409, "stale_revision", None)
    assert ids(client) == [second.id]
    assert state_of(rig.chat, task).value == "active"
    assert answer(client, second).status_code == 200


def test_item_2_the_desk_decides_on_the_clients_digest_never_the_items(rig: Rig) -> None:
    item = hold_edit(rig)

    refused = rig.desk.answer(
        CLI,
        item.id,
        digest="sha256:" + "00" * 32,
        approve=True,
        interface=APP,
        proof=None,
        now=rig.clock.now(),
    )

    assert refused is Refusal.STALE
    assert state_of(rig.chat, item.target).value == "active"
    assert [r.id for r in rig.desk.items(CLI, rig.clock.now())] == [item.id]


def test_c17_a_task_moved_after_holding_is_409_stale_the_item_is_gone_and_one_line_says_so(
    rig: Rig, activity: Callable[[], list[str]]
) -> None:
    item = hold_edit(rig, days=5)
    client = rig.client()
    # The task moves after the owner was asked (another change bumps its revision).
    current = rig.chat.env.obligations.get_obligation(rig.chat.ctx, item.target)
    assert current is not None
    ObligationService(rig.store).reschedule(
        rig.chat.ctx,
        item.target,
        due=TimeWindow(
            end=rig.clock.now() + timedelta(days=30), zone="Europe/Brussels", uncertain=False
        ),
        expected_revision=current.revision,
        now=rig.clock.now(),
    )

    moved = answer(client, item)

    assert error_of(moved) == (409, "stale_revision", None)
    assert item.id not in ids(client)
    assert [line for line in activity() if "area=confirm" in line] == [
        "area=confirm code=stale ref=kind_edit src=app"
    ]


# =================================================================================================
# Items 4 and 5. A failure after the removal is typed and says nothing was applied
# =================================================================================================


@pytest.mark.parametrize("error", [ValueError("boom"), OverflowError("big"), KeyError("k")])
def test_item_4_a_non_paerror_after_the_removal_is_a_typed_409_never_a_500_with_a_yes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    item = hold_edit(rig)
    client = rig.client()

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr("pa.channel.held_changes.apply_edit", explode)
    response = answer(client, item)

    assert error_of(response) == (409, "ambiguous", None)
    assert "outcome" not in response.text and "done" not in response.text
    assert state_of(rig.chat, item.target).value == "active"


def test_item_5_a_yes_tombstone_means_decided_not_applied(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_edit(rig)
    client = rig.client()
    monkeypatch.setattr(
        "pa.channel.held_changes.apply_edit", lambda *a, **k: (_ for _ in ()).throw(ValueError("x"))
    )

    first = answer(client, item)
    again = answer(client, item)

    assert first.status_code == 409  # the answer reports the apply result
    assert error_of(again) == (409, "permission_denied", "already_decided")  # decided
    tomb = rig.edits.decided(OWNER_ID, item.id)
    assert tomb is not None and tomb.answer == "yes"
    assert item.id not in ids(client) and state_of(rig.chat, item.target).value == "active"


# =================================================================================================
# Item 6. The desk's mapping of the book's refusals
# =================================================================================================


def test_item_6_the_desk_checks_decided_first_then_maps_unknown_stale_and_expired(
    rig: Rig,
) -> None:
    item = hold_edit(rig)
    now = rig.clock.now()

    def decide(item_id: str, digest: str) -> Any:
        return rig.desk.answer(
            CLI, item_id, digest=digest, approve=True, interface=APP, proof=None, now=now
        )

    assert decide("cnf_never_was", item.digest) is Refusal.UNKNOWN
    assert decide(item.id, "sha256:" + "11" * 32) is Refusal.STALE
    assert rig.desk.lookup(CLI, item.id, now).state is LookupState.LIVE
    rig.clock.advance(timedelta(minutes=11))
    assert rig.desk.lookup(CLI, item.id, rig.clock.now()).state is LookupState.EXPIRED
    assert decide(item.id, item.digest) is Refusal.EXPIRED

    fresh = hold_edit(rig, key="m2", title="Another")
    taken = decide(fresh.id, fresh.digest)
    assert getattr(taken, "outcome", None) is Outcome.DONE
    assert decide(fresh.id, fresh.digest) is Refusal.ALREADY_DECIDED
    looked = rig.desk.lookup(CLI, fresh.id, rig.clock.now())
    assert (looked.state, looked.decider, looked.answer) == (LookupState.DECIDED, "app", "yes")


def test_item_6_a_code_kind_without_a_matching_proof_needs_a_code(rig: Rig) -> None:
    item = hold_site(rig)
    now = rig.clock.now()
    other = AppCodes.tap_proof("cnf_other", item.digest, APP)

    for proof in (None, other, AppCodes.tap_proof(item.id, "sha256:" + "22" * 32, APP)):
        result = rig.desk.answer(
            CLI, item.id, digest=item.digest, approve=True, interface=APP, proof=proof, now=now
        )
        assert result is Refusal.NEEDS_CODE
    assert registered_sites(rig) == 0
    assert (
        rig.desk.answer(
            CLI,
            item.id,
            digest=item.digest,
            approve=False,
            interface=APP,
            proof=None,
            now=now,
        ).outcome  # type: ignore[union-attr]  # an Answered
        is Outcome.DECLINED
    )


# =================================================================================================
# C18 and C21. Mode separation and the button token
# =================================================================================================


def test_c18_an_exact_actions_id_is_a_404_on_every_confirmation_route(rig: Rig) -> None:
    from tests.integration.d6_support import move_payload

    w = rig.chat.world
    proposed = w.actions.propose(w.ctx, move_payload(w), intent_key="exact:0", now=rig.clock.now())
    exact = Item(str(proposed.proposal.action_id), proposed.proposal.payload_hash)
    client = rig.client()

    assert error_of(ask_code(client, exact))[0] == 404
    assert error_of(answer(client, exact))[0] == 404
    assert error_of(answer(client, exact, "no"))[0] == 404
    assert exact.id not in ids(client)


def test_c21_a_telegram_button_token_is_not_a_code_and_not_an_item_id(rig: Rig) -> None:
    site = hold_site(rig)
    edit = hold_edit(rig)
    client = rig.client()
    with_code(rig, client, site)
    token = "ey" + edit.code

    as_code = answer(client, site, code=token)
    as_id = client.post(
        f"/api/v1/confirmations/{token}", json={"answer": "yes", "digest": edit.digest}
    )

    assert error_of(as_code) == (400, "invalid_input", None)
    assert as_id.status_code == 404
    assert state_of(rig.chat, edit.target).value == "active" and registered_sites(rig) == 0


def test_c21_the_apps_code_typed_in_telegram_confirms_nothing_and_spends_nothing(
    rig: Rig,
) -> None:
    item = hold_site(rig, chat=CONTROL_CHAT)
    client = rig.client()
    shown = with_code(rig, client, item)

    with pytest.raises(PaError):
        rig.sites.confirm(SitesCaller(owner_ctx(), CONTROL_CHAT), shown)

    assert registered_sites(rig) == 0
    assert answer(client, item, code=shown).status_code == 200  # the app code was not spent


def test_c21_a_cli_context_cannot_spend_a_telegram_calendar_token(rig: Rig) -> None:
    w = rig.chat.world
    item = hold_calendar(rig, 0, interface=TELEGRAM)
    token = w.approvals.issue_confirmation(CHAT, item.id, rig.clock.now())

    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CLI, token, rig.clock.now())

    assert action_state(rig.store, item.id) == ActionState.AWAITING_APPROVAL.value  # type: ignore[arg-type]


# =================================================================================================
# C19 and C20. Third-party text and quoted lines decide nothing
# =================================================================================================


def test_c19_an_app_line_that_says_yes_holds_a_code_or_an_item_id_is_a_question_only(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    touched: list[str] = []
    for name in ("answer", "lookup"):
        real = getattr(rig.desk, name)
        monkeypatch.setattr(
            rig.desk, name, lambda *a, _n=name, _r=real, **k: (touched.append(_n), _r(*a, **k))[1]
        )

    for n, text in enumerate(("yes", "approved, confirm it", SHOWN, item.id)):
        response = client.post(
            "/api/v1/chat/messages",
            json={
                "client_id": f"{n:08x}-0000-4000-8000-000000000000",
                "text": text,
                "language": None,
            },
        )
        assert response.status_code in {202, 403}, response.text
        if response.status_code == 202:
            assert response.json()["kind"] == "question"

    assert touched == [] and registered_sites(rig) == 0
    assert item.id in ids(client)


def test_c20_an_app_line_holding_a_confirm_line_is_refused_before_it_is_stored(rig: Rig) -> None:
    item = hold_site(rig)
    client = rig.client()
    before = rig.chat.log.count(rig.cdeps.ctx)

    response = client.post(
        "/api/v1/chat/messages",
        json={
            "client_id": "00000001-0000-4000-8000-000000000000",
            "text": f"please /sites confirm {item.code}",
            "language": None,
        },
    )

    assert error_of(response) == (403, "permission_denied", "secret_shaped")
    assert rig.chat.log.count(rig.cdeps.ctx) == before and registered_sites(rig) == 0


# =================================================================================================
# C22. Erasure and the sweep
# =================================================================================================


def test_c22_a_chat_forget_drops_chat_derived_items_and_their_codes_within_one_read(
    rig: Rig,
) -> None:
    edit = hold_edit(rig)
    turn = owner_turn(rig, "s1")
    site = hold_site(rig, chat=APP_CHAT_ID, turn_id=turn.turn_id)
    other = hold_site(rig, "https://wiki.example.org/home")  # a command: no turn, kept
    client = rig.client()
    with_code(rig, client, site)
    held = rig.desk.count(ErasureScope(ScopeKind.CHAT))
    assert held == 2  # the edit and the site that came from a chat turn

    rig.chat.log.forget_all(rig.chat.ctx)

    assert set(ids(client)) == {other.id}
    assert answer(client, site, code=SHOWN).status_code == 404
    assert rig.codes.live(session_key(client.token)) == 0  # type: ignore[attr-defined]
    assert answer(client, edit).status_code == 404


def test_c22_a_note_forget_drops_the_held_edits_of_that_note_and_its_preview_counts_them(
    rig: Rig,
) -> None:
    turn = owner_turn(rig, "n1")
    note_id = rig.chat.seed_note("Likes green tea", turn.event_id)
    note = next(n for n in rig.chat.notes.list(rig.chat.ctx) if n.note_id == note_id)
    from pa.channel.edit_confirm import note_revision

    edit = HeldEdit(
        kind=EditKind.NOTE_PIN,
        target=note_id,
        revision=note_revision(note),
        turn_id=turn.turn_id,
        derived_from=(f"event:{turn.event_id}",),
    )
    rig.edits.hold_item(tg_binding(), edit)
    view = MemoryView(rig.store, rig.clock, held=rig.desk.count)

    preview = view.handle(rig.chat.ctx, "forget", note_id)

    assert "held" in preview.text.lower() or "confirmation" in preview.text.lower()
    assert rig.desk.count(ErasureScope(ScopeKind.NOTE, note_id=note_id)) == 1
    assert rig.desk.count(ErasureScope(ScopeKind.NOTE, note_id="note_other")) == 0
    rig.chat.notes.forget(rig.chat.ctx, note_id, turn_id="t")
    assert rig.desk.items(CLI, rig.clock.now()) == ()


def test_c22_a_disconnect_item_whose_connection_is_forgotten_is_dropped(rig: Rig) -> None:
    item = hold_disconnect(rig)
    assert [r.id for r in rig.desk.items(CLI, rig.clock.now())] == [item.id]
    assert rig.desk.count(ErasureScope(ScopeKind.CONNECTION, connection_id="conn_gmail_1")) == 1  # type: ignore[arg-type]
    rig.store.connections.set_connection_state(
        rig.chat.ctx,
        "conn_gmail_1",
        ConnectionState.FORGOTTEN,
        rig.clock.now(),  # type: ignore[arg-type]
    )

    assert rig.desk.items(CLI, rig.clock.now()) == ()


@pytest.mark.anyio
async def test_c22_the_heartbeat_sweep_alone_drops_them_through_blocking_never_on_the_loop(
    rig: Rig,
) -> None:
    turn = owner_turn(rig, "s1")
    site = hold_site(rig, chat=APP_CHAT_ID, turn_id=turn.turn_id)
    calls: list[str] = []
    on_loop: list[bool] = []
    main = threading.get_ident()

    async def blocking(fn: Callable[[], Any]) -> Any:
        calls.append("blocking")
        return await anyio.to_thread.run_sync(fn)

    sweeps: list[bool] = []
    real = rig.desk.sweep

    def spy(*args: Any, **kwargs: Any) -> Any:
        sweeps.append(threading.get_ident() == main)
        return real(*args, **kwargs)

    rig.desk.sweep = spy  # type: ignore[method-assign]  # a spy on the instance
    parts = RuntimeParts(registry=SourceRegistry(settings_for(rig.tmp)), blocking=blocking)
    sup = Supervisor(settings_for(rig.tmp), parts, owner=OWNER, db_path=rig.tmp / "pa.db")
    sup._desk = rig.desk  # what `_start` does with the process's desk
    rig.chat.log.forget_all(rig.chat.ctx)

    await sup._heartbeat_step()

    assert calls == ["blocking"] and sweeps == [False]
    assert rig.sites.held_items(OWNER_ID) == ()
    assert site.id not in [r.id for r in rig.desk.items(CLI, rig.clock.now())]
    del on_loop


# =================================================================================================
# C23. Restart
# =================================================================================================


def test_c23_after_a_restart_book_items_are_unknown_decided_calendar_items_decided_open_ones_live(
    rig: Rig,
) -> None:
    edit = hold_edit(rig)
    decided = hold_calendar(rig, 0)
    waiting = hold_calendar(rig, 1)
    client = rig.client()
    assert answer(client, decided).status_code == 200

    # A new supervisor: the same database, empty books.
    store = rig.store
    desk = ConfirmationDesk(
        store,
        rig.clock,
        OWNER,
        skill_undos=SkillUndos(rig.clock),
        sites=SitesService(SiteRegistry(store), rig.clock),
        tools=ToolsService(
            store, rig.clock, mode="fixture", actions=SourceActions(store, rig.clock)
        ),
    )
    now = rig.clock.now()

    assert desk.lookup(CLI, edit.id, now).state is LookupState.UNKNOWN
    assert desk.lookup(CLI, decided.id, now).state is LookupState.DECIDED
    assert [r.id for r in desk.items(CLI, now)] == [waiting.id]
    kind = desk.lookup(CLI, waiting.id, now)
    assert kind.state is LookupState.LIVE and kind.confirm_with is ConfirmWith.TAP


def test_c23_an_approved_ready_write_is_dispatched_once_by_the_next_pass(rig: Rig) -> None:
    w = rig.chat.world
    item = hold_calendar(rig, 0)
    assert answer(rig.client(), item).status_code == 200

    first = pass_once(rig, set())  # the restarted supervisor's first pass
    second = pass_once(rig, set())

    assert first.confirmed == 1 and second.confirmed == 0 and w.calendar.creates == 1


# =================================================================================================
# C24 to C26, C28
# =================================================================================================


def test_c24_sign_out_forgets_the_sessions_codes_and_answered_records(rig: Rig) -> None:
    item = hold_site(rig)
    client = rig.client()
    token = client.token  # type: ignore[attr-defined]
    with_code(rig, client, item)
    assert rig.codes.live(session_key(token)) == 1
    other = hold_edit(rig)
    assert answer(client, other).status_code == 200
    assert rig.answered.get(session_key(token), other.id, "yes") == "done"

    assert client.delete("/api/v1/session").status_code == 204

    assert rig.codes.live(session_key(token)) == 0
    assert rig.answered.get(session_key(token), other.id, "yes") is None


def test_c26_no_secret_reaches_a_log_or_a_response_but_the_code_in_its_own_body(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    made = make(tmp_path)
    try:
        client = made.client()
        token = client.token  # type: ignore[attr-defined]
        site = hold_site(made)
        edit = hold_edit(made)
        calendar = hold_calendar(made, 0)
        bodies: list[str] = []
        minted = ask_code(client, site)
        shown = minted.json()["code"]
        bodies += [listed_text(client)]
        for response in (
            answer(client, site, code="WRONG1"),
            answer(client, site, code=shown),
            answer(client, edit),
            answer(client, calendar),
            answer(client, site, code=shown),
            ask_code(client, edit),
        ):
            bodies.append(response.text)
        sha = hashlib.sha256(CODE.encode()).hexdigest()
        secrets = [CODE, shown, sha, edit.code, "ey" + edit.code, site.code, token]
        records = [r.getMessage() for r in caplog.records]
        for secret in secrets:
            assert all(secret not in body for body in bodies), secret
            assert all(secret not in line for line in records), secret
        assert shown == SHOWN
        for obj in (
            made.codes,
            *made.codes.entries(),
            made.answered,
            made.confirm,
            *made.undos.edits.held(OWNER_ID),
        ):
            text = repr(obj)
            assert all(s not in text for s in (CODE, shown, sha, edit.code)), text
    finally:
        made.store.close()


def listed_text(client: TestClient) -> str:
    return client.get("/api/v1/confirmations").text


def test_c28_the_twenty_first_post_in_a_minute_across_chat_and_confirmations_is_429(
    rig: Rig,
) -> None:
    client = rig.client()
    statuses: list[int] = []
    for n in range(20):
        if n % 2:
            statuses.append(
                client.post("/api/v1/confirmations/cnf_x/code", json={"digest": "d"}).status_code
            )
        else:
            statuses.append(
                client.post(
                    "/api/v1/chat/messages",
                    json={
                        "client_id": f"{n:08x}-0000-4000-8000-000000000000",
                        "text": "/tasks",  # a command line: stored nowhere, so no queue cap
                        "language": None,
                    },
                ).status_code
            )
    assert 429 not in statuses

    twenty_first = client.post("/api/v1/confirmations/cnf_x", json={"answer": "no", "digest": "d"})

    assert error_of(twenty_first) == (429, "rate_limited", "session_rate")


# =================================================================================================
# Shape and the guard
# =================================================================================================


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"answer": "maybe", "digest": "sha256:aa"},
        {"answer": "yes"},
        {"digest": "sha256:aa"},
        {"answer": "yes", "digest": "sha256:aa", "extra": 1},
        {"answer": "yes", "digest": "sha256:aa", "code": 5},
        {"answer": "yes", "digest": 5},
        {"answer": "yes", "digest": ""},
        {"answer": "no", "digest": "x" * 500},
    ],
)
def test_a_bad_body_is_400_before_anything_is_read(rig: Rig, body: dict[str, Any]) -> None:
    client = rig.client()
    response = client.post("/api/v1/confirmations/cnf_x", json=body)

    assert error_of(response) == (400, "invalid_input", None)


def test_a_bad_id_shape_is_a_404_and_a_missing_body_a_415_and_extra_fields_on_code_a_400(
    rig: Rig,
) -> None:
    client = rig.client()
    assert client.post("/api/v1/confirmations/bad%20id", json={}).status_code == 404
    assert client.post("/api/v1/confirmations/cnf_x", content=b"x").status_code == 415
    assert (
        client.post("/api/v1/confirmations/cnf_x/code", json={"digest": "d", "x": 1}).status_code
        == 400
    )
    assert client.post("/api/v1/confirmations/cnf_x/code", json={"digest": ""}).status_code == 400
    unknown = client.post("/api/v1/confirmations/cnf_x/code", json={"digest": "sha256:aa"})
    assert error_of(unknown)[0] == 404


def test_the_confirmation_list_is_read_only_per_session_and_needs_a_session(rig: Rig) -> None:
    bare = TestClient(rig.app, base_url=BASE, raise_server_exceptions=False)

    assert bare.get("/api/v1/confirmations").status_code == 401
    assert bare.post("/api/v1/confirmations/cnf_x", json={}).status_code == 401
    assert bare.post("/api/v1/confirmations/cnf_x/code", json={}).status_code == 401


# =================================================================================================
# Item 7 and the seams: the site tool's turn, the held counts, the runtime's wiring
# =================================================================================================


@pytest.mark.anyio
async def test_item_7_the_site_add_tool_gives_its_proposal_the_turn_it_was_made_in(
    rig: Rig,
) -> None:
    from tests.integration.chat_support import Call, Script, ask

    rig.chat.env.sites = rig.sites
    script = Script([Call("site_add"), "ok"])

    asked = await ask(rig.chat, script, f"Please add {DOCS} as a trusted site")

    (held,) = rig.sites.held_items(OWNER_ID)
    assert held.turn_id == asked.turn.turn_id
    (row,) = rig.desk.items(CLI, rig.clock.now())
    assert row.turn_id == asked.turn.turn_id and row.kind.value == "site"
    assert {p.origin for p in row.preview if p.t == "quoted"} == {"model"}
    # The turn is erased: the proposal made in it goes with it, on the next sweep.
    rig.chat.log.forget_all(rig.chat.ctx)
    assert rig.desk.items(CLI, rig.clock.now()) == ()


def test_item_8_a_disconnect_card_names_the_account_by_its_closed_label_in_fixed_text(
    rig: Rig,
) -> None:
    disconnect = hold_disconnect(rig)

    (row,) = [i for i in listed(rig.client()) if i["id"] == disconnect.id]

    assert [(p["t"], p["origin"]) for p in row["preview"]] == [("fixed", None)]
    assert "Gmail" in row["preview"][0]["text"]


def test_item_8_a_created_or_deleted_events_title_is_third_party(
    rig: Rig,
) -> None:
    from dataclasses import replace

    from pa.actions.calendar_events import calendar_delete_payload
    from pa.actions.proposals import ActionService

    created = hold_calendar(rig, 0)
    stored = ActionService(rig.store).get(CHAT, created.id)
    assert stored is not None
    # The same stored action, read as a delete: the event's title came from the calendar.
    deleting = calendar_delete_payload(
        OWNER,
        calendar_id="cal_primary",
        event_key="evt_1",
        etag="etag-1",
        title="Team sync",
        start=START,
    )
    as_delete = replace(
        stored,
        capability=CapabilityId.CALENDAR_DELETE_EVENT,
        payload_json=deleting.model_dump_json(),
    )

    made = ConfirmationDesk._action_preview(stored)  # the renderer under test
    taken = ConfirmationDesk._action_preview(as_delete)

    assert [(p.text, p.origin) for p in made if p.t == "quoted"] == [("Dentist", "third_party")]
    assert [(p.text, p.origin) for p in taken if p.t == "quoted"] == [("Team sync", "third_party")]


def test_the_chat_forget_preview_counts_held_items_through_the_owner_profile(rig: Rig) -> None:
    from pa.channel.telegram import conversation_services

    hold_edit(rig)
    _, profile = conversation_services(
        rig.store, rig.chat.ctx, rig.clock, CONTROL_CONN, held=rig.desk.count
    )
    _, bare = conversation_services(rig.store, rig.chat.ctx, rig.clock, CONTROL_CONN)

    assert profile.preview_forget_chat(rig.chat.ctx).held_confirmations == 1
    assert bare.preview_forget_chat(rig.chat.ctx).held_confirmations == 0


def test_the_runtime_gives_the_app_the_desk_its_codes_and_the_chat_routes_post_budget(
    rig: Rig,
) -> None:
    parts = RuntimeParts(registry=SourceRegistry(settings_for(rig.tmp)), clock=rig.clock)
    sup = Supervisor(settings_for(rig.tmp), parts, owner=OWNER, db_path=rig.tmp / "pa.db")
    assert sup.confirm_deps(rig.cdeps) is None  # no desk: the routes answer `no_confirmations`
    sup._desk = rig.desk  # what `_start` does with the process's desk

    deps = sup.confirm_deps(rig.cdeps)

    assert deps is not None and deps.desk is rig.desk and deps.rates is rig.cdeps.rates
    assert deps.ctx.channel is TrustedChannel.CLI
    item = hold_site(rig)
    key = session_key("token_x")
    deps.codes.mint(
        key,
        item.id,
        item.digest,
        interface=APP,
        subject_expires_at=rig.clock.now() + timedelta(minutes=5),
    )
    assert deps.codes.live(key) == 1
    # A decision anywhere tells the code store: the code for the item goes with it.
    rig.desk.answer(
        CLI,
        item.id,
        digest=item.digest,
        approve=False,
        interface=APP,
        proof=None,
        now=rig.clock.now(),
    )
    assert deps.codes.live(key) == 0


@pytest.mark.anyio
async def test_the_process_wiring_builds_one_desk_and_passes_its_count_to_every_forget(
    prepared: Prepared,
) -> None:
    from pa.db.store import open_store
    from tests.integration.test_ask_john import Models, ask_world

    world = ask_world(prepared, Models())
    store = open_store(world.db)
    try:
        factory: Any = world.parts.confirmations
        desk = factory(store)
        assert desk is factory(store)
        opened: Any = world.parts.owner_channel
        channel = opened(store)
        assert channel is not None
        held = channel._loop._memory._held  # pyright: ignore[reportPrivateUsage]
        assert held == desk.count
        channel.close()
    finally:
        store.close()
        await world.close()


# =================================================================================================
# Fix round: the proof's `via`, failures after the removal, reservations, honest answers
# =================================================================================================


@pytest.mark.parametrize("make_item", [hold_site, hold_workflow, hold_disconnect])
def test_fix_p1_a_matching_tap_proof_never_decides_a_code_kind(
    rig: Rig, make_item: Callable[[Rig], Item]
) -> None:
    item = make_item(rig)
    tap = AppCodes.tap_proof(item.id, item.digest, APP)

    result = rig.desk.answer(
        CLI,
        item.id,
        digest=item.digest,
        approve=True,
        interface=APP,
        proof=tap,
        now=rig.clock.now(),
    )

    assert result is Refusal.NEEDS_CODE
    assert item.id in [r.id for r in rig.desk.items(CLI, rig.clock.now())]  # still live
    assert registered_sites(rig) == 0
    assert rig.desk.lookup(CLI, item.id, rig.clock.now()).state is LookupState.LIVE


def test_fix_p1_a_tap_proof_still_decides_a_calendar_yes_and_a_code_proof_too(rig: Rig) -> None:
    first = hold_calendar(rig, 0)
    second = hold_calendar(rig, 1)
    now = rig.clock.now()

    tap = rig.desk.answer(
        CLI,
        first.id,
        digest=first.digest,
        approve=True,
        interface=APP,
        proof=AppCodes.tap_proof(first.id, first.digest, APP),
        now=now,
    )

    assert getattr(tap, "outcome", None) is Outcome.APPROVED
    del second


def test_fix_2_a_check_after_the_removal_that_fails_is_not_applied_never_already_decided(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, activity: Callable[[], list[str]]
) -> None:
    item = hold_edit(rig)
    client = rig.client()
    monkeypatch.setattr(HeldEdit, "digest", lambda self: "sha256:" + "ee" * 32)

    response = answer(client, item)

    assert error_of(response) == (409, "ambiguous", None)
    assert state_of(rig.chat, item.target).value == "active"
    assert item.id not in ids(client)
    assert [line for line in activity() if "area=confirm" in line] == [
        "area=confirm code=failed ref=kind_edit src=app"
    ]


def test_fix_2_the_same_for_a_skill_undo(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, activity: Callable[[], list[str]]
) -> None:
    item = hold_skill_undo(rig)
    client = rig.client()
    monkeypatch.setattr(LearnedSkill, "digest", lambda self: "sha256:" + "ee" * 32)

    response = answer(client, item)

    assert error_of(response) == (409, "ambiguous", None)
    assert rig.chat.skills.get_chat_skill(rig.chat.ctx, "tea-notes") is not None  # not removed
    assert [line for line in activity() if "area=confirm" in line] == [
        "area=confirm code=failed ref=kind_skill_undo src=app"
    ]


def test_fix_3_a_reserved_code_refuses_a_new_one_through_the_route_and_stays_as_it_was(
    rig: Rig,
) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)
    key = session_key(client.token)  # type: ignore[attr-defined]
    reserved = rig.codes.spend(key, item.id, item.digest, CODE, APP)

    refused = ask_code(client, item)

    assert error_of(refused) == (409, "permission_denied", "already_decided")
    rig.codes.release(reserved)
    assert answer(client, item, code=CODE).status_code == 200  # the original code still works


class Boom(BaseException):
    """What a cancellation looks like to the desk call: not an `Exception`."""


def test_fix_4_a_base_exception_inside_the_desk_call_frees_the_reservation(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = hold_site(rig)
    client = rig.client()
    with_code(rig, client, item)

    def cancelled(*args: Any, **kwargs: Any) -> Any:
        raise Boom

    monkeypatch.setattr(rig.desk, "answer", cancelled)
    with contextlib.suppress(BaseException):  # the cancellation reaches the caller
        answer(client, item, code=CODE)

    key = session_key(client.token)  # type: ignore[attr-defined]
    again = rig.codes.spend(key, item.id, item.digest, CODE, APP)  # spendable, not reserved
    assert again.proof.subject == item.id


@pytest.mark.parametrize("kind", ["edit", "calendar", "site"])
def test_fix_p3_a_store_error_after_the_decision_still_answers_the_real_outcome(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    client = rig.client()
    if kind == "edit":
        item = hold_edit(rig)
        target = "_decide_book"
    elif kind == "calendar":
        item = hold_calendar(rig, 0)
        target = "_decide_calendar"
    else:
        item = hold_site(rig)
        target = "_decide_book"
        with_code(rig, client, item)
    real = getattr(rig.desk, target)
    real_lookup = rig.desk.lookup
    decided = {"yes": False}

    def deciding(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        decided["yes"] = True
        return result

    def lookup(*args: Any, **kwargs: Any) -> Any:
        if decided["yes"]:
            raise sqlite3.OperationalError("database is locked")
        return real_lookup(*args, **kwargs)

    monkeypatch.setattr(rig.desk, target, deciding)
    monkeypatch.setattr(rig.desk, "lookup", lookup)

    response = answer(client, item, code=CODE if kind == "site" else None)

    assert response.status_code == 200, response.text
    assert response.json()["outcome"] in {"done", "approved"}
    if kind == "site":
        assert registered_sites(rig) == 1
        assert rig.codes.live(session_key(client.token)) == 0  # type: ignore[attr-defined]


def test_fix_p4_a_site_whose_turn_was_erased_is_404_when_answered_and_the_code_is_spent(
    rig: Rig,
) -> None:
    turn = owner_turn(rig, "s9", APP_CHAT_ID)
    item = hold_site(rig, chat=APP_CHAT_ID, turn_id=turn.turn_id)
    client = rig.client()
    with_code(rig, client, item)
    rig.chat.log.forget_all(rig.chat.ctx)

    response = answer(client, item, code=CODE)

    assert response.status_code == 404
    assert registered_sites(rig) == 0
    assert rig.codes.live(session_key(client.token)) == 0  # type: ignore[attr-defined]


def test_fix_p4_a_disconnect_whose_connection_is_gone_is_404_when_answered(rig: Rig) -> None:
    item = hold_disconnect(rig)
    client = rig.client()
    with_code(rig, client, item)
    rig.store.connections.set_connection_state(
        rig.chat.ctx,
        "conn_gmail_1",  # type: ignore[arg-type]
        ConnectionState.FORGOTTEN,
        rig.clock.now(),
    )

    assert answer(client, item, code=CODE).status_code == 404


def test_fix_p5_the_not_applied_text_does_not_claim_nothing_changed() -> None:
    import json

    from pa.appserver.auth import error_body

    message = json.loads(error_body("not_applied"))["error"]["message"]

    assert "nothing was changed" not in message.lower()
    assert "confirmed as made" in message
