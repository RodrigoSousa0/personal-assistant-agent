"""Migration 049: only an owner's correction that changes a value retires the runs built on it.

048 retired the finished runs that pinned a fact whenever its slot got a new revision. Some slots
are one per owner (a task kind's date, the travel destination), and a source re-asserts them with
each new dated message, often with the same value: an unrelated WhatsApp task then emptied the
flagship's flight screen for good, since nothing prepares an unchanged revision again. The D5
acceptance asks for less: an explicit owner correction purges the output built on the old value.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION
from tests.integration.forget_world import OWNER, build_world
from tests.integration.schema_support import scratch_objects

TRIGGER = ("trigger", "retire_specialist_runs_of_corrected_facts")


def test_049_only_rewrites_the_fact_trigger() -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 49
    fresh, before = scratch_objects(49), scratch_objects(48)
    assert set(fresh) == set(before)
    assert {k for k in fresh if fresh[k] != before[k]} == {TRIGGER}


def _state(c: sqlite3.Connection, key: str) -> str:
    row = c.execute(
        "SELECT state FROM specialist_runs WHERE owner_id = ? AND request_key = ?", (OWNER, key)
    ).fetchone()
    return str(row[0])


@pytest.mark.parametrize(
    ("authority", "value", "retired"),
    [
        ("owner", "LIS", True),  # the owner corrected it: the options were built on the old value
        ("owner", "OPO", False),  # the same value again changes nothing
        ("source", "LIS", False),  # a source's new revision is not an explicit correction
    ],
)
def test_only_an_owner_correction_that_changes_the_value_retires_the_pinning_run(
    tmp_path: Path, authority: str, value: str, retired: bool
) -> None:
    world = build_world(tmp_path / "w.db")
    with world.store.writer.transaction() as c:
        c.execute(
            "UPDATE fact_changes SET payload_json = ? WHERE erased = 0 AND (owner_id, subject_id,"
            " predicate) = (SELECT owner_id, subject_id, predicate FROM fact_changes"
            " WHERE owner_id = ? AND fact_id = 'fact_a')",
            ('{"authority":"source","value":"OPO"}', OWNER),
        )
        pinned = '{"preparation":{"request":{"fact_pins":[{"fact_id":"fact_a"}]}}}'
        for key, output in (("prep-pinned", pinned), ("prep-other", '{"fact_id":"fact_zz"}')):
            c.execute(
                "INSERT INTO specialist_runs VALUES (?, ?, 'h', 'ep_fw', 0, 'completed', ?)",
                (OWNER, key, output),
            )
        c.execute(
            "INSERT INTO fact_changes SELECT 'fact_a2', owner_id, subject_id, predicate,"
            " (SELECT max(f.revision) + 1 FROM fact_changes f WHERE f.owner_id = c.owner_id"
            " AND f.subject_id = c.subject_id AND f.predicate = c.predicate), 'mk_a2',"
            " payload_hash, operation, observed_at, recorded_at, ?, 0, contract_version"
            " FROM fact_changes c WHERE owner_id = ? AND fact_id = 'fact_a'",
            (f'{{"authority":"{authority}","value":"{value}"}}', OWNER),
        )
        assert _state(c, "prep-pinned") == ("invalidated" if retired else "completed")
        assert _state(c, "prep-other") == "completed"
    world.store.close()
