"""Migration 027: `calendar_create_event` can be stored (D4.15, AD-28).

SQLite cannot widen a CHECK in place, so the migration rebuilds `actions` and `action_receipts`.
What must survive is the point of these tests: every row keeps its values and its `rowid`
position in every state, the seven tables that point at `actions` get their rows back, the
triggers and indexes still do their jobs, the AUTOINCREMENT counter of `approval_reissues` keeps
counting, and `PRAGMA foreign_key_check` stays empty. Every fixture is synthetic.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    _statements,  # pyright: ignore[reportPrivateUsage]  # builds a database at an old version
    connect,
    load_migrations,
    migrate,
)
from pa.db.store import open_store

STAMP = "2026-10-26T08:00:00.000000Z"
LATER = "2026-10-26T08:10:00.000000Z"
OWNER = "owner_027"
CONN = "conn_027"
CAL_CONN = "conn_cal_027"
HASH = "sha256:" + "a" * 64
STATES = (
    "proposed",
    "awaiting_approval",
    "ready",
    "dispatching",
    "confirmed",
    "known_not_sent",
    "unknown",
    "denied",
    "expired",
    "cancelled",
)
TABLES = (
    "actions",
    "action_receipts",
    "approval_decisions",
    "dispatch_attempts",
    "rejection_controls",
    "sent_messages",
    "recovery_action_holds",
    "approval_reissues",
)


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _at_026(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    for migration in load_migrations():
        if migration.version > 26:
            break
        _apply(conn, migration)
    return conn


def _migrate_027(conn: sqlite3.Connection) -> None:
    """Apply migration 027 alone. These tests judge what 027 does to the rows and the shape it
    leaves; later migrations (028 and the rebuild in 029) change `actions` again and have their
    own tests, so running them here would compare the wrong thing."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        _apply(conn, next(m for m in load_migrations() if m.version == 27))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _action(
    conn: sqlite3.Connection,
    n: int,
    state: str,
    *,
    capability: str = "calendar_move_event",
    target: str | None = None,
    redacted: bool = False,
) -> str:
    action_id = f"act_{n}"
    conn.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, state, nonce_hash, attempts,"
        " redacted, created_at, expires_at, updated_at, target_connection_id,"
        " target_connection_generation, cancel_reason)"
        " VALUES (?, ?, ?, 1, 1, 1, ?, 1, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            OWNER,
            action_id,
            capability,
            f"sha256:{n:064x}",
            HASH,
            None if redacted else f'{{"n": {n}}}',
            None if redacted else f"Preview number {n} é",
            state,
            HASH if state == "awaiting_approval" else None,
            n % 3,
            1 if redacted else 0,
            STAMP,
            LATER,
            STAMP,
            target,
            None if target is None else 1,
            "connection_unavailable" if state == "cancelled" and target else None,
        ),
    )
    return action_id


