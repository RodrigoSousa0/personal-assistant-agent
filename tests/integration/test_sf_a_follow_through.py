"""SF-a: `awaiting` on the trail and "Closes when" in `/why`; `same_source_as` and the duplicate
hint in `/tasks`. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from pa.cli import screens
from pa.cli.views import build_tasks_view, build_why_view, trail_to_json
from pa.core.ids import OwnerId
from pa.core.models import EvidenceRef
from pa.db.codec import to_text
from pa.obligations.trail import build_trail
from tests.cli_support import make_ui
from tests.integration.d6_support import (
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,
    build_world,
)
from tests.integration.trail_support import run_sql, set_obligation

NOW = T0 + timedelta(hours=1)
_REFS = TypeAdapter(tuple[EvidenceRef, ...])


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def sibling(
    w: World,
    suffix: str,
    messages: tuple[int, ...],
    *,
    state: str = "active",
    owner: OwnerId = OWNER,
    minutes: int = 0,
) -> str:
    """Another obligation row citing the given world messages (evt_1..evt_3), created later by
    `minutes`. The ID suffix keeps the first six characters distinct."""
    oid = f"obl_{suffix}"
    refs = _REFS.dump_json(tuple(_evidence(n) for n in messages)).decode()
    run_sql(
        w,
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision, closure,"
        " created_at, updated_at, receipt_id) SELECT ?, ?, ?, ?, resource_id, kind, title, ?,"
        " tentative,"
        " due_json, ?, 1, closure, ?, ?,"
        " CASE WHEN ? = 'closed' THEN 'rcpt_x' END"
        " FROM obligations WHERE obligation_id = ?",
        oid,
        owner,
        f"sha256:{suffix}",
        OTHER_CONN if owner == OTHER else SOURCE_CONN,
        state,
        refs,
        to_text(T0 + timedelta(minutes=minutes)),
        to_text(T0 + timedelta(minutes=minutes)),
        state,
        w.obligation_id,
    )
    return oid


def view_of(w: World) -> dict[str, tuple[str, ...]]:
    view = build_tasks_view(w.store, w.ctx, NOW, minimal=False, show_all=True)
    return {t.obligation_id: t.same_source_as for t in (*view.open, *view.proposed)}


def drawn(w: World, *, minimal: bool = False) -> str:
    ui, buffer = make_ui("ascii80")
    screens.draw_tasks(ui, build_tasks_view(w.store, w.ctx, NOW, minimal=minimal, show_all=True))
    return buffer.getvalue()


# --- idea 1: awaiting ----------------------------------------------------------------------------

CLOSES = {
    "booking_confirmation": "a booking confirmation arrives",
    "payment_match": "a payment matches",
    "calendar_readback": "the calendar shows it",
    "submission_receipt": "a submission receipt arrives",
    "owner_verified": "you say it is done",
}


@pytest.mark.parametrize(("closure", "line"), CLOSES.items())
def test_an_open_task_awaits_its_closure_predicate_in_the_trail_and_in_why(
    w: World, closure: str, line: str
) -> None:
    set_obligation(w, closure=closure)
    trail = build_trail(w.store, w.ctx, w.obligation_id, NOW, minimal=False)
    assert trail is not None and trail.awaiting == closure
    assert trail_to_json(trail)["awaiting"] == closure

    why = build_why_view(w.store, w.ctx, w.obligation_id, NOW, minimal=False)
    assert why is not None
    ui, buffer = make_ui("ascii80")
    screens.draw_why(ui, why, NOW)
    assert f"Closes when  {line}" in buffer.getvalue()


@pytest.mark.parametrize("state", ["closed", "cancelled"])
def test_a_closed_or_cancelled_task_awaits_nothing(w: World, state: str) -> None:
    set_obligation(w, state=state, receipt_id="rcpt_1" if state == "closed" else None)
    trail = build_trail(w.store, w.ctx, w.obligation_id, NOW, minimal=False)
    assert trail is not None and trail.awaiting is None
    assert trail_to_json(trail)["awaiting"] is None
    why = build_why_view(w.store, w.ctx, w.obligation_id, NOW, minimal=False)
    assert why is not None and why.awaiting is None
    ui, buffer = make_ui("ascii80")
    screens.draw_why(ui, why, NOW)
    assert "Closes when" not in buffer.getvalue()


def test_minimal_replies_still_show_the_closes_when_line(w: World) -> None:
    """The line is code's words for a predicate, not source text."""
    why = build_why_view(w.store, w.ctx, w.obligation_id, NOW, minimal=True)
    assert why is not None
    ui, buffer = make_ui("ascii80")
    screens.draw_why(ui, why, NOW)
    assert "Closes when  a booking confirmation arrives" in buffer.getvalue()
    trail = build_trail(w.store, w.ctx, w.obligation_id, NOW, minimal=True)
    assert trail is not None and trail.awaiting == "booking_confirmation"


# --- idea 3: same source -------------------------------------------------------------------------


def test_two_tasks_citing_one_message_point_at_each_other(w: World) -> None:
    other = sibling(w, "bbbbbb11", (1,), minutes=5)
    found = view_of(w)
    assert found == {w.obligation_id: (other,), other: (w.obligation_id,)}


def test_tasks_with_different_messages_list_nothing(w: World) -> None:
    other = sibling(w, "bbbbbb11", (2,))
    assert view_of(w) == {w.obligation_id: (), other: ()}


def test_a_closed_task_is_never_listed(w: World) -> None:
    sibling(w, "bbbbbb11", (1,), state="closed")
    sibling(w, "cccccc11", (1,), state="cancelled")
    assert view_of(w) == {w.obligation_id: ()}


def test_another_owners_task_is_never_listed(w: World) -> None:
    sibling(w, "bbbbbb11", (1,), owner=OTHER)
    assert view_of(w) == {w.obligation_id: ()}


def test_a_proposed_task_counts(w: World) -> None:
    other = sibling(w, "bbbbbb11", (1,), state="proposed")
    assert view_of(w)[w.obligation_id] == (other,)


def test_three_tasks_sharing_two_messages_link_only_where_a_message_is_shared(w: World) -> None:
    run_sql(w, "UPDATE obligations SET evidence_json = ? WHERE obligation_id = ?",
            _REFS.dump_json((_evidence(1),)).decode(), w.obligation_id)  # fmt: skip
    middle = sibling(w, "bbbbbb11", (1, 2), minutes=1)
    last = sibling(w, "cccccc11", (2,), minutes=2)
    found = view_of(w)
    assert found[w.obligation_id] == (middle,)
    assert found[middle] == tuple(sorted((w.obligation_id, last)))
    assert found[last] == (middle,)


def test_the_hint_names_the_newest_task_to_dismiss_with_the_existing_command(w: World) -> None:
    newer = sibling(w, "bbbbbb11", (1,), minutes=5)
    shown = drawn(w)
    new, old = newer[4:10], w.obligation_id[4:10]
    # the terminal writes a backticked slash command as its `john` form
    tail = f"if it is a duplicate, john dismiss {new}"
    assert f"#{old}: Same message as #{new}: {tail}" in shown
    assert f"#{new}: Same message as #{old}: {tail}" in shown


def test_no_hint_without_a_duplicate_and_minimal_replies_keep_it(w: World) -> None:
    assert "Same message" not in drawn(w)
    sibling(w, "bbbbbb11", (1,), minutes=5)
    assert "Same message" in drawn(w, minimal=True)
