"""H5a part B1, acceptance items 6 to 16 and 23: the runners, the read-back, the failure cases, the
one snapshot, the read-only guarantee and the deletion-record predicate, on the rich world of
`tests/integration/forget_world.py`. Every fixture is synthetic.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.erasure_reach import (
    ErasureReach,
    ErasureStore,
    ReachExtras,
    reach_of_events,
    read_back,
)
from pa.db.store import open_store
from pa.memory.conversation import ConversationLog, owner_chat_event_ids, sweep_owner_turns
from pa.memory.notes import OwnerNotes
from pa.memory.owner_profile import OwnerProfile, sweep_owner_answers, sweep_profile_pages
from pa.ops import forget_preview as fp
from pa.ops.backup import create_backup
from pa.ops.deletion_manifest import DeletionManifest, EntryKind
from tests.integration.forget_world import (
    CHAT_A,
    CTRL,
    CTRL_CHAT,
    OTHER,
    OWNER,
    STAMP,
    WA,
    World,
    build_world,
    event,
    owner_ctx,
    snapshot,
)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
KEY = bytes.fromhex("33" * 32)


def profile_of(world: World) -> OwnerProfile:
    clock = VirtualClock(NOW)
    return OwnerProfile(
        world.store,
        clock,
        ConversationLog(world.store, clock),
        control_connection_id=ConnectionId(CTRL),
        owner_entity=EntityId("ent_fw"),
    )


def notes_of(world: World) -> OwnerNotes:
    return OwnerNotes(world.store, VirtualClock(NOW))


def world_with_manifest(tmp_path: Path, name: str = "w") -> World:
    return build_world(
        tmp_path / f"{name}.db", manifest=DeletionManifest(tmp_path / f"{name}.manifest", KEY)
    )


def retained_chat_events(world: World) -> int:
    with world.store.db.reader() as conn:
        return len(owner_chat_event_ids(conn, world.ctx))


def count(world: World, sql: str, *params: object) -> int:
    with world.store.db.reader() as conn:
        return int(conn.execute(sql, params).fetchone()[0])


# --- item 6: a half-way failure ---------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the store is busy"),
        sqlite3.OperationalError("locked"),
    ],
    ids=["typed", "sqlite"],
)
def test_half_way_failure_is_reported_with_counts_and_a_second_run_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """Item 6: the erasure raises on the third of the owner's chat messages. The batch is one
    transaction, so it rolls back: the outcome says `source_unavailable`, 0 erased and all still
    stored, its read-back equals the database, and a second run finishes and reads back zero."""
    world = build_world(tmp_path / "w.db")
    total = retained_chat_events(world)
    assert total == 4
    real = fp.owner_chat_event_ids  # not patched; the erasure function is in conversation
    from pa.memory import conversation

    original = conversation._erase_one  # pyright: ignore[reportPrivateUsage]
    calls = {"n": 0}

    def flaky(conn: Any, ctx: Any, event_id: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise failure
        return original(conn, ctx, event_id)

    monkeypatch.setattr(conversation, "_erase_one", flaky)
    outcome = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert real is fp.owner_chat_event_ids
    assert outcome.failure is ErrorCategory.SOURCE_UNAVAILABLE
    assert outcome.erased_messages == 0
    assert outcome.left[ErasureStore.MESSAGES] == 4 == retained_chat_events(world)
    text = fp.render_outcome(outcome)
    assert "Not finished (source_unavailable): 0 of 4 messages erased; 4 still stored" in text
    assert "/forget chat confirm again" in text
    monkeypatch.setattr(conversation, "_erase_one", original)
    again = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert again.failure is None and again.complete
    assert not again.left
    assert retained_chat_events(world) == 0


# --- item 7: a message arriving mid-erasure ----------------------------------------------------


def test_message_stored_during_the_erasure_is_reported_as_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 7: a new owner chat message commits right after the erasure batch. The read-back reports
    it as stored since the preview and the after-report says to send the confirm again; the second
    run erases it."""
    world = build_world(tmp_path / "w.db")
    from pa.memory import conversation

    original = conversation._after_commit  # pyright: ignore[reportPrivateUsage]

    def with_arrival(store: Any, ctx: Any, lines: Any) -> None:
        original(store, ctx, lines)  # the batch has committed; now a message arrives
        with store.writer.transaction() as c:
            event(c, OWNER, "evt_late", CTRL, "owner_command:chat:evt_late", CTRL_CHAT)

    monkeypatch.setattr(conversation, "_after_commit", with_arrival)
    outcome = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert outcome.read_back is not None and outcome.read_back.stored_since_preview == 1
    assert not outcome.left  # everything the preview listed is gone
    assert not outcome.complete
    assert "arrived meanwhile" in fp.render_outcome(outcome)
    assert "/forget chat confirm again" in fp.render_outcome(outcome)
    monkeypatch.setattr(conversation, "_after_commit", original)
    again = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert again.preview.count(ErasureStore.MESSAGES) == 1
    assert again.complete and retained_chat_events(world) == 0


