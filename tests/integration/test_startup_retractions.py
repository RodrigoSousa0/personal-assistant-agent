"""D3.14b item 2: `pa run` reapplies retractions once per owner at start-up, idempotently.

A database migrated from before 019 holds deletes as retractions with no effect on the
obligations, actions and jobs that cited them. `reapply_retractions` repairs that, and it was
left uncalled by D3.12. The state below is built by deleting a message through the real intake
and then removing its effects, which is exactly what the migration backfill left behind.
Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pa.core.models import EventKind, ObligationState
from tests.integration.d6_support import OWNER, World, build_world, count, rows
from tests.integration.test_retraction import delete_msg
from tests.integration.test_run_supervisor import make_rig, running

pytestmark = pytest.mark.anyio


def as_migrated_before_019(w: World) -> None:
    """The deleted message's retraction stays; its effects on the obligation are removed."""
    delete_msg(w)
    assert (
        rows(w.store, "SELECT state FROM obligations WHERE obligation_id = ?", w.obligation_id)[0][
            0
        ]
        == ObligationState.WAITING_USER.value
    )
    with w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM retraction_effects")
        conn.execute("DELETE FROM obligation_events WHERE revision = 2")
        conn.execute("UPDATE obligations SET state = 'active', revision = 1")


def snapshot(path: Path) -> list[Any]:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(path)) as conn:
        return [
            conn.execute("SELECT state, revision FROM obligations").fetchall(),
            conn.execute("SELECT COUNT(*) FROM obligation_events").fetchall(),
            conn.execute("SELECT COUNT(*) FROM retraction_effects").fetchall(),
        ]


async def test_start_up_flags_the_obligation_that_cited_a_deleted_message_once(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path)
    as_migrated_before_019(world)
    heads = count(world.store, "source_heads", "event_kind = ?", EventKind.DELETE.value)
    assert heads == 1
    world.store.close()
    rig = make_rig(tmp_path, db=tmp_path / "pa.db")

    async with running(rig.supervisor(OWNER)) as first:
        assert first.startup is not None and first.startup.retractions_reapplied == 1
    after_first = snapshot(rig.db)
    assert after_first[0] == [(ObligationState.WAITING_USER.value, 2)]

    # A second start is a no-op: nothing is flagged again and no history row is added.
    async with running(rig.supervisor(OWNER)) as second:
        assert second.startup is not None and second.startup.retractions_reapplied == 0
    assert snapshot(rig.db) == after_first


async def test_a_database_with_no_deletes_starts_without_touching_obligations(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path)
    before = rows(world.store, "SELECT state, revision FROM obligations")
    world.store.close()
    rig = make_rig(tmp_path, db=tmp_path / "pa.db")

    async with running(rig.supervisor(OWNER)) as sup:
        assert sup.startup is not None and sup.startup.retractions_reapplied == 0
    assert snapshot(rig.db)[0] == [(r[0], r[1]) for r in before]
