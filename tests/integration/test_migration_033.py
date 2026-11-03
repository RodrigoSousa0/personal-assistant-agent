"""Migration 033: MCP servers the owner added, their tools and the record of their calls (D11.7e).

It applies on top of 032 to an empty database and to one with data (nothing there changes), its
CHECKs hold, forgetting a server cascades to its tools and calls, and the trigger erases a stored
reply that cited one of the server's calls, by the exact prefix and for that server only. Every
fixture is synthetic.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.db.connection import SUPPORTED_SCHEMA_VERSION, load_migrations, schema_version
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-03T09:00:00.000000Z"
HASH = "sha256:" + "d" * 64


@pytest.fixture
def at_032(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at32.db", 32)
    yield conn
    conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    _apply(conn, next(m for m in load_migrations() if m.version == 33))


def _server(conn: sqlite3.Connection, name: str = "weather", owner: str = "o1") -> None:
    conn.execute("INSERT OR IGNORE INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO mcp_servers (owner_id, name, transport, program, args_json, program_sha256,"
        " env_json, secret_env_json, added_at) VALUES (?, ?, 'stdio', '/opt/x/prog', '[]', ?,"
        " '{}', '[]', ?)",
        (owner, name, HASH, STAMP),
    )


def _tool(conn: sqlite3.Connection, tool: str = "forecast", server: str = "weather") -> None:
    conn.execute(
        "INSERT INTO mcp_tools (owner_id, server, name, descriptor_hash, looks_like,"
        " descriptor_json) VALUES ('o1', ?, ?, ?, 'reads', '{}')",
        (server, tool, HASH),
    )


def test_the_migration_is_numbered_033_and_applies_on_top_of_032(
    at_032: sqlite3.Connection,
) -> None:
    assert [m.version for m in load_migrations()][32] == 33
    assert schema_version(at_032) == 32
    assert at_032.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_servers'").fetchone() is None

    _migrate(at_032)

    assert schema_version(at_032) == 33 <= SUPPORTED_SCHEMA_VERSION
    names = {r[0] for r in at_032.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"mcp_servers", "mcp_tools", "mcp_calls"} <= names
    assert at_032.execute("PRAGMA foreign_key_check").fetchall() == []


def test_existing_rows_are_untouched(at_032: sqlite3.Connection) -> None:
    at_032.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    before = [tuple(r) for r in at_032.execute("SELECT * FROM owners")]
    _migrate(at_032)
    assert [tuple(r) for r in at_032.execute("SELECT * FROM owners")] == before


def test_checks_refuse_bad_names_states_and_a_tool_on_without_a_label(
    at_032: sqlite3.Connection,
) -> None:
    _migrate(at_032)
    for bad in ("W", "a", "has space", "Up", "9lives", "x" * 25, "under_score"):
        with pytest.raises(sqlite3.IntegrityError):
            _server(at_032, bad)
    _server(at_032)
    with pytest.raises(sqlite3.IntegrityError):  # the owner's key is unique per server
        _server(at_032)
    with pytest.raises(sqlite3.IntegrityError):  # a script path without its hash
        at_032.execute("UPDATE mcp_servers SET script_path = '/a/b.py'")
    with pytest.raises(sqlite3.IntegrityError):  # a tool cannot be on without the owner's words
        at_032.execute(
            "INSERT INTO mcp_tools (owner_id, server, name, descriptor_hash, state, looks_like,"
            " descriptor_json) VALUES ('o1', 'weather', 'forecast', ?, 'on', 'reads', '{}')",
            (HASH,),
        )
    with pytest.raises(sqlite3.IntegrityError):  # refused needs a reason, and only refused has one
        at_032.execute(
            "INSERT INTO mcp_tools (owner_id, server, name, descriptor_hash, state, looks_like,"
            " descriptor_json) VALUES ('o1', 'weather', 'set_x', ?, 'refused', 'changes', '{}')",
            (HASH,),
        )
    with pytest.raises(sqlite3.IntegrityError):  # a tool of a server that does not exist
        _tool(at_032, "x", "nothing")


def test_forgetting_a_server_removes_its_tools_and_calls_and_no_other_servers(
    at_032: sqlite3.Connection,
) -> None:
    _migrate(at_032)
    _server(at_032, "weather")
    _server(at_032, "notes")
    _tool(at_032, "forecast", "weather")
    _tool(at_032, "search", "notes")
    for server in ("weather", "notes"):
        at_032.execute(
            "INSERT INTO mcp_calls VALUES ('o1', ?, ?, 'x', ?, 'answered', 5, 10, ?, ?)",
            (f"mcpcall_{server}", server, STAMP, HASH, HASH),
        )

    at_032.execute("DELETE FROM mcp_servers WHERE owner_id='o1' AND name='weather'")

    assert [r[0] for r in at_032.execute("SELECT server FROM mcp_tools")] == ["notes"]
    assert [r[0] for r in at_032.execute("SELECT server FROM mcp_calls")] == ["notes"]


def test_a_reply_that_cited_the_server_is_erased_by_trigger_and_others_stay(
    at_032: sqlite3.Connection,
) -> None:
    _migrate(at_032)
    _server(at_032, "weather")
    _server(at_032, "weather2")
    conn = at_032
    cols = [r[1] for r in conn.execute("PRAGMA table_info(conversation_turns)")]
    assert "cited_json" in cols
    # The trigger reads the two JSON columns and nothing else, so the turns are seeded without
    # the session and event rows they would reference.
    conn.execute("PRAGMA foreign_keys=OFF")
    for seq, cited in enumerate(
        (
            '["mcp_call:weather:mcpcall_1"]',
            '["mcp_call:weather2:mcpcall_2"]',
            '["reference:docs.example.org/a"]',
        ),
        start=1,
    ):
        conn.execute(
            "INSERT INTO conversation_turns (seq, owner_id, session_id, role, text, event_id,"
            " reply_to_seq, cited_json, plan_json, created_at) VALUES (?, 'o1', 's1',"
            " 'owner', 'q', ?, NULL, NULL, NULL, ?)",
            (seq * 10, f"evt_{seq}", STAMP),
        )
        conn.execute(
            "INSERT INTO conversation_turns (seq, owner_id, session_id, role, text, event_id,"
            " reply_to_seq, cited_json, plan_json, created_at) VALUES (?, 'o1', 's1',"
            " 'assistant', 'the forecast says rain', NULL, ?, ?, '{\"outcome\":\"answered\"}', ?)",
            (seq * 10 + 1, seq * 10, cited, STAMP),
        )

    conn.execute("DELETE FROM mcp_servers WHERE owner_id='o1' AND name='weather'")

    texts = {
        r["seq"]: (r["text"], r["cited_json"])
        for r in conn.execute(
            "SELECT seq, text, cited_json FROM conversation_turns WHERE role='assistant'"
        )
    }
    assert texts[11] == ("[erased]", "[]")  # exact `weather`, not `weather2`
    assert texts[21][0] == "the forecast says rain"
    assert texts[31][0] == "the forecast says rain"