def _seed(conn: sqlite3.Connection) -> list[str]:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
    for connection in (CONN, CAL_CONN):
        conn.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (connection, OWNER, STAMP, STAMP),
        )
    ids: list[str] = []
    for n, state in enumerate(STATES, start=1):
        capability = "notify_owner" if n % 2 else "calendar_move_event"
        ids.append(
            _action(
                conn,
                n,
                state,
                capability=capability,
                target=CAL_CONN if n % 3 == 0 else (CONN if n % 2 else None),
                redacted=n in {5, 8},
            )
        )
    # A gap in the row positions: the rebuild must keep each row where it was.
    _action(conn, 12, "ready")
    ids.append(_action(conn, 11, "ready", capability="calendar_move_event", target=CAL_CONN))
    conn.execute("DELETE FROM actions WHERE action_id = 'act_12'")

    conn.execute(
        "INSERT INTO approval_decisions VALUES (?, 'act_3', 'approve', 'owner_chat', 'pm_1', ?, ?)",
        (OWNER, HASH, STAMP),
    )
    conn.execute(
        "INSERT INTO approval_decisions VALUES (?, 'act_9', 'deny', 'cli', 'pm_2', NULL, ?)",
        (OWNER, STAMP),
    )
    conn.execute(
        "INSERT INTO dispatch_attempts VALUES (?, 'act_5', 1, 'claim_1', ?, 'confirmed', 'ref_1',"
        " NULL, ?)",
        (OWNER, STAMP, LATER),
    )
    conn.execute(
        "INSERT INTO dispatch_attempts VALUES (?, 'act_6', 1, 'claim_2', ?, 'known_not_sent',"
        " NULL, 'known_not_sent', ?)",
        (OWNER, STAMP, LATER),
    )
    conn.execute(
        "INSERT INTO dispatch_attempts VALUES (?, 'act_7', 1, 'claim_3', ?, 'unknown', NULL,"
        " 'unknown_after_dispatch', ?)",
        (OWNER, STAMP, LATER),
    )
    conn.execute(
        "INSERT INTO dispatch_attempts VALUES (?, 'act_4', 1, 'claim_4', ?, NULL, NULL, NULL,"
        " NULL)",
        (OWNER, STAMP),
    )
    conn.execute(
        "INSERT INTO action_receipts VALUES ('rcpt_2', ?, 'act_5', ?, 'notify_owner', 'accepted',"
        " 'action_caused', 'ref_1', 'owner_channel.accepted', ?)",
        (OWNER, HASH, LATER),
    )
    conn.execute(
        "INSERT INTO action_receipts VALUES ('rcpt_1', ?, 'act_5', ?, 'calendar_move_event',"
        " 'domain_completed', 'action_caused', 'ref_2', 'calendar.readback', ?)",
        (OWNER, HASH, LATER),
    )
    conn.execute(
        "INSERT INTO rejection_controls VALUES (?, ?, ?, 'act_9', ?, NULL)",
        (OWNER, f"sha256:{9:064x}", HASH, STAMP),
    )
    conn.execute(
        "INSERT INTO sent_messages VALUES (?, ?, 'chat_1', 'pm_sent_1', 'act_1', ?)",
        (OWNER, CONN, STAMP),
    )
    conn.execute(
        "INSERT INTO recovery_action_holds VALUES (?, 'act_3', 1, 'ready', 1, 0, NULL, ?, ?, NULL)",
        (OWNER, CONN, STAMP),
    )
    for _ in range(3):
        conn.execute(
            "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
            " new_expires_at, reissued_at) VALUES (?, 'act_2', 'cli', ?, ?, ?)",
            (OWNER, HASH, LATER, STAMP),
        )
    conn.execute("DELETE FROM approval_reissues WHERE reissue_id = 3")  # the counter is at 3
    return ids


