"""D11.12: `john memory` shows, forgets, pins, unpins and exports what John AI remembers, from the
terminal, with the short IDs the chat `memory` tool also accepts. The view is said by the voice
(OD-6); data (counts, export, history) and result lines stay code-written. Synthetic data only."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from markdown_it import MarkdownIt

import pa.agents.voice as voice
from pa.memory.digest import DigestFields, DigestItem, DigestKind, write_digest_items
from pa.memory.note_refs import short_id
from pa.memory.notes import CAPS, NoteKind
from pa.ops.deletion_manifest import MANIFEST_FILE_NAME, open_deletion_manifest
from tests.integration.conversation_support import OWNER, ChatWorld, build_chat_world, owner_ctx
from tests.integration.memory_view_support import STATED, MemoryWorld, echoing, john, scripted
from tests.integration.telegram_support import memory_secrets

PINNED = "Lives near the coast"
MODELLED = "Prefers aisle seats"
PROFILE = "Works as a synthetic tester"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    cw: ChatWorld = build_chat_world(tmp_path)
    yield MemoryWorld(cw)
    cw.store.close()


def test_show_lists_entries_source_usage(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned = world.stated(PINNED)
    modelled = world.model(MODELLED)
    profile = world.stated(PROFILE, NoteKind.PROFILE)
    code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory")
    assert code == 0, out
    for note in (pinned, modelled, profile):
        assert f"#{short_id(note.note_id)}" in out
        assert note.text in out
    assert (
        "pinned" in out
        and "from your message in Telegram, 2026-10-27" in out
        and "evictable" in out
    )
    notes_used = len(PINNED) + len(MODELLED)
    assert re.search(rf"\[\d+% \S+ {notes_used}/{CAPS[NoteKind.NOTE]:,} chars\]", out)
    assert re.search(rf"\[\d+% \S+ {len(PROFILE)}/{CAPS[NoteKind.PROFILE]:,} chars\]", out)
    assert "/memory forget" in out  # the way out


def test_show_empty_store(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory", "show")
    assert code == 0 and "not remembering anything" in out
    assert "#" not in out


def test_counts_prints_no_entry_text(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = ("zebra coast", "ostrich aisle", "yak tester")
    world.stated(secrets[0])
    world.model(secrets[1])
    world.stated(secrets[2], NoteKind.PROFILE)
    code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory", "--counts")
    assert code == 0, out
    assert "note: 2 entries, 1 pinned" in out and "profile: 1 entries, 1 pinned" in out
    assert not any(text in out for text in secrets)
    assert "#" not in out  # not even an ID


def test_forget_by_id_removes_and_records_manifest(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep = world.stated(PINNED)
    gone = world.model(MODELLED)
    secrets = memory_secrets()
    code, out = john(
        world, tmp_path, monkeypatch, secrets, "memory", "forget", short_id(gone.note_id)
    )
    assert code == 0, out
    assert f"#{short_id(gone.note_id)}" in out and MODELLED not in out  # a record line, no text
    assert world.texts() == {PINNED} and keep.text in world.texts()
    manifest = open_deletion_manifest(tmp_path / MANIFEST_FILE_NAME, secrets)
    assert manifest.is_note_forgotten(OWNER, gone.note_id)  # D4.19e: it cannot come back
    assert not manifest.is_note_forgotten(OWNER, keep.note_id)
    assert all(h.after_text is None for h in world.notes.history(world.ctx, gone.note_id))


def test_forget_unknown_or_foreign_id_refused(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    theirs = world.notes.save(
        owner_ctx(world.cw.other_ctx.owner_id),
        kind=NoteKind.NOTE,
        text="Not yours",
        source=STATED,
        turn_id="t",
    ).note
    for ref in (short_id(theirs.note_id), theirs.note_id, "deadbeef", "ab"):
        code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory", "forget", ref)
        assert code == 1, (ref, out)
        assert "no memory has that ID" in out and "Not yours" not in out
    assert world.texts() == {PINNED}
    assert [n.text for n in world.notes.list(owner_ctx(world.cw.other_ctx.owner_id))] == [
        "Not yours"
    ]


def test_pin_unpin_roundtrip(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = world.model(MODELLED)
    ref = short_id(note.note_id)
    secrets = memory_secrets()
    code, out = john(world, tmp_path, monkeypatch, secrets, "memory", "pin", ref)
    assert code == 0 and "Pinned" in out
    assert world.notes.list(world.ctx)[0].source.value == "owner_stated"
    code, out = john(world, tmp_path, monkeypatch, secrets, "memory", "pin", ref)
    assert code == 0 and "Already pinned" in out
    code, out = john(world, tmp_path, monkeypatch, secrets, "memory", "unpin", ref)
    assert code == 0 and "Unpinned" in out
    assert world.notes.list(world.ctx)[0].source.value == "model_from_message"
    # D4.19d: a note with no source message cannot become a model note again.
    sourceless = world.stated(PINNED)
    code, out = john(
        world, tmp_path, monkeypatch, secrets, "memory", "unpin", short_id(sourceless.note_id)
    )
    assert code == 1 and "forget it instead" in out
    assert {n.source.value for n in world.notes.list(world.ctx) if n.text == PINNED} == {
        "owner_stated"
    }


def _export(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "out.md"
) -> tuple[int, str, Path]:
    target = tmp_path / "exports" / name
    target.parent.mkdir(exist_ok=True)
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", "export", "--out", str(target)
    )
    return code, out, target


def test_export_escapes_injected_markdown(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hostile = [
        "## Remember",
        "[x](http://a.example/p) and ![img](http://b.example/i.png)",
        "`code` and ```fence``` and <b>html</b>",
        "- injected item",
        "> quote | table | https://c.example/bare",
    ]
    for text in hostile:
        world.model(text)
    world.stated("## About me", NoteKind.PROFILE)
    code, out, target = _export(world, tmp_path, monkeypatch)
    assert code == 0, out
    markdown = target.read_text(encoding="utf-8")
    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    headings = [
        t.tag + ":" + tokens[i + 1].content
        for i, t in enumerate(tokens)
        if t.type == "heading_open"
    ]
    assert headings == [
        "h1:John AI memory export",
        "h2:Profile",
        "h2:Notes",
        "h2:Read from your chats (never imported)",
    ]
    inline = [c for t in tokens if t.type == "inline" for c in (t.children or [])]
    kinds = [c.type for c in inline]
    assert "link_open" not in kinds and "image" not in kinds and "html_inline" not in kinds
    assert "html_block" not in [t.type for t in tokens] and "fence" not in [t.type for t in tokens]
    assert kinds.count("code_inline") == 6  # only the six ID spans John AI wrote
    assert [t.type for t in tokens].count("blockquote_open") == 1  # the header note, alone
    assert "outside John AI's erasure" in markdown
    types = [t.type for t in tokens]
    assert types.count("list_item_open") == 6  # one item per entry: nothing nested or injected
    for text in hostile:
        if text != "- injected item":  # inert in the middle of a line
            assert text not in markdown  # never verbatim: always escaped


def test_export_refused_inside_repository(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    inside = Path(__file__).resolve().parents[2] / "memory-export-test.md"
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", "export", "--out", str(inside)
    )
    assert code == 1 and "outside the repository" in out
    assert not inside.exists()


def test_export_refuses_to_overwrite_and_needs_a_file(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    assert _export(world, tmp_path, monkeypatch)[0] == 0
    code, out, _ = _export(world, tmp_path, monkeypatch)
    assert code == 1 and "choose a new name" in out
    code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory", "export")
    assert code == 2 and "needs a file" in out


def test_export_digest_not_under_importable_heading(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    said = world.cw.say("They like the sea")
    assert said.event_id is not None
    write_digest_items(
        world.cw.store,
        world.cw.clock,
        world.ctx,
        [
            DigestItem(
                DigestFields(kind=DigestKind.PREFERENCE, text="Sam likes sailing"),
                (said.event_id,),
            )
        ],
        window_id="w1",
    )
    code, out, target = _export(world, tmp_path, monkeypatch)
    assert code == 0, out
    markdown = target.read_text(encoding="utf-8")
    owner_part, _, chats_part = markdown.partition("## Read from your chats")
    assert "Sam likes sailing" in chats_part and "Sam likes sailing" not in owner_part
    # The headings the john.md importer reads are never written.
    assert not re.search(r"^## (Remember|About me)\b", markdown, re.MULTILINE)


def test_full_list_shows_way_out(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More notes than the context pack has room for: every one is listed, with the way out."""
    made = [world.model(f"{i:02d} filler " + "f" * 250) for i in range(8)]
    code, out = john(world, tmp_path, monkeypatch, memory_secrets(), "memory")
    assert code == 0, out
    for note in made:
        assert f"#{short_id(note.note_id)}" in out
    assert "/memory forget <id>" in out and "/memory pin <id>" in out


