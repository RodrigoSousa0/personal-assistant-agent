"""The chat digest as stored information (D3.21; AD-31 clarification of 2 November).

A processed chat window is read once by the digest step (`pa.ingest.digest`), which returns short
typed items: a person and how they relate to the owner, a preference, a plan, a fact about the
owner. This module stores them and reads them back. It calls no model and reads no wording.

Storage is the owner-notes table (kind `info`, source `chat_digest`), one line per item, so the
rules of notes apply unchanged: a line lists the events it came from (`event:<id>`) and goes when
one of them is erased or retracted (migration 030), and a line two chats both state rests on both,
so "forget this chat" also removes a line the other chat shares: the trigger deletes a line when
any one of its sources goes. Retention does not touch these lines: they are what is kept after the
raw text is dropped.

**Every line is third-party content.** The text of other people's messages shaped it, so it is
untrusted data: `DigestEntry.source` is always `chat_digest`, and a reader that puts a line in a
prompt must treat the turn as tainted. Which fields may appear unfenced is D4.17's decision; this
module only exposes the typed fields (`kind` and `relation` are closed sets, the rest is text).

**One item per thing.** Each item has a canonical key, stored as the note's key (one per owner and
kind): for a `person` the name, for every other kind the `text`, lowercased, without accents or
punctuation, words joined by `-`, cut to 40 characters and followed by 8 hex characters of the
hash of the whole normalised form (so a cut or a non-Latin script cannot make two things one). A
new item with the key of a stored one *updates* it (the newer wording wins) and the line keeps
the union of both sources. A person is the exception for the two optional facts: a newer `about`
replaces the stored one only when it is not empty, and a newer relation only when it is not
`other` (or none is stored), so a later message that says less never erases what an earlier one
said. Erasing any one source then removes the
line: it may carry words from that source, and the text it came from is already gone, so it cannot
be rewritten. That is the conservative side of "forget this chat".

**Provenance is per item.** An item lists only the events it cites (`DigestItem.events`, at most
`MAX_SOURCES_PER_ITEM`), so erasing or retracting one message removes the items that cite it and
no others.

**Who stood behind an item.** `from_owner` is computed by code (a cited message is the owner's)
and stored in the line. A fact or preference about the owner is only stored with it (the digest
step enforces that). A later item that cites no owner message never rewrites an owner-backed
line: it only adds its sources, so a contact cannot change what the owner said.

**One chat cannot crowd out another.** A chat may hold `MAX_ITEMS_PER_CHAT` lines; past that, or
when the digest as a whole is full, the chat's own least recently used lines go first.

Line format: seven fields separated by `|`:
`kind|text|relation|when|with_whom|from_owner|about` (`from_owner` is `1` or `0`; `about` is the
person's role or how the owner knows them, empty for any other kind). `from_owner` stays in
position 6 so the last field can be empty without padding. Lines an older version wrote have six
fields and decode with no `about`. A `|` inside a value becomes `/`, so a value cannot add a
field.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EventId
from pa.core.models import ConnectionState, RetentionState, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text
from pa.db.store import Store
from pa.memory.notes import (
    CAPS,
    EVENT_REF_PREFIX,
    MAX_SOURCES,
    NoteKind,
    NoteSource,
    OwnerNotes,
    require_digest_writer,
)
from pa.memory.stopwords import fold

__all__ = [
    "MAX_ITEMS_PER_CHAT",
    "MAX_SOURCES_PER_ITEM",
    "DigestEntry",
    "DigestFields",
    "DigestItem",
    "DigestKind",
    "DigestMatch",
    "Relation",
    "canonical_key",
    "digest_items",
    "digest_total",
    "encode_line",
    "matching_digest_items",
    "write_digest_items",
]

SEPARATOR = "|"
MAX_SOURCES_PER_ITEM = MAX_SOURCES
MAX_ITEMS_PER_CHAT = 200
MAX_TEXT_CHARS = 160
MAX_SHORT_CHARS = 60
_TURN_PREFIX = "digest:"


class DigestKind(StrEnum):
    PERSON = "person"
    PREFERENCE = "preference"
    PLAN = "plan"
    OWNER_FACT = "owner_fact"


class Relation(StrEnum):
    """How a person relates to the owner. A closed set, so it can be read without trust."""

    FAMILY = "family"
    PARTNER = "partner"
    FRIEND = "friend"
    COLLEAGUE = "colleague"
    CLIENT = "client"
    NEIGHBOUR = "neighbour"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class DigestFields:
    """One item before it is stored. Text is cleaned here; structure is checked, wording is not."""

    kind: DigestKind
    text: str
    relation: Relation | None = None
    when: str | None = None
    with_whom: str | None = None
    about: str | None = None


@dataclass(frozen=True, slots=True)
class DigestItem:
    """One item to store: its fields, the events it cites (its sources, and nobody else's) and
    whether one of them is a message the owner wrote (computed by code from the sender)."""

    fields: DigestFields
    events: tuple[EventId, ...]
    from_owner: bool = False


@dataclass(frozen=True, slots=True)
class DigestEntry:
    """A stored item. `source` is always `chat_digest`: the line is untrusted third-party
    derived content, and a prompt that carries it is a tainted turn."""

    note_id: str
    kind: DigestKind
    text: str
    relation: Relation | None
    when: str | None
    with_whom: str | None
    about: str | None
    derived_from: tuple[EventId, ...]
    recorded_at: datetime
    from_owner: bool = False
    source: NoteSource = NoteSource.CHAT_DIGEST


def _clean(value: str | None, cap: int) -> str:
    """One printable line without the field separator, at most `cap` characters."""
    if value is None:
        return ""
    visible = "".join(
        " " if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"} else ch
        for ch in value
    )
    return " ".join(visible.replace("|", "/").split())[:cap].strip()


def encode_line(fields: DigestFields, *, from_owner: bool = False) -> str:
    """The stored line, or `invalid_input` when the item has no text."""
    text = _clean(fields.text, MAX_TEXT_CHARS)
    if not text:
        raise PaError(ErrorCategory.INVALID_INPUT, "a digest item needs text")
    relation = fields.relation.value if fields.kind is DigestKind.PERSON and fields.relation else ""
    is_plan = fields.kind is DigestKind.PLAN
    parts = (
        fields.kind.value,
        text,
        relation,
        _clean(fields.when, MAX_SHORT_CHARS) if is_plan else "",
        _clean(fields.with_whom, MAX_SHORT_CHARS) if is_plan else "",
        "1" if from_owner else "0",
        _clean(fields.about, MAX_SHORT_CHARS) if fields.kind is DigestKind.PERSON else "",
    )
    return SEPARATOR.join(parts)


def canonical_key(fields: DigestFields) -> str:
    """The key two items must share to be the same thing (documented in the module text)."""
    decomposed = unicodedata.normalize("NFKD", _clean(fields.text, MAX_TEXT_CHARS).casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    words = re.findall(r"[^\W_]+", plain)
    normal = "-".join(words)
    slug = normal.encode("ascii", "ignore").decode()[:40].strip("-")
    digest = hashlib.sha256(normal.encode()).hexdigest()[:8]
    return f"{fields.kind.value}.{slug}.{digest}" if slug else f"{fields.kind.value}.{digest}"


def _decode(line: str) -> tuple[DigestFields, bool] | None:
    parts = line.split(SEPARATOR)
    if len(parts) not in {6, 7} or parts[5] not in {"0", "1"}:
        return None
    try:
        kind = DigestKind(parts[0])
        relation = Relation(parts[2]) if parts[2] else None
    except ValueError:
        return None
    about = parts[6] or None if len(parts) == 7 else None
    fields = DigestFields(kind, parts[1], relation, parts[3] or None, parts[4] or None, about)
    return fields, parts[5] == "1"


def _merged(new: DigestFields, stored: DigestFields) -> DigestFields:
    """A person's update keeps what the stored line says and the new one does not."""
    if new.kind is not DigestKind.PERSON:
        return new
    said = new.relation not in (None, Relation.OTHER)
    return replace(
        new,
        relation=new.relation if said or stored.relation is None else stored.relation,
        about=_clean(new.about, MAX_SHORT_CHARS) or stored.about,
    )


def write_digest_items(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    items: Sequence[DigestItem],
    *,
    window_id: str,
) -> int:
    """Store the items of one window, each listing its own events (at most
    `MAX_SOURCES_PER_ITEM`) as its sources. Returns how many lines were new. An item whose
    canonical key is stored already updates that line and adds its sources to it, except that an
    item no owner message backs never rewrites a line one does (it only adds its sources)."""
    require_digest_writer(ctx)
    notes = OwnerNotes(store, clock)
    created = 0
    turn = (_TURN_PREFIX + window_id)[:128]
    for item in items:
        if not item.events:
            raise PaError(ErrorCategory.INVALID_INPUT, "a digest item cites a message")
        refs = tuple(f"{EVENT_REF_PREFIX}{event}" for event in dict.fromkeys(item.events))
        key = canonical_key(item.fields)
        existing = notes.get_by_key(ctx, NoteKind.INFO, key)
        stored = None if existing is None else _decode(existing.text)
        fields = item.fields if stored is None else _merged(item.fields, stored[0])
        line = encode_line(fields, from_owner=item.from_owner)
        if existing is None:
            _make_room_in_chat(store, notes, ctx, item.events[0], len(line), turn)
            notes.save(
                ctx,
                kind=NoteKind.INFO,
                text=line,
                source=NoteSource.CHAT_DIGEST,
                turn_id=turn,
                key=key,
                derived_from=refs,
            )
            created += 1
            continue
        if existing.text == line or (stored is not None and stored[1] and not item.from_owner):
            notes.add_sources(ctx, existing.note_id, refs)
        else:
            notes.update(
                ctx,
                existing.note_id,
                text=line,
                turn_id=turn,
                source=NoteSource.CHAT_DIGEST,
                derived_from=refs,
            )
    return created


def _make_room_in_chat(
    store: Store, notes: OwnerNotes, ctx: TrustedContext, event: EventId, need: int, turn: str
) -> None:
    """Before a new line of the chat `event` belongs to is stored, evict that chat's own least
    recently used lines until the chat is under its quota and the digest has room for the line.
    Lines that rest on other chats too go last. The digest-wide eviction in `OwnerNotes.save` then
    only takes another chat's lines when this chat has none left to give."""
    with store.db.reader() as conn:
        chat = conn.execute(
            "SELECT connection_id, resource_id FROM source_events WHERE owner_id = ?"
            " AND event_id = ?",
            (ctx.owner_id, event),
        ).fetchone()
        if chat is None:
            return
        rows = conn.execute(
            "SELECT n.note_id, length(n.text) AS size,"
            " EXISTS (SELECT 1 FROM owner_note_derivations d2 JOIN source_events e2"
            " ON e2.owner_id = d2.owner_id AND 'event:' || e2.event_id = d2.source_ref"
            " WHERE d2.owner_id = n.owner_id AND d2.note_id = n.note_id"
            " AND NOT (e2.connection_id = ? AND e2.resource_id = ?)) AS shared"
            " FROM owner_notes n WHERE n.owner_id = ? AND n.kind = 'info'"
            " AND n.source = 'chat_digest' AND EXISTS (SELECT 1 FROM owner_note_derivations d"
            " JOIN source_events e ON e.owner_id = d.owner_id"
            " AND 'event:' || e.event_id = d.source_ref WHERE d.owner_id = n.owner_id"
            " AND d.note_id = n.note_id AND e.connection_id = ? AND e.resource_id = ?)"
            " ORDER BY shared, n.last_used_at, n.created_at, n.rowid",
            (
                chat["connection_id"],
                chat["resource_id"],
                ctx.owner_id,
                chat["connection_id"],
                chat["resource_id"],
            ),
        ).fetchall()
        used = conn.execute(
            "SELECT COALESCE(SUM(length(text)), 0) FROM owner_notes WHERE owner_id = ?"
            " AND kind = 'info'",
            (ctx.owner_id,),
        ).fetchone()[0]
    victims: list[str] = []
    count = len(rows)
    for row in rows:
        if count < MAX_ITEMS_PER_CHAT and used + need <= CAPS[NoteKind.INFO]:
            break
        victims.append(row["note_id"])
        count -= 1
        used -= row["size"]
    if victims:
        notes.evict_digest_lines(ctx, victims, turn_id=turn)


def digest_items(
    store: Store,
    ctx: TrustedContext,
    *,
    kinds: Collection[DigestKind] | None = None,
    limit: int = 50,
) -> tuple[DigestEntry, ...]:
    """The stored items, newest first, optionally of some kinds. Typed, with their source marked
    and the events they came from. A line that does not parse is skipped, never an error."""
    require_digest_writer(ctx)  # same set of contexts as the writer: the worker and the owner
    if not 1 <= limit <= 500:
        raise PaError(ErrorCategory.INVALID_INPUT, "the digest limit is between 1 and 500")
    wanted = None if kinds is None else frozenset(kinds)
    found: list[DigestEntry] = []
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT note_id, text, created_at FROM owner_notes WHERE owner_id = ? AND kind = ?"
            " AND source = ? ORDER BY created_at DESC, rowid DESC",
            (ctx.owner_id, NoteKind.INFO.value, NoteSource.CHAT_DIGEST.value),
        ).fetchall()
        for row in rows:
            decoded = _decode(row["text"])
            if decoded is None or (wanted is not None and decoded[0].kind not in wanted):
                continue
            fields, from_owner = decoded
            sources = tuple(
                EventId(r["source_ref"].removeprefix(EVENT_REF_PREFIX))
                for r in conn.execute(
                    "SELECT source_ref FROM owner_note_derivations WHERE owner_id = ?"
                    " AND note_id = ? ORDER BY source_ref",
                    (ctx.owner_id, row["note_id"]),
                )
            )
            found.append(
                DigestEntry(
                    note_id=row["note_id"],
                    kind=fields.kind,
                    text=fields.text,
                    relation=fields.relation,
                    when=fields.when,
                    with_whom=fields.with_whom,
                    about=fields.about,
                    derived_from=sources,
                    recorded_at=from_text(row["created_at"]),
                    from_owner=from_owner,
                )
            )
            if len(found) == limit:
                break
    return tuple(found)


