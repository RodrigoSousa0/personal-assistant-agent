"""Migration 041 (H5a part A): two erasure rules read from views, with the firing order kept.

Thirteen notice triggers (025's four, 028, 030, 032, 033 and 039's five) spelled the set of unsent
owner notices inline, and 007's two page triggers spelled "no other eligible source" inline. 041
adds the views `unsent_owner_notices` and `memory_page_eligible_sources`, recreates those 15
triggers reading them, and recreates 040's four after them, unchanged, so that the order in which
SQLite fires the triggers of one event (newest first) stays the order a database at 040 has.

One synthetic world is seeded **at version 40** and copied byte for byte; one copy is migrated to
041, and the same erasures run on both as raw SQL only (lessons, 27 Nov). Every table must end
identical (H5a acceptance A1), including `notify_owner` rows in every unsent state whose evidence
cites the erased event or whose obligation the erasure reaches (A2, decision F1). The tests also
pin the recreated bodies (A3), the creation order, what the views select, a crash in the middle of
the migration, a second `migrate`, and `downgrade_newest` (A4). Every fixture is synthetic.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.db import connection as db_connection
from pa.db.connection import Migration, connect, load_migrations, migrate, schema_version
from tests.integration import schema_support
from tests.integration.schema_support import downgrade_newest, schema_objects, scratch_objects
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

type Row = tuple[object, ...]
type Step = tuple[str, tuple[object, ...]]

STAMP = "2026-11-26T09:00:00.000000Z"
LATER = "2026-11-27T09:00:00.000000Z"
OWNER = "owner_041"
OTHER = "owner_041_other"  # same chat names, page IDs, note ID, host and server name as OWNER
CONN = "conn_041"
CONN_WA = "conn_041_wa"
CONN_PAUSED = "conn_041_paused"
CONN_MOVED = "conn_041_moved"  # at generation 2; its one event is of generation 1
OTHER_CONN = "conn_041_other"
CHAT = "chat_control"
FAMILY = "chat_family"
WA_CHAT = "chat_wa"
OWNER_CHAT = "chat_owner"
HASH = "sha256:" + "d" * 64
HOST = "docs.example.test"
SERVER = "notes-srv"

ERASED = "evt_041_erased"  # a control-chat message: the event most scopes erase
CHAT_OTHER = "evt_041_chat_other"  # another control-chat message, cited by the chat's task
TASK_EVENT = "evt_041_task"  # the owner's own task command, in the control chat
KEPT = "evt_041_kept"  # family-chat messages
KEPT_2 = "evt_041_kept_2"
RETRACTED = "evt_041_retracted"  # retracted by RETRACTOR in one scope
RETRACTOR = "evt_041_retractor"
GONE = "evt_041_gone"  # retracted while seeding: never an eligible page source
PAUSED = "evt_041_paused"  # of a paused connection: not an eligible page source
MOVED = "evt_041_moved"  # of an older generation of its connection: not eligible either
WA_1 = "evt_041_wa_1"  # the second connection's messages
WA_2 = "evt_041_wa_2"
OTHER_EVENT = "evt_041_other_msg"
OTHER_TURN_EVENT = "evt_041_other_turn"

EVENTS: dict[str, tuple[str, str, str, str]] = {  # event -> (owner, connection, provider, chat)
    ERASED: (OWNER, CONN, "tg:101", CHAT),
    CHAT_OTHER: (OWNER, CONN, "tg:102", CHAT),
    TASK_EVENT: (OWNER, CONN, "owner_command:task:aa", CHAT),
    KEPT: (OWNER, CONN, "tg:201", FAMILY),
    KEPT_2: (OWNER, CONN, "tg:202", FAMILY),
    RETRACTED: (OWNER, CONN, "tg:203", FAMILY),
    RETRACTOR: (OWNER, CONN, "tg:204", FAMILY),
    GONE: (OWNER, CONN, "tg:205", FAMILY),
    PAUSED: (OWNER, CONN_PAUSED, "tg:401", FAMILY),
    MOVED: (OWNER, CONN_MOVED, "tg:501", FAMILY),
    WA_1: (OWNER, CONN_WA, "wa:301", WA_CHAT),
    WA_2: (OWNER, CONN_WA, "wa:302", WA_CHAT),
    OTHER_EVENT: (OTHER, OTHER_CONN, "tg:101", CHAT),
    OTHER_TURN_EVENT: (OTHER, OTHER_CONN, "owner_command:chat:1", OWNER_CHAT),
}

OBL_CHAT = "obl_041_chat"  # extracted from the control chat: reached chat-wide by ERASED
OBL_CITES = "obl_041_cites"  # a family-chat task that cites ERASED
OBL_TASK = "obl_041_task"  # the owner's own task in the control chat (origin owner)
OBL_FAMILY = "obl_041_family"  # a family-chat task that cites KEPT
OBL_REDACT = "obl_041_redact"  # redacted directly in one scope
OTHER_OBL = "obl_041_other"
OBLIGATIONS: dict[str, tuple[str, str, str, str, str]] = {
    # obligation -> (owner, connection, chat, cited event, origin)
    OBL_CHAT: (OWNER, CONN, CHAT, CHAT_OTHER, "source"),
    OBL_CITES: (OWNER, CONN, FAMILY, ERASED, "source"),
    OBL_TASK: (OWNER, CONN, CHAT, TASK_EVENT, "owner"),
    OBL_FAMILY: (OWNER, CONN, FAMILY, KEPT, "source"),
    OBL_REDACT: (OWNER, CONN, FAMILY, KEPT_2, "source"),
    OTHER_OBL: (OTHER, OTHER_CONN, CHAT, OTHER_EVENT, "source"),
}

NOTE = "note_041"  # removed directly in one scope
NOTE_FROM_ERASED = "note_041_erased"  # derived from ERASED
NOTE_FROM_RETRACTED = "note_041_retracted"  # derived from RETRACTED
FACT = "fact_041"  # erased directly in one scope
FACT_FROM_ERASED = "fact_041_erased"  # supported by ERASED
OTHER_FACT = "fact_041_other"

# What each of OWNER's replies cites; one owner turn (and its event) per reply.
CITATIONS: tuple[list[str] | None, ...] = (
    [f"event:{ERASED}"],
    [f"event:{RETRACTED}"],
    [f"event:{WA_1}"],
    [f"event:{KEPT}"],
    [f"note:{NOTE}"],
    [f"note:{NOTE_FROM_ERASED}"],
    [f"note:{NOTE_FROM_RETRACTED}"],
    [f"event:{ERASED}", f"note:{NOTE_FROM_ERASED}"],
    [f"fact:{FACT}"],
    [f"fact:{FACT_FROM_ERASED}"],
    [f"obligation:{OBL_REDACT}"],
    [f"obligation:{OBL_CHAT}"],
    [f"reference:{HOST}/start"],
    [f"reference:{HOST}ing/start"],  # a host that merely starts with the same letters
    [f"mcp_call:{SERVER}:search"],
    [f"mcp_call:{SERVER}2:search"],  # a server whose name merely starts with the same letters
    [],
    None,
)
# OTHER's one reply cites every reference above by the same strings.
OTHER_CITATIONS = [ref for refs in CITATIONS if refs for ref in refs]

PAGES: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {
    # (owner, page) -> (state, sources)
    (OWNER, "page_only"): ("ready", (ERASED,)),
    (OWNER, "page_gone"): ("ready", (ERASED, GONE)),
    (OWNER, "page_paused"): ("ready", (ERASED, PAUSED)),
    (OWNER, "page_moved"): ("ready", (ERASED, MOVED)),
    (OWNER, "page_one_left"): ("ready", (ERASED, KEPT)),
    (OWNER, "page_two_left"): ("ready", (ERASED, KEPT, KEPT_2)),
    (OWNER, "page_stale"): ("stale", (ERASED,)),
    (OWNER, "page_erased"): ("erased", (ERASED,)),
    (OWNER, "page_kept"): ("ready", (KEPT,)),
    (OWNER, "page_wa"): ("ready", (WA_1,)),
    (OWNER, "page_wa_two"): ("ready", (WA_1, WA_2)),
    (OWNER, "page_wa_mixed"): ("ready", (WA_1, KEPT)),
    (OTHER, "page_only"): ("ready", (OTHER_EVENT,)),
}

TEMPLATES = (
    "owner_answer",
    "owner_reply",
    "briefing",
    "briefing_item",
    "new_task",
    "sites_proposal",
)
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
UNSENT = ("proposed", "awaiting_approval", "ready", "known_not_sent")


@dataclass(frozen=True, slots=True)
class Action:
    """One seeded action. `link` is what ties it to an erasure: `plain` (nothing), `cites` (its
    evidence names ERASED), `reached` (its obligation is OBL_CHAT), `task` (the owner's task)."""

    owner: str
    capability: str
    template: str
    state: str
    link: str
    redacted: bool = False

    @property
    def action_id(self) -> str:
        tag = "a" if self.owner == OWNER else "b"
        kind = "notice" if self.capability == "notify_owner" else "calendar"
        cut = "_redacted" if self.redacted else ""
        return f"act_{tag}_{kind}_{self.link}_{self.template}_{self.state}{cut}"


def _action_specs() -> tuple[Action, ...]:
    specs: list[Action] = []
    for link in ("plain", "cites", "reached", "task"):
        for template in TEMPLATES:
            specs.extend(Action(OWNER, "notify_owner", template, s, link) for s in STATES)
    for template in TEMPLATES:  # already redacted: no trigger may touch them again
        for state in ("known_not_sent", "cancelled", "confirmed"):
            specs.append(Action(OWNER, "notify_owner", template, state, "cites", redacted=True))
    for link in ("plain", "cites", "reached"):  # another capability with an answer-like payload
        specs.extend(
            Action(OWNER, "calendar_create_event", "owner_answer", s, link) for s in UNSENT
        )
    for link in ("plain", "cites", "reached"):
        for template in TEMPLATES:
            for state in (*UNSENT, "dispatching", "confirmed"):
                specs.append(Action(OTHER, "notify_owner", template, state, link))
    return tuple(specs)


ACTIONS = _action_specs()

VIEW_READERS = (  # the 15 triggers that read a view, in their original creation order
    "erase_memory_pages",
    "forget_connection_pages",
    "erase_cited_replies_on_event_erasure",
    "erase_cited_replies_on_retraction",
    "erase_cited_replies_on_obligation_redaction",
    "erase_cited_replies_on_fact_erasure",
    "erase_web_site_replies",
    "erase_cited_replies_on_note_removal",
    "erase_unsent_briefing_notices",
    "erase_mcp_server_replies",
    "erase_unsent_owner_replies_on_event_erasure",
    "erase_unsent_owner_replies_on_retraction",
    "erase_unsent_owner_replies_on_obligation_redaction",
    "erase_unsent_owner_replies_on_fact_erasure",
    "erase_unsent_owner_replies_on_note_removal",
)
LAST_FOUR = (  # 040's four, recreated last and unchanged
    "erase_obligation_and_run_text",
    "record_obligation_redaction",
    "erase_action_payloads",
    "erase_obligation_step_labels",
)
RECREATED = (*VIEW_READERS, *LAST_FOUR)
VIEWS = {("view", "unsent_owner_notices"), ("view", "memory_page_eligible_sources")}


# --- the replaced clauses, whitespace collapsed ---------------------------------------------------

_UNSENT_SQL = "('proposed', 'awaiting_approval', 'ready', 'known_not_sent')"
INLINE_PAGE = (
    "NOT EXISTS ( SELECT 1 FROM memory_page_sources p JOIN source_events e"
    " ON e.owner_id=p.owner_id AND e.event_id=p.source_event_id"
    " JOIN retrieval_eligible r ON r.owner_id=e.owner_id AND r.event_seq=e.seq"
    " WHERE p.owner_id=memory_pages.owner_id AND p.page_id=memory_pages.page_id"
    " AND e.owner_id=p.owner_id AND e.event_id=p.source_event_id )"
)
VIEW_PAGE = (
    "NOT EXISTS ( SELECT 1 FROM memory_page_eligible_sources s"
    " WHERE s.owner_id = memory_pages.owner_id AND s.page_id = memory_pages.page_id )"
)


def _inline_notices(test: str) -> str:
    return (
        f"redacted = 0 AND capability = 'notify_owner' AND state IN {_UNSENT_SQL}"
        f" AND json_extract(payload_json, '$.arguments.template') {test}"
    )


def _view_notices(row: str, test: str) -> str:
    return (
        "action_id IN ( SELECT action_id FROM unsent_owner_notices"  # noqa: S608  # expected text, never run
        f" WHERE owner_id = {row}.owner_id AND template {test} )"
    )


def _notice(row: str, test: str) -> tuple[str, str]:
    return _inline_notices(test), _view_notices(row, test)


ANSWER = "= 'owner_answer'"
REPLY = "= 'owner_reply'"
CLAUSES: dict[str, tuple[str, str]] = {  # trigger -> (clause at 040, clause at 041)
    "erase_memory_pages": (INLINE_PAGE, VIEW_PAGE),
    "forget_connection_pages": (INLINE_PAGE, VIEW_PAGE),
    "erase_cited_replies_on_event_erasure": _notice("NEW", ANSWER),
    "erase_cited_replies_on_retraction": _notice("NEW", ANSWER),
    "erase_cited_replies_on_obligation_redaction": _notice("NEW", ANSWER),
    "erase_cited_replies_on_fact_erasure": _notice("NEW", ANSWER),
    "erase_web_site_replies": _notice("OLD", ANSWER),
    "erase_cited_replies_on_note_removal": _notice("OLD", ANSWER),
    "erase_unsent_briefing_notices": _notice("NEW", "IN ('briefing', 'briefing_item')"),
    "erase_mcp_server_replies": _notice("OLD", ANSWER),
    "erase_unsent_owner_replies_on_event_erasure": _notice("NEW", REPLY),
    "erase_unsent_owner_replies_on_retraction": _notice("NEW", REPLY),
    "erase_unsent_owner_replies_on_obligation_redaction": _notice("NEW", REPLY),
    "erase_unsent_owner_replies_on_fact_erasure": _notice("NEW", REPLY),
    "erase_unsent_owner_replies_on_note_removal": _notice("OLD", REPLY),
}


# --- the world at 040 -----------------------------------------------------------------------------


def _reference(event_id: str) -> dict[str, object]:
    provider_id = EVENTS[event_id][2]
    return {
        "source_event_id": event_id,
        "provider_id": provider_id,
        "revision": "1",
        "span_start": 0,
        "span_end": 5,
        "observed_at": STAMP,
        "url": None,
    }


def _event(conn: sqlite3.Connection, event_id: str) -> None:
    owner, connection_id, provider_id, chat = EVENTS.get(event_id) or (
        OWNER,
        CONN,
        f"owner_command:chat:{event_id}",
        OWNER_CHAT,
    )
    body = f"Synthetic line of {event_id}"
    conn.execute("INSERT INTO source_bodies VALUES (?, ?, ?)", (owner, content_hash(body), body))
    conn.execute(
        "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
        " provider_id, revision, revision_authority, event_kind, provider_principal, resource_id,"
        " anchor_json, observed_at, content_hash, retention) VALUES (?, ?, ?, 1, ?, '1',"
        " 'provider_ordered', 'message', 'principal', ?, '{}', ?, ?, 'retained')",
        (event_id, owner, connection_id, provider_id, chat, STAMP, content_hash(body)),
    )


def _seed_owners(conn: sqlite3.Connection) -> None:
    for owner in (OWNER, OTHER):
        conn.execute("INSERT INTO owners VALUES (?, ?)", (owner, STAMP))
    for connection_id, owner, state, generation in (
        (CONN, OWNER, "active", 1),
        (CONN_WA, OWNER, "active", 1),
        (CONN_PAUSED, OWNER, "paused", 1),
        (CONN_MOVED, OWNER, "active", 2),
        (OTHER_CONN, OTHER, "active", 1),
    ):
        conn.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', ?, ?, ?, ?)",
            (connection_id, owner, state, generation, STAMP, STAMP),
        )
    for event_id in EVENTS:
        _event(conn, event_id)
    conn.execute(
        "INSERT INTO source_retractions VALUES (?, ?, ?, ?)", (OWNER, GONE, RETRACTOR, STAMP)
    )


