"""Migration 038 (AD-37): `obligation_steps`, its one-per-kind index and its erasure trigger.

It applies on top of 037 and adds exactly those three objects, it keeps every existing row, the
table refuses each row the decision rules out (text from anyone but the owner, a repeated kind,
a 21st step, a date after the due, another owner's obligation), and erasing a source redacts the
owner's custom step text for exactly the obligations whose title is redacted (migration 037's
selection: the erased event's chat except an owner-created task, plus anything citing the event).
Every fixture is synthetic."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.canonical import stable_key
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, load_migrations, schema_version
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService
from tests.integration.test_migration_029 import _apply, _at  # pyright: ignore[reportPrivateUsage]

OWNER = OwnerId("owner_steps")
OTHER = OwnerId("owner_other")
CONN = ConnectionId("conn_control")
OTHER_CONN = ConnectionId("conn_other")
# 25 Oct 2026 01:30 UTC is 02:30 CET, the second pass through the hour the clocks repeat.
NOW = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
STAMP = "2026-10-25T01:30:00.000000Z"
NEW_OBJECTS = {
    ("table", "obligation_steps"),
    ("index", "obligation_steps_one_per_kind"),
    ("trigger", "erase_obligation_step_labels"),
}


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    # The owner's terminal: an owner-made task stores its title as an owner-command event.
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@pytest.fixture
def at_037(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _at(tmp_path / "at37.db", 37)
    yield conn
    conn.close()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW)
    for owner, conn_id in ((OWNER, CONN), (OTHER, OTHER_CONN)):
        opened.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
    yield opened
    opened.close()


def _task(store: Store, chat: str, message: str, owner: OwnerId = OWNER) -> tuple[str, EventId]:
    """An owner-made task in `chat`: (obligation ID, the event its title is stored in)."""
    made = ObligationService(store).create_owner_authored(
        ctx(owner),
        connection_id=CONN if owner == OWNER else OTHER_CONN,
        chat_id=chat,
        message_id=message,
        title=f"Task from {message}",
        due=TimeWindow(label="soon", uncertain=True),
        at=NOW,
        now=NOW,
    )
    obligation = made.obligation
    return obligation.obligation_id, obligation.evidence[0].source_event_id


def _step(
    conn: sqlite3.Connection,
    step_id: str,
    obligation_id: str,
    ordinal: int,
    kind: str,
    *,
    label: str | None = None,
    origin: str = "template",
    offset: int | None = None,
    owner: str = OWNER,
) -> None:
    conn.execute(
        "INSERT INTO obligation_steps (step_id, owner_id, obligation_id, ordinal, kind, label,"
        " due_offset_days, state, origin, obligation_revision, revision, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 'todo', ?, 1, 1, ?, ?)",
        (step_id, owner, obligation_id, ordinal, kind, label, offset, origin, STAMP, STAMP),
    )


def _objects(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {(row[0], row[1]): row[2] for row in rows}


def test_migration_038_applies_on_top_of_037_and_adds_only_the_step_objects(
    at_037: sqlite3.Connection,
) -> None:
    assert [m.version for m in load_migrations()][37] == 38
    assert schema_version(at_037) == 37
    at_037.execute("INSERT INTO owners VALUES ('o1', ?)", (STAMP,))
    before = _objects(at_037)

    _apply(at_037, next(m for m in load_migrations() if m.version == 38))

    assert schema_version(at_037) == 38 <= SUPPORTED_SCHEMA_VERSION
    after = _objects(at_037)
    assert set(after) - set(before) == NEW_OBJECTS
    assert {key: after[key] for key in before} == before  # nothing else changed
    assert at_037.execute("SELECT COUNT(*) FROM owners").fetchone()[0] == 1
    assert at_037.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert at_037.execute("PRAGMA foreign_key_check").fetchall() == []
    assert at_037.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_the_step_trigger_selects_exactly_what_037s_title_trigger_selects() -> None:
    """The obligation selection is copied, so a later change of 037's rule must change both."""

    def selection(sql: str, start: str, end: str) -> str:
        body = sql[sql.index(start) : sql.index(end, sql.index(start))]
        body = "\n".join(line.split("--")[0] for line in body.splitlines())
        # 038 nests the selection in `obligation_id IN (...)`, so it closes one bracket more.
        return " ".join(body.split()).rstrip(") ")

    by_version = {m.version: m.sql for m in load_migrations()}
    title = selection(
        by_version[37], "WHERE owner_id = NEW.owner_id AND (\n        (connection_id", "    );"
    )
    step = selection(by_version[38], "WHERE owner_id = NEW.owner_id AND (\n            (", "    );")
    assert step == title