# --- item 8: the read-back --------------------------------------------------------------------


def test_every_scope_reads_back_zero_and_the_epoch_moved(tmp_path: Path) -> None:
    """Item 8: after each scope's erasure every store reads back zero, what the rules keep is
    reported with its reason, and the owner's epoch moved (D10)."""
    world = build_world(tmp_path / "a.db")
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert out.failure is None and out.complete and not out.left
    assert out.read_back is not None and out.read_back.epoch_moved is True
    assert out.read_back.kept  # owner tasks are kept, and said so
    assert "Kept: your own tasks: 2" in fp.render_outcome(out)
    assert "Checked afterwards: everything listed above is gone." in fp.render_outcome(out)

    world = build_world(tmp_path / "b.db")
    chat = fp.ChatRef(ConnectionId(WA), CHAT_A)
    out = fp.erase_chat_checked(world.store, world.ctx, chat)
    assert out.failure is None and out.complete and not out.left
    assert out.read_back is not None and out.read_back.epoch_moved is True
    assert out.read_back.kept  # the shared text stays, with its reason

    world = build_world(tmp_path / "c.db")
    out = fp.forget_note_checked(
        world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_free", turn_id="t"
    )
    assert out.failure is None and out.complete and not out.left


def test_negative_control_an_untouched_identity_in_the_reach_is_left_and_verifier_failed(
    tmp_path: Path,
) -> None:
    """Item 8 negative control: put an identity the erasure never touches into the reach; the
    read-back reports it as left and the outcome is `verifier_failed`."""
    world = build_world(tmp_path / "w.db")
    reach = fp._forget_chat_reach(world.store, world.ctx)  # pyright: ignore[reportPrivateUsage]
    bait = {**reach.identities}
    bait[ErasureStore.MESSAGES] = frozenset({*bait[ErasureStore.MESSAGES], ("evt_b1",)})
    rigged = dataclasses.replace(reach, identities=bait)
    preview = fp.preview_forget_chat(world.store, world.ctx)
    outcome = fp._run(  # pyright: ignore[reportPrivateUsage]
        world.store,
        world.ctx,
        preview,
        rigged,
        lambda: profile_of(world).forget_chat(world.ctx),
        None,
        lambda: NOW,
    )
    assert outcome.failure is ErrorCategory.VERIFIER_FAILED
    assert outcome.left == {ErasureStore.MESSAGES: 1}


# --- item 9: a crash between the preview and the erasure ---------------------------------------


def test_preview_leaves_the_database_wal_and_manifest_byte_identical(tmp_path: Path) -> None:
    """Item 9: a preview writes nothing, in the database file, its WAL or the manifest."""
    world = world_with_manifest(tmp_path)
    manifest_path = tmp_path / "w.manifest"
    wal = Path(str(world.path) + "-wal")

    def state() -> tuple[bytes, bytes, bytes]:
        return (
            world.path.read_bytes(),
            wal.read_bytes() if wal.exists() else b"",
            manifest_path.read_bytes() if manifest_path.exists() else b"",
        )

    before = state()
    fp.preview_forget_chat(world.store, world.ctx)
    fp.preview_erase_chat(world.store, world.ctx, fp.ChatRef(ConnectionId(WA), CHAT_A))
    fp.preview_forget_note(
        world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_free"
    )
    fp.preview_forget_connection(world.store, world.ctx, ConnectionId(WA))
    assert state() == before


