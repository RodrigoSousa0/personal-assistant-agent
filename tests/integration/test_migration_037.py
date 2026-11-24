"""Migration 037 (DR1a, deep review F1): a task the owner created survives `/forget chat`.

The three erasure triggers of migrations 010 and 011 are created again with one change: their
chat-wide clause no longer reaches an owner-authored obligation (non-empty evidence whose every
provider ID starts with `owner_command:task:`, the rule of `is_owner_authored`). These tests pin
the recreated bodies against the old ones, upgrade a populated version-36 database, check the
selection for every evidence shape (look-alike prefixes included) and the unchanged "cites the
erased event" clause, and run the `/forget chat` erasure over a task the owner made. Every fixture
is synthetic.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.models import EvidenceRef, Obligation, TimeWindow, TrustedChannel
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    Migration,
    load_migrations,
    schema_version,
)
from pa.memory.conversation import ConversationLog
from pa.obligations.service import OWNER_TASK_PREFIX, is_owner_authored
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, build_world, ctx
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

STAMP = "2026-11-24T09:00:00.000000Z"
LATER = "2026-11-24T10:00:00.000000Z"
OWNER = "owner_037"
CONN = "conn_control_037"
CHAT = "chat_control"
FAMILY = "chat_family"
HASH = "sha256:" + "e" * 64
type Row = tuple[object, ...]
TRIGGERS = ("erase_obligation_and_run_text", "record_obligation_redaction", "erase_action_payloads")
CHAT_CLAUSE = "(connection_id = NEW.connection_id AND resource_id = NEW.resource_id"
# What 037 inserts after the chat-wide clause, comments dropped and whitespace collapsed.
OWNER_AUTHORED_EXCEPTION = (
    "AND NOT (json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS ("
    " SELECT 1 FROM json_each(obligations.evidence_json) AS evidence"
    " WHERE NOT (coalesce(json_extract(evidence.value, '$.provider_id'), '')"
    " GLOB 'owner_command:task:*') ))"
)

# Every provider ID an obligation below cites, with its event and its chat.
EVENTS: dict[str, tuple[str, str]] = {
    "owner_command:task:aa": ("evt_task_aa", CHAT),
    "owner_command:task:bb": ("evt_task_bb", CHAT),
    "owner_command:chat:m1": ("evt_chat_m1", CHAT),
    "owner_command:chat:m_erased": ("evt_chat_erased", CHAT),
    "tg:5551": ("evt_tg_5551", CHAT),
    "owner_command_task:aa": ("evt_look_underscore", CHAT),
    "ownerXcommand:task:aa": ("evt_look_wildcard", CHAT),
    "OWNER_COMMAND:TASK:aa": ("evt_look_case", CHAT),
    "tg:owner_command:task:aa": ("evt_look_contains", CHAT),
    "owner_command:taskaa": ("evt_look_separator", CHAT),
    "tg:9": ("evt_family_9", FAMILY),
}
ERASED_CHAT_MESSAGE = "evt_chat_erased"  # a control-chat message no control-chat obligation cites
OWNER_TASK_EVENT = "evt_task_aa"


@dataclass(frozen=True, slots=True)
class Shape:
    """One obligation's evidence. `None` is a reference without a provider ID (it points at the
    `m1` chat message). `owner_authored` is the hand-written truth the triggers must follow."""

    name: str
    provider_ids: tuple[str | None, ...]
    owner_authored: bool
    resource: str = CHAT

    @property
    def obligation_id(self) -> str:
        return f"obl_{self.name}"

    @property
    def event_ids(self) -> tuple[str, ...]:
        return tuple(EVENTS[p or "owner_command:chat:m1"][0] for p in self.provider_ids)


SHAPES = (
    Shape("owner_task", ("owner_command:task:aa",), True),
    Shape("other_owner_task", ("owner_command:task:bb",), True),
    Shape("two_owner_tasks", ("owner_command:task:aa", "owner_command:task:bb"), True),
    Shape("chat_message", ("owner_command:chat:m1",), False),
    Shape("provider_message", ("tg:5551",), False),
    Shape("mixed", ("owner_command:task:aa", "owner_command:chat:m1"), False),
    Shape("mixed_provider_first", ("tg:5551", "owner_command:task:aa"), False),
    # Near misses. `LIKE 'owner_command:task:%'` would wrongly accept the wildcard and the case
    # look-alikes (`_` matches any character, LIKE ignores ASCII case); GLOB accepts none.
    Shape("underscore_lookalike", ("owner_command_task:aa",), False),
    Shape("like_wildcard_lookalike", ("ownerXcommand:task:aa",), False),
    Shape("case_lookalike", ("OWNER_COMMAND:TASK:aa",), False),
    Shape("contains_the_prefix", ("tg:owner_command:task:aa",), False),
    Shape("prefix_without_separator", ("owner_command:taskaa",), False),
    Shape("no_evidence", (), False),
    Shape("reference_without_provider_id", ("owner_command:task:aa", None), False),
    Shape("family_chat", ("tg:9",), False, FAMILY),
    Shape("family_chat_cites_the_message", ("owner_command:chat:m_erased",), False, FAMILY),
)
TITLE = "Synthetic task title"
LABEL = "Friday at ten"
NEXT = "Synthetic next step"


def _expected_reach(shape: Shape, erased_event: str) -> bool:
    """The 037 rule: an obligation that cites the erased event, or one of the erased event's chat
    that the owner did not create."""
    erased_chat = next(chat for event, chat in EVENTS.values() if event == erased_event)
    cites = erased_event in shape.event_ids
    return cites or (shape.resource == erased_chat and not shape.owner_authored)


def _reference(provider_id: str | None) -> dict[str, object]:
    event_id = EVENTS[provider_id or "owner_command:chat:m1"][0]
    ref: dict[str, object] = {
        "source_event_id": event_id,
        "revision": "1",
        "span_start": 0,
        "span_end": 5,
        "observed_at": STAMP,
        "url": None,
    }
    if provider_id is not None:
        ref["provider_id"] = provider_id
    return ref


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
    conn.execute(
        "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
        (CONN, OWNER, STAMP, STAMP),
    )
    for provider_id, (event_id, chat) in EVENTS.items():
        body = f"Synthetic line of {event_id}"
        conn.execute(
            "INSERT INTO source_bodies VALUES (?, ?, ?)", (OWNER, content_hash(body), body)
        )
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention)"
            " VALUES (?, ?, ?, 1, ?, '1', 'provider_ordered', 'message', 'principal', ?, '{}', ?,"
            " ?, 'retained')",
            (event_id, OWNER, CONN, provider_id, chat, STAMP, content_hash(body)),
        )
    due = json.dumps({"end": LATER, "zone": "Europe/Brussels", "label": LABEL, "uncertain": False})
    for n, shape in enumerate(SHAPES, start=1):
        evidence = json.dumps([_reference(p) for p in shape.provider_ids])
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'other', ?, 'active', 0, ?, ?, 1, ?, 'owner_verified', NULL,"
            " ?, ?)",
            (
                shape.obligation_id,
                OWNER,
                f"sha256:{n:064x}",
                CONN,
                shape.resource,
                TITLE,
                due,
                evidence,
                NEXT,
                STAMP,
                STAMP,
            ),
        )
        _pending_action(conn, OWNER, f"act_{shape.name}", shape.obligation_id, n)


def _pending_action(
    conn: sqlite3.Connection, owner: str, action_id: str, obligation_id: str, n: int
) -> None:
    """An action awaiting the owner's approval, pinned to the obligation, citing no event: only
    the obligation selection of `erase_action_payloads` can reach it."""
    conn.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, obligation_id, obligation_revision,"
        " state, nonce_hash, attempts, redacted, created_at, expires_at, updated_at)"
        " VALUES (?, ?, 'notify_owner', 1, 1, 1, ?, 1, ?, ?, 'Synthetic preview', '[]', ?, 1,"
        " 'awaiting_approval', ?, 0, 0, ?, ?, ?)",
        (
            owner,
            action_id,
            f"sha256:{1000 + n:064x}",
            HASH,
            json.dumps({"n": n}),
            obligation_id,
            HASH,
            STAMP,
            LATER,
            STAMP,
        ),
    )


def _erase(conn: sqlite3.Connection, event_id: str) -> None:
    conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event_id,))


def _reached(conn: sqlite3.Connection, obligation_id: str) -> tuple[bool, bool, bool]:
    """Per trigger: the text was redacted, a redaction was recorded, the pending action lost its
    payload and was cancelled. An untouched obligation keeps every value exactly."""
    row = conn.execute(
        "SELECT title, json_extract(due_json, '$.label') AS label, next_action, revision"
        " FROM obligations WHERE obligation_id = ?",
        (obligation_id,),
    ).fetchone()
    action = conn.execute(
        "SELECT state, redacted, payload_json, preview FROM actions WHERE obligation_id = ?",
        (obligation_id,),
    ).fetchone()
    recorded = conn.execute(
        "SELECT COUNT(*) FROM obligation_redactions WHERE obligation_id = ?", (obligation_id,)
    ).fetchone()[0]
    text = (row["title"], row["label"], row["next_action"])
    assert text in {(TITLE, LABEL, NEXT), ("Source erased", None, None)}, text
    assert row["revision"] == 1  # a redaction never bumps the revision (migration 011)
    if action["redacted"]:
        assert tuple(action) == ("cancelled", 1, None, None)
    else:
        assert action["state"] == "awaiting_approval" and action["payload_json"] is not None
        assert action["preview"] == "Synthetic preview"
    return text[0] == "Source erased", recorded > 0, action["redacted"] == 1


def _mismatches(conn: sqlite3.Connection, erased_event: str) -> dict[str, tuple[object, ...]]:
    found: dict[str, tuple[object, ...]] = {}
    for shape in SHAPES:
        want = _expected_reach(shape, erased_event)
        got = _reached(conn, shape.obligation_id)
        if got != (want, want, want):
            found[shape.name] = (want, got)
    return found


def _triggers(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        r["name"]: r["sql"]
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name ="
            " 'source_events'"
        )
    }


def _insertion(old: str, new: str) -> tuple[int, str]:
    """Where `new` differs from `old` and what it adds there; fails unless `new` is `old` with one
    block inserted and nothing removed or changed."""
    shortest = min(len(old), len(new))
    start = 0
    while start < shortest and old[start] == new[start]:
        start += 1
    tail = 0
    while tail < shortest - start and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    assert old[start : len(old) - tail] == "", "037 removed or changed text of the old body"
    return start, new[start : len(new) - tail]


def _sql_only(text: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", text).split())


def _migration_037() -> Migration:
    return next(m for m in load_migrations() if m.version == 37)


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    tables = (
        "connections",
        "source_events",
        "source_bodies",
        "obligations",
        "actions",
        "obligation_redactions",
    )
    return {
        table: [tuple(r) for r in conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid")]  # noqa: S608  # fixed names
        for table in tables
    }


@pytest.fixture
def at_036(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at36.db", 36)
    yield conn
    conn.close()


@pytest.fixture
def upgraded(at_036: sqlite3.Connection) -> sqlite3.Connection:
    _seed(at_036)
    _apply(at_036, _migration_037())
    return at_036


def test_it_is_the_next_migration_after_036_and_the_schema_version_follows() -> None:
    migrations = load_migrations()
    assert [m.version for m in migrations] == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert SUPPORTED_SCHEMA_VERSION >= 37
    assert migrations[36].name == "037_owner_tasks_survive_chat_erasure.sql"


def test_only_the_chat_wide_clause_of_the_three_triggers_changes(
    at_036: sqlite3.Connection,
) -> None:
    before = _triggers(at_036)
    _apply(at_036, _migration_037())
    after = _triggers(at_036)

    assert set(after) == set(before)  # all three are back, and no trigger was added or lost
    for name in set(before) - set(TRIGGERS):
        assert after[name] == before[name], name
    for name in TRIGGERS:
        old, new = before[name], after[name]
        assert old.count(CHAT_CLAUSE + ")") == 1, name
        at, inserted = _insertion(old, new)
        # The exception sits inside the chat-wide clause and nowhere else: the "cites the erased
        # event" clause, the runs clause and the action CASE are the old text.
        assert old[:at].endswith(CHAT_CLAUSE) and old[at:].startswith(")"), name
        assert _sql_only(inserted) == OWNER_AUTHORED_EXCEPTION, name
        assert f"GLOB '{OWNER_TASK_PREFIX}*'" in inserted
        assert " LIKE " not in _sql_only(inserted).upper()


def test_upgrading_a_populated_036_database_keeps_every_row(at_036: sqlite3.Connection) -> None:
    assert schema_version(at_036) == 36
    _seed(at_036)
    before = _snapshot(at_036)

    _apply(at_036, _migration_037())

    assert schema_version(at_036) == 37
    assert _snapshot(at_036) == before
    assert at_036.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_036.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_036.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_before_037_a_chat_erasure_redacted_the_owners_tasks(at_036: sqlite3.Connection) -> None:
    """The defect 037 fixes, and proof that the selection test below can fail: at version 36 one
    erased chat message reaches every obligation of the chat, the owner's own tasks included."""
    _seed(at_036)
    _erase(at_036, ERASED_CHAT_MESSAGE)
    for shape in SHAPES:
        if shape.owner_authored:
            assert _reached(at_036, shape.obligation_id) == (True, True, True), shape.name


