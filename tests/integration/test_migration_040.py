"""Migration 040 (DR1a-2): the owner-task rule stored once as `obligations.origin` and read once.

Migration 037 inlined "non-empty evidence and every provider ID GLOBs `owner_command:task:*`"
into three erasure triggers and 038 copied it into a fourth. 040 backfills a write-once
`obligations.origin` column with that predicate, adds the `chat_erasable_obligations` view and
recreates the four triggers with their chat-wide clause reading it. These tests seed every
evidence shape of `test_migration_037.py` **at version 39** (a raw insert after 040 gets `source`,
so it would not test the backfill), then migrate, and check that the triggers select and change
exactly what they did under 037 and 038 (acceptance items 1-7 and 12 of the DR1a-2 brief; the
repository's half is in `test_obligation_origin.py`). Every fixture is synthetic.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.models import EvidenceRef, Obligation, is_owner_authored
from pa.db import connection as db_connection
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    connect,
    load_migrations,
    migrate,
    schema_version,
)
from tests.integration.schema_support import schema_objects
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_migration_037 import (
    CHAT,
    CHAT_CLAUSE,
    CONN,
    ERASED_CHAT_MESSAGE,
    FAMILY,
    LABEL,
    NEXT,
    OWNER,
    OWNER_AUTHORED_EXCEPTION,
    OWNER_TASK_EVENT,
    SHAPES,
    STAMP,
    TITLE,
    Shape,
    _erase,  # pyright: ignore[reportPrivateUsage]  # the same synthetic world, one definition
    _expected_reach,  # pyright: ignore[reportPrivateUsage]
    _pending_action,  # pyright: ignore[reportPrivateUsage]
    _reached,  # pyright: ignore[reportPrivateUsage]
    _reference,  # pyright: ignore[reportPrivateUsage]
    _seed,  # pyright: ignore[reportPrivateUsage]
    _sql_only,  # pyright: ignore[reportPrivateUsage]
    _triggers,  # pyright: ignore[reportPrivateUsage]
)

TRIGGERS = (
    "erase_obligation_and_run_text",
    "record_obligation_redaction",
    "erase_action_payloads",
    "erase_obligation_step_labels",
)
FAMILY_MESSAGE = "evt_family_9"  # a family-chat message that one obligation (family_chat) cites
ERASED_EVENTS = (ERASED_CHAT_MESSAGE, OWNER_TASK_EVENT, FAMILY_MESSAGE)
OLD_CLAUSE = f"{CHAT_CLAUSE} {OWNER_AUTHORED_EXCEPTION})"
NEW_CLAUSE = (
    "obligation_id IN ( SELECT obligation_id FROM chat_erasable_obligations"
    " WHERE owner_id = NEW.owner_id AND connection_id = NEW.connection_id"
    " AND resource_id = NEW.resource_id )"
)
CUSTOM_LABEL = "Synthetic custom step"
RUN_OUTPUT = json.dumps({"title": "Synthetic cached output"})
WINDOWS = {"win_chat": CHAT, "win_family": FAMILY, "win_other": "chat_other"}
# A third party's provider ID that imitates the owner-task prefix: 037's look-alikes, plus
# invisible characters inside or before the prefix. Each one must stay `source`.
LOOKALIKES = (
    "owner_command_task:aa",
    "ownerXcommand:task:aa",
    "OWNER_COMMAND:TASK:aa",
    "tg:owner_command:task:aa",
    "owner_command:taskaa",
    "owner​_command:task:aa",
    "owner_command‌:task:aa",
    "owner_command:‍task:aa",
    "owner_command:task⁠:aa",
    "﻿owner_command:task:aa",
    "owner_com­mand:task:aa",
    " owner_command:task:aa",
)


# --- the world at 039 -------------------------------------------------------------------------


def _seed_steps_and_runs(conn: sqlite3.Connection) -> None:
    """Per shape, one custom step (the owner's words, redacted with the title) and one typed step
    (no text, always kept); and a cached run in the control chat, the family chat and a third
    chat, whose output only an erasure in its own chat drops."""
    for shape in SHAPES:
        for ordinal, kind, label, origin in (
            (1, "custom", CUSTOM_LABEL, "owner"),
            (2, "check_calendar", None, "template"),
        ):
            conn.execute(
                "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind,"
                " label, due_offset_days, state, origin, obligation_revision, revision,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, NULL, 'todo', ?, 1, 1, ?, ?)",
                (
                    f"stp_{shape.name}_{ordinal}",
                    OWNER,
                    shape.obligation_id,
                    ordinal,
                    kind,
                    label,
                    origin,
                    STAMP,
                    STAMP,
                ),
            )
    conn.execute(
        "INSERT INTO episodes (episode_id, owner_id, max_calls, max_active_ms, max_repairs,"
        " calls_used, active_ms_used, repairs_used, cancelled, created_at, updated_at)"
        " VALUES ('ep_040', ?, 8, 120000, 2, 1, 10, 0, 0, ?, ?)",
        (OWNER, STAMP, STAMP),
    )
    for window, chat in WINDOWS.items():
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window, OWNER, CONN, chat, STAMP, STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO runs (run_id, owner_id, episode_id, job_id, window_id, status, model_id,"
            " prompt_version, model_calls, started_at, ended_at, output_json)"
            " VALUES (?, ?, 'ep_040', NULL, ?, 'completed', 'synthetic', 'v1', 1, ?, ?, ?)",
            (f"run_{window}", OWNER, window, STAMP, STAMP, RUN_OUTPUT),
        )


def _seed_lookalikes(conn: sqlite3.Connection) -> None:
    """One control-chat obligation per look-alike provider ID; each points at the owner-task
    event, so only the provider ID could ever make it look like the owner's."""
    for n, provider_id in enumerate(LOOKALIKES, start=1):
        _obligation(
            conn,
            OWNER,
            CONN,
            f"obl_lookalike_{n}",
            CHAT,
            [_reference("owner_command:task:aa") | {"provider_id": provider_id}],
            900 + n,
        )


def _obligation(
    conn: sqlite3.Connection,
    owner: str,
    connection_id: str,
    obligation_id: str,
    chat: str,
    evidence: list[dict[str, object]],
    n: int,
) -> None:
    conn.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
        " next_action, closure, receipt_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'other', ?, 'active', 0, ?, ?, 1, ?, 'owner_verified', NULL,"
        " ?, ?)",
        (
            obligation_id,
            owner,
            f"sha256:{n:064x}",
            connection_id,
            chat,
            TITLE,
            json.dumps({"label": LABEL, "uncertain": True}),
            json.dumps(evidence),
            NEXT,
            STAMP,
            STAMP,
        ),
    )


