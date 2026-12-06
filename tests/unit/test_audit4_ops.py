"""Audit 4, Group O: the briefing and Today say how much they cut (item 14) and the status read
hides a forgotten source (item 13). Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pa.appserver import views
from pa.channel import briefing
from pa.channel.briefing import BriefingKind, build_digest, render_digest
from pa.channel.status import read_status
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    ObligationKind,
    ObligationState,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
)
from pa.db.store import open_store

OWNER = OwnerId("owner_a")
NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
CTX = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def _events(count: int) -> list[Any]:
    return [
        SimpleNamespace(
            start=NOW + timedelta(minutes=10 * n),
            end=NOW + timedelta(minutes=10 * n + 5),
            all_day=False,
            title=f"Synthetic event {n}",
        )
        for n in range(count)
    ]


def _overdue(count: int) -> list[Any]:
    return [
        SimpleNamespace(
            obligation_id=f"obl_{n:02d}",
            kind=ObligationKind.OTHER,
            title=f"Synthetic task {n}",
            state=ObligationState.ACTIVE,
            due=TimeWindow(start=NOW - timedelta(days=3), uncertain=False),
            updated_at=NOW,
        )
        for n in range(count)
    ]


@pytest.fixture
def crowded(monkeypatch: pytest.MonkeyPatch) -> None:
    """21 events today and 15 overdue tasks, read through fakes at the two seams."""

    class Agenda:
        def __init__(self, _db: object) -> None: ...

        def events(self, *_a: object) -> Any:
            return SimpleNamespace(events=tuple(_events(21)))

    class Obligations:
        def __init__(self, _db: object) -> None: ...

        def list_obligations(self, _ctx: object) -> list[Any]:
            return _overdue(15)

    monkeypatch.setattr(briefing, "AgendaReader", Agenda)
    monkeypatch.setattr(views, "AgendaReader", Agenda)
    monkeypatch.setattr(briefing, "ObligationRepository", Obligations)
    monkeypatch.setattr(briefing, "_pending_lines", lambda *_a: ())
    monkeypatch.setattr(briefing, "_problem_lines", lambda *_a: ())
    monkeypatch.setattr(briefing, "_week_score", lambda *_a: None)
    monkeypatch.setattr(briefing, "_unused_notes", lambda *_a: ((), 0))


def test_audit4_14_the_briefing_says_how_many_it_cut(crowded: None) -> None:
    store = SimpleNamespace(db=None)
    digest = build_digest(store, CTX, NOW, BriefingKind.DAILY)  # type: ignore[arg-type] # fake store
    assert (len(digest.events), digest.events_more) == (briefing.MAX_EVENTS, 21 - 12)
    assert (len(digest.overdue), digest.overdue_more) == (briefing.MAX_TASKS, 15 - 12)

    lines = render_digest(digest).text.splitlines()
    assert lines.count("+9 more") == 1 and lines.count("+3 more") == 1
    # Each marker closes its own section: the events', then the overdue tasks'.
    assert lines.index("+9 more") < lines.index("Overdue") < lines.index("+3 more")
    assert "+9 mais" in render_digest(digest, "pt").text.splitlines()


def test_audit4_14_today_exposes_the_cut_counts(crowded: None) -> None:
    deps = SimpleNamespace(
        store=SimpleNamespace(db=None),
        ctx=CTX,
        clock=VirtualClock(NOW),
        minimal=lambda: False,
    )
    sections = {s["kind"]: s for s in views.today(deps)["sections"]}  # type: ignore[arg-type,attr-defined,index] # fakes
    assert len(sections["calendar"]["items"]) == 12 and sections["calendar"]["more"] == 9
    assert len(sections["overdue"]["items"]) == 12 and sections["overdue"]["more"] == 3
    assert sections["due_today"]["more"] == 0 and sections["sources"]["more"] == 0


def test_audit4_13_a_forgotten_source_is_not_in_the_status_but_a_revoked_one_is(
    tmp_path: Path,
) -> None:
    store = open_store(tmp_path / "pa.db", now=NOW)
    try:
        for connection_id, state in (
            ("conn_live", ConnectionState.ACTIVE),
            ("conn_revoked", ConnectionState.REVOKED),
            ("conn_gone", ConnectionState.FORGOTTEN),
        ):
            store.connections.register_connection(
                CTX,
                Connection(
                    connection_id=ConnectionId(connection_id),
                    owner_id=OWNER,
                    provider="gmail",
                    provider_principal="p",
                    state=state,
                    generation=1,
                ),
                NOW,
            )
        shown = {str(c.connection_id) for c in read_status(store, CTX, NOW).connections}
        assert shown == {"conn_live", "conn_revoked"}
    finally:
        store.close()