def test_an_exception_between_the_confirm_time_preview_and_the_erasure_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 9: the runner dies after its own preview and before the erasure: rows unchanged; the
    next confirm runs and reads back zero."""
    world = build_world(tmp_path / "w.db")
    before = snapshot(world.store, OWNER)

    def boom(self: OwnerProfile, ctx: Any) -> int:
        raise RuntimeError("injected before the erasure")

    with monkeypatch.context() as patch:
        patch.setattr(OwnerProfile, "forget_chat", boom)
        with pytest.raises(RuntimeError, match="injected"):
            fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert snapshot(world.store, OWNER) == before
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert out.complete and not out.left


# --- item 10: an empty reach -------------------------------------------------------------------


def lonely_store(tmp_path: Path) -> World:
    store = open_store(tmp_path / "lonely.db")
    with store.writer.transaction() as c:
        c.execute("INSERT INTO owners VALUES (?, ?)", (OWNER, STAMP))
        c.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (CTRL, OWNER, STAMP, STAMP),
        )
        c.execute(
            "INSERT INTO conversation_sessions (owner_id, session_id, started_at)"
            " VALUES (?, 'ses_fw', ?)",
            (OWNER, STAMP),
        )
    return World(store, owner_ctx(), owner_ctx(OTHER), tmp_path / "lonely.db")


def test_an_empty_reach_counts_zero_in_every_store(tmp_path: Path) -> None:
    """Item 10: nothing stored, nothing counted."""
    world = lonely_store(tmp_path)
    preview = fp.preview_forget_chat(world.store, world.ctx)
    assert preview.empty and not any(preview.counts.values())
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert out.preview.empty and out.read_back is not None and out.read_back.clean
    assert "nothing changed" in fp.render_outcome(out)


def _add_orphan_turn(world: World) -> None:
    with world.store.writer.transaction() as c:
        event(c, OWNER, "evt_orphan", CTRL, "tg:orphan", "chat_elsewhere")
        c.execute(
            "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
            " created_at) VALUES (?, 'ses_fw', 'owner', 'SENTINEL-reply q', 'evt_orphan', ?)",
            (OWNER, STAMP),
        )


def _add_unsent_answer(world: World) -> None:
    from tests.integration.forget_world import _action  # pyright: ignore[reportPrivateUsage]

    with world.store.writer.transaction() as c:
        _action(c, OWNER, "act_lonely", "notify_owner", "owner_answer", "known_not_sent")


def _add_profile_page(world: World) -> None:
    with world.store.writer.transaction() as c:
        c.execute(
            "INSERT INTO memory_pages VALUES (?, 'owner-profile', 1, 0, '{}', ?, ?, 'ready', ?)",
            (OWNER, "sha256:" + "d" * 64, '{"p": 1}', STAMP),
        )


@pytest.mark.parametrize(
    ("add", "store_", "table_check"),
    [
        (_add_orphan_turn, ErasureStore.TURNS, "SELECT count(*) FROM conversation_turns"),
        (
            _add_unsent_answer,
            ErasureStore.ANSWERS_CANCELLED,
            "SELECT count(*) FROM actions WHERE redacted = 0",
        ),
        (
            _add_profile_page,
            ErasureStore.PAGES_ERASED,
            "SELECT count(*) FROM memory_pages WHERE state <> 'erased'",
        ),
    ],
    ids=["orphan_turn", "unsent_answer", "profile_page"],
)
def test_each_sweep_alone_makes_the_reach_non_empty(
    tmp_path: Path, add: Callable[[World], None], store_: ErasureStore, table_check: str
) -> None:
    """Item 10: with no chat message, each of these alone is counted, reached and read back zero."""
    world = lonely_store(tmp_path)
    add(world)
    preview = fp.preview_forget_chat(world.store, world.ctx)
    assert not preview.empty and preview.count(store_) == 1
    assert count(world, table_check) == 1
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert out.complete and not out.left
    assert count(world, table_check) == 0


# --- item 11: backups -------------------------------------------------------------------------


def test_a_backup_keeps_the_erased_text_and_the_report_names_it(tmp_path: Path) -> None:
    """Item 11: the backup file still holds the erased message's body; the preview and the
    after-report name backups as not reached and never count them as erased."""
    world = world_with_manifest(tmp_path)
    backup = create_backup(world.store, tmp_path / "backups", now=NOW)
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert out.complete
    with sqlite3.connect(f"file:{backup.path.as_posix()}?mode=ro", uri=True) as copy:
        held = copy.execute(
            "SELECT count(*) FROM source_bodies WHERE owner_id = ? AND body LIKE ?",
            (OWNER, "%SENTINEL-body of evt_tg2%"),
        ).fetchone()[0]
    assert held == 1
    preview_text = fp.render_preview(out.preview)
    assert "backups made before now keep it" in preview_text
    assert fp.NotReached.BACKUPS in out.preview.not_reached
    assert "backups made before now keep it" in fp.render_outcome(out)
    assert not any(s.value == "backups" for s in ErasureStore)


# --- item 12: one snapshot ---------------------------------------------------------------------


def test_a_message_committed_after_the_first_select_is_not_in_the_preview(tmp_path: Path) -> None:
    """Item 12: a second connection commits a new owner chat message and its turn right after the
    first select; the preview equals, store by store and identity by identity, the state before
    that commit."""
    world = build_world(tmp_path / "w.db")
    ctx = world.ctx

    def arrive() -> None:
        with world.store.writer.transaction() as c:
            event(c, OWNER, "evt_snap", CTRL, "owner_command:chat:evt_snap", CTRL_CHAT)
            c.execute(
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
                " created_at) VALUES (?, 'ses_fw', 'owner', 'SENTINEL-reply q', 'evt_snap', ?)",
                (OWNER, STAMP),
            )

    def reach(hook: Callable[[], None] | None) -> ErasureReach:
        with world.store.db.reader() as conn:
            return reach_of_events(
                conn,
                ctx,
                lambda c: owner_chat_event_ids(c, ctx),
                extras=lambda c: ReachExtras(
                    turns=sweep_owner_turns(c, ctx, apply=False),
                    pages=sweep_profile_pages(c, ctx, apply=False),
                    answers=sweep_owner_answers(c, ctx, apply=False),
                ),
                after_first_select=hook,
            )

    plain = reach(None)
    seen = reach(arrive)
    assert retained_chat_events(world) == plain.count(ErasureStore.MESSAGES) + 1
    assert dict(seen.identities) == dict(plain.identities)
    assert dict(seen.kept) == dict(plain.kept)


# --- item 13: read-only, no manifest attached --------------------------------------------------


class _NoWriter:
    def transaction(self) -> Any:
        raise AssertionError("the dry run asked for the writer")

    def checkpoint(self) -> None:
        raise AssertionError("the dry run asked for the writer")


def test_the_dry_run_and_the_read_back_never_take_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 13: with the writer replaced by a stub that raises, both succeed; a store opened
    without a manifest still has none afterwards, and the preview says `at the next start`."""
    world = build_world(tmp_path / "w.db")
    reach = fp._forget_chat_reach(world.store, world.ctx)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(world.store.db, "writer", _NoWriter())
    preview = fp.preview_forget_chat(world.store, world.ctx)
    fp.preview_erase_chat(world.store, world.ctx, fp.ChatRef(ConnectionId(WA), CHAT_A))
    fp.preview_forget_note(
        world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_free"
    )
    fp.preview_forget_connection(world.store, world.ctx, ConnectionId(WA))
    with world.store.db.reader() as conn:
        back = read_back(conn, world.ctx, reach)
    assert back.left  # nothing was erased, so the identities are all still there
    assert world.store.deletion_manifest is None
    assert preview.manifest is fp.ManifestState.AT_NEXT_START
    assert "listed at the next start" in fp.render_preview(preview)