def test_the_table_accepts_the_three_origins_and_their_rows_read_back(store: Store) -> None:
    task, _ = _task(store, "chat_a", "m1")
    with store.writer.transaction() as conn:
        _step(conn, "stp_1", task, 1, "check_calendar", offset=-21)
        _step(conn, "stp_2", task, 2, "book", origin="planner", offset=0)
        _step(conn, "stp_3", task, 3, "custom", label="Ask about the deposit", origin="owner")
        _step(conn, "stp_4", task, 4, "custom", label="Second custom step", origin="owner")
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT ordinal, kind, label, due_offset_days, origin FROM obligation_steps"
            " ORDER BY ordinal"
        ).fetchall()
    assert [tuple(r) for r in rows] == [
        (1, "check_calendar", None, -21, "template"),
        (2, "book", None, 0, "planner"),
        (3, "custom", "Ask about the deposit", None, "owner"),
        (4, "custom", "Second custom step", None, "owner"),
    ]


@pytest.mark.parametrize(
    ("ordinal", "kind", "label", "origin", "offset"),
    [
        (1, "book", "Text on a typed step", "template", None),
        (1, "custom", None, "owner", None),  # a custom step without the owner's words
        (1, "custom", "Model text", "planner", None),
        (1, "custom", "Template text", "template", None),
        (1, "custom", "x" * 121, "owner", None),
        (1, "custom", "", "owner", None),
        (0, "book", None, "template", None),
        (21, "book", None, "template", None),
        (1, "send_money", None, "planner", None),
        (1, "book", None, "model", None),
        (1, "book", None, "planner", 1),  # after the due
        (1, "book", None, "planner", -61),
    ],
)
def test_the_table_refuses_rows_the_decision_rules_out(
    store: Store, ordinal: int, kind: str, label: str | None, origin: str, offset: int | None
) -> None:
    task, _ = _task(store, "chat_a", "m1")
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _step(conn, "stp_bad", task, ordinal, kind, label=label, origin=origin, offset=offset)


def test_one_step_per_typed_kind_and_one_per_position(store: Store) -> None:
    task, _ = _task(store, "chat_a", "m1")
    with store.writer.transaction() as conn:
        _step(conn, "stp_1", task, 1, "research")
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _step(conn, "stp_2", task, 2, "research", origin="planner")
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _step(conn, "stp_3", task, 1, "book")
    # The kind is unique per obligation, not per owner.
    other_task, _ = _task(store, "chat_b", "m2")
    with store.writer.transaction() as conn:
        _step(conn, "stp_4", other_task, 1, "research")


def test_a_step_belongs_to_its_owners_obligation(store: Store) -> None:
    theirs, _ = _task(store, "chat_x", "m9", owner=OTHER)
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _step(conn, "stp_1", theirs, 1, "book")  # owner_steps naming owner_other's obligation
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        _step(conn, "stp_2", "obl_missing", 1, "book")


def test_steps_go_with_a_deleted_obligation(store: Store) -> None:
    # A bare obligation with no history row, so nothing else holds it (nothing deletes an
    # obligation today; the cascade is for the day something does).
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " closure, created_at, updated_at) VALUES ('obl_bare', ?, ?, ?, 'chat_a', 'other',"
            " 'Bare', 'active', 0, ?, '[]', 1, 'owner_verified', ?, ?)",
            (
                OWNER,
                stable_key("bare", OWNER),
                CONN,
                TimeWindow(label="x", uncertain=True).model_dump_json(),
                STAMP,
                STAMP,
            ),
        )
        _step(conn, "stp_1", "obl_bare", 1, "book")
        _step(conn, "stp_2", "obl_bare", 2, "custom", label="Mine", origin="owner")
    with store.writer.transaction() as conn:
        conn.execute("DELETE FROM obligations WHERE obligation_id = 'obl_bare'")
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM obligation_steps").fetchone()[0] == 0


