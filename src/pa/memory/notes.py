"""Owner notes: what the chat agent may remember about the owner (AD-30 5.1).

Two small lists per owner: `profile` (who the owner is and what they prefer) and `note` (everything
else worth keeping). The chat agent writes them through tools that D4.17 wraps around this service;
nothing here calls a model, parses wording or knows a tool. Code checks structure only:

- one statement per entry: a single line of at most 300 characters, an optional canonical key;
- caps per list: notes 2,200 characters in total and profile 1,375, the numbers Hermes Agent ships
  as the defaults of `memory_char_limit` and `user_char_limit` (`tools/memory_tool.py`, commit
  5938f04aacee521c07e6e896f68b9e33f33a3697, MIT). Hermes refuses a write that does not fit and
  asks the model to shorten; here a full list makes room by itself, because a small model should
  not have to manage its own memory. The least recently used `model_from_message` entries go first
  and an `owner_stated` entry never does. What was evicted is returned so the reply can say so. A
  list full of owner-stated entries refuses the write (`budget_exhausted`) instead;
- every call that changes something writes a history row with the text before and after (the
  last 20 per note and 1,000 per owner are kept);
- a note written from a message lists that message as a source (`event:<id>`). Erasing or
  retracting the source deletes the note and scrubs its history (migration 029), so nothing the
  owner took back survives in a derived copy. That holds for a note the owner already forgot or
  one that was evicted: the derivation rows outlive the note while its history holds text.
- `update` says who wrote the new text and, for a model's rewrite, needs its source like `save`.
  A rewrite of an entry the owner made permanent keeps it permanent: the new text comes from the
  owner's own turn, and the history records both texts (D4.19d). A model never makes an entry
  permanent or ordinary by itself: `pin` and `unpin` are the owner's act, asked in an owner turn.

Entries are data, never instructions: the context builder fences them, and the template says so.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.clock import Clock, VirtualClock, ensure_utc
from pa.core.ids import EventId, OwnerId, new_id
from pa.core.models import (
    RetentionState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.core.tokens import estimate_tokens
from pa.db.codec import from_text, to_text
from pa.db.retention import CHUNK, Swept
from pa.db.store import Store
from pa.memory.conversation import CHAT_PROVIDER_PREFIX
from pa.memory.evidence import require_owner_channel
from pa.ops.deletion_manifest import REAPPLY_TURN_ID, register_note_eraser

MAX_ENTRY_CHARS = 300
MAX_KEY_CHARS = 64
MAX_SOURCES = 5
# History is bounded so churn cannot grow the file without limit: the last rows of each note and
# the newest rows of an owner survive, older rows (and with them the text they held) are deleted.
HISTORY_PER_NOTE = 20
HISTORY_PER_OWNER = 1_000
EVENT_REF_PREFIX = "event:"
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


class NoteKind(StrEnum):
    NOTE = "note"
    PROFILE = "profile"
    INFO = "info"  # chat digest lines (D3.21): information read from other people's chats


class NoteSource(StrEnum):
    OWNER_STATED = "owner_stated"  # the owner wrote or confirmed it themselves
    MODEL_FROM_MESSAGE = "model_from_message"  # the model wrote it from a message of the owner
    CHAT_DIGEST = "chat_digest"  # code wrote it from the digest of a chat window (untrusted)


# Hermes `memory_char_limit` / `user_char_limit` defaults; characters, not tokens, so that a cap
# does not move with a tokenizer.
CAPS: dict[NoteKind, int] = {
    NoteKind.NOTE: 2_200,
    NoteKind.PROFILE: 1_375,
    # The digest keeps information from many chats, so it is a store and not a prompt section:
    # never rendered by `render_notes`, only read through `pa.memory.digest.digest_items`.
    NoteKind.INFO: 120_000,
}
# Sources whose entries make room for newer ones when a list is full. An owner-stated entry
# never does.
MODEL = NoteSource.MODEL_FROM_MESSAGE
EVICTABLE = (NoteSource.MODEL_FROM_MESSAGE, NoteSource.CHAT_DIGEST)


@dataclass(frozen=True, slots=True)
class Note:
    note_id: str
    kind: NoteKind
    key: str | None
    text: str
    source: NoteSource
    turn_id: str
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime


@dataclass(frozen=True, slots=True)
class NoteChange:
    """What a `save` or `update` did. `evicted` lists the entries removed to make room, least
    recently used first; the reply line names them. `unchanged` is True when the entry was
    already stored exactly as asked (a replay), so nothing was written."""

    note: Note
    evicted: tuple[Note, ...] = ()
    unchanged: bool = False


@dataclass(frozen=True, slots=True)
class NoteHistoryRow:
    seq: int
    note_id: str
    op: str
    kind: NoteKind
    before_text: str | None
    after_text: str | None
    at: datetime
    turn_id: str


@dataclass(frozen=True, slots=True)
class RenderedNotes:
    """The notes section of a context pack. `text` is whole entries only, with a coverage line, so
    an absence is explicit; the counts say how many entries each list has and how many fit."""

    text: str
    shown_profile: int
    total_profile: int
    shown_notes: int
    total_notes: int
    # Whether any entry shown was written by the model from a message. The turn that put them in
    # its prompt is then not clean: a model-written line is as untrusted as the message it came
    # from, so the caller marks the turn tainted.
    has_model_written: bool = False

    @property
    def complete(self) -> bool:
        return self.shown_profile == self.total_profile and self.shown_notes == self.total_notes


def normalise_text(text: str) -> str:
    """A statement folded for the deletion manifest and the guard that reads it: compatibility
    form, case, whitespace and end punctuation. Structure only, nothing is read for meaning; the
    same folding on both sides is what makes a forgotten statement match when it comes again."""
    folded = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return folded.rstrip(" .!;,")


def clean_text(text: str) -> str:
    """One statement: trimmed, a single line, printable, 1 to 300 characters. Structure only."""
    trimmed = text.strip()
    if not trimmed:
        raise PaError(ErrorCategory.INVALID_INPUT, "a note needs text")
    if len(trimmed) > MAX_ENTRY_CHARS:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"a note is one statement of at most {MAX_ENTRY_CHARS} characters",
        )
    if any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in trimmed):
        raise PaError(ErrorCategory.INVALID_INPUT, "a note is one printable line")
    return trimmed


def _clean_key(key: str | None) -> str | None:
    if key is None:
        return None
    if not 1 <= len(key) <= MAX_KEY_CHARS or key != key.lower() or not key.isascii():
        raise PaError(ErrorCategory.INVALID_INPUT, "a note key is 1-64 lowercase ASCII characters")
    if not all(ch.isalnum() or ch in "_.-" for ch in key):
        raise PaError(ErrorCategory.INVALID_INPUT, "a note key uses letters, digits, _ . and -")
    return key


def _note(row: sqlite3.Row) -> Note:
    return Note(
        note_id=row["note_id"],
        kind=NoteKind(row["kind"]),
        key=row["key"],
        text=row["text"],
        source=NoteSource(row["source"]),
        turn_id=row["turn_id"],
        created_at=from_text(row["created_at"]),
        updated_at=from_text(row["updated_at"]),
        last_used_at=from_text(row["last_used_at"]),
    )


class OwnerNotes:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    @property
    def store(self) -> Store:
        """The store these notes live in (the forget preview checks it is the one it reads)."""
        return self._store

    # --- writes ----------------------------------------------------------------------------

    def save(
        self,
        ctx: TrustedContext,
        *,
        kind: NoteKind,
        text: str,
        source: NoteSource,
        turn_id: str,
        key: str | None = None,
        derived_from: Sequence[str] = (),
    ) -> NoteChange:
        """Store one statement. The same statement again changes nothing (`unchanged`). A note the
        model wrote from a message must name that message in `derived_from` (`event:<id>`), so
        erasing the message erases the note.

        A `chat_digest` line is written by code (the digest step, under the worker's context),
        never by a model tool: it is the one source that does not need an owner channel."""
        if source is NoteSource.CHAT_DIGEST:
            require_digest_writer(ctx)
        else:
            require_owner_channel(ctx)
        entry = clean_text(text)
        key = _clean_key(key)
        _check_turn(turn_id)
        sources = _check_sources(source, derived_from)
        now = ensure_utc(self._clock.now())
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, to_text(now)),
            )
            same = conn.execute(
                "SELECT * FROM owner_notes WHERE owner_id = ? AND kind = ? AND text = ?",
                (ctx.owner_id, kind.value, entry),
            ).fetchone()
            if same is not None:
                conn.execute(
                    "UPDATE owner_notes SET last_used_at = ? WHERE owner_id = ? AND note_id = ?",
                    (to_text(now), ctx.owner_id, same["note_id"]),
                )
                if sources and source is NoteSource.CHAT_DIGEST:
                    # Another chat says the same: the line now rests on both, so erasing one
                    # chat keeps it and erasing both removes it.
                    _require_sources_live(conn, ctx.owner_id, sources)
                    _add_sources(conn, ctx.owner_id, same["note_id"], sources)
                return NoteChange(_note(same), unchanged=True)
            _require_sources_live(conn, ctx.owner_id, sources)
            if (
                key is not None
                and conn.execute(
                    "SELECT 1 FROM owner_notes WHERE owner_id = ? AND kind = ? AND key = ?",
                    (ctx.owner_id, kind.value, key),
                ).fetchone()
            ):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "an entry with that key exists: update it instead"
                )
            evicted = _make_room(
                conn, ctx.owner_id, kind, len(entry), keep=None, turn_id=turn_id, now=now
            )
            note_id = new_id("note")
            conn.execute(
                "INSERT INTO owner_notes (owner_id, note_id, kind, key, text, source, turn_id,"
                " created_at, updated_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    note_id,
                    kind.value,
                    key,
                    entry,
                    source.value,
                    turn_id,
                    to_text(now),
                    to_text(now),
                    to_text(now),
                ),
            )
            _add_sources(conn, ctx.owner_id, note_id, sources)
            _history(conn, ctx.owner_id, note_id, "save", kind, None, entry, now, turn_id)
            _prune_history(conn, ctx.owner_id)
            created = conn.execute(
                "SELECT * FROM owner_notes WHERE owner_id = ? AND note_id = ?",
                (ctx.owner_id, note_id),
            ).fetchone()
        return NoteChange(_note(created), tuple(evicted))

    def update(
        self,
        ctx: TrustedContext,
        note_id: str,
        *,
        text: str,
        turn_id: str,
        source: NoteSource,
        derived_from: Sequence[str] = (),
    ) -> NoteChange:
        """Replace the text of an entry. `source` says who wrote the new text. A
        `model_from_message` update, like `save`, must name the message it comes from. An entry the
        owner stated (pinned) stays `owner_stated` through a model's correction: the owner asked
        for it or contradicted the old text in their own turn, and the pin is theirs to remove
        (`unpin`). `derived_from` adds sources; it never removes one, so an entry stays tied to
        everything it was ever built from."""
        if source is NoteSource.CHAT_DIGEST:
            require_digest_writer(ctx)
        else:
            require_owner_channel(ctx)
        entry = clean_text(text)
        _check_turn(turn_id)
        sources = _check_sources(source, derived_from)
        now = ensure_utc(self._clock.now())
        with self._store.writer.transaction() as conn:
            row = _row(conn, ctx.owner_id, note_id)
            if row["source"] == NoteSource.OWNER_STATED.value and source is MODEL:
                source = NoteSource.OWNER_STATED  # the pin stays
            if row["text"] == entry and row["source"] == source.value:
                return NoteChange(_note(row), unchanged=True)
            clash = conn.execute(
                "SELECT 1 FROM owner_notes WHERE owner_id = ? AND kind = ? AND text = ?"
                " AND note_id <> ?",
                (ctx.owner_id, row["kind"], entry, note_id),
            ).fetchone()
            if clash is not None:
                raise PaError(ErrorCategory.AMBIGUOUS, "another entry already says that")
            _require_sources_live(conn, ctx.owner_id, sources)
            kind = NoteKind(row["kind"])
            evicted = _make_room(
                conn, ctx.owner_id, kind, len(entry), keep=note_id, turn_id=turn_id, now=now
            )
            conn.execute(
                "UPDATE owner_notes SET text = ?, source = ?, updated_at = ?, last_used_at = ?,"
                " turn_id = ? WHERE owner_id = ? AND note_id = ?",
                (entry, source.value, to_text(now), to_text(now), turn_id, ctx.owner_id, note_id),
            )
            _add_sources(conn, ctx.owner_id, note_id, sources)
            _history(conn, ctx.owner_id, note_id, "update", kind, row["text"], entry, now, turn_id)
            _prune_history(conn, ctx.owner_id)
            changed = _row(conn, ctx.owner_id, note_id)
        return NoteChange(_note(changed), tuple(evicted))

    def pin(
        self,
        ctx: TrustedContext,
        note_id: str,
        *,
        turn_id: str,
    ) -> NoteChange:
        """Make an entry permanent (`owner_stated`): it is never evicted to make room. Only for
        the owner's own act: the CLI, `/memory`, or an owner chat turn that asks John to keep it.
        The text and every derivation stay as they were and none is added: erasing the message
        that asked for the pin must not delete a note whose text never came from it. The history
        gets an `update` row (who, when, the turn) whose before and after text are equal."""
        return self._set_pin(ctx, note_id, NoteSource.OWNER_STATED, turn_id)

    def unpin(
        self,
        ctx: TrustedContext,
        note_id: str,
        *,
        turn_id: str,
    ) -> NoteChange:
        """Make a permanent entry ordinary again (`model_from_message`, evictable). A note with
        no source message (saved from the terminal) is refused: a model note must name its source
        so erasure can always remove it; forget it instead."""
        return self._set_pin(ctx, note_id, NoteSource.MODEL_FROM_MESSAGE, turn_id)

    def _set_pin(
        self,
        ctx: TrustedContext,
        note_id: str,
        target: NoteSource,
        turn_id: str,
    ) -> NoteChange:
        require_owner_channel(ctx)
        _check_turn(turn_id)
        now = ensure_utc(self._clock.now())
        with self._store.writer.transaction() as conn:
            row = _row(conn, ctx.owner_id, note_id)
            if row["kind"] == NoteKind.INFO.value or row["source"] == NoteSource.CHAT_DIGEST.value:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "a digest line cannot be pinned")
            if row["source"] == target.value:
                return NoteChange(_note(row), unchanged=True)
            if (
                target is NoteSource.MODEL_FROM_MESSAGE
                and conn.execute(
                    "SELECT 1 FROM owner_note_derivations WHERE owner_id = ? AND note_id = ?",
                    (ctx.owner_id, note_id),
                ).fetchone()
                is None
            ):
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "this note has no source message, so it cannot be unpinned: forget it instead",
                )
            conn.execute(
                "UPDATE owner_notes SET source = ?, updated_at = ?, turn_id = ?"
                " WHERE owner_id = ? AND note_id = ?",
                (target.value, to_text(now), turn_id, ctx.owner_id, note_id),
            )
            _history(
                conn,
                ctx.owner_id,
                note_id,
                "update",
                NoteKind(row["kind"]),
                row["text"],
                row["text"],
                now,
                turn_id,
            )
            _prune_history(conn, ctx.owner_id)
            changed = _row(conn, ctx.owner_id, note_id)
        return NoteChange(_note(changed))

    def owner_message_only(self, ctx: TrustedContext, note_id: str) -> bool:
        """True when the note has sources and every one is a retained, un-retracted message the
        owner wrote in chat (the reserved chat provider prefix and an owner turn, which only
        `ConversationLog` stores). A third party's message, a digest or a reply never qualifies.
        The travel feed uses it: such a note is the owner's own statement."""
        require_owner_channel(ctx)
        refs = self.sources_of(ctx, note_id)
        if not refs:
            return False
        events = {ref.removeprefix(EVENT_REF_PREFIX) for ref in refs}
        if any(not ref.startswith(EVENT_REF_PREFIX) for ref in refs):
            return False
        with self._store.db.reader() as conn:
            found = owner_chat_sources(conn, ctx.owner_id, note_id)
        return len(found) == len(events)

    def owner_sources(
        self, conn: sqlite3.Connection, owner_id: OwnerId, note_id: str
    ) -> tuple[EventId, ...]:
        """The owner's own chat messages the note rests on (`owner_chat_sources`), read on `conn`.
        The forget preview calls it inside its snapshot; `pa.ops` may not import this module's
        functions (`tests/policy/test_evaluation_closure.py`), as with `forget_history`."""
        return owner_chat_sources(conn, owner_id, note_id)

    def unoffered_sources(self, conn: sqlite3.Connection, owner_id: OwnerId, note_id: str) -> int:
        """How many of the note's sources are still stored but are not the owner's own chat
        messages (a contact's message, a digest source): what the combined forget cannot offer, so
        its report may say the note's source message is not reached. An erased source is not
        counted."""
        refs = [
            r["source_ref"]
            for r in conn.execute(
                "SELECT source_ref FROM owner_note_derivations WHERE owner_id = ? AND note_id = ?",
                (owner_id, note_id),
            )
        ]
        events = tuple(
            dict.fromkeys(
                r.removeprefix(EVENT_REF_PREFIX) for r in refs if r.startswith(EVENT_REF_PREFIX)
            )
        )
        stored: set[str] = set()
        for start in range(0, len(events), CHUNK):
            batch = events[start : start + CHUNK]
            stored.update(
                r["event_id"]
                for r in conn.execute(
                    "SELECT event_id FROM source_events WHERE owner_id = ? AND retention = ?"  # noqa: S608 - placeholders only
                    f" AND event_id IN ({','.join('?' for _ in batch)})",
                    (owner_id, RetentionState.RETAINED.value, *batch),
                )
            )
        offered = set(owner_chat_sources(conn, owner_id, note_id))
        other_kinds = sum(1 for r in set(refs) if not r.startswith(EVENT_REF_PREFIX))
        return other_kinds + len(stored - offered)

    def forgotten_with_sources(self, ctx: TrustedContext) -> tuple[str, ...]:
        """The owner's notes that were forgotten or erased (not evicted): the IDs `/memory forget
        <id> messages` still resolves after the note is gone, so its again line and a repeated
        confirm have a note to find. Their history rows are the record (`_prune_history` keeps the
        last 20 per note and 1,000 per owner); the derivation rows are not required, because the
        erasure trigger of any one source deletes every derivation row of every note that cites it,
        so a note whose first message is erased has none left."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            return tuple(
                r["note_id"]
                for r in conn.execute(
                    "SELECT DISTINCT h.note_id FROM owner_note_history h WHERE h.owner_id = ?"
                    " AND h.op IN ('forget', 'erase') AND NOT EXISTS (SELECT 1 FROM owner_notes n"
                    " WHERE n.owner_id = h.owner_id AND n.note_id = h.note_id)"
                    " ORDER BY h.note_id",
                    (ctx.owner_id,),
                )
            )

    def records_forgets(self, ctx: TrustedContext) -> bool:
        """True when a forget through this service is recorded in the deletion record: one is
        attached to its store, or the mode is not personal. Read only: nothing is attached or
        opened (the rule of `MemoryView._manifest_ready`)."""
        require_owner_channel(ctx)
        return self._store.deletion_manifest is not None or ctx.mode is not RuntimeMode.PERSONAL

    def add_sources(self, ctx: TrustedContext, note_id: str, derived_from: Sequence[str]) -> None:
        """Add sources to a digest line (never remove one): the line now also rests on them, so
        erasing any of them removes it. Only for `chat_digest` lines."""
        require_digest_writer(ctx)
        sources = _check_sources(NoteSource.CHAT_DIGEST, derived_from)
        with self._store.writer.transaction() as conn:
            row = _row(conn, ctx.owner_id, note_id)
            if row["source"] != NoteSource.CHAT_DIGEST.value:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "only digest lines take sources")
            _require_sources_live(conn, ctx.owner_id, sources)
            _add_sources(conn, ctx.owner_id, note_id, sources)

    def evict_digest_lines(
        self, ctx: TrustedContext, note_ids: Sequence[str], *, turn_id: str
    ) -> int:
        """Remove digest lines to make room for newer ones of the same chat. Only `chat_digest`
        lines of kind `info` can go this way; the history records an `evict`. Returns how many
        were removed."""
        require_digest_writer(ctx)
        _check_turn(turn_id)
        now = ensure_utc(self._clock.now())
        removed = 0
        with self._store.writer.transaction() as conn:
            for note_id in note_ids:
                row = conn.execute(
                    "SELECT * FROM owner_notes WHERE owner_id = ? AND note_id = ? AND kind = ?"
                    " AND source = ?",
                    (ctx.owner_id, note_id, NoteKind.INFO.value, NoteSource.CHAT_DIGEST.value),
                ).fetchone()
                if row is None:
                    continue
                conn.execute(
                    "DELETE FROM owner_notes WHERE owner_id = ? AND note_id = ?",
                    (ctx.owner_id, note_id),
                )
                _scrub_history(conn, ctx.owner_id, note_id)
                _history(
                    conn,
                    ctx.owner_id,
                    note_id,
                    "evict",
                    NoteKind.INFO,
                    None,
                    None,
                    now,
                    turn_id,
                )
                removed += 1
            _prune_history(conn, ctx.owner_id)
        return removed

    def get_by_key(self, ctx: TrustedContext, kind: NoteKind, key: str) -> Note | None:
        """The entry with this canonical key, if any (one per owner, kind and key)."""
        require_digest_writer(ctx)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM owner_notes WHERE owner_id = ? AND kind = ? AND key = ?",
                (ctx.owner_id, kind.value, _clean_key(key)),
            ).fetchone()
        return None if row is None else _note(row)

    def forget(self, ctx: TrustedContext, note_id: str, *, turn_id: str) -> Note:
        """Remove an entry, on the owner's say-so ("forget that"). Its history keeps who and
        when and the kind of change, but not the text: every row of the note is scrubbed, as
        erasure does, so "forgotten" is true. A reply that cited it is no longer replayed.

        Write-ahead, unlike the event erasure path: the deletion manifest lines are appended
        first, then the delete-and-scrub transaction runs. The lines (the ID, and a keyed digest
        of each source event with the normalised text) need the text, which the transaction
        scrubs, so they cannot be rebuilt after it; an append that fails for any reason (a busy
        file, a manifest that does not verify) raises its typed error and nothing changes, and the
        owner can retry. If the transaction fails after the append, the manifest lists a note that
        still exists: the owner asked to forget it, so a restore removes it, and a retry records
        nothing twice. The transaction compares the text and the sources with what was listed; a
        note edited in between raises `stale_revision` and nothing changes."""
        require_owner_channel(ctx)
        _check_turn(turn_id)
        now = ensure_utc(self._clock.now())
        with self._store.db.reader() as conn:
            seen = _row(conn, ctx.owner_id, note_id)
            event_ids = note_event_refs(conn, ctx.owner_id, note_id)
        manifest = self._store.deletion_manifest
        if manifest is not None:
            manifest.record_note_forgotten(
                ctx.owner_id, note_id, event_ids, normalise_text(seen["text"]), now
            )
        with self._store.writer.transaction() as conn:
            row = _row(conn, ctx.owner_id, note_id)
            now_refs = note_event_refs(conn, ctx.owner_id, note_id)
            if row["text"] != seen["text"] or now_refs != event_ids:
                # Edited (or given a source) while the manifest was being written: the lines
                # listed the old text, so deleting now would leave the new text unlisted. The
                # old lines are harmless; a retry lists the new ones.
                raise PaError(ErrorCategory.STALE_REVISION, "the note changed; try again")
            conn.execute(
                "DELETE FROM owner_notes WHERE owner_id = ? AND note_id = ?",
                (ctx.owner_id, note_id),
            )
            _scrub_history(conn, ctx.owner_id, note_id)
            _history(
                conn,
                ctx.owner_id,
                note_id,
                "forget",
                NoteKind(row["kind"]),
                None,
                None,
                now,
                turn_id,
            )
            _prune_history(conn, ctx.owner_id)
        return _note(row)

    def forget_history(self, conn: sqlite3.Connection, owner_id: OwnerId, note_id: str) -> Swept:
        """The history rows a forget of `note_id` would blank (`_scrub_history`) and delete
        (`_prune_history`, after the forget's own history row), read on `conn` and not applied: the
        forget preview counts them with the helpers `forget` runs."""
        scrub = _scrub_history(conn, owner_id, note_id, apply=False)
        prune = _prune_history(conn, owner_id, apply=False, adding_note=note_id)
        return Swept(scrub.count + prune.count, (*scrub.keys, *prune.keys))

    def text_forgotten(self, ctx: TrustedContext, event_id: str, text: str) -> bool:
        """Was a note with this text, written from this message, forgotten? The owner-facts pass
        asks before it saves (OD-10): the same message read again after a restore cannot bring
        the statement back, while a new message that states it again is a new statement."""
        require_owner_channel(ctx)
        manifest = self._store.deletion_manifest
        return manifest is not None and manifest.is_note_text_forgotten(
            ctx.owner_id, event_id, normalise_text(text)
        )

    def touch(self, ctx: TrustedContext, note_ids: Sequence[str]) -> None:
        """Mark entries as used, which keeps them from being the next to be evicted. The chat agent
        calls it once per turn for the notes its final pack rendered (D4.19a); the context
        builder only reads. Ids of another owner or of no entry change nothing."""
        require_owner_channel(ctx)
        stamp = to_text(ensure_utc(self._clock.now()))
        with self._store.writer.transaction() as conn:
            conn.executemany(
                "UPDATE owner_notes SET last_used_at = ? WHERE owner_id = ? AND note_id = ?",
                ((stamp, ctx.owner_id, note_id) for note_id in note_ids),
            )

    # --- reads -----------------------------------------------------------------------------

    def list(self, ctx: TrustedContext, kind: NoteKind | None = None) -> tuple[Note, ...]:
        """The owner's entries, oldest first. Without `kind` that is the profile and the notes;
        the chat digest (kind `info`) is read through `pa.memory.digest.digest_items`."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM owner_notes WHERE owner_id = ? AND (? IS NULL OR kind = ?)"
                " AND (? IS NOT NULL OR kind <> 'info') ORDER BY created_at, rowid",
                (
                    ctx.owner_id,
                    None if kind is None else kind.value,
                    None if kind is None else kind.value,
                    None if kind is None else kind.value,
                ),
            ).fetchall()
        return tuple(_note(row) for row in rows)

    def history(
        self, ctx: TrustedContext, note_id: str | None = None
    ) -> tuple[NoteHistoryRow, ...]:
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM owner_note_history WHERE owner_id = ? AND (? IS NULL OR note_id = ?)"
                " ORDER BY seq",
                (ctx.owner_id, note_id, note_id),
            ).fetchall()
        return tuple(
            NoteHistoryRow(
                seq=row["seq"],
                note_id=row["note_id"],
                op=row["op"],
                kind=NoteKind(row["kind"]),
                before_text=row["before_text"],
                after_text=row["after_text"],
                at=from_text(row["at"]),
                turn_id=row["turn_id"],
            )
            for row in rows
        )

    def sources_of(self, ctx: TrustedContext, note_id: str) -> tuple[str, ...]:
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            return tuple(
                r["source_ref"]
                for r in conn.execute(
                    "SELECT source_ref FROM owner_note_derivations WHERE owner_id = ?"
                    " AND note_id = ? ORDER BY source_ref",
                    (ctx.owner_id, note_id),
                )
            )

    def render_notes(
        self,
        ctx: TrustedContext,
        budget_tokens: int,
        *,
        count_tokens: Callable[[str], int] = estimate_tokens,
    ) -> RenderedNotes:
        """The profile, then the notes, as whole entries within `budget_tokens`, most recently used
        first, ending with a coverage line (`Coverage: profile 3/3, notes 5/7 (2 not shown)`).
        An entry that does not fit stops its list: nothing is cut mid-entry and no later, shorter
        entry jumps the queue. A budget too small for even the coverage line gives empty text."""
        require_owner_channel(ctx)
        with self._store.db.reader() as conn:
            lists = {
                kind: [
                    (r["text"], NoteSource(r["source"]))
                    for r in conn.execute(
                        "SELECT text, source FROM owner_notes WHERE owner_id = ? AND kind = ?"
                        " ORDER BY last_used_at DESC, created_at DESC, rowid DESC",
                        (ctx.owner_id, kind.value),
                    )
                ]
                for kind in (NoteKind.PROFILE, NoteKind.NOTE)
            }
        profile, notes = lists[NoteKind.PROFILE], lists[NoteKind.NOTE]
        return render_entries(profile, notes, budget_tokens, count_tokens)