# --- item 14: counts only ----------------------------------------------------------------------

_LEAVES = (int, bool, datetime, Enum, type(None))


def _only_closed_values(value: object, path: str) -> None:
    if isinstance(value, _LEAVES):
        return
    if isinstance(value, dict):
        for k, v in value.items():
            _only_closed_values(k, f"{path}.key")
            _only_closed_values(v, f"{path}[{k}]")
        return
    if isinstance(value, tuple | list | frozenset):
        for v in value:
            _only_closed_values(v, path)
        return
    if dataclasses.is_dataclass(value):
        for f in dataclasses.fields(value):
            _only_closed_values(getattr(value, f.name), f"{path}.{f.name}")
        return
    raise AssertionError(f"{path} holds a {type(value).__name__}: {value!r}")


def test_no_text_reaches_a_preview_an_after_report_or_the_app_models(tmp_path: Path) -> None:
    """Item 14: the world's bodies, notes, digest lines, replies, task titles, handles and chat
    IDs carry a sentinel; none appears in any rendering, and the records hold no `str` read from
    the database."""
    world = world_with_manifest(tmp_path)
    preview = fp.preview_forget_chat(world.store, world.ctx)
    outcome = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    rendered = [
        fp.render_preview(preview),
        fp.render_outcome(outcome),
        json.dumps(fp.preview_parts(preview)),
        json.dumps(fp.preview_to_json(preview)),
    ]
    for text in rendered:
        assert "SENTINEL" not in text
        for word in ("evt_", "chat_fw", "owner_fw", "conn_fw", "5000", "john-cli"):
            assert word not in text
    _only_closed_values(preview, "preview")
    _only_closed_values(outcome, "outcome")
    for part in fp.preview_parts(preview):
        assert part["t"] == "fixed" and part["origin"] is None and part["altered"] is False


# --- item 15: typed failures -------------------------------------------------------------------