def test_a_chat_erasure_skips_only_owner_authored_obligations(
    upgraded: sqlite3.Connection,
) -> None:
    _erase(upgraded, ERASED_CHAT_MESSAGE)
    assert _mismatches(upgraded, ERASED_CHAT_MESSAGE) == {}
    # Spelled out for the cases the brief names.
    assert _reached(upgraded, "obl_owner_task") == (False, False, False)
    assert _reached(upgraded, "obl_two_owner_tasks") == (False, False, False)
    for name in (
        "chat_message",
        "mixed",
        "underscore_lookalike",
        "like_wildcard_lookalike",
        "contains_the_prefix",
        "reference_without_provider_id",
        "family_chat_cites_the_message",
    ):
        assert _reached(upgraded, f"obl_{name}") == (True, True, True), name
    assert _reached(upgraded, "obl_family_chat") == (False, False, False)


def test_erasing_the_owner_task_event_itself_still_redacts_the_task(
    upgraded: sqlite3.Connection,
) -> None:
    """The "cites the erased event" clause is unchanged for every obligation: the owner's task
    goes when its own event goes. A task the owner made from another message stays."""
    _erase(upgraded, OWNER_TASK_EVENT)
    assert _mismatches(upgraded, OWNER_TASK_EVENT) == {}
    assert _reached(upgraded, "obl_owner_task") == (True, True, True)
    assert _reached(upgraded, "obl_two_owner_tasks") == (True, True, True)
    assert _reached(upgraded, "obl_other_owner_task") == (False, False, False)


