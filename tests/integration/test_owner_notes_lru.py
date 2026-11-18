"""D4.19a: the notes a chat turn renders are marked used, so eviction is least-recently-used.

The defect (D2, 17 Nov 2026): `OwnerNotes.touch` had no caller, so a profile line John showed
every turn was still evicted first when it was the oldest written. The fixture jumps the wall
clock backwards to give an unrendered line an older use time than the rendered one, which is the
situation a long-running store reaches. The model is scripted; store, notes and context are real.
Synthetic data only.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.models import TrustedChannel
from pa.memory.notes import CAPS, NoteKind, NoteSource
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.chat_support import ctx as ctx_of
from tests.integration.d6_support import OTHER

pytestmark = pytest.mark.anyio

PROFILE = NoteKind.PROFILE


def line(i: int, width: int = 270) -> str:
    return f"{i:02d} " + "x" * (width - 3)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


def used_at(rig: ChatRig, note_id: str) -> str:
    (row,) = rig.rows("SELECT last_used_at FROM owner_notes WHERE note_id = ?", note_id)
    return str(row["last_used_at"])


def texts(rig: ChatRig) -> set[str]:
    return {n.text for n in rig.notes.list(owner_ctx(), PROFILE)}


def save_unrendered_older(rig: ChatRig, text: str) -> str:
    """Save `text` with a use time older than the last turn's touch: the clock jumps back one
    minute for the write and returns, so the line was written after but used before."""
    now = rig.clock.now()
    rig.clock.set_wall(now - timedelta(minutes=1))
    try:
        return rig.seed_note(text, rig.message(f"src_{text[:2]}", f"said {text[:2]}"), kind=PROFILE)
    finally:
        rig.clock.set_wall(now)


async def test_rendered_note_survives_eviction(rig: ChatRig) -> None:
    name = rig.seed_note(line(0), rig.message("m0", "my name"), kind=PROFILE, key="name")
    for i in (1, 2):
        rig.clock.advance(timedelta(minutes=1))
        await rig.turn(Script(["ok"]), f"hello {i}")
    stale = save_unrendered_older(rig, line(1))
    stale_used = used_at(rig, stale)
    for i in (2, 3, 4):
        rig.seed_note(line(i), rig.message(f"m{i}", f"said {i}"), kind=PROFILE)
    assert sum(len(t) for t in texts(rig)) == 1350 <= CAPS[PROFILE]
    # Without the touch, `name` (oldest written, never used) would be the one to go.
    change = rig.notes.save(
        owner_ctx(),
        kind=PROFILE,
        text=line(5),
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="turn_fill",
        derived_from=(f"event:{rig.message('m5', 'said 5')}",),
    )
    assert [str(n.note_id) for n in change.evicted] == [stale]
    assert line(0) in texts(rig) and used_at(rig, name) > stale_used


async def test_unrendered_note_evicted_first(rig: ChatRig) -> None:
    shown = rig.seed_note(line(0), rig.message("m0", "a"), kind=PROFILE)
    rig.clock.advance(timedelta(minutes=2))
    before = used_at(rig, shown)
    await rig.turn(Script(["ok"]), "hello")
    other = save_unrendered_older(rig, line(1))
    assert used_at(rig, shown) > before
    assert used_at(rig, shown) > used_at(rig, other)  # `other` was never in a pack


async def test_no_touch_when_edits_disabled(tmp_path: Path) -> None:
    quiet = make_rig(tmp_path, edits=False)
    try:
        note = quiet.seed_note(line(0), quiet.message("m0", "a"), kind=PROFILE)
        before = used_at(quiet, note)
        quiet.clock.advance(timedelta(minutes=3))
        script = Script(["ok"])
        await quiet.turn(script, "hello")
        assert line(0)[:20] in script.shown[0]  # it was rendered, and still not touched
        assert used_at(quiet, note) == before
    finally:
        quiet.world.store.close()


async def test_touch_foreign_note_id_has_no_effect(rig: ChatRig) -> None:
    note = rig.seed_note(line(0), rig.message("m0", "a"), kind=PROFILE)
    before = used_at(rig, note)
    rig.clock.advance(timedelta(minutes=3))
    rig.notes.touch(ctx_of(OTHER, TrustedChannel.OWNER_CHAT), [note, "note_missing"])
    assert used_at(rig, note) == before


async def test_touch_failure_does_not_fail_turn(
    rig: ChatRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rig.seed_note(line(0), rig.message("m0", "a"), kind=PROFILE)

    def broken(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("database is locked: " + line(0))

    monkeypatch.setattr(rig.env.notes, "touch", broken)
    with caplog.at_level(logging.WARNING, logger="pa.agents.chat"):
        result = await rig.turn(Script(["fine"]), "hello")
    assert "fine" in result.text
    assert "OperationalError" in caplog.text and "xxxx" not in caplog.text


async def test_touch_not_inside_model_call(rig: ChatRig) -> None:
    note = rig.seed_note(line(0), rig.message("m0", "a"), kind=PROFILE)
    before = used_at(rig, note)
    rig.clock.advance(timedelta(minutes=3))
    seen: list[tuple[bool, bool]] = []

    def probe(_: str) -> str:
        # The write is done (stamp moved) and the writer lock is free while the model runs.
        seen.append((rig.world.store.writer._lock.locked(), used_at(rig, note) != before))
        return "ok"

    await rig.turn(Script([probe]), "hello")
    assert seen == [(False, True)]


async def test_held_edit_turn_still_touches_rendered_notes(rig: ChatRig) -> None:
    rig.message("ana", "Ana: lunch on Friday?")
    source = rig.message("owner_msg", "change my tea note")
    note = rig.seed_note("Owner likes tea", source)
    before = used_at(rig, note)
    rig.clock.advance(timedelta(minutes=3))
    script = Script(
        [
            Call("search", {"q": "lunch Ana"}),
            Call("memory", {"action": "update", "note": "N1", "text": "Owner likes green tea"}),
            "ok",
        ]
    )
    result = await rig.turn(script, "I like green tea now", message_event=source)
    assert result.edits  # held for a tap, nothing changed yet
    assert used_at(rig, note) > before


async def test_touch_and_background_save_serialise(rig: ChatRig) -> None:
    first = rig.seed_note("Owner likes tea", rig.message("m0", "tea"))
    errors: list[BaseException] = []

    def touching() -> None:
        try:
            for _ in range(40):
                rig.notes.touch(owner_ctx(), [first])
        except BaseException as exc:
            errors.append(exc)

    def saving() -> None:
        try:
            for i in range(10):
                rig.seed_note(f"Note number {i}", rig.message(f"s{i}", f"s{i}"))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=touching), threading.Thread(target=saving)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(rig.notes.list(owner_ctx(), NoteKind.NOTE)) == 11  # no lost row
    (count,) = rig.rows("SELECT COUNT(*) AS n FROM owner_note_history WHERE op = 'save'")
    assert count["n"] == 11  # history intact