def test_a_store_that_cannot_be_read_is_source_unavailable_not_zeros(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 15: a reader that raises `OperationalError` gives `source_unavailable`, no preview."""
    world = build_world(tmp_path / "w.db")

    def broken() -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(world.store.db, "reader", broken)
    with pytest.raises(PaError) as caught:
        fp.preview_forget_chat(world.store, world.ctx)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_an_unknown_note_is_invalid_input_and_a_note_previews_at_confirm(tmp_path: Path) -> None:
    """Item 15: an unknown note keeps today's not-found failure; a note forget with no manifest
    previews `at_confirm`, and the runner leaves the manifest to `OwnerNotes.forget`."""
    world = build_world(tmp_path / "w.db")
    with pytest.raises(PaError) as caught:
        fp.preview_forget_note(
            world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_nope"
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    preview = fp.preview_forget_note(
        world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_a"
    )
    assert preview.manifest is fp.ManifestState.AT_CONFIRM
    assert fp.NotReached.SOURCE_MESSAGE in preview.not_reached
    assert world.store.deletion_manifest is None
    other = fp.preview_forget_note(
        world.store, world.other_ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_a_b"
    )
    assert other.count(ErasureStore.NOTES) == 1
    with pytest.raises(PaError):  # owner A cannot reach owner B's note
        fp.preview_forget_note(
            world.store, world.ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_a_b"
        )
    with pytest.raises(PaError):
        fp.preview_forget_note(
            world.store,
            world.ctx,
            OwnerNotes(world.store, VirtualClock(NOW)),
            "note_free_of_nobody",
        )


# --- item 16: the manifest predicate -----------------------------------------------------------


def test_the_preview_counts_exactly_the_lines_the_erasure_would_write(tmp_path: Path) -> None:
    """Item 16: identities absent, fully present and partly present (an `event_erased` line without
    its `object_erased` line): `would_append(event_items(...))` agrees with whether
    `record_event_erased` then appends, identity by identity, and the preview counts those."""
    world = world_with_manifest(tmp_path)
    manifest = world.store.deletion_manifest
    assert manifest is not None
    ctx = world.ctx
    chat = fp.ChatRef(ConnectionId(WA), CHAT_A)
    reach = fp._erase_chat_reach(world.store, ctx, chat)  # pyright: ignore[reportPrivateUsage]
    lines = list(reach.manifest_lines)
    assert len(lines) >= 4
    full, partial = lines[0], lines[1]
    manifest.record_event_erased(OWNER, full[0], full[1], full[2], NOW)
    manifest._append(  # pyright: ignore[reportPrivateUsage]
        [(EntryKind.EVENT_ERASED, manifest.event_digest(OWNER, *partial))], NOW
    )
    verdict = {line: manifest.would_append(manifest.event_items(OWNER, *line)) for line in lines}
    assert verdict[full] is False and verdict[partial] is True
    preview = fp.preview_erase_chat(world.store, ctx, chat)
    assert preview.count(ErasureStore.MANIFEST_LINES) == sum(verdict.values())
    # The real append agrees, identity by identity.
    for line in lines:
        assert manifest.record_event_erased(OWNER, *line, NOW) is verdict[line]


def test_a_terminal_erasure_lists_the_lines_at_the_next_open(tmp_path: Path) -> None:
    """Item 16: a store opened without the manifest erases and writes no line; reopening with the
    manifest (`reconcile_manifest`) lists them, as the preview said."""
    world = build_world(tmp_path / "w.db")
    chat = fp.ChatRef(ConnectionId(WA), CHAT_A)
    preview = fp.preview_erase_chat(world.store, world.ctx, chat)
    assert preview.manifest is fp.ManifestState.AT_NEXT_START
    fp.erase_chat_checked(world.store, world.ctx, chat)
    world.store.close()
    manifest = DeletionManifest(tmp_path / "late.manifest", KEY)
    reopened = open_store(tmp_path / "w.db", deletion_manifest=manifest)
    try:
        assert manifest.has_event_listed(OWNER, WA, "wa:a2", "1")
        assert not manifest.has_event_listed(OWNER, WA, "wa:b2", "1")
    finally:
        reopened.close()


# --- item 23: dates in the after-report --------------------------------------------------------


@pytest.mark.parametrize(
    ("utc", "day"),
    [
        (datetime(2026, 10, 24, 22, 30, tzinfo=UTC), "2026-10-25"),
        (datetime(2026, 10, 25, 0, 30, tzinfo=UTC), "2026-10-25"),
        (datetime(2026, 10, 25, 1, 30, tzinfo=UTC), "2026-10-25"),
        (datetime(2026, 10, 25, 23, 30, tzinfo=UTC), "2026-10-26"),
    ],
)
def test_the_after_report_names_the_day_in_brussels(
    tmp_path: Path, utc: datetime, day: str
) -> None:
    """Item 23: around the 25 Oct 2026 clock change the report's date is the Brussels date."""
    world = build_world(tmp_path / f"d{utc.hour}{utc.minute}.db")
    out = fp.forget_chat_checked(world.store, world.ctx, profile_of(world), clock=lambda: utc)
    assert f"Erased on {day}:" in fp.render_outcome(out)


def test_owner_profile_delegates_to_the_preview_and_the_checked_runner(tmp_path: Path) -> None:
    """`OwnerProfile` gains two thin methods so the transports that build it do not change."""
    world = build_world(tmp_path / "w.db")
    profile = profile_of(world)
    preview = profile.preview_forget_chat(world.ctx)
    direct = fp.preview_forget_chat(world.store, world.ctx)
    assert dict(preview.counts) == dict(direct.counts) and preview.kept == direct.kept
    outcome = profile.forget_chat_checked(world.ctx)
    assert outcome.complete and outcome.preview.count(ErasureStore.MESSAGES) == 4


def test_the_held_seam_is_named_in_the_preview_and_counts_only_what_it_returns(
    tmp_path: Path,
) -> None:
    """AD-38 S12: until H1b passes a seam the preview names the held confirmations and counts
    nothing; with one, the count is shown."""
    world = build_world(tmp_path / "w.db")
    none = fp.preview_forget_chat(world.store, world.ctx)
    assert none.held_confirmations == 0 and fp.NotReached.HELD_CONFIRMATIONS in none.not_reached
    seen: list[fp.ErasureScope] = []

    def held(scope: fp.ErasureScope) -> int:
        seen.append(scope)
        return 3

    some = fp.preview_forget_chat(world.store, world.ctx, held=held)
    assert some.held_confirmations == 3 and seen[0].kind is fp.ScopeKind.CHAT
    assert "app confirmations (3)" in fp.render_preview(some)


def test_every_statement_of_the_dry_run_and_the_read_back_names_the_owner(tmp_path: Path) -> None:
    """Design 3: every select binds `ctx.owner_id`. The traced statements carry the bound values,
    so each one (but the transaction control) must contain the owner's ID."""
    world = build_world(tmp_path / "w.db")
    ctx = world.ctx
    seen: list[str] = []
    real = world.store.db.reader

    def traced() -> Any:
        manager = real()
        conn = manager.__enter__()
        conn.set_trace_callback(seen.append)

        class _Wrapper:
            def __enter__(self) -> sqlite3.Connection:
                return conn

            def __exit__(self, *exc: Any) -> None:
                manager.__exit__(*exc)

        return _Wrapper()

    world.store.db.reader = traced  # type: ignore[method-assign]  # a test-only tracing reader
    try:
        reach = fp._forget_chat_reach(world.store, ctx)  # pyright: ignore[reportPrivateUsage]
        fp.preview_erase_chat(world.store, ctx, fp.ChatRef(ConnectionId(WA), CHAT_A))
        fp.preview_forget_note(
            world.store, ctx, OwnerNotes(world.store, VirtualClock(NOW)), "note_free"
        )
        fp.preview_forget_connection(world.store, ctx, ConnectionId(WA))
        with world.store.db.reader() as conn:
            read_back(conn, ctx, reach)
    finally:
        world.store.db.reader = real  # type: ignore[method-assign]
    work = [s for s in seen if s.split()[0].upper() not in {"BEGIN", "COMMIT", "ROLLBACK"}]
    assert len(work) > 100
    stray = [s[:120] for s in work if f"'{OWNER}'" not in s]
    assert not stray, stray[:3]


# --- review fixes -----------------------------------------------------------------------------


def test_without_a_read_back_the_report_says_so_and_prints_no_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1: when the read-back did not run, nothing is claimed: no count, no "erased", and
    `erased_messages` is `None`, even though the rows really are gone."""
    world = build_world(tmp_path / "w.db")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(fp, "read_back", broken)
    outcome = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert retained_chat_events(world) == 0
    assert outcome.read_back is None and outcome.erased_messages is None
    assert not outcome.complete and outcome.failure is ErrorCategory.SOURCE_UNAVAILABLE
    text = fp.render_outcome(outcome)
    assert text.startswith("Could not check afterwards (source_unavailable)")
    assert "messages" not in text and "Erased on" not in text and " of " not in text
    assert fp.AGAIN_CHAT in text


def test_a_note_report_never_prints_message_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1: a note forget that fails with `stale_revision` says the note is still stored, not
    "0 of 0 messages"; a successful one says "Forgot 1 note"."""
    world = build_world(tmp_path / "w.db")
    notes = notes_of(world)

    def stale(self: OwnerNotes, ctx: Any, note_id: str, *, turn_id: str) -> Any:
        raise PaError(ErrorCategory.STALE_REVISION, "the note changed; try again")

    with monkeypatch.context() as patch:
        patch.setattr(OwnerNotes, "forget", stale)
        failed = fp.forget_note_checked(world.store, world.ctx, notes, "note_free", turn_id="t")
    assert failed.failure is ErrorCategory.STALE_REVISION and failed.erased_messages is None
    text = fp.render_outcome(failed)
    assert text.startswith("Not finished (stale_revision): 1 note still stored")
    assert "messages" not in text
    done = fp.forget_note_checked(world.store, world.ctx, notes, "note_free", turn_id="t")
    done_text = fp.render_outcome(done)
    assert done_text.startswith("Forgot 1 note on ") and "of 0" not in done_text
    assert done.erased_messages is None


def test_the_erasure_runs_again_even_when_the_second_preview_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 3: a first run fails after the erasure; the second run's reach is empty, yet the
    erasure and its WAL scrub (`checkpoint`) still run."""
    world = build_world(tmp_path / "w.db")
    real = OwnerProfile.forget_chat
    calls: list[int] = []

    def fail_after(self: OwnerProfile, ctx: Any) -> int:
        done = real(self, ctx)
        calls.append(done)
        if len(calls) == 1:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the store went away")
        return done

    monkeypatch.setattr(OwnerProfile, "forget_chat", fail_after)
    first = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert first.failure is ErrorCategory.SOURCE_UNAVAILABLE
    checkpoints: list[int] = []
    writer = world.store.db.writer
    real_checkpoint = writer.checkpoint
    monkeypatch.setattr(writer, "checkpoint", lambda: (checkpoints.append(1), real_checkpoint())[1])
    second = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert second.preview.empty and len(calls) == 2 and checkpoints
    assert second.failure is None and second.complete


def test_an_unreadable_manifest_does_not_stop_a_forget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 4: the preview treats an unreadable record as "at the next start" and the erasure
    still runs (erase first, record after, reconcile repairs)."""
    world = world_with_manifest(tmp_path)
    manifest = world.store.deletion_manifest
    assert manifest is not None

    def unreadable(items: Any) -> bool:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the manifest cannot be read")

    monkeypatch.setattr(manifest, "would_append", unreadable)
    preview = fp.preview_forget_chat(world.store, world.ctx)
    assert preview.manifest is fp.ManifestState.AT_NEXT_START
    assert ErasureStore.MANIFEST_LINES not in preview.counts
    note = fp.preview_forget_note(world.store, world.ctx, notes_of(world), "note_free")
    assert ErasureStore.MANIFEST_LINES not in note.counts
    outcome = fp.forget_chat_checked(world.store, world.ctx, profile_of(world))
    assert retained_chat_events(world) == 0 and outcome.complete


class _Marks:
    """A dict-backed stand-in for the keyring that holds the manifest's high-water mark."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value


def test_a_preview_never_writes_the_manifest_high_water_mark(tmp_path: Path) -> None:
    """Review 4: `would_append` is a pure read. An install without a mark would get one from any
    refresh (the backfill); the preview must not be that refresh. The control shows the backfill
    does happen on a plain refresh, so the test is not vacuous."""
    marks = _Marks()
    manifest = DeletionManifest(tmp_path / "m.manifest", KEY, mark_store=marks)  # type: ignore[arg-type]  # a fake keyring
    manifest.record_event_erased(OWNER, WA, "wa:a1", "1", NOW)
    assert marks.values
    marks.values.clear()  # an install made before the mark existed
    manifest._size = -1  # pyright: ignore[reportPrivateUsage]  # force the next refresh to reload
    items = manifest.event_items(OWNER, WA, "wa:zz", "1")
    assert manifest.would_append(items) is True
    assert marks.values == {}
    manifest._size = -1  # pyright: ignore[reportPrivateUsage]
    manifest._refresh()  # pyright: ignore[reportPrivateUsage]
    assert marks.values  # control: a plain refresh backfills the mark


def test_personal_mode_without_a_manifest_refuses_a_note_forget_and_changes_nothing(
    tmp_path: Path,
) -> None:
    """Review 8: personal data is never forgotten without the deletion record. The runner keeps the
    memory view's `_NO_MANIFEST` rule: a typed refusal, every row unchanged."""
    world = build_world(tmp_path / "w.db")
    personal = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)  # type: ignore[arg-type]  # the world's owner ID is a plain str
    before = snapshot(world.store, OWNER)
    with pytest.raises(PaError) as caught:
        fp.forget_note_checked(world.store, personal, notes_of(world), "note_free", turn_id="t")
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "nothing was forgotten" in caught.value.failure.message
    assert snapshot(world.store, OWNER) == before