def _seed_obligations(conn: sqlite3.Connection) -> None:
    due = json.dumps({"end": LATER, "zone": "Europe/Brussels", "label": "Friday at ten"})
    for n, (obligation_id, (owner, connection_id, chat, cited, origin)) in enumerate(
        OBLIGATIONS.items(), start=1
    ):
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at, origin)"
            " VALUES (?, ?, ?, ?, ?, 'other', 'Synthetic task title', 'active', 0, ?, ?, 1,"
            " 'Synthetic next step', 'owner_verified', NULL, ?, ?, ?)",
            (
                obligation_id,
                owner,
                f"sha256:{n:064x}",
                connection_id,
                chat,
                due,
                json.dumps([_reference(cited)]),
                STAMP,
                STAMP,
                origin,
            ),
        )


def _seed_memory(conn: sqlite3.Connection) -> None:
    """Notes (one derived from ERASED, one from RETRACTED), facts (one supported by ERASED), a
    trusted site and an MCP server, for each owner where the scope needs it."""
    for owner, note_id, source in (
        (OWNER, NOTE, "owner_stated"),
        (OWNER, NOTE_FROM_ERASED, "model_from_message"),
        (OWNER, NOTE_FROM_RETRACTED, "model_from_message"),
        (OTHER, NOTE, "owner_stated"),
    ):
        conn.execute(
            "INSERT INTO owner_notes (owner_id, note_id, kind, key, text, source, turn_id,"
            " created_at, updated_at, last_used_at) VALUES (?, ?, 'note', NULL,"
            " 'Synthetic note', ?, 'turn_041', ?, ?, ?)",
            (owner, note_id, source, STAMP, STAMP, STAMP),
        )
    for note_id, event_id in ((NOTE_FROM_ERASED, ERASED), (NOTE_FROM_RETRACTED, RETRACTED)):
        conn.execute(
            "INSERT INTO owner_note_derivations VALUES (?, ?, ?)",
            (OWNER, note_id, f"event:{event_id}"),
        )
        conn.execute(
            "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text,"
            " after_text, at, turn_id) VALUES (?, ?, 'save', 'note', NULL, 'Synthetic note',"
            " ?, 'turn_041')",
            (OWNER, note_id, STAMP),
        )
    for owner, facts in ((OWNER, (FACT, FACT_FROM_ERASED)), (OTHER, (OTHER_FACT,))):
        conn.execute(
            "INSERT INTO entities (owner_id, entity_id, display_name, created_at)"
            " VALUES (?, 'ent_041', 'Synthetic', ?)",
            (owner, STAMP),
        )
        conn.execute(
            "INSERT INTO fact_slots VALUES (?, 'ent_041', 'likes', ?, ?)",
            (owner, len(facts), STAMP),
        )
        for revision, fact_id in enumerate(facts, start=1):
            conn.execute(
                "INSERT INTO fact_changes (fact_id, owner_id, subject_id, predicate, revision,"
                " mutation_key, payload_hash, operation, observed_at, recorded_at, payload_json,"
                " erased) VALUES (?, ?, 'ent_041', 'likes', ?, ?, ?, 'assert', ?, ?, ?, 0)",
                (fact_id, owner, revision, f"m_{fact_id}", HASH, STAMP, STAMP, '{"v": 1}'),
            )
    conn.execute("INSERT INTO fact_supports VALUES (?, ?, ?)", (OWNER, FACT_FROM_ERASED, ERASED))
    for owner in (OWNER, OTHER):
        conn.execute(
            "INSERT INTO web_sites (owner_id, host, scheme, start_path, prefixes_json,"
            " refresh_hours, added_at) VALUES (?, ?, 'https', '/start', '[\"/\"]', 24, ?)",
            (owner, HOST, STAMP),
        )
        conn.execute(
            "INSERT INTO mcp_servers (owner_id, name, transport, program, args_json,"
            " program_sha256, env_json, secret_env_json, added_at)"
            " VALUES (?, ?, 'stdio', 'synthetic-server', '[]', ?, '{}', '[]', ?)",
            (owner, SERVER, HASH, STAMP),
        )


