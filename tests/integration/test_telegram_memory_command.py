"""D11.12: `/memory`, `/memory forget <id>`, `/memory pin <id>` and `/memory unpin <id>` from the
paired owner's Telegram chat, through the real poller, loop, outbox and Telegram adapter over a
fake Bot API. Plain text, no entities from note text, split under 4,096 characters, voice-checked
per piece, a pointer in minimal mode. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

import pa.agents.voice as voice
from pa.agents.voice import VoiceWriter
from pa.channel.inbound import MEMORY_POINTER, REFUSAL_TEXT
from pa.core.results import ErrorCategory
from pa.memory.note_refs import short_id
from pa.memory.notes import Note, NoteKind, NoteSource, OwnerNotes
from pa.ops.deletion_manifest import open_deletion_manifest
from tests.integration.d6_support import OWNER
from tests.integration.memory_view_support import echoing, scripted
from tests.integration.telegram_support import OTHER_USER_ID, memory_secrets, message, user
from tests.integration.test_telegram_loop import Rig, build_rig, owner_ctx

STATED = NoteSource.OWNER_STATED


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    built.client.close()
    built.w.store.close()


def notes_of(r: Rig) -> OwnerNotes:
    return OwnerNotes(r.w.store, r.w.clock)


def stated(r: Rig, text: str, kind: NoteKind = NoteKind.NOTE) -> Note:
    return notes_of(r).save(owner_ctx(), kind=kind, text=text, source=STATED, turn_id="t").note


def ask(r: Rig, update_id: int, text: str, **extra: object) -> list[str]:
    """Send one message from the paired owner; the texts the bot sent in answer."""
    before = len(r.fake.sent)
    r.say(update_id, text, **extra)
    r.poller.poll_once(0)
    return [str(sent["text"]) for sent in r.fake.sent[before:]]


def test_the_view_lists_every_entry_as_plain_text(rig: Rig) -> None:
    first, second = stated(rig, "Lives near the coast"), stated(rig, "Likes tea", NoteKind.PROFILE)
    (text,) = ask(rig, 1, "/memory")
    for note in (first, second):
        assert f"#{short_id(note.note_id)}" in text and note.text in text
    assert "/memory forget <id>" in text
    (sent,) = rig.fake.sent
    assert "entities" not in sent and "parse_mode" not in sent


def test_only_paired_owner(rig: Rig) -> None:
    note = stated(rig, "Lives near the coast")
    for index, line in enumerate(("/memory", f"/memory forget {short_id(note.note_id)}"), 1):
        stranger = message(
            index, line, date=rig.date, sender=user(OTHER_USER_ID), chat_id=OTHER_USER_ID
        )
        rig.fake.pending.append({"update_id": index, "message": stranger})
    rig.poller.poll_once(0)
    assert rig.fake.sent == []  # no reply, no work, to anyone else
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == ["Lives near the coast"]


def test_forwarded_or_quoted_refused(rig: Rig) -> None:
    note = stated(rig, "Lives near the coast")
    line = f"/memory forget {short_id(note.note_id)}"
    refused = REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    forwarded = ask(
        rig, 1, line, forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)}
    )
    quoted = ask(rig, 2, line, reply_to_message={"message_id": 1})
    rig.fake.pending.append(
        {
            "update_id": 3,
            "edited_message": message(3003, line, date=rig.date, edit_date=rig.date + 5),
        }
    )
    rig.poller.poll_once(0)
    assert forwarded == [refused] and quoted == [refused]
    assert [str(s["text"]) for s in rig.fake.sent][-1] == refused  # the edited one, too
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == ["Lives near the coast"]


def test_plain_text_no_entities_from_notes(rig: Rig) -> None:
    hostile = "see /status and #abc123 at https://x.example or @someone *bold* `code` [a](b)"
    stated(rig, hostile)
    (text,) = ask(rig, 1, "/memory")
    assert hostile in text
    (sent,) = rig.fake.sent
    assert "entities" not in sent and "parse_mode" not in sent


def test_long_view_split_under_4096(rig: Rig) -> None:
    made = [
        stated(rig, f"{i:02d} " + "p" * 267, NoteKind.NOTE if i < 8 else NoteKind.PROFILE)
        for i in range(12)
    ]
    texts = ask(rig, 1, "/memory")
    assert len(texts) >= 3 and all(len(t) < 4096 for t in texts)
    joined = "\n".join(texts)
    for note in made:  # every entry, once
        assert joined.count(f"#{short_id(note.note_id)}") == 1


def test_forget_via_telegram_records_manifest(rig: Rig, tmp_path: Path) -> None:
    secrets = memory_secrets()
    rig.w.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", secrets)
    gone, kept = stated(rig, "Likes tea"), stated(rig, "Lives near the coast")
    (reply,) = ask(rig, 1, f"/memory forget {short_id(gone.note_id)}")
    assert f"#{short_id(gone.note_id)}" in reply and "Likes tea" not in reply
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == [kept.text]
    manifest = open_deletion_manifest(tmp_path / "m.jsonl", secrets)
    assert manifest.is_note_forgotten(OWNER, gone.note_id)
    assert not manifest.is_note_forgotten(OWNER, kept.note_id)
    # The stored copy of the answer holds an ID only; a view that listed the note keeps no text.
    ask(rig, 2, "/memory")
    with rig.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT count(*) FROM actions WHERE payload_json LIKE '%Lives near the coast%'"
            " OR preview LIKE '%Lives near the coast%'"
        ).fetchone()[0]
    assert left == 0  # redacted when settled: the stored view holds no note text


def test_forget_unknown_id_is_refused_with_a_fixed_line(rig: Rig) -> None:
    stated(rig, "Likes tea")
    (reply,) = ask(rig, 1, "/memory forget deadbeef")
    assert "no memory has that ID" in reply
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == ["Likes tea"]


def test_pin_and_unpin_via_telegram(rig: Rig) -> None:
    sourceless = stated(rig, "Likes tea")
    ref = short_id(sourceless.note_id)
    (pin,) = ask(rig, 1, f"/memory pin #{ref}")
    assert "Already pinned" in pin  # a source-less note is stated already
    (unpin,) = ask(rig, 2, f"/memory unpin {ref}")
    assert "forget it instead" in unpin  # D4.19d
    assert notes_of(rig).list(owner_ctx())[0].source is STATED


def test_minimal_mode_pointer(tmp_path: Path) -> None:
    built = build_rig(tmp_path, minimal=True)
    try:
        stated(built, "Lives near the coast")
        (text,) = ask(built, 1, "/memory")
        assert text == MEMORY_POINTER and "coast" not in text
        assert [str(s["text"]) for s in built.fake.sent] == [MEMORY_POINTER]
    finally:
        built.client.close()
        built.w.store.close()


def test_a_malformed_memory_command_is_refused(rig: Rig) -> None:
    stated(rig, "Likes tea")
    for index, line in enumerate(("/memory forget", "/memory forget a b", "/memory export"), 1):
        (reply,) = ask(rig, index, line)
        assert "Likes tea" not in reply and reply.startswith("⚠️")
    assert len(notes_of(rig).list(owner_ctx())) == 1


# --- OD-6 on Telegram: said by the voice, every entry kept -------------------------------------


def speak_with(writer: VoiceWriter, kinds: list[str]):  # type: ignore[no-untyped-def]  # a test helper
    def speak(text: str, kind: str) -> tuple[str | None, bool]:
        kinds.append(kind)
        result = asyncio.run(writer.write(text, kind))
        return result.text, result.unavailable

    return speak


def test_a_faithful_voice_draft_is_sent_and_a_dropped_entry_is_refused(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    notes = [stated(rig, f"Synthetic fact number {i}") for i in range(3)]
    ids = [f"#{short_id(n.note_id)}" for n in notes]
    kinds: list[str] = []
    model, asked = echoing()
    rig.adapter.set_voice(speak_with(VoiceWriter(model), kinds))
    (said,) = ask(rig, 1, "/memory")
    assert said.startswith("Here is what I remember about you.")
    assert all(i in said for i in ids) and kinds == ["memory"]
    assert rig.adapter.voice_written == 1 and rig.adapter.voice_fallbacks == 0

    # A draft that leaves one entry out is refused three times, then the listing is sent in full.
    keep = f"{ids[0]} {notes[0].text}"
    dropped, asked_dropped = scripted(f"Here is part of it.\n{keep}")
    rig.adapter.set_voice(speak_with(VoiceWriter(dropped), kinds))
    (full,) = ask(rig, 2, "/memory")
    assert all(i in full for i in ids) and all(n.text in full for n in notes)
    assert "Here is part of it." not in full
    assert len(asked_dropped) >= 3  # the drafts were tried
    assert rig.adapter.voice_fallbacks == 1  # counted
    del asked


def test_an_invented_entry_is_refused(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    note = stated(rig, "Likes tea")
    invented = f"Here you go.\n#{short_id(note.note_id)} Likes tea\n#deadbeef Owns a boat"
    model, _ = scripted(invented)
    rig.adapter.set_voice(speak_with(VoiceWriter(model), []))
    (sent,) = ask(rig, 1, "/memory")
    assert "deadbeef" not in sent and "boat" not in sent and "Likes tea" in sent