def render_entries(
    profile: Sequence[tuple[str, NoteSource]],
    notes: Sequence[tuple[str, NoteSource]],
    budget_tokens: int,
    count_tokens: Callable[[str], int] = estimate_tokens,
) -> RenderedNotes:
    """`render_notes` on plain lists of (text, source), in priority order. Pure."""
    total_p, total_n = len(profile), len(notes)
    worst = _coverage(total_p, total_p, total_n, total_n)
    left = budget_tokens - count_tokens(worst + "\n")
    if left < 0:
        return RenderedNotes("", 0, total_p, 0, total_n)
    lines: list[str] = []
    shown: dict[str, int] = {"profile": 0, "notes": 0}
    model_written = False
    for name, header, entries in (
        ("profile", "Owner profile:", profile),
        ("notes", "Owner notes:", notes),
    ):
        opened = False
        for entry, entry_source in entries:
            line = f"- {entry}"
            cost = count_tokens(line + "\n") + (0 if opened else count_tokens(header + "\n"))
            if cost > left:
                break
            if not opened:
                lines.append(header)
                opened = True
            lines.append(line)
            left -= cost
            shown[name] += 1
            model_written = model_written or entry_source is NoteSource.MODEL_FROM_MESSAGE
    lines.append(_coverage(shown["profile"], total_p, shown["notes"], total_n))
    return RenderedNotes(
        "\n".join(lines), shown["profile"], total_p, shown["notes"], total_n, model_written
    )