def _turn(
    conn: sqlite3.Connection, owner: str, event_id: str, cited: list[str] | None, n: int
) -> None:
    """One owner turn on `event_id` and John's reply to it, citing `cited`."""
    cursor = conn.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id, created_at)"
        " VALUES (?, 'ses_041', 'owner', ?, ?, ?)",
        (owner, f"Synthetic question {n}", event_id, STAMP),
    )
    conn.execute(
        "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
        " cited_json, plan_json, created_at) VALUES (?, 'ses_041', 'assistant', ?, ?, ?,"
        ' \'{"outcome":"answered"}\', ?)',
        (
            owner,
            f"Synthetic answer {n}",
            cursor.lastrowid,
            None if cited is None else json.dumps(cited),
            STAMP,
        ),
    )


def _seed_turns(conn: sqlite3.Connection) -> None:
    for owner in (OWNER, OTHER):
        conn.execute(
            "INSERT INTO conversation_sessions (owner_id, session_id, started_at)"
            " VALUES (?, 'ses_041', ?)",
            (owner, STAMP),
        )
    # The erased message is itself an owner turn: its own reply goes with it (025).
    _turn(conn, OWNER, ERASED, [f"event:{ERASED}"], 0)
    for n, cited in enumerate(CITATIONS, start=1):
        event_id = f"evt_041_turn_{n}"
        _event(conn, event_id)
        _turn(conn, OWNER, event_id, cited, n)
    _turn(conn, OTHER, OTHER_TURN_EVENT, OTHER_CITATIONS, 99)


