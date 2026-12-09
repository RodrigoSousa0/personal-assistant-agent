"""Migration 048: a change to a task, or a correction of a fact a run used, retires that run.

047 stopped the owner's epoch from wiping finished preparation runs, so an unrelated message no
longer loses a task's flight options. But a change to the task itself (a correction, a cancel)
used to retire its output through that same epoch: without it the old revision's model text
outlived a cancelled task. A run's request key names its task revision (`prep-<id>-r<rev>-a<n>`,
`pa.agents.handoff.request_key`), and only the current revision's run is ever read, so a new
revision retires the older ones of that task alone. A correction of a fact (a new revision of
its slot) retires the runs that pinned the fact it replaces; a brand-new fact keeps them.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from pa.db.connection import SUPPORTED_SCHEMA_VERSION
from tests.integration.forget_world import OWNER, build_world
from tests.integration.schema_support import scratch_objects

TRIGGERS = {
    ("trigger", "retire_specialist_runs_of_old_revisions"),
    ("trigger", "retire_specialist_runs_of_corrected_facts"),
}


def test_048_adds_two_triggers() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 48
    fresh, before = scratch_objects(48), scratch_objects(47)
    assert {k for k in fresh if k not in before} == TRIGGERS
    assert {k for k in fresh if k in before and fresh[k] != before[k]} == set()


def _run(c: sqlite3.Connection, key: str) -> tuple[str, str | None]:
    row = c.execute(
        "SELECT state, output_json FROM specialist_runs WHERE owner_id = ? AND request_key = ?",
        (OWNER, key),
    ).fetchone()
    return (row[0], row[1])


def test_a_new_revision_retires_that_tasks_older_runs_only(tmp_path: Path) -> None:
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        (task, rev), (other, other_rev) = c.execute(
            "SELECT obligation_id, revision FROM obligations WHERE owner_id = ?"
            " ORDER BY obligation_id LIMIT 2",
            (OWNER,),
        ).fetchall()
        old, kept = f"prep-{task}-r{rev}-a1", f"prep-{other}-r{other_rev}-a1"
        # Revision 1 must not catch revision 10 of the same task: the key ends the revision
        # with `-a`.
        later = f"prep-{task}-r{rev}0-a1"
        for key in (old, kept, later):
            c.execute(
                "INSERT INTO specialist_runs VALUES (?, ?, 'h', 'ep_fw', 0, 'completed', '{}')",
                (OWNER, key),
            )
        c.execute(
            "UPDATE obligations SET revision = revision + 1"
            " WHERE owner_id = ? AND obligation_id = ?",
            (OWNER, task),
        )
        assert _run(c, old) == ("invalidated", None)
        assert _run(c, kept) == ("completed", "{}")
        assert _run(c, later) == ("completed", "{}")
        current = f"prep-{task}-r{rev + 1}-a1"
        c.execute(
            "INSERT INTO specialist_runs VALUES (?, ?, 'h', 'ep_fw', 0, 'completed', '{}')",
            (OWNER, current),
        )
        c.execute(
            "UPDATE obligations SET title = title || '.' WHERE owner_id = ? AND obligation_id = ?",
            (OWNER, task),
        )
        assert _run(c, current) == ("completed", "{}")
    world.store.close()


def test_a_fact_correction_retires_the_runs_that_pinned_the_old_fact_only(tmp_path: Path) -> None:
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        pinned = '{"preparation":{"request":{"fact_pins":[{"fact_id":"fact_a","revision":1}]}}}'
        for key, output in (("prep-pinned", pinned), ("prep-other", '{"fact_id":"fact_zz"}')):
            c.execute(
                "INSERT INTO specialist_runs VALUES (?, ?, 'h', 'ep_fw', 0, 'completed', ?)",
                (OWNER, key, output),
            )
        correct = (
            "INSERT INTO fact_changes SELECT ?, owner_id, subject_id, predicate,"
            " (SELECT max(f.revision) + 1 FROM fact_changes f WHERE f.owner_id = c.owner_id"
            " AND f.subject_id = c.subject_id AND f.predicate = c.predicate), ?,"
            " payload_hash, operation, observed_at, recorded_at, payload_json, 0, contract_version"
            " FROM fact_changes c WHERE owner_id = ? AND fact_id = ?"
        )
        c.execute(correct, ("fact_a2", "mk_correct_a", OWNER, "fact_a"))
        assert _run(c, "prep-pinned") == ("invalidated", None)
        assert _run(c, "prep-other")[0] == "completed"
    world.store.close()