def _dump(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    """Every row of the eight tables with its rowid, in rowid order."""
    return {
        table: [tuple(r) for r in conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid")]  # noqa: S608  # fixed table names
        for table in TABLES
    }


def _shape(conn: sqlite3.Connection) -> dict[str, object]:
    """Columns, foreign keys, indexes and triggers of the eight tables, as written."""
    shape: dict[str, object] = {}
    for table in TABLES:
        shape[table] = (
            [tuple(r) for r in conn.execute(f"PRAGMA table_info({table})")],
            [tuple(r)[2:] for r in conn.execute(f"PRAGMA foreign_key_list({table})")],
            sorted(
                (r["name"], re.sub(r"\s+", " ", r["sql"]))
                for r in conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE tbl_name = ? AND type = 'index'"
                    " AND sql IS NOT NULL",
                    (table,),
                )
            ),
        )
    shape["triggers"] = sorted(
        (r["name"], r["tbl_name"], re.sub(r"\s+", " ", r["sql"]))
        for r in conn.execute(
            # Migration 028's triggers (on the web tables and one on `actions`) are a later one's.
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger'"
            " AND tbl_name NOT GLOB 'web_*' AND name <> 'redact_sites_proposals'"
        )
    )
    shape["views"] = sorted(
        r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")
    )
    return shape


@pytest.fixture
def at_026(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at_026(tmp_path / "at26.db")
    yield conn
    conn.close()


def test_it_applies_on_an_empty_database_and_accepts_all_three_capabilities(
    tmp_path: Path,
) -> None:
    store = open_store(tmp_path / "fresh.db")
    with store.db.reader() as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
            SUPPORTED_SCHEMA_VERSION
        )
    assert SUPPORTED_SCHEMA_VERSION >= 27
    with store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
        for n, capability in enumerate(
            ("notify_owner", "calendar_move_event", "calendar_create_event")
        ):
            _action(conn, n + 1, "ready", capability=capability)
        conn.execute(
            "INSERT INTO action_receipts VALUES ('rcpt_c', ?, 'act_3', ?, 'calendar_create_event',"
            " 'domain_completed', 'action_caused', 'ref', 'calendar.readback_created', ?)",
            (OWNER, HASH, LATER),
        )
    with store.db.reader() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    store.close()


def test_an_unknown_capability_is_still_refused_by_both_tables(tmp_path: Path) -> None:
    store = open_store(tmp_path / "fresh.db")
    with store.writer.transaction() as conn:
        conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
        with pytest.raises(sqlite3.IntegrityError):
            _action(conn, 1, "ready", capability="pay_bill")
        _action(conn, 2, "ready", capability="calendar_create_event")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO action_receipts VALUES ('rcpt_x', ?, 'act_2', ?, 'pay_bill',"
                " 'accepted', 'action_caused', 'ref', 'v', ?)",
                (OWNER, HASH, LATER),
            )
    store.close()


def test_the_create_capability_was_refused_before_the_migration(
    at_026: sqlite3.Connection,
) -> None:
    at_026.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
    with pytest.raises(sqlite3.IntegrityError):
        _action(at_026, 1, "ready", capability="calendar_create_event")


def test_every_row_in_every_state_survives_byte_for_byte_at_its_position(
    at_026: sqlite3.Connection,
) -> None:
    ids = _seed(at_026)
    assert {r["state"] for r in at_026.execute("SELECT state FROM actions")} == set(STATES)
    assert len(ids) == 11
    before = _dump(at_026)
    assert all(before[table] for table in TABLES)  # nothing is trivially empty
    assert any(
        int(str(row[0])) > len(before["actions"]) for row in before["actions"]
    )  # a gap in rowids
    assert any(row[18] == 1 for row in before["actions"])  # a redacted row, no payload or preview

    _migrate_027(at_026)

    assert _dump(at_026) == before
    assert at_026.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 27
    assert at_026.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_026.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_026.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    leftovers = [
        r[0] for r in at_026.execute("SELECT name FROM sqlite_master WHERE name LIKE 'keep_%'")
    ]
    assert leftovers == []


def test_only_the_capability_check_changed(
    at_026: sqlite3.Connection,
) -> None:
    _seed(at_026)
    before = _shape(at_026)
    _migrate_027(at_026)
    after = _shape(at_026)
    # The checks are not part of `table_info`, so columns, defaults, foreign keys, indexes,
    # triggers and views are compared as they were written.
    assert after == before
    sql = at_026.execute("SELECT sql FROM sqlite_master WHERE name = 'actions'").fetchone()[0]
    assert "'calendar_create_event'" in sql
    receipts = at_026.execute(
        "SELECT sql FROM sqlite_master WHERE name='action_receipts'"
    ).fetchone()[0]
    assert "'calendar_create_event'" in receipts


def test_a_create_can_now_be_stored_next_to_the_old_rows(at_026: sqlite3.Connection) -> None:
    _seed(at_026)
    _migrate_027(at_026)
    _action(at_026, 20, "awaiting_approval", capability="calendar_create_event", target=CAL_CONN)
    at_026.execute(
        "INSERT INTO action_receipts VALUES ('rcpt_c', ?, 'act_20', ?, 'calendar_create_event',"
        " 'domain_completed', 'action_caused', 'ref', 'calendar.readback_created', ?)",
        (OWNER, HASH, LATER),
    )
    positions = [r[0] for r in at_026.execute("SELECT rowid FROM actions ORDER BY rowid")]
    assert positions[-1] > positions[-2]  # new rows go after the kept ones
    assert at_026.execute("PRAGMA foreign_key_check").fetchall() == []


def test_foreign_keys_still_hold_for_every_child_table(at_026: sqlite3.Connection) -> None:
    _seed(at_026)
    _migrate_027(at_026)
    for statement in (
        "INSERT INTO approval_decisions VALUES (?, 'act_none', 'deny', 'cli', 'pm_x', NULL, ?)",
        "INSERT INTO dispatch_attempts VALUES (?, 'act_none', 1, 'claim_x', ?, NULL, NULL, NULL,"
        " NULL)",
        "INSERT INTO sent_messages VALUES (?, 'conn_027', 'chat', 'pm_y', 'act_none', ?)",
        "INSERT INTO recovery_action_holds VALUES (?, 'act_none', 1, 'ready', 0, 0, NULL, NULL, ?,"
        " NULL)",
        "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
        " new_expires_at, reissued_at) VALUES (?, 'act_none', 'cli', 'sha256:"
        + "b" * 64
        + "', ?, ?)",
        "INSERT INTO action_receipts VALUES ('rcpt_z', ?, 'act_none', 'sha256:" + "c" * 64 + "',"
        " 'notify_owner', 'accepted', 'action_caused', 'ref', 'v', ?)",
    ):
        arguments = (OWNER, STAMP, STAMP) if "approval_reissues" in statement else (OWNER, STAMP)
        with pytest.raises(sqlite3.IntegrityError):
            at_026.execute(statement, arguments)
    with pytest.raises(sqlite3.IntegrityError):  # an action cannot go while a child names it
        at_026.execute("DELETE FROM actions WHERE action_id = 'act_5'")


def test_the_unique_reservation_index_and_the_row_checks_still_hold(
    at_026: sqlite3.Connection,
) -> None:
    _seed(at_026)
    _migrate_027(at_026)
    # Same logical key and occurrence as act_3, which is `ready`: the partial unique index.
    with pytest.raises(sqlite3.IntegrityError):
        at_026.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, state, created_at, expires_at,"
            " updated_at) VALUES (?, 'act_dup', 'calendar_move_event', 1, 1, 1, ?, 1, ?, '{}', 'p',"
            " '[]', 'ready', ?, ?, ?)",
            (OWNER, f"sha256:{3:064x}", HASH, STAMP, LATER, STAMP),
        )
    with pytest.raises(sqlite3.IntegrityError):  # awaiting approval needs its nonce hash
        _action(at_026, 30, "awaiting_approval", capability="calendar_create_event")
        at_026.execute("UPDATE actions SET nonce_hash = NULL WHERE action_id = 'act_30'")