def test_notes_from_another_store_and_a_non_owner_channel_are_refused(tmp_path: Path) -> None:
    """Review 10: a preview read from one store must not be followed by a forget in another, and
    the module-level functions require an owner channel."""
    world = build_world(tmp_path / "w.db")
    other = build_world(tmp_path / "other.db")
    foreign = OwnerNotes(other.store, VirtualClock(NOW))
    with pytest.raises(PaError) as caught:
        fp.preview_forget_note(world.store, world.ctx, foreign, "note_free")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        fp.forget_note_checked(world.store, world.ctx, foreign, "note_free", turn_id="t")
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)  # type: ignore[arg-type]  # a plain str ID
    for call in (
        lambda: fp.preview_forget_chat(world.store, worker),
        lambda: fp.preview_erase_chat(world.store, worker, fp.ChatRef(ConnectionId(WA), CHAT_A)),
        lambda: fp.preview_forget_connection(world.store, worker, ConnectionId(WA)),
        lambda: fp.preview_forget_note(world.store, worker, notes_of(world), "note_free"),
        lambda: fp.forget_chat_checked(world.store, worker, profile_of(world)),
        lambda: fp.erase_chat_checked(world.store, worker, fp.ChatRef(ConnectionId(WA), CHAT_A)),
    ):
        with pytest.raises(PaError) as denied:
            call()
        assert denied.value.category is ErrorCategory.PERMISSION_DENIED