def _coverage(shown_p: int, total_p: int, shown_n: int, total_n: int) -> str:
    missing = (total_p - shown_p) + (total_n - shown_n)
    tail = f" ({missing} not shown)" if missing else ""
    return f"Coverage: profile {shown_p}/{total_p}, notes {shown_n}/{total_n}{tail}"


# --- helpers ---------------------------------------------------------------------------------


def require_digest_writer(ctx: TrustedContext) -> None:
    """The digest step runs under the worker's context; the owner channels and fixtures may also
    write one (a test, a repair). Source text and models never hold a context."""
    if ctx.channel is TrustedChannel.WORKER:
        return
    require_owner_channel(ctx)


def _check_turn(turn_id: str) -> None:
    if not 1 <= len(turn_id) <= 128:
        raise PaError(ErrorCategory.INVALID_INPUT, "a turn id of 1-128 characters is needed")


def _check_sources(source: NoteSource | None, derived_from: Sequence[str]) -> tuple[str, ...]:
    refs = tuple(dict.fromkeys(derived_from))
    if len(refs) > MAX_SOURCES:
        raise PaError(ErrorCategory.INVALID_INPUT, f"an entry names at most {MAX_SOURCES} sources")
    for ref in refs:
        if not ref.startswith(EVENT_REF_PREFIX) or not 1 <= len(ref) - len(EVENT_REF_PREFIX) <= 200:
            raise PaError(ErrorCategory.INVALID_INPUT, "a source is written event:<id>")
    if source in (NoteSource.MODEL_FROM_MESSAGE, NoteSource.CHAT_DIGEST) and not refs:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "a note written from a message names that message as its source",
        )
    return refs