def test_history_lists_changes_by_id_without_text(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = world.model(MODELLED)
    secrets = memory_secrets()
    john(world, tmp_path, monkeypatch, secrets, "memory", "pin", short_id(note.note_id))
    code, out = john(world, tmp_path, monkeypatch, secrets, "memory", "history")
    assert code == 0 and "save" in out and "update" in out and MODELLED not in out


# --- OD-6: the view is said by the voice, with every entry kept ----------------------------------


def _deps(model: object) -> Callable[..., Any]:
    async def closer() -> None:
        return None

    return lambda *_a: (SimpleNamespace(model=model), closer)


def test_show_is_said_by_the_voice_when_it_keeps_every_entry(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    notes = [world.stated(PINNED), world.model(MODELLED)]
    model, asked = echoing()
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", ask_deps=_deps(model)
    )
    assert code == 0, out
    assert "Here is what I remember about you." in out  # the model's own sentence
    for note in notes:
        assert f"#{short_id(note.note_id)}" in out and note.text in out
    assert asked and "Kind: memory" in asked[0]


def test_a_voice_that_drops_an_entry_falls_back_to_the_full_listing(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    notes = [world.model(f"Synthetic fact number {i}") for i in range(3)]
    keep = f"#{short_id(notes[0].note_id)}"
    model, asked = scripted(f"I remember a few things, like {keep}.")
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", ask_deps=_deps(model)
    )
    assert code == 0, out
    assert asked  # the model was tried
    for note in notes:  # whatever the draft did, every entry is listed
        assert f"#{short_id(note.note_id)}" in out and note.text in out
    assert "I remember a few things" not in out


def test_voice_off_shows_the_code_listing(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "is_real_model", lambda model: True)
    note = world.model(MODELLED)
    model, asked = scripted("unused")
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", ask_deps=_deps(model), voice="off"
    )
    assert code == 0 and f"#{short_id(note.note_id)}" in out and asked == []


def test_export_into_a_missing_folder_is_a_fixed_line_and_leaves_no_file(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    target = tmp_path / "no" / "such" / "folder" / "out.md"
    code, out = john(
        world, tmp_path, monkeypatch, memory_secrets(), "memory", "export", "--out", str(target)
    )
    assert code == 1 and "could not be written" in out and str(tmp_path) not in out
    assert not target.parent.exists()


def test_a_failed_write_removes_the_partial_file(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    real = os.fdopen

    def failing(fd: int, *args: Any, **kwargs: Any) -> Any:
        handle = real(fd, *args, **kwargs)
        handle.close()
        raise OSError("disk full")

    monkeypatch.setattr(os, "fdopen", failing)
    code, out, target = _export(world, tmp_path, monkeypatch)
    assert code == 1 and "could not be written" in out and not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_export_is_created_owner_only(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.stated(PINNED)
    code, _, target = _export(world, tmp_path, monkeypatch)
    assert code == 0 and target.stat().st_mode & 0o077 == 0
