"""DEV-SEED: the seeded test world builds offline and deterministically, and the real app's API over
it returns varied data on every screen; a seeded approval goes through with its one-use code and
its receipt shows on the task.

`tests/support/seed_world.py` builds the world through the real services (sync, windows, triage
and digest with scripted models, the obligation, step, note, fact and action services). Synthetic
data only; no model, no network.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from starlette.testclient import TestClient

from pa.appserver.auth import LoginCodes
from pa.appserver.server import create_app
from pa.appserver.views import TASK_STATES
from pa.core.models import ObligationKind, ObligationState
from pa.obligations.service import ObligationService
from tests.support.seed_world import World, app_parts, dispatch_ready, fixture_ctx, seed

NOW = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)
PORT = 48791  # only given to `create_app`; nothing listens on it


@dataclass
class Seeded:
    world: World
    client: TestClient


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Seeded]:
    work = tmp_path_factory.mktemp("seed")
    world = anyio.run(seed, work, NOW)
    parts = app_parts(world)
    app = create_app(
        deps=parts.view,
        logins=LoginCodes(work / "app" / "login.json", world.clock),
        sessions=parts.sessions,
        port=PORT,
        chat=parts.chat,
        confirm=parts.confirm,
        approve=parts.approve,
    )
    client = TestClient(app, base_url=f"http://127.0.0.1:{PORT}", raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {parts.sessions.open()}"
    yield Seeded(world, client)
    world.store.close()


def get(s: Seeded, path: str) -> Any:
    response = s.client.get(f"/api/v1/{path}")
    assert response.status_code == 200, (path, response.text)
    return response.json()


def fingerprint(world: World) -> dict[str, Any]:
    """Everything that should not change between two seeds at the same `now` (IDs are random)."""
    with world.store.db.reader() as conn:

        def counted(sql: str) -> list[tuple[Any, ...]]:
            return sorted(tuple(r) for r in conn.execute(sql).fetchall())

        return {
            "tasks": sorted(
                (o.kind.value, o.state.value, o.title, o.revision, str(o.due))
                for o in ObligationService(world.store).list_obligations(fixture_ctx())
            ),
            "actions": counted("SELECT capability, state, COUNT(*) FROM actions GROUP BY 1, 2"),
            "runs": counted("SELECT prompt_version, status, COUNT(*) FROM runs GROUP BY 1, 2"),
            "notes": counted("SELECT kind, source, text FROM owner_notes"),
            "events": counted("SELECT event_kind, COUNT(*) FROM source_events GROUP BY 1"),
            "steps": counted("SELECT state, COUNT(*) FROM obligation_steps GROUP BY 1"),
            "jobs": counted("SELECT kind, state, COUNT(*) FROM jobs GROUP BY 1, 2"),
        }


def test_the_seed_builds_offline_the_same_way_twice(seeded: Seeded, tmp_path: Path) -> None:
    again = anyio.run(seed, tmp_path / "again", NOW)
    try:
        assert fingerprint(again) == fingerprint(seeded.world)
    finally:
        again.store.close()


def test_every_state_and_kind_has_tasks_and_the_count_is_lived_in(seeded: Seeded) -> None:
    tasks = ObligationService(seeded.world.store).list_obligations(fixture_ctx())
    states = Counter(o.state for o in tasks)
    assert 30 <= len(tasks) <= 50
    assert set(states) == set(ObligationState)
    assert {o.kind for o in tasks} == set(ObligationKind)
    with seeded.world.store.db.reader() as conn:
        outcomes = {r[0] for r in conn.execute("SELECT state FROM actions")}
        noise = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE prompt_version = 'triage-v1.3'"
            " AND output_json LIKE '%\"owner_must_act\":false%'"
        ).fetchone()[0]
    assert {"confirmed", "known_not_sent", "unknown", "denied", "awaiting_approval"} <= outcomes
    assert noise >= 10  # messages that were read and made no task


def test_today_has_waiting_due_overdue_and_the_class_rhythm(seeded: Seeded) -> None:
    sections = {s["kind"]: s["items"] for s in get(seeded, "today")["sections"]}
    for kind in ("waiting", "due_today", "overdue", "calendar"):
        assert sections[kind], kind
    assert any(i["action_id"] for i in sections["waiting"])  # approvals wait beside proposals
    assert any(i["task_id"] for i in sections["waiting"])


def test_tasks_lists_every_open_state(seeded: Seeded) -> None:
    body = get(seeded, "tasks")
    assert all(body["counts"][state] > 0 for state in TASK_STATES), body["counts"]
    assert {t["kind"] for t in body["tasks"]} == {k.value for k in ObligationKind}
    assert any(t["prepared"] for t in body["tasks"])


def test_a_task_detail_has_evidence_in_three_languages_history_steps_and_a_preparation(
    seeded: Seeded,
) -> None:
    tasks = seeded.world.tasks
    xmas = get(seeded, f"tasks/{tasks['t_xmas']}")
    assert xmas["evidence"] and all(e["quote"] for e in xmas["evidence"])
    assert [h["state"] for h in xmas["history"]] == ["proposed", "active"]
    assert xmas["preparation"] is not None and xmas["reminders"]
    trail = get(seeded, f"tasks/{tasks['t_xmas']}/trail")
    steps = [e for e in trail["entries"] if e["kind"] == "step"]
    assert any(e["state"] == "done" for e in steps) and any(e["label"] for e in steps)
    quotes = " ".join(
        e["quote"] or ""
        for key in ("t_xmas", "o_bike", "d_ml")
        for e in get(seeded, f"tasks/{tasks[key]}")["evidence"]
    )
    assert "Natal" in quotes and "fiets" in quotes and "ML report" in quotes  # pt, nl, en
    closed = get(seeded, f"tasks/{tasks['m_super']}")
    assert closed["why"]["state"] == "closed"
    assert [a["outcome"] for a in closed["actions"] if a["label"] != "Tell you"] == ["confirmed"]


def test_memory_agents_sources_inbox_and_confirmations_are_filled(seeded: Seeded) -> None:
    assert get(seeded, "me")["language"] == "en"
    memory = get(seeded, "memory")
    assert len(memory["notes"]) >= 5 and memory["facts"] and memory["digest"]
    assert {n["source"] for n in memory["notes"]} == {"owner", "derived"}
    assert memory["digest_total"] >= len(memory["digest"])
    agents = get(seeded, "agents")
    assert len(agents["runs"]) >= 20
    assert len({r["role"] for r in agents["runs"]}) >= 5
    assert {r["outcome"] for r in agents["runs"]} >= {"completed", "budget_exhausted"}
    sources = {s["name"]: s["state"] for s in get(seeded, "sources")["sources"]}
    assert sources == {"Gmail": "paused", "Google Calendar": "failing", "WhatsApp": "ok"}
    assert len(get(seeded, "inbox")["items"]) >= 2
    confirmations = get(seeded, "confirmations")["items"]
    assert len(confirmations) == 2 and {c["kind"] for c in confirmations} == {"calendar"}


def test_a_seeded_approval_goes_through_with_its_code_and_its_receipt_shows(
    seeded: Seeded,
) -> None:
    world, client = seeded.world, seeded.client
    action_id = world.pending[0]
    card = client.get(f"/api/v1/approvals/{action_id}")
    assert card.status_code == 200, card.text
    digest = card.json()["payload_hash"]
    minted = client.post(f"/api/v1/approvals/{action_id}/code", json={"payload_hash": digest})
    assert minted.status_code == 200, minted.text
    approved = client.post(
        f"/api/v1/approvals/{action_id}",
        json={"payload_hash": digest, "code": minted.json()["code"]},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "ready"

    assert dispatch_ready(world.store, world.calendar, world.clock).confirmed == 1

    task_id = card.json()["task_id"]
    (action,) = [a for a in get(seeded, f"tasks/{task_id}")["actions"] if a["id"] == action_id]
    assert action["outcome"] == "confirmed"
    assert action["receipt"] == "read back from the provider"


def test_memory_facts_are_the_current_values_and_notes_keep_their_sources(seeded: Seeded) -> None:
    """MEM-REL: the seed supersedes the city and the flight budget once each; only the newer
    values are current, each with its evidence label and one earlier value."""
    memory = get(seeded, "memory")
    facts = {f["predicate"]: f for f in memory["facts"] if f["subject"] is not None}
    city, budget = facts["location"], facts["preference.travel.max_price"]
    assert [f["value"] for f in memory["facts"] if f["predicate"] == "location"] == [
        "Ghent, Leiezicht flat"
    ]
    assert budget["value"] == "EUR 120.00"
    assert city["superseded_count"] == budget["superseded_count"] == 1
    assert city["sources"] and all(s["label"] for s in city["sources"])
    derived = [n for n in memory["notes"] if n["source"] == "derived"]
    assert derived and all(n["sources"] for n in derived)
