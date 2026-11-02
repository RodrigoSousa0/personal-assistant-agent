"""The chat digest as stored information (D3.21; AD-31 clarification of 2 November).

A processed chat window is read once by the digest step (`pa.ingest.digest`), which returns short
typed items: a person and how they relate to the owner, a preference, a plan, a fact about the
owner. This module stores them and reads them back. It calls no model and reads no wording.

Storage is the owner-notes table (kind `info`, source `chat_digest`), one line per item, so the
rules of notes apply unchanged: a line lists the events it came from (`event:<id>`) and goes when
one of them is erased or retracted (migration 029), and a line two chats both state rests on both,
so "forget this chat" removes only what that chat alone supports. Retention does not touch these
lines: they are what is kept after the raw text is dropped.

**Every line is third-party content.** The text of other people's messages shaped it, so it is
untrusted data: `DigestEntry.source` is always `chat_digest`, and a reader that puts a line in a
prompt must treat the turn as tainted. Which fields may appear unfenced is D4.17's decision; this
module only exposes the typed fields (`kind` and `relation` are closed sets, the rest is text).

**One item per thing.** Each item has a canonical key, stored as the note's key (one per owner and
kind): for a `person` the name, for every other kind the `text`, lowercased, without accents or
punctuation, words joined by `-`, cut to 40 characters and followed by 8 hex characters of the
hash of the whole normalised form (so a cut or a non-Latin script cannot make two things one). A
new item with the key of a stored one *updates* it (the newer wording wins, a person's relation
included) and the line keeps the union of both sources. Erasing any one source then removes the
line: it may carry words from that source, and the text it came from is already gone, so it cannot
be rewritten. That is the conservative side of "forget this chat".

Line format: five fields separated by `|`: `kind|text|relation|when|with_whom` (no padding, so the
trimmed text of a note cannot lose an empty last field). A `|`
inside a value becomes `/`, so a value cannot add a field.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.clock import Clock
from pa.core.ids import EventId
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text
from pa.db.store import Store
from pa.memory.notes import (
    EVENT_REF_PREFIX,
    MAX_SOURCES,
    NoteKind,
    NoteSource,
    OwnerNotes,
    require_digest_writer,
)

__all__ = [
    "DigestEntry",
    "DigestFields",
    "DigestKind",
    "Relation",
    "canonical_key",
    "digest_items",
    "encode_line",
    "write_digest_items",
]

SEPARATOR = "|"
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
    derived_from: tuple[EventId, ...]
    recorded_at: datetime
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


def encode_line(fields: DigestFields) -> str:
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


def _decode(line: str) -> DigestFields | None:
    parts = line.split(SEPARATOR)
    if len(parts) != 5:
        return None
    try:
        kind = DigestKind(parts[0])
        relation = Relation(parts[2]) if parts[2] else None
    except ValueError:
        return None
    return DigestFields(kind, parts[1], relation, parts[3] or None, parts[4] or None)


def write_digest_items(
    store: Store,
    clock: Clock,
    ctx: TrustedContext,
    items: Sequence[DigestFields],
    events: Sequence[EventId],
    *,
    window_id: str,
) -> int:
    """Store the items of one window, each listing `events` (at most `MAX_SOURCES`) as its
    sources. Returns how many lines were new. An item whose canonical key is stored already
    updates that line and adds the sources to it."""
    require_digest_writer(ctx)
    refs = tuple(f"{EVENT_REF_PREFIX}{event}" for event in dict.fromkeys(events))[:MAX_SOURCES]
    notes = OwnerNotes(store, clock)
    created = 0
    turn = (_TURN_PREFIX + window_id)[:128]
    for item in items:
        line, key = encode_line(item), canonical_key(item)
        existing = notes.get_by_key(ctx, NoteKind.INFO, key)
        if existing is None:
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
        elif existing.text == line:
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
            fields = _decode(row["text"])
            if fields is None or (wanted is not None and fields.kind not in wanted):
                continue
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
                    derived_from=sources,
                    recorded_at=from_text(row["created_at"]),
                )
            )
            if len(found) == limit:
                break
    return tuple(found)