def digest_total(store: Store, ctx: TrustedContext) -> int:
    """How many digest lines are stored, so a reader that shows at most 500 can say so. A line
    that does not parse is counted here though `digest_items` skips it."""
    require_digest_writer(ctx)
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM owner_notes WHERE owner_id = ? AND kind = ? AND source = ?",
            (ctx.owner_id, NoteKind.INFO.value, NoteSource.CHAT_DIGEST.value),
        ).fetchone()
    return int(row[0])


# --- recall: the lines that match a message (MEM-1) ---------------------------------------------

MIN_WORD_CHARS = 3
MAX_WORD_CHARS = 40
MAX_SCAN_LINES = 2_000


@dataclass(frozen=True, slots=True)
class DigestMatch:
    """What `matching_digest_items` found. `entries` are the best `limit` lines; `matched` and
    `kinds` count every matching line the scan saw; `scanned` is how many eligible lines it read
    (zero means the digest holds nothing the owner's sources still back); `complete` is False when
    more eligible lines existed than the scan was allowed to read."""

    entries: tuple[DigestEntry, ...]
    matched: int
    kinds: dict[DigestKind, int]
    scanned: int
    complete: bool


def _line_words(*values: str | None) -> frozenset[str]:
    """Letter-or-digit runs of 3 to 40 characters, folded (no combining marks, case-folded), by a
    character loop and no pattern, so no wording is matched."""
    words: set[str] = set()
    for value in values:
        run: list[str] = []
        for char in [*(value or ""), " "]:
            if char.isalnum():
                run.append(char)
                continue
            if MIN_WORD_CHARS <= len(run) <= MAX_WORD_CHARS:
                words.add(fold("".join(run)))
            run.clear()
    return frozenset(words)


