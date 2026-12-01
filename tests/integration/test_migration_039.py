"""Migration 039 (DR1b, security review F1b): any erasure cancels every unsent command reply.

A command reply (`notify_owner`, template `owner_reply`) records no citations, so the five
triggers of 039 are owner-wide: a source event erased, a source retracted, an obligation redacted,
a fact erased or a note removed cancels and redacts every reply of that owner in `proposed`,
`awaiting_approval`, `ready` or `known_not_sent`. These tests pin the trigger bodies, upgrade a
populated version-38 database, check each erasure source on a fresh database at the head (and
that each one is covered by its own trigger, not by a chain through another), and check what must
stay untouched: another owner's replies, other templates and capabilities, replies being sent or
settled, and rows already redacted. Every fixture is synthetic.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from pa.channel import inbound, telegram
from pa.channel.new_task_notices import NEW_TASK_TEMPLATE
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    connect,
    load_migrations,
    migrate,
    schema_version,
)
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-24T09:00:00.000000Z"
LATER = "2026-11-25T09:00:00.000000Z"
OWNER = "owner_039"
OTHER = "owner_039_other"
HASH = "sha256:" + "c" * 64
REPLY = "owner_reply"
UNSENT = ("proposed", "awaiting_approval", "ready", "known_not_sent")
# Being sent or settled. An unredacted `cancelled` row is legal (a cancel that kept its text).
SENDING_OR_SETTLED = ("dispatching", "unknown", "confirmed", "expired", "denied", "cancelled")
type Erasure = Callable[[sqlite3.Connection, str], None]
type Row = tuple[object, ...]

# The trigger of each erasure source: its header and the row (NEW or OLD) that names the owner.
TRIGGERS: dict[str, tuple[str, str]] = {
    "erase_unsent_owner_replies_on_event_erasure": (
        "AFTER UPDATE OF retention ON source_events"
        " WHEN NEW.retention = 'erased' AND OLD.retention <> 'erased'",
        "NEW.owner_id",
    ),
    "erase_unsent_owner_replies_on_retraction": (
        "AFTER INSERT ON source_retractions",
        "NEW.owner_id",
    ),
    "erase_unsent_owner_replies_on_obligation_redaction": (
        "AFTER INSERT ON obligation_redactions",
        "NEW.owner_id",
    ),
    "erase_unsent_owner_replies_on_fact_erasure": (
        "AFTER UPDATE OF erased ON fact_changes WHEN NEW.erased = 1 AND OLD.erased = 0",
        "NEW.owner_id",
    ),
    "erase_unsent_owner_replies_on_note_removal": ("AFTER DELETE ON owner_notes", "OLD.owner_id"),
}
BODY = (
    "UPDATE actions SET state = 'cancelled', payload_json = NULL, preview = NULL, redacted = 1"
    " WHERE owner_id = {owner} AND redacted = 0 AND capability = 'notify_owner'"
    " AND state IN ('proposed', 'awaiting_approval', 'ready', 'known_not_sent')"
    " AND json_extract(payload_json, '$.arguments.template') = 'owner_reply';"
)


def _key(text: str) -> str:
    """A distinct `sha256:` value per fixture row (effect keys, content hashes, creation keys)."""
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _ids(owner: str) -> dict[str, str]:
    return {
        "conn": f"conn_{owner}",
        "erased": f"evt_{owner}_a",
        "deleter": f"evt_{owner}_b",
        "obligation": f"obl_{owner}",
        "entity": f"ent_{owner}",
        "fact": f"fact_{owner}",
        "note": f"note_{owner}",
    }


def _erase_event(conn: sqlite3.Connection, owner: str) -> None:
    conn.execute(
        "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
        (owner, _ids(owner)["erased"]),
    )


def _retract(conn: sqlite3.Connection, owner: str) -> None:
    ids = _ids(owner)
    conn.execute(
        "INSERT INTO source_retractions VALUES (?, ?, ?, ?)",
        (owner, ids["erased"], ids["deleter"], STAMP),
    )


def _redact_obligation(conn: sqlite3.Connection, owner: str) -> None:
    ids = _ids(owner)
    conn.execute(
        "INSERT INTO obligation_redactions VALUES (?, ?, 1, ?, ?)",
        (owner, ids["obligation"], ids["erased"], STAMP),
    )


def _erase_fact(conn: sqlite3.Connection, owner: str) -> None:
    conn.execute(
        "UPDATE fact_changes SET payload_json = NULL, erased = 1"
        " WHERE owner_id = ? AND fact_id = ?",
        (owner, _ids(owner)["fact"]),
    )


def _remove_note(conn: sqlite3.Connection, owner: str) -> None:
    conn.execute(
        "DELETE FROM owner_notes WHERE owner_id = ? AND note_id = ?", (owner, _ids(owner)["note"])
    )


# Each erasure source, by the name of the 039 trigger it must wake.
SOURCES: dict[str, Erasure] = {
    "erase_unsent_owner_replies_on_event_erasure": _erase_event,
    "erase_unsent_owner_replies_on_retraction": _retract,
    "erase_unsent_owner_replies_on_obligation_redaction": _redact_obligation,
    "erase_unsent_owner_replies_on_fact_erasure": _erase_fact,
    "erase_unsent_owner_replies_on_note_removal": _remove_note,
}
SOURCE_IDS = [name.removeprefix("erase_unsent_owner_replies_on_") for name in SOURCES]


def _seed_owner(conn: sqlite3.Connection, owner: str) -> None:
    """One of each erasable thing for `owner`, and nothing that links them: the obligation is in
    another chat and cites nothing, no fact or note derives from the events, so each erasure source
    wakes only its own 039 trigger and none of the older triggers writes another erasure."""
    ids = _ids(owner)
    conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (ids["conn"], owner, STAMP, STAMP),
    )
    for event in (ids["erased"], ids["deleter"]):
        body_hash = _key(f"body {event}")
        conn.execute(
            "INSERT INTO source_bodies VALUES (?, ?, ?)", (owner, body_hash, f"Synthetic {event}")
        )
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " VALUES (?, ?, ?, 1, ?, '1', 'provider_ordered', 'message', 'principal',"
            " 'chat_events', '{}', ?, ?, 'retained')",
            (event, owner, ids["conn"], f"tg:{event}", STAMP, body_hash),
        )
    conn.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
        " next_action, closure, receipt_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'chat_tasks', 'other', 'Synthetic task title', 'active', 0,"
        " '{\"label\": null, \"uncertain\": true}', '[]', 1, NULL, 'owner_verified', NULL, ?, ?)",
        (ids["obligation"], owner, _key(f"creation {owner}"), ids["conn"], STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO entities (owner_id, entity_id, display_name, created_at) VALUES (?, ?, ?, ?)",
        (owner, ids["entity"], "Synthetic person", STAMP),
    )
    conn.execute(
        "INSERT INTO fact_slots VALUES (?, ?, 'prefers_window_seat', 1, ?)",
        (owner, ids["entity"], STAMP),
    )
    conn.execute(
        "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
        " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json)"
        " VALUES (?, ?, ?, 'prefers_window_seat', 1, ?, ?, 'assert', ?, ?, '{\"value\": true}')",
        (ids["fact"], owner, ids["entity"], f"mk_{owner}", HASH, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO owner_notes (owner_id, note_id, kind, key, text, source, turn_id,"
        " created_at, updated_at, last_used_at)"
        " VALUES (?, ?, 'note', NULL, 'Synthetic note', 'owner_stated', 'turn_1', ?, ?, ?)",
        (owner, ids["note"], STAMP, STAMP, STAMP),
    )


def _action(
    conn: sqlite3.Connection,
    owner: str,
    action_id: str,
    state: str,
    *,
    template: str = REPLY,
    capability: str = "notify_owner",
    redacted: bool = False,
) -> None:
    payload = json.dumps({"arguments": {"template": template, "text": "Synthetic task title"}})
    conn.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, state, nonce_hash, attempts,"
        " redacted, created_at, expires_at, updated_at)"
        " VALUES (?, ?, ?, 1, 1, 1, ?, 1, ?, ?, ?, '[]', ?, ?, 0, ?, ?, ?, ?)",
        (
            owner,
            action_id,
            capability,
            _key(f"effect {action_id}"),
            HASH,
            None if redacted else payload,
            None if redacted else "Synthetic preview",
            state,
            HASH,
            int(redacted),
            STAMP,
            LATER,
            STAMP,
        ),
    )


def _replies(conn: sqlite3.Connection, owner: str, states: tuple[str, ...], tag: str) -> list[str]:
    made = [f"act_{owner}_{tag}_{state}" for state in states]
    for action_id, state in zip(made, states, strict=True):
        _action(conn, owner, action_id, state)
    return made


def _row(conn: sqlite3.Connection, action_id: str) -> Row:
    return tuple(
        conn.execute(
            "SELECT state, payload_json, preview, redacted, updated_at FROM actions"
            " WHERE action_id = ?",
            (action_id,),
        ).fetchone()
    )


def _cancelled(conn: sqlite3.Connection, action_id: str) -> bool:
    return _row(conn, action_id) == ("cancelled", None, None, 1, STAMP)


def _rows(conn: sqlite3.Connection, action_ids: list[str]) -> dict[str, Row]:
    return {action_id: _row(conn, action_id) for action_id in action_ids}


def _objects(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {(row[0], row[1]): row[2] for row in rows}


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[Row]]:
    tables = (
        "owners",
        "connections",
        "source_bodies",
        "source_events",
        "source_retractions",
        "obligations",
        "obligation_redactions",
        "entities",
        "fact_slots",
        "fact_changes",
        "owner_notes",
        "actions",
    )
    return {
        table: [tuple(r) for r in conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid")]  # noqa: S608  # fixed names
        for table in tables
    }


def _migration_039() -> Migration:
    return next(m for m in load_migrations() if m.version == 39)


def _sql_only(text: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", text).split())


@pytest.fixture
def head(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A fresh database at the newest schema, opened with the project settings, two owners."""
    conn = connect(tmp_path / "head.db")
    migrate(conn)
    for owner in (OWNER, OTHER):
        _seed_owner(conn, owner)
    yield conn
    conn.close()


