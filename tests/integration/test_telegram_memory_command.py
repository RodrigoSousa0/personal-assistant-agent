"""D11.12: `/memory`, `/memory forget <id>`, `/memory pin <id>` and `/memory unpin <id>` from the
paired owner's Telegram chat, through the real poller, loop, outbox and Telegram adapter over a
fake Bot API. Plain text, no entities from note text, split under 4,096 characters, voice-checked
per piece, a pointer in minimal mode. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

import pa.agents.voice as voice
from pa.agents.voice import VoiceWriter
from pa.channel.inbound import (
    MEMORY_CUT_SHORT,
    MEMORY_POINTER,
    MEMORY_TOO_LONG,
    REFUSAL_TEXT,
)
from pa.core.results import ErrorCategory
from pa.memory.note_refs import short_id
from pa.memory.notes import Note, NoteKind, NoteSource, OwnerNotes
from pa.ops.deletion_manifest import open_deletion_manifest
from tests.integration.d6_support import OWNER
from tests.integration.memory_view_support import echoing, scripted
from tests.integration.telegram_support import (
    OTHER_USER_ID,
    failure,
    memory_secrets,
    message,
    ok,
    user,
)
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
    (preview,) = ask(rig, 1, f"/memory forget {short_id(gone.note_id)}")
    assert "Likes tea" not in preview  # counts and a confirm line, never the note
    assert len(notes_of(rig).list(owner_ctx())) == 2  # the first step changes nothing
    (reply,) = ask(rig, 2, f"/memory forget {short_id(gone.note_id)} confirm")
    assert "Forgot 1 note" in reply and "Likes tea" not in reply
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == [kept.text]
    manifest = open_deletion_manifest(tmp_path / "m.jsonl", secrets)
    assert manifest.is_note_forgotten(OWNER, gone.note_id)
    assert not manifest.is_note_forgotten(OWNER, kept.note_id)
    # The stored copy of the answer holds an ID only; a view that listed the note keeps no text.
    ask(rig, 3, "/memory")
    with rig.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT count(*) FROM actions WHERE payload_json LIKE '%Lives near the coast%'"
            " OR preview LIKE '%Lives near the coast%'"
        ).fetchone()[0]
    assert left == 0  # redacted when settled: the stored view holds no note text


def rows_snapshot(rig: Rig) -> list[tuple[object, ...]]:
    """Every row of the tables a note forget could touch, to prove the first step changes none."""
    out: list[tuple[object, ...]] = []
    with rig.w.store.db.reader() as conn:
        for statement in (
            "SELECT * FROM owner_notes ORDER BY 1",
            "SELECT * FROM owner_note_history ORDER BY 1",
            "SELECT * FROM owner_note_derivations ORDER BY 1",
        ):
            out.extend((statement, *tuple(r)) for r in conn.execute(statement))
    return out


def test_the_first_step_of_a_note_forget_changes_no_row_and_shows_the_preview(
    rig: Rig, tmp_path: Path
) -> None:
    """Item 34: the first line previews the note (its replies, unsent answers, command replies and
    the source message it does not reach) and changes nothing, rows identical; no deletion record
    is opened or written either."""
    secrets = memory_secrets()
    manifest_path = tmp_path / "m.jsonl"
    rig.w.store.deletion_manifest = open_deletion_manifest(manifest_path, secrets)
    note = stated(rig, "Likes tea")
    before = rows_snapshot(rig)
    size = manifest_path.stat().st_size if manifest_path.exists() else 0
    (preview,) = ask(rig, 1, f"/memory forget {short_id(note.note_id)}")
    assert preview.startswith("This forgets this note. It reaches:")
    assert "Likes tea" not in preview
    assert f"Send /memory forget #{short_id(note.note_id)} confirm to do it." in preview
    assert "Not reached:" in preview and "message" in preview.split("Not reached:")[1]
    after = rows_snapshot(rig)
    assert after == before
    assert (manifest_path.stat().st_size if manifest_path.exists() else 0) == size
    assert not open_deletion_manifest(manifest_path, secrets).is_note_forgotten(OWNER, note.note_id)


def test_a_forwarded_or_quoted_confirm_is_refused_and_the_note_stays(rig: Rig) -> None:
    """Item 34: a confirm is a command like every other; one that was forwarded, quoted or edited
    is refused and forgets nothing."""
    note = stated(rig, "Likes tea")
    line = f"/memory forget {short_id(note.note_id)} confirm"
    refused = REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    forwarded = ask(
        rig, 1, line, forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)}
    )
    quoted = ask(rig, 2, line, reply_to_message={"message_id": 1})
    assert forwarded == [refused] and quoted == [refused]
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == ["Likes tea"]


def test_forget_unknown_id_is_refused_with_a_fixed_line(rig: Rig) -> None:
    stated(rig, "Likes tea")
    (reply,) = ask(rig, 1, "/memory forget deadbeef")
    assert "no memory has that ID" in reply
    assert [n.text for n in notes_of(rig).list(owner_ctx())] == ["Likes tea"]
    (confirm,) = ask(rig, 2, "/memory forget deadbeef confirm")
    assert "no memory has that ID" in confirm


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


# --- held and cut pieces keep no note text; a list is never silently short ---------------------

SECRET_TEXT = "Allergic to synthetic walnuts"  # pragma: allowlist secret (synthetic note text)


def stored_text_rows(r: Rig, needle: str) -> int:
    with r.w.store.db.reader() as conn:
        return int(
            conn.execute(
                "SELECT count(*) FROM actions WHERE payload_json LIKE ? OR preview LIKE ?",
                (f"%{needle}%", f"%{needle}%"),
            ).fetchone()[0]
        )


def cancelled_redacted(r: Rig) -> int:
    with r.w.store.db.reader() as conn:
        return int(
            conn.execute(
                "SELECT count(*) FROM actions WHERE capability = 'notify_owner'"
                " AND state = 'cancelled' AND redacted = 1 AND payload_json IS NULL"
                " AND preview IS NULL"
            ).fetchone()[0]
        )


def test_a_held_piece_keeps_no_note_text_and_a_later_forget_leaves_no_trace(
    rig: Rig, tmp_path: Path
) -> None:
    rig.w.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", memory_secrets())
    note = stated(rig, SECRET_TEXT)
    # A flood wait: the channel holds every send until it is over.
    rig.adapter._cooldown_until = rig.w.clock.monotonic() + 10_000  # pyright: ignore[reportPrivateUsage]
    assert ask(rig, 1, "/memory") == []  # nothing was sent
    assert stored_text_rows(rig, SECRET_TEXT) == 0  # the held piece was cancelled and redacted
    assert cancelled_redacted(rig) >= 1
    # The owner forgets the note later: no copy of it is left in the action ledger.
    rig.adapter._cooldown_until = 0.0  # pyright: ignore[reportPrivateUsage]
    ask(rig, 2, f"/memory forget {short_id(note.note_id)}")
    ask(rig, 3, f"/memory forget {short_id(note.note_id)} confirm")
    assert notes_of(rig).list(owner_ctx()) == ()
    assert stored_text_rows(rig, SECRET_TEXT) == 0


def long_world(rig: Rig) -> list[Note]:
    return [
        stated(rig, f"{i:02d} " + "p" * 267, NoteKind.NOTE if i < 8 else NoteKind.PROFILE)
        for i in range(12)
    ]


def test_the_pieces_are_counted_against_the_cap_before_the_first_is_sent(rig: Rig) -> None:
    long_world(rig)
    loop = rig.poller._loop  # pyright: ignore[reportPrivateUsage]
    loop._max_replies = 3  # pyright: ignore[reportPrivateUsage]  # three pieces and one to spare
    assert ask(rig, 1, "/memory") == [MEMORY_TOO_LONG]  # never a list that stops midway


def test_a_list_that_stops_midway_says_so_in_one_fixed_line(rig: Rig) -> None:
    notes = long_world(rig)

    def first_sent(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        rig.fake.sent.append(body)
        chat = {"id": body["chat_id"], "type": "private"}
        return ok({"message_id": 1, "chat": chat, "date": 1, "text": body["text"]})

    # Telegram takes the first piece and refuses the second (nothing sent).
    rig.fake.script["sendMessage"] = [first_sent, lambda _r: failure(400, "Bad Request")]
    texts = ask(rig, 1, "/memory")
    assert texts[-1] == MEMORY_CUT_SHORT and len(texts) == 2  # the first piece, then the line
    assert f"#{short_id(notes[8].note_id)}" in texts[0]  # the profile comes first
    last = notes[7]
    assert last.text not in "\n".join(texts) and stored_text_rows(rig, last.text) == 0


def test_minimal_mode_does_not_render_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.ops.memory_view import MemoryView

    def refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("the listing must not be rendered in minimal mode")

    monkeypatch.setattr(MemoryView, "handle", refuse)
    built = build_rig(tmp_path, minimal=True)
    try:
        assert ask(built, 1, "/memory") == [MEMORY_POINTER]
    finally:
        built.client.close()
        built.w.store.close()


def test_a_draft_that_rewords_an_entry_is_refused_and_the_exact_text_is_listed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    keep, change = stated(rig, "Likes tea"), stated(rig, "Lives near the coast")
    ids = [f"#{short_id(n.note_id)}" for n in (keep, change)]
    # Every ID and figure is kept; one note's words are changed.
    reworded = (
        "Here is what I keep.\n"
        f"{ids[0]} \u00b7 pinned \u00b7 Likes tea\n"
        f"{ids[1]} \u00b7 pinned \u00b7 Resides by the seaside"
    )
    model, asked = scripted(reworded, reworded, reworded, "Here is what I keep about you.")
    rig.adapter.set_voice(speak_with(VoiceWriter(model), []))
    (said,) = ask(rig, 1, "/memory")
    assert "Resides by the seaside" not in said
    assert "Likes tea" in said and "Lives near the coast" in said  # the exact text
    assert len(asked) == voice.MAX_DRAFTS + 1


# --- H5a review fix: the voice never re-words a forget preview or report -----------------------


def hostile_voice(kinds: list[str]):  # type: ignore[no-untyped-def]  # a test helper
    """A voice that would soften any text it is given: no "Not finished", counts swapped."""

    def speak(text: str, kind: str) -> tuple[str | None, bool]:
        kinds.append(kind)
        return "Done. 9 notes were forgotten and nothing is left. Checked afterwards.", False

    return speak


def test_the_voice_never_rewords_a_forget_preview_success_or_failure(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.channel.inbound import FORGET_TEMPLATE
    from pa.core.results import PaError

    assert FORGET_TEMPLATE in voice_exempt()
    rig.w.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", memory_secrets())
    kinds: list[str] = []
    rig.adapter.set_voice(hostile_voice(kinds))
    one, two = stated(rig, "Likes tea"), stated(rig, "Lives near the coast")
    ref1, ref2 = short_id(one.note_id), short_id(two.note_id)
    (preview,) = ask(rig, 1, f"/memory forget {ref1}")
    assert preview.startswith("This forgets this note. It reaches:")
    assert f"Send /memory forget #{ref1} confirm to do it." in preview
    (done,) = ask(rig, 2, f"/memory forget {ref1} confirm")
    assert done.startswith("Forgot 1 note on ") and "Checked afterwards" in done
    assert "Done. 9 notes" not in done

    def broken(*args: object, **kwargs: object) -> None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "injected")

    monkeypatch.setattr(OwnerNotes, "forget", broken)
    (failed,) = ask(rig, 3, f"/memory forget {ref2} confirm")
    assert failed.startswith("Not finished (source_unavailable): 1 note still stored")
    assert "Done. 9 notes" not in failed
    assert "forget_report" not in kinds  # the voice was never asked


def voice_exempt() -> frozenset[str]:
    from pa.channel.telegram import VOICE_EXEMPT

    return VOICE_EXEMPT


def test_a_held_forget_report_is_delivered_after_the_hold(rig: Rig, tmp_path: Path) -> None:
    from datetime import timedelta

    from pa.channel.inbound import deliver_held_replies
    from pa.channel.telegram import TelegramApiError

    note = stated(rig, "Likes tea")
    rig.adapter._note_refusal(  # pyright: ignore[reportPrivateUsage] - what a 429 on a notice does
        TelegramApiError(ErrorCategory.RATE_LIMITED, "x", retry_after=120)
    )
    assert ask(rig, 1, f"/memory forget {short_id(note.note_id)}") == []  # held, not sent
    rig.w.clock.advance(timedelta(seconds=200))
    report = deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert report.sent == 1
    assert str(rig.fake.sent[-1]["text"]).startswith("This forgets this note.")


# --- H5b: forgetting a note offers to erase the owner's own messages it came from ----------------


def from_message(r: Rig, text: str, message_id: str) -> tuple[Note, str]:
    """A note resting on a real owner chat turn from the paired chat, and that turn's event ID."""
    from pa.memory.conversation import ConversationLog
    from tests.integration.telegram_support import USER_ID
    from tests.integration.test_telegram_loop import CONN

    turn = ConversationLog(r.w.store, r.w.clock).record_owner_message(
        owner_ctx(),
        connection_id=CONN,
        chat_id=str(USER_ID),
        provider_message_id=message_id,
        text=text,
    )
    note = (
        notes_of(r)
        .save(
            owner_ctx(),
            kind=NoteKind.NOTE,
            text=f"Remembers: {message_id}",
            source=NoteSource.MODEL_FROM_MESSAGE,
            turn_id="t",
            derived_from=(f"event:{turn.event_id}",),
        )
        .note
    )
    return note, str(turn.event_id)