def test_the_target_triggers_still_fire(at_026: sqlite3.Connection) -> None:
    _seed(at_026)
    _migrate_027(at_026)
    with pytest.raises(sqlite3.DatabaseError, match="together"):
        at_026.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, state, created_at, expires_at,"
            " updated_at, target_connection_id) VALUES (?, 'act_t1', 'calendar_create_event', 1,"
            " 1, 1, ?, 1, ?, '{}', 'p', '[]', 'ready', ?, ?, ?, ?)",
            (OWNER, f"sha256:{40:064x}", HASH, STAMP, LATER, STAMP, CAL_CONN),
        )
    with pytest.raises(sqlite3.DatabaseError, match="cannot be changed"):
        at_026.execute(
            "UPDATE actions SET target_connection_id = ? WHERE action_id = 'act_3'", (CONN,)
        )
    with pytest.raises(sqlite3.DatabaseError, match="same owner"):
        _action(at_026, 41, "ready", target="conn_nobody")


def test_a_connection_change_still_cancels_pending_actions(at_026: sqlite3.Connection) -> None:
    _seed(at_026)
    _migrate_027(at_026)
    _action(at_026, 50, "awaiting_approval", capability="calendar_create_event", target=CAL_CONN)
    before = at_026.execute("SELECT state FROM actions WHERE action_id = 'act_50'").fetchone()[0]
    at_026.execute(
        "UPDATE connections SET state = 'paused', updated_at = ? WHERE connection_id = ?",
        (LATER, CAL_CONN),
    )
    row = at_026.execute(
        "SELECT state, cancel_reason FROM actions WHERE action_id = 'act_50'"
    ).fetchone()
    assert before == "awaiting_approval"
    assert tuple(row) == ("cancelled", "connection_unavailable")
    # A dispatched or unknown action keeps its state, so in-flight uncertainty stays visible.
    assert at_026.execute("SELECT state FROM actions WHERE action_id = 'act_7'").fetchone()[0] == (
        "unknown"
    )