def _owner_with_connection(conn: sqlite3.Connection, owner: str, connection_id: str) -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (connection_id, owner, STAMP, STAMP),
    )


def _event(
    conn: sqlite3.Connection,
    owner: str,
    connection_id: str,
    event_id: str,
    provider: str,
    chat: str,
) -> None:
    body = f"Synthetic line of {event_id}"
    conn.execute(
        "INSERT OR IGNORE INTO source_bodies VALUES (?, ?, ?)", (owner, content_hash(body), body)
    )
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, ?, '1',"
        " 'provider_ordered', 'message', 'principal', ?, '{}', ?, ?, 'retained')",
        (event_id, owner, connection_id, provider, chat, STAMP, content_hash(body)),
    )


def _ref(event_id: str, provider_id: str) -> dict[str, object]:
    return _reference("tg:5551") | {"source_event_id": event_id, "provider_id": provider_id}


def _build_039(path: Path) -> sqlite3.Connection:
    conn = _at(path, 39)
    assert schema_version(conn) == 39
    _seed(conn)
    _seed_steps_and_runs(conn)
    return conn


def _migration(version: int) -> Migration:
    return next(m for m in load_migrations() if m.version == version)


def _upgrade(conn: sqlite3.Connection) -> None:
    _apply(conn, _migration(40))
    assert schema_version(conn) == 40