def _require_sources_live(conn: sqlite3.Connection, owner_id: OwnerId, refs: Sequence[str]) -> None:
    """Every source is one of this owner's retained, un-retracted events. Foreign and missing are
    the same answer."""
    for ref in refs:
        event_id = ref.removeprefix(EVENT_REF_PREFIX)
        found = conn.execute(
            "SELECT 1 FROM source_events e WHERE e.owner_id = ? AND e.event_id = ?"
            " AND e.retention = ? AND NOT EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)",
            (owner_id, event_id, RetentionState.RETAINED.value),
        ).fetchone()
        if found is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "a source of this entry is unavailable")


def _add_sources(
    conn: sqlite3.Connection, owner_id: OwnerId, note_id: str, refs: Sequence[str]
) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO owner_note_derivations (owner_id, note_id, source_ref)"
        " VALUES (?, ?, ?)",
        ((owner_id, note_id, ref) for ref in refs),
    )


def _row(conn: sqlite3.Connection, owner_id: OwnerId, note_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM owner_notes WHERE owner_id = ? AND note_id = ?", (owner_id, note_id)
    ).fetchone()
    if row is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")
    return row


def _history(
    conn: sqlite3.Connection,
    owner_id: OwnerId,
    note_id: str,
    op: str,
    kind: NoteKind,
    before: str | None,
    after: str | None,
    at: datetime,
    turn_id: str,
) -> None:
    conn.execute(
        "INSERT INTO owner_note_history (owner_id, note_id, op, kind, before_text, after_text,"
        " at, turn_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (owner_id, note_id, op, kind.value, before, after, to_text(at), turn_id),
    )