def matching_digest_items(
    store: Store,
    ctx: TrustedContext,
    terms: Sequence[str],
    *,
    connection_ids: Collection[ConnectionId],
    limit: int,
    scan_limit: int = MAX_SCAN_LINES,
) -> DigestMatch:
    """The owner's digest lines that share at least `min(2, len(terms))` folded words with
    `terms`, best first (shared words, then newest).

    A line is read only while at least one of its source events is retained, not retracted, on one
    of `connection_ids` and on a connection that is `active` now. That is stricter than the memory
    index, which checks the connection ID alone: a source the owner paused or disconnected is
    neither counted nor shown, as its messages are not. One bounded query reads at most
    `scan_limit` eligible lines, newest first; `complete` says whether it read them all. Nothing
    here is written, logged or sent: the lines are third-party derived text for the caller to
    quote."""
    require_digest_writer(ctx)
    wanted = frozenset(fold(term) for term in terms if term)
    if not wanted:
        raise PaError(ErrorCategory.INVALID_INPUT, "a digest search needs words")
    if not 1 <= limit <= 500 or not 1 <= scan_limit <= 20_000:
        raise PaError(ErrorCategory.INVALID_INPUT, "the digest limit or scan limit is out of range")
    floor = min(2, len(wanted))
    ids = tuple(dict.fromkeys(connection_ids))
    if not ids:
        return DigestMatch((), 0, {}, 0, True)
    marks = ",".join("?" * len(ids))  # placeholders only; every value is bound
    with store.db.reader() as conn:
        found = conn.execute(
            "SELECT n.note_id, n.text, n.created_at FROM owner_notes n WHERE n.owner_id = ?"  # noqa: S608 - placeholders only
            " AND n.kind = 'info' AND n.source = 'chat_digest' AND EXISTS ("
            "SELECT 1 FROM owner_note_derivations d JOIN source_events e"
            " ON e.owner_id = d.owner_id AND 'event:' || e.event_id = d.source_ref"
            " JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
            " WHERE d.owner_id = n.owner_id AND d.note_id = n.note_id AND e.retention = ?"
            f" AND c.state = ? AND e.connection_id IN ({marks}) AND NOT EXISTS ("
            "SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
            " AND r.event_id = e.event_id))"
            " ORDER BY n.created_at DESC, n.rowid DESC LIMIT ?",
            (
                ctx.owner_id,
                RetentionState.RETAINED.value,
                ConnectionState.ACTIVE.value,
                *ids,
                scan_limit + 1,
            ),
        ).fetchall()
        complete = len(found) <= scan_limit
        rows = found[:scan_limit]
        ranked: list[tuple[int, int, sqlite3.Row, DigestFields, bool]] = []
        for position, row in enumerate(rows):
            decoded = _decode(row["text"])
            if decoded is None:
                continue
            fields, from_owner = decoded
            shared = len(
                wanted & _line_words(fields.text, fields.with_whom, fields.when, fields.about)
            )
            if shared >= floor:
                ranked.append((-shared, position, row, fields, from_owner))
        ranked.sort(key=lambda item: (item[0], item[1]))
        kinds: dict[DigestKind, int] = {}
        for _, _, _, fields, _ in ranked:
            kinds[fields.kind] = kinds.get(fields.kind, 0) + 1
        entries: list[DigestEntry] = []
        for _, _, row, fields, from_owner in ranked[:limit]:
            sources = tuple(
                EventId(r["source_ref"].removeprefix(EVENT_REF_PREFIX))
                for r in conn.execute(
                    "SELECT source_ref FROM owner_note_derivations WHERE owner_id = ?"
                    " AND note_id = ? ORDER BY source_ref",
                    (ctx.owner_id, row["note_id"]),
                )
            )
            entries.append(
                DigestEntry(
                    note_id=row["note_id"],
                    kind=fields.kind,
                    text=fields.text,
                    relation=fields.relation,
                    when=fields.when,
                    with_whom=fields.with_whom,
                    about=fields.about,
                    derived_from=sources,
                    recorded_at=from_text(row["created_at"]),
                    from_owner=from_owner,
                )
            )
    return DigestMatch(tuple(entries), len(ranked), kinds, len(rows), complete)
