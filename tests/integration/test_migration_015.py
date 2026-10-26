"""Migration 015: instance identity, recovery state and holds. The state CHECKs match the
vocabulary the code uses, the invariants are enforced by the database, and foreign keys pass."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.models import TrustedChannel
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, schema_version
from pa.db.store import Store, open_store
from pa.ops.recovery import HoldScope, RecoveryReason, RecoveryState
from tests.integration.d6_support import OWNER, World, build_world

STAMP = "2026-10-26T08:00:00.000000Z"
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def schema_sql(store: Store, table: str) -> str:
    with store.db.reader() as conn:
        return conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]


def test_the_schema_is_at_version_15_and_recovery_starts_normal(w: World) -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 15
    with w.store.db.reader() as conn:
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        row = conn.execute("SELECT * FROM recovery_state").fetchone()
        assert (row["recovery_generation"], row["state"], row["reason"]) == (0, "normal", None)
        assert conn.execute("SELECT COUNT(*) FROM instance_identity").fetchone()[0] == 1


def test_state_checks_match_the_code_vocabulary(w: World) -> None:
    state_table = schema_sql(w.store, "recovery_state")
    for state in RecoveryState:
        assert f"'{state.value}'" in state_table
    for reason in RecoveryReason:
        assert f"'{reason.value}'" in state_table
    holds_table = schema_sql(w.store, "recovery_holds")
    for scope in HoldScope:
        assert f"'{scope.value}'" in holds_table
    # Only the CLI may release, and the schema says so.
    assert f"'{TrustedChannel.CLI.value}'" in holds_table
    assert "'owner_chat'" not in holds_table
    # Exactly the vocabulary, nothing extra: no other member of either enum is missing.
    assert len(list(RecoveryReason)) == 4 and len(list(HoldScope)) == 2


@pytest.mark.parametrize(
    "sql",
    [
        # an unknown state or reason
        "UPDATE recovery_state SET state = 'paused'",
        "UPDATE recovery_state SET state = 'recovery', recovery_generation = 1,"
        " reason = 'oops', entered_at = '2026-10-26T08:00:00.000000Z'",
        # recovery without a reason, a time or a generation; a reason while normal
        "UPDATE recovery_state SET state = 'recovery', recovery_generation = 1,"
        " entered_at = '2026-10-26T08:00:00.000000Z'",
        "UPDATE recovery_state SET state = 'recovery', recovery_generation = 1, reason = 'restore'",
        "UPDATE recovery_state SET state = 'recovery', reason = 'restore',"
        " entered_at = '2026-10-26T08:00:00.000000Z'",
        "UPDATE recovery_state SET reason = 'restore'",
        "UPDATE recovery_state SET recovery_generation = -1",
        # a second row
        "INSERT INTO recovery_state (singleton, recovery_generation, state)"
        " VALUES (2, 0, 'normal')",
        "INSERT INTO instance_identity (singleton, instance_id, created_at)"
        " VALUES (2, 'x', '2026-10-26T08:00:00.000000Z')",
    ],
)
def test_recovery_state_invariants_are_enforced(w: World, sql: str) -> None:
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(sql)


def hold(conn: sqlite3.Connection, **changes: object) -> None:
    row: dict[str, object] = {
        "owner_id": OWNER,
        "scope": "obligation",
        "scope_id": "obl_x",
        "recovery_generation": 1,
        "created_at": STAMP,
    } | changes
    conn.execute(
        # Column names are this test's own literals; every value is a bound parameter.
        f"INSERT INTO recovery_holds ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": "action"},
        {"scope_id": ""},
        {"recovery_generation": 0},
        {"owner_id": "owner_nobody"},  # foreign key
        {"released_at": STAMP},  # released without a channel
        {"released_by_channel": "cli"},  # a channel without a release time
        {"released_at": STAMP, "released_by_channel": "owner_chat"},
        {"released_at": STAMP, "released_by_channel": "worker"},
        {"created_at": "yesterday"},
    ],
)
def test_holds_reject_invalid_rows(w: World, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        hold(conn, **changes)


def test_entering_with_nothing_to_hold_stays_normal_and_keeps_the_reason(tmp_path: Path) -> None:
    with open_store(tmp_path / "pa.db") as store:
        store.recovery.enter(RecoveryReason.IMPORT, NOW)
    with open_store(tmp_path / "pa.db") as store, store.db.reader() as conn:
        row = conn.execute("SELECT state, reason, recovery_generation FROM recovery_state")
        assert tuple(row.fetchone()) == ("normal", "import", 1)


def test_a_hold_is_unique_per_scope_and_generation(w: World) -> None:
    with w.store.writer.transaction() as conn:
        hold(conn)
        hold(conn, recovery_generation=2)  # a new generation is a new hold
        hold(conn, released_at=STAMP, released_by_channel="cli", scope_id="obl_y")
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        hold(conn)


def test_action_holds_and_skipped_notices_need_real_actions_and_jobs(w: World) -> None:
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO recovery_action_holds (owner_id, action_id, recovery_generation,"
            " prior_state, approval_expired, open_attempt, created_at)"
            " VALUES (?, 'act_missing', 1, 'ready', 1, 0, ?)",
            (OWNER, STAMP),
        )
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO recovery_skipped_notices (owner_id, job_id, recovery_generation,"
            " skipped_at) VALUES (?, 'job_missing', 1, ?)",
            (OWNER, STAMP),
        )
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO recovery_action_holds (owner_id, action_id, recovery_generation,"
            " prior_state, approval_expired, open_attempt, created_at)"
            " VALUES (?, 'act_x', 1, 'confirmed', 0, 0, ?)",
            (OWNER, STAMP),
        )  # a state recovery never holds (and no such action): rejected either way


def test_foreign_keys_pass_after_entering_recovery_with_real_rows(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())

    with w.store.db.reader() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_reopening_a_database_keeps_the_recovery_state(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.IMPORT, NOW)
    w.store.close()
    tmp_path = w.store.db.path.parent
    with open_store(tmp_path / "pa.db") as store, store.db.reader() as conn:
        row = conn.execute("SELECT state, reason, recovery_generation FROM recovery_state")
        assert tuple(row.fetchone()) == ("recovery", "import", 1)
