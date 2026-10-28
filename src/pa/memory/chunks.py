"""Structure-aware chunking and deterministic contextual headers (AD-26).

Chunking. A chat message, a WhatsApp message or a calendar event is one chunk. Longer text (mail,
documents, pages) is split at paragraph and heading boundaries into pieces of about 256 tokens,
and each piece after the first starts with about 32 tokens of the end of the previous one, so a
sentence that straddles a boundary is whole in one of the two. Every chunk is an exact slice of
the source (`source[span_start:span_end] == text`), nothing is trimmed or rewritten, and the
pieces together cover the source with no gap.

Token sizes are estimated, not measured: the project has no tokenizer helper, and this index only
needs sizes that stay under the prompt budget. `CHARS_PER_TOKEN` is the one assumption. Four
characters per token is the usual figure for English prose and is a little optimistic for
Portuguese, so the chunk limit is a size target, never a claim about a model's context use. The
context builder counts the rendered prompt itself before any model call.

Headers. Each chunk carries a one-line header built by code from fields code owns (corpus, source
kind, a hashed chat label, the author role, the source's own date and zone) plus at most one or two
free-text fields (an email subject, a page title) that are cleaned and capped. The header is
indexed for search and shown to the model as provenance. Free text cannot close it or add a field:
brackets, pipes, control, format and bidi characters are removed or replaced and the length is
capped. Author roles come from trusted fields, never from the text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from pa.core.clock import check_zone

CHUNKER_VERSION = 1
CHARS_PER_TOKEN = 4
CHUNK_TOKENS = 256
OVERLAP_TOKENS = 32
MAX_CHUNK_CHARS = CHUNK_TOKENS * CHARS_PER_TOKEN
OVERLAP_CHARS = OVERLAP_TOKENS * CHARS_PER_TOKEN
# A piece plus its overlap must still fit in one chunk.
_PIECE_CHARS = MAX_CHUNK_CHARS - OVERLAP_CHARS
# A message longer than this is split like a document instead of staying one oversized chunk.
MESSAGE_MAX_CHARS = 4 * MAX_CHUNK_CHARS
FIELD_MAX_CHARS = 120

_PARAGRAPH_BREAK = re.compile(r"\r?\n[ \t]*\r?\n\s*")
_HEADING = re.compile(r"^#{1,6}[ \t]+\S", re.MULTILINE)
_UNSAFE_FIELD_CHARS = frozenset("[]|")


class Corpus(StrEnum):
    PERSONAL = "personal"
    OBSERVATION = "observation"
    REFERENCE = "reference"
    WORKFLOW = "workflow"
    # Index entries of typed records (facts, obligations, owner-profile lines), named by identity.
    # Never shown as text: the record is re-read and re-checked at query time (D4.14b).
    MEMORY = "memory"


class Structure(StrEnum):
    """How a source is cut: a message stays whole, a document splits at its structure."""

    MESSAGE = "message"
    DOCUMENT = "document"


class AuthorRole(StrEnum):
    OWNER = "owner"
    CONTACT = "contact"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ChunkSpan:
    ordinal: int
    start: int
    end: int
    text: str


def estimate_chunk_tokens(text: str) -> int:
    """A chunk-size target (see the module note), at least 1 for non-empty text.

    It decides where this index cuts text and nothing else. It is never used for prompt
    admission: the admission estimate for prompts is `pa.ingest.triage.estimate_tokens`, which
    counts the full rendered request.
    """
    return max(1, -(-len(text) // CHARS_PER_TOKEN)) if text else 0


def _block_starts(text: str) -> list[int]:
    starts = {0}
    starts.update(match.end() for match in _PARAGRAPH_BREAK.finditer(text))
    starts.update(match.start() for match in _HEADING.finditer(text))
    return sorted(start for start in starts if start < len(text))


def _cut_long_block(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Split one oversized block at whitespace, or hard when it has none, into pieces that fit."""
    pieces: list[tuple[int, int]] = []
    while end - start > _PIECE_CHARS:
        limit = start + _PIECE_CHARS
        cut = limit
        for index in range(limit, start + _PIECE_CHARS // 2, -1):
            if text[index - 1].isspace():
                cut = index
                break
        pieces.append((start, cut))
        start = cut
    pieces.append((start, end))
    return pieces


def _pieces(text: str) -> list[tuple[int, int]]:
    """A gap-free tiling of `text` into pieces of at most `_PIECE_CHARS`, ending at block borders
    whenever a block fits."""
    starts = _block_starts(text)
    blocks = list(zip(starts, [*starts[1:], len(text)], strict=True))
    pieces: list[tuple[int, int]] = []
    current: tuple[int, int] | None = None
    for start, end in blocks:
        if end - start > _PIECE_CHARS:
            if current is not None:
                pieces.append(current)
                current = None
            pieces.extend(_cut_long_block(text, start, end))
        elif current is None:
            current = (start, end)
        elif end - current[0] <= _PIECE_CHARS:
            current = (current[0], end)
        else:
            pieces.append(current)
            current = (start, end)
    if current is not None:
        pieces.append(current)
    return pieces


def _overlap_start(text: str, piece_start: int) -> int:
    """Where the overlap with the previous piece begins: at most `OVERLAP_CHARS` back, on a word
    start, or `piece_start` itself when no word start lies in that range."""
    index = max(0, piece_start - OVERLAP_CHARS)
    while index < piece_start and not (index == 0 or text[index - 1].isspace()):
        index += 1
    while index < piece_start and text[index].isspace():
        index += 1
    return index if index < piece_start else piece_start


def chunk_text(text: str, structure: Structure) -> tuple[ChunkSpan, ...]:
    """Cut `text` into chunks. Whitespace-only text has none."""
    if not text.strip():
        return ()
    if structure is Structure.MESSAGE and len(text) <= MESSAGE_MAX_CHARS:
        return (ChunkSpan(0, 0, len(text), text),)
    chunks: list[ChunkSpan] = []
    for number, (start, end) in enumerate(_pieces(text)):
        if not text[start:end].strip():
            continue  # trailing blank lines belong to the previous piece's neighbours, not a chunk
        begin = _overlap_start(text, start) if chunks and number > 0 else start
        chunks.append(ChunkSpan(len(chunks), begin, end, text[begin:end]))
    return tuple(chunks)


def clean_field(value: str, *, cap: int = FIELD_MAX_CHARS) -> str:
    """Make untrusted text safe to place inside a one-line header, at most `cap` characters.

    Control, format, bidi, private-use and unassigned characters are removed, line breaks and
    other whitespace become a single space, and `[`, `]` and `|` (which delimit the header) become
    spaces. A longer value ends with an ellipsis within the cap.
    """
    kept: list[str] = []
    for char in value:
        if char.isspace() or char in _UNSAFE_FIELD_CHARS:
            kept.append(" ")
        elif not unicodedata.category(char).startswith("C"):
            kept.append(char)
    cleaned = " ".join("".join(kept).split())
    if len(cleaned) > cap:
        cleaned = cleaned[: cap - 1].rstrip() + "…"
    return cleaned


@dataclass(frozen=True, slots=True)
class HeaderFields:
    """What the header may contain. Only `source_kind`, `label`, `subject` and `title` can carry
    outside text, and each is cleaned and capped. `label` is a code-made string (a hashed chat
    name) or a registered site or task family; `role`, `day` and `zone` come from trusted event
    fields. A field left as None is omitted."""

    corpus: Corpus
    source_kind: str | None
    label: str | None = None
    subject: str | None = None
    title: str | None = None
    role: AuthorRole | None = None
    day: date | None = None
    zone: str | None = None
    fetched: bool = False


def _zone_text(zone: str | None) -> str | None:
    if zone is None:
        return None
    try:
        return check_zone(zone)
    except ValueError:
        return None


def build_header(fields: HeaderFields) -> str:
    """`[personal | whatsapp | chat 1a2b3c4d | from owner | 2026-10-24 Europe/Brussels]`.

    The same fields always give the same header, and it is a single line.
    """
    parts = [fields.corpus.value]
    for value in (fields.source_kind, fields.label, fields.title):
        if value is not None and (cleaned := clean_field(value)):
            parts.append(cleaned)
    if fields.subject is not None:
        parts.append("subject: " + (clean_field(fields.subject) or "(no subject)"))
    if fields.role is not None:
        parts.append(f"from {fields.role.value}")
    if fields.day is not None:
        when = fields.day.isoformat()
        zone = _zone_text(fields.zone)
        if zone is not None:
            when += f" {zone}"
        parts.append(("fetched " if fields.fetched else "") + when)
    elif fields.corpus is Corpus.PERSONAL:
        parts.append("date unknown")
    return "[" + " | ".join(parts) + "]"