def note_event_refs(conn: sqlite3.Connection, owner_id: OwnerId, note_id: str) -> tuple[str, ...]:
    """The IDs of the source events a note was derived from, in reference order. `forget` reads
    them twice (before the manifest lines and inside the transaction) and the forget preview reads
    them once, so the selection is held here."""
    return tuple(
        r["source_ref"].removeprefix(EVENT_REF_PREFIX)
        for r in conn.execute(
            "SELECT source_ref FROM owner_note_derivations WHERE owner_id = ?"
            " AND note_id = ? AND substr(source_ref, 1, ?) = ? ORDER BY source_ref",
            (owner_id, note_id, len(EVENT_REF_PREFIX), EVENT_REF_PREFIX),
        )
    )


def owner_chat_sources(
    conn: sqlite3.Connection, owner_id: OwnerId, note_id: str
) -> tuple[EventId, ...]:
    """The distinct source events of a note that are the owner's own chat messages: the derivation
    row is `event:<id>` of this owner, the event is retained and not retracted, its provider ID has
    the reserved prefix only `ConversationLog` writes, and an owner turn names it. Structure only:
    no body is read, so what a message says never decides whether it is offered. The travel feed's
    `owner_message_only` and the forget preview's offer both use this one selection."""
    events = tuple(dict.fromkeys(note_event_refs(conn, owner_id, note_id)))
    found: set[str] = set()
    for start in range(0, len(events), CHUNK):
        batch = events[start : start + CHUNK]
        found.update(
            r["event_id"]
            for r in conn.execute(
                "SELECT DISTINCT e.event_id FROM source_events e JOIN conversation_turns t"  # noqa: S608 - placeholders only
                " ON t.owner_id = e.owner_id AND t.event_id = e.event_id AND t.role = 'owner'"
                " WHERE e.owner_id = ? AND e.retention = ? AND substr(e.provider_id, 1, ?) = ?"
                " AND NOT EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
                " AND r.event_id = e.event_id)"
                f" AND e.event_id IN ({','.join('?' for _ in batch)})",
                (
                    owner_id,
                    RetentionState.RETAINED.value,
                    len(CHAT_PROVIDER_PREFIX),
                    CHAT_PROVIDER_PREFIX,
                    *batch,
                ),
            )
        )
    return tuple(EventId(e) for e in events if e in found)


