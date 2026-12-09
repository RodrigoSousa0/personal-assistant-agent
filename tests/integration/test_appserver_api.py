"""The app server end to end on a synthetic store (AD-36; slice APP-1).

Starlette's `TestClient` drives the real app (guard, routes, static files) over the real SQLite
store of the D6 synthetic world, with an injected clock and a real `login.json`. Every negative
case has its positive twin in the same test, so a global 421 or 401 cannot make it pass. The
real-uvicorn cases (headers on the wire, signals, a taken port, stop, logs) and the supervisor
and `john app` cases are in the second half of this file. Nothing here touches the network beyond
loopback, calls a model, or reads personal data.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import re
import signal
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from pa.agents.handoff import request_key
from pa.appserver import server, views
from pa.appserver.auth import CSP, LOGIN_TTL, LoginCodes, Sessions
from pa.appserver.server import STATIC_DIR, create_app, serve_app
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
from pa.core.ids import EntityId, EpisodeId, EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EpisodeBudget,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactReceipt,
    FlightOption,
    LinkIntent,
    Money,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    PreparationRequest,
    PreparedProposal,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    SpecialistDomain,
    SpecialistPublication,
    SpecialistResult,
    SpecialistTrace,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
    normalise_when,
)
from pa.db.codec import to_text
from pa.memory.digest import (
    DigestFields,
    DigestItem,
    DigestKind,
    Relation,
    digest_items,
    write_digest_items,
)
from pa.memory.facts import FactService
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.memory.source_labels import GONE
from pa.obligations.preparations import PreparationService
from pa.obligations.service import ObligationService
from pa.ops.config import Settings
from pa.ops.run_status import RuntimeView
from pa.skills.registry import LearningMode, SkillRegistry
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
ROLES = {"triage-v1.3": "triage", "specialist-v2": "specialist"}
ROUTES = ("me", "status", "today", "tasks", "inbox", "memory", "agents", "sources")
BASE = f"http://127.0.0.1:{PORT}"
# The `/memory` key contract the app's fixtures are checked against too (app/src/memory.test.tsx).
MEMORY_KEYS: dict[str, list[str]] = json.loads(
    (Path(__file__).parents[2] / "app/src/api/fixtures/memory-keys.json").read_text("utf-8")
)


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
        """A client that sends its bearer token on every call, as the app does."""
        client = client or self.client()
        response = client.post("/api/v1/session", json={"code": self.logins.mint()})
        assert response.status_code == 200, response.text
        client.headers["Authorization"] = f"Bearer {response.json()['token']}"
        return client

    @property
    def login_path(self) -> Path:
        return self.tmp / "app" / "login.json"


def settings_for(tmp: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "mode": RuntimeMode.FIXTURE,
        "data_dir": tmp / "data",
        "app_enabled": True,
    }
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
    paths += [f"/api/v1/tasks/{task_id}/trail" for task_id in rig.task_ids.values()]
    paths += ["/", "/api/v1/tasks/obl_nope", "/api/v1/tasks/obl_nope/trail", "/api/v1/zzz"]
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
    "model",
    "mode",
    "approvals_waiting",
    "needs_attention",
    "features",
    "interface",  # H2a: the calling session's own labels
    "origin",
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
    "same_source_as",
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
    assert me["features"] == []  # this rig wires no ask path: nothing is advertised
    # No model record in this rig's status file; the setting's mode is named for the app.
    assert me["model"] is None and me["mode"] == "fixture"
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


def test_today_still_shows_a_waiting_on_others_task_where_it_belongs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = build_rig(tmp_path, monkeypatch)
    try:
        late = add_task(
            rig.w,
            200,
            "Plumber is late",
            state="waiting_external",
            due=TimeWindow(end_day=date(2026, 10, 20), uncertain=False),
        )
        due = add_task(
            rig.w,
            201,
            "Plumber comes today",
            state="waiting_external",
            due=TimeWindow(end_day=date(2026, 10, 25), uncertain=False),
        )
        add_task(rig.w, 202, "Plumber, no date", state="waiting_external")
        by_kind = {
            s["kind"]: [i["task_id"] for i in s["items"]]
            for s in get_json(rig.sign_in(), "/api/v1/today")["sections"]
        }

        assert late in by_kind["overdue"] and due in by_kind["due_today"]
        assert not {late, due} & set(by_kind["stale"])
    finally:
        rig.w.store.close()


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
        same = task["same_source_as"]  # SF-a: the other open tasks citing one of its messages
        assert same == sorted(same) and task["id"] not in same and set(same) <= set(listed)
        assert all(task["id"] in listed[o]["same_source_as"] for o in same)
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


OPTION_KEYS = {
    "provider",
    "from",
    "to",
    "departure_at",
    "arrival_at",
    "price",
    "stops",
    "duration_minutes",
    "baggage",
    "fare_conditions",
    "observed_at",
    "availability_uncertain",
}


def flight(n: int, minor: int, day: int, **over: Any) -> FlightOption:
    depart = datetime(2026, 12, day, 7, 0, tzinfo=UTC)
    fields: dict[str, Any] = {
        "offer_id": f"offer_{n}",
        "provider": f"Synthetic Air {n}",
        "page_url": f"https://flights.example.test/zqmurl{n}",
        "observed_at": T0,
        "departure_airport": "BRU",
        "arrival_airport": "LIS",
        "departure_at": depart,
        "arrival_at": depart + timedelta(minutes=170),
        "price": Money(amount_minor=minor, currency="EUR"),
        "stops": n % 2,
        "duration_minutes": 170,
        "fare_conditions": f"zqmfare {n} non-refundable",
        "baggage": f"zqmbag {n} cabin bag only",
    }
    return FlightOption.model_validate(fields | over)


def put_offers(rig: Rig, task_id: str, offers: list[FlightOption]) -> None:
    """A completed specialist run for the task's current revision, the row `stored_offers`
    reads, with the preparation the rig stored (any valid one will do)."""
    obligation = ObligationService(rig.w.store).get_obligation(rig.deps.ctx, task_id)
    assert obligation is not None
    with rig.w.store.db.reader() as conn:
        payload = conn.execute("SELECT payload_json FROM preparations LIMIT 1").fetchone()[0]
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id = ?", (OWNER,)
        ).fetchone()[0]
    publication = SpecialistPublication(
        result=SpecialistResult(
            domain=SpecialistDomain.RESEARCH,
            status="proposed",
            next_step="Pick a flight.",
            source_event_ids=(EventId("evt_1"),),
            stop_reason="offers found",
            offers=tuple(offers),
        ),
        preparation=PreparedProposal.model_validate_json(payload),
        trace=SpecialistTrace(
            episode_id=EpisodeId("ep_1"),
            budget=EpisodeBudget(episode_id=EpisodeId("ep_1")),
            protocol_version="test",
            discovered_tools=(),
            called_tools=(),
            orchestrator_calls=0,
            specialist_calls=0,
        ),
    )
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO specialist_runs (owner_id, request_key, request_hash, episode_id,"
            " owner_epoch, state, output_json)"
            " VALUES (?, ?, 'sha256:x', 'ep_1', ?, 'completed', ?)",
            (OWNER, request_key(obligation), epoch, publication.model_dump_json()),
        )


def test_the_task_page_sends_at_most_five_options_cheapest_first_without_a_link(
    rig: Rig, api_client: TestClient
) -> None:
    marker = rig.task_ids["marker"]
    # Six offers, stored out of order; two share the cheapest price and differ only by day.
    put_offers(
        rig,
        marker,
        [
            flight(1, 30_000, 20),
            flight(2, 12_999, 22),
            flight(3, 12_999, 19, availability_uncertain=False),
            flight(4, 45_000, 18),
            flight(5, 20_050, 21, provider="Air\u202e \x1b[31mzqm\nline"),
            flight(6, 99_900, 17),
        ],
    )
    raw = api_client.get(f"/api/v1/tasks/{marker}").text
    preparation = json.loads(raw)["preparation"]

    assert set(preparation) == {"at", "text", "options"}
    assert preparation["text"].startswith(MARK["prep"])
    options = preparation["options"]
    assert [o["price"]["minor"] for o in options] == [12_999, 12_999, 20_050, 30_000, 45_000]
    assert [o["departure_at"][:10] for o in options[:2]] == ["2026-12-19", "2026-12-22"]
    assert all(set(o) == OPTION_KEYS for o in options)
    first = options[0]
    assert first["from"] == "BRU" and first["to"] == "LIS"
    assert first["departure_at"] == "2026-12-19T07:00:00Z"
    assert first["arrival_at"] == "2026-12-19T09:50:00Z"
    assert first["price"] == {"minor": 12_999, "currency": "EUR"}
    assert first["stops"] == 1 and first["duration_minutes"] == 170
    assert first["provider"] == "Synthetic Air 3" and first["availability_uncertain"] is False
    assert first["baggage"] == "zqmbag 3 cabin bag only"
    assert first["fare_conditions"] == "zqmfare 3 non-refundable"
    cleaned = options[2]["provider"]
    assert "\u202e" not in cleaned and "\x1b" not in cleaned and "\n" not in cleaned
    assert "zqmurl" not in raw and "page_url" not in raw and "example.test" not in raw


def test_options_of_an_older_revision_are_not_shown(rig: Rig, api_client: TestClient) -> None:
    marker = rig.task_ids["marker"]
    put_offers(rig, marker, [flight(1, 12_000, 20)])
    assert len(get_json(api_client, f"/api/v1/tasks/{marker}")["preparation"]["options"]) == 1
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET revision = revision + 1 WHERE obligation_id = ?", (marker,)
        )

    assert get_json(api_client, f"/api/v1/tasks/{marker}")["preparation"] is None


def test_minimal_replies_drop_the_free_text_of_an_option_and_keep_the_numbers(
    rig: Rig, api_client: TestClient
) -> None:
    marker = rig.task_ids["marker"]
    put_offers(rig, marker, [flight(1, 12_000, 20)])
    rig.state["minimal"] = True
    raw = api_client.get(f"/api/v1/tasks/{marker}").text
    (option,) = json.loads(raw)["preparation"]["options"]

    assert set(option) == OPTION_KEYS
    assert option["provider"] is None and option["baggage"] is None
    assert option["fare_conditions"] is None
    assert option["price"] == {"minor": 12_000, "currency": "EUR"} and option["to"] == "LIS"
    assert "zqm" not in raw and "Synthetic Air" not in raw


def test_options_without_preparation_text_still_make_a_preparation_and_none_is_an_empty_list(
    rig: Rig, api_client: TestClient
) -> None:
    other = rig.task_ids["due_today"]
    assert get_json(api_client, f"/api/v1/tasks/{other}")["preparation"] is None
    put_offers(rig, other, [flight(1, 12_000, 20, observed_at=T0 + timedelta(minutes=3))])
    preparation = get_json(api_client, f"/api/v1/tasks/{other}")["preparation"]
    assert preparation["text"] is None and len(preparation["options"]) == 1
    assert preparation["at"] == "2026-10-24T17:08:00Z"  # when the options were read

    marker = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['marker']}")["preparation"]
    assert marker["options"] == []


def test_a_task_with_options_but_no_preparation_text_is_prepared_in_the_list(
    rig: Rig, api_client: TestClient
) -> None:
    # The list said "not prepared" while the page showed the options (a 2.5.0 known limit).
    other = rig.task_ids["due_today"]

    def prepared() -> bool:
        rows = get_json(api_client, "/api/v1/tasks")["tasks"]
        return next(t for t in rows if t["id"] == other)["prepared"]

    assert prepared() is False
    put_offers(rig, other, [flight(1, 12_000, 20)])
    assert prepared() is True


def test_an_undated_task_page_sends_no_due_text(rig: Rig, api_client: TestClient) -> None:
    # The terminal's "no date" is not the app's words: the app says it itself.
    undated = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['blocked']}")
    assert undated["why"]["due"] == ""
    dated = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['due_today']}")
    assert dated["why"]["due"] != ""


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
    assert set(detail["preparation"]) == {"at", "text", "options"}
    assert detail["preparation"]["text"].startswith(MARK["prep"])
    assert detail["actions"] == []
    assert detail["reminders"] and {r["state"] for r in detail["reminders"]} == {"pending"}

    world_task = get_json(api_client, f"/api/v1/tasks/{rig.w.obligation_id}")
    assert world_task["reminders"] and set(world_task["reminders"][0]) == {"at", "state"}
    assert world_task["reminders"][0]["state"] == "pending"
    assert set(world_task["actions"][0]) == {
        "id",
        "label",
        "state",
        "outcome",
        "at",
        "receipt",
        "payload_hash",
    }
    # The same hash the approval card shows: a fingerprint, not a secret (SF-d).
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", world_task["actions"][0]["payload_hash"])
    assert world_task["actions"][0]["label"] == "Move a calendar event"
    assert (
        world_task["actions"][0]["outcome"] is None and world_task["actions"][0]["receipt"] is None
    )


def test_memory_agents_and_sources_have_the_documented_shape(
    rig: Rig, api_client: TestClient
) -> None:
    memory = get_json(api_client, "/api/v1/memory")
    assert set(memory) == set(MEMORY_KEYS["top"])
    assert memory["schema"] == 2
    stated = next(n for n in memory["notes"] if n["text"].startswith(MARK["note"]))
    derived = next(n for n in memory["notes"] if n["text"].startswith(MARK["derived"]))
    assert set(stated) == set(MEMORY_KEYS["notes"])
    assert (stated["source"], stated["kind"]) == ("owner", "profile")
    assert derived["source"] == "derived"
    assert memory["skills"] == [
        {"name": MARK["skill"], "state": "on", "learned_at": memory["skills"][0]["learned_at"]}
    ]
    assert set(memory["skills"][0]) == set(MEMORY_KEYS["skills"])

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


# --- MEM-REL: the Memory page shows what is stored, with its stored relations --------------------

PLACE = EntityId("ent_place")


def add_place(rig: Rig) -> None:
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO entities (owner_id, entity_id, display_name, created_at)"
            " VALUES (?, ?, 'zqmsubject', ?)",
            (OWNER, PLACE, to_text(T0)),
        )


def put_fact(
    rig: Rig,
    n: int,
    predicate: str,
    value: str | None,
    *,
    previous: FactReceipt | None = None,
    revision: int = 0,
) -> FactReceipt:
    """A fact on its own recorded message; with `previous` and no value it retracts that fact."""
    ref = record_event(rig.w, n, f"zqmfactbody {n}")
    return FactService(rig.w.store, rig.w.clock).apply(
        d6.ctx(),
        FactDelta(
            mutation_key=f"memrel:{n}",
            subject_id=PLACE,
            predicate=predicate,
            operation=FactOperation.ASSERT if value is not None else FactOperation.RETRACT,
            value=value,
            effective=TimeWindow(start=T0 - timedelta(days=1), uncertain=False),
            observed_at=ref.observed_at,
            evidence=(ref,),
            authority=FactAuthority.SOURCE,
            supersedes=(previous.fact_id,) if previous else (),
            expected_revision=revision,
        ),
    )


def put_digest(rig: Rig) -> None:
    ref = record_event(rig.w, 70, "zqmdigestbody Ana is my sister")
    write_digest_items(
        rig.w.store,
        rig.w.clock,
        owner_chat(),
        [
            DigestItem(
                DigestFields(DigestKind.PERSON, "zqmdigest Ana is a sister", Relation.FAMILY),
                (ref.source_event_id,),
            ),
            DigestItem(
                DigestFields(DigestKind.PLAN, "zqmdigest dinner", None, "Friday", "Ana"),
                (ref.source_event_id,),
                from_owner=True,
            ),
        ],
        window_id="win_memrel",
    )


def test_a_note_with_derivations_carries_its_source_labels_and_one_without_none(
    rig: Rig, api_client: TestClient
) -> None:
    notes = get_json(api_client, "/api/v1/memory")["notes"]
    stated = next(n for n in notes if n["text"].startswith(MARK["note"]))
    derived = next(n for n in notes if n["text"].startswith(MARK["derived"]))
    assert stated["sources"] == []
    (source,) = derived["sources"]
    assert set(source) == set(MEMORY_KEYS["source"])
    assert source["label"] and source["label"] != GONE
    assert source["at"] is not None and source["at"].endswith("Z")


def test_a_superseded_or_retracted_fact_is_never_current(rig: Rig, api_client: TestClient) -> None:
    add_place(rig)
    old = put_fact(rig, 60, "location", "zqmold place")
    put_fact(rig, 61, "location", "zqmnew place", previous=old, revision=old.revision)
    gone = put_fact(rig, 62, "destination", "zqmretracted")
    put_fact(rig, 63, "destination", None, previous=gone, revision=gone.revision)

    memory = get_json(api_client, "/api/v1/memory")
    facts = memory["facts"]
    text = json.dumps(facts)
    assert "zqmold" not in text and "zqmretracted" not in text
    (fact,) = facts
    assert set(fact) == set(MEMORY_KEYS["facts"])
    assert (fact["subject"], fact["predicate"], fact["value"]) == (
        "zqmsubject",
        "location",
        "zqmnew place",
    )
    assert fact["superseded_count"] == 1 and fact["status"] == "supported"
    assert fact["valid_from"].startswith("2026-10-23T17:05")
    assert fact["valid_to"] is None and fact["observed_at"].endswith("Z")
    (source,) = fact["sources"]
    assert source["label"] and source["label"] != GONE


def test_an_erased_source_removes_the_note(rig: Rig, api_client: TestClient) -> None:
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (OWNER, "evt_1"),
        )
    texts = [n["text"] for n in get_json(api_client, "/api/v1/memory")["notes"]]
    assert not any(t.startswith(MARK["derived"]) for t in texts)
    assert any(t.startswith(MARK["note"]) for t in texts)


def test_digest_lines_are_sent_with_kind_relation_sources_and_the_total(
    rig: Rig, api_client: TestClient
) -> None:
    put_digest(rig)
    memory = get_json(api_client, "/api/v1/memory")
    assert memory["digest_total"] == 2 == len(memory["digest"])
    by_kind = {d["kind"]: d for d in memory["digest"]}
    person, plan = by_kind["person"], by_kind["plan"]
    assert set(person) == set(MEMORY_KEYS["digest"])
    assert (person["relation"], person["from_owner"]) == ("family", False)
    assert (plan["when"], plan["with_whom"], plan["from_owner"]) == ("Friday", "Ana", True)
    assert person["sources"][0]["label"] and person["recorded_at"].endswith("Z")


def person_item(ref: EvidenceRef, relation: Relation | None, about: str | None) -> DigestItem:
    fields = DigestFields(DigestKind.PERSON, "zqmbea", relation, about=about)
    return DigestItem(fields, (ref.source_event_id,))


def test_a_later_message_that_says_less_never_erases_a_person_s_role(rig: Rig) -> None:
    ref = record_event(rig.w, 71, "zqmbea body")

    def write(relation: Relation | None, about: str | None) -> Any:
        write_digest_items(
            rig.w.store,
            rig.w.clock,
            owner_chat(),
            [person_item(ref, relation, about)],
            window_id="win_upd",
        )
        (entry,) = [e for e in digest_items(rig.w.store, owner_chat()) if e.text == "zqmbea"]
        return entry

    first = write(Relation.COLLEAGUE, "zqmrole X")
    assert (first.relation, first.about) == (Relation.COLLEAGUE, "zqmrole X")
    kept = write(Relation.OTHER, None)
    assert (kept.relation, kept.about) == (Relation.COLLEAGUE, "zqmrole X")
    replaced = write(Relation.FRIEND, "zqmrole Y")
    assert (replaced.relation, replaced.about) == (Relation.FRIEND, "zqmrole Y")


def test_digest_lines_that_share_a_source_event_list_each_other_in_linked(
    rig: Rig, api_client: TestClient
) -> None:
    shared = record_event(rig.w, 72, "zqmshared body")
    lone = record_event(rig.w, 73, "zqmlone body")
    items = [
        DigestItem(
            DigestFields(DigestKind.PERSON, "zqmann", Relation.FRIEND, about="zqmabout"),
            (shared.source_event_id,),
        ),
        DigestItem(DigestFields(DigestKind.PLAN, "zqmtrip"), (shared.source_event_id,)),
        DigestItem(DigestFields(DigestKind.PLAN, "zqmsolo"), (lone.source_event_id,)),
    ]
    write_digest_items(rig.w.store, rig.w.clock, owner_chat(), items, window_id="win_link")
    digest = {d["text"]: d for d in get_json(api_client, "/api/v1/memory")["digest"]}
    ann, trip, solo = digest["zqmann"], digest["zqmtrip"], digest["zqmsolo"]
    assert (ann["about"], trip["about"]) == ("zqmabout", None)
    assert ann["linked"] == [trip["id"]] and trip["linked"] == [ann["id"]]
    assert solo["linked"] == []
    ids = {d["id"] for d in digest.values()}
    assert all(set(d["linked"]) <= ids for d in digest.values())
    # Forgetting the shared chat message removes both lines, so no link is left to dangle.
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (OWNER, shared.source_event_id),
        )
    after = {d["text"]: d for d in get_json(api_client, "/api/v1/memory")["digest"]}
    assert set(after) == {"zqmsolo"} and after["zqmsolo"]["linked"] == []


def test_minimal_replies_hide_about_but_keep_the_link_ids(rig: Rig) -> None:
    shared = record_event(rig.w, 74, "zqmshared body")
    write_digest_items(
        rig.w.store,
        rig.w.clock,
        owner_chat(),
        [
            DigestItem(
                DigestFields(DigestKind.PERSON, "zqmann", about="zqmabout"),
                (shared.source_event_id,),
            ),
            DigestItem(DigestFields(DigestKind.PLAN, "zqmtrip"), (shared.source_event_id,)),
        ],
        window_id="win_min",
    )
    client = rig.sign_in()
    rig.state["minimal"] = True
    raw = client.get("/api/v1/memory").text
    assert "zqm" not in raw
    assert all(len(d["linked"]) == 1 and d["about"] is None for d in json.loads(raw)["digest"])


def test_a_digest_line_names_the_provider_of_its_sources_so_mail_and_chat_differ(
    rig: Rig, api_client: TestClient
) -> None:
    """MEM-MAIL: the app labels a line "from an email" or "from a chat" from this code-known key,
    never from text. A provider the code does not know is sent as null."""
    put_digest(rig)
    assert {d["provider"] for d in get_json(api_client, "/api/v1/memory")["digest"]} == {
        "chat_fixture"
    }
    for stored, sent in (("gmail", "gmail"), ("unknown_thing", None)):
        with rig.w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE connections SET provider = ? WHERE owner_id = ? AND connection_id = ?",
                (stored, OWNER, SOURCE_CONN),
            )
        digest = get_json(api_client, "/api/v1/memory")["digest"]
        assert {d["provider"] for d in digest} == {sent}


def test_minimal_replies_hide_note_fact_and_digest_text_and_every_label(rig: Rig) -> None:
    add_place(rig)
    put_fact(rig, 60, "location", "zqmvalue")
    put_digest(rig)
    client = rig.sign_in()
    rig.state["minimal"] = True
    raw = client.get("/api/v1/memory").text
    memory = json.loads(raw)
    for marker in ("zqm", "message"):
        assert marker not in raw, marker
    assert all(n["text"] is None for n in memory["notes"])
    assert all(s["label"] is None for n in memory["notes"] for s in n["sources"])
    (fact,) = memory["facts"]
    assert fact["subject"] is None and fact["value"] is None
    assert fact["predicate"] == "location"  # a stored enum, not text
    assert all(d["text"] is None and d["when"] is None for d in memory["digest"])
    assert {d["relation"] for d in memory["digest"]} == {"family", None}


@pytest.mark.parametrize(
    ("mode", "shown"),
    [
        (None, "off"),
        (LearningMode.DEVELOPMENT, "on"),
        (LearningMode.PAUSED, "paused"),
        (LearningMode.FROZEN, "frozen"),
    ],
)
def test_learning_reads_the_stored_policy(
    rig: Rig, api_client: TestClient, mode: LearningMode | None, shown: str
) -> None:
    if mode is not None:
        SkillRegistry(rig.w.store, rig.w.clock).set_learning_policy(
            owner_chat(), mode, auto_activate_non_effect=False
        )
    assert get_json(api_client, "/api/v1/memory")["learning"] == shown


def test_a_language_note_is_marked_so_the_app_can_name_it(rig: Rig, api_client: TestClient) -> None:
    # A language preference is saved as the bare code ("en"); the app names it. Only the bit is
    # sent: a note's key is not validated text.
    OwnerNotes(rig.w.store, rig.w.clock).save(
        owner_chat(),
        kind=NoteKind.PROFILE,
        text="en",
        source=NoteSource.OWNER_STATED,
        turn_id="turn_language",
        key="language",
    )
    notes = get_json(api_client, "/api/v1/memory")["notes"]
    assert next(n for n in notes if n["text"] == "en")["language"] is True
    assert next(n for n in notes if n["text"].startswith(MARK["note"]))["language"] is False


def test_last_used_is_null_until_a_note_is_really_used(rig: Rig, api_client: TestClient) -> None:
    notes = get_json(api_client, "/api/v1/memory")["notes"]
    assert all(n["last_used_at"] is None for n in notes)
    stated = next(n for n in notes if n["text"].startswith(MARK["note"]))
    note_id = next(
        n.note_id
        for n in OwnerNotes(rig.w.store, rig.w.clock).list(owner_chat())
        if n.text.startswith(MARK["note"])
    )
    rig.w.clock.advance(timedelta(minutes=5))
    OwnerNotes(rig.w.store, rig.w.clock).touch(owner_chat(), [note_id])
    after = get_json(api_client, "/api/v1/memory")["notes"]
    used = next(n for n in after if n["id"] == stated["id"])
    assert used["last_used_at"] is not None and used["last_used_at"] > used["created_at"]


def test_runs_are_capped_at_100_newest_first_and_roles_count_only_today(
    rig: Rig, api_client: TestClient
) -> None:
    with rig.w.store.writer.transaction() as conn:
        for n in range(120):
            started = T0 - timedelta(days=2) + timedelta(minutes=n)
            conn.execute(
                "INSERT INTO runs (run_id, owner_id, episode_id, status, model_id,"
                " prompt_version, model_calls, started_at, ended_at) VALUES (?, ?, 'ep_1',"
                " 'completed', 'other-model', 'specialist-v2', 1, ?, ?)",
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


# --- acceptance 3, 4, 5: not found, minimal replies, cleaned text ---------------------------------


@pytest.mark.parametrize(
    "task_id",
    [
        "obl_" + "0" * 32,
        "obl_other_owner",
        "",
        "%00",
        "..%2f..%2fetc",
        "x" * 10_000,
        "caf%C3%A9",
        "a b",
    ],
)
def test_unknown_other_and_malformed_ids_get_one_identical_404(
    rig: Rig, api_client: TestClient, task_id: str
) -> None:
    reference = api_client.get("/api/v1/tasks/obl_" + "f" * 32)
    twin = api_client.get(f"/api/v1/tasks/{rig.task_ids['marker']}")
    got = api_client.get(f"/api/v1/tasks/{task_id}")

    assert twin.status_code == 200  # the positive twin
    assert reference.status_code == 404 and got.status_code == 404
    assert got.content == reference.content
    assert dict(got.headers) == dict(reference.headers)
    assert json.loads(got.content)["error"] == {
        "category": "invalid_input",
        "message": "Not found.",
    }


def test_any_state_of_an_own_task_is_served_closed_included(
    rig: Rig, api_client: TestClient
) -> None:
    for key in ("done", "dismissed", "proposed"):
        assert api_client.get(f"/api/v1/tasks/{rig.task_ids[key]}").status_code == 200


def test_minimal_replies_hides_every_untrusted_marker_everywhere_and_keeps_the_keys(
    rig: Rig,
) -> None:
    client = rig.sign_in()
    rig.state["minimal"] = False
    normal = every_response_blob(rig, client)
    shown = {name: any(m.encode() in b for b in normal) for name, m in MARK.items()}
    shapes = {n: set(get_json(client, f"/api/v1/{n}")) for n in ROUTES}
    task_keys = {k: set(get_json(client, f"/api/v1/tasks/{v}")) for k, v in rig.task_ids.items()}
    assert all(shown.values()), shown  # with minimal off every marker is visible, cleaned

    rig.state["minimal"] = True  # read on the next request, not once at start-up
    hidden = every_response_blob(rig, client)
    for name, marker in MARK.items():
        assert not any(marker.encode() in b for b in hidden), f"{name} leaked under minimal"
    assert get_json(client, "/api/v1/me")["minimal_replies"] is True
    assert {n: set(get_json(client, f"/api/v1/{n}")) for n in ROUTES} == shapes
    assert {
        k: set(get_json(client, f"/api/v1/tasks/{v}")) for k, v in rig.task_ids.items()
    } == task_keys
    marker_task = get_json(client, f"/api/v1/tasks/{rig.task_ids['marker']}")
    assert marker_task["evidence"][0]["quote"] is None
    assert get_json(client, "/api/v1/tasks")["tasks"][0]["title"] is None

    rig.state["minimal"] = False
    assert MARK["title"] in client.get("/api/v1/tasks").text


HOSTILE = (
    "<script>alert(1)</script>\u202e\u202d\u2066\u2069 mid\u200b\u200f\u2060\ufeffdle "
    "\U000e0041 tag \x00\x1b[31m red\r\n\u2028 end"
)


def test_a_hostile_title_comes_back_as_a_cleaned_plain_string(rig: Rig) -> None:
    import unicodedata

    task_id = add_task(rig.w, 50, HOSTILE)
    client = rig.sign_in()
    listed = {t["id"]: t for t in get_json(client, "/api/v1/tasks")["tasks"]}
    title = listed[task_id]["title"]

    assert "<script>alert(1)</script>" in title  # inert text: the app renders it as text
    assert not [c for c in title if unicodedata.category(c).startswith("C")]
    assert "\n" not in title and "\r" not in title
    response = client.get("/api/v1/tasks")
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    response.content.decode("utf-8")
    why = get_json(client, f"/api/v1/tasks/{task_id}")["why"]["title"]
    assert not [c for c in why if unicodedata.category(c).startswith("C")]


# --- acceptance 6: sign-in and its failures ------------------------------------------------------

UNAUTH = {
    "schema": 1,
    "error": {"category": "permission_denied", "message": "Sign in with john app."},
}


@pytest.mark.parametrize("name", [*ROUTES, "tasks/obl_x", "tasks/obl_x/trail", "zzz", "session"])
def test_every_api_path_without_a_cookie_is_the_same_401_and_with_one_it_is_not(
    rig: Rig, name: str
) -> None:
    anonymous = rig.client().get(f"/api/v1/{name}")
    signed = rig.sign_in().get(f"/api/v1/{name}")

    assert anonymous.status_code == 401 and anonymous.json() == UNAUTH
    assert signed.status_code != 401  # the positive twin: the cookie is what changes it
    if name in ROUTES:
        assert signed.status_code == 200


@pytest.mark.parametrize(
    "header", ["", "Bearer", "Bearer ", "Bearer " + "A" * 10_000, "Token abc", "Bearer a b"]
)
def test_a_malformed_authorization_header_is_the_same_401(rig: Rig, header: str) -> None:
    response = rig.client().get("/api/v1/me", headers={"Authorization": header})

    assert response.status_code == 401 and response.json() == UNAUTH


BAD_HOSTS = [
    "evil.example:8765",
    "192.168.1.5:8765",
    "127.0.0.1",
    f"127.0.0.1:{PORT + 1}",
    f"localhost.evil.example:{PORT}",
    f"127.0.0.1:{PORT}@evil.example",
    f"[::1]:{PORT}",
    f"localhost.:{PORT}",
]


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_a_wrong_host_is_421_before_anything_else_even_with_a_valid_cookie(
    rig: Rig, host: str
) -> None:
    client = rig.sign_in()
    assert client.get("/api/v1/me").status_code == 200  # the twin
    bad = client.get("/api/v1/me", headers={"Host": host})
    bare = rig.client().get("/api/v1/me", headers={"Host": host})

    assert bad.status_code == 421 and bare.status_code == 421
    assert host not in bad.text and bad.content == bare.content
    assert client.get("/", headers={"Host": host}).status_code == 421
    posted = client.post("/api/v1/session", json={"code": "x"}, headers={"Host": host})
    assert posted.status_code == 421


def test_localhost_with_the_port_is_also_accepted(rig: Rig) -> None:
    client = rig.sign_in()
    assert client.get("/api/v1/me", headers={"Host": f"localhost:{PORT}"}).status_code == 200


def test_a_code_works_once_and_a_reused_code_is_401(rig: Rig) -> None:
    code = rig.logins.mint()
    first = rig.client().post("/api/v1/session", json={"code": code})
    again = rig.client().post("/api/v1/session", json={"code": code})

    assert first.status_code == 200 and again.status_code == 401 and again.json() == UNAUTH
    assert not rig.login_path.exists()


def test_an_expired_code_is_401_with_the_injected_clock(rig: Rig) -> None:
    code = rig.logins.mint()
    rig.w.clock.advance(LOGIN_TTL + timedelta(seconds=1))

    assert rig.client().post("/api/v1/session", json={"code": code}).status_code == 401
    fresh = rig.logins.mint()
    assert rig.client().post("/api/v1/session", json={"code": fresh}).status_code == 200


def test_a_wrong_code_does_not_burn_the_real_one(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()
    assert client.post("/api/v1/session", json={"code": "nope"}).status_code == 401
    assert client.post("/api/v1/session", json={"code": code}).status_code == 200


JSON_HEADERS = {"content-type": "application/json"}


@pytest.mark.parametrize(
    "send",
    [
        lambda c, code: c.post(f"/api/v1/session?code={code}", json={}),
        lambda c, code: c.post(f"/api/v1/session?code={code}", content=b"", headers=JSON_HEADERS),
        lambda c, code: c.post("/api/v1/session", json={"token": code}),
        lambda c, code: c.post("/api/v1/session", json={"code": [code]}),
        lambda c, code: c.post("/api/v1/session", json={"code": 5}),
        lambda c, code: c.post("/api/v1/session", json={"code": None}),
        lambda c, code: c.post("/api/v1/session", json=[code]),
        lambda c, code: c.post("/api/v1/session", content=b"not json", headers=JSON_HEADERS),
        lambda c, code: c.post(
            "/api/v1/session", content=b"{}", headers={**JSON_HEADERS, "X-Code": code}
        ),
    ],
)
def test_a_code_anywhere_but_the_json_body_is_401_and_never_spent(rig: Rig, send: Any) -> None:
    code = rig.logins.mint()
    client = rig.client()
    response = send(client, code)

    assert response.status_code == 401 and response.json() == UNAUTH
    assert code not in response.text and "location" not in response.headers
    assert client.post("/api/v1/session", json={"code": code}).status_code == 200  # still good


def test_a_code_in_the_query_of_a_page_signs_nobody_in(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()

    assert client.get(f"/?code={code}").status_code == 200  # the public shell, no cookie
    assert not client.cookies
    assert client.get(f"/api/v1/me?code={code}").status_code == 401


def test_a_session_from_before_a_restart_is_401(rig: Rig) -> None:
    client = rig.sign_in()
    token = client.headers["Authorization"]
    restarted = create_app(
        deps=rig.deps, logins=rig.logins, sessions=Sessions(rig.w.clock), port=PORT
    )
    fresh = TestClient(restarted, base_url=BASE, raise_server_exceptions=False)

    assert client.get("/api/v1/me").status_code == 200
    assert fresh.get("/api/v1/me", headers={"Authorization": token}).status_code == 401


def test_a_session_idles_out_after_thirty_days_on_the_injected_clock(rig: Rig) -> None:
    client = rig.sign_in()
    rig.w.clock.advance(timedelta(days=29))
    assert client.get("/api/v1/me").status_code == 200
    rig.w.clock.advance(timedelta(days=30, seconds=1))
    assert client.get("/api/v1/me").status_code == 401


def test_the_order_is_host_then_auth_for_every_combination(rig: Rig) -> None:
    good = rig.sign_in()
    token = good.headers["Authorization"]
    expected = {
        ("good", "none", "session"): 401,
        ("good", "none", "api"): 401,
        ("good", "none", "static"): 200,
        ("good", "bad", "api"): 401,
        ("good", "good", "api"): 200,
        ("good", "good", "static"): 200,
        ("bad", "none", "session"): 421,
        ("bad", "none", "api"): 421,
        ("bad", "none", "static"): 421,
        ("bad", "good", "api"): 421,
        ("bad", "good", "static"): 421,
    }
    for (host, credential, target), status in expected.items():
        headers = {"Host": f"127.0.0.1:{PORT}" if host == "good" else "evil.example"}
        if credential == "good":
            headers["Authorization"] = token
        elif credential == "bad":
            headers["Authorization"] = "Bearer zzz"
        client = rig.client()
        if target == "session":
            response = client.post("/api/v1/session", json={"code": "x"}, headers=headers)
        else:
            response = client.get("/api/v1/me" if target == "api" else "/", headers=headers)
        assert response.status_code == status, (host, credential, target)


# --- owner identity comes from the transport, never the request ----------------------------------


def test_no_request_field_can_name_the_owner_or_the_channel(
    rig: Rig, api_client: TestClient
) -> None:
    plain = {n: api_client.get(f"/api/v1/{n}").content for n in ROUTES}
    spoof = {
        "X-Owner": "owner_b",
        "X-Owner-Id": "owner_b",
        "X-Forwarded-For": "10.0.0.9",
        "X-Forwarded-Host": "evil.example",
        "X-Telegram-User-Id": "1",
    }
    query = "?owner=owner_b&owner_id=owner_b&owner_ref=owner_b&channel=telegram"
    for name in ROUTES:
        assert api_client.get(f"/api/v1/{name}{query}", headers=spoof).content == plain[name]
    assert rig.deps.ctx.owner_id == OWNER and rig.deps.ctx.channel is TrustedChannel.CLI


# --- origin and CSRF on the session writes -------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    ["http://evil.example", "null", f"https://127.0.0.1:{PORT}", "http://127.0.0.1:1"],
)
def test_a_foreign_origin_on_the_session_writes_is_403_and_changes_nothing(
    rig: Rig, origin: str
) -> None:
    signed = rig.sign_in()
    code = rig.logins.mint()
    client = rig.client()
    refused = client.post("/api/v1/session", json={"code": code}, headers={"Origin": origin})
    out = client.delete("/api/v1/session", headers={"Origin": origin, **signed.headers})

    assert refused.status_code == 403 and out.status_code == 403
    assert signed.get("/api/v1/me").status_code == 200  # nothing was signed out
    own = client.post("/api/v1/session", json={"code": code}, headers={"Origin": BASE})
    assert own.status_code == 200  # the refusal did not spend the code


def test_a_refused_origin_leaves_the_code_unspent(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()
    bad = client.post("/api/v1/session", json={"code": code}, headers={"Origin": "null"})
    good = client.post("/api/v1/session", json={"code": code}, headers={"Origin": BASE})

    assert bad.status_code == 403 and good.status_code == 200


def test_without_an_origin_a_cross_site_fetch_is_refused_and_same_origin_passes(
    rig: Rig,
) -> None:
    code = rig.logins.mint()
    client = rig.client()
    for site in ("cross-site", "same-site"):
        got = client.post("/api/v1/session", json={"code": code}, headers={"Sec-Fetch-Site": site})
        assert got.status_code == 403
    ok = client.post(
        "/api/v1/session", json={"code": code}, headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert ok.status_code == 200


@pytest.mark.parametrize("kind", ["text/plain", "application/x-www-form-urlencoded", ""])
def test_the_session_post_needs_json(rig: Rig, kind: str) -> None:
    code = rig.logins.mint()
    client = rig.client()
    headers = {"content-type": kind} if kind else {}
    got = client.post("/api/v1/session", content=json.dumps({"code": code}), headers=headers)

    assert got.status_code == 415
    assert client.post("/api/v1/session", json={"code": code}).status_code == 200


# --- no CORS, methods, headers on every response -------------------------------------------------


def test_preflights_and_other_methods_carry_no_cors_headers(
    rig: Rig, api_client: TestClient
) -> None:
    assert not [m for m in rig.app.user_middleware if "cors" in repr(m.cls).lower()]
    preflight = {"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"}
    for client in (api_client, rig.client()):
        for method in ("OPTIONS", "GET", "HEAD", "TRACE", "PUT"):
            response = client.request(method, "/api/v1/me", headers=preflight)
            assert not [h for h in response.headers if h.lower().startswith("access-control-")]
    assert api_client.request("OPTIONS", "/api/v1/me").status_code == 405
    assert api_client.request("TRACE", "/api/v1/me").status_code == 405
    assert api_client.request("HEAD", "/api/v1/me").status_code == 200


def forced_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_: ViewDeps) -> dict[str, object]:
        raise RuntimeError(f"boom {MARK['title']} C:\\secret\\path")

    monkeypatch.setattr(views, "me", boom)


def test_every_kind_of_response_has_the_security_headers_exactly(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, api_client: TestClient
) -> None:
    anonymous = rig.client()
    big = b"x" * 20_000
    cases: list[tuple[str, Any]] = [
        ("200 api", lambda: api_client.get("/api/v1/tasks")),
        (
            "204",
            lambda: rig.client().post("/api/v1/session", json={"code": rig.logins.mint()}),
        ),
        ("401", lambda: anonymous.get("/api/v1/me")),
        ("404 api", lambda: api_client.get("/api/v1/zzz")),
        ("405", lambda: api_client.post("/api/v1/me")),
        ("415", lambda: anonymous.post("/api/v1/session", content=b"x")),
        (
            "413",
            lambda: anonymous.post("/api/v1/session", content=big, headers=JSON_HEADERS),
        ),
        ("421", lambda: anonymous.get("/", headers={"Host": "evil.example"})),
        (
            "403",
            lambda: anonymous.post("/api/v1/session", json={}, headers={"Origin": "null"}),
        ),
        ("static", lambda: anonymous.get("/")),
        ("spa", lambda: anonymous.get("/tasks/abc")),
        ("static 404", lambda: anonymous.get("/assets/missing.js")),
    ]
    for label, send in cases:
        response = send()
        assert response.headers["content-security-policy"] == CSP, label
        assert response.headers["x-frame-options"] == "DENY", label
        assert response.headers["x-content-type-options"] == "nosniff", label
        assert response.headers["referrer-policy"] == "no-referrer", label
        assert not [h for h in response.headers if h.lower().startswith("access-control-")]
        is_api = "/api/" in str(response.request.url)
        assert (response.headers.get("cache-control") == "no-store") is is_api, label
        if is_api and response.content:
            assert response.headers["content-type"] == "application/json; charset=utf-8", label

    forced_failure(monkeypatch)
    crashed = api_client.get("/api/v1/me")
    assert crashed.status_code == 500
    assert crashed.headers["content-security-policy"] == CSP
    assert crashed.headers["cache-control"] == "no-store"
    assert MARK["title"] not in crashed.text and "secret" not in crashed.text
    assert crashed.json()["error"]["category"] == "source_unavailable"


def test_a_failure_before_the_route_is_the_same_fixed_answer(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, api_client: TestClient
) -> None:
    def broken(_: Any) -> bool:
        raise RuntimeError(f"boom {MARK['title']}")

    monkeypatch.setattr(rig.sessions, "valid", broken)
    response = api_client.get("/api/v1/me")

    assert response.status_code == 500 and MARK["title"] not in response.text
    assert response.headers["content-security-policy"] == CSP


def test_a_busy_database_is_a_503_and_not_a_hang_or_an_exception_text(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, api_client: TestClient
) -> None:
    def locked(_: ViewDeps) -> dict[str, object]:
        raise sqlite3.OperationalError(f"database is locked {MARK['title']}")

    monkeypatch.setattr(views, "me", locked)
    response = api_client.get("/api/v1/me")

    assert response.status_code == 503 and MARK["title"] not in response.text
    assert response.json()["error"]["category"] == "source_unavailable"


def test_requests_get_503_while_not_ready_after_the_host_check(rig: Rig) -> None:
    flag = {"ready": False}
    app = create_app(
        deps=rig.deps,
        logins=rig.logins,
        sessions=rig.sessions,
        port=PORT,
        ready=lambda: flag["ready"],
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    starting = client.get("/api/v1/me")
    wrong_host = client.get("/api/v1/me", headers={"Host": "evil.example"})
    page = client.get("/")
    flag["ready"] = True

    assert starting.status_code == 503 and wrong_host.status_code == 421
    assert page.status_code == 200
    assert starting.headers["content-security-policy"] == CSP
    assert client.get("/api/v1/me").status_code == 401  # ready: now authentication decides


# --- errors never echo input; bodies are capped --------------------------------------------------

ECHO = "zqecho"


@pytest.mark.parametrize(
    "send",
    [
        lambda c: c.post("/api/v1/session", content=f"{{{ECHO}".encode(), headers=JSON_HEADERS),
        lambda c: c.post("/api/v1/session", json=[ECHO]),
        lambda c: c.post(
            "/api/v1/session", content=b"\xff\xfe" + ECHO.encode(), headers=JSON_HEADERS
        ),
        lambda c: c.post("/api/v1/session", json={"code": ECHO * 5000}),
        lambda c: c.get(f"/api/v1/{ECHO}"),
        lambda c: c.get(f"/{ECHO}/x"),
        lambda c: c.get("/api/v1/me", headers={"X-Big": ECHO * 3000}),
    ],
)
def test_no_error_echoes_what_was_sent(rig: Rig, send: Any) -> None:
    response = send(rig.client())

    assert ECHO not in response.text
    assert response.status_code in {200, 400, 401, 404, 405, 413, 415}
    if response.status_code >= 400 and response.headers.get("content-type", "").startswith(
        "application/json"
    ):
        body = response.json()
        assert body["schema"] == 1
        assert body["error"]["category"] in {"invalid_input", "permission_denied"}


def test_a_big_body_is_413_without_being_read_in_full(rig: Rig) -> None:
    client = rig.client()
    big = client.post("/api/v1/session", content=b"x" * 1_000_000, headers=JSON_HEADERS)
    small = client.post("/api/v1/session", json={"code": "nope"})

    assert big.status_code == 413 and small.status_code == 401
    assert big.json()["error"]["message"] == "That request is too large."
    assert client.get("/api/v1/me", headers={"content-length": "17000"}).status_code == 413


# --- the static files ----------------------------------------------------------------------------

SHELL = "<!doctype html><title>shell</title>"


@pytest.fixture
def static_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Rig, Path]]:
    root = tmp_path / "web" / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(SHELL, encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (root / "assets" / "app.css").write_text("a{}", encoding="utf-8")
    (root / "assets" / "f.woff2").write_bytes(b"wOF2")
    (root / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (root / ".env").write_text("SECRET-OUTSIDE-dotfile", encoding="utf-8")
    (root / "assets" / "app.js.map").write_text("SECRET-OUTSIDE-map", encoding="utf-8")
    (root.parent / "secret.txt").write_text("SECRET-OUTSIDE", encoding="utf-8")
    evil = root.parent / "static-evil"
    evil.mkdir()
    (evil / "x.txt").write_text("SECRET-OUTSIDE-sibling", encoding="utf-8")
    with contextlib.suppress(OSError):  # Windows without the privilege to make a symlink
        (root / "link.txt").symlink_to(root.parent / "secret.txt")
    made = build_rig(tmp_path, monkeypatch, static_dir=root)
    yield made, root
    made.w.store.close()


TRAVERSAL = [
    "/../secret.txt",
    "/%2e%2e/secret.txt",
    "/..%2fsecret.txt",
    "/assets/../../secret.txt",
    "/assets/%2e%2e/%2e%2e/secret.txt",
    "/..\\secret.txt",
    "/%5c..%5csecret.txt",
    "/C:/Windows/win.ini",
    "//server/share",
    "/assets/app.js%00.png",
    "/assets/app.js::$DATA",
    "/CON",
    "/nul",
    "/assets/aux.js",
    "/assets/app.js.",
    "/assets/app.js%20",
    "/static-evil/x.txt",
    "/../static-evil/x.txt",
    "/link.txt",
    "/.env",
    "/assets/app.js.map",
    "/" + "a" * 5000,
]


@pytest.mark.parametrize("path", TRAVERSAL)
def test_no_path_reaches_a_file_outside_the_build(static_rig: tuple[Rig, Path], path: str) -> None:
    rig, _ = static_rig
    client = rig.client()
    assert client.get("/assets/app.js").text == "console.log(1)"  # the twin: files are served
    response = client.get(path)

    assert "SECRET-OUTSIDE" not in response.text
    assert response.status_code in {200, 404}
    if response.status_code == 200:
        assert response.text == SHELL  # the shell, nothing else


def test_static_files_have_a_fixed_type_and_the_shell_serves_client_routes(
    static_rig: tuple[Rig, Path],
) -> None:
    client = static_rig[0].client()
    types = {
        "/assets/app.js": "text/javascript; charset=utf-8",
        "/assets/app.css": "text/css; charset=utf-8",
        "/assets/f.woff2": "font/woff2",
        "/logo.svg": "image/svg+xml",
        "/": "text/html; charset=utf-8",
        "/tasks/obl_abc": "text/html; charset=utf-8",
        "/assets": "text/html; charset=utf-8",
        "/assets/": "text/html; charset=utf-8",
    }
    for path, kind in types.items():
        response = client.get(path)
        assert response.status_code == 200 and response.headers["content-type"] == kind, path
    assert client.get("/assets/missing.js").status_code == 404  # never the shell as a script
    assert client.get("/assets/").text == SHELL  # no listing
    assert client.head("/assets/app.js").status_code == 200
    assert client.get("/api/v1/nope").headers["content-type"].startswith("application/json")
    assert client.get("/api").headers["content-type"].startswith("application/json")
    assert client.get("/api/").status_code == 401  # no cookie: not even route existence


def test_the_real_build_is_served_with_the_right_types_and_no_cookie(rig: Rig) -> None:
    client = rig.client()
    served = 0
    kinds = {
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".svg": "image/svg+xml",
        ".html": "text/html; charset=utf-8",
        ".png": "image/png",
        ".webmanifest": "application/manifest+json",
    }
    for path in sorted(STATIC_DIR.rglob("*")):
        if not path.is_file():
            continue
        relative = "/" + path.relative_to(STATIC_DIR).as_posix()
        response = client.get(relative)
        assert response.status_code == 200, relative
        assert response.headers["content-type"] == kinds[path.suffix], relative
        served += 1
    assert served > 10  # the build is 16 files since the unused Hyaline SVGs were dropped


# --- read-only: no writer, no model, no stalled loop ---------------------------------------------


def table_digest(path: Path) -> str:
    """A hash of every row of every table, read through a separate read-only connection."""
    digest = hashlib.sha256()
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        names = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY 1")
        ]
        for name in names:
            digest.update(name.encode())
            rows = sorted(repr(row) for row in conn.execute(f'SELECT * FROM "{name}"'))  # noqa: S608 - names from sqlite_master
            digest.update("".join(rows).encode())
    finally:
        conn.close()
    return digest.hexdigest()


def sweep(rig: Rig, client: TestClient) -> list[int]:
    codes = [client.get(f"/api/v1/{n}").status_code for n in ROUTES]
    codes += [client.get(f"/api/v1/tasks/{t}").status_code for t in rig.task_ids.values()]
    for refused in (
        lambda: rig.client().get("/api/v1/me"),
        lambda: client.get("/api/v1/tasks/obl_nope"),
        lambda: client.get("/api/v1/me", headers={"Host": "evil.example"}),
    ):
        codes.append(refused().status_code)
    return codes


def test_a_full_sweep_writes_nothing_opens_no_writer_and_builds_no_model(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic_ai import Agent, models

    from pa.db.connection import Writer

    client = rig.sign_in()
    before = table_digest(rig.tmp / "pa.db")

    def no_writer(*_: Any, **__: Any) -> Any:
        raise AssertionError("a read opened a writer transaction")

    def no_agent(*_: Any, **__: Any) -> Any:
        raise AssertionError("a read built an agent")

    monkeypatch.setattr(Writer, "transaction", no_writer)
    monkeypatch.setattr(Agent, "__init__", no_agent)
    codes = sweep(rig, client)

    assert codes == [200] * (len(ROUTES) + len(rig.task_ids)) + [401, 404, 421]
    assert models.ALLOW_MODEL_REQUESTS is False
    monkeypatch.undo()
    assert table_digest(rig.tmp / "pa.db") == before


def test_a_reader_is_not_blocked_by_a_held_write_transaction_and_sees_the_commit(
    rig: Rig, api_client: TestClient
) -> None:
    holder = sqlite3.connect(rig.tmp / "pa.db", timeout=5, isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        codes = [api_client.get(f"/api/v1/{n}").status_code for n in ROUTES]
        elapsed = time.monotonic() - started
        holder.execute(
            "UPDATE obligations SET title = 'Committed while read' WHERE obligation_id = ?",
            (rig.task_ids["proposed"],),
        )
        holder.execute("COMMIT")
    finally:
        holder.close()

    assert codes == [200] * len(ROUTES) and elapsed < 5
    titles = [t["title"] for t in get_json(api_client, "/api/v1/tasks")["tasks"]]
    assert "Committed while read" in titles


def test_many_readers_beside_a_writer_never_fail_with_a_locked_database(
    rig: Rig, api_client: TestClient
) -> None:
    stop = threading.Event()
    failed: list[int] = []
    writes = 0

    def write() -> None:
        nonlocal writes
        while not stop.is_set():
            with rig.w.store.writer.transaction() as conn:
                conn.execute("UPDATE obligations SET updated_at = updated_at")
            writes += 1

    def read() -> None:
        client = rig.client()
        client.headers["Authorization"] = api_client.headers["Authorization"]
        for _ in range(15):
            code = client.get("/api/v1/tasks").status_code
            if code not in (200, 503):
                failed.append(code)

    writer = threading.Thread(target=write)
    readers = [threading.Thread(target=read) for _ in range(4)]
    writer.start()
    for t in readers:
        t.start()
    for t in readers:
        t.join()
    stop.set()
    writer.join()

    assert failed == [] and writes > 0


def test_a_retained_message_whose_text_was_dropped_shows_no_quote(
    rig: Rig, api_client: TestClient
) -> None:
    marker = rig.task_ids["marker"]
    before = get_json(api_client, f"/api/v1/tasks/{marker}")["evidence"][0]
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "DELETE FROM source_bodies WHERE content_hash = ?",
            (content_hash(f"{MARK['quote']} vamos a Lisboa no Natal?"),),
        )
    after = get_json(api_client, f"/api/v1/tasks/{marker}")

    assert before["quote"] and before["dropped"] is False
    assert after["evidence"][0]["quote"] is None and after["evidence"][0]["dropped"] is True
    assert MARK["quote"] not in json.dumps(after)


# --- nothing secret in any response --------------------------------------------------------------


def secret_needles(rig: Rig, client: TestClient, code: str) -> dict[str, str]:
    return {
        "nonce": NONCE,
        "nonce tail": NONCE_TAIL,
        "approve line": "Approve:",
        "approve command": "/approve",
        "token": client.headers["Authorization"].removeprefix("Bearer "),
        "login code": code,
    }


@pytest.mark.parametrize("minimal", [False, True])
def test_no_response_body_or_header_holds_a_nonce_a_line_a_cookie_or_a_code(
    rig: Rig, minimal: bool
) -> None:
    code = rig.logins.mint()
    client = rig.client()
    login = client.post("/api/v1/session", json={"code": code})
    client.headers["Authorization"] = f"Bearer {login.json()['token']}"
    needles = secret_needles(rig, client, code)
    rig.state["minimal"] = minimal
    assert login.status_code == 200
    fixture_text = json.dumps([rig.task_ids, rig.action_id]) + str(rig.w.obligation_id)
    assert NONCE_TAIL not in fixture_text  # the tail cannot collide with an ID by chance
    for kind in ("confirmed", "known_not_sent", "unknown"):
        with rig.w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE actions SET state = ? WHERE action_id = ?"
                " AND state = 'awaiting_approval' AND 0",
                (kind, rig.action_id),
            )

    blobs = every_response_blob(rig, client)
    body_blob = b"\n".join(blobs)

    assert leaks(blobs, {k: v for k, v in needles.items() if k != "token"}) == []
    assert needles["token"].encode() not in body_blob  # the token is only ever a request header
    assert b"line_available" in body_blob  # the boolean is there; the line itself is not


def test_the_scanner_catches_a_leak_so_the_check_is_not_vacuous(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()
    token = client.post("/api/v1/session", json={"code": code}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    needles = secret_needles(rig, client, code)
    leaking = [b"preview: " + rig.approve_text.encode()]

    assert {"nonce", "nonce tail", "approve line", "approve command"} <= set(
        leaks(leaking, needles)
    )
    assert "login code" in leaks([f"url?x={code}".encode()], needles)


def test_every_action_outcome_reaches_the_task_page_without_a_secret(
    rig: Rig, api_client: TestClient
) -> None:
    obligation = str(rig.w.obligation_id)
    for index, state in enumerate(("confirmed", "known_not_sent", "unknown")):
        payload = d6.notice_payload(rig.w, f"Outcome {state}", pinned=True)
        proposed = rig.w.actions.propose(
            rig.w.ctx, payload, intent_key=f"outcome:{index}", now=rig.w.clock.now()
        )
        with rig.w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE actions SET state = ? WHERE action_id = ?",
                (state, proposed.proposal.action_id),
            )
    page = get_json(api_client, f"/api/v1/tasks/{obligation}")

    outcomes = {a["state"]: (a["outcome"], a["receipt"]) for a in page["actions"]}
    assert outcomes["confirmed"] == ("confirmed", "read back from the provider")
    assert outcomes["known_not_sent"][0] == "known_not_sent"
    assert outcomes["unknown"][0] == "unknown"
    assert leaks([json.dumps(page).encode()], {"nonce": NONCE, "tail": NONCE_TAIL}) == []


def server_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """The records the server side wrote. The test client's own `httpx` and `httpcore` loggers
    print every URL it requests; they are the caller's, not the server's."""
    own = ("uvicorn", "starlette", "pa", "anyio", "asyncio")
    return [r for r in caplog.records if r.name.split(".")[0] in own or r.name == "zqcontrol"]


# --- logs ----------------------------------------------------------------------------------------


def test_no_code_cookie_title_quote_or_body_reaches_a_log_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in (
        "",
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "starlette",
        "anyio",
        "httpx",
        "asyncio",
    ):
        logging.getLogger(name).setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    code = rig.logins.mint()
    client = rig.client()
    token = client.post("/api/v1/session", json={"code": code}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    client.post("/api/v1/session", json={"code": "zqbody" + code[:4]})
    client.post("/api/v1/session", content=b"zqbody not json", headers=JSON_HEADERS)
    client.post(
        "/api/v1/session", json={"code": code}, headers={"Origin": "http://zqorigin.example"}
    )
    for path in (
        f"/api/v1/tasks/{MARK['title']}?x={MARK['quote']}",
        f"/api/v1/{MARK['note']}",
        "/api/v1/tasks",
        f"/api/v1/tasks/{rig.task_ids['marker']}",
        "/api/v1/inbox",
        "/api/v1/memory",
        f"/{MARK['skill']}?c={code}",
    ):
        client.get(path)
    forced_failure(monkeypatch)
    client.get("/api/v1/me")
    logging.getLogger("zqcontrol").info("zqcontrol-line")  # the positive control

    text = "\n".join(f"{r.getMessage()} {r.args} {r.exc_text}" for r in server_records(caplog))
    assert "zqcontrol-line" in text
    for name, secret in {
        "code": code,
        "token": token,
        **MARK,
        "body": "zqbody",
        "origin": "zqorigin",
    }.items():
        assert secret not in text, f"{name} reached a log record"
    assert any("a read failed" in r.getMessage() for r in server_records(caplog))  # type only


# --- real uvicorn: wire, signals, port, stop -----------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def squat(port: int) -> socket.socket:
    """A listener that holds `port` exclusively (on Windows a plain bind would let uvicorn share
    it and the test would never see "in use")."""
    sock = socket.socket()
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # pyright: ignore[reportAttributeAccessIssue]
    sock.bind(("127.0.0.1", port))
    sock.listen()
    return sock


def can_bind(port: int) -> bool:
    sock = socket.socket()
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # pyright: ignore[reportAttributeAccessIssue]
        sock.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        sock.close()
    return True


async def wait_listening(port: int) -> None:
    for _ in range(100):
        try:
            async with await anyio.connect_tcp("127.0.0.1", port):
                return
        except OSError:
            await anyio.sleep(0.05)
    raise AssertionError("the server never listened")


@dataclass
class Live:
    port: int
    reports: list[str | None]
    stop: anyio.Event
    rig: Rig


def live_app(rig: Rig, port: int) -> Starlette:
    return create_app(deps=rig.deps, logins=rig.logins, sessions=rig.sessions, port=port)


async def run_live(
    rig: Rig, scenario: Any, *, grace: float = 2.0, port: int | None = None
) -> list[str | None]:
    port = port or free_port()
    live = Live(port, [], anyio.Event(), rig)
    async with anyio.create_task_group() as tg:

        async def serve() -> None:
            await serve_app(
                live_app(rig, port),
                port=port,
                shutdown_grace_s=grace,
                stop=live.stop,
                report=live.reports.append,
            )

        tg.start_soon(serve)
        try:
            await wait_listening(port)
            await scenario(live)
        finally:
            live.stop.set()
    return live.reports


def handlers() -> dict[str, Any]:
    names = ["SIGINT", "SIGTERM", "SIGBREAK"]
    return {n: signal.getsignal(getattr(signal, n)) for n in names if hasattr(signal, n)}


@pytest.mark.anyio
async def test_the_real_server_leaves_signals_the_loop_and_the_policy_alone(rig: Rig) -> None:
    import asyncio

    before, loop, policy = (
        handlers(),
        asyncio.get_running_loop(),
        type(asyncio.get_event_loop_policy()),
    )
    during: dict[str, Any] = {}

    async def scenario(live: Live) -> None:
        during.update(handlers())
        async with httpx.AsyncClient() as http:
            assert (await http.get(f"http://127.0.0.1:{live.port}/")).status_code == 200

    try:
        await run_live(rig, scenario)
        after = handlers()
    finally:
        for name, handler in before.items():
            signal.signal(getattr(signal, name), handler)

    assert during == before and after == before
    assert asyncio.get_running_loop() is loop
    assert type(asyncio.get_event_loop_policy()) is policy


@pytest.mark.anyio
async def test_the_wire_headers_the_listener_and_a_raw_absolute_request(rig: Rig) -> None:
    async def scenario(live: Live) -> None:
        base = f"http://127.0.0.1:{live.port}"
        async with httpx.AsyncClient() as http:
            page = await http.get(base + "/")
            denied = await http.get(base + "/api/v1/me")
        for response in (page, denied):
            assert response.headers["content-security-policy"] == CSP
            assert "server" not in response.headers  # uvicorn's name and version stay home
        assert denied.status_code == 401 and denied.json() == UNAUTH
        # nothing listens on the IPv6 loopback or on a second socket
        with pytest.raises(OSError):
            socket.create_connection(("::1", live.port), timeout=1)

        async def raw(request: bytes) -> bytes:
            async with await anyio.connect_tcp("127.0.0.1", live.port) as stream:
                await stream.send(request)
                with anyio.fail_after(5):
                    return await stream.receive(65536)

        absolute = await raw(
            b"GET http://evil.example/api/v1/me HTTP/1.1\r\nHost: evil.example\r\n\r\n"
        )
        assert absolute.startswith(b"HTTP/1.1 421")
        traversal = await raw(
            f"GET /../secret.txt HTTP/1.1\r\nHost: 127.0.0.1:{live.port}\r\n\r\n".encode()
        )
        assert b"SECRET" not in traversal

    await run_live(rig, scenario)


@pytest.mark.anyio
async def test_stop_closes_the_port_and_a_cancelled_server_does_too(
    rig: Rig, recwarn: pytest.WarningsRecorder
) -> None:
    port = free_port()
    reports = await run_live(rig, lambda live: anyio.sleep(0.1), port=port)
    assert can_bind(port) and reports.count(None) == 1  # listening was announced once

    port = free_port()
    started = time.monotonic()
    async with anyio.create_task_group() as tg:

        async def serve() -> None:
            await serve_app(
                live_app(rig, port),
                port=port,
                shutdown_grace_s=2.0,
                stop=anyio.Event(),
                report=lambda _: None,
            )

        tg.start_soon(serve)
        await wait_listening(port)
        started = time.monotonic()
        tg.cancel_scope.cancel()
    assert time.monotonic() - started < 5
    assert can_bind(port)
    assert not [
        w for w in recwarn if "never awaited" in str(w.message) or "destroyed" in str(w.message)
    ]


@pytest.mark.anyio
async def test_a_taken_port_is_a_report_not_an_exception(rig: Rig) -> None:
    port = free_port()
    sock = squat(port)
    try:
        reports: list[str | None] = []
        await serve_app(
            live_app(rig, port),
            port=port,
            shutdown_grace_s=1.0,
            stop=anyio.Event(),
            report=reports.append,
        )
    finally:
        sock.close()

    assert reports == [f"port {port} in use"]
    assert can_bind(port)  # the squatter let go and we hold nothing


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [RuntimeError("boom"), SystemExit(3)])
async def test_a_server_that_dies_is_reported_and_never_ends_the_caller(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    async def dies(self: Any, sockets: Any = None) -> None:
        raise failure

    monkeypatch.setattr(server._SupervisedServer, "serve", dies)
    port = free_port()
    reports: list[str | None] = []
    await serve_app(
        live_app(rig, port),
        port=port,
        shutdown_grace_s=1.0,
        stop=anyio.Event(),
        report=reports.append,
    )

    assert len(reports) == 1 and reports[0] is not None
    assert can_bind(port)


@pytest.mark.anyio
async def test_a_slow_read_and_an_idle_connection_do_not_hold_the_stop_or_the_loop(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(deps: ViewDeps) -> dict[str, object]:
        release.wait(5)
        return {"schema": 1}

    monkeypatch.setattr(views, "me", slow)
    ticks = 0
    cookie = rig.sign_in().headers["Authorization"]
    box: dict[str, float] = {}

    async def scenario(live: Live) -> None:
        nonlocal ticks
        base = f"http://127.0.0.1:{live.port}"
        async with httpx.AsyncClient(headers={"Authorization": cookie}) as http:
            quick = await http.get(base + "/api/v1/sources")  # keep-alive stays open afterwards
            assert quick.status_code == 200
            async with anyio.create_task_group() as inner:

                async def slow_request() -> None:
                    await http.get(base + "/api/v1/me", timeout=10)

                inner.start_soon(slow_request)
                for _ in range(20):  # the loop keeps ticking while a worker thread is stuck
                    await anyio.sleep(0.02)
                    ticks += 1
                release.set()
        box["start"] = time.monotonic()

    started = time.monotonic()
    await run_live(rig, scenario, grace=2.0)
    box["took"] = time.monotonic() - box["start"]

    assert ticks == 20 and started > 0
    assert box["took"] < 4  # inside the grace plus a small bound, idle keep-alive included


@pytest.mark.anyio
async def test_a_request_in_flight_when_stop_comes_is_finished_or_cut_inside_the_grace(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(deps: ViewDeps) -> dict[str, object]:
        release.wait(0.5)
        return {"schema": 1}

    monkeypatch.setattr(views, "me", slow)
    cookie = rig.sign_in().headers["Authorization"]
    outcome: dict[str, Any] = {}

    async def scenario(live: Live) -> None:
        async with httpx.AsyncClient(headers={"Authorization": cookie}) as http:

            async def call() -> None:
                try:
                    outcome["status"] = (
                        await http.get(f"http://127.0.0.1:{live.port}/api/v1/me", timeout=10)
                    ).status_code
                except httpx.HTTPError:
                    outcome["status"] = "cut"

            async with anyio.create_task_group() as inner:
                inner.start_soon(call)
                await anyio.sleep(0.1)
                live.stop.set()

    started = time.monotonic()
    await run_live(rig, scenario, grace=1.0)

    assert time.monotonic() - started < 4
    assert outcome["status"] in {200, "cut"}


def test_the_uvicorn_facts_the_code_relies_on_are_pinned() -> None:
    import inspect

    import uvicorn

    config = inspect.signature(uvicorn.Config.__init__).parameters
    for option in (
        "host",
        "loop",
        "ws",
        "lifespan",
        "log_config",
        "access_log",
        "proxy_headers",
        "server_header",
        "timeout_keep_alive",
        "timeout_graceful_shutdown",
        "interface",
    ):
        assert option in config, f"uvicorn.Config lost `{option}`"
    assert list(inspect.signature(uvicorn.Server.serve).parameters) == ["self", "sockets"]
    assert hasattr(uvicorn.Server, "capture_signals")  # the name the override replaces
    assert not hasattr(uvicorn.Server, "install_signal_handlers")
    assert server._SupervisedServer.capture_signals is not uvicorn.Server.capture_signals


def test_the_config_the_supervisor_builds_is_loopback_quiet_and_untrusting() -> None:
    config = server.server_config(lambda *a: None, 51111, 10.0)  # type: ignore[arg-type,return-value]

    assert config.host == "127.0.0.1" == server.HOST
    assert config.access_log is False and config.log_config is None
    assert config.proxy_headers is False and config.server_header is False
    assert config.uds is None and config.fd is None
    assert config.lifespan == "off" and config.loop == "none" and config.ws == "none"
    assert config.timeout_graceful_shutdown is not None and config.timeout_graceful_shutdown <= 10
    assert config.workers in (None, 1) and config.reload is False


def test_the_loopback_socket_is_one_ipv4_socket() -> None:
    sock = server.bind_loopback(free_port())
    try:
        assert sock.getsockname()[0] == "127.0.0.1" and sock.family is socket.AF_INET
    finally:
        sock.close()


def test_the_port_setting_has_a_range_and_the_switch_parses() -> None:
    for bad in (0, 1023, 65536, -1, "abc", "8765/evil"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, app_port=bad)  # pyright: ignore[reportCallIssue,reportArgumentType]
    assert Settings(_env_file=None, app_port=1024).app_port == 1024  # pyright: ignore[reportCallIssue]
    assert Settings(_env_file=None, app_port=65535).app_port == 65535  # pyright: ignore[reportCallIssue]
    assert Settings(_env_file=None).app_port == 8765  # pyright: ignore[reportCallIssue]
    for text in ("false", "0", "False", "no"):
        assert Settings(_env_file=None, app_enabled=text).app_enabled is False  # pyright: ignore[reportCallIssue,reportArgumentType]


@pytest.mark.anyio
async def test_the_real_server_logs_no_request_path_or_query(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).setLevel(logging.DEBUG)

    async def scenario(live: Live) -> None:
        async with httpx.AsyncClient() as http:
            await http.get(
                f"http://127.0.0.1:{live.port}/api/v1/tasks/{MARK['title']}?x={MARK['quote']}"
            )
            await http.get(f"http://127.0.0.1:{live.port}/{MARK['note']}/page?y={MARK['skill']}")

    await run_live(rig, scenario)
    text = "\n".join(f"{r.name} {r.getMessage()} {r.args}" for r in server_records(caplog))

    assert not [m for m in (MARK["title"], MARK["quote"], MARK["note"], MARK["skill"]) if m in text]
    assert "uvicorn.access" not in text


# --- the supervisor starts and stops the server ----------------------------------------------


def supervisor_rig(tmp: Path, **overrides: Any) -> Any:
    from tests.integration.test_run_supervisor import make_rig, seed

    seed(tmp / "pa.db")
    overrides.setdefault("app_enabled", True)  # the suite default is off (tests/conftest.py)
    return make_rig(tmp, **overrides)


async def started(sup: Any, port: int) -> None:
    await sup.started.wait()
    await wait_listening(port)


async def get_status(port: int, path: str = "/") -> int:
    async with httpx.AsyncClient() as http:
        return (await http.get(f"http://127.0.0.1:{port}{path}")).status_code


@pytest.mark.anyio
async def test_the_supervisor_serves_the_app_when_enabled_and_frees_the_port_on_stop(
    tmp_path: Path,
) -> None:
    from tests.integration.test_run_supervisor import running

    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port)
    sup = rig.supervisor()
    assert can_bind(port)  # building the supervisor opens no socket
    async with running(sup):
        await started(sup, port)
        assert await get_status(port) == 200
        assert await get_status(port, "/api/v1/me") == 401  # signed out: the guard is on
        assert not [line for line in sup.health.status_lines() if line.startswith("app:")]
    assert can_bind(port)  # a stop closed it inside the grace period


@pytest.mark.anyio
async def test_the_app_is_not_started_when_it_is_switched_off(tmp_path: Path) -> None:
    from tests.integration.test_run_supervisor import running

    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port, app_enabled=False)
    sup = rig.supervisor()
    async with running(sup):
        await sup.started.wait()
        await anyio.sleep(0.3)
        assert can_bind(port)  # nothing listens, so the port is free to take
        assert "app: off (PA_APP_ENABLED=false)" in sup.health.status_lines()


@pytest.mark.anyio
async def test_a_port_in_use_is_a_health_line_and_the_other_loops_keep_running(
    tmp_path: Path,
) -> None:
    from tests.integration.test_run_supervisor import running

    port = free_port()
    sock = squat(port)
    try:
        rig = supervisor_rig(tmp_path, app_port=port)
        sup = rig.supervisor()
        async with running(sup):
            for _ in range(100):
                if f"app: port {port} in use" in sup.health.status_lines():
                    break
                await anyio.sleep(0.05)
            assert f"app: port {port} in use" in sup.health.status_lines()
            await rig.vt.run_for(timedelta(minutes=10))  # the sync, outbox and prune loops run on
            assert not sup.health.failing("heartbeat") and sup.store is not None
            assert [r for r in sup.health.status_lines() if "failing" in r] == []
    finally:
        sock.close()


@pytest.mark.anyio
async def test_a_stop_request_ends_the_server_task_through_the_supervisors_own_path(
    tmp_path: Path,
) -> None:
    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port)
    sup = rig.supervisor()
    started_at = time.monotonic()
    async with anyio.create_task_group() as tg:
        tg.start_soon(sup.run)
        await started(sup, port)
        started_at = time.monotonic()
        sup.request_stop()
    assert time.monotonic() - started_at < 5 and can_bind(port)


# --- `john app` ----------------------------------------------------------------------------


def app_args(**changes: Any) -> Any:
    import argparse

    return argparse.Namespace(**{"no_open": True, "db": None, **changes})


def app_settings(tmp: Path, port: int = 51999, **overrides: Any) -> Settings:
    return settings_for(tmp, app_port=port, **overrides)


def run_command(tmp: Path, clock: Any, **kwargs: Any) -> tuple[int, list[str]]:
    from pa.app import run_app_command

    lines: list[str] = []
    args = kwargs.pop("args", app_args())
    settings = kwargs.pop("settings", app_settings(tmp))
    if kwargs.pop("listening", True):  # `john run` has bound its socket and said so
        write_listening(tmp, port=settings.app_port)
    code = run_app_command(
        args,
        settings,
        say=lines.append,
        held=kwargs.pop("held", lambda _: True),
        clock=clock,
        **kwargs,
    )
    return code, lines


def test_john_app_without_a_running_instance_says_so_and_mints_nothing(
    tmp_path: Path, rig: Rig
) -> None:
    code, lines = run_command(tmp_path, rig.w.clock, held=lambda _: False, listening=False)

    assert code == 1 and len(lines) == 1 and "john run" in lines[0]
    assert not rig.login_path.exists() and not (tmp_path / "data" / "app").exists()


def test_john_app_with_the_app_switched_off_says_how_to_turn_it_on(
    tmp_path: Path, rig: Rig
) -> None:
    code, lines = run_command(
        tmp_path, rig.w.clock, settings=app_settings(tmp_path, app_enabled=False), listening=False
    )

    assert code == 1 and len(lines) == 1 and "PA_APP_ENABLED=true" in lines[0]
    assert not (tmp_path / "data" / "app").exists()


def test_the_printed_link_holds_a_code_the_server_accepts_once(tmp_path: Path, rig: Rig) -> None:
    port = 51999
    code, lines = run_command(tmp_path, rig.w.clock)
    text = "\n".join(lines)
    (url,) = [line for line in text.splitlines() if line.startswith("http://")]
    prefix = f"http://127.0.0.1:{port}/#login="
    secret = url.removeprefix(prefix)

    assert code == 0 and url.startswith(prefix) and "?" not in url and "localhost" not in url
    assert text.count(secret) == 1  # the code is in the link and nowhere else
    login = tmp_path / "data" / "app" / "login.json"
    app = create_app(
        deps=rig.deps,
        logins=LoginCodes(login, rig.w.clock),
        sessions=Sessions(rig.w.clock),
        port=port,
    )
    client = TestClient(app, base_url=f"http://127.0.0.1:{port}", raise_server_exceptions=False)
    first = client.post("/api/v1/session", json={"code": secret})
    second = client.post("/api/v1/session", json={"code": secret})
    assert (first.status_code, second.status_code) == (200, 401)
    assert not list((tmp_path / "data").rglob("*.db"))  # no database was opened or created


def test_a_second_run_replaces_the_first_link(tmp_path: Path, rig: Rig) -> None:
    _, first = run_command(tmp_path, rig.w.clock)
    _, second = run_command(tmp_path, rig.w.clock)
    old = first[-1].split("#login=")[1].strip()
    new = second[-1].split("#login=")[1].strip()
    logins = LoginCodes(tmp_path / "data" / "app" / "login.json", rig.w.clock)

    assert logins.redeem(old) is False and logins.redeem(new) is True


def test_a_window_is_opened_with_the_link_and_the_output_does_not_repeat_the_code(
    tmp_path: Path, rig: Rig
) -> None:
    opened: list[str] = []

    def opener(url: str) -> bool:
        opened.append(url)
        return True

    code, lines = run_command(
        tmp_path, rig.w.clock, args=app_args(no_open=False), open_window=opener
    )

    (url,) = opened
    assert code == 0 and url.startswith("http://127.0.0.1:51999/#login=")
    assert url.split("#login=")[1] not in "\n".join(lines)


def test_when_nothing_can_be_opened_the_link_is_printed_and_the_exit_is_zero(
    tmp_path: Path, rig: Rig
) -> None:
    code, lines = run_command(
        tmp_path, rig.w.clock, args=app_args(no_open=False), open_window=lambda _: False
    )

    assert code == 0 and any(
        line.startswith("http://127.0.0.1:") for line in "".join(lines).splitlines()
    )


def test_a_failed_write_prints_a_fixed_sentence_and_never_the_code(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: LoginCodes) -> str:
        raise OSError("disk full: zqsecret-code")

    monkeypatch.setattr(LoginCodes, "mint", broken)
    code, lines = run_command(tmp_path, rig.w.clock)

    assert code == 1 and len(lines) == 1 and "zqsecret" not in lines[0]


def test_app_json_prints_the_link_and_never_opens_a_window(tmp_path: Path, rig: Rig) -> None:
    opened: list[str] = []

    def opener(url: str) -> bool:
        opened.append(url)
        return True

    code, lines = run_command(
        tmp_path, rig.w.clock, args=app_args(no_open=False, json=True), open_window=opener
    )

    (line,) = lines
    doc = json.loads(line)
    secret = doc["url"].split("#login=")[1]
    assert code == 0 and not opened
    assert doc == {
        "schema": 1,
        "url": f"http://127.0.0.1:51999/#login={secret}",
        "expires_in_seconds": 120,
    }
    assert line.count(secret) == 1


def test_app_json_reports_not_running(tmp_path: Path, rig: Rig) -> None:
    code, lines = run_command(
        tmp_path, rig.w.clock, args=app_args(json=True), held=lambda _: False, listening=False
    )

    assert code == 1 and [json.loads(x) for x in lines] == [{"schema": 1, "error": "not_running"}]


def test_app_json_reports_app_off(tmp_path: Path, rig: Rig) -> None:
    code, lines = run_command(
        tmp_path,
        rig.w.clock,
        args=app_args(json=True),
        settings=app_settings(tmp_path, app_enabled=False),
        listening=False,
    )

    assert code == 1 and [json.loads(x) for x in lines] == [{"schema": 1, "error": "app_off"}]


def test_app_json_reports_write_failed(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: LoginCodes) -> str:
        raise OSError("disk full: zqsecret-code")

    monkeypatch.setattr(LoginCodes, "mint", broken)
    code, lines = run_command(tmp_path, rig.w.clock, args=app_args(json=True))

    assert code == 1 and [json.loads(x) for x in lines] == [{"schema": 1, "error": "write_failed"}]
    assert "zqsecret" not in lines[0]


def test_edge_comes_from_its_standard_folder_only_and_gets_the_link_as_one_argument(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    import pa.app as app_module

    edge = tmp_path / "pf" / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_text("", encoding="utf-8")
    planted = tmp_path / "cwd"
    planted.mkdir()
    (planted / "msedge.exe").write_text("", encoding="utf-8")
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def popen(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs))

    monkeypatch.setattr(app_module.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.chdir(planted)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    url = "http://127.0.0.1:51999/#login=abc"

    assert app_module.open_app_window(url) is True
    ((argv, kwargs),) = calls
    assert argv == [str(edge), f"--app={url}"] and not kwargs.get("shell")

    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nowhere"))
    assert app_module.open_app_window(url) is False  # no Edge: no browser, not the planted file
    assert len(calls) == 1


def test_john_app_through_main_prints_the_link_for_a_running_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import pa.app as app_module

    monkeypatch.setenv("PA_MODE", "fixture")
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PA_APP_PORT", "52001")
    monkeypatch.setenv("PA_APP_ENABLED", "true")
    monkeypatch.setattr(app_module, "lock_is_held", lambda _: True)
    monkeypatch.chdir(tmp_path)
    write_listening(tmp_path, port=52001, folder="")

    assert app_module.main(["app", "--no-open"]) == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:52001/#login=" in out
    monkeypatch.setattr(app_module, "lock_is_held", lambda _: False)
    assert app_module.main(["app", "--no-open"]) == 1
    assert "john run" in capsys.readouterr().out


# --- time, and a retrying client ------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "local_date"),
    [
        (datetime(2026, 10, 24, 22, 30, tzinfo=UTC), "2026-10-25"),  # 00:30 CEST, already the 25th
        (datetime(2026, 10, 25, 0, 30, tzinfo=UTC), "2026-10-25"),  # 02:30 CEST, before the shift
        (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), "2026-10-25"),  # 02:30 CET, the repeated hour
        (datetime(2026, 10, 25, 23, 30, tzinfo=UTC), "2026-10-26"),  # 00:30 CET on the 26th
    ],
)
def test_today_uses_the_brussels_date_across_the_clocks_going_back(
    rig: Rig, api_client: TestClient, at: datetime, local_date: str
) -> None:
    rig.w.clock._now = at
    today = get_json(api_client, "/api/v1/today")

    assert today["date"] == local_date and today["now"] == at.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert get_json(api_client, "/api/v1/tasks")["tasks"]  # an ambiguous hour never breaks a read


def test_a_retrying_client_gets_one_token_and_the_first_stays_valid(rig: Rig) -> None:
    code = rig.logins.mint()
    first = rig.client().post("/api/v1/session", json={"code": code})
    retry = rig.client().post("/api/v1/session", json={"code": code})

    assert first.status_code == 200 and retry.status_code == 401 and "token" not in retry.text
    assert rig.client().get("/api/v1/me", headers=bearer(first.json()["token"])).status_code == 200


# --- fixes after review: bearer tokens, the origin rule on every call, no lockout ----------------


def token_of(rig: Rig, client: TestClient | None = None) -> tuple[TestClient, str]:
    client = client or rig.client()
    response = client.post("/api/v1/session", json={"code": rig.logins.mint()})
    assert response.status_code == 200, response.text
    return client, response.json()["token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_sign_in_answers_a_bearer_token_and_never_sets_a_cookie(rig: Rig) -> None:
    client, token = token_of(rig)
    response = client.post("/api/v1/session", json={"code": rig.logins.mint()})

    assert response.json().keys() == {"schema", "token", "interface", "origin"}
    assert response.json()["schema"] == 1
    assert (response.json()["interface"], response.json()["origin"]) == ("app", "loopback")
    assert len(token) >= 43 and token != response.json()["token"]
    for answer in (response, client.get("/api/v1/me", headers=bearer(token))):
        assert "set-cookie" not in answer.headers
    assert not client.cookies


def test_every_api_route_but_sign_in_needs_the_bearer_token_and_a_cookie_is_ignored(
    rig: Rig,
) -> None:
    client, token = token_of(rig)
    for name in ROUTES:
        path = f"/api/v1/{name}"
        assert client.get(path, headers=bearer(token)).status_code == 200
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": f"Basic {token}"}).status_code == 401
        assert client.get(path, headers={"Authorization": f"Bearer {token}x"}).status_code == 401
        assert client.get(path, headers={"Cookie": f"john_session={token}"}).status_code == 401
    assert client.delete("/api/v1/session").status_code == 401


def test_sign_out_revokes_the_token(rig: Rig) -> None:
    client, token = token_of(rig)
    other = token_of(rig)[1]
    out = client.delete("/api/v1/session", headers=bearer(token))

    assert out.status_code == 204 and "set-cookie" not in out.headers
    assert client.get("/api/v1/me", headers=bearer(token)).status_code == 401
    assert client.get("/api/v1/me", headers=bearer(other)).status_code == 200  # only that one


def test_a_token_lives_thirty_days_from_last_use_and_ninety_in_all(rig: Rig) -> None:
    client, token = token_of(rig)
    for _ in range(4):  # used every 29 days: the idle clock keeps sliding
        rig.w.clock.advance(timedelta(days=29))
        if rig.w.clock.now() - T0 > timedelta(days=89):
            break
        assert client.get("/api/v1/me", headers=bearer(token)).status_code == 200
    rig.w.clock.advance(timedelta(days=5))  # past 90 days since sign-in, though just used

    assert client.get("/api/v1/me", headers=bearer(token)).status_code == 401


@pytest.mark.parametrize(
    "extra",
    [
        {"Origin": "http://127.0.0.1:3000", "Sec-Fetch-Site": "same-site"},
        {"Origin": "http://127.0.0.1:3000"},
        {"Origin": "null"},
        {"Origin": "http://evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_the_origin_rule_covers_every_api_call_even_a_read_with_a_good_token(
    rig: Rig, extra: dict[str, str]
) -> None:
    client, token = token_of(rig)
    refused = client.get("/api/v1/me", headers={**bearer(token), **extra})
    anonymous = client.get("/api/v1/me", headers=extra)

    assert refused.status_code == 403 and anonymous.status_code == 403  # before authentication
    assert refused.json()["error"]["category"] == "permission_denied"
    assert refused.headers["content-security-policy"] == CSP
    allowed = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}
    assert client.get("/api/v1/me", headers={**bearer(token), **allowed}).status_code == 200
    assert (
        client.get("/api/v1/me", headers={**bearer(token), "Sec-Fetch-Site": "none"}).status_code
        == 200
    )


def test_the_static_shell_needs_no_origin_rule(rig: Rig) -> None:
    assert rig.client().get("/", headers={"Origin": "http://evil.example"}).status_code == 200


def test_wrong_codes_are_401_and_nothing_locks_sign_in(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()
    for _ in range(12):
        assert client.post("/api/v1/session", json={"code": "nope"}).status_code == 401

    assert client.post("/api/v1/session", json={"code": code}).status_code == 200


def test_sixteen_kib_of_open_brackets_is_the_same_401_as_any_bad_body(rig: Rig) -> None:
    code = rig.logins.mint()
    client = rig.client()
    deep = client.post("/api/v1/session", content=b"[" * 16_000, headers=JSON_HEADERS)

    assert deep.status_code == 401 and deep.json() == UNAUTH
    assert client.post("/api/v1/session", json={"code": code}).status_code == 200


def test_setup_that_raises_is_a_health_line_and_the_supervisor_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("anyio")

    async def scenario() -> None:
        from tests.integration.test_run_supervisor import running

        def broken(*_: Any, **__: Any) -> Any:
            raise RuntimeError("zqsetup")

        monkeypatch.setattr("pa.appserver.server.create_app", broken)
        rig = supervisor_rig(tmp_path, app_port=free_port(), app_enabled=True)
        sup = rig.supervisor()
        async with running(sup):
            await sup.started.wait()
            for _ in range(100):
                if "app: could not start" in sup.health.status_lines():
                    break
                await anyio.sleep(0.05)
            assert "app: could not start" in sup.health.status_lines()
            assert not [line for line in sup.health.status_lines() if "zqsetup" in line]

    anyio.run(scenario)


def test_the_server_limits_concurrency_and_header_size() -> None:
    config = server.server_config(lambda *a: None, 51111, 10.0)  # type: ignore[arg-type,return-value]

    assert config.limit_concurrency == 64
    assert config.h11_max_incomplete_event_size == 16384


@pytest.mark.anyio
async def test_an_unfinished_header_over_the_cap_is_refused_on_the_wire(rig: Rig) -> None:
    async def scenario(live: Live) -> None:
        async with await anyio.connect_tcp("127.0.0.1", live.port) as stream:
            await stream.send(
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{live.port}\r\nX-Big: ".encode() + b"a" * 40_000
            )
            with anyio.fail_after(5):
                answer = await stream.receive(65536)
        assert answer.startswith(b"HTTP/1.1 400")

    await run_live(rig, scenario)


def test_the_listening_file_is_written_when_bound_and_removed_on_stop(tmp_path: Path) -> None:
    from pa.appserver.server import listening_file, read_listening

    path = listening_file(tmp_path)
    assert read_listening(tmp_path) is None
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"port": 1, "pid": os.getpid(), "bound_at": "x"}), encoding="utf-8")
    assert read_listening(tmp_path) == (1, os.getpid())
    path.write_text("not json", encoding="utf-8")
    assert read_listening(tmp_path) is None


@pytest.mark.anyio
async def test_the_supervisor_records_and_removes_the_listening_file(tmp_path: Path) -> None:
    from pa.appserver.server import listening_file, read_listening
    from tests.integration.test_run_supervisor import running

    port = free_port()
    rig = supervisor_rig(tmp_path, app_port=port, app_enabled=True)
    sup = rig.supervisor()
    data_dir = rig.settings.data_dir
    async with running(sup):
        await started(sup, port)
        for _ in range(100):
            if read_listening(data_dir) is not None:
                break
            await anyio.sleep(0.05)
        assert read_listening(data_dir) == (port, os.getpid())
    assert not listening_file(data_dir).exists()


def write_listening(
    tmp: Path, *, port: int = 51999, pid: int | None = None, folder: str = "data"
) -> None:
    from pa.appserver.server import listening_file

    path = listening_file(tmp / folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"port": port, "pid": os.getpid() if pid is None else pid, "bound_at": "t"}),
        encoding="utf-8",
    )


def test_john_app_refuses_unless_the_listening_file_names_a_live_pid_and_the_port(
    tmp_path: Path, rig: Rig
) -> None:
    code, lines = run_command(
        tmp_path, rig.w.clock, listening=False
    )  # the lock is held, but nothing is listening
    assert code == 1 and len(lines) == 1 and "john run" in lines[0]
    assert not rig.login_path.exists()

    write_listening(tmp_path, port=51998)  # another port than the configured one
    assert run_command(tmp_path, rig.w.clock, listening=False)[0] == 1
    write_listening(tmp_path, pid=2_000_000_000)  # a pid that is not alive
    assert run_command(tmp_path, rig.w.clock, listening=False)[0] == 1
    assert not (tmp_path / "data" / "app" / "login.json").exists()

    write_listening(tmp_path)  # the twin: port and pid right, lock held
    assert run_command(tmp_path, rig.w.clock, listening=False)[0] == 0
    assert (
        run_command(tmp_path, rig.w.clock, listening=False, held=lambda _: False)[0] == 1
    )  # no lock, no link


def test_john_app_never_asks_the_default_browser(
    tmp_path: Path, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.app as app_module

    monkeypatch.setattr(app_module.sys, "platform", "win32")
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert not hasattr(app_module, "webbrowser")  # the BROWSER variable would pick the program
    assert app_module.open_app_window("http://127.0.0.1:1/#login=x") is False


# --- the follow-through trail route (H4a decision D7) ---------------------------------------------


def test_the_trail_route_is_exactly_the_builder_that_why_uses(
    rig: Rig, api_client: TestClient
) -> None:
    from pa.cli.views import trail_to_json
    from pa.obligations.trail import build_trail

    d = rig.deps
    rig.state["minimal"] = False
    trail = build_trail(d.store, d.ctx, rig.task_ids["marker"], d.clock.now(), minimal=False)
    assert trail is not None

    got = get_json(api_client, f"/api/v1/tasks/{rig.task_ids['marker']}/trail")
    assert got == json.loads(json.dumps(trail_to_json(trail)))
    assert got["schema"] == 1 and got["id"] == rig.task_ids["marker"]
    assert any(entry.get("quote") and MARK["quote"] in entry["quote"] for entry in got["entries"])


def test_under_minimal_replies_the_trail_sends_no_quote_and_no_step_text(rig: Rig) -> None:
    client = rig.sign_in()
    path = f"/api/v1/tasks/{rig.task_ids['marker']}/trail"
    rig.state["minimal"] = False
    shown = get_json(client, path)
    rig.state["minimal"] = True  # read on the next request

    hidden = client.get(path)
    assert hidden.status_code == 200
    assert MARK["quote"] not in hidden.text and MARK["title"] not in hidden.text
    body = hidden.json()
    assert [e["kind"] for e in body["entries"]] == [e["kind"] for e in shown["entries"]]
    assert any(e["kind"] == "source" for e in body["entries"])
    for entry in body["entries"]:
        if entry["kind"] == "source":
            assert entry["quote"] is None  # the source's text, never sent under minimal
        if entry["kind"] == "step":
            assert entry["label"] in (None, "")  # the step's text (a run's label is a code)


@pytest.mark.parametrize(
    "task_id", ["obl_" + "0" * 32, "obl_other_owner", "%00", "..%2f..%2fetc", "x" * 10_000, "a b"]
)
def test_unknown_other_and_malformed_ids_get_one_identical_404_on_the_trail(
    rig: Rig, api_client: TestClient, task_id: str
) -> None:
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
    reference = api_client.get("/api/v1/tasks/obl_" + "f" * 32 + "/trail")
    twin = api_client.get(f"/api/v1/tasks/{rig.task_ids['marker']}/trail")
    got = api_client.get(f"/api/v1/tasks/{task_id}/trail")

    assert twin.status_code == 200  # the positive twin
    assert reference.status_code == 404 and got.status_code == 404
    assert got.content == reference.content
    assert "Other owners secret task" not in got.text


@pytest.mark.parametrize(
    ("at", "start", "end"),
    [
        (  # 25 hours long: an event at 23:30 CET on the 25th must still be in the window
            datetime(2026, 10, 25, 9, 0, tzinfo=UTC),
            datetime(2026, 10, 24, 22, 0, tzinfo=UTC),
            datetime(2026, 10, 25, 23, 0, tzinfo=UTC),
        ),
        (  # 23 hours long: the next day's first hour must stay out
            datetime(2026, 3, 29, 9, 0, tzinfo=UTC),
            datetime(2026, 3, 28, 23, 0, tzinfo=UTC),
            datetime(2026, 3, 29, 22, 0, tzinfo=UTC),
        ),
    ],
)
def test_today_reads_the_calendar_from_local_midnight_to_local_midnight(
    rig: Rig,
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    at: datetime,
    start: datetime,
    end: datetime,
) -> None:
    from pa.memory.agenda import AgendaReader

    seen: list[tuple[datetime, datetime]] = []
    original = AgendaReader.events

    def spy(self: AgendaReader, ctx: Any, lo: datetime, hi: datetime, *a: Any, **k: Any) -> Any:
        seen.append((lo, hi))
        return original(self, ctx, lo, hi, *a, **k)

    monkeypatch.setattr(AgendaReader, "events", spy)
    rig.w.clock._now = at
    get_json(api_client, "/api/v1/today")

    assert seen[0] == (start, end)


@pytest.mark.anyio
async def test_a_slow_start_is_still_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    """The announcer used to give up after 100 polls (5 s); a slower start-up never announced."""
    import uvicorn
    from starlette.applications import Starlette

    from pa.appserver import server as server_module

    real_sleep = anyio.sleep
    polls = 0

    async def quick_sleep(_s: float) -> None:  # a poll takes no real time
        nonlocal polls
        polls += 1
        await real_sleep(0)

    class Slow(uvicorn.Server):
        async def serve(self, sockets: Any = None) -> None:
            while polls < 150 and not self.should_exit:  # more polls than the old cap
                await real_sleep(0)
            self.started = True
            while not self.should_exit:
                await real_sleep(0)

    monkeypatch.setattr(server_module.anyio, "sleep", quick_sleep)
    monkeypatch.setattr(server_module, "_SupervisedServer", Slow)
    stop = anyio.Event()
    reports: list[str | None] = []

    async def finish() -> None:
        for _ in range(500):
            if reports:
                break
            await real_sleep(0.01)
        stop.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(finish)
        await server_module.serve_app(
            Starlette(), port=free_port(), shutdown_grace_s=1, stop=stop, report=reports.append
        )

    assert reports[0] is None


def test_a_google_consent_reads_the_data_directory_env_to_find_the_run_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_run_is_active` read only the current folder's `.env`, so a mode chosen in
    `<data_dir>/.env` (so another database) was missed and consent ran beside a live `john run`."""
    import pa.app as app_module

    data = tmp_path / "data"
    data.mkdir()
    (data / ".env").write_text("PA_MODE=personal\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("PA_DATA_DIR", str(data))
    monkeypatch.delenv("PA_MODE", raising=False)
    asked: list[Path] = []
    monkeypatch.setattr(app_module, "lock_is_held", lambda db: asked.append(db) or True)

    assert app_module._run_is_active(argparse.Namespace(db=None)) is True
    assert asked[0].parent == data  # personal mode's database, not the fixture one


def test_me_gathers_the_status_inputs_once(
    api_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`/me` is polled by every tab; a second gather doubled its cost (finding 17)."""
    from pa.appserver import views

    real = views._status_inputs
    calls: list[int] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(views, "_status_inputs", spy)
    assert get_json(api_client, "/api/v1/me")["schema"] == 1
    assert len(calls) == 1


def test_the_app_server_names_the_language_key_the_chat_saves() -> None:
    from pa.agents.chat_context import LANGUAGE_KEY as SAVED
    from pa.appserver.views import LANGUAGE_KEY

    assert LANGUAGE_KEY == SAVED