def _seed_actions(conn: sqlite3.Connection) -> None:
    for n, action in enumerate(ACTIONS, start=1):
        evidence = [_reference(ERASED)] if action.link == "cites" else []
        obligation = {
            "reached": OTHER_OBL if action.owner == OTHER else OBL_CHAT,
            "task": OBL_TASK,
        }.get(action.link)
        payload = json.dumps(
            {"arguments": {"template": action.template, "text": f"Synthetic notice {n}"}}
        )
        conn.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, nonce_hash, attempts, redacted, created_at, expires_at,"
            " updated_at) VALUES (?, ?, ?, 1, 1, 1, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
            (
                action.owner,
                action.action_id,
                action.capability,
                f"sha256:{n:064x}",
                HASH,
                None if action.redacted else payload,
                None if action.redacted else f"Synthetic preview {n}",
                json.dumps(evidence),
                obligation,
                None if obligation is None else 1,
                action.state,
                HASH,
                int(action.redacted),
                STAMP,
                LATER,
                STAMP,
            ),
        )


def _seed_pages(conn: sqlite3.Connection) -> None:
    for (owner, page_id), (state, sources) in PAGES.items():
        conn.execute(
            "INSERT INTO memory_pages VALUES (?, ?, 1, 0, '{}', ?, ?, ?, ?)",
            (owner, page_id, '{"p": 1}' if state == "ready" else None, HASH, state, STAMP),
        )
        for source in sources:
            conn.execute(
                "INSERT INTO memory_page_sources VALUES (?, ?, ?)", (owner, page_id, source)
            )