_SCRUB_WHERE = "owner_id = ? AND note_id = ?"


def _scrub_history(
    conn: sqlite3.Connection, owner_id: OwnerId, note_id: str, *, apply: bool = True
) -> Swept:
    """Blank the text in every history row of a note that leaves the list. Eviction and forgetting
    both keep who, when and the operation, never the text (OD-3). Without `apply` the same rows
    are read as `(seq,)` keys and nothing is written (the forget preview)."""
    if apply:
        return Swept(
            conn.execute(
                "UPDATE owner_note_history SET before_text = NULL, after_text = NULL WHERE "  # noqa: S608 - constant
                + _SCRUB_WHERE,
                (owner_id, note_id),
            ).rowcount
        )
    keys = tuple(
        (r["seq"],)
        for r in conn.execute(
            "SELECT seq FROM owner_note_history WHERE " + _SCRUB_WHERE,  # noqa: S608 - constant
            (owner_id, note_id),
        )
    )
    return Swept(len(keys), keys)


def _prune_history(
    conn: sqlite3.Connection,
    owner_id: OwnerId,
    *,
    apply: bool = True,
    adding_note: str | None = None,
) -> Swept:
    """Keep the last `HISTORY_PER_NOTE` rows of each note and the newest `HISTORY_PER_OWNER` of
    the owner, delete the rest, and drop the derivation rows of a note that no longer exists and
    has no history left (nothing is left for erasure to scrub).

    Without `apply` nothing is written: the history rows the two caps would delete are read as
    `(seq,)` keys, as they would stand after a new row for `adding_note` is appended (a forget
    appends its own row before it prunes). The derivation rows hold no text and are not read."""
    if apply:
        deleted = conn.execute(
            "DELETE FROM owner_note_history WHERE owner_id = ? AND seq IN ("
            " SELECT seq FROM (SELECT seq, ROW_NUMBER() OVER (PARTITION BY note_id"
            " ORDER BY seq DESC) AS n FROM owner_note_history WHERE owner_id = ?) WHERE n > ?)",
            (owner_id, owner_id, HISTORY_PER_NOTE),
        ).rowcount
        deleted += conn.execute(
            "DELETE FROM owner_note_history WHERE owner_id = ? AND seq IN ("
            " SELECT seq FROM owner_note_history WHERE owner_id = ? ORDER BY seq DESC LIMIT -1"
            " OFFSET ?)",
            (owner_id, owner_id, HISTORY_PER_OWNER),
        ).rowcount
        conn.execute(
            "DELETE FROM owner_note_derivations WHERE owner_id = ?"
            " AND note_id NOT IN (SELECT note_id FROM owner_notes WHERE owner_id = ?)"
            " AND note_id NOT IN (SELECT note_id FROM owner_note_history WHERE owner_id = ?)",
            (owner_id, owner_id, owner_id),
        )
        return Swept(deleted)
    rows = [
        (int(r["seq"]), r["note_id"])
        for r in conn.execute(
            "SELECT seq, note_id FROM owner_note_history WHERE owner_id = ? ORDER BY seq DESC",
            (owner_id,),
        )
    ]
    if adding_note is not None:
        top = max((seq for seq, _ in rows), default=0) + 1
        rows.insert(0, (top, adding_note))
    seen: dict[str, int] = {}
    survivors: list[int] = []
    gone: list[int] = []
    for seq, note in rows:  # newest first: the first HISTORY_PER_NOTE of each note stay
        seen[note] = seen.get(note, 0) + 1
        (survivors if seen[note] <= HISTORY_PER_NOTE else gone).append(seq)
    gone.extend(survivors[HISTORY_PER_OWNER:])  # then the newest HISTORY_PER_OWNER overall
    real = sorted(seq for seq in gone if adding_note is None or seq != rows[0][0])
    return Swept(len(real), tuple((seq,) for seq in real))


