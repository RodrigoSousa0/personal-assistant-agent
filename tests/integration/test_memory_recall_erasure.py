"""MEM-1 erasure and retention (acceptance items 20 and 27-30).

Every lane reads the live tables when the pack is built and keeps no copy, and a reply that showed
recalled text cites its source, so the triggers that exist already (migrations 025 and 030) erase
the reply with the text. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.agents.ask_sources import SourceStatusReader
from pa.agents.chat import ChatAgent
from pa.agents.chat_context import ChatContextReader
from pa.agents.chat_tools import ChatEnv
from pa.channel.commands import ConversationAction, ConversationCommands
from pa.core.canonical import content_hash
from pa.core.ids import EpisodeId, EventId, new_id
from pa.core.models import (
    AnchorProvenance,
    EpisodeBudget,
    EventKind,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.db.retention import drop_processed_bodies, erase_chat, erase_event_body
from pa.memory.digest import DigestKind
from pa.memory.notes import OwnerNotes
from pa.memory.owner_profile import OwnerProfile
from pa.memory.retrieval import EvidenceRetriever
from pa.skills.registry import SkillRegistry
from tests.integration.chat_support import (
    Call,
    ChatRig,
    Script,
    ask,
    build_pack,
    inline,
    make_rig,
    section_text,
    seed_digest,
)
from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER, SOURCE_CONN
from tests.integration.memory_support import CONTROL_CONN as MEM_CONTROL
from tests.integration.memory_support import OWNER as MEM_OWNER
from tests.integration.memory_support import MemWorld, build_mem_world
from tests.integration.test_body_retention import (
    CHAT,
    Digester,
    chat_rule,
    has_body,
    processed,
    scenario,
)

pytestmark = pytest.mark.anyio

PLAN = "the gizmo plan for topic3 is due Friday"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def reply_text(rig: ChatRig, turn_seq: int) -> str:
    (row,) = rig.rows("SELECT text FROM conversation_turns WHERE reply_to_seq = ?", turn_seq)
    return str(row["text"])


def forget_chat(rig: ChatRig) -> str:
    """`/forget chat confirm` the way the Telegram command runs it."""
    profile = OwnerProfile(
        rig.world.store,
        rig.clock,
        rig.log,
        control_connection_id=CONTROL_CONN,
        owner_entity=rig.env.owner_entity,
    )
    reply = ConversationCommands(rig.log, profile).handle(
        rig.ctx, ConversationAction.FORGET_CONFIRM
    )
    assert not reply.refused
    return reply.text


def chat_message(rig: ChatRig, key: str, body: str, resource: str) -> EventId:
    """A third-party chat message in the chat `resource` of the source connection."""
    event_id = EventId(f"evt_msg_{key}")
    observed = rig.clock.now()
    rig.world.store.events.record_source_event(
        rig.ctx,
        SourceEvent(
            event_id=event_id,
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            connection_generation=1,
            provider_id=f"msg_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_1",
            resource_id=resource,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=observed,
                zone="Europe/Brussels",
            ),
            observed_at=observed,
            content_hash=content_hash(body),
        ),
        body,
    )
    return event_id


def search_turn(q: str) -> Script:
    return Script([Call("search", {"q": q, "scope": "chats"}), "ok"])


# --- item 27: /forget chat --------------------------------------------------------------------


async def test_item_27_forget_chat_leaves_nothing_to_recall_and_erases_the_reply(
    rig: ChatRig,
) -> None:
    said = await ask(rig, Script(["Noted."]), PLAN)
    rig.log.start_session(rig.ctx)
    recalled = await ask(rig, Script(["It is due Friday."]), "what was the gizmo plan?")
    assert recalled.reply is not None and f"event:{said.turn.event_id}" in recalled.reply.cited

    assert forget_chat(rig)

    assert rig.rows("SELECT 1 FROM conversation_turns WHERE owner_id = ?", OWNER) == []
    assert (
        rig.rows(
            "SELECT rowid FROM conversation_turns_fts WHERE conversation_turns_fts MATCH 'gizmo'"
        )
        == []
    )
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="after_forget",
        text="what was the gizmo plan?",
    )
    pack, _ = build_pack(rig, turn.text, session_id=turn.session_id, before_seq=turn.seq)
    assert section_text(pack, "earlier").endswith("none matched this message.")


# --- item 28: one owner message ---------------------------------------------------------------


async def test_item_28_erasing_one_owner_message_erases_only_the_reply_that_cited_it(
    rig: ChatRig,
) -> None:
    said = await ask(rig, Script(["Noted."]), PLAN)
    other = await ask(rig, Script(["Noted."]), "the walrus festival moves to Sunday")
    rig.log.start_session(rig.ctx)
    recalled = await ask(rig, Script(["It is due Friday."]), "what was the gizmo plan?")
    elsewhere = await ask(rig, Script(["Sunday."]), "when is the walrus festival?")
    assert recalled.reply is not None and elsewhere.reply is not None
    assert f"event:{other.turn.event_id}" in elsewhere.reply.cited
    assert said.turn.event_id is not None

    erase_event_body(rig.world.store, rig.ctx, said.turn.event_id)

    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="again",
        text="what was the gizmo plan?",
    )
    pack, _ = build_pack(rig, turn.text, before_seq=turn.seq)
    assert PLAN not in pack.text
    assert reply_text(rig, recalled.turn.seq) == "[erased]"
    assert reply_text(rig, elsewhere.turn.seq) == "Sunday."  # an erasure no wider than its source
    assert reply_text(rig, other.turn.seq) == "Noted."


# --- item 29: digest eviction -----------------------------------------------------------------


async def test_item_29_evicting_a_digest_line_erases_the_reply_that_showed_it(
    rig: ChatRig,
) -> None:
    source = rig.message("ev", "Ana: plans")
    first = seed_digest(rig, "alpha dinner plan one", [source], window_id="w1")
    second = seed_digest(rig, "bravo dinner plan two", [source], window_id="w2")
    showed_first = await ask(rig, search_turn("alpha dinner"), "what do my chats say? alpha")
    showed_second = await ask(rig, search_turn("bravo dinner"), "what do my chats say? bravo")
    assert showed_first.reply is not None and showed_second.reply is not None
    assert f"note:{first}" in showed_first.reply.cited
    assert f"note:{second}" in showed_second.reply.cited and f"note:{first}" not in (
        showed_second.reply.cited
    )

    assert rig.notes.evict_digest_lines(rig.ctx, [first], turn_id="turn_evict") == 1

    assert reply_text(rig, showed_first.turn.seq) == "[erased]"
    assert reply_text(rig, showed_second.turn.seq) == "ok"  # no wider than the evicted line
    turn = rig.log.record_owner_message(
        rig.ctx,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        provider_message_id="next_turn",
        text="alpha dinner",
    )
    pack, _ = build_pack(rig, turn.text, before_seq=turn.seq)
    assert "none matched" in section_text(pack, "chats")
    script = search_turn("alpha dinner")
    await rig.turn(script, "alpha dinner")
    assert "alpha dinner plan one" not in script.shown[1]


# --- item 30: forget this chat, shared lines, retraction --------------------------------------


async def test_item_30_forgetting_a_chat_removes_every_line_that_rests_on_it(
    rig: ChatRig,
) -> None:
    in_a = chat_message(rig, "a1", "Ana: dinner on Friday", "chat_a")
    in_a_too = chat_message(rig, "a2", "Ana: dinner at seven", "chat_a")
    in_b = chat_message(rig, "b1", "Bea: dinner on Friday", "chat_b")
    only_a = seed_digest(rig, "alpha dinner plan only in a", [in_a], window_id="w_a")
    shared = seed_digest(rig, "bravo dinner plan in a and b", [in_a_too, in_b], window_id="w_ab")
    only_b = seed_digest(rig, "charlie dinner plan only in b", [in_b], window_id="w_b")
    showed_a = await ask(rig, search_turn("alpha dinner"), "chats alpha")
    showed_shared = await ask(rig, search_turn("bravo dinner"), "chats bravo")
    showed_b = await ask(rig, search_turn("charlie dinner"), "chats charlie")
    for asked, note in ((showed_a, only_a), (showed_shared, shared), (showed_b, only_b)):
        assert asked.reply is not None and f"note:{note}" in asked.reply.cited

    assert erase_chat(rig.world.store, rig.ctx, SOURCE_CONN, "chat_a") == 2

    left = {row[0] for row in rig.rows("SELECT note_id FROM owner_notes WHERE kind = 'info'")}
    assert left == {only_b}  # the shared line goes with chat A: migration 030 deletes on any source
    assert reply_text(rig, showed_a.turn.seq) == "[erased]"
    assert reply_text(rig, showed_shared.turn.seq) == "[erased]"
    assert reply_text(rig, showed_b.turn.seq) == "ok"
    script = search_turn("dinner plan charlie")
    await rig.turn(script, "chats charlie")
    assert "charlie dinner plan only in b" in script.shown[1]
    assert "alpha dinner" not in script.shown[1] and "bravo dinner" not in script.shown[1]


async def test_item_30_a_retraction_removes_the_line_and_blanks_the_reply(rig: ChatRig) -> None:
    source = chat_message(rig, "r1", "Ana: dinner on Friday", "chat_r")
    note = seed_digest(rig, "delta dinner plan retracted", [source])
    shown = await ask(rig, search_turn("delta dinner"), "chats delta")
    assert shown.reply is not None and f"note:{note}" in shown.reply.cited
    by = rig.message("retract_by", "delete message")
    with rig.world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (OWNER, source, by, "2026-10-25T07:00:00.000000Z"),
        )
    assert rig.rows("SELECT 1 FROM owner_notes WHERE kind = 'info'") == []
    assert reply_text(rig, shown.turn.seq) == "[erased]"


# --- item 20: after the raw text is gone ------------------------------------------------------


@pytest.fixture
def mem(tmp_path: Path) -> Iterator[MemWorld]:
    world = build_mem_world(tmp_path, dense=False)
    yield world
    world.store.close()


def chat_over(world: MemWorld, script: Script) -> tuple[ChatAgent, ChatContextReader]:
    """The chat agent over a retention world, wired the way the rig wires it."""
    store, clock = world.store, world.chat.clock
    notes = OwnerNotes(store, clock)
    sources = SourceStatusReader(store)
    retriever = EvidenceRetriever(store)
    reader = ChatContextReader(
        store,
        clock,
        sources=sources,
        notes=notes,
        log=world.chat.log,
        retriever=retriever,
    )
    env = ChatEnv(
        store=store,
        clock=clock,
        owner_id=MEM_OWNER,
        control_connection_id=MEM_CONTROL,
        control_chat_id=CONTROL_CHAT,
        owner_entity=world.chat.owner_entity,
        notes=notes,
        skills=SkillRegistry(store, clock),
        sources=sources,
        context=reader,
        blocking=inline,
        retriever=retriever,
    )
    return ChatAgent(script.model, clock, env), reader


async def test_item_20_the_digest_answers_after_retention_dropped_the_raw_text(
    mem: MemWorld,
) -> None:
    first, second, _ = scenario(mem)
    await processed(mem, Digester(), mem.chat.clock.now() + timedelta(hours=1))
    week = timedelta(days=7)
    report = drop_processed_bodies(
        mem.store, mem.ctx, mem.chat.clock.now() + week + timedelta(hours=1), chat_rule()
    )
    assert report.bodies == 2 and not has_body(mem, first) and not has_body(mem, second)
    mem.chat.clock.advance(week + timedelta(hours=2))
    assert CHAT  # the chat the fixture digests

    messages = Script([Call("search", {"q": "Natal Lisboa", "scope": "messages"}), "ok"])
    agent, _ = chat_over(mem, messages)
    await run_turn(agent, mem, "what about Natal in Lisboa?")
    # Nothing is found, and the head says the index is incomplete: the dropped text is not a
    # message the search could have missed silently.
    assert "search messages: 0 results" in messages.shown[1]
    assert "Natal em Lisboa" not in messages.shown[1]

    chats = Script([Call("search", {"q": "Natal Lisboa", "scope": "chats"}), "ok"])
    agent, _ = chat_over(mem, chats)
    await run_turn(agent, mem, "what about Natal in Lisboa?")
    assert 'chat note | plan | "Natal em Lisboa"' in chats.shown[1]
    assert "What John kept from chats: 1 may match (plan 1);" in chats.shown[0]
    assert DigestKind.PLAN.value in chats.shown[0]


async def run_turn(agent: ChatAgent, world: MemWorld, text: str) -> Any:
    clock = world.chat.clock
    return await agent.run(
        world.chat.ctx,
        text,
        sent_at=clock.now(),
        message_id=f"pm_{new_id('m')}",
        turn_id=f"turn_{new_id('t')}",
        session_id=None,
        before_seq=None,
        message_event=None,
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
        language=None,
        minimal=False,
        budget=None,
    )