def _seed(conn: sqlite3.Connection) -> None:
    _seed_owners(conn)
    _seed_obligations(conn)
    _seed_memory(conn)
    _seed_turns(conn)
    _seed_actions(conn)
    _seed_pages(conn)


# --- helpers --------------------------------------------------------------------------------------

# The columns that triggers stamp with the wall clock (`strftime(..., 'now')`), as of 041. The
# twins run the same erasure a few milliseconds apart, so only these may differ, and only where
# the trigger wrote the time: a value the fixture wrote stays compared.
WALL_CLOCK = {
    ("obligation_redactions", "recorded_at"),  # 040 record_obligation_redaction
    ("owner_note_history", "at"),  # 030 erase_owner_notes_on_event_erasure, _on_retraction
    ("chat_skill_history", "at"),  # 029 erase_chat_skills_on_event_erasure, _on_retraction
    ("skill_catalog_heads", "updated_at"),  # 012 erase_skill_derivatives
    ("skill_activation_audit", "recorded_at"),  # 012 erase_skill_derivatives
}
FIXTURE_TIMES = {STAMP, LATER}


def _migration(version: int) -> Migration:
    return next(m for m in load_migrations() if m.version == version)


def _upgrade(conn: sqlite3.Connection) -> None:
    """Exactly 041, in one transaction as `migrate` runs it (later migrations are their own)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        _apply(conn, _migration(41))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    assert schema_version(conn) == 41


def _copy(source: Path, target: Path) -> sqlite3.Connection:
    with closing(connect(source)) as original, closing(sqlite3.connect(target)) as copy:
        original.backup(copy)
    return connect(target)


def _all_rows(
    conn: sqlite3.Connection,
    *,
    mask_times: bool = True,
    skip: tuple[str, ...] = ("schema_version",),
) -> dict[str, list[Row]]:
    """Every row of every table but `skip`, sorted (some tables are WITHOUT ROWID). FTS virtual
    tables are left out; their shadow tables are ordinary tables and are compared. With
    `mask_times`, a value in a `WALL_CLOCK` column that the fixture did not write is replaced by a
    marker; every other value, timestamps included, is compared as stored. The version rows are
    skipped by default: the twins differ there by design."""
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            " AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"
        )
        if r[0] not in skip
    ]

    found: dict[str, list[Row]] = {}
    for table in tables:
        cursor = conn.execute(f'SELECT * FROM "{table}"')  # noqa: S608  # names from sqlite_master
        clock = [mask_times and (table, column[0]) in WALL_CLOCK for column in cursor.description]
        found[table] = sorted(
            (
                tuple(
                    "<wall clock>" if masked and value not in FIXTURE_TIMES else value
                    for masked, value in zip(clock, row, strict=True)
                )
                for row in cursor
            ),
            key=repr,
        )
    return found


def _focus(conn: sqlite3.Connection, owner: str) -> dict[str, list[Row]]:
    """The rows the 15 triggers write, of one owner."""
    queries = {
        "actions": "SELECT action_id, state, redacted, payload_json, preview FROM actions"
        " WHERE owner_id = ? ORDER BY action_id",
        "conversation_turns": "SELECT seq, role, text, event_id, reply_to_seq, cited_json,"
        " plan_json FROM conversation_turns WHERE owner_id = ? ORDER BY seq",
        "memory_pages": "SELECT page_id, state, page_json FROM memory_pages WHERE owner_id = ?"
        " ORDER BY page_id",
    }
    return {name: [tuple(r) for r in conn.execute(sql, (owner,))] for name, sql in queries.items()}


def _action(conn: sqlite3.Connection, action: Action) -> Row:
    return tuple(
        conn.execute(
            "SELECT state, redacted, payload_json, preview FROM actions WHERE action_id = ?",
            (action.action_id,),
        ).fetchone()
    )


def _trigger_order(conn: sqlite3.Connection) -> list[str]:
    """Trigger names in creation order (SQLite fires the triggers of one event newest first)."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY rowid"
        )
    ]


def _bodies(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        r[0]: r[1]
        for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
    }


def _span(body: str, clause: str) -> tuple[int, int]:
    """Where `clause` (whitespace collapsed) is in `body`, whatever its line breaks; once."""
    pattern = r"\s+".join(re.escape(token) for token in clause.split())
    found = [m.span() for m in re.finditer(pattern, body)]
    assert len(found) == 1, (clause, len(found))
    return found[0]


def _run(conn: sqlite3.Connection, steps: tuple[Step, ...]) -> None:
    for sql, parameters in steps:
        conn.execute(sql, parameters)


