"""Opening the database: connection settings, migrations and the schema-version guard.

Every connection (the writer and each reader) enables foreign keys and checks that SQLite
really did; the database runs in WAL mode with `synchronous=FULL`. WAL is durability and
concurrency, not encryption.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.writer import Writer

BUSY_TIMEOUT_MS = 5_000


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str


def load_migrations() -> tuple[Migration, ...]:
    """Migration files `NNN_name.sql` shipped in the package, ordered and gap-free from 1."""
    folder = resources.files("pa.db").joinpath("migrations")
    found = [
        Migration(int(item.name.split("_", 1)[0]), item.name, item.read_text(encoding="utf-8"))
        for item in folder.iterdir()
        if item.name.endswith(".sql")
    ]
    found.sort(key=lambda m: m.version)
    if [m.version for m in found] != list(range(1, len(found) + 1)):
        raise RuntimeError("migration files must be numbered 1..N without gaps")
    return tuple(found)


SUPPORTED_SCHEMA_VERSION = len(load_migrations())


def _statements(sql: str) -> Iterator[str]:
    # Not executescript(): it commits any open transaction first, and a migration must be
    # atomic with its schema_version row. complete_statement() keeps ';' inside literals safe.
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if pending.strip():
        yield pending


def schema_version(conn: sqlite3.Connection) -> int:
    """Highest applied migration; 0 for an empty database."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if has_table is None:
        return 0
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]


def _refuse_newer(found: int) -> None:
    if found > SUPPORTED_SCHEMA_VERSION:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"database schema version {found} is newer than this code supports "
            f"({SUPPORTED_SCHEMA_VERSION}); upgrade the application",
        )


def connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open one connection with the project settings, or raise before any use of the data.

    The schema-version check comes first, so a database written by newer code is refused
    before this code reads or writes a single row (plan 24.8). Autocommit mode: transactions
    are explicit, and only `Writer` starts them.
    """
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "SQLite did not enable foreign keys")
        # Erased source text must not stay readable in freed pages (plan 7 item 5).
        conn.execute("PRAGMA secure_delete = ON")
        if conn.execute("PRAGMA secure_delete").fetchone()[0] != 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "SQLite did not enable secure_delete")
        _refuse_newer(schema_version(conn))
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise PaError(ErrorCategory.INVALID_INPUT, f"database is not in WAL mode ({mode})")
        conn.execute("PRAGMA synchronous = FULL")
        if read_only:
            conn.execute("PRAGMA query_only = ON")
    except BaseException:
        conn.close()
        raise
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """Apply pending migrations in order, all in one transaction with their version rows."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = schema_version(conn)
        _refuse_newer(current)
        for migration in load_migrations():
            if migration.version <= current:
                continue
            for statement in _statements(migration.sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                (migration.version, to_text(datetime.now(UTC))),
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        # A migration turns `legacy_alter_table` on around a table rename. It is connection state,
        # not data, so a ROLLBACK does not undo it, and a migration that failed in between would
        # leave the writer connection renaming tables in the legacy way.
        with contextlib.suppress(sqlite3.Error):
            conn.execute("PRAGMA legacy_alter_table = OFF")


class Database:
    """A migrated database file: the one writer plus short-lived read-only connections."""

    def __init__(self, path: Path) -> None:
        self.path = path
        write_conn = connect(path)
        try:
            migrate(write_conn)
        except BaseException:
            write_conn.close()
            raise
        self.writer = Writer(write_conn)

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.path, read_only=True)
        try:
            yield conn
        finally:
            conn.close()

    def close(self) -> None:
        self.writer.close()
