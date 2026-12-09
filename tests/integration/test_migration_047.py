"""Migration 047: a finished preparation outlives an unrelated new message, never an erasure.

Before it, every move of the owner's context epoch (any new message, any task update) wiped every
completed specialist run, so the flight options of a task the owner had just been told about
vanished from its page and from the chat's `offers` tool at the next sync. A completed run is
already bound to its task revision by its request key; the epoch now sets aside only a claim
still in flight. Each erasure event (the events `tests/policy/test_erasure_reach_registry.py`
lists) still wipes completed output, which holds model text drawn from the owner's messages.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, migrate, schema_version
from tests.integration.forget_world import HOST, OTHER, OWNER, STAMP, build_world
from tests.integration.schema_support import schema_objects, scratch_objects
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]

ERASURE_TRIGGERS = {
    ("trigger", name)
    for name in (
        "erase_specialist_runs_on_event_update",
        "erase_specialist_runs_on_event_delete",
        "erase_specialist_runs_on_connection_change",
        "erase_specialist_runs_on_retraction",
        "erase_specialist_runs_on_obligation_redaction",
        "erase_specialist_runs_on_fact_erasure",
        "erase_specialist_runs_on_note_removal",
        "erase_specialist_runs_on_web_site_removal",
        "erase_specialist_runs_on_mcp_server_removal",
    )
}
EPOCH = ("trigger", "context_specialist_derivatives")


def test_047_narrows_the_epoch_trigger_and_adds_one_trigger_per_erasure_event() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 47
    fresh, before = scratch_objects(47), scratch_objects(46)
    assert {k for k in fresh if k not in before} == ERASURE_TRIGGERS
    assert {k for k in fresh if k in before and fresh[k] != before[k]} == {EPOCH}
    assert "state='pending'" in fresh[EPOCH][1]


def test_an_upgrade_from_046_equals_a_fresh_database(tmp_path: Path) -> None:
    _at(tmp_path / "at46.db", 46).close()
    with closing(connect(tmp_path / "at46.db")) as upgraded:
        assert schema_version(upgraded) == 46
        migrate(upgraded)
        assert schema_objects(upgraded) == scratch_objects(SUPPORTED_SCHEMA_VERSION)
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []


def _runs(c: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, str | None]]:
    rows = c.execute("SELECT owner_id, request_key, state, output_json FROM specialist_runs")
    return {(r[0], r[1]): (r[2], r[3]) for r in rows}


def _seed_runs(c: sqlite3.Connection) -> None:
    """A completed run for each owner, and an in-flight claim of OWNER on its own episode."""
    for owner, sfx in ((OWNER, ""), (OTHER, "_b")):
        c.execute(
            "INSERT INTO specialist_runs VALUES (?, 'prep-done', 'h', ?, 0, 'completed', '{}')",
            (owner, f"ep_fw{sfx}"),
        )
    c.execute(
        "INSERT INTO episodes VALUES ('ep_claim', ?, 8, 120000, 2, 0, 0, 0, 0, ?, ?)",
        (OWNER, STAMP, STAMP),
    )
    c.execute(
        "INSERT INTO specialist_runs VALUES (?, 'prep-live', 'h', 'ep_claim', 0, 'pending', NULL)",
        (OWNER,),
    )


def test_a_new_message_or_a_task_update_keeps_the_finished_run_and_voids_the_claim(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        _seed_runs(c)
        # What a sync insert or a task update does: the owner's epoch moves.
        c.execute("UPDATE context_versions SET epoch = epoch + 1 WHERE owner_id = ?", (OWNER,))
        runs = _runs(c)
    world.store.close()
    assert runs[(OWNER, "prep-done")] == ("completed", "{}")
    assert runs[(OWNER, "prep-live")] == ("invalidated", None)
    assert runs[(OTHER, "prep-done")] == ("completed", "{}")


ERASURES: dict[str, Callable[[sqlite3.Connection], object]] = {
    "message erased": lambda c: c.execute(
        "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = 'evt_a1'",
        (OWNER,),
    ),
    "message text dropped": lambda c: c.execute(
        "UPDATE source_events SET body_ref = 'dropped' WHERE owner_id = ? AND event_id = 'evt_a2'",
        (OWNER,),
    ),
    "connection forgotten": lambda c: c.execute(
        "UPDATE connections SET state = 'forgotten' WHERE owner_id = ? AND connection_id = ?",
        (OWNER, "conn_fw_wa"),
    ),
    "connection on a new generation": lambda c: c.execute(
        "UPDATE connections SET generation = generation + 1"
        " WHERE owner_id = ? AND connection_id = ?",
        (OWNER, "conn_fw_wa"),
    ),
    "retraction": lambda c: c.execute(
        "INSERT INTO source_retractions VALUES (?, 'evt_a2', 'evt_a1', ?)", (OWNER, STAMP)
    ),
    "obligation redaction": lambda c: c.execute(
        "INSERT INTO obligation_redactions SELECT owner_id, obligation_id, revision, 'evt_a1', ?"
        " FROM obligations WHERE owner_id = ? LIMIT 1",
        (STAMP, OWNER),
    ),
    "fact erased": lambda c: c.execute(
        "UPDATE fact_changes SET erased = 1, payload_json = NULL"
        " WHERE owner_id = ? AND fact_id = 'fact_a'",
        (OWNER,),
    ),
    "note removed": lambda c: c.execute(
        "DELETE FROM owner_notes WHERE owner_id = ? AND note_id = 'note_a'", (OWNER,)
    ),
    "web site removed": lambda c: c.execute(
        "DELETE FROM web_sites WHERE owner_id = ? AND host = ?", (OWNER, HOST)
    ),
    "mcp server removed": lambda c: c.execute(
        "DELETE FROM mcp_servers WHERE owner_id = ? AND name = 'notes-srv'", (OWNER,)
    ),
}


@pytest.mark.parametrize("erasure", sorted(ERASURES))
def test_every_erasure_event_wipes_the_finished_run_of_that_owner_only(
    tmp_path: Path, erasure: str
) -> None:
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        _seed_runs(c)
        assert _runs(c)[(OWNER, "prep-done")] == ("completed", "{}")
        ERASURES[erasure](c)
        runs = _runs(c)
    world.store.close()
    assert runs[(OWNER, "prep-done")] == ("invalidated", None), erasure
    assert runs[(OTHER, "prep-done")] == ("completed", "{}"), erasure


def test_pausing_a_source_keeps_the_finished_run(tmp_path: Path) -> None:
    # "Pause reading" during a demo must not wipe the options the owner was just told about.
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        _seed_runs(c)
        c.execute(
            "UPDATE connections SET state = 'paused' WHERE owner_id = ? AND connection_id = ?",
            (OWNER, "conn_fw_wa"),
        )
        runs = _runs(c)
    world.store.close()
    assert runs[(OWNER, "prep-done")] == ("completed", "{}")
