"""The app server end to end on a synthetic store (AD-36; slice APP-1).

Starlette's `TestClient` drives the real app (guard, routes, static files) over the real SQLite
store of the D6 synthetic world, with an injected clock and a real `login.json`. Every negative
case has its positive twin in the same test, so a global 421 or 401 cannot make it pass. The
real-uvicorn cases (headers on the wire, signals, a taken port, stop, logs) and the supervisor
and `john app` cases are in the second half of this file. Nothing here touches the network beyond
loopback, calls a model, or reads personal data.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes, Sessions
from pa.appserver.server import STATIC_DIR, create_app
from pa.appserver.views import ViewDeps
from pa.channel.previews import render_approval_request
from pa.cli.views import (
    build_inbox_view,
    build_status_view,
    build_why_view,
    gather_status_inputs,
    inbox_to_json,
    status_to_json,
    why_to_json,
)
from pa.core.canonical import content_hash
from pa.core.ids import EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    PreparationRequest,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
    normalise_when,
)
from pa.db.codec import to_text
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.obligations.preparations import PreparationService
from pa.ops.config import Settings
from pa.ops.run_status import RuntimeView
from pa.skills.registry import SkillRegistry
from tests.integration import d6_support as d6
from tests.integration.d6_support import FAMILY, OWNER, SOURCE_CONN, T0, World, build_world

PORT = 48765  # only ever given to `create_app`; no test listens on it
MARK = {
    "title": "zqmtitle",
    "quote": "zqmquote",
    "note": "zqmnote",
    "derived": "zqmderived",
    "skill": "zqmskill",
    "preview": "zqmpreview",
    "prep": "zqmprep",
}
NONCE = "nonce-" + "x" * 18 + "-q7Zk"  # a made-up value: the real one is random per proposal
NONCE_TAIL = NONCE[-4:]
ROLES = {"triage-v1.3": "triage", "specialist-v1": "specialist"}
ROUTES = ("me", "status", "today", "tasks", "inbox", "memory", "agents", "sources")
BASE = f"http://127.0.0.1:{PORT}"


def owner_chat() -> Any:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def record_event(w: World, n: int, body: str) -> EvidenceRef:
    ref = EvidenceRef(
        source_event_id=EventId(f"evt_x{n}"),
        revision="1",
        provider_id=f"msg_x{n}",
        span_start=0,
        span_end=len(body),
        observed_at=T0,
    )
    w.store.events.record_source_event(
        d6.ctx(),
        SourceEvent(
            event_id=ref.source_event_id,
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            connection_generation=1,
            provider_id=ref.provider_id,
            revision=ref.revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id=FAMILY,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=T0,
                zone="Europe/Brussels",
            ),
            observed_at=T0,
            content_hash=content_hash(body),
        ),
        body,
    )
    return ref


def add_task(
    w: World,
    n: int,
    title: str,
    *,
    state: str = "active",
    body: str | None = None,
    due: TimeWindow | None = None,
    kind: ObligationKind = ObligationKind.TRAVEL,
) -> str:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (f"win_x{n}", OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    evidence = record_event(w, n, body) if body is not None else d6._evidence(1)
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id=f"win_x{n}",
            intent=LinkIntent.UPSERT,
            kind=kind,
            state=ObligationState.ACTIVE,
            tentative=True,
            title=title,
            due=due or TimeWindow(label=f"k{n}", uncertain=True),
            when_key=normalise_when(f"when {n}"),
            evidence=(evidence,),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    if state != "active":
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE obligations SET state = ?, receipt_id = ? WHERE obligation_id = ?",
                (state, "receipt_x" if state == "closed" else None, result.obligation_id),
            )
    return str(result.obligation_id)


def waiting_approval(w: World, title: str) -> tuple[str, str]:
    """A calendar move awaiting approval, its approve line sitting in an unsent notice."""
    payload = d6.move_payload(w)
    payload = payload.model_copy(update={"arguments": {**payload.arguments, "title": title}})
    proposed = w.actions.propose(w.ctx, payload, intent_key="move:marker", now=w.clock.now())
    assert proposed.nonce == NONCE
    text = render_approval_request(
        action_id=proposed.proposal.action_id,
        payload_hash=proposed.proposal.payload_hash,
        nonce=NONCE,
        preview=proposed.proposal.preview,
        expires_at=proposed.proposal.expires_at,
    ).text
    w.actions.propose(
        w.ctx,
        d6.notify_owner_payload(
            OWNER, target=d6.CONTROL_CHAT, text=text, template="approval_request"
        ),
        intent_key=f"approval-request:{proposed.proposal.action_id}",
        now=w.clock.now(),
    )
    return str(proposed.proposal.action_id), text


@dataclass
class Rig:
    w: World
    tmp: Path
    deps: ViewDeps
    logins: LoginCodes
    sessions: Sessions
    app: Starlette
    state: dict[str, bool]
    task_ids: dict[str, str] = field(default_factory=dict)
    action_id: str = ""
    approve_text: str = ""

    def client(self, **kwargs: Any) -> TestClient:
        kwargs.setdefault("base_url", BASE)
        kwargs.setdefault("raise_server_exceptions", False)
        return TestClient(self.app, **kwargs)

    def sign_in(self, client: TestClient | None = None) -> TestClient:
        client = client or self.client()
        code = self.logins.mint()
        response = client.post("/api/v1/session", json={"code": code})
        assert response.status_code == 204, response.text
        return client

    @property
    def login_path(self) -> Path:
        return self.tmp / "app" / "login.json"


def settings_for(tmp: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {"mode": RuntimeMode.FIXTURE, "data_dir": tmp / "data"}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue] - runtime-only argument


def build_rig(tmp: Path, monkeypatch: pytest.MonkeyPatch, *, static_dir: Path | None = None) -> Rig:
    monkeypatch.setattr("pa.actions.proposals.new_nonce", lambda: NONCE)
    w = build_world(tmp)
    ids: dict[str, str] = {}
    ids["marker"] = add_task(
        w,
        1,
        f"{MARK['title']} Book the flights",
        body=f"{MARK['quote']} vamos a Lisboa no Natal?",
        due=TimeWindow(end_day=date(2026, 12, 24), uncertain=False),
    )
    ids["proposed"] = add_task(w, 2, "Reply to Dana", state="proposed")
    ids["waiting_user"] = add_task(w, 3, "Sign the form", state="waiting_user")
    ids["waiting_external"] = add_task(w, 4, "Wait for the plumber", state="waiting_external")
    ids["blocked"] = add_task(w, 5, "Pay the invoice", state="blocked")
    ids["due_today"] = add_task(
        w, 6, "Call the bank", due=TimeWindow(end_day=date(2026, 10, 25), uncertain=False)
    )
    ids["overdue"] = add_task(
        w, 7, "Return the book", due=TimeWindow(end_day=date(2026, 10, 20), uncertain=False)
    )
    ids["done"] = add_task(w, 8, "Already finished", state="closed")
    ids["dismissed"] = add_task(w, 9, "Not for me", state="cancelled")
    action_id, approve_text = waiting_approval(w, f"{MARK['preview']} Dinner")

    ctx = owner_chat()
    notes = OwnerNotes(w.store, w.clock)
    notes.save(
        ctx,
        kind=NoteKind.PROFILE,
        text=f"{MARK['note']} lives in Kortrijk",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_stated",
    )
    notes.save(
        ctx,
        kind=NoteKind.NOTE,
        text=f"{MARK['derived']} prefers morning flights",
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="turn_model",
        derived_from=("event:evt_1",),
    )
    SkillRegistry(w.store, w.clock).write_chat_skill(
        ctx,
        f"---\nname: {MARK['skill']}\ndescription: Plans a trip.\n---\nAsk for the dates first.",
        turn_id="turn_skill",
        tainted=False,
    )
    with w.store.db.reader() as conn:
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id = ?", (OWNER,)
        ).fetchone()[0]
    PreparationService(w.store, w.clock).prepare(
        w.ctx,
        PreparationRequest(
            request_key="prepare:marker",
            owner_epoch=epoch,
            obligation_id=ids["marker"],  # type: ignore[arg-type]  # a plain str in a test
            expected_obligation_revision=1,
            content=f"{MARK['prep']} Three flights found.",
            evidence=(d6._evidence(1),),
        ),
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms, max_repairs,"
            " calls_used, active_ms_used, repairs_used, cancelled, created_at, updated_at)"
            " VALUES ('ep_1', ?, 8, 120000, 2, 3, 14200, 0, 0, ?, ?)",
            (OWNER, to_text(T0), to_text(T0)),
        )
        conn.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id, prompt_version,"
            " model_calls, started_at, ended_at) VALUES ('run_1', ?, 'ep_1', 'completed', ?,"
            " 'triage-v1.3', 3, ?, ?)",
            (
                OWNER,
                "pa-qwen3.5-4b:8k",
                to_text(w.clock.now() - timedelta(hours=1)),
                to_text(w.clock.now() - timedelta(hours=1) + timedelta(seconds=14)),
            ),
        )

    w.store.connections.register_connection(
        w.ctx,
        Connection(
            connection_id="conn_gmail",  # type: ignore[arg-type]  # a plain str in a test
            owner_id=OWNER,
            provider="gmail",
            provider_principal="principal_g",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_sync_state (owner_id, connection_id, query_fingerprint,"
            " last_failure_category, consecutive_failures, next_due_at) VALUES (?, 'conn_gmail',"
            " 'sha256:abc', 'rate_limited', 3, ?)",
            (OWNER, to_text(T0 + timedelta(minutes=5))),
        )

    state = {"minimal": False}
    deps = ViewDeps(
        store=w.store,
        ctx=issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
        clock=w.clock,
        settings=settings_for(tmp),
        db_path=tmp / "pa.db",
        runtime=lambda: RuntimeView(True, "running", None, ()),
        minimal=lambda: state["minimal"],
        roles=ROLES,
    )
    logins = LoginCodes(tmp / "app" / "login.json", w.clock)
    sessions = Sessions(w.clock)
    app = create_app(
        deps=deps,
        logins=logins,
        sessions=sessions,
        port=PORT,
        static_dir=static_dir or STATIC_DIR,
    )
    return Rig(w, tmp, deps, logins, sessions, app, state, ids, action_id, approve_text)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    made = build_rig(tmp_path, monkeypatch)
    yield made
    made.w.store.close()


@pytest.fixture
def api_client(rig: Rig) -> TestClient:
    return rig.sign_in()


def get_json(client: TestClient, path: str) -> dict[str, Any]:
    response = client.get(path)
    assert response.status_code == 200, f"{path}: {response.status_code} {response.text[:200]}"
    return response.json()


def every_response_blob(rig: Rig, client: TestClient) -> list[bytes]:
    """Raw bytes of the headers and body of every read route, the task pages and the static
    page, as one list (never a re-serialised JSON of one route)."""
    paths = [f"/api/v1/{name}" for name in ROUTES]
    paths += [f"/api/v1/tasks/{task_id}" for task_id in rig.task_ids.values()]
    paths += ["/", "/api/v1/tasks/obl_nope", "/api/v1/zzz"]
    blobs: list[bytes] = []
    for path in paths:
        response = client.get(path)
        head = "\n".join(f"{k}: {v}" for k, v in response.headers.items()).encode()
        blobs.append(head + b"\n\n" + response.content)
    return blobs


def leaks(blobs: list[bytes], needles: dict[str, str]) -> list[str]:
    found = []
    for blob in blobs:
        for name, needle in needles.items():
            if needle.encode() in blob:
                found.append(name)
    return found


# --- acceptance 1 and 2: the contract of every read route ----------------------------------------

ME_KEYS = {
    "schema",
    "app_version",
    "build",
    "zone",
    "language",
    "minimal_replies",
    "provider",
    "run_state",
    "approvals_waiting",
    "needs_attention",
}
TASK_KEYS = {
    "id",
    "handle",
    "state",
    "kind",
    "title",
    "due",
    "due_is",
    "due_uncertain",
    "prepared",
    "updated_at",
}
ITEM_KEYS = {"text", "task_id", "action_id", "at"}
DETAIL_KEYS = {
    "schema",
    "why",
    "kind",
    "handle",
    "evidence",
    "history",
    "reminders",
    "preparation",
    "actions",
}


def test_me_has_exactly_the_documented_keys(rig: Rig, api_client: TestClient) -> None:
    me = get_json(api_client, "/api/v1/me")

    assert set(me) == ME_KEYS
    assert me["schema"] == 1 and me["zone"] == "Europe/Brussels"
    assert me["provider"] == "local" and me["run_state"] == "running"
    assert me["minimal_replies"] is False and me["language"] is None
    assert re_hex12(me["build"])
    assert me["approvals_waiting"] == 1
    # one approval, one proposed task and one failing source
    assert me["needs_attention"] == 1 + 1 + 1


def re_hex12(text: str) -> bool:
    return len(text) == 12 and all(c in "0123456789abcdef" for c in text)


def test_status_inbox_and_why_equal_the_existing_json(rig: Rig, api_client: TestClient) -> None:
    w, d = rig.w, rig.deps
    now = w.clock.now()
    inputs = gather_status_inputs(
        d.settings, d.store, d.ctx, now, d.db_path, d.runtime(), ollama=None, telegram=None
    )
    expected_status = status_to_json(build_status_view(inputs))
    expected_inbox = inbox_to_json(build_inbox_view(d.store, d.ctx, now, minimal=False)[0])
    why = build_why_view(d.store, d.ctx, rig.task_ids["marker"], now, minimal=False)
    assert why is not None

    assert get_json(api_client, "/api/v1/status") == json.loads(json.dumps(expected_status))
    assert get_json(api_client, "/api/v1/inbox") == json.loads(json.dumps(expected_inbox))
    detail = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['marker']}")
    assert detail["why"] == json.loads(json.dumps(why_to_json(why)))
    inbox = get_json(api_client, "/api/v1/inbox")
    assert [i["line_available"] for i in inbox["items"]] == [True]  # the boolean, never the line


def test_today_has_every_section_in_order_with_cleaned_items(
    rig: Rig, api_client: TestClient
) -> None:
    today = get_json(api_client, "/api/v1/today")

    assert set(today) == {"schema", "now", "date", "sections"}
    assert today["date"] == "2026-10-25" and today["now"].endswith("Z")
    kinds = [s["kind"] for s in today["sections"]]
    assert kinds == ["waiting", "due_today", "overdue", "calendar", "stale", "sources"]
    by_kind = {s["kind"]: s["items"] for s in today["sections"]}
    for items in by_kind.values():
        for item in items:
            assert set(item) == ITEM_KEYS
    assert by_kind["waiting"] and any(i["action_id"] == rig.action_id for i in by_kind["waiting"])
    assert [i["task_id"] for i in by_kind["due_today"]] == [rig.task_ids["due_today"]]
    assert [i["task_id"] for i in by_kind["overdue"]] == [rig.task_ids["overdue"]]
    assert by_kind["sources"] and by_kind["sources"][0]["text"].startswith("Gmail")


def test_tasks_lists_every_open_and_proposed_task_with_the_documented_fields(
    rig: Rig, api_client: TestClient
) -> None:
    tasks = get_json(api_client, "/api/v1/tasks")

    assert set(tasks) == {"schema", "tasks", "counts"}
    assert tasks["counts"] == {
        "proposed": 1,
        "active": 4,  # the world's own task, the marker, the due-today and the overdue one
        "waiting_user": 1,
        "waiting_external": 1,
        "blocked": 1,
    }
    listed = {t["id"]: t for t in tasks["tasks"]}
    assert len(listed) == 8 and not {rig.task_ids["done"], rig.task_ids["dismissed"]} & set(listed)
    for task in tasks["tasks"]:
        assert set(task) == TASK_KEYS
        assert task["handle"] == "#" + task["id"][4:10] and task["kind"] == "travel"
        assert task["updated_at"].endswith("Z")
    marker = listed[rig.task_ids["marker"]]
    assert marker["prepared"] is True and marker["due"] == "2026-12-24"
    assert marker["due_is"] == "by" and marker["due_uncertain"] is False
    assert listed[rig.task_ids["proposed"]]["prepared"] is False
    assert listed[rig.task_ids["proposed"]]["due"] is None
    assert listed[rig.task_ids["proposed"]]["due_uncertain"] is True


def test_there_is_no_ten_task_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = build_rig(tmp_path, monkeypatch)
    try:
        for n in range(100, 125):
            add_task(rig.w, n, f"Extra task {n}")
        tasks = get_json(rig.sign_in(), "/api/v1/tasks")

        assert len(tasks["tasks"]) == 8 + 25
        assert sum(tasks["counts"].values()) == 8 + 25
    finally:
        rig.w.store.close()


def test_a_stale_preparation_is_not_shown_after_a_revision_bump(
    rig: Rig, api_client: TestClient
) -> None:
    marker = rig.task_ids["marker"]
    assert get_json(api_client, f"/api/v1/tasks/{marker}")["preparation"] is not None
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET revision = revision + 1 WHERE obligation_id = ?", (marker,)
        )

    detail = get_json(api_client, f"/api/v1/tasks/{marker}")
    listed = {t["id"]: t for t in get_json(api_client, "/api/v1/tasks")["tasks"]}

    assert detail["preparation"] is None and listed[marker]["prepared"] is False


def test_the_task_page_has_evidence_history_reminders_preparation_and_actions(
    rig: Rig, api_client: TestClient
) -> None:
    detail = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['marker']}")

    assert set(detail) == DETAIL_KEYS
    assert detail["kind"] == "travel" and detail["handle"].startswith("#")
    (evidence,) = detail["evidence"]
    assert set(evidence) == {"source", "quote", "read_at", "dropped"}
    assert evidence["quote"] == f"{MARK['quote']} vamos a Lisboa no Natal?"
    assert evidence["dropped"] is False and evidence["source"] == "Demo chat"
    assert detail["history"][0]["state"] == "active" and detail["history"][0]["revision"] == 1
    assert set(detail["history"][0]) == {"at", "revision", "state", "reason"}
    assert set(detail["preparation"]) == {"at", "text"}
    assert detail["preparation"]["text"].startswith(MARK["prep"])
    assert detail["actions"] == []
    assert detail["reminders"] and {r["state"] for r in detail["reminders"]} == {"pending"}

    world_task = get_json(api_client, f"/api/v1/tasks/{rig.w.obligation_id}")
    assert world_task["reminders"] and set(world_task["reminders"][0]) == {"at", "state"}
    assert world_task["reminders"][0]["state"] == "pending"
    assert set(world_task["actions"][0]) == {"id", "label", "state", "outcome", "at", "receipt"}
    assert world_task["actions"][0]["label"] == "Move a calendar event"
    assert (
        world_task["actions"][0]["outcome"] is None and world_task["actions"][0]["receipt"] is None
    )


def test_memory_agents_and_sources_have_the_documented_shape(
    rig: Rig, api_client: TestClient
) -> None:
    memory = get_json(api_client, "/api/v1/memory")
    assert set(memory) == {"schema", "notes", "facts", "skills", "conversation_turns"}
    stated = next(n for n in memory["notes"] if n["text"].startswith(MARK["note"]))
    derived = next(n for n in memory["notes"] if n["text"].startswith(MARK["derived"]))
    assert set(stated) == {"id", "kind", "text", "source", "pinned", "last_used_at", "created_at"}
    assert (stated["source"], stated["pinned"], stated["kind"]) == ("owner", True, "profile")
    assert (derived["source"], derived["pinned"]) == ("derived", False)
    assert memory["skills"] == [
        {"name": MARK["skill"], "state": "on", "learned_at": memory["skills"][0]["learned_at"]}
    ]
    assert memory["conversation_turns"] == 0

    agents = get_json(api_client, "/api/v1/agents")
    assert set(agents) == {"schema", "runs", "roles"}
    (run,) = agents["runs"]
    assert set(run) == {
        "id",
        "role",
        "task_id",
        "started_at",
        "calls_used",
        "calls_cap",
        "seconds",
        "seconds_cap",
        "outcome",
        "provider",
    }
    assert run["role"] == "triage" and run["outcome"] == "completed"
    assert (run["calls_used"], run["calls_cap"]) == (3, 8)
    assert (run["seconds"], run["seconds_cap"], run["provider"]) == (14.2, 120, "local")
    assert run["task_id"] is None  # the run record keeps none; never invented

    sources = get_json(api_client, "/api/v1/sources")
    assert set(sources) == {"schema", "sources"}
    by_name = {s["name"]: s for s in sources["sources"]}
    gmail = by_name["Gmail"]
    assert set(gmail) == {"name", "state", "last_sync_at", "next_due_at", "problem", "fix"}
    assert gmail["state"] == "failing" and gmail["problem"] and gmail["fix"]
    assert gmail["next_due_at"].endswith("Z")
    assert (
        by_name["Google Calendar"]["state"] == "off"
        and by_name["Google Calendar"]["problem"] is None
    )
    assert {s["state"] for s in sources["sources"]} <= {"ok", "paused", "failing", "off"}


def test_runs_are_capped_at_100_newest_first_and_roles_count_only_today(
    rig: Rig, api_client: TestClient
) -> None:
    with rig.w.store.writer.transaction() as conn:
        for n in range(120):
            started = T0 - timedelta(days=2) + timedelta(minutes=n)
            conn.execute(
                "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id,"
                " prompt_version, model_calls, started_at, ended_at) VALUES (?, ?, 'ep_1',"
                " 'completed', 'other-model', 'specialist-v1', 1, ?, ?)",
                (f"run_old_{n:03}", OWNER, to_text(started), to_text(started)),
            )

    agents = get_json(api_client, "/api/v1/agents")

    assert len(agents["runs"]) == 100
    assert agents["runs"][0]["id"] == "run_1"  # today's run is the newest
    starts = [r["started_at"] for r in agents["runs"]]
    assert starts == sorted(starts, reverse=True)
    assert agents["runs"][1]["provider"] is None  # a model the settings do not name
    assert agents["roles"] == [{"role": "triage", "runs_today": 1}]


def test_the_owner_of_a_store_is_the_only_one_listed(rig: Rig, api_client: TestClient) -> None:
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
            (d6.OTHER, to_text(T0)),
        )
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " closure, created_at, updated_at) VALUES ('obl_other_owner', ?, 'sha256:other', ?,"
            " 'chat_other', 'other', 'Other owners secret task', 'active', 0, ?, '[]', 1,"
            " 'owner_verified', ?, ?)",
            (d6.OTHER, d6.OTHER_CONN, '{"uncertain": true}', to_text(T0), to_text(T0)),
        )

    tasks = json.dumps(get_json(api_client, "/api/v1/tasks"))
    assert "Other owners secret task" not in tasks
    assert "Other owners secret task" not in json.dumps(get_json(api_client, "/api/v1/today"))
    assert api_client.get("/api/v1/tasks/obl_other_owner").status_code == 404