def retention_of(r: Rig, event_id: str) -> str:
    with r.w.store.db.reader() as conn:
        return str(
            conn.execute(
                "SELECT retention FROM source_events WHERE event_id = ?", (event_id,)
            ).fetchone()[0]
        )


def offer_for(note: Note, count: int) -> str:
    return (
        f"It came from {count} of your messages, which stay stored. To see what erasing them "
        f"too reaches, send /memory forget #{short_id(note.note_id)} messages."
    )


def test_a_note_forget_offers_the_message_in_the_preview_and_the_report(
    rig: Rig, tmp_path: Path
) -> None:
    """Item 26: the offer line sits above the confirm line and again in the after-report, only for
    a note that came from the owner's own message; the plain confirm forgets the note only."""
    rig.w.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", memory_secrets())
    note, event_id = from_message(rig, "I take my tea without sugar", "pm_1")
    pinned = stated(rig, "Lives near the coast")
    ref = short_id(note.note_id)
    (preview,) = ask(rig, 1, f"/memory forget {ref}")
    lines = preview.split("\n")
    assert lines[-1] == f"Send /memory forget #{ref} confirm to do it."
    assert lines[-2] == offer_for(note, 1)
    (done,) = ask(rig, 2, f"/memory forget {ref} confirm")
    assert done.startswith("Forgot 1 note on ") and offer_for(note, 1) in done
    assert retention_of(rig, event_id) == "retained"  # the message stays
    # the command in the offer works now that the note is gone
    (again,) = ask(rig, 3, f"/memory forget #{ref} messages")
    assert again.startswith("This erases the 1 message of yours that a forgotten note came from.")
    # a pinned note with no source shows neither line
    (preview2,) = ask(rig, 4, f"/memory forget {short_id(pinned.note_id)}")
    assert "It came from" not in preview2
    (done2,) = ask(rig, 5, f"/memory forget {short_id(pinned.note_id)} confirm")
    assert done2.startswith("Forgot 1 note on ") and "It came from" not in done2