def test_erasing_a_source_still_redacts_the_actions_that_cite_it(
    at_026: sqlite3.Connection,
) -> None:
    _seed(at_026)
    at_026.execute("INSERT INTO source_bodies VALUES (?, ?, 'synthetic body')", (OWNER, HASH))
    at_026.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES ('evt_1', ?, ?, 1, 'p1',"
        " 'r1', 'provider_ordered', 'message', 'principal', 'thread', '{}', ?, ?, 'retained')",
        (OWNER, CONN, STAMP, HASH),
    )
    _migrate_027(at_026)
    at_026.execute(
        "UPDATE actions SET evidence_json = ? WHERE action_id = 'act_11'",
        ('[{"source_event_id": "evt_1"}]',),
    )
    at_026.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_1'")
    row = at_026.execute(
        "SELECT state, payload_json, preview, redacted FROM actions WHERE action_id = 'act_11'"
    ).fetchone()
    assert tuple(row) == ("cancelled", None, None, 1)


def test_the_reissue_counter_keeps_counting_where_it_was(at_026: sqlite3.Connection) -> None:
    _seed(at_026)
    seq_before = at_026.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'approval_reissues'"
    ).fetchone()[0]
    assert seq_before == 3  # id 3 was deleted, and must not be handed out again
    _migrate_027(at_026)
    at_026.execute(
        "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
        " new_expires_at, reissued_at) VALUES (?, 'act_2', 'cli', ?, ?, ?)",
        (OWNER, HASH, LATER, STAMP),
    )
    new_id = at_026.execute("SELECT MAX(reissue_id) FROM approval_reissues").fetchone()[0]
    assert new_id == 4


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    store = open_store(tmp_path / "again.db")
    store.close()
    store = open_store(tmp_path / "again.db")
    with store.db.reader() as conn:
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY 1")]
    assert versions == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    store.close()


def test_a_failed_migration_leaves_legacy_alter_table_off(
    at_026: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A migration switches `legacy_alter_table` on around a rename. It is connection state, which
    a ROLLBACK does not undo, so one that fails in between must not leave it on."""
    from pa.db import connection as connection_module

    broken = Migration(
        version=27,
        name="027_broken.sql",
        sql="PRAGMA legacy_alter_table = ON;\nSELECT * FROM no_such_table;\n",
    )
    real = connection_module.load_migrations()
    monkeypatch.setattr(connection_module, "load_migrations", lambda: (*real[:26], broken))
    assert at_026.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    with pytest.raises(sqlite3.OperationalError):
        migrate(at_026)
    assert at_026.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    assert not at_026.in_transaction
    assert at_026.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 26


def test_a_successful_migration_also_leaves_legacy_alter_table_off(
    at_026: sqlite3.Connection,
) -> None:
    migrate(at_026)
    assert at_026.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