@pytest.fixture
def at_039(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _build_039(tmp_path / "at39.db")
    yield conn
    conn.close()


@pytest.fixture
def upgraded(at_039: sqlite3.Connection) -> sqlite3.Connection:
    _upgrade(at_039)
    return at_039


# --- selections read from the trigger bodies themselves ---------------------------------------


def _chat_selection(body: str) -> str:
    """The obligation selection of a trigger body, comments dropped: the parenthesised clause
    after `WHERE owner_id = NEW.owner_id AND (` whose first alternative is the chat-wide one."""
    sql = re.sub(r"--[^\n]*", "", body)
    marker = "WHERE owner_id = NEW.owner_id AND ("
    for match in re.finditer(re.escape(marker), sql):
        start = match.end()
        if sql[start:].lstrip().startswith(("(connection_id", "obligation_id IN (")):
            depth, at = 1, start
            while depth:
                depth += {"(": 1, ")": -1}.get(sql[at], 0)
                at += 1
            return sql[start : at - 1]
    raise AssertionError("the trigger has no chat-wide obligation selection")


def _selected(conn: sqlite3.Connection, body: str, event_id: str) -> set[str]:
    """What the trigger's obligation selection picks for an erasure of `event_id`, run as a
    plain query (nothing is erased)."""
    event = conn.execute(
        "SELECT owner_id, connection_id, resource_id, event_id FROM source_events"
        " WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    clause = re.sub(r"NEW\.(\w+)", r":\1", _chat_selection(body))
    rows = conn.execute(
        f"SELECT obligation_id FROM obligations WHERE owner_id = :owner_id AND ({clause})",  # noqa: S608  # the clause is the migration's own SQL
        dict(event),
    )
    return {r[0] for r in rows}


def test_it_is_the_next_migration_after_039_and_the_schema_version_follows() -> None:
    migrations = load_migrations()
    assert [m.version for m in migrations] == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert SUPPORTED_SCHEMA_VERSION >= 40
    assert migrations[39].name == "040_obligation_origin.sql"


# --- item 1: selection equivalence ------------------------------------------------------------


def test_every_trigger_selects_after_040_exactly_what_037_selected_at_039(
    at_039: sqlite3.Connection,
) -> None:
    """For each erased event, 037's (and 038's) inline predicate on the database at 039 and the
    view plus the cites clause after 040 pick the same obligations, and both are the rule."""
    _seed_lookalikes(at_039)
    old_bodies = _triggers(at_039)
    before = {
        (name, event): _selected(at_039, old_bodies[name], event)
        for name in TRIGGERS
        for event in ERASED_EVENTS
    }

    _upgrade(at_039)

    new_bodies = _triggers(at_039)
    assert all(old_bodies[name] != new_bodies[name] for name in TRIGGERS)
    lookalikes = {f"obl_lookalike_{n}" for n in range(1, len(LOOKALIKES) + 1)}
    for event in ERASED_EVENTS:
        expected = {s.obligation_id for s in SHAPES if _expected_reach(s, event)}
        # The look-alikes are third-party rows of the control chat that cite the owner-task event.
        if event != FAMILY_MESSAGE:
            expected |= lookalikes
        for name in TRIGGERS:
            after = _selected(at_039, new_bodies[name], event)
            assert before[(name, event)] == expected == after, (name, event)


# --- item 2: effect equivalence (differential) ------------------------------------------------


def _effects(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    """Every row the four triggers may write, without the redaction's wall-clock time."""
    queries = {
        "obligations": "SELECT obligation_id, title, json_extract(due_json, '$.label'),"
        " next_action, revision, state FROM obligations ORDER BY obligation_id",
        "obligation_redactions": "SELECT owner_id, obligation_id, obligation_revision,"
        " source_event_id FROM obligation_redactions ORDER BY obligation_id, source_event_id",
        "actions": "SELECT action_id, state, redacted, payload_json, preview FROM actions"
        " ORDER BY action_id",
        "obligation_steps": "SELECT step_id, kind, label FROM obligation_steps ORDER BY step_id",
        "runs": "SELECT run_id, output_json FROM runs ORDER BY run_id",
    }
    return {name: [tuple(r) for r in conn.execute(sql)] for name, sql in queries.items()}


@pytest.fixture
def twins(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    """One fixture seeded at 039, copied byte for byte; the copy is migrated to 040."""
    at_39 = _build_039(tmp_path / "twin39.db")
    _seed_lookalikes(at_39)
    with closing(sqlite3.connect(tmp_path / "twin40.db")) as copy:
        at_39.backup(copy)
    at_40 = connect(tmp_path / "twin40.db")
    assert _effects(at_40) == _effects(at_39)
    _upgrade(at_40)
    yield at_39, at_40
    at_39.close()
    at_40.close()


def _forget(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE connections SET state = 'forgotten' WHERE connection_id = ?", (CONN,))


@pytest.mark.parametrize("erasure", [*ERASED_EVENTS, "forget_connection"])
def test_the_same_erasure_changes_the_same_rows_at_039_and_at_040(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], erasure: str
) -> None:
    at_39, at_40 = twins
    before = _effects(at_39)
    for conn in twins:
        if erasure == "forget_connection":
            _forget(conn)
        else:
            _erase(conn, erasure)

    assert _effects(at_40) == _effects(at_39)
    # Not vacuous: the erasure redacted something, and the owner's own tasks survive a chat
    # erasure.
    assert _effects(at_39) != before
    if erasure == ERASED_CHAT_MESSAGE:
        redacted = {r[0] for r in _effects(at_40)["obligations"] if r[1] == "Source erased"}
        assert "obl_chat_message" in redacted and "obl_owner_task" not in redacted


# --- item 3: the backfill ---------------------------------------------------------------------

OWNER_B = "owner_040_b"  # only extracted rows
OWNER_C = "owner_040_c"  # one owner task


def _seed_other_owners(conn: sqlite3.Connection) -> None:
    for owner, connection_id in ((OWNER_B, "conn_040_b"), (OWNER_C, "conn_040_c")):
        _owner_with_connection(conn, owner, connection_id)
        _event(conn, owner, connection_id, f"evt_{owner}_msg", "tg:77", "chat_x")
        _event(conn, owner, connection_id, f"evt_{owner}_task", "owner_command:task:cc", "chat_x")
    _obligation(
        conn, OWNER_B, "conn_040_b", "obl_b_extracted", "chat_x", [_ref("evt_x", "tg:77")], 801
    )
    _obligation(
        conn,
        OWNER_C,
        "conn_040_c",
        "obl_c_task",
        "chat_x",
        [_ref(f"evt_{OWNER_C}_task", "owner_command:task:cc")],
        802,
    )
    _obligation(conn, OWNER_C, "conn_040_c", "obl_c_extracted", "chat_x", [_ref("e", "tg:7")], 803)


def _epochs(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT owner_id, epoch FROM context_versions")}


def _origins(conn: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT obligation_id, origin FROM obligations")}


def test_the_backfill_stores_the_rule_of_is_owner_authored_and_bumps_each_owner_task_once(
    at_039: sqlite3.Connection,
) -> None:
    _seed_lookalikes(at_039)
    _seed_other_owners(at_039)
    epochs = _epochs(at_039)

    _upgrade(at_039)

    origins = _origins(at_039)
    for shape in SHAPES:
        assert origins[shape.obligation_id] == ("owner" if shape.owner_authored else "source")
        if None not in shape.provider_ids:
            refs = tuple(EvidenceRef.model_validate(_reference(p)) for p in shape.provider_ids)
            code = is_owner_authored(Obligation.model_construct(evidence=refs))
            assert (origins[shape.obligation_id] == "owner") is code, shape.name
    assert origins["obl_reference_without_provider_id"] == "source"
    assert origins["obl_no_evidence"] == "source"
    for n in range(1, len(LOOKALIKES) + 1):
        assert origins[f"obl_lookalike_{n}"] == "source", LOOKALIKES[n - 1]
    assert (origins["obl_b_extracted"], origins["obl_c_task"], origins["obl_c_extracted"]) == (
        "source",
        "owner",
        "source",
    )
    owner_rows = sum(shape.owner_authored for shape in SHAPES)
    assert owner_rows == 3
    assert _epochs(at_039) == epochs | {
        OWNER: epochs[OWNER] + owner_rows,
        OWNER_C: epochs[OWNER_C] + 1,
    }


# --- item 4: the view's scope -----------------------------------------------------------------


def _seed_two_owners(conn: sqlite3.Connection) -> None:
    """Two owners with the same two chat names: a source row and an owner task in each chat, a
    row of the other chat that cites the erased message, and a row of the second owner whose
    evidence names the first owner's event ID."""
    for owner, connection_id in (("owner_a40", "conn_a40"), ("owner_b40", "conn_b40")):
        _owner_with_connection(conn, owner, connection_id)
        for chat in ("chat_x", "chat_y"):
            tag = f"{owner}_{chat}"
            _event(conn, owner, connection_id, f"evt_{tag}_msg", f"tg:{tag}", chat)
            _event(conn, owner, connection_id, f"evt_{tag}_kept", f"tg:{tag}_kept", chat)
            _event(conn, owner, connection_id, f"evt_{tag}_task", f"owner_command:task:{tag}", chat)
    n = 700
    for owner, connection_id in (("owner_a40", "conn_a40"), ("owner_b40", "conn_b40")):
        for chat in ("chat_x", "chat_y"):
            tag = f"{owner}_{chat}"
            n += 1
            kept = [_ref(f"evt_{tag}_kept", f"tg:{tag}_kept")]
            _obligation(conn, owner, connection_id, f"obl_{tag}_source", chat, kept, n)
            n += 1
            task = [_ref(f"evt_{tag}_task", f"owner_command:task:{tag}")]
            _obligation(conn, owner, connection_id, f"obl_{tag}_owner", chat, task, n)
            _pending_action(conn, owner, f"act_{tag}_source", f"obl_{tag}_source", n)
            _pending_action(conn, owner, f"act_{tag}_owner", f"obl_{tag}_owner", n + 50)
    erased = [_ref("evt_owner_a40_chat_x_msg", "tg:owner_a40_chat_x")]
    _obligation(conn, "owner_a40", "conn_a40", "obl_a_cites", "chat_y", erased, 790)
    _obligation(conn, "owner_b40", "conn_b40", "obl_b_cites_a", "chat_y", erased, 791)


def test_a_chat_erasure_reaches_only_that_owners_source_rows_of_that_chat_and_its_citers(
    at_039: sqlite3.Connection,
) -> None:
    _seed_two_owners(at_039)
    _upgrade(at_039)
    view = at_039.execute(
        "SELECT owner_id, obligation_id, revision, connection_id, resource_id"
        " FROM chat_erasable_obligations WHERE owner_id IN ('owner_a40', 'owner_b40')"
        " ORDER BY obligation_id"
    ).fetchall()
    assert [r[1] for r in view] == sorted(
        [f"obl_{o}_{c}_source" for o in ("owner_a40", "owner_b40") for c in ("chat_x", "chat_y")]
        + ["obl_a_cites", "obl_b_cites_a"]
    )
    assert tuple(view[0]) == ("owner_a40", "obl_a_cites", 1, "conn_a40", "chat_y")

    _erase(at_039, "evt_owner_a40_chat_x_msg")

    titles = {
        r[0]: r[1]
        for r in at_039.execute(
            "SELECT obligation_id, title FROM obligations WHERE owner_id IN (?, ?)",
            ("owner_a40", "owner_b40"),
        )
    }
    redacted = {oid for oid, title in titles.items() if title == "Source erased"}
    assert redacted == {"obl_owner_a40_chat_x_source", "obl_a_cites"}
    recorded = {
        r[0]
        for r in at_039.execute(
            "SELECT obligation_id FROM obligation_redactions WHERE owner_id IN (?, ?)",
            ("owner_a40", "owner_b40"),
        )
    }
    assert recorded == redacted
    cancelled = {
        r[0]
        for r in at_039.execute(
            "SELECT action_id FROM actions WHERE redacted = 1 AND owner_id IN (?, ?)",
            ("owner_a40", "owner_b40"),
        )
    }
    assert cancelled == {"act_owner_a40_chat_x_source"}


# --- item 5: the recreated bodies -------------------------------------------------------------


def _clause_span(body: str, first_words: str) -> tuple[int, int]:
    """Where the chat-wide clause starts (its first words) and ends (the line before the
    `OR EXISTS (` cites clause that follows it)."""
    marker = "WHERE owner_id = NEW.owner_id AND ("
    for match in re.finditer(re.escape(marker), body):
        start = match.end()
        while body[start] in " \n":
            start += 1
        if body.startswith(first_words, start):
            return start, body.rindex("\n", start, body.index("OR EXISTS (", start))
    raise AssertionError(f"no clause starting with {first_words!r}")


def test_only_the_chat_wide_clause_of_the_four_triggers_changes(tmp_path: Path) -> None:
    conn = _at(tmp_path / "bare39.db", 39)
    try:
        before = schema_objects(conn)
        old_bodies = _triggers(conn)
        _upgrade(conn)
        after = schema_objects(conn)
        new_bodies = _triggers(conn)
    finally:
        conn.close()

    # The whole schema: one new trigger and one new view, `obligations` gains its column, the
    # four triggers are recreated, and nothing else changes or goes.
    assert set(after) - set(before) == {
        ("trigger", "obligation_origin_is_fixed"),
        ("view", "chat_erasable_obligations"),
    }
    assert set(before) - set(after) == set()
    changed = {key for key in before if before[key] != after[key]}
    assert changed == {("table", "obligations")} | {("trigger", name) for name in TRIGGERS}

    for name in TRIGGERS:
        old, new = old_bodies[name], new_bodies[name]
        old_start, old_end = _clause_span(old, "(connection_id")
        new_start, new_end = _clause_span(new, "obligation_id IN (")
        old_prefix = old[:old_start]
        if name == "erase_obligation_step_labels":
            # 038's pointer to the selection it copies now names 040.
            assert old_prefix.count("Same selection as 037's") == 1
            old_prefix = old_prefix.replace("Same selection as 037's", "Same selection as 040's")
        assert new[:new_start] == old_prefix, name
        assert new[new_end:] == old[old_end:], name  # the cites clause and every other statement
        assert _sql_only(old[old_start:old_end]) == OLD_CLAUSE, name
        assert _sql_only(new[new_start:new_end]) == NEW_CLAUSE, name
        assert "owner_command:task" not in new and " LIKE " not in _sql_only(new).upper()

    # The predicate is written once in 040's SQL: in the backfill.
    sql = _sql_only(_migration(40).sql)
    assert sql.count("GLOB 'owner_command:task:*'") == 1
    assert sql.index("GLOB 'owner_command:task:*'") < sql.index("CREATE TRIGGER")


def test_each_recreated_trigger_still_performs_every_statement(
    upgraded: sqlite3.Connection,
) -> None:
    """Erasing one control-chat message: an extracted obligation of the chat loses its title, due
    label and next action, gets its redaction row, its pending action is cancelled and redacted,
    its custom step label goes, and the cached output of the chat's window is dropped. The owner's
    task and everything of the other chats keep every value."""
    _erase(upgraded, ERASED_CHAT_MESSAGE)

    assert _reached(upgraded, "obl_chat_message") == (True, True, True)
    assert _reached(upgraded, "obl_owner_task") == (False, False, False)
    assert _reached(upgraded, "obl_family_chat") == (False, False, False)
    steps = {r[0]: r[1] for r in upgraded.execute("SELECT step_id, label FROM obligation_steps")}
    assert steps["stp_chat_message_1"] == "Source erased"
    assert steps["stp_chat_message_2"] is None
    assert steps["stp_owner_task_1"] == CUSTOM_LABEL
    assert steps["stp_family_chat_1"] == CUSTOM_LABEL
    outputs = {r[0]: r[1] for r in upgraded.execute("SELECT run_id, output_json FROM runs")}
    assert outputs == {
        "run_win_chat": None,
        "run_win_family": RUN_OUTPUT,
        "run_win_other": RUN_OUTPUT,
    }


# --- item 6: idempotence ----------------------------------------------------------------------


def _all_rows(
    conn: sqlite3.Connection, skip: tuple[str, ...] = ()
) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table but `skip`, sorted (some tables are WITHOUT ROWID). FTS virtual
    tables are left out; their shadow tables are ordinary tables and are compared."""
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            " AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"
        )
        if r[0] not in skip
    ]
    found: dict[str, list[tuple[object, ...]]] = {}
    for table in tables:
        cursor = conn.execute(f'SELECT * FROM "{table}"')  # noqa: S608  # names from sqlite_master
        found[table] = sorted((tuple(r) for r in cursor), key=repr)
    return found


@pytest.mark.parametrize("event", ERASED_EVENTS)
def test_erasing_an_already_erased_event_changes_nothing(
    upgraded: sqlite3.Connection, event: str
) -> None:
    # Not the context counters: 005's `context_source_events_update` bumps the epoch on any update
    # of `source_events`, a no-op one included; that is not one of the erasure triggers.
    skip = ("context_versions", "context_buffers")
    _erase(upgraded, event)
    once = _all_rows(upgraded, skip)
    assert once["obligation_redactions"]  # the first erasure did reach something

    _erase(upgraded, event)

    assert _all_rows(upgraded, skip) == once


# --- item 7: write-once -----------------------------------------------------------------------


def test_origin_can_be_set_to_its_own_value_and_never_changed(upgraded: sqlite3.Connection) -> None:
    for obligation_id, origin in (("obl_owner_task", "owner"), ("obl_chat_message", "source")):
        cursor = upgraded.execute(
            "UPDATE obligations SET origin = ?, next_action = next_action WHERE obligation_id = ?",
            (origin, obligation_id),
        )
        assert cursor.rowcount == 1
    for obligation_id, flipped in (("obl_chat_message", "owner"), ("obl_owner_task", "source")):
        with pytest.raises(sqlite3.IntegrityError, match="obligation origin is fixed"):
            upgraded.execute(
                "UPDATE obligations SET origin = ? WHERE obligation_id = ?",
                (flipped, obligation_id),
            )
    assert _origins(upgraded)["obl_owner_task"] == "owner"
    assert _origins(upgraded)["obl_chat_message"] == "source"


def test_an_erasure_of_rows_of_either_origin_never_trips_the_write_once_trigger(
    upgraded: sqlite3.Connection,
) -> None:
    origins = _origins(upgraded)
    _erase(upgraded, ERASED_CHAT_MESSAGE)  # reaches `source` rows of the chat
    _erase(upgraded, OWNER_TASK_EVENT)  # reaches `owner` rows that cite it
    assert _reached(upgraded, "obl_chat_message") == (True, True, True)
    assert _reached(upgraded, "obl_owner_task") == (True, True, True)
    assert _origins(upgraded) == origins


# --- item 12: crash and re-apply --------------------------------------------------------------


def _schema_and_rows(conn: sqlite3.Connection) -> tuple[object, ...]:
    return schema_objects(conn), _all_rows(conn)


def test_a_040_that_fails_after_the_backfill_rolls_back_whole_and_can_be_applied_again(
    at_039: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = load_migrations()
    sql = _migration(40).sql
    backfill_end = sql.index("CREATE TRIGGER obligation_origin_is_fixed")
    # A statement that cannot run, right after the backfill (fixed text, nothing interpolated).
    failing = "INSERT INTO no_such_table VALUES (1);\n\n"
    broken = Migration(
        40, "040_obligation_origin.sql", sql[:backfill_end] + failing + sql[backfill_end:]
    )
    monkeypatch.setattr(db_connection, "load_migrations", lambda: (*real[:39], broken, *real[40:]))
    before = _schema_and_rows(at_039)
    old_bodies = _triggers(at_039)

    with pytest.raises(sqlite3.OperationalError, match="no_such_table"):
        migrate(at_039)

    assert schema_version(at_039) == 39
    assert _schema_and_rows(at_039) == before  # no column, no backfill, no epoch bump
    assert _triggers(at_039) == old_bodies  # the 037 and 038 triggers are in place

    monkeypatch.undo()
    # The real files up to 040 only: a later migration (041 recreates these four triggers) would
    # otherwise be applied too, and this test is about 040.
    monkeypatch.setattr(db_connection, "load_migrations", lambda: real[:40])
    migrate(at_039)
    assert schema_version(at_039) == 40
    origins = _origins(at_039)
    assert {o for o, v in origins.items() if v == "owner"} == {
        s.obligation_id for s in SHAPES if s.owner_authored
    }
    applied = _schema_and_rows(at_039)
    versions = at_039.execute("SELECT * FROM schema_version ORDER BY version").fetchall()

    migrate(at_039)  # already at 040: nothing to do

    assert _schema_and_rows(at_039) == applied
    assert at_039.execute("SELECT * FROM schema_version ORDER BY version").fetchall() == versions


def test_shapes_are_the_ones_037_checks() -> None:
    """The fixture is 037's, not a copy that could drift: every shape name 037 lists is here."""
    assert {s.name for s in SHAPES} >= {
        "owner_task",
        "two_owner_tasks",
        "chat_message",
        "provider_message",
        "mixed",
        "mixed_provider_first",
        "underscore_lookalike",
        "like_wildcard_lookalike",
        "case_lookalike",
        "contains_the_prefix",
        "prefix_without_separator",
        "no_evidence",
        "reference_without_provider_id",
        "family_chat",
        "family_chat_cites_the_message",
    }
    assert all(isinstance(s, Shape) for s in SHAPES)