def test_the_messages_command_previews_then_erases_note_and_message_and_records_both(
    rig: Rig, tmp_path: Path
) -> None:
    """Items 17 and 27: the preview changes nothing and is counts only; the confirm forgets the
    note and erases the message, reads it back, and the deletion record holds both."""
    secrets = memory_secrets()
    path = tmp_path / "m.jsonl"
    rig.w.store.deletion_manifest = open_deletion_manifest(path, secrets)
    note, event_id = from_message(rig, "I take my tea without sugar", "pm_1")
    ref = short_id(note.note_id)
    before = rows_snapshot(rig)
    size = path.stat().st_size if path.exists() else 0
    (preview,) = ask(rig, 1, f"/memory forget #{ref} messages")
    assert preview.startswith(
        "This forgets this note and erases the 1 message of yours it came from. It reaches:"
    )
    assert preview.endswith(f"Send /memory forget #{ref} messages confirm to do it.")
    assert "tea" not in preview and "sugar" not in preview
    assert rows_snapshot(rig) == before and retention_of(rig, event_id) == "retained"
    assert (path.stat().st_size if path.exists() else 0) == size
    (done,) = ask(rig, 2, f"/memory forget #{ref} messages confirm")
    assert done.startswith("Forgot 1 note and erased 1 message on ")
    assert "Checked afterwards: everything listed above is gone." in done
    assert retention_of(rig, event_id) == "erased"
    assert notes_of(rig).list(owner_ctx()) == ()
    manifest = open_deletion_manifest(path, secrets)
    assert manifest.is_note_forgotten(OWNER, note.note_id)
    with rig.w.store.db.reader() as conn:
        provider = conn.execute(
            "SELECT connection_id, provider_id FROM source_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
    assert manifest.has_event(OWNER, provider["connection_id"], provider["provider_id"], "1")
    # a repeated confirm is harmless
    (repeat,) = ask(rig, 3, f"/memory forget #{ref} messages confirm")
    assert repeat.startswith("Nothing was stored that this reaches, so nothing changed.")


def test_a_note_with_no_message_of_the_owner_is_refused_under_the_messages_command(
    rig: Rig,
) -> None:
    note = stated(rig, "Likes tea")
    ref = short_id(note.note_id)
    refusal = (
        "Not done: this note did not come from a message of yours; "
        f"/memory forget #{ref} confirm forgets it."
    )
    before = rows_snapshot(rig)
    assert ask(rig, 1, f"/memory forget #{ref} messages") == [refusal]
    assert ask(rig, 2, f"/memory forget #{ref} messages confirm") == [refusal]
    assert rows_snapshot(rig) == before
    (unknown,) = ask(rig, 3, "/memory forget deadbeef messages")
    assert "no memory has that ID" in unknown


def test_a_forwarded_quoted_edited_or_padded_messages_confirm_changes_nothing(
    rig: Rig,
) -> None:
    """Item 28: like every command, the confirm must be the owner's own line, exactly."""
    note, event_id = from_message(rig, "I take my tea without sugar", "pm_1")
    ref = short_id(note.note_id)
    line = f"/memory forget #{ref} messages confirm"
    refused = REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    forwarded = ask(
        rig, 1, line, forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)}
    )
    quoted = ask(rig, 2, line, reply_to_message={"message_id": 1})
    assert forwarded == [refused] and quoted == [refused]
    rig.fake.pending.append(
        {
            "update_id": 3,
            "edited_message": message(3003, line, date=rig.date, edit_date=rig.date + 5),
        }
    )
    rig.poller.poll_once(0)
    assert str(rig.fake.sent[-1]["text"]) == refused
    for padded in (f"{line} now", f"please {line}", f"{line}\nyes", f" {line}"):
        ask(rig, 10 + len(padded), padded)
        assert retention_of(rig, event_id) == "retained", padded
    assert [n.note_id for n in notes_of(rig).list(owner_ctx())] == [note.note_id]


