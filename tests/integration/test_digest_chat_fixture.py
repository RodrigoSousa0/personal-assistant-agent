"""D4.17g: the local digest test's chats become four closed windows of two lines, the second the
owner's. The local test cannot run offline, so this guards its fixture: a window split in two, or
an owner line not marked as the owner's, would otherwise pass silently on the laptop."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.db.windows import WindowRepository
from pa.ingest.triage import build_triage_context
from tests.integration.digest_chat_fixture import CHATS, OWNER_HANDLE, build_digest_chats
from tests.integration.memory_support import T0, MemWorld, build_mem_world
from tests.integration.test_body_retention import triage


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


def test_the_chats_make_one_closed_window_each_with_two_lines(w: MemWorld) -> None:
    build_digest_chats(w)
    triage(w, T0 + timedelta(days=1))
    with w.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT w.window_id, w.resource_id, w.state, COUNT(x.event_id) AS n"
            " FROM conversation_windows w JOIN window_events x ON x.window_id = w.window_id"
            " GROUP BY w.window_id"
        ).fetchall()
    assert len(rows) == len(CHATS) == 4
    assert {r["state"] for r in rows} == {"closed"}
    assert {r["resource_id"] for r in rows} == {f"chat_local_{i}" for i in range(4)}
    assert [r["n"] for r in rows] == [2, 2, 2, 2]


def test_the_second_line_of_every_window_is_the_owner_s(w: MemWorld) -> None:
    build_digest_chats(w)
    triage(w, T0 + timedelta(days=1))
    windows = WindowRepository(w.store.db)
    with w.store.db.reader() as conn:
        ids = [r["window_id"] for r in conn.execute("SELECT window_id FROM conversation_windows")]
    assert len(ids) == 4
    for window_id in ids:
        window = windows.get_window(w.ctx, window_id)
        assert window is not None
        context = build_triage_context(w.ctx, w.store, window, frozenset({OWNER_HANDLE}))
        assert [m.is_owner for m in context.new] == [False, True]