def _erase(event_id: str) -> Step:
    return ("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event_id,))


def _forget(connection_id: str) -> Step:
    return ("UPDATE connections SET state = 'forgotten' WHERE connection_id = ?", (connection_id,))


SCOPES: dict[str, tuple[Step, ...]] = {
    "erase_event": (_erase(ERASED),),
    "erase_owner_task_event": (_erase(TASK_EVENT),),
    "erase_family_event": (_erase(KEPT),),
    "retract": (
        (
            "INSERT INTO source_retractions VALUES (?, ?, ?, ?)",
            (OWNER, RETRACTED, RETRACTOR, STAMP),
        ),
    ),
    "redact_obligation": (
        (
            "INSERT INTO obligation_redactions VALUES (?, ?, 1, ?, ?)",
            (OWNER, OBL_REDACT, KEPT, STAMP),
        ),
    ),
    "erase_fact": (
        (
            "UPDATE fact_changes SET payload_json = NULL, erased = 1"
            " WHERE owner_id = ? AND fact_id = ?",
            (OWNER, FACT),
        ),
    ),
    "remove_note": (("DELETE FROM owner_notes WHERE owner_id = ? AND note_id = ?", (OWNER, NOTE)),),
    "remove_site": (("DELETE FROM web_sites WHERE owner_id = ? AND host = ?", (OWNER, HOST)),),
    "remove_mcp_server": (
        ("DELETE FROM mcp_servers WHERE owner_id = ? AND name = ?", (OWNER, SERVER)),
    ),
    "forget_connection": (_forget(CONN_WA),),
    "forget_main_connection": (_forget(CONN),),
}
# All of them on one database. The direct obligation redaction comes before the family-chat
# erasure, whose trigger records the same redaction row with INSERT OR IGNORE.
SCOPES["everything_in_turn"] = tuple(
    step
    for name in (
        "retract",
        "redact_obligation",
        "erase_fact",
        "remove_note",
        "remove_site",
        "remove_mcp_server",
        "erase_event",
        "erase_owner_task_event",
        "erase_family_event",
        "forget_connection",
        "forget_main_connection",
    )
    for step in SCOPES[name]
)
# Scopes whose first erasure is ERASED's (directly or through its connection); in the combined
# scope, the earlier steps have already cancelled the held answers.
REACHES_ERASED = ("erase_event", "forget_main_connection")
REACHES_PAGES = (*REACHES_ERASED, "erase_family_event", "forget_connection", "everything_in_turn")


@pytest.fixture(scope="module")
def world_040(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The seeded world at version 40, built once and copied by each test."""
    path = tmp_path_factory.mktemp("migration_041") / "world40.db"
    conn = _at(path, 40)
    try:
        assert schema_version(conn) == 40
        _seed(conn)
    finally:
        conn.close()
    return path


@pytest.fixture
def twins(
    world_040: Path, tmp_path: Path
) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    """Two byte-for-byte copies of the world; the second is migrated to 041 and opened again, so
    its triggers are the ones a new connection loads from the file."""
    at_40 = _copy(world_040, tmp_path / "twin40.db")
    at_41 = _copy(world_040, tmp_path / "twin41.db")
    _upgrade(at_41)
    at_41.close()
    at_41 = connect(tmp_path / "twin41.db")
    assert schema_version(at_40) == 40 and schema_version(at_41) == 41
    assert _all_rows(at_41) == _all_rows(at_40)  # the upgrade itself changes no row
    yield at_40, at_41
    at_40.close()
    at_41.close()


def test_it_is_the_next_migration_after_040() -> None:
    migrations = load_migrations()
    assert [m.version for m in migrations] == list(range(1, len(migrations) + 1))
    assert migrations[40].name == "041_erasure_rule_views.sql"


# --- A1 and A2: the same erasure, the same rows ------------------------------------------------


@pytest.mark.parametrize("scope", list(SCOPES))
def test_the_same_erasure_changes_the_same_rows_at_040_and_at_041(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], scope: str
) -> None:
    """A1 and A2. Every raw erasure the 19 triggers answer (an event erased, a source retracted, an
    obligation redacted, a fact erased, a note, a site or an MCP server removed, a connection
    forgotten, and all of them in turn) leaves every table of the two twins identical: the
    notices, John's replies, the pages, and everything the triggers left alone write."""
    at_40, at_41 = twins
    before = _focus(at_40, OWNER)
    theirs = _focus(at_40, OTHER)
    for conn in twins:
        _run(conn, SCOPES[scope])

    assert _focus(at_41, OWNER) == _focus(at_40, OWNER)
    assert _all_rows(at_41) == _all_rows(at_40)
    # Not vacuous: each scope cancels or redacts notices of the owner, and the page scopes erase a
    # page; the other owner, with the same names and references, keeps every row.
    after = _focus(at_40, OWNER)
    assert after["actions"] != before["actions"]
    if scope in REACHES_PAGES:
        erased_before = {r[0] for r in before["memory_pages"] if r[1] == "erased"}
        assert {r[0] for r in after["memory_pages"] if r[1] == "erased"} > erased_before
    assert _focus(at_40, OTHER) == theirs == _focus(at_41, OTHER)


@pytest.mark.parametrize("scope", REACHES_ERASED)
def test_a_held_notice_the_erasure_reaches_ends_as_it_ends_at_040(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], scope: str
) -> None:
    """A2 (F1). 040's `erase_action_payloads` fires before the notice triggers on both twins: a
    `known_not_sent` notice whose evidence cites the erased event, or whose obligation the erasure
    reaches, keeps `known_not_sent` and is redacted; an unsent one is cancelled and redacted."""
    for conn in twins:
        _run(conn, SCOPES[scope])

    reached = [
        a for a in ACTIONS if a.owner == OWNER and a.link in {"cites", "reached"} and not a.redacted
    ]
    assert {(a.capability, a.template) for a in reached if a.state == "known_not_sent"} >= {
        ("notify_owner", t) for t in TEMPLATES
    }
    for action in reached:
        if action.state in UNSENT:
            kept = "known_not_sent" if action.state == "known_not_sent" else "cancelled"
            for conn in twins:
                assert _action(conn, action) == (kept, 1, None, None), action.action_id


# The notice triggers on `source_events.retention`, the event 040's four fire on, and the template
# whose held notice each one cancels when it fires before `erase_action_payloads`.
OUT_OF_ORDER = {
    "erase_cited_replies_on_event_erasure": "owner_answer",  # 025
    "erase_unsent_briefing_notices": "briefing",  # 032
    "erase_unsent_owner_replies_on_event_erasure": "owner_reply",  # 039
}


@pytest.mark.parametrize("name", list(OUT_OF_ORDER))
def test_a_notice_trigger_created_after_040s_four_turns_the_twins_red(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], name: str
) -> None:
    """The twin test sees the firing order: recreated once more, each notice trigger on the erased
    event is newer than 040's four, fires first, and cancels a held notice of its template that
    040 keeps as `known_not_sent`. This is the change F1 prevents by recreating 040's four last."""
    at_40, at_41 = twins
    (sql,) = at_41.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()
    at_41.execute(f"DROP TRIGGER {name}")  # a name from OUT_OF_ORDER, not input
    at_41.execute(sql)
    for conn in twins:
        _run(conn, SCOPES["erase_event"])

    assert _all_rows(at_41) != _all_rows(at_40)
    held = Action(OWNER, "notify_owner", OUT_OF_ORDER[name], "known_not_sent", "cites")
    assert _action(at_40, held) == ("known_not_sent", 1, None, None)
    assert _action(at_41, held) == ("cancelled", 1, None, None)


