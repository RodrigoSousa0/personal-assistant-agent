"""Make a database look like it is one migration behind, for any newest migration.

Deleting the newest `schema_version` row only fakes an older database when that migration changes
data and nothing else (true for 036, false for 038 and 039). `downgrade_newest` really undoes the
schema of the newest migration, found by diffing two scratch databases built from the shipped
migration files, one at N-1 and one at N.

Limit: data changes of the newest migration (backfills, scrubs) are not undone. That is fine for
the update-safety tests, because the upgrade applies the migration again over the same rows.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from pa.db.connection import SUPPORTED_SCHEMA_VERSION
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]

Objects = dict[tuple[str, str], tuple[str, str]]  # (type, name) -> (table, sql)

_ORDER = {"table": 0, "index": 1, "view": 2, "trigger": 3}


def schema_objects(conn: sqlite3.Connection) -> Objects:
    """Every user table, index, view and trigger with its table and SQL, as stored."""
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
        " WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
    )
    return {(r[0], r[1]): (r[2], r[3]) for r in rows}


def scratch_objects(version: int) -> Objects:
    """The schema a fresh database has after migrations 1..`version`."""
    with tempfile.TemporaryDirectory() as folder:
        conn = _at(Path(folder) / f"at{version}.db", version)
        try:
            return schema_objects(conn)
        finally:
            conn.close()


def downgrade_newest(conn: sqlite3.Connection) -> None:
    """Undo the schema of the newest migration on `conn` and delete its version row.

    `conn` must be in autocommit mode (`isolation_level=None`) on a database at the newest
    version. Everything runs in one transaction with foreign keys off, then they are turned back
    on and checked."""
    newest = SUPPORTED_SCHEMA_VERSION
    before, after = scratch_objects(newest - 1), scratch_objects(newest)
    gone = {k for k in after if k not in before}
    changed = {k for k in after if k in before and after[k] != before[k]}
    tables_changed = {k[1] for k in changed if k[0] == "table"}

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Triggers, indexes and views first, then tables; a replaced table takes its own indexes
        # and triggers with it, and they come back below from the N-1 SQL.
        for kind in ("trigger", "index", "view"):
            for key in sorted(gone | changed):
                if key[0] == kind:
                    conn.execute(f"DROP {kind} IF EXISTS {_quote(key[1])}")
        for name in sorted(k[1] for k in gone if k[0] == "table"):
            conn.execute(f"DROP TABLE IF EXISTS {_quote(name)}")
        for name in sorted(tables_changed):
            keep = [r[1] for r in conn.execute(f"PRAGMA table_info({_quote(name)})")]
            old_columns = _columns_of(before[("table", name)][1])
            shared = [c for c in keep if c in old_columns]
            columns = ", ".join(_quote(c) for c in shared)
            conn.execute(f"CREATE TEMP TABLE dr1c_copy AS SELECT {columns} FROM {_quote(name)}")  # noqa: S608 - names come from sqlite_master
            conn.execute(f"DROP TABLE {_quote(name)}")
            conn.execute(before[("table", name)][1])
            conn.execute(f"INSERT INTO {_quote(name)} ({columns}) SELECT {columns} FROM dr1c_copy")  # noqa: S608 - names come from sqlite_master
            conn.execute("DROP TABLE dr1c_copy")
        present = schema_objects(conn)
        for key in sorted(before, key=lambda k: _ORDER[k[0]]):
            if key not in present:
                conn.execute(before[key][1])
        conn.execute("DELETE FROM schema_version WHERE version = ?", (newest,))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert not problems, f"the downgrade left foreign key violations: {problems}"


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _columns_of(create_sql: str) -> set[str]:
    """Column names of a CREATE TABLE statement, by letting SQLite parse it in memory."""
    scratch = sqlite3.connect(":memory:")
    try:
        scratch.execute(create_sql)
        # Only the table: a UNIQUE constraint adds an `sqlite_autoindex_*` row (`obligations`
        # has two; 040 only adds a column to it).
        (table,) = [
            r[0] for r in scratch.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        return {r[1] for r in scratch.execute(f"PRAGMA table_info({_quote(table)})")}
    finally:
        scratch.close()
