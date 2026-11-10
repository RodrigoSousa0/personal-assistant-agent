"""Migration 035: seven lookup indexes and nothing else.

It applies on top of 034, changes no table, column, trigger or row, and each statement it was
written for now reads through its index. The plans are asked from SQLite for the statement the
real code runs (captured while it runs), not for a copy of its text, wherever the statement is
built in code. Every fixture is synthetic."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.db import connection
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, load_migrations, schema_version
from pa.db.retention import BodyRule, drop_processed_bodies
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.ops import prepare
from tests.integration.test_dense_scale import QUESTION, make_world, seed
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

NOW = datetime(2026, 11, 10, 8, tzinfo=UTC)
STAMP = "2026-11-10T08:00:00.000000Z"
OWNER = OwnerId("owner_plans")
NEW_INDEXES = {
    "chunk_vectors_generation_chunk_hash",
    "jobs_owner_source_event",
    "retrieval_documents_owner_hash",
    "runs_owner_job",
    "runs_owner_prompt_stage",
    "source_heads_owner_kind",
    "actions_owner_effect_key",
}


@pytest.fixture
def at_034(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at34.db", 34)
    yield conn
    conn.close()


def _objects(conn: sqlite3.Connection, kind: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,)
    )
    return {row[0]: row[1] for row in rows}


def test_migration_035_applies_on_top_of_034_and_adds_only_indexes(
    at_034: sqlite3.Connection,
) -> None:
    assert [m.version for m in load_migrations()][34] == 35
    assert schema_version(at_034) == 34
    at_034.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    before = {kind: _objects(at_034, kind) for kind in ("table", "trigger", "view", "index")}
    rows_before = at_034.execute("SELECT COUNT(*) FROM owners").fetchone()[0]

    _apply(at_034, next(m for m in load_migrations() if m.version == 35))

    assert schema_version(at_034) == 35 <= SUPPORTED_SCHEMA_VERSION
    for kind in ("table", "trigger", "view"):
        assert _objects(at_034, kind) == before[kind], kind
    after = _objects(at_034, "index")
    assert set(after) - set(before["index"]) == NEW_INDEXES
    assert {name: after[name] for name in before["index"]} == before["index"]
    assert at_034.execute("SELECT COUNT(*) FROM owners").fetchone()[0] == rows_before
    assert at_034.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_034.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# --- the statements the indexes are for -----------------------------------------------------------


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement any connection runs from here on, with its bound values written in, so
    the plan of exactly that statement can be asked for afterwards."""
    seen: list[str] = []
    real_connect = connection.connect

    def reporting(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
        conn = real_connect(path, read_only=read_only)
        conn.set_trace_callback(seen.append)
        return conn

    monkeypatch.setattr(connection, "connect", reporting)
    return seen


@pytest.fixture
def traced(tmp_path: Path, statements: list[str]) -> Iterator[tuple[Store, list[str]]]:
    """A fully migrated store whose connections report what they run."""
    with open_store(tmp_path / "plans.db") as store:
        statements.clear()
        yield store, statements


def plan_of(store: Store, sql: str, bound: tuple[object, ...] = ()) -> str:
    with store.db.reader() as conn:
        return " | ".join(row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, bound))


def the_statement(seen: list[str], marker: str) -> str:
    found = [sql for sql in seen if marker in sql and not sql.startswith("EXPLAIN")]
    assert found, f"no statement with {marker!r} ran"
    return found[0]


def ctx_for() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def test_the_dense_lane_checks_a_chunks_vector_without_reading_the_vector(
    tmp_path: Path, statements: list[str]
) -> None:
    """`chunk_vectors` is WITHOUT ROWID, so its primary key holds the 3 KB vector and the
    per-chunk "is there a vector with this hash" probe read a wide row each time: 3.4 to 5.3 s per
    query at 50,000 chunks. The real hybrid search now answers it from the covering index."""
    world = make_world(tmp_path)
    try:
        seed(world, 20)
        statements.clear()
        world.search(QUESTION)
        plan = plan_of(world.store, the_statement(statements, "JOIN chunk_vectors v ON"))
    finally:
        world.store.close()
    assert "COVERING INDEX chunk_vectors_generation_chunk_hash" in plan, plan


def test_the_retention_pass_finds_an_events_job_by_the_event(
    traced: tuple[Store, list[str]],
) -> None:
    """Each candidate event scanned every finished job of the owner: one pass of 500 bodies held
    the single writer for 5.7 s at 12,000 events."""
    store, seen = traced
    rules = {"whatsapp": BodyRule(days=7, digest_version="digest-v1")}
    drop_processed_bodies(store, ctx_for(), NOW, rules)
    plan = plan_of(store, the_statement(seen, "FROM event_routes r"))
    assert plan.count("jobs_owner_source_event") == 2, plan
    assert "jobs_owner_state_run_at" not in plan


def test_the_body_delete_trigger_finds_retrieval_rows_by_hash(
    traced: tuple[Store, list[str]],
) -> None:
    store, _ = traced
    # The body of the trigger `retrieval_body_delete` (migration 005), word for word.
    trigger = "DELETE FROM retrieval_documents WHERE owner_id = ? AND content_hash = ?"
    assert "retrieval_documents_owner_hash" in plan_of(store, trigger, ("o", "h"))


def test_the_newest_run_of_a_job_is_found_by_the_job(traced: tuple[Store, list[str]]) -> None:
    store, seen = traced
    runs = RunRepository(store.db)
    runs.last_stage(ctx_for(), "job_x")
    runs.last_failure(ctx_for(), "job_x")
    for marker in ("SELECT failure_stage FROM runs", "SELECT failure_category, failure_stage"):
        plan = plan_of(store, the_statement(seen, marker))
        assert "runs_owner_job" in plan and "TEMP B-TREE" not in plan, plan


def test_the_look_for_a_task_to_prepare_reads_runs_by_prompt_and_stage(
    traced: tuple[Store, list[str]],
) -> None:
    store, seen = traced
    list(prepare._candidates(ctx_for(), store))  # pyright: ignore[reportPrivateUsage] - the look itself
    plan = plan_of(store, the_statement(seen, "FROM obligations o"))
    assert "runs_owner_prompt_stage" in plan, plan


def test_job_materialization_reads_the_calendar_heads_by_kind(
    traced: tuple[Store, list[str]],
) -> None:
    store, seen = traced
    store.jobs.materialize_jobs(ctx_for(), NOW)
    plan = plan_of(store, the_statement(seen, "FROM source_heads h JOIN connections c"))
    assert "source_heads_owner_kind" in plan, plan


def test_an_action_is_found_by_its_logical_effect_key(traced: tuple[Store, list[str]]) -> None:
    store, _ = traced
    # The lookup of `ActionService.propose` and of the notice paths (`channel/notifications.py`,
    # `channel/briefing.py`, `channel/confirmations.py`): any state, so not the partial index.
    lookup = (
        "SELECT * FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
        " AND effect_occurrence = 1 ORDER BY rowid"
    )
    plan = plan_of(store, lookup, ("o", "k"))
    assert "actions_owner_effect_key" in plan and "TEMP B-TREE" not in plan, plan