def test_the_19_triggers_keep_their_creation_order_with_040s_four_last(
    twins: tuple[sqlite3.Connection, sqlite3.Connection],
) -> None:
    """A2. The 15 view readers keep their order of 007 to 039, 040's four come after them and are
    the newest triggers of the schema, and every other trigger keeps its place."""
    at_40, at_41 = twins
    before, after = _trigger_order(at_40), _trigger_order(at_41)
    assert [n for n in before if n in RECREATED] == list(RECREATED)
    assert after[-len(RECREATED) :] == list(RECREATED)
    assert after[-len(LAST_FOUR) :] == list(LAST_FOUR)
    assert [n for n in after if n not in RECREATED] == [n for n in before if n not in RECREATED]
    assert sorted(after) == sorted(before)


# The tables of the erasure events whose triggers may cancel owner notices (H5a store 20).
NOTICE_EVENT_TABLES = (
    "source_events",
    "source_retractions",
    "obligation_redactions",
    "fact_changes",
    "owner_notes",
    "web_sites",
    "mcp_servers",
)
_WRITES_ACTIONS = re.compile(r"\bUPDATE\s+actions\b", re.IGNORECASE)


def test_at_the_head_040s_four_are_newer_than_every_notice_trigger(tmp_path: Path) -> None:
    """F1 at the newest schema, whatever migrations come after 041. On a fully migrated database,
    each of 040's four has a higher `sqlite_master` rowid (it was created later, so SQLite fires it
    first) than every trigger on an erasure event that writes `actions`, found by its SQL, not by a
    list. A later migration that recreates a notice trigger must recreate 040's four after it.

    Within the four, `erase_action_payloads` must also stay newer than
    `record_obligation_redaction`: the redaction row it inserts fires 025's and 039's
    obligation-redaction triggers, which would otherwise cancel a held notice first."""
    conn = connect(tmp_path / "head.db")
    try:
        migrate(conn)
        triggers = conn.execute(
            "SELECT rowid, name, tbl_name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
    finally:
        conn.close()

    rowid_of = {name: rowid for rowid, name, _, _ in triggers}
    notices = {
        name: rowid
        for rowid, name, table, sql in triggers
        if table in NOTICE_EVENT_TABLES
        and name not in LAST_FOUR
        # 045's text-drop trigger fires on `body_ref`, never together with the four (they fire on
        # `retention`), so the firing order between them cannot matter.
        and not re.search(r"UPDATE\s+OF\s+body_ref", sql, re.IGNORECASE)
        and _WRITES_ACTIONS.search(re.sub(r"--[^\n]*", "", sql))
    }
    # Not vacuous: the 13 notice triggers of 025 to 039 are among those found.
    assert set(notices) >= set(VIEW_READERS) - {"erase_memory_pages", "forget_connection_pages"}
    oldest_of_four = min(rowid_of[name] for name in LAST_FOUR)
    assert {name: rowid for name, rowid in notices.items() if rowid > oldest_of_four} == {}
    assert rowid_of["erase_action_payloads"] > rowid_of["record_obligation_redaction"]


# --- A3: the recreated bodies ---------------------------------------------------------------------


def test_each_view_reader_differs_from_040_only_in_its_replaced_clause(tmp_path: Path) -> None:
    conn = _at(tmp_path / "bare40.db", 40)
    try:
        before, old = schema_objects(conn), _bodies(conn)
        _upgrade(conn)
        after, new = schema_objects(conn), _bodies(conn)
    finally:
        conn.close()

    # The whole schema: two new views, the 15 view readers changed, nothing else changed or gone.
    assert set(after) - set(before) == VIEWS
    assert set(before) - set(after) == set()
    assert {key for key in before if before[key] != after[key]} == {
        ("trigger", name) for name in VIEW_READERS
    }
    assert set(CLAUSES) == set(VIEW_READERS)
    for name in LAST_FOUR:
        assert new[name] == old[name], name  # byte for byte as 040 wrote them
    for name, (inline, view) in CLAUSES.items():
        old_start, old_end = _span(old[name], inline)
        new_start, new_end = _span(new[name], view)
        assert new[name][:new_start] == old[name][:old_start], name
        assert new[name][new_end:] == old[name][old_end:], name  # SET, CASE, other statements
        assert "owner_command:task" not in new[name] and " LIKE " not in new[name].upper()


# --- the views ------------------------------------------------------------------------------------


def test_the_views_select_what_the_inline_rules_selected_and_no_body(
    twins: tuple[sqlite3.Connection, sqlite3.Connection],
) -> None:
    _, at_41 = twins
    columns = {
        view: [r[1] for r in at_41.execute(f"PRAGMA table_info({view})")]
        for _, view in sorted(VIEWS)
    }
    assert columns == {
        "memory_page_eligible_sources": ["owner_id", "page_id", "event_id"],
        "unsent_owner_notices": ["owner_id", "action_id", "template"],
    }
    notices = {tuple(r) for r in at_41.execute("SELECT * FROM unsent_owner_notices")}
    assert notices == {
        (a.owner, a.action_id, a.template)
        for a in ACTIONS
        if a.capability == "notify_owner" and not a.redacted and a.state in UNSENT
    }
    eligible = {tuple(r) for r in at_41.execute("SELECT * FROM memory_page_eligible_sources")}
    assert eligible == {
        (owner, page_id, source)
        for (owner, page_id), (_, sources) in PAGES.items()
        for source in sources
        if source not in {GONE, PAUSED, MOVED}
    }


# --- crash, re-apply, downgrade -------------------------------------------------------------------

CUTS = {
    # after every DROP, before any CREATE TRIGGER: the 19 triggers are gone
    "after_the_drops": ("DROP TRIGGER erase_obligation_step_labels;\n", True),
    # the 15 view readers are back, 040's four are still dropped
    "before_040s_four": ("CREATE TRIGGER erase_obligation_and_run_text", False),
}


@pytest.mark.parametrize("cut", list(CUTS))
def test_a_041_that_fails_midway_rolls_back_whole_and_can_be_applied_again(
    world_040: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    conn = _copy(world_040, tmp_path / "crash.db")
    try:
        real = load_migrations()
        sql = _migration(41).sql
        anchor, after_anchor = CUTS[cut]
        assert sql.count(anchor) == 1
        at = sql.index(anchor) + (len(anchor) if after_anchor else 0)
        failing = "INSERT INTO no_such_table VALUES (1);\n\n"  # fixed text, nothing interpolated
        broken = Migration(41, "041_erasure_rule_views.sql", sql[:at] + failing + sql[at:])
        monkeypatch.setattr(db_connection, "load_migrations", lambda: (*real[:40], broken))
        before = (schema_objects(conn), _trigger_order(conn), _all_rows(conn, mask_times=False))

        with pytest.raises(sqlite3.OperationalError, match="no_such_table"):
            migrate(conn)

        assert schema_version(conn) == 40
        assert (schema_objects(conn), _trigger_order(conn), _all_rows(conn, mask_times=False)) == (
            before
        )

        monkeypatch.setattr(db_connection, "load_migrations", lambda: real[:41])
        migrate(conn)
        assert schema_version(conn) == 41
        assert schema_objects(conn) == scratch_objects(41)
        assert _trigger_order(conn)[-len(RECREATED) :] == list(RECREATED)
        assert _all_rows(conn, mask_times=False) == before[2]
    finally:
        conn.close()


def test_migrate_on_a_041_database_changes_nothing(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, at_41 = twins
    real = load_migrations()
    monkeypatch.setattr(db_connection, "load_migrations", lambda: real[:41])

    def state() -> tuple[object, ...]:
        versions = [tuple(r) for r in at_41.execute("SELECT * FROM schema_version ORDER BY 1")]
        return (
            schema_objects(at_41),
            _trigger_order(at_41),
            _all_rows(at_41, mask_times=False),
            versions,
        )

    applied = state()
    migrate(at_41)  # already at 041: nothing to do
    assert state() == applied


def test_downgrade_newest_undoes_041_and_migrate_brings_it_back(
    world_040: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A4. `downgrade_newest`, as it is, gives back 040's schema (no views, the 15 bodies of 007 to
    039) and keeps every row; `migrate` then restores 041 and its creation order. Pinned to 041 as
    the newest migration, so this keeps testing 041 after later migrations exist.

    Known limit of the helper, not of 041: the downgrade recreates only the 15 triggers whose SQL
    differs, so on the downgraded file they are newer than 040's four (041 left those four with
    the same SQL). Nothing runs an erasure on a downgraded file (lessons, 27 Nov); the upgrade
    recreates all 19 in order, which is checked here."""
    real = load_migrations()
    monkeypatch.setattr(schema_support, "SUPPORTED_SCHEMA_VERSION", 41)
    monkeypatch.setattr(db_connection, "load_migrations", lambda: real[:41])
    path = tmp_path / "pa.db"
    conn = _copy(world_040, path)
    try:
        _upgrade(conn)
        rows = _all_rows(conn, mask_times=False)
    finally:
        conn.close()

    with closing(sqlite3.connect(path, isolation_level=None)) as raw:
        downgrade_newest(raw)
        assert schema_version(raw) == 40
        assert schema_objects(raw) == scratch_objects(40)
        assert _all_rows(raw, mask_times=False) == rows

    upgraded = connect(path)
    try:
        migrate(upgraded)
        assert schema_version(upgraded) == 41
        assert schema_objects(upgraded) == scratch_objects(41)
        assert _trigger_order(upgraded)[-len(RECREATED) :] == list(RECREATED)
        assert _all_rows(upgraded, mask_times=False) == rows
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        upgraded.close()