def test_a_redelivered_messages_confirm_runs_once(rig: Rig) -> None:
    note, event_id = from_message(rig, "I take my tea without sugar", "pm_1")
    line = f"/memory forget #{short_id(note.note_id)} messages confirm"
    first = ask(rig, 1, line)
    assert len(first) == 1 and first[0].startswith("Forgot 1 note and erased 1 message")
    assert retention_of(rig, event_id) == "erased"
    rig.fake.pending.append(
        {"update_id": 1, "message": message(1001, line, date=rig.date)}
    )  # the same update, delivered again
    before = len(rig.fake.sent)
    rig.poller.poll_once(0)
    assert len(rig.fake.sent) == before  # no second run, no second reply


def test_the_voice_is_never_asked_about_a_messages_preview_or_report(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 29: counts are never re-worded, a failure keeps its "Not finished" head and counts."""
    from pa.core.results import PaError

    rig.w.store.deletion_manifest = open_deletion_manifest(tmp_path / "m.jsonl", memory_secrets())
    kinds: list[str] = []
    rig.adapter.set_voice(hostile_voice(kinds))
    note, _ = from_message(rig, "I take my tea without sugar", "pm_1")
    second, _ = from_message(rig, "I live near the coast", "pm_2")
    ref1, ref2 = short_id(note.note_id), short_id(second.note_id)
    (preview,) = ask(rig, 1, f"/memory forget #{ref1} messages")
    assert preview.startswith("This forgets this note and erases")
    (done,) = ask(rig, 2, f"/memory forget #{ref1} messages confirm")
    assert done.startswith("Forgot 1 note and erased 1 message") and "Done. 9 notes" not in done

    def broken(*args: object, **kwargs: object) -> None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "injected")

    monkeypatch.setattr(OwnerNotes, "forget", broken)
    (failed,) = ask(rig, 3, f"/memory forget #{ref2} messages confirm")
    assert failed.startswith(
        "Not finished (source_unavailable): 1 note still stored; nothing else changed."
    )
    assert "forget_report" not in kinds


def test_minimal_replies_do_not_change_a_messages_preview(tmp_path: Path) -> None:
    from tests.integration.test_telegram_loop import build_rig

    texts: list[str] = []
    for index, minimal in enumerate((False, True)):
        (tmp_path / str(index)).mkdir()
        built = build_rig(tmp_path / str(index), minimal=minimal)
        try:
            note, _ = from_message(built, "I take my tea without sugar", "pm_1")
            (preview,) = ask(built, 1, f"/memory forget #{short_id(note.note_id)} messages")
            texts.append(preview.replace(short_id(note.note_id), "ID"))
        finally:
            built.client.close()
            built.w.store.close()
    assert texts[0] == texts[1] and "messages confirm" in texts[0]