@pytest.fixture
def at_038(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at38.db", 38)
    for owner in (OWNER, OTHER):
        _seed_owner(conn, owner)
    yield conn
    conn.close()


def test_it_is_the_next_migration_after_038_and_the_schema_version_follows() -> None:
    migrations = load_migrations()
    assert [m.version for m in migrations] == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert SUPPORTED_SCHEMA_VERSION >= 39
    assert migrations[38].name == "039_erase_unsent_owner_replies.sql"


def _five_triggers(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        r["name"]: r["sql"]
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
            " AND name GLOB 'erase_unsent_owner_replies_*'"
        )
    }


def test_a_fresh_database_has_the_five_triggers_with_their_exact_bodies(
    head: sqlite3.Connection, tmp_path: Path
) -> None:
    """Pins each trigger's table, event, WHEN guard and body: a trigger on the wrong table, a
    missing guard, NEW in a DELETE trigger, or a body that drifted from the others (a lost state, a
    lost owner or template filter) fails here. The bodies are pinned as 039 wrote them; migration
    041 recreates the five with the unsent-notice set read from a view, and its own test pins that
    only that clause changed. At the head, each keeps its table, event and guard."""
    at_039 = _at(tmp_path / "at39.db", 39)
    try:
        assert schema_version(at_039) == 39
        found = _five_triggers(at_039)
    finally:
        at_039.close()
    assert set(found) == set(TRIGGERS)
    for name, (header, owner) in TRIGGERS.items():
        sql = _sql_only(found[name])
        assert sql == f"CREATE TRIGGER {name} {header} BEGIN {BODY.format(owner=owner)} END", name

    assert schema_version(head) == SUPPORTED_SCHEMA_VERSION
    assert head.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    at_head = _five_triggers(head)
    assert set(at_head) == set(TRIGGERS)
    for name, (header, _owner) in TRIGGERS.items():
        assert _sql_only(at_head[name]).startswith(f"CREATE TRIGGER {name} {header} BEGIN "), name


