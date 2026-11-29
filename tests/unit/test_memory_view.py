"""D11.12 pure parts: the router's `/memory` grammar, the short note ID, the Markdown escape, the
chunking of a listing, and how the voice treats a memory listing (OD-6). Offline."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.integration.memory_view_support import echoing, scripted

import pa.agents.voice as voice
from pa.agents.agent_template import load_template
from pa.agents.voice import VoiceWriter, differences, facts, usable
from pa.channel.owner_router import (
    InMemorySeenMessages,
    MemoryAction,
    MemoryRequest,
    OwnerChannelConfig,
    OwnerRouter,
)
from pa.connectors.base import InboundMessage
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.results import ErrorCategory, PaError
from pa.memory.note_refs import entry_texts, resolve_note_ref, short_id
from pa.ops.memory_view import CHUNK_CHARS, escape_markdown, say_listing, split_listing

pytestmark = pytest.mark.anyio

IDS = [
    "note_" + "3fa2c1d0" + "a" * 24,
    "note_" + "3fa2ffff" + "b" * 24,
    "note_" + "9e8d7c6b" + "c" * 24,
]
LISTING = (
    "Notes [3% — 40/2,200 chars]\n"
    "#3fa2c1d0 · pinned · Lives near the coast\n"
    "#9e8d7c6b · from your message in Telegram, 2026-10-27, evictable · Likes tea\n"
    "To forget one, send /memory forget <id> (or tell me in chat)."
)

_ids = itertools.count(1)


def routed(text: str) -> Any:
    config = OwnerChannelConfig(
        owner_id=OwnerId("owner_fixture"),
        owner_handle="+00 000 000 002",
        control_chat_id="chat_owner_control",
        control_connection_id=ConnectionId("conn_fixture_chat"),
    )
    message = InboundMessage(
        connection_id=config.control_connection_id,
        provider_message_id=f"pm_{next(_ids)}",
        chat_id=config.control_chat_id,
        sender_handle=config.owner_handle,
        sent_at=datetime(2026, 10, 24, 17, 10, tzinfo=UTC),
        text=text,
    )
    return OwnerRouter(
        config, InMemorySeenMessages(), VirtualClock(datetime(2026, 10, 24, 17, 10, tzinfo=UTC))
    ).route(message)


@pytest.mark.parametrize(
    ("line", "action", "argument"),
    [
        ("/memory", MemoryAction.SHOW, ""),
        ("/memory forget 3fa2c1d0", MemoryAction.FORGET, "3fa2c1d0"),
        ("/memory pin #3fa2c1d0", MemoryAction.PIN, "#3fa2c1d0"),
        ("/memory unpin note_abc", MemoryAction.UNPIN, "note_abc"),
    ],
)
def test_the_exact_memory_commands_are_routed(
    line: str, action: MemoryAction, argument: str
) -> None:
    result = routed(line)
    assert isinstance(result, MemoryRequest)
    assert (result.action, result.argument) == (action, argument)


@pytest.mark.parametrize(
    "line",
    [
        "/memory forget",
        "/memory forget a b",
        "/memory export",
        "/memory history",
        "/memory  forget abcd1234",
        "/memory forget abcd1234 now",
        "/Memory",
        "/memory\nforget abcd1234",
    ],
)
def test_anything_else_is_not_a_memory_command(line: str) -> None:
    with pytest.raises(PaError) as caught:
        routed(line)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_a_memory_command_inside_text_is_a_question_not_a_command() -> None:
    assert not isinstance(routed("please /memory forget abcd1234"), MemoryRequest)


def test_short_id_is_the_first_eight_characters_of_the_suffix() -> None:
    assert short_id(IDS[0]) == "3fa2c1d0" and len(short_id("note_" + "f" * 32)) == 8


def test_a_ref_resolves_by_full_id_short_id_or_unique_prefix() -> None:
    assert resolve_note_ref(IDS, IDS[2]) == IDS[2]
    assert resolve_note_ref(IDS, "9e8d7c6b") == IDS[2]
    assert resolve_note_ref(IDS, "#9E8D") == IDS[2]
    assert resolve_note_ref(IDS, "note_9e8d7c6b") == IDS[2]
    with pytest.raises(PaError) as ambiguous:
        resolve_note_ref(IDS, "3fa2")  # starts two notes
    assert ambiguous.value.category is ErrorCategory.AMBIGUOUS
    for ref in ("3fa", "deadbeef", "", "../x", "note_", "9e8d7c6bzz"):
        with pytest.raises(PaError) as unknown:
            resolve_note_ref(IDS, ref)
        assert unknown.value.category is ErrorCategory.INVALID_INPUT


def test_escape_markdown_makes_each_dangerous_character_inert() -> None:
    hostile = "# h [l](http://a.example) ![i](b) `c` <x> > q | t ~~s~~ *e* _u_ \\ &amp; line\nbreak"
    out = escape_markdown(hostile)
    assert "\n" not in out and "://" not in out.replace(":\\/\\/", "")
    for char in "#[]()`<>|~*_&!":
        assert all(out[i - 1] == "\\" for i, c in enumerate(out) if c == char and i)


def test_split_listing_cuts_between_lines_and_loses_nothing() -> None:
    lines = [f"#{i:08x} · pinned · " + "x" * 200 for i in range(30)]
    pieces = split_listing("\n".join(lines))
    assert len(pieces) > 1 and all(len(p) <= CHUNK_CHARS for p in pieces)
    assert "\n".join(pieces).split("\n") == lines
    assert split_listing("one line") == ["one line"]


# --- OD-6: how the structural check treats a listing ----------------------------------------------


def test_every_entry_id_and_usage_figure_is_an_exact_piece() -> None:
    found = facts(LISTING)
    assert found["handle"] == {"#3fa2c1d0", "#9e8d7c6b"}
    assert {"3", "40", "2,200"} <= found["number"] and found["date"] == {"2026-10-27"}
    assert "/memory" in found["command"]


def test_a_draft_that_drops_or_invents_an_entry_is_refused() -> None:
    dropped = LISTING.replace(
        "#9e8d7c6b · from your message in Telegram, 2026-10-27, evictable · Likes tea\n", ""
    )
    assert usable(LISTING, "Here is what I keep.\n" + dropped) is None
    missing, _ = differences(LISTING, "Here is what I keep.\n" + dropped)
    assert "#9e8d7c6b" in missing
    invented = "Here is what I keep.\n" + LISTING.replace(
        "To forget", "#deadbeef Owns a boat\nTo forget"
    )
    assert usable(LISTING, invented) is None
    _, added = differences(LISTING, invented)
    assert "#deadbeef" in added
    good = "Here is what I keep about you.\n" + LISTING
    assert usable(LISTING, good) == good


def test_the_voice_template_names_the_memory_kind_and_its_pin_matches() -> None:
    template = load_template(voice.VOICE_TEMPLATE_FILE)
    assert "Kind memory" in template.body and "Kind: memory" in template.body
    assert template.prompt_version == voice.VOICE.prompt_version


@pytest.fixture
def allow_scripted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)


async def test_a_faithful_memory_draft_is_used_through_the_writer(allow_scripted: None) -> None:
    model, asked = echoing()
    result = await VoiceWriter(model).write(LISTING, "memory")
    assert result.reason == "written" and result.text is not None
    assert "#3fa2c1d0" in result.text and "#9e8d7c6b" in result.text and "Kind: memory" in asked[0]


async def test_a_dropped_entry_falls_back_to_the_intro_and_the_code_listing(
    allow_scripted: None,
) -> None:
    half = "Part of it.\n" + LISTING.split("\n")[1]
    model, asked = scripted(half, half, half, "Here is what I keep about you.")
    result = await VoiceWriter(model).write(LISTING, "memory")
    assert result.reason == "introduced" and len(asked) == voice.MAX_DRAFTS + 1
    assert result.text is not None and result.text.endswith(LISTING)  # the whole code listing
    assert result.text.startswith("Here is what I keep about you.\n")


async def test_say_listing_keeps_every_chunk_and_counts_the_fallbacks() -> None:
    entries = [f"#{i:08x} · pinned · " + "y" * 250 for i in range(14)]
    listing = "\n".join(entries)
    seen: list[str] = []

    async def speak(chunk: str, kind: str) -> str | None:
        seen.append(kind)
        return None if len(seen) == 1 else "Said: " + chunk

    text, fallbacks = await say_listing(listing, speak)
    assert fallbacks == 1 and set(seen) == {"memory"}
    for entry in entries:  # said or not, no entry is lost and none twice
        assert text.count(entry) == 1
    assert text.startswith(split_listing(listing)[0])  # the first chunk is code's, as it was


REWORDED = LISTING.replace("Lives near the coast", "Resides by the seaside")


def test_entry_texts_are_read_from_the_listing_by_structure() -> None:
    assert entry_texts(LISTING) == ("Lives near the coast", "Likes tea")
    assert entry_texts("#3fa2c1d0 \u00b7 pinned \u00b7 a \u00b7 b") == ("a \u00b7 b",)


def test_a_draft_that_keeps_every_id_and_figure_but_rewords_a_text_is_refused() -> None:
    draft = "Here is what I keep about you.\n" + REWORDED
    assert usable(LISTING, draft) == draft  # by pieces alone it would pass
    assert usable(LISTING, draft, entry_texts(LISTING)) is None
    spaced = "Here is what I keep about you.\n" + LISTING.replace(" \u00b7 ", "  \u00b7  ")
    assert usable(LISTING, spaced, entry_texts(LISTING)) is not None  # spacing is not wording


async def test_a_reworded_entry_falls_back_to_the_exact_listing(allow_scripted: None) -> None:
    draft = "Here is what I keep about you.\n" + REWORDED
    model, asked = scripted(draft, draft, draft, "Here is what I keep about you.")
    result = await VoiceWriter(model).write(LISTING, "memory")
    assert result.reason == "introduced" and result.text is not None
    assert result.text.endswith(LISTING) and "Resides by the seaside" not in result.text
    assert len(asked) == voice.MAX_DRAFTS + 1


def test_a_typed_ref_may_be_short_but_the_chat_needs_the_length_the_view_shows() -> None:
    assert resolve_note_ref(IDS, "9e8d") == IDS[2]
    assert resolve_note_ref(IDS, "9e8d7c6b", min_chars=8) == IDS[2]
    with pytest.raises(PaError) as caught:
        resolve_note_ref(IDS, "9e8d", min_chars=8)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- H5a part C: the two-step forget -------------------------------------------------------


def test_the_confirm_is_its_own_exact_line() -> None:
    result = routed("/memory forget 3fa2c1d0 confirm")
    assert isinstance(result, MemoryRequest)
    assert (result.action, result.argument) == (MemoryAction.FORGET_CONFIRM, "3fa2c1d0")
    # A note whose short ID is the word "confirm" still gets the preview, not a confirm.
    bare = routed("/memory forget confirm")
    assert isinstance(bare, MemoryRequest) and bare.action is MemoryAction.FORGET


@pytest.mark.parametrize(
    "line",
    [
        "/memory forget abcd1234 confirm now",
        "/memory forget abcd1234  confirm",
        "/memory forget abcd1234 Confirm",
        "/memory forget abcd1234 confirm ",
        "/memory forget a b confirm",
        "/memory pin abcd1234 confirm",
        "please /memory forget abcd1234 confirm",
    ],
)
def test_a_confirm_with_anything_around_it_is_not_a_confirm(line: str) -> None:
    try:
        result = routed(line)
    except PaError as caught:
        assert caught.category is ErrorCategory.INVALID_INPUT
        return
    assert not (isinstance(result, MemoryRequest) and result.action is MemoryAction.FORGET_CONFIRM)
