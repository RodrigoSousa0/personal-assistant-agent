"""D4.11b: the conversation log in the context database (migration 025).

Owner messages are evidence-backed turns; John's replies are stored next to them but are never
retrieved on their own and never count as support. Synthetic text only; marker words are planted so
an absence assertion is evidence and not a coincidence.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.ids import EventId
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import connect, migrate
from pa.db.retention import _release_text as release_text  # pyright: ignore[reportPrivateUsage]
from pa.db.store import Store, open_store
from pa.db.writer import Writer
from pa.memory.conversation import (
    MAX_RECENT,
    MAX_RELATED,
    MAX_TURN_CHARS,
    ConversationLog,
)
from tests.integration.conversation_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    T0,
    ChatWorld,
    build_chat_world,
)
from tests.integration.schema_support import downgrade_newest


@pytest.fixture
def w(tmp_path: Path) -> Iterator[ChatWorld]:
    world = build_chat_world(tmp_path)
    yield world
    world.store.close()


def count(w: ChatWorld, table: str, where: str = "1=1") -> int:
    # Table and filter are literals in this file; nothing here is user input.
    with w.store.db.reader() as conn:
        return conn.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]  # noqa: S608


# --- idempotence and the source event --------------------------------------------------------


def test_redelivery_of_the_same_message_creates_nothing_new(w: ChatWorld) -> None:
    first = w.say("remind me about the zebra report", message_id="tg_same")
    again = w.say("remind me about the zebra report", message_id="tg_same")

    assert again.seq == first.seq and again.event_id == first.event_id
    assert w.log.count(w.ctx) == 1
    assert count(w, "source_events", "provider_id LIKE 'owner_command:chat:%'") == 1
    assert count(w, "jobs", "kind = 'triage_source_event'") == 1


def test_the_message_is_also_a_retained_source_event_that_is_never_triaged(w: ChatWorld) -> None:
    turn = w.say("my dentist is Dr Silva")

    assert turn.event_id is not None
    assert w.store.events.get_body(w.ctx, turn.event_id) == "my dentist is Dr Silva"
    # The cancelled job keeps the message out of the triage queue.
    assert count(w, "jobs", "state = 'cancelled'") == 1
    assert count(w, "jobs", "state IN ('queued', 'running')") == 0


def test_the_same_message_id_with_other_text_is_refused(w: ChatWorld) -> None:
    w.say("first wording", message_id="tg_dup")
    with pytest.raises(PaError) as caught:
        w.say("second wording", message_id="tg_dup")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert w.log.count(w.ctx) == 1


def test_a_redelivery_after_the_message_was_erased_does_not_bring_it_back(w: ChatWorld) -> None:
    w.say("secret plan about the quokka", message_id="tg_gone")
    assert w.log.forget_all(w.ctx) == 1

    with pytest.raises(PaError) as caught:
        w.say("secret plan about the quokka", message_id="tg_gone")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert w.log.count(w.ctx) == 0
    assert w.log.related(w.ctx, "quokka", 3) == ()


@pytest.mark.parametrize(
    "text",
    ["", "   \n ", "x" * (MAX_TURN_CHARS + 1), "nul\x00inside"],
    ids=["empty", "blank", "too_long", "nul"],
)
def test_invalid_messages_are_refused_and_store_nothing(w: ChatWorld, text: str) -> None:
    with pytest.raises(PaError) as caught:
        w.say(text)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert w.log.count(w.ctx) == 0
    assert count(w, "source_events") == 0


def test_a_message_of_exactly_the_cap_is_stored(w: ChatWorld) -> None:
    turn = w.say("y" * MAX_TURN_CHARS)
    assert len(turn.text) == MAX_TURN_CHARS


def test_an_unknown_control_connection_is_a_typed_error(w: ChatWorld) -> None:
    with pytest.raises(PaError) as caught:
        w.log.record_owner_message(
            w.ctx,
            connection_id="conn_nobody",
            chat_id=CONTROL_CHAT,
            provider_message_id="tg_x",
            text="hello there",
        )
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


# --- replies ---------------------------------------------------------------------------------


def test_a_turn_has_at_most_one_reply_and_it_is_an_assistant_turn(w: ChatWorld) -> None:
    turn = w.say("what is due on Friday")
    reply = w.log.record_reply(w.ctx, turn, "The report is due Friday.", cited=("event:evt_x",))
    assert reply is not None and reply.role == "assistant" and reply.reply_to_seq == turn.seq
    assert reply.cited == ("event:evt_x",) and reply.event_id is None
    assert reply.session_id == turn.session_id

    assert w.log.record_reply(w.ctx, turn, "a second reply") is None
    assert count(w, "conversation_turns", "role = 'assistant'") == 1


def test_a_reply_longer_than_the_cap_is_clipped_and_citations_are_bounded(w: ChatWorld) -> None:
    turn = w.say("tell me everything")
    reply = w.log.record_reply(w.ctx, turn, "z" * (MAX_TURN_CHARS + 500))
    assert reply is not None and len(reply.text) == MAX_TURN_CHARS

    other = w.say("and one more")
    with pytest.raises(PaError) as caught:
        w.log.record_reply(w.ctx, other, "ok", cited=tuple(f"event:e{n}" for n in range(500)))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        w.log.record_reply(w.ctx, other, "   ")


# --- sessions --------------------------------------------------------------------------------


def test_the_first_message_opens_a_session_and_later_ones_share_it(w: ChatWorld) -> None:
    assert w.log.current_session(w.ctx) is None
    first = w.say("one")
    second = w.say("two")
    assert first.session_id == second.session_id == w.log.current_session(w.ctx)


def test_new_starts_a_session_and_past_turns_stay_retrievable(w: ChatWorld) -> None:
    old = w.say("the quokka appointment is on Monday")
    w.log.record_reply(w.ctx, old, "Noted.")
    before = w.log.current_session(w.ctx)

    fresh = w.log.start_session(w.ctx)
    assert fresh != before and w.log.current_session(w.ctx) == fresh

    newer = w.say("what about the quokka")
    assert newer.session_id == fresh
    # The new session's recent window starts empty of old turns ...
    assert [e.owner.seq for e in w.log.recent(w.ctx, fresh, 5, before_seq=newer.seq)] == []
    # ... while the old turn is still found by its words, from any session.
    found = w.log.related(w.ctx, "when is the quokka appointment", 3, before_seq=newer.seq)
    assert [e.owner.seq for e in found] == [old.seq]
    assert found[0].reply is not None and found[0].reply.text == "Noted."


def test_a_new_session_survives_a_restart_before_the_next_message(tmp_path: Path) -> None:
    w = build_chat_world(tmp_path)
    w.say("before the reset")
    fresh = w.log.start_session(w.ctx)
    w.store.close()

    reopened = open_store(tmp_path / "pa.db")
    try:
        log = ConversationLog(reopened, w.clock)
        assert log.current_session(w.ctx) == fresh
        turn = log.record_owner_message(
            w.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="tg_after",
            text="after the restart",
        )
        assert turn.session_id == fresh
    finally:
        reopened.close()


def test_an_explicit_session_id_must_be_plain(w: ChatWorld) -> None:
    with pytest.raises(PaError):
        w.log.record_owner_message(
            w.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id="tg_s",
            text="hello",
            session_id="bad session; DROP",
        )


# --- reading ---------------------------------------------------------------------------------


def test_recent_returns_the_newest_exchanges_of_one_session_oldest_first(w: ChatWorld) -> None:
    first = w.say("first question")
    w.log.record_reply(w.ctx, first, "first answer")
    second = w.say("second question")
    third = w.say("third question")
    session = w.log.current_session(w.ctx)
    assert session is not None

    recent = w.log.recent(w.ctx, session, 2)
    assert [e.owner.text for e in recent] == ["second question", "third question"]
    assert all(e.reply is None for e in recent)

    window = w.log.recent(w.ctx, session, 5, before_seq=third.seq)
    assert [e.owner.seq for e in window] == [first.seq, second.seq]
    assert window[0].reply is not None and window[0].reply.text == "first answer"
    assert w.log.recent(w.ctx, session, 0) == ()


def test_related_finds_owner_messages_best_match_first(w: ChatWorld) -> None:
    w.say("the quokka vet visit is on Tuesday")
    best = w.say("quokka quokka vet appointment moved to Thursday afternoon")
    w.say("buy milk and bread")

    found = w.log.related(w.ctx, "when is the quokka vet appointment?", 3)
    assert found[0].owner.seq == best.seq
    assert {e.owner.text for e in found} >= {
        "quokka quokka vet appointment moved to Thursday afternoon"
    }
    assert all("milk" not in e.owner.text for e in found)


def test_a_reply_is_never_retrieved_on_its_own(w: ChatWorld) -> None:
    turn = w.say("what is due on Friday")
    w.log.record_reply(w.ctx, turn, "The platypus report is due Friday.")

    assert w.log.related(w.ctx, "platypus", 5) == ()
    # It is only ever shown next to the owner message it answered.
    found = w.log.related(w.ctx, "due Friday", 5)
    assert len(found) == 1 and found[0].owner.role == "owner"
    assert found[0].reply is not None and found[0].reply.role == "assistant"
    assert all(e.owner.role == "owner" for e in found)


def test_fts_syntax_in_the_owners_text_is_inert(w: ChatWorld) -> None:
    wombat = w.say("my wombat password policy is private")
    w.say("buy bread")
    # If any of this were passed to FTS5 as syntax, `text:*`, `*` or a bare NOT would match the
    # bread message too, or raise; as quoted literal words only the wombat message matches.
    nasty = [
        'wombat" OR text:* OR "',
        "NEAR(wombat, 5) NOT",
        "wombat* AND (",
        "-wombat ^ *",
        '"unterminated wombat',
        "{text}: wombat",
        "wombat OR *",
    ]
    for query in nasty:
        found = w.log.related(w.ctx, query, 5)  # must not raise
        assert [e.owner.seq for e in found] == [wombat.seq], query
    # A query made only of operators, short words and stop words matches nothing at all.
    assert w.log.related(w.ctx, 'OR AND NOT "" * ^ ()', 5) == ()
    assert w.log.related(w.ctx, "what when who", 5) == ()


def test_related_and_recent_are_bounded(w: ChatWorld) -> None:
    for n in range(30):
        w.say(f"gizmo note number {n}", advance=timedelta(seconds=1))
    session = w.log.current_session(w.ctx)
    assert session is not None

    assert len(w.log.recent(w.ctx, session, 1000)) == MAX_RECENT
    assert len(w.log.related(w.ctx, "gizmo note", 1000)) == MAX_RELATED


def test_500_stored_turns_keep_the_reads_bounded_and_fast(w: ChatWorld) -> None:
    for n in range(500):
        turn = w.log.record_owner_message(
            w.ctx,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=f"bulk_{n}",
            text=f"gizmo entry {n} about topic{n % 7} and the plan",
        )
        if n % 2:
            w.log.record_reply(w.ctx, turn, f"reply {n}")
    session = w.log.current_session(w.ctx)
    assert session is not None
    assert w.log.count(w.ctx) == 500 + 250

    started = time.perf_counter()
    recent = w.log.recent(w.ctx, session, 3)
    related = w.log.related(w.ctx, "what is the gizmo plan for topic3", 3)
    unanswered = w.log.unanswered(w.ctx, T0)
    elapsed = time.perf_counter() - started

    assert len(recent) == 3 and len(related) == 3
    assert len(unanswered) <= 50
    assert elapsed < 1.0  # three indexed reads over 750 rows; a scan-and-load would be far slower


# --- crash recovery --------------------------------------------------------------------------


def test_a_question_stored_but_not_answered_is_found_and_an_answered_one_is_not(
    w: ChatWorld,
) -> None:
    answered = w.say("question one")
    w.log.record_reply(w.ctx, answered, "answer one")
    pending = w.say("question two")

    found = w.log.unanswered(w.ctx, T0)
    assert [t.seq for t in found] == [pending.seq]

    w.log.record_reply(w.ctx, pending, "answer two")
    assert w.log.unanswered(w.ctx, T0) == ()


def test_a_question_older_than_the_cutoff_is_not_answered_late(w: ChatWorld) -> None:
    stale = w.say("an old unanswered question", advance=timedelta(hours=2))
    fresh = w.say("a recent unanswered question")
    cutoff = w.clock.now() - timedelta(minutes=10)

    found = w.log.unanswered(w.ctx, cutoff)
    assert [t.seq for t in found] == [fresh.seq]
    assert stale.seq not in {t.seq for t in found}


# --- liveness of what a reply cited ----------------------------------------------------------


def test_live_cited_follows_the_source_event(w: ChatWorld) -> None:
    source = w.say("my flight is on the 3rd")
    ref = f"event:{source.event_id}"
    assert w.log.live_cited(w.ctx, ()) is True
    assert w.log.live_cited(w.ctx, (ref,)) is True
    assert w.log.live_cited(w.ctx, (ref, "obligation:obl_missing")) is False
    assert w.log.live_cited(w.ctx, ("fact:fact_missing",)) is False
    assert w.log.live_cited(w.ctx, ("mystery:thing",)) is False  # unknown kind: fail closed
    assert w.log.live_cited(w.ctx, ("note:note_missing",)) is False
    assert w.log.live_cited(w.other_ctx, (ref,)) is False  # another owner's event

    from pa.db.retention import erase_event_body

    assert source.event_id is not None
    erase_event_body(w.store, w.ctx, EventId(source.event_id))
    assert w.log.live_cited(w.ctx, (ref,)) is False


# --- erasure ---------------------------------------------------------------------------------


def test_erasing_a_source_event_removes_its_turn_its_reply_and_its_index_entry(
    w: ChatWorld,
) -> None:
    from pa.db.retention import erase_event_body

    gone = w.say("the narwhal meeting is secret")
    w.log.record_reply(w.ctx, gone, "Noted the narwhal meeting.")
    kept = w.say("the okapi meeting is public")
    assert gone.event_id is not None

    erase_event_body(w.store, w.ctx, gone.event_id)

    assert w.log.related(w.ctx, "narwhal", 5) == ()
    assert [e.owner.seq for e in w.log.related(w.ctx, "okapi", 5)] == [kept.seq]
    assert count(w, "conversation_turns", "role = 'assistant'") == 0
    assert count(w, "conversation_turns") == 1
    # The FTS index holds nothing for the erased words either.
    with w.store.db.reader() as conn:
        hits = conn.execute(
            "SELECT count(*) FROM conversation_turns_fts"
            " WHERE conversation_turns_fts MATCH 'narwhal'"
        ).fetchone()[0]
    assert hits == 0


def _foreign_event(w: ChatWorld, key: str, body: str) -> EventId:
    """A message from another connector (a stand-in for a WhatsApp or Gmail message)."""
    from pa.core.canonical import content_hash
    from pa.core.models import (
        AnchorProvenance,
        EventKind,
        RevisionAuthority,
        SourceEvent,
        TemporalAnchor,
        TemporalPrecision,
    )

    event_id = EventId(f"evt_foreign_{key}")
    w.store.events.record_source_event(
        w.ctx,
        SourceEvent(
            event_id=event_id,
            owner_id=OWNER,
            connection_id=CONTROL_CONN,
            connection_generation=1,
            provider_id=f"msg_foreign_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_control",
            resource_id="chat_other",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=T0,
                zone="Europe/Brussels",
            ),
            observed_at=T0,
            content_hash=content_hash(body),
        ),
        body,
    )
    return event_id


def test_erasing_a_source_a_reply_cited_removes_the_reply_text_from_every_read(
    w: ChatWorld,
) -> None:
    from pa.db.retention import erase_event_body

    source = _foreign_event(w, "x", "the dentist moved to the narwhal clinic")
    question = w.say("where is the dentist now?")
    w.log.record_reply(
        w.ctx,
        question,
        "The dentist moved to the narwhal clinic.",
        cited=(f"event:{source}",),
        plan={"outcome": "answered"},
    )
    session = w.log.current_session(w.ctx)
    assert session is not None
    assert w.log.recent(w.ctx, session, 5)[0].reply is not None

    erase_event_body(w.store, w.ctx, source)

    exchange = w.log.recent(w.ctx, session, 5)[0]
    assert exchange.reply is not None and "narwhal" not in exchange.reply.text
    assert exchange.reply.cited == () and exchange.reply.plan == {"outcome": "erased"}
    related = w.log.related(w.ctx, "where dentist", 5)
    assert all(e.reply is None or "narwhal" not in e.reply.text for e in related)
    with w.store.db.reader() as conn:
        leaked = conn.execute(
            "SELECT count(*) FROM conversation_turns WHERE text LIKE '%narwhal%'"
        ).fetchone()[0]
    assert leaked == 0
    # It was answered once; erasing the source does not make the question wait for an answer.
    assert w.log.unanswered(w.ctx, T0) == ()


def test_forget_all_erases_every_turn_reply_body_and_search_entry(w: ChatWorld) -> None:
    turns = [w.say(f"axolotl memo {n}") for n in range(3)]
    for turn in turns:
        w.log.record_reply(w.ctx, turn, "reply about the axolotl")
    session = w.log.current_session(w.ctx)
    assert session is not None

    assert w.log.forget_all(w.ctx) == 3

    assert w.log.count(w.ctx) == 0
    assert w.log.recent(w.ctx, session, 5) == ()
    assert w.log.related(w.ctx, "axolotl memo", 5) == ()
    assert w.log.unanswered(w.ctx, T0) == ()
    for turn in turns:
        assert turn.event_id is not None
        assert w.store.events.get_body(w.ctx, turn.event_id) is None
    with w.store.db.reader() as conn:
        leaked = conn.execute(
            "SELECT count(*) FROM source_bodies WHERE body LIKE '%axolotl%'"
        ).fetchone()[0]
    assert leaked == 0
    assert w.log.forget_all(w.ctx) == 0  # repeating is harmless


# --- owner scoping ---------------------------------------------------------------------------


def test_another_owners_turns_are_never_visible_or_touched(w: ChatWorld) -> None:
    mine = w.say("the ibis dinner is on Friday")
    theirs = w.say("the ibis lunch is on Monday", ctx=w.other_ctx)
    w.log.record_reply(w.other_ctx, theirs, "Their private reply.")

    session = w.log.current_session(w.ctx)
    assert session is not None
    assert [e.owner.seq for e in w.log.related(w.ctx, "ibis", 5)] == [mine.seq]
    assert [e.owner.seq for e in w.log.recent(w.ctx, session, 5)] == [mine.seq]
    assert [t.seq for t in w.log.unanswered(w.ctx, T0)] == [mine.seq]
    assert w.log.count(w.ctx) == 1 and w.log.count(w.other_ctx) == 2  # message + reply
    # Their session is not mine, and asking for it as me returns nothing.
    their_session = w.log.current_session(w.other_ctx)
    assert their_session != session and their_session is not None
    assert w.log.recent(w.ctx, their_session, 5) == ()
    # A reply to their turn recorded as me is refused (no row is inserted).
    assert w.log.record_reply(w.ctx, theirs, "I should not be able to write here") is None

    assert w.log.forget_all(w.ctx) == 1
    assert w.log.count(w.other_ctx) == 2  # their message and their reply survive
    assert [e.owner.seq for e in w.log.related(w.other_ctx, "ibis", 5)] == [theirs.seq]


def test_the_same_transport_message_id_for_two_owners_is_two_messages(w: ChatWorld) -> None:
    a = w.say("shared id text", message_id="tg_shared")
    b = w.say("shared id text", message_id="tg_shared", ctx=w.other_ctx)
    assert a.event_id != b.event_id and a.seq != b.seq
    assert OWNER != OTHER


# --- privacy ---------------------------------------------------------------------------------


def test_nothing_of_a_message_or_reply_is_logged(
    w: ChatWorld, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "umlaut-marker-7731"
    with caplog.at_level(logging.DEBUG):
        turn = w.say(f"please remember {marker}")
        w.log.record_reply(w.ctx, turn, f"I will remember {marker}")
        session = w.log.current_session(w.ctx)
        assert session is not None
        w.log.recent(w.ctx, session, 3)
        w.log.related(w.ctx, marker, 3)
        w.log.unanswered(w.ctx, T0)
        w.log.forget_all(w.ctx)
    assert marker not in caplog.text


def test_a_turn_is_dated_by_the_transports_sent_time_clamped_to_now(w: ChatWorld) -> None:
    earlier = w.clock.now() - timedelta(minutes=7)
    turn = w.log.record_owner_message(
        w.ctx, connection_id=CONTROL_CONN, chat_id=CONTROL_CHAT, provider_message_id="tg_sent_1",
        text="when is the report due?", sent_at=earlier,
    )  # fmt: skip
    later = w.log.record_owner_message(
        w.ctx, connection_id=CONTROL_CONN, chat_id=CONTROL_CHAT, provider_message_id="tg_sent_2",
        text="and the other report?", sent_at=w.clock.now() + timedelta(hours=3),
    )  # fmt: skip
    plain = w.log.record_owner_message(
        w.ctx, connection_id=CONTROL_CONN, chat_id=CONTROL_CHAT, provider_message_id="tg_sent_3",
        text="and a third one?",
    )  # fmt: skip
    assert turn.created_at == earlier
    assert later.created_at == w.clock.now() == plain.created_at


# --- MEM-1: the term builder the chat pack's earlier lane reads ------------------------------


def test_recall_terms_are_the_logs_own_distinct_ordered_words() -> None:
    from pa.memory.conversation import MAX_SEARCH_TERMS, recall_terms

    assert recall_terms("The gizmo PLAN, the plan for topic3!") == ("gizmo", "plan", "topic3")
    assert recall_terms("what when who") == () and recall_terms("e o é") == ()
    assert len(recall_terms(" ".join(f"word{n}" for n in range(20)))) == 20  # the caller caps
    assert MAX_SEARCH_TERMS == 6


def test_related_searches_by_the_same_terms_recall_terms_gives(w: ChatWorld) -> None:
    """The earlier lane tells "no searchable words" from "nothing matched" with `recall_terms`, so
    the two must agree: a text with terms is searched, one without is not."""
    from pa.memory.conversation import recall_terms

    w.say("remind me about the quokka appointment")
    for text in ("when is the quokka appointment", "what when who"):
        assert bool(recall_terms(text)) == bool(w.log.related(w.ctx, text, 3))


# --- audit 4: a dropped text, and forgetting in one batch --------------------------------------


def _cited_reply(w: ChatWorld, source: EventId) -> int:
    question = w.say("where is the dentist now?")
    reply = w.log.record_reply(
        w.ctx,
        question,
        "The dentist moved to the narwhal clinic.",
        cited=(f"event:{source}",),
        plan={"outcome": "answered"},
    )
    assert reply is not None
    assert w.log.live_cited(w.ctx, (f"event:{source}",)) is True
    return reply.seq


def _reply_text(store: Store, seq: int) -> str:
    with store.db.reader() as conn:
        row = conn.execute("SELECT text FROM conversation_turns WHERE seq = ?", (seq,)).fetchone()
    return row[0]


def test_a_reply_citing_a_message_whose_text_was_dropped_is_blanked_and_not_replayed(
    w: ChatWorld,
) -> None:
    source = _foreign_event(w, "d", "the dentist moved to the narwhal clinic")
    seq = _cited_reply(w, source)
    with w.store.writer.transaction() as conn:
        release_text(conn, w.ctx, str(source))  # what the 7-day drop does to the event row
    assert _reply_text(w.store, seq) == "[erased]"
    assert w.log.live_cited(w.ctx, (f"event:{source}",)) is False
    session = w.log.current_session(w.ctx)
    assert session is not None
    shown = w.log.recent(w.ctx, session, 5)[0].reply
    assert shown is not None and "narwhal" not in shown.text


def test_live_cited_treats_a_dropped_event_as_not_live(w: ChatWorld) -> None:
    source = _foreign_event(w, "l", "words")
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER erase_cited_replies_on_text_drop")  # isolate the read side
        conn.execute("UPDATE source_events SET body_ref = 'dropped' WHERE event_id = ?", (source,))
    assert w.log.live_cited(w.ctx, (f"event:{source}",)) is False


def test_replies_of_texts_dropped_before_045_are_blanked_by_the_migration(tmp_path: Path) -> None:
    world = build_chat_world(tmp_path)
    source = _foreign_event(world, "b", "the dentist moved to the narwhal clinic")
    seq = _cited_reply(world, source)
    world.store.close()
    db = tmp_path / "pa.db"
    with closing(sqlite3.connect(db, isolation_level=None)) as raw:
        downgrade_newest(raw)  # back to 044: no 045 trigger, the data stays
        raw.execute("UPDATE source_events SET body_ref = 'dropped' WHERE event_id = ?", (source,))
    with closing(connect(db)) as upgraded:
        migrate(upgraded)  # applies 045 to the stale rows
        row = upgraded.execute(
            "SELECT text FROM conversation_turns WHERE seq = ?", (seq,)
        ).fetchone()
    assert row[0] == "[erased]"


def test_forget_all_takes_one_checkpoint_and_one_manifest_append(
    w: ChatWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(4):
        w.say(f"axolotl memo {n}")
    checkpoints: list[int] = []
    real = Writer.checkpoint

    def counting(self: Writer) -> bool:
        checkpoints.append(1)
        return real(self)

    monkeypatch.setattr(Writer, "checkpoint", counting)
    appends: list[int] = []

    class Recorder:
        def record_events_erased(self, owner_id: str, lines: object, now: object) -> int:
            appends.append(1)
            return 0

    monkeypatch.setattr(w.store, "deletion_manifest", Recorder())
    assert w.log.forget_all(w.ctx) == 4
    assert (len(checkpoints), len(appends)) == (1, 1)
    assert w.log.count(w.ctx) == 0
