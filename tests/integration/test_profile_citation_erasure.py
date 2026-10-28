"""A reply built from the owner's profile dies with the source of what it says (D4.14c review B1).

The profile is one fact per section, replaced by each new statement, and the older version stays
(superseded, not erased). A reply that cited "the section" stayed alive while an older version
existed, so erasing the message that stated the value did not scrub the stored reply or the queued
copy. A profile line is now cited by the identity of the fact that states it (`fact:<id>`, the head
of its section) and by the events it rests on, which the scrub triggers of migration 025 already
cover for erasure and retraction. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.agents.ask import AskOutcome, AskService
from pa.agents.ask_memory import AskRetrieval
from pa.db.retention import erase_event_body
from pa.memory.conversation import Turn
from pa.memory.owner_profile import OwnerProfile
from tests.integration.ask_support import Script, answer
from tests.integration.memory_support import CONTROL_CONN, MemWorld, build_mem_world

pytestmark = pytest.mark.anyio

ANSWER_TEXT = "Your dentist is Dr Costa."
STAMP = "2026-10-27T08:00:00.000000Z"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path)
    yield world
    world.store.close()


class Stated:
    """Two statements in one section, the reply built from the profile, and a queued copy."""

    def __init__(self, w: MemWorld) -> None:
        self.w = w
        profile = OwnerProfile(
            w.store,
            w.chat.clock,
            w.chat.log,
            control_connection_id=CONTROL_CONN,
            owner_entity=w.chat.owner_entity,
        )
        self.first = w.chat.say("my mother is called Ana")
        profile.record(w.ctx, self.first.event_id, [("people", "mother", "Ana")])  # type: ignore[arg-type]
        self.second = w.chat.say("my dentist is Dr Costa")
        profile.record(w.ctx, self.second.event_id, [("people", "dentist", "Dr Costa")])  # type: ignore[arg-type]
        w.memory.sync(w.ctx)

    async def reply(self) -> Turn:
        w = self.w
        question = w.chat.say("who looks after my teeth?")
        script = Script([lambda prompt: answer(ANSWER_TEXT, "E1")])
        svc = AskService(
            w.store,
            w.chat.clock,
            script.model,
            retrieval=AskRetrieval(w.store, w.chat.clock, memory=w.memory),
        )
        reply = await svc.ask(
            w.ctx, question.text, sent_at=w.chat.clock.now() + timedelta(minutes=1)
        )
        assert reply.outcome is AskOutcome.ANSWERED
        self.cited = tuple(dict.fromkeys(reply.stored_refs))
        assert w.chat.log.record_reply(w.ctx, question, ANSWER_TEXT, cited=self.cited)
        with w.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
                " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
                " payload_hash, payload_json, preview, evidence_json, state, attempts, redacted,"
                " created_at, expires_at, updated_at) VALUES (?, 'act_queued', 'notify_owner', 1,"
                " 1, 1, 'sha256:queued', 1, 'sha256:aa', ?, 'preview text', '[]',"
                " 'known_not_sent', 1, 0, ?, '2026-10-29T08:00:00.000000Z', ?)",
                (
                    w.ctx.owner_id,
                    json.dumps({"arguments": {"template": "owner_answer", "text": ANSWER_TEXT}}),
                    STAMP,
                    STAMP,
                ),
            )
        return question

    def assert_scrubbed(self) -> None:
        w = self.w
        assert not w.chat.log.live_cited(w.ctx, self.cited)
        with w.store.db.reader() as conn:
            texts = [
                r[0]
                for r in conn.execute(
                    "SELECT text FROM conversation_turns WHERE owner_id=? AND role='assistant'",
                    (w.ctx.owner_id,),
                )
            ]
            action = conn.execute(
                "SELECT state, redacted, payload_json IS NULL, preview IS NULL FROM actions"
                " WHERE action_id='act_queued'"
            ).fetchone()
        assert all("Costa" not in text for text in texts)
        assert tuple(action) == ("cancelled", 1, 1, 1)


async def test_the_reply_cites_the_head_fact_and_the_events_it_rests_on(w: MemWorld) -> None:
    stated = Stated(w)
    await stated.reply()

    kinds = sorted(ref.partition(":")[0] for ref in stated.cited)
    assert kinds == ["event", "fact"]  # the head fact, and the message that states the line
    assert not any(ref.startswith("profile:") for ref in stated.cited)
    assert w.chat.log.live_cited(w.ctx, stated.cited)


async def test_erasing_the_message_that_stated_the_value_kills_the_citation_and_the_copies(
    w: MemWorld,
) -> None:
    stated = Stated(w)
    await stated.reply()

    erase_event_body(w.store, w.ctx, stated.second.event_id)  # type: ignore[arg-type]

    stated.assert_scrubbed()


async def test_an_older_version_of_the_section_does_not_keep_the_reply_alive(w: MemWorld) -> None:
    """The reproduction: message 2 is erased and message 1's version of the section still exists."""
    stated = Stated(w)
    await stated.reply()
    with w.store.db.reader() as conn:
        versions = conn.execute(
            "SELECT count(*), sum(erased) FROM fact_changes"
            " WHERE predicate='preference.profile.people'"
        ).fetchone()
    assert versions[0] == 2  # the older version is there, superseded

    erase_event_body(w.store, w.ctx, stated.second.event_id)  # type: ignore[arg-type]

    with w.store.db.reader() as conn:
        alive = conn.execute(
            "SELECT count(*) FROM fact_changes WHERE predicate='preference.profile.people'"
            " AND erased=0 AND payload_json IS NOT NULL"
        ).fetchone()[0]
    assert alive == 1  # the old version is still stored...
    stated.assert_scrubbed()  # ...and still does not keep the reply


async def test_a_retraction_of_a_supporting_source_scrubs_the_reply(w: MemWorld) -> None:
    stated = Stated(w)
    await stated.reply()

    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (w.ctx.owner_id, stated.second.event_id, stated.first.event_id, STAMP),
        )

    stated.assert_scrubbed()


async def test_forgetting_the_connection_leaves_no_reply_and_no_queued_copy(w: MemWorld) -> None:
    stated = Stated(w)
    await stated.reply()

    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state='forgotten' WHERE owner_id=? AND connection_id=?",
            (w.ctx.owner_id, CONTROL_CONN),
        )

    assert not w.chat.log.live_cited(w.ctx, stated.cited)
    with w.store.db.reader() as conn:
        replies = conn.execute(
            "SELECT text FROM conversation_turns WHERE role='assistant'"
        ).fetchall()
        action = conn.execute(
            "SELECT redacted, payload_json IS NULL FROM actions WHERE action_id='act_queued'"
        ).fetchone()
    assert all("Costa" not in r[0] for r in replies)
    assert tuple(action) == (1, 1)


def test_a_superseded_fact_is_no_longer_alive_as_a_citation(w: MemWorld) -> None:
    old_note = w.message("Dentist Silva is at Rua Synthetic 12", key="old")
    new_note = w.message("Dentist Silva moved to Avenida Synthetic 7", key="new")
    subject = w.entity("Dentist Silva")
    old = w.fact(subject, "location", "Rua Synthetic 12", old_note)
    assert w.chat.log.live_cited(w.ctx, (f"fact:{old}",))

    new = w.fact(
        subject, "location", "Avenida Synthetic 7", new_note, supersedes=(old,), revision=1
    )

    assert not w.chat.log.live_cited(w.ctx, (f"fact:{old}",))
    assert w.chat.log.live_cited(w.ctx, (f"fact:{new}",))