def _extracted(conn: sqlite3.Connection, obligation_id: str, chat: str, evidence: str) -> None:
    """An obligation read from a chat message (not the owner's own task) in `chat`. The triggers
    read only its chat and its evidence JSON, so the cited message need not be stored."""
    conn.execute(
        "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
        " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
        " closure, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'travel', 'Model title',"
        " 'active', 0, ?, ?, 1, 'booking_confirmation', ?, ?)",
        (
            obligation_id,
            OWNER,
            stable_key("extracted", obligation_id),
            CONN,
            chat,
            TimeWindow(label="Natal", uncertain=True).model_dump_json(),
            evidence,
            STAMP,
            STAMP,
        ),
    )


def _message_ref(provider_id: str) -> str:
    return json.dumps(
        [
            {
                "source_event_id": f"evt_{provider_id.replace(':', '_')}",
                "revision": "1",
                "provider_id": provider_id,
                "span_start": 0,
                "span_end": 5,
                "observed_at": STAMP,
                "url": None,
            }
        ]
    )


def test_erasure_redacts_custom_text_exactly_where_the_title_is_redacted(store: Store) -> None:
    erased_task, erased_event = _task(store, "chat_a", "m1")  # the owner's task whose event goes
    own_same_chat, _ = _task(store, "chat_a", "m2")  # the owner's: 037 keeps it out
    theirs, _ = _task(store, "chat_a", "m5", owner=OTHER)
    with store.writer.transaction() as conn:
        task_evidence = conn.execute(
            "SELECT evidence_json FROM obligations WHERE obligation_id = ?", (erased_task,)
        ).fetchone()[0]
        _extracted(conn, "obl_same_chat", "chat_a", _message_ref("tg:1"))
        _extracted(conn, "obl_elsewhere", "chat_b", _message_ref("tg:2"))
        _extracted(conn, "obl_citing", "chat_c", task_evidence)  # cites the erased event
        mine = (erased_task, own_same_chat, "obl_same_chat", "obl_elsewhere", "obl_citing")
        for index, task in enumerate(mine):
            _step(conn, f"stp_t{index}", task, 1, "book")
            _step(conn, f"stp_c{index}", task, 2, "custom", label=f"Words {index}", origin="owner")
        _step(conn, "stp_theirs", theirs, 1, "custom", label="Their words", origin="owner",
              owner=OTHER)  # fmt: skip
    with store.db.reader() as conn:
        before = {
            row["step_id"]: (row["revision"], row["updated_at"])
            for row in conn.execute("SELECT * FROM obligation_steps")
        }

    erase_event_body(store, ctx(), erased_event)

    with store.db.reader() as conn:
        labels = {
            row["step_id"]: row["label"]
            for row in conn.execute("SELECT step_id, label FROM obligation_steps")
        }
        titles = {
            row["obligation_id"]: row["title"]
            for row in conn.execute("SELECT obligation_id, title FROM obligations")
        }
        after = {
            row["step_id"]: (row["revision"], row["updated_at"])
            for row in conn.execute("SELECT * FROM obligation_steps")
        }
        redactions = {
            row[0] for row in conn.execute("SELECT obligation_id FROM obligation_redactions")
        }
    reached = {erased_task, "obl_same_chat", "obl_citing"}
    for index, task in enumerate(mine):
        redacted = task in reached
        assert (titles[task] == "Source erased") is redacted, task
        assert (labels[f"stp_c{index}"] == "Source erased") is redacted, task
        assert labels[f"stp_t{index}"] is None  # a typed step has no text to redact
    assert redactions == reached
    assert labels["stp_theirs"] == "Their words"  # another owner's chat is never reached
    assert after == before  # like the title, the redaction moves no revision


def test_a_second_erasure_in_the_same_chat_changes_no_step(store: Store) -> None:
    _, first = _task(store, "chat_a", "m1")
    _, second = _task(store, "chat_a", "m2")
    with store.writer.transaction() as conn:
        _extracted(conn, "obl_same_chat", "chat_a", _message_ref("tg:1"))
        _step(conn, "stp_c", "obl_same_chat", 1, "custom", label="Owner words", origin="owner")
    erase_event_body(store, ctx(), first)
    with store.db.reader() as conn:
        once = [tuple(r) for r in conn.execute("SELECT * FROM obligation_steps")]
    assert once[0][5] == "Source erased"
    erase_event_body(store, ctx(), second)
    with store.db.reader() as conn:
        assert [tuple(r) for r in conn.execute("SELECT * FROM obligation_steps")] == once