def test_forgetting_the_connection_still_redacts_the_owners_tasks(
    upgraded: sqlite3.Connection,
) -> None:
    """Forgetting a connection erases every event of it (migration 010), the owner-task events
    included, so every obligation that cites them goes too."""
    upgraded.execute("UPDATE connections SET state = 'forgotten' WHERE connection_id = ?", (CONN,))
    for shape in SHAPES:
        assert _reached(upgraded, shape.obligation_id) == (True, True, True), shape.name


CODE_SHAPES = [s for s in SHAPES if None not in s.provider_ids]


@pytest.mark.parametrize("shape", CODE_SHAPES, ids=[s.name for s in CODE_SHAPES])
def test_the_sql_rule_is_the_rule_of_is_owner_authored(shape: Shape) -> None:
    """The hand-written truth the triggers are checked against is also what the code says, so
    the SQL rule and `is_owner_authored` agree on every shape a reference can take."""
    refs = tuple(EvidenceRef.model_validate(_reference(p)) for p in shape.provider_ids)
    assert is_owner_authored(Obligation.model_construct(evidence=refs)) is shape.owner_authored


def test_forget_chat_keeps_the_owners_task_and_redacts_an_extracted_one(tmp_path: Path) -> None:
    """`/forget chat` erases every owner chat message through the real erasure path. The task the
    owner made in that chat keeps its title, due label, reminder and pending action; an obligation
    extracted from the same chat, which cites a message the erasure does not reach, is still
    redacted by the chat-wide clause."""
    world = build_world(tmp_path)
    try:
        store = world.store
        owner = ctx(WORLD_OWNER, TrustedChannel.OWNER_CHAT)
        now = world.clock.now()
        log = ConversationLog(store, world.clock)
        for n, text in enumerate(
            (
                "Synthetic chat line one",
                "remind me to call the dentist Friday at ten",
                "Synthetic chat line three",
            ),
            start=1,
        ):
            log.record_owner_message(
                owner,
                connection_id=CONTROL_CONN,
                chat_id=CONTROL_CHAT,
                provider_message_id=f"m{n}",
                text=text,
                sent_at=now,
            )
        task = world.obligations.create_owner_authored(
            owner,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            message_id="m2",
            title="Call the dentist",
            due=TimeWindow(
                end=now + timedelta(days=2), zone="Europe/Brussels", label=LABEL, uncertain=False
            ),
            at=now,
            now=now,
        ).obligation
        assert is_owner_authored(task)
        with store.writer.transaction() as conn:
            body = "Synthetic forwarded line in the control chat"
            conn.execute(
                "INSERT INTO source_bodies VALUES (?, ?, ?)",
                (WORLD_OWNER, content_hash(body), body),
            )
            conn.execute(
                "INSERT INTO source_events (event_id, owner_id, connection_id,"
                " connection_generation, provider_id, revision, revision_authority, event_kind,"
                " provider_principal, resource_id, anchor_json, observed_at, content_hash,"
                " retention) VALUES ('evt_control_7', ?, ?, 1, 'control_msg_7', '1',"
                " 'provider_ordered', 'message', 'principal_1', ?, '{}', ?, ?, 'retained')",
                (WORLD_OWNER, CONTROL_CONN, CONTROL_CHAT, STAMP, content_hash(body)),
            )
            extracted = json.dumps(
                [
                    _reference("tg:5551")
                    | {"source_event_id": "evt_control_7", "provider_id": "control_msg_7"}
                ]
            )
            conn.execute(
                "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
                " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
                " next_action, closure, receipt_id, created_at, updated_at)"
                " VALUES ('obl_extracted', ?, ?, ?, ?, 'other', ?, 'active', 0, ?, ?, 1, ?,"
                " 'owner_verified', NULL, ?, ?)",
                (
                    WORLD_OWNER,
                    "sha256:" + "f" * 64,
                    CONTROL_CONN,
                    CONTROL_CHAT,
                    TITLE,
                    json.dumps({"label": LABEL, "uncertain": True}),
                    extracted,
                    NEXT,
                    STAMP,
                    STAMP,
                ),
            )
            _pending_action(conn, WORLD_OWNER, "act_owner_task", task.obligation_id, 1)
            _pending_action(conn, WORLD_OWNER, "act_extracted", "obl_extracted", 2)

        def task_rows() -> tuple[Row, Row, list[Row]]:
            with store.db.reader() as conn:
                obligation = conn.execute(
                    "SELECT title, json_extract(due_json, '$.label'), state, revision, next_action"
                    " FROM obligations WHERE obligation_id = ?",
                    (task.obligation_id,),
                ).fetchone()
                action = conn.execute(
                    "SELECT state, redacted, payload_json, preview FROM actions"
                    " WHERE action_id = 'act_owner_task'"
                ).fetchone()
                reminders = conn.execute(
                    "SELECT state, obligation_revision FROM jobs WHERE obligation_id = ?"
                    " ORDER BY run_at",
                    (task.obligation_id,),
                ).fetchall()
                return tuple(obligation), tuple(action), [tuple(r) for r in reminders]

        before = task_rows()
        assert before[0] == ("Call the dentist", LABEL, "active", 1, None)
        assert before[1][:2] == ("awaiting_approval", 0)
        assert before[2] and all(r == ("pending", 1) for r in before[2])

        assert log.forget_all(owner) == 3

        with store.db.reader() as conn:
            chat_left = conn.execute(
                "SELECT COUNT(*) FROM source_events WHERE owner_id = ? AND retention = 'retained'"
                " AND provider_id GLOB 'owner_command:chat:*'",
                (WORLD_OWNER,),
            ).fetchone()[0]
            redactions = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT obligation_id FROM obligation_redactions WHERE owner_id = ?",
                    (WORLD_OWNER,),
                )
            }
            extracted_row = conn.execute(
                "SELECT title, json_extract(due_json, '$.label'), next_action FROM obligations"
                " WHERE obligation_id = 'obl_extracted'"
            ).fetchone()
            extracted_action = conn.execute(
                "SELECT state, redacted, payload_json FROM actions"
                " WHERE action_id = 'act_extracted'"
            ).fetchone()
        assert chat_left == 0  # every chat message is erased
        assert task_rows() == before  # the task, its action and its reminder are untouched
        assert task.obligation_id not in redactions
        assert tuple(extracted_row) == ("Source erased", None, None)
        assert "obl_extracted" in redactions
        assert tuple(extracted_action) == ("cancelled", 1, None)
    finally:
        world.store.close()


