"""Migration 029: how an action is approved, confirmation tokens, owner notes and chat skills (S0b).

`actions` and `action_receipts` are rebuilt (their capability CHECKs gain `calendar_delete_event`,
and `actions` gains six columns), so what must survive is the point: every row of the eight tables
keeps its values and its `rowid` position in every state, the triggers and indexes still do their
jobs (migration 028's included), the AUTOINCREMENT counter keeps counting, and
`PRAGMA foreign_key_check` stays empty. The database is built at version 28 with real migrations,
then 029 is applied to the populated file. Every fixture is synthetic.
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
from tests.integration.test_migration_027 import (
    CAL_CONN,
    CONN,
    HASH,
    LATER,
    OWNER,
    STAMP,
    STATES,
    TABLES,
    _action,  # pyright: ignore[reportPrivateUsage]  # the same synthetic rows, one definition
    _seed,  # pyright: ignore[reportPrivateUsage]
)

OLD_COLUMNS = (
    "owner_id, action_id, capability, capability_version, payload_schema_version, policy_revision,"
    " logical_effect_key, effect_occurrence, payload_hash, payload_json, preview, evidence_json,"
    " obligation_id, obligation_revision, state, nonce_hash, attempts, redacted, created_at,"
    " expires_at, updated_at, target_connection_id, target_connection_generation, cancel_reason"
)
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "src" / "pa" / "db" / "migrations"


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _at(path: Path, version: int) -> sqlite3.Connection:
    conn = connect(path)
    for migration in load_migrations():
        if migration.version > version:
            break
        _apply(conn, migration)
    return conn


def _migrate_029(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        _apply(conn, next(m for m in load_migrations() if m.version == 29))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


@pytest.fixture
def at_028(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at28.db", 28)
    yield conn
    conn.close()


def _dump_old(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    """Every row of the eight tables, in rowid order, with `actions` limited to the columns that
    existed before this migration."""
    dump: dict[str, list[tuple[object, ...]]] = {}
    for table in TABLES:
        columns = OLD_COLUMNS if table == "actions" else "*"
        dump[table] = [
            tuple(r)
            for r in conn.execute(f"SELECT rowid, {columns} FROM {table} ORDER BY rowid")  # noqa: S608  # fixed names
        ]
    return dump


def _triggers(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    return {
        r["name"]: re.sub(r"\s+", " ", r["sql"])
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
        )
    }


def _indexes(conn: sqlite3.Connection, table: str) -> set[str]:
    return {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?"
            " AND sql IS NOT NULL",
            (table,),
        )
    }


def test_it_is_the_next_migration_after_028_and_a_fresh_database_gets_it(tmp_path: Path) -> None:
    versions = [m.version for m in load_migrations()]
    assert versions == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert SUPPORTED_SCHEMA_VERSION >= 29
    assert any(m.name.startswith("028_") for m in load_migrations())
    store = open_store(tmp_path / "fresh.db")
    with store.db.reader() as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
            SUPPORTED_SCHEMA_VERSION
        )
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    store.close()
    assert {
        "confirmation_tokens",
        "owner_notes",
        "owner_note_history",
        "owner_note_derivations",
        "chat_skills",
        "chat_skill_history",
        "chat_skill_derivations",
    } <= names


def test_every_row_in_every_state_survives_at_its_position_and_gets_its_path_origin(
    at_028: sqlite3.Connection,
) -> None:
    ids = _seed(at_028)
    assert {r["state"] for r in at_028.execute("SELECT state FROM actions")} == set(STATES)
    assert len(ids) == 11
    before = _dump_old(at_028)
    assert all(before[table] for table in TABLES)  # nothing is trivially empty
    assert any(int(str(row[0])) > len(before["actions"]) for row in before["actions"])  # a gap
    assert at_028.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 28

    _migrate_029(at_028)

    assert _dump_old(at_028) == before
    assert at_028.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 29
    assert at_028.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_028.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_028.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert at_028.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    assert [
        r[0] for r in at_028.execute("SELECT name FROM sqlite_master WHERE name LIKE 'keep_%'")
    ] == []
    for row in at_028.execute(
        "SELECT capability, origin, approval_mode, turn_id, tainted, has_other_attendees,"
        " task_ref, obligation_id FROM actions"
    ):
        notice = row["capability"] == "notify_owner"
        assert row["origin"] == ("notification" if notice else "worker")
        assert row["approval_mode"] == ("automatic" if notice else "exact")
        assert (row["turn_id"], row["tainted"], row["has_other_attendees"]) == (None, 0, 0)
        assert row["task_ref"] == row["obligation_id"]


def test_the_triggers_and_indexes_come_back_and_028s_trigger_is_unchanged(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    before = _triggers(at_028, "actions")
    indexes_before = _indexes(at_028, "actions")
    assert set(before) == {
        "actions_target_connection_valid",
        "actions_target_connection_fixed",
        "redact_sites_proposals",
    }
    others_before = {
        r["name"]: re.sub(r"\s+", " ", r["sql"])
        for r in at_028.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name <> 'actions'"
        )
    }
    _migrate_029(at_028)
    after = _triggers(at_028, "actions")
    assert set(after) == set(before) | {"actions_approval_basis_fixed"}
    for name in before:
        assert after[name] == before[name], name
    assert _indexes(at_028, "actions") == indexes_before | {"actions_owner_origin"}
    others_after = {
        name: sql
        for name, sql in (
            (r["name"], re.sub(r"\s+", " ", r["sql"]))
            for r in at_028.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
                " AND tbl_name <> 'actions'"
            )
        )
        if name in others_before
    }
    assert others_after == others_before  # every trigger on another table, byte for byte
    assert set(others_before) <= set(others_after)


def test_the_capability_checks_gain_the_delete_and_still_refuse_anything_else(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    _migrate_029(at_028)
    _action(at_028, 20, "awaiting_approval", capability="calendar_delete_event", target=CAL_CONN)
    at_028.execute(
        "INSERT INTO action_receipts VALUES ('rcpt_d', ?, 'act_20', ?, 'calendar_delete_event',"
        " 'domain_completed', 'action_caused', 'ref', 'calendar.readback_deleted', ?)",
        (OWNER, HASH, LATER),
    )
    with pytest.raises(sqlite3.IntegrityError):
        _action(at_028, 21, "ready", capability="pay_bill")
    with pytest.raises(sqlite3.IntegrityError):
        at_028.execute(
            "INSERT INTO action_receipts VALUES ('rcpt_x', ?, 'act_20', ?, 'pay_bill', 'accepted',"
            " 'action_caused', 'ref', 'v', ?)",
            (OWNER, HASH, LATER),
        )
    assert at_028.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_old_triggers_still_do_their_jobs_after_the_rebuild(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    _migrate_029(at_028)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
        at_028.execute(
            "UPDATE actions SET target_connection_id = ? WHERE action_id = 'act_3'", (CONN,)
        )
    with pytest.raises(sqlite3.IntegrityError, match="same owner"):
        _action(at_028, 30, "ready", target="conn_nobody")
    # The effect reservation index still reserves a ready effect once.
    _action(at_028, 31, "ready")
    with pytest.raises(sqlite3.IntegrityError):
        at_028.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, state, attempts, redacted,"
            " created_at, expires_at, updated_at) SELECT owner_id, 'act_dup', capability,"
            " capability_version, payload_schema_version, policy_revision, logical_effect_key,"
            " effect_occurrence, payload_hash, payload_json, preview, evidence_json, 'ready', 0,"
            " 0, created_at, expires_at, updated_at FROM actions WHERE action_id = 'act_31'"
        )


def test_migration_028s_proposal_redaction_still_fires_on_the_rebuilt_table(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    _migrate_029(at_028)
    payload = '{"arguments": {"template": "sites_proposal", "text": "code 123456"}}'
    _action(at_028, 40, "ready", capability="notify_owner")
    at_028.execute(
        "UPDATE actions SET payload_json = ?, preview = 'code 123456' WHERE action_id = 'act_40'",
        (payload,),
    )
    at_028.execute("UPDATE actions SET state = 'dispatching' WHERE action_id = 'act_40'")
    at_028.execute("UPDATE actions SET state = 'confirmed' WHERE action_id = 'act_40'")
    row = at_028.execute(
        "SELECT payload_json, preview, redacted FROM actions WHERE action_id = 'act_40'"
    ).fetchone()
    assert (row["payload_json"], row["preview"], row["redacted"]) == (None, None, 1)


def test_the_erasure_triggers_of_other_migrations_still_reach_the_rebuilt_table(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    _migrate_029(at_028)
    assert at_028.execute(
        "SELECT 1 FROM sqlite_master WHERE name='erase_action_payloads'"
    ).fetchone()
    at_028.execute(
        "INSERT INTO connections VALUES ('conn_src', ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (OWNER, STAMP, STAMP),
    )
    ev = '[{"source_event_id": "evt_src", "revision": "1", "provider_id": "m1"}]'
    _action(at_028, 50, "awaiting_approval", capability="calendar_move_event", target=CAL_CONN)
    at_028.execute("UPDATE actions SET evidence_json = ? WHERE action_id = 'act_50'", (ev,))
    at_028.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES ('evt_src', ?, 'conn_src', 1,"
        " 'm1', '1', 'provider_ordered', 'message', 'p', 'r', '{}', ?, ?, 'retained')",
        (OWNER, STAMP, HASH),
    )
    at_028.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_src'")
    row = at_028.execute(
        "SELECT state, redacted, payload_json FROM actions WHERE action_id = 'act_50'"
    ).fetchone()
    assert (row["state"], row["redacted"], row["payload_json"]) == ("cancelled", 1, None)


def test_the_reissue_counter_keeps_counting(at_028: sqlite3.Connection) -> None:
    _seed(at_028)
    _migrate_029(at_028)
    cursor = at_028.execute(
        "INSERT INTO approval_reissues (owner_id, action_id, channel, replaced_nonce_hash,"
        " new_expires_at, reissued_at) VALUES (?, 'act_2', 'cli', ?, ?, ?)",
        (OWNER, HASH, LATER, STAMP),
    )
    assert cursor.lastrowid == 4  # the counter was at 3 before


def test_the_new_columns_default_to_the_conservative_path_for_an_old_style_insert(
    at_028: sqlite3.Connection,
) -> None:
    """A writer that does not know the columns (old code, or a test helper) stores a worker
    proposal that needs the exact approval."""
    _seed(at_028)
    _migrate_029(at_028)
    _action(at_028, 60, "awaiting_approval", capability="calendar_create_event", target=CAL_CONN)
    row = at_028.execute(
        "SELECT origin, approval_mode, tainted, has_other_attendees, turn_id FROM actions"
        " WHERE action_id = 'act_60'"
    ).fetchone()
    assert tuple(row) == ("worker", "exact", 0, 0, None)


def test_a_failed_029_changes_nothing(
    at_028: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(at_028)
    before = _dump_old(at_028)
    broken = Migration(29, "029_broken.sql", "DROP TABLE actions;\nSELECT * FROM no_such_table;\n")
    from pa.db import connection as connection_module

    real = connection_module.load_migrations()
    monkeypatch.setattr(connection_module, "load_migrations", lambda: (*real[:28], broken))
    with pytest.raises(sqlite3.Error):
        migrate(at_028)
    assert at_028.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
    assert not at_028.in_transaction
    assert _dump_old(at_028) == before
    assert at_028.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 28


def test_the_real_migrate_applies_029_to_a_populated_028_database(
    at_028: sqlite3.Connection,
) -> None:
    _seed(at_028)
    before = _dump_old(at_028)
    migrate(at_028)
    assert _dump_old(at_028) == before
    assert at_028.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
        SUPPORTED_SCHEMA_VERSION
    )
    assert at_028.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_029_file_is_the_one_after_028() -> None:
    names = sorted(p.name for p in MIGRATIONS_DIR.glob("*.sql"))
    assert names[27].startswith("028_") and names[28].startswith("029_")


def test_a_derivation_row_is_not_tied_to_its_note_so_nothing_cascades_it_away(
    at_028: sqlite3.Connection,
) -> None:
    """B1: erasure finds the history of a forgotten or evicted note through its derivation rows,
    so deleting the note row must leave them (no foreign key, no cascade)."""
    _migrate_029(at_028)
    for table in ("owner_note_derivations", "chat_skill_derivations"):
        assert list(at_028.execute(f"PRAGMA foreign_key_list({table})")) == [], table
    at_028.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
    at_028.execute(
        "INSERT INTO owner_notes (owner_id, note_id, kind, text, source, turn_id, created_at,"
        " updated_at, last_used_at) VALUES (?, 'note_1', 'note', 'x', 'owner_stated', 't', ?, ?,"
        " ?)",
        (OWNER, STAMP, STAMP, STAMP),
    )
    at_028.execute(
        "INSERT INTO owner_note_derivations VALUES (?, 'note_1', 'event:evt_1')", (OWNER,)
    )
    at_028.execute("DELETE FROM owner_notes WHERE note_id = 'note_1'")
    assert at_028.execute("SELECT COUNT(*) FROM owner_note_derivations").fetchone()[0] == 1
    assert at_028.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_erasure_triggers_scrub_history_by_note_identity_in_sql(
    at_028: sqlite3.Connection,
) -> None:
    """The scrub is in the database, not only in the service: raw rows are enough."""
    _seed(at_028)
    _migrate_029(at_028)
    at_028.execute(
        "INSERT INTO connections VALUES ('conn_n', ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (OWNER, STAMP, STAMP),
    )
    at_028.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES ('evt_n', ?, 'conn_n', 1,"
        " 'm', '1', 'provider_ordered', 'message', 'p', 'r', '{}', ?, ?, 'retained')",
        (OWNER, STAMP, HASH),
    )
    at_028.execute(
        "INSERT INTO owner_note_derivations VALUES (?, 'note_gone', 'event:evt_n')", (OWNER,)
    )
    at_028.execute(
        "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text, at,"
        " turn_id) VALUES (?, 'note_gone', 'forget', 'note', 'Secretword', NULL, ?, 't')",
        (OWNER, STAMP),
    )
    at_028.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_n'")
    row = at_028.execute("SELECT before_text, after_text FROM owner_note_history").fetchone()
    assert (row["before_text"], row["after_text"]) == (None, None)
    assert at_028.execute("SELECT COUNT(*) FROM owner_note_derivations").fetchone()[0] == 0