def test_the_template_the_triggers_match_is_the_one_the_reply_paths_write() -> None:
    """The triggers match a literal. If the command loop (and the tap handler, which imports its
    constant) or the Telegram minimiser ever named the reply template differently, the triggers
    would silently match nothing; this ties the literal to the code."""
    assert inbound.REPLY_TEMPLATE == telegram.REPLY_TEMPLATE == REPLY
    assert REPLY not in {inbound.ANSWER_TEMPLATE, NEW_TASK_TEMPLATE}
    assert f"'$.arguments.template') = '{REPLY}'" in BODY


def test_upgrading_a_populated_038_database_adds_only_the_triggers_and_keeps_every_row(
    at_038: sqlite3.Connection,
) -> None:
    """The upgrade itself must not cancel or rewrite anything: rows that are unsent at upgrade time
    stay exactly as they were until an erasure happens."""
    assert schema_version(at_038) == 38
    unsent = _replies(at_038, OWNER, UNSENT, "reply")
    _action(at_038, OWNER, "act_answer", "ready", template="owner_answer")
    _action(at_038, OWNER, "act_sent", "confirmed")
    objects_before = _objects(at_038)
    rows_before = _snapshot(at_038)

    _apply(at_038, _migration_039())

    assert schema_version(at_038) == 39 <= SUPPORTED_SCHEMA_VERSION
    objects_after = _objects(at_038)
    assert set(objects_after) - set(objects_before) == {("trigger", n) for n in TRIGGERS}
    assert {key: objects_after[key] for key in objects_before} == objects_before
    assert _snapshot(at_038) == rows_before
    assert at_038.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_038.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_038.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    _erase_event(at_038, OWNER)

    assert all(_cancelled(at_038, action_id) for action_id in unsent)
    assert _row(at_038, "act_answer")[0] == "ready"
    assert _row(at_038, "act_sent")[0] == "confirmed"


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_before_039_an_erasure_left_the_unsent_reply_to_be_sent(
    at_038: sqlite3.Connection, trigger: str
) -> None:
    """The defect 039 fixes, and proof that the tests below can fail: at version 38 no erasure
    source reaches a held command reply, so DR1b's resend would send it after the erasure."""
    replies = _replies(at_038, OWNER, ("ready", "known_not_sent"), "held")
    before = _rows(at_038, replies)

    SOURCES[trigger](at_038, OWNER)

    assert _rows(at_038, replies) == before


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_each_erasure_source_cancels_and_redacts_every_unsent_reply(
    head: sqlite3.Connection, trigger: str
) -> None:
    """A source left out of 039, a state left out of the list, or a redaction that keeps the
    payload or the preview would let a reply built from erased data be sent or kept."""
    replies = _replies(head, OWNER, UNSENT, "reply")

    SOURCES[trigger](head, OWNER)

    assert {a: _row(head, a) for a in replies} == {
        a: ("cancelled", None, None, 1, STAMP) for a in replies
    }


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_each_erasure_source_is_covered_by_its_own_trigger(
    head: sqlite3.Connection, trigger: str
) -> None:
    """With the source's own trigger dropped, the reply survives that erasure. So the test above
    proves that trigger works, and not another one reached through a chain (an event erasure that
    records an obligation redaction, say), which a later change of the chain could break."""
    replies = _replies(head, OWNER, ("ready", "known_not_sent"), "held")
    before = _rows(head, replies)
    head.execute(f"DROP TRIGGER {trigger}")  # names from TRIGGERS, not input

    SOURCES[trigger](head, OWNER)

    assert _rows(head, replies) == before


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_another_owners_replies_are_untouched(head: sqlite3.Connection, trigger: str) -> None:
    """The rule is owner-wide, never database-wide: a lost `owner_id` filter would cancel every
    owner's replies on one owner's erasure."""
    theirs = _replies(head, OTHER, UNSENT, "reply")
    mine = _replies(head, OWNER, ("ready",), "reply")
    before = _rows(head, theirs)

    SOURCES[trigger](head, OWNER)

    assert _rows(head, theirs) == before
    assert _cancelled(head, mine[0])


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_other_templates_and_capabilities_are_left_to_their_own_triggers(
    head: sqlite3.Connection, trigger: str
) -> None:
    """Each control differs from a covered reply in one field. A lost template filter would cancel
    John's answers (which 025 cancels only when they cited the erased thing) and new-task notices;
    a lost capability filter would cancel a calendar write whose payload happens to say
    `owner_reply`. None of them cites anything here, so no older trigger touches them either."""
    controls = {
        "act_answer_ready": ("ready", "owner_answer", "notify_owner"),
        "act_answer_retry": ("known_not_sent", "owner_answer", "notify_owner"),
        "act_new_task_ready": ("ready", NEW_TASK_TEMPLATE, "notify_owner"),
        "act_new_task_retry": ("known_not_sent", NEW_TASK_TEMPLATE, "notify_owner"),
        "act_calendar_ready": ("ready", REPLY, "calendar_create_event"),
        "act_calendar_retry": ("known_not_sent", REPLY, "calendar_create_event"),
    }
    for action_id, (state, template, capability) in controls.items():
        _action(head, OWNER, action_id, state, template=template, capability=capability)
    reply = _replies(head, OWNER, ("ready",), "reply")
    before = _rows(head, list(controls))

    SOURCES[trigger](head, OWNER)

    assert _rows(head, list(controls)) == before
    assert _cancelled(head, reply[0])