def _preview_of(name: str, world: World) -> fp.ErasurePreview:
    ctx = world.ctx
    if name == "forget_chat":
        return fp.preview_forget_chat(world.store, ctx)
    if name == "erase_chat_a":
        return fp.preview_erase_chat(world.store, ctx, fp.ChatRef(ConnectionId(WA), CHAT_A))
    if name == "forget_note":
        return fp.preview_forget_note(world.store, ctx, notes_of(world), "note_free")
    return fp.preview_forget_connection(world.store, ctx, ConnectionId(WA))


def test_every_scope_renders_without_text_in_its_preview_and_outcome(tmp_path: Path) -> None:
    """Review 12 (item 14): render and scan the preview and the outcome of all four scopes."""
    from tests.integration.test_forget_preview_world import SCOPES, run_scope

    for scope in SCOPES:
        world = build_world(tmp_path / f"{scope.name}.db")
        preview = _preview_of(scope.name, world)
        assert not preview.empty
        reach = scope.reach(world)
        run_scope(world, scope)
        with world.store.db.reader() as conn:
            back = read_back(conn, world.ctx, reach)
        outcome = fp.ForgetOutcome(preview, back, None, NOW)
        for text in (
            fp.render_preview(preview),
            fp.render_outcome(outcome),
            json.dumps(fp.preview_parts(preview)),
            json.dumps(fp.preview_to_json(preview)),
        ):
            assert "SENTINEL" not in text, scope.name
            for word in ("evt_", "chat_fw", "owner_fw", "conn_fw", "note_free", "5000"):
                assert word not in text, (scope.name, word)
        _only_closed_values(preview, scope.name)
        _only_closed_values(outcome, scope.name)


