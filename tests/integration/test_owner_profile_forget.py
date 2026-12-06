"""`/forget chat` still reaches the profile rows an older database holds (D4.11b, kept in Audit 4).

The recorder is gone, so the rows are written by `profile_rows`. Synthetic text only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pa.core.ids import EventId
from pa.db.retention import erase_event_body
from pa.memory.owner_profile import OwnerProfile
from tests.integration.conversation_support import (
    CONTROL_CONN,
    ChatWorld,
    build_chat_world,
)
from tests.integration.profile_rows import write_profile_section


@pytest.fixture
def w(tmp_path: Path) -> Iterator[ChatWorld]:
    world = build_chat_world(tmp_path)
    yield world
    world.store.close()


def sql(w: ChatWorld, query: str) -> list[tuple[Any, ...]]:
    with w.store.db.reader() as conn:
        return [tuple(r) for r in conn.execute(query).fetchall()]


def test_forget_chat_removes_turns_facts_and_the_profile_rows(w: ChatWorld) -> None:
    profile = OwnerProfile(
        w.store, w.clock, w.log, control_connection_id=CONTROL_CONN, owner_entity=w.owner_entity
    )
    turn = w.say("my dentist is Dr Silva")
    event_id = EventId(str(turn.event_id))
    write_profile_section(
        w.store, w.clock, w.ctx, w.owner_entity, "people", [(event_id, "dentist", "Dr Silva")]
    )
    w.log.record_reply(w.ctx, turn, "Noted.")
    assert sql(w, "SELECT erased FROM fact_changes") == [(0,)]

    assert profile.forget_chat(w.ctx) == 1

    assert w.log.count(w.ctx) == 0
    assert w.store.events.get_body(w.ctx, event_id) is None
    assert sql(w, "SELECT erased, payload_json IS NULL FROM fact_changes") == [(1, 1)]
    for table in ("source_bodies", "conversation_turns", "fact_changes", "memory_pages"):
        dump = sql(w, f'SELECT * FROM "{table}"')  # noqa: S608 - fixed names
        assert "Silva" not in repr(dump), table
    assert profile.forget_chat(w.ctx) == 0  # repeating is harmless


def test_erasing_one_message_erases_its_section_rather_than_keeping_a_merged_value(
    w: ChatWorld,
) -> None:
    # A section's value merges lines from several messages and cites all of them: erasing any one
    # removes the section, so no remaining line sits in a value that quotes erased text.
    first = EventId(str(w.say("my dentist is Dr Silva").event_id))
    second = EventId(str(w.say("my mother is called Ana").event_id))
    write_profile_section(
        w.store,
        w.clock,
        w.ctx,
        w.owner_entity,
        "people",
        [(first, "dentist", "Dr Silva"), (second, "mother", "Ana")],
    )

    erase_event_body(w.store, w.ctx, first)

    assert "Silva" not in repr(sql(w, "SELECT * FROM fact_changes"))
    assert "Ana" not in repr(sql(w, "SELECT * FROM fact_changes"))