@pytest.mark.parametrize("trigger", SOURCES, ids=SOURCE_IDS)
def test_a_reply_being_sent_or_settled_is_untouched(head: sqlite3.Connection, trigger: str) -> None:
    """Cancelling a reply in `dispatching` would break the claim of a send in flight, and moving a
    settled one (`unknown`, `confirmed`, `expired`, ...) to `cancelled` would rewrite what the
    action log says happened; only unsent replies are cancelled."""
    settled = _replies(head, OWNER, SENDING_OR_SETTLED, "settled")
    before = _rows(head, settled)

    SOURCES[trigger](head, OWNER)

    assert _rows(head, settled) == before


def test_an_already_redacted_reply_is_left_and_further_erasures_are_harmless(
    head: sqlite3.Connection,
) -> None:
    """A redacted row is never touched again (no error, no state change), and every erasure source
    run one after another over the same replies leaves exactly what the first one wrote."""
    _action(head, OWNER, "act_redacted_retry", "known_not_sent", redacted=True)
    _action(head, OWNER, "act_redacted_lost", "unknown", redacted=True)
    pre_redacted = _rows(head, ["act_redacted_retry", "act_redacted_lost"])
    replies = _replies(head, OWNER, ("ready", "known_not_sent"), "held")

    for erase in SOURCES.values():
        erase(head, OWNER)
        assert all(_cancelled(head, action_id) for action_id in replies)

    assert _rows(head, ["act_redacted_retry", "act_redacted_lost"]) == pre_redacted
    assert head.execute("PRAGMA foreign_key_check").fetchall() == []


def test_repeating_an_erasure_of_an_erased_event_or_fact_cancels_nothing_new(
    head: sqlite3.Connection,
) -> None:
    """The WHEN guards: writing `erased` again over an erased event or fact is not a new erasure,
    so a reply made after the first one stays. Without the guards any no-op write of the column
    would cancel the owner's replies."""
    _erase_event(head, OWNER)
    _erase_fact(head, OWNER)
    reply = _replies(head, OWNER, ("ready",), "after")
    before = _rows(head, reply)

    _erase_event(head, OWNER)
    _erase_fact(head, OWNER)

    assert _rows(head, reply) == before