def test_a_too_long_report_line_refuses_before_any_row_changes(tmp_path: Path) -> None:
    """Review 4: `render_outcome` runs after the erasure, so a caller's line that cannot fit is
    refused up front with `invalid_input`, every row unchanged, in the previews and the runners."""
    world = build_world(tmp_path / "w.db")
    before = snapshot(world.store, OWNER)
    long = "z" * 2000
    chat = fp.ChatRef(ConnectionId(WA), CHAT_A)
    calls = (
        lambda: fp.forget_chat_checked(world.store, world.ctx, profile_of(world), again=long),
        lambda: fp.forget_chat_checked(world.store, world.ctx, profile_of(world), confirm=long),
        lambda: fp.erase_chat_checked(world.store, world.ctx, chat, again=long),
        lambda: fp.forget_note_checked(
            world.store, world.ctx, notes_of(world), "note_free", turn_id="t", again=long
        ),
        lambda: fp.preview_forget_chat(world.store, world.ctx, confirm=long),
        lambda: fp.preview_erase_chat(world.store, world.ctx, chat, confirm=long),
        lambda: fp.preview_forget_note(
            world.store, world.ctx, notes_of(world), "note_free", confirm=long
        ),
        lambda: fp.preview_forget_connection(
            world.store, world.ctx, ConnectionId(WA), confirm=long
        ),
    )
    for call in calls:
        with pytest.raises(PaError) as caught:
            call()
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert snapshot(world.store, OWNER) == before
