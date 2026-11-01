"""Migration 028: the registered web sites and their pages (D5.7, AD-26).

The migration only adds two tables, two indexes and two erase triggers, so what matters is that it
applies cleanly to an empty database and to a database that was at 027 with data in it (nothing
there may change), that foreign keys and CHECKs hold, that the triggers erase by identity, and that
re-opening a migrated database does nothing. Every fixture is synthetic.
"""

from __future__ import annotations

import sqlite3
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

STAMP = "2026-10-28T08:00:00.000000Z"
OWNER = "owner_028"
OTHER = "owner_028_b"
HASH = "sha256:" + "c" * 64
HOST = "docs.example.org"


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    for statement in _statements(migration.sql):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version VALUES (?, ?)", (migration.version, STAMP))


def _at_027(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    for migration in load_migrations():
        if migration.version > 27:
            break
        _apply(conn, migration)
    return conn


def _site(conn: sqlite3.Connection, owner: str = OWNER, host: str = HOST) -> None:
    conn.execute(
        "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json, refresh_hours,"
        " added_at) VALUES (?, ?, 'https', '/docs', '[\"/docs\"]', 24, ?)",
        (owner, host, STAMP),
    )


def _page(conn: sqlite3.Connection, ref: str, owner: str = OWNER, host: str = HOST) -> None:
    conn.execute(
        "INSERT INTO web_site_pages (owner_id, host, ref, content_hash, changed_at, checked_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (owner, host, ref, HASH, STAMP, STAMP),
    )


def _chunk(conn: sqlite3.Connection, chunk: str, ref: str, owner: str = OWNER) -> None:
    conn.execute(
        "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
        " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
        " chunker_version, created_at) VALUES (?, ?, 'reference', 'web', ?, 0, 0, 5,"
        " '[reference]', 'hello', ?, 2, 1, ?)",
        (chunk, owner, ref, HASH, STAMP),
    )


def _owners(conn: sqlite3.Connection) -> None:
    for owner in (OWNER, OTHER):
        conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))


def _count(conn: sqlite3.Connection, sql: str, *params: object) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def test_it_applies_on_an_empty_database(tmp_path: Path) -> None:
    store = open_store(tmp_path / "fresh.db")
    try:
        with store.db.reader() as conn:
            assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
                SUPPORTED_SCHEMA_VERSION
            )
            names = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE name GLOB '*web_*'")
            }
    finally:
        store.close()
    assert SUPPORTED_SCHEMA_VERSION >= 28
    assert {
        "web_sites",
        "web_site_pages",
        "web_site_pages_age",
        "erase_web_site_chunks",
        "erase_web_page_chunks",
    } <= names


def test_a_database_at_027_keeps_every_row_and_gains_the_tables(tmp_path: Path) -> None:
    conn = _at_027(tmp_path / "at27.db")
    try:
        _owners(conn)
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
            " chunker_version, created_at) VALUES ('chk_old', ?, 'reference', 'web',"
            " 'old.example.org/a', 0, 0, 5, '[reference]', 'hello', ?, 2, 1, ?)",
            (OWNER, HASH, STAMP),
        )
        before = [tuple(r) for r in conn.execute("SELECT * FROM retrieval_chunks")]
        assert not _count(
            conn, "SELECT COUNT(*) FROM sqlite_master WHERE name IN ('web_sites', 'web_site_pages')"
        )

        migrate(conn)

        assert [tuple(r) for r in conn.execute("SELECT * FROM retrieval_chunks")] == before
        assert _count(conn, "SELECT COUNT(*) FROM web_sites") == 0
        assert _count(conn, "SELECT MAX(version) FROM schema_version") == SUPPORTED_SCHEMA_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_foreign_keys_and_checks_hold(tmp_path: Path) -> None:
    store = open_store(tmp_path / "fk.db")
    try:
        with store.writer.transaction() as conn:
            _owners(conn)
            _site(conn)
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            _site(conn, owner="nobody")  # no such owner
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            _page(conn, f"{HOST}/docs/a", host="other.example.org")  # no such site
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            _page(conn, "other.example.org/docs/a")  # the ref must start with the page's host
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            _site(conn, host="Docs.Example.org")  # hosts are stored lower case
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json,"
                " refresh_hours, added_at) VALUES (?, 'a.example.org', 'ftp', '/', '[\"/\"]',"
                " 24, ?)",
                (OWNER, STAMP),
            )
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(  # a refresh time needs its status
                "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json,"
                " refresh_hours, added_at, last_refresh_at) VALUES (?, 'b.example.org', 'https',"
                " '/', '[\"/\"]', 24, ?, ?)",
                (OWNER, STAMP, STAMP),
            )
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            _site(conn)  # the same site twice
        with store.db.reader() as conn:
            assert _count(conn, "SELECT COUNT(*) FROM web_sites") == 1
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        store.close()


def test_the_triggers_erase_a_sites_and_a_pages_chunks_by_identity(tmp_path: Path) -> None:
    store = open_store(tmp_path / "triggers.db")
    try:
        with store.writer.transaction() as conn:
            _owners(conn)
            _site(conn)
            _site(conn, host="docs.example.org.evil.test")  # a host that merely starts the same
            _site(conn, owner=OTHER)
            _page(conn, f"{HOST}/docs/a")
            _page(conn, f"{HOST}/docs/b")
            _chunk(conn, "chk_a", f"{HOST}/docs/a")
            _chunk(conn, "chk_b", f"{HOST}/docs/b")
            _chunk(conn, "chk_x", "docs.example.org.evil.test/docs/a")
            _chunk(conn, "chk_o", f"{HOST}/docs/a", owner=OTHER)

        with store.writer.transaction() as conn:  # a page row takes only its own chunks
            conn.execute("DELETE FROM web_site_pages WHERE ref = ?", (f"{HOST}/docs/a",))
        with store.db.reader() as conn:
            left = {r[0] for r in conn.execute("SELECT chunk_id FROM retrieval_chunks")}
        assert left == {"chk_b", "chk_x", "chk_o"}

        with store.writer.transaction() as conn:  # a site takes its chunks and its pages
            conn.execute("DELETE FROM web_sites WHERE owner_id = ? AND host = ?", (OWNER, HOST))
        with store.db.reader() as conn:
            left = {r[0] for r in conn.execute("SELECT chunk_id FROM retrieval_chunks")}
            assert left == {"chk_x", "chk_o"}  # the lookalike host and the other owner stay
            assert _count(conn, "SELECT COUNT(*) FROM web_site_pages") == 0
    finally:
        store.close()


def test_reopening_a_migrated_database_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "again.db"
    store = open_store(path)
    try:
        with store.writer.transaction() as conn:
            _owners(conn)
            _site(conn)
            _page(conn, f"{HOST}/docs/a")
    finally:
        store.close()

    again = open_store(path)
    try:
        with again.db.reader() as conn:
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_version")]
            assert versions == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
            assert _count(conn, "SELECT COUNT(*) FROM web_sites") == 1
            assert _count(conn, "SELECT COUNT(*) FROM web_site_pages") == 1
    finally:
        again.close()