def test_erasing_a_chat_message_keeps_the_staged_research_of_an_owner_task(
    tmp_path: Path,
) -> None:
    """`_staged_research_of` copied the chat-wide selection of the old triggers (DR1a): erasing a
    chat message also erased the flight research staged for the owner's task while the task, its
    title and its reminder stayed. It now skips an owner-authored task like migration 037 does and
    still takes the research of an extracted obligation of the same chat."""
    from pa.db.retention import erase_event_body
    from pa.db.staged_research import research_event_ids

    world = build_world(tmp_path)
    try:
        store = world.store
        owner = ctx(WORLD_OWNER, TrustedChannel.OWNER_CHAT)
        now = world.clock.now()
        log = ConversationLog(store, world.clock)
        log.record_owner_message(
            owner,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="m1",
            text="remind me to call the dentist Friday at ten",
            sent_at=now,
        )
        task = world.obligations.create_owner_authored(
            owner,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            message_id="m1",
            title="Call the dentist",
            due=TimeWindow(
                end=now + timedelta(days=2), zone="Europe/Brussels", label=LABEL, uncertain=False
            ),
            at=now,
            now=now,
        ).obligation
        with store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
                " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
                " next_action, closure, receipt_id, created_at, updated_at)"
                " VALUES ('obl_extracted', ?, ?, ?, ?, 'other', ?, 'active', 0, ?, ?, 1, NULL,"
                " 'owner_verified', NULL, ?, ?)",
                (
                    WORLD_OWNER,
                    "sha256:" + "f" * 64,
                    CONTROL_CONN,
                    CONTROL_CHAT,
                    TITLE,
                    json.dumps({"label": LABEL, "uncertain": True}),
                    json.dumps([_reference("tg:5551") | {"source_event_id": "evt_not_a_chat_one"}]),
                    STAMP,
                    STAMP,
                ),
            )
            staged = {
                name: research_event_ids(WORLD_OWNER, oid, 1)[1:]
                for name, oid in (("task", task.obligation_id), ("extracted", "obl_extracted"))
            }
            for pair in staged.values():
                for event_id in pair:
                    conn.execute(
                        "INSERT INTO source_events (event_id, owner_id, connection_id,"
                        " connection_generation, provider_id, revision, revision_authority,"
                        " event_kind, provider_principal, resource_id, anchor_json, observed_at,"
                        " content_hash, retention) VALUES (?, ?, ?, 1, ?, '1', 'provider_ordered',"
                        " 'message', 'principal_1', ?, '{}', ?, ?, 'retained')",
                        (
                            event_id,
                            WORLD_OWNER,
                            CONTROL_CONN,
                            f"pa_research:read:{event_id}",
                            CONTROL_CHAT,
                            STAMP,
                            content_hash(event_id),
                        ),
                    )
            message = conn.execute(
                "SELECT event_id FROM source_events WHERE owner_id = ?"
                " AND provider_id GLOB 'owner_command:chat:*'",
                (WORLD_OWNER,),
            ).fetchone()[0]

        erase_event_body(store, owner, message)

        with store.db.reader() as conn:
            retention = {
                r[0]: r[1]
                for r in conn.execute(
                    "SELECT event_id, retention FROM source_events WHERE event_id LIKE"
                    " 'evt_research_%'"
                )
            }
        assert {retention[e] for e in staged["task"]} == {"retained"}
        assert {retention[e] for e in staged["extracted"]} == {"erased"}
    finally:
        world.store.close()
