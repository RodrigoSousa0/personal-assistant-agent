"""H5a part B2: every memory item names where it came from, from structure only (items 24 to 28).

Synthetic data. Labels are checked against real stored events in the D4.11b chat world: owner
turns from the three interfaces, WhatsApp messages from a contact and from the owner, a source
whose text was dropped, and sources that are erased, retracted, unknown or another owner's.
"""

from __future__ import annotations

import ast
import itertools
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pa.cli.voice as voice
from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.db.codec import to_text
from pa.db.repositories import EventRepository
from pa.db.retention import erase_event_body
from pa.memory import source_labels
from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID
from pa.memory.digest import DigestFields, DigestItem, DigestKind, digest_items, write_digest_items
from pa.memory.notes import NoteKind, NoteSource
from pa.memory.source_labels import GONE, label_sources, render_sources
from pa.ops.memory_view import MemoryView
from tests.integration.conversation_support import (
    CONTROL_CONN,
    OTHER,
    OWNER,
    T0,
    ChatWorld,
    build_chat_world,
    owner_ctx,
)
from tests.integration.memory_view_support import STATED, MemoryWorld

WA = ConnectionId("conn_wa_contacts")
_n = itertools.count(1)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    cw: ChatWorld = build_chat_world(tmp_path)
    cw.store.connections.register_connection(
        owner_ctx(),
        Connection(
            connection_id=WA,
            owner_id=OWNER,
            provider="whatsapp",
            provider_principal="principal_wa",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    yield MemoryWorld(cw)
    cw.store.close()


def at(day: int, hour: int, minute: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def owner_turn(w: MemoryWorld, sent: datetime, chat: str = "chat_owner_control") -> str:
    turn = w.cw.log.record_owner_message(
        w.ctx,
        connection_id=CONTROL_CONN,
        chat_id=chat,
        provider_message_id=f"pm_{next(_n)}",
        text=f"synthetic owner words {next(_n)}",
        sent_at=sent,
    )
    return f"event:{turn.event_id}"


def wa_event(w: MemoryWorld, sent: datetime, *, from_me: bool, chat: str = "thread_a") -> str:
    n = next(_n)
    event_id = EventId(f"event_wa_{n:04d}")
    body = f"synthetic contact words {n}"
    event = SourceEvent(
        event_id=event_id,
        owner_id=OWNER,
        connection_id=WA,
        connection_generation=1,
        provider_id=f"object_{n:04d}",
        revision="revision_one",
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal="principal_wa",
        resource_id=chat,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=sent,
            zone="Europe/Brussels",
        ),
        observed_at=sent,
        content_hash=content_hash(body),
        from_me=from_me,
    )
    w.cw.store.events.record_source_event(w.ctx, event, body)
    return f"event:{event_id}"


def model_note(w: MemoryWorld, text: str, refs: tuple[str, ...]) -> str:
    return w.notes.save(
        w.ctx,
        kind=NoteKind.NOTE,
        text=text,
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="turn_seed",
        derived_from=refs,
    ).note.note_id


def digest(w: MemoryWorld, kind: DigestKind, text: str, refs: tuple[str, ...]) -> None:
    events = tuple(EventId(r.removeprefix("event:")) for r in refs)
    write_digest_items(
        w.cw.store,
        w.cw.clock,
        w.ctx,
        [DigestItem(DigestFields(kind, text), events)],
        window_id=f"w{next(_n)}",
    )


def view(w: MemoryWorld) -> MemoryView:
    return MemoryView(w.cw.store, w.cw.clock)


def text_of(w: MemoryWorld, ref: str) -> str:
    return label_sources(w.cw.store, w.ctx, [ref])[ref].text()


# --- 24 ----------------------------------------------------------------------------------------


def test_owner_message_dates_follow_brussels_across_the_25_october_change(
    world: MemoryWorld,
) -> None:
    before = owner_turn(world, at(24, 22, 30))  # 00:30 CEST on the 25th
    summer = owner_turn(world, at(25, 0, 30))  # 02:30 CEST
    winter = owner_turn(world, at(25, 1, 30))  # 02:30 CET, after the clocks went back
    late = owner_turn(world, at(25, 23, 30))  # 00:30 CET on the 26th
    assert text_of(world, before) == "your message in Telegram, 2026-10-25"
    assert text_of(world, summer) == "your message in Telegram, 2026-10-25"
    assert text_of(world, winter) == "your message in Telegram, 2026-10-25"
    note = model_note(world, "Likes tea", (late,))
    listing = view(world).render(world.ctx)
    assert "from your message in Telegram, 2026-10-26, evictable" in listing
    assert note.startswith("note_")


def test_the_label_dates_the_source_not_the_note(world: MemoryWorld) -> None:
    ref = owner_turn(world, at(20, 9))
    model_note(world, "Likes tea", (ref,))  # created at T0, 27 October
    listing = view(world).render(world.ctx)
    assert "2026-10-20" in listing and "2026-10-27" not in listing.split("Likes tea")[0]


def test_terminal_and_app_turns_name_their_interface(world: MemoryWorld) -> None:
    assert text_of(world, owner_turn(world, at(26, 9), CLI_CHAT_ID)) == (
        "your message in the terminal, 2026-10-26"
    )
    assert text_of(world, owner_turn(world, at(26, 9), APP_CHAT_ID)) == (
        "your message in the app, 2026-10-26"
    )


def test_whatsapp_labels_tell_the_owner_from_a_contact(world: MemoryWorld) -> None:
    contact = wa_event(world, at(25, 10), from_me=False)
    mine = wa_event(world, at(25, 11), from_me=True)
    assert text_of(world, contact) == "a contact's WhatsApp message, 2026-10-25"
    assert text_of(world, mine) == "your WhatsApp message, 2026-10-25"
    model_note(world, "Likes tea", (contact,))
    assert "from a contact's WhatsApp message, 2026-10-25" in view(world).render(world.ctx)


def test_a_source_whose_text_was_dropped_says_so(world: MemoryWorld) -> None:
    ref = wa_event(world, at(25, 10), from_me=False)
    with world.cw.store.writer.transaction() as conn:
        conn.execute("DELETE FROM source_bodies WHERE owner_id = ?", (OWNER,))
    assert text_of(world, ref) == "a contact's WhatsApp message, 2026-10-25, text no longer kept"


def test_three_sources_show_two_and_one_more(world: MemoryWorld) -> None:
    refs = tuple(owner_turn(world, at(20 + i, 9)) for i in range(3))
    model_note(world, "Likes tea", refs)
    listing = view(world).render(world.ctx)
    assert "2026-10-22" in listing and "2026-10-21" in listing and "and 1 more" in listing
    assert "2026-10-20" not in listing


# --- 25 ----------------------------------------------------------------------------------------


def test_labels_never_read_a_body(world: MemoryWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = owner_turn(world, at(25, 10))
    wa = wa_event(world, at(25, 10), from_me=False)
    model_note(world, "Likes tea", (ref, wa))
    digest(world, DigestKind.PERSON, "Ana", (wa,))

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("a label read a body")

    for name in ("get_body", "body_of", "read_body"):
        if hasattr(EventRepository, name):
            monkeypatch.setattr(EventRepository, name, boom)
    out = view(world).render(world.ctx)
    assert "your message in Telegram" in out and "a contact's WhatsApp message" in out


def test_gone_sources_all_read_the_same(world: MemoryWorld) -> None:
    erased = wa_event(world, at(25, 10), from_me=False)
    erase_event_body(world.cw.store, world.ctx, EventId(erased.removeprefix("event:")))
    kept = wa_event(world, at(25, 11), from_me=False)
    retracted = wa_event(world, at(25, 12), from_me=False)
    with world.cw.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (OWNER, retracted.removeprefix("event:"), kept.removeprefix("event:"), to_text(T0)),
        )
    other = owner_ctx(OTHER)
    foreign = owner_turn_for_other(world)
    labels = label_sources(
        world.cw.store,
        world.ctx,
        [erased, retracted, "event:evt_unknown", foreign, "note:not_an_event"],
    )
    assert {ref: label.phrase for ref, label in labels.items()} == dict.fromkeys(labels, GONE)
    assert all(label.gone and label.text() == GONE for label in labels.values())
    assert label_sources(world.cw.store, other, [kept])[kept].phrase == GONE


def owner_turn_for_other(w: MemoryWorld) -> str:
    other_ctx = owner_ctx(OTHER)
    turn = w.cw.say("other owner words", ctx=other_ctx)
    return f"event:{turn.event_id}"


# --- 26 ----------------------------------------------------------------------------------------


def test_digest_summary_counts_chats_messages_and_newest_without_digest_text(
    world: MemoryWorld,
) -> None:
    a1 = wa_event(world, at(20, 9), from_me=False, chat="thread_a")
    a2 = wa_event(world, at(22, 9), from_me=False, chat="thread_a")
    b1 = wa_event(world, at(21, 9), from_me=False, chat="thread_b")
    digest(world, DigestKind.PERSON, "Ana", (a1,))
    digest(world, DigestKind.PREFERENCE, "Prefers aisle seats", (a2, b1))
    digest(world, DigestKind.PLAN, "Dinner on Friday", (b1,))
    world.stated("Lives near the coast")  # the listing is the empty text without any note
    assert len(digest_items(world.cw.store, world.ctx, limit=10)) == 3
    out = view(world).render(world.ctx)
    assert "person 1, from 1 chat, 1 message, newest 2026-10-20" in out
    assert "preference 1, from 2 chats, 2 messages, newest 2026-10-22" in out
    assert "plan 1, from 1 chat, 1 message, newest 2026-10-21" in out
    for hidden in ("Ana", "aisle", "Dinner", "Friday"):
        assert hidden not in out


def test_export_lines_carry_escaped_labels(world: MemoryWorld, tmp_path: Path) -> None:
    ref = owner_turn(world, at(25, 10), CLI_CHAT_ID)
    model_note(world, "Likes tea", (ref,))
    wa = wa_event(world, at(25, 11), from_me=True)
    digest(world, DigestKind.PLAN, "Dinner on Friday", (wa,))
    out = tmp_path.parent / f"{tmp_path.name}_export" / "memory.md"
    out.parent.mkdir()
    view(world).export(world.ctx, out)
    text = out.read_text(encoding="utf-8")
    assert "(from your message in the terminal, 2026-10-25, evictable)" in text
    assert "- plan: Dinner on Friday (from your WhatsApp message, 2026-10-25)" in text


def test_entries_carry_their_source_labels(world: MemoryWorld) -> None:
    ref = owner_turn(world, at(25, 10))
    model_note(world, "Likes tea", (ref,))
    entry = view(world).entries(world.ctx)[0]
    assert entry.sources and entry.sources[0].ref == ref


# --- 27 ----------------------------------------------------------------------------------------


def test_pinned_notes_with_and_without_a_source(world: MemoryWorld) -> None:
    plain = world.stated("Lives near the coast")
    ref = owner_turn(world, at(25, 10))
    sourced = world.notes.save(
        world.ctx,
        kind=NoteKind.NOTE,
        text="Likes tea",
        source=STATED,
        turn_id="turn_stated",
        derived_from=(ref,),
    ).note
    lines = {
        n.text: line
        for line in view(world).render(world.ctx).split("\n")
        for n in (plain, sourced)
        if n.text in line
    }
    assert "pinned · you stated it · Lives near the coast" in lines["Lives near the coast"]
    assert "pinned · from your message in Telegram, 2026-10-25 · Likes tea" in lines["Likes tea"]


# --- 28 ----------------------------------------------------------------------------------------


def test_no_memory_module_imports_cli() -> None:
    root = Path(source_labels.__file__).parent
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if any(n == "pa.cli" or n.startswith("pa.cli.") for n in names):
                offenders.append(path.name)
    assert offenders == []


def test_voice_re_exports_the_moved_names() -> None:
    assert voice.source_name is source_labels.source_name
    assert voice.SOURCE_NAMES is source_labels.SOURCE_NAMES
    assert voice.source_name("whatsapp") == "WhatsApp"
    assert voice.source_name("chat_fixture") == "Demo chat"
    assert voice.source_name("some_new_fixture") == "Some new demo"
    assert voice.source_name("") == "Source"


def test_the_local_event_prefix_equals_the_notes_one() -> None:
    from pa.memory.notes import EVENT_REF_PREFIX

    assert source_labels.EVENT_REF_PREFIX == EVENT_REF_PREFIX


def test_render_sources_is_empty_without_labels() -> None:
    assert render_sources(()) == ""