def _make_room(
    conn: sqlite3.Connection,
    owner_id: OwnerId,
    kind: NoteKind,
    need: int,
    *,
    keep: str | None,
    turn_id: str,
    now: datetime,
) -> list[Note]:
    """Evict least recently used evictable entries of `kind` until `need` more
    characters fit under the cap (an entry `keep` is not counted and never evicted). Raises
    `budget_exhausted`, with nothing evicted, when owner-stated entries alone leave no room."""
    used = conn.execute(
        "SELECT COALESCE(SUM(length(text)), 0) FROM owner_notes WHERE owner_id = ? AND kind = ?"
        " AND (? IS NULL OR note_id <> ?)",
        (owner_id, kind.value, keep, keep),
    ).fetchone()[0]
    over = used + need - CAPS[kind]
    if over <= 0:
        return []
    candidates = conn.execute(
        "SELECT * FROM owner_notes WHERE owner_id = ? AND kind = ? AND source IN (?, ?)"
        " AND (? IS NULL OR note_id <> ?) ORDER BY last_used_at, created_at, rowid",
        (owner_id, kind.value, *(s.value for s in EVICTABLE), keep, keep),
    ).fetchall()
    victims: list[sqlite3.Row] = []
    freed = 0
    for row in candidates:
        if freed >= over:
            break
        victims.append(row)
        freed += len(row["text"])
    if freed < over:
        if kind is NoteKind.INFO:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "the chat digest is full")
        if kind is NoteKind.PROFILE:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                "the profile is full of lines you stated; forget one first",
            )
        raise PaError(
            ErrorCategory.BUDGET_EXHAUSTED,
            "the notes are full of entries you stated; forget one first",
        )
    for row in victims:
        conn.execute(
            "DELETE FROM owner_notes WHERE owner_id = ? AND note_id = ?",
            (owner_id, row["note_id"]),
        )
        _scrub_history(conn, owner_id, row["note_id"])
        _history(conn, owner_id, row["note_id"], "evict", kind, None, None, now, turn_id)
    return [_note(row) for row in victims]


def _erase_listed_note(
    store: Store, owner_id: str, note_id: str, mode: RuntimeMode, now: datetime
) -> bool:
    """What `reapply_deletions` calls for a note the deletion manifest lists: the ordinary forget,
    so a restored backup loses it with the same scrubbed history (D4.19e)."""
    ctx = issue_trusted_context(OwnerId(owner_id), TrustedChannel.CLI, mode)
    OwnerNotes(store, VirtualClock(now)).forget(ctx, note_id, turn_id=REAPPLY_TURN_ID)
    return True


register_note_eraser(_erase_listed_note)
