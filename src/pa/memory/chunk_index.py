"""The corpus-aware chunk index: indexer and lexical retriever (AD-26).

Indexing. `index_personal` chunks the owner's retained, live source events; `index_texts` indexes
observation, reference and workflow text that code hands it. Both are idempotent per source: the
same text under the same chunker version leaves the rows alone, changed text replaces that
source's chunks, and nothing is duplicated. Reading and chunking happen outside the writer; the
write transaction re-checks that a personal event is still eligible (an erasure may have landed
in between), so a chunk is never written for erased text.

Search. Every filter (owner, corpus, selected connections, retention, connection state and
generation, cutoff, expiry against `now`, owner-command exclusion) is part of the SQL that
selects candidates, so nothing outside the scope can occupy a candidate slot or influence a
score. FTS5 answers
membership only. The ranking is Okapi BM25 over the header and text, computed here from the
owner-scoped counts of the same filtered scope, because FTS5's own `bm25()` takes its document
frequencies and average length from the whole index, which holds every owner's chunks: another
owner's data would change this owner's order. The formula is Lucene's (a positive idf); the
header counts half as much as the text.

Erasure is done by triggers (migration 016) and, for expiry, by `purge_expired`. Personal text is
stored byte for byte; the ingestion scan only adds flags.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, Field, StrictInt, model_validator

from pa.connectors.whatsapp import WHATSAPP_PROVIDER, split_message_header
from pa.core.canonical import content_hash
from pa.core.clock import OWNER_TIMEZONE, UtcDatetime, ZoneKey
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    EventKind,
    Record,
    SelectedConnections,
    SourceEvent,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import event_from_row, to_text
from pa.db.store import Store
from pa.memory.chunks import (
    CHUNKER_VERSION,
    AuthorRole,
    ChunkSpan,
    Corpus,
    HeaderFields,
    Structure,
    build_header,
    chunk_text,
    clean_field,
)
from pa.memory.ingest_scan import ScanFlag, overlong_line_spans, scan_text
from pa.memory.retrieval import CANDIDATE_LIMIT

SCAN_LIMIT = 512
MAX_QUERY_TERMS = 8
MAX_TERM_CHARS = 64
MAX_INDEX_BATCH = 256
MAX_SOURCE_CHARS = 262_144
HEADER_WEIGHT = 0.5
BM25_K1 = 1.2
BM25_B = 0.75
_CHAT_LABEL_HEX = 8
RETRACTED_EVENT = (
    "NOT EXISTS (SELECT 1 FROM source_retractions r "
    "WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)"
)

_ELIGIBLE_EVENT = (
    "e.retention='retained' AND k.state='active' AND k.generation=e.connection_generation "
    "AND k.provider_principal=e.provider_principal AND e.provider_id NOT GLOB ? "
    "AND e.event_kind<>'delete' AND " + RETRACTED_EVENT
)
_JOINS = (
    "LEFT JOIN source_events e ON e.owner_id=c.owner_id AND e.event_id=c.event_id "
    "LEFT JOIN connections k ON k.owner_id=c.owner_id AND k.connection_id=c.connection_id"
)
_FTS_JOIN = "JOIN retrieval_chunks c ON c.seq=retrieval_chunks_fts.rowid"


def _unique_corpora(values: tuple[Corpus, ...]) -> tuple[Corpus, ...]:
    if len(set(values)) != len(values):
        raise ValueError("duplicate corpora are not allowed")
    return values


class ChunkQuery(Record):
    """`connection_ids` narrows the personal corpus only; None means every active connection of
    the owner. `cutoff` is the as-of time: a personal event must have been observed by then and
    other chunks created by then. `now` is the wall time of the request and alone decides expiry:
    a chunk expiring at or before `now` is never returned, whatever the cutoff, so an old cutoff
    cannot bring back an expired offer or page."""

    corpora: Annotated[
        tuple[Corpus, ...], Field(min_length=1, max_length=4), AfterValidator(_unique_corpora)
    ]
    query: Annotated[str, Field(max_length=256)]
    cutoff: UtcDatetime
    now: UtcDatetime
    connection_ids: SelectedConnections | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=CANDIDATE_LIMIT)] = 8

    @model_validator(mode="after")
    def _has_query(self) -> ChunkQuery:
        if not self.query.strip():
            raise ValueError("chunk search needs query text")
        return self


class ChunkHit(Record):
    chunk_id: str
    corpus: Corpus
    source_kind: str
    source_ref: str
    event_id: EventId | None
    connection_id: ConnectionId | None
    span_start: int
    span_end: int
    header: str
    text: str
    scan_flags: tuple[ScanFlag, ...]
    score: float
    rank: int


class ChunkSearchResult(Record):
    hits: tuple[ChunkHit, ...]
    matched: int
    truncated: bool


class TextItem(Record):
    """One source of non-personal text. `label` is the registered site (reference), the task
    family (workflow) or the producing step (observation); `at` is when the text was observed or
    fetched, in `zone`."""

    source_kind: Annotated[str, Field(min_length=1, max_length=64)]
    source_ref: Annotated[str, Field(min_length=1, max_length=256)]
    text: str
    structure: Structure = Structure.DOCUMENT
    label: str | None = None
    title: str | None = None
    at: UtcDatetime
    expires_at: UtcDatetime | None = None
    zone: ZoneKey = OWNER_TIMEZONE

    @model_validator(mode="after")
    def _valid_lifetime(self) -> TextItem:
        if self.expires_at is not None and self.expires_at <= self.at:
            raise ValueError("a source cannot expire before it was observed")
        return self


@dataclass(frozen=True, slots=True)
class IndexReport:
    """`indexed` counts sources whose chunks were written, `unchanged` sources already current,
    `skipped` the event IDs (or source refs) that were not eligible: unknown to this owner, erased,
    on an inactive connection, an owner command, empty or not indexable text."""

    indexed: int
    unchanged: int
    skipped: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Draft:
    span: ChunkSpan
    header: str
    flags: tuple[ScanFlag, ...]


# --- tokens ------------------------------------------------------------------------------------


def _key(word: str) -> str:
    stripped = "".join(
        char for char in unicodedata.normalize("NFD", word) if unicodedata.category(char)[0] != "M"
    )
    return stripped.casefold()


def _words(text: str) -> Iterator[str]:
    start: int | None = None
    for index, char in enumerate(text):
        if char.isalnum() or (start is not None and unicodedata.category(char).startswith("M")):
            if start is None:
                start = index
        elif start is not None:
            yield text[start:index]
            start = None
    if start is not None:
        yield text[start:]


def _query_terms(query: str) -> tuple[str, ...]:
    """Distinct query words (by folded form). Alphanumerics only, so quoting them for FTS5 is
    safe and no query text can reach the match grammar."""
    seen: dict[str, str] = {}
    for word in _words(query):
        if len(word) > MAX_TERM_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "chunk query term is too long")
        seen.setdefault(_key(word), word)
    if not seen:
        raise PaError(ErrorCategory.INVALID_INPUT, "chunk query has no alphanumeric terms")
    if len(seen) > MAX_QUERY_TERMS:
        raise PaError(ErrorCategory.INVALID_INPUT, "chunk query has too many terms")
    return tuple(seen.values())


def _term_counts(text: str) -> Counter[str]:
    return Counter(_key(word) for word in _words(text))


# --- the index ---------------------------------------------------------------------------------


def _in(values: Sequence[object]) -> str:
    return ",".join("?" for _ in values)


def _chunk_id(owner: str, corpus: Corpus, source_ref: str, ordinal: int) -> str:
    digest = hashlib.sha256(
        json.dumps([owner, corpus.value, source_ref, ordinal, CHUNKER_VERSION]).encode("utf-8")
    ).hexdigest()
    return f"chk_{digest[:32]}"


def _chat_label(event: SourceEvent) -> str:
    """A stable label for a chat that does not reveal the provider's chat identifier."""
    digest = hashlib.sha256(f"{event.owner_id}|{event.resource_id}".encode()).hexdigest()
    return f"chat {digest[:_CHAT_LABEL_HEX]}"


def _role(event: SourceEvent) -> AuthorRole:
    """From trusted fields only: the adapter's `from_me` column, then the author handle against
    the connection's principal. Text never decides it."""
    if event.from_me:
        return AuthorRole.OWNER
    if event.author_handle is None:
        return AuthorRole.UNKNOWN
    return (
        AuthorRole.OWNER if event.author_handle == event.provider_principal else AuthorRole.CONTACT
    )


def _drafts(
    text: str,
    structure: Structure,
    header_for: HeaderFields,
    extra_flags: tuple[ScanFlag, ...],
    offset: int,
) -> list[_Draft]:
    header = build_header(header_for)
    long_lines = overlong_line_spans(text)
    drafts: list[_Draft] = []
    for span in chunk_text(text, structure):
        flags = set(scan_text(span.text)) | set(extra_flags)
        if any(start < span.end and end > span.start for start, end in long_lines):
            flags.add(ScanFlag.LONG_LINE)
        drafts.append(
            _Draft(
                ChunkSpan(span.ordinal, span.start + offset, span.end + offset, span.text),
                header,
                tuple(flag for flag in ScanFlag if flag in flags),
            )
        )
    return drafts


def _personal_drafts(row: sqlite3.Row) -> list[_Draft]:
    event = event_from_row(row)
    body: str = row["body"]
    if content_hash(body) != event.content_hash:
        return []
    provider: str = row["provider"]
    text, offset = body, 0
    if provider == WHATSAPP_PROVIDER and row["legacy_header"]:
        # Only an event stored before migration 019 starts with the adapter's flags line, which
        # is metadata and never searchable text. A newer body is the message verbatim, even when
        # it begins with header-looking text; its flags are the columns.
        split = split_message_header(body, provider=provider)
        if split is not None:
            _, text = split
            offset = len(body) - len(text)
    anchor = event.anchor
    subject: str | None = None
    extra: tuple[ScanFlag, ...] = ()
    label: str | None = None
    if event.event_kind is EventKind.EMAIL:
        kind, structure = "email", Structure.DOCUMENT
        subject = text.split("\n", 1)[0]
        extra = scan_text(subject)
    elif event.event_kind is EventKind.CALENDAR_CHANGE:
        kind, structure = "calendar", Structure.MESSAGE
    else:
        kind, structure = provider, Structure.MESSAGE
        label = _chat_label(event)
    fields = HeaderFields(
        corpus=Corpus.PERSONAL,
        source_kind=kind,
        label=label,
        subject=subject,
        role=_role(event),
        day=anchor.local_date(),
        zone=anchor.zone,
    )
    return _drafts(text, structure, fields, extra, offset)


class ChunkIndex:
    def __init__(self, store: Store) -> None:
        self._store = store

    # --- indexing -------------------------------------------------------------------------

    def index_personal(self, ctx: TrustedContext, event_ids: Sequence[EventId]) -> IndexReport:
        """Chunk the given events. Only retained events on an active connection at its current
        generation, with a stored body, that are not owner commands and not another owner's."""
        ids = tuple(dict.fromkeys(event_ids))
        if len(ids) > MAX_INDEX_BATCH:
            raise PaError(ErrorCategory.INVALID_INPUT, "too many events to index in one call")
        if not ids:
            return IndexReport(0, 0, ())
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT e.*, k.provider AS provider, b.body AS body FROM source_events e "  # noqa: S608 - placeholders only
                "JOIN connections k ON k.owner_id=e.owner_id AND k.connection_id=e.connection_id "
                "JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash "
                f"WHERE e.owner_id=? AND e.event_id IN ({_in(ids)}) AND {_ELIGIBLE_EVENT} "
                "AND length(b.body) BETWEEN 1 AND ? AND instr(b.body, char(0))=0 "
                "ORDER BY e.seq",
                (ctx.owner_id, *ids, OWNER_COMMAND_PROVIDER_PREFIX + "*", MAX_SOURCE_CHARS),
            ).fetchall()
        prepared = [(row, _personal_drafts(row)) for row in rows]
        indexed = unchanged = 0
        done: set[str] = set()
        with self._store.writer.transaction() as conn:
            for row, drafts in prepared:
                if not drafts:
                    continue
                # An erasure or a connection change may have landed since the read.
                still = conn.execute(
                    "SELECT 1 FROM source_events e "  # noqa: S608 - fixed predicate, no caller SQL
                    "JOIN connections k ON k.owner_id=e.owner_id "
                    "AND k.connection_id=e.connection_id "
                    "JOIN source_bodies b ON b.owner_id=e.owner_id "
                    "AND b.content_hash=e.content_hash "
                    "WHERE e.owner_id=? AND e.event_id=? AND e.content_hash=? "
                    f"AND {_ELIGIBLE_EVENT}",
                    (
                        ctx.owner_id,
                        row["event_id"],
                        row["content_hash"],
                        OWNER_COMMAND_PROVIDER_PREFIX + "*",
                    ),
                ).fetchone()
                if still is None:
                    continue
                result = _store_source(
                    conn,
                    ctx.owner_id,
                    Corpus.PERSONAL,
                    row["event_id"],
                    drafts,
                    source_kind=_kind_of(row),
                    created_at=row["observed_at"],
                    expires_at=None,
                    binding=(row["connection_id"], row["connection_generation"], row["event_id"]),
                )
                done.add(row["event_id"])
                if result:
                    indexed += 1
                else:
                    unchanged += 1
        return IndexReport(indexed, unchanged, tuple(i for i in ids if i not in done))

    def index_texts(
        self, ctx: TrustedContext, corpus: Corpus, items: Sequence[TextItem]
    ) -> IndexReport:
        """Index observation, reference or workflow text. Personal text arrives only through
        `index_personal`, which ties it to a source event and its retention."""
        if corpus is Corpus.PERSONAL:
            raise PaError(ErrorCategory.INVALID_INPUT, "personal text is indexed from events")
        if len(items) > MAX_INDEX_BATCH:
            raise PaError(ErrorCategory.INVALID_INPUT, "too many sources to index in one call")
        prepared: list[tuple[TextItem, list[_Draft]]] = []
        for item in items:
            if "\x00" in item.text or len(item.text) > MAX_SOURCE_CHARS:
                raise PaError(ErrorCategory.INVALID_INPUT, "source text is not indexable")
            try:
                item.text.encode("utf-8")
            except UnicodeEncodeError:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "source text is not valid text"
                ) from None
            fields = HeaderFields(
                corpus=corpus,
                source_kind=item.source_kind if corpus is Corpus.OBSERVATION else None,
                label=item.label,
                title=item.title,
                day=item.at.astimezone(ZoneInfo(item.zone)).date(),
                zone=item.zone,
                fetched=corpus is Corpus.REFERENCE,
            )
            extra = scan_text(" ".join(part for part in (item.label, item.title) if part))
            prepared.append((item, _drafts(item.text, item.structure, fields, extra, 0)))
        indexed = unchanged = 0
        skipped: list[str] = []
        with self._store.writer.transaction() as conn:
            for item, drafts in prepared:
                if not drafts:
                    skipped.append(item.source_ref)
                    continue
                result = _store_source(
                    conn,
                    ctx.owner_id,
                    corpus,
                    item.source_ref,
                    drafts,
                    source_kind=clean_field(item.source_kind) or "unknown",
                    created_at=to_text(item.at),
                    expires_at=None if item.expires_at is None else to_text(item.expires_at),
                    binding=None,
                )
                if result:
                    indexed += 1
                else:
                    unchanged += 1
        return IndexReport(indexed, unchanged, tuple(skipped))

    def purge_expired(self, ctx: TrustedContext, now: datetime) -> int:
        """Delete this owner's chunks whose lifetime ended at or before `now`; returns how many.
        Text is gone from the FTS copy too, and the WAL is checkpointed so it does not linger."""
        with self._store.writer.transaction() as conn:
            deleted = conn.execute(
                "DELETE FROM retrieval_chunks WHERE owner_id=? AND expires_at IS NOT NULL "
                "AND expires_at<=?",
                (ctx.owner_id, to_text(now)),
            ).rowcount
        if deleted:
            self._store.writer.checkpoint()
        return deleted

    # --- search ---------------------------------------------------------------------------

    def search(self, ctx: TrustedContext, query: ChunkQuery) -> ChunkSearchResult:
        terms = _query_terms(query.query)
        scope, params = _scope_sql(ctx, query)
        match_all = " OR ".join(f'"{term}"' for term in terms)
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")  # one snapshot for the counts and the candidates
            try:
                total, average = conn.execute(
                    "SELECT count(*), avg(c.lexical_length) FROM retrieval_chunks c "  # noqa: S608 - code-owned SQL, bound values
                    f"{_JOINS} {scope}",
                    params,
                ).fetchone()
                if not total:
                    return ChunkSearchResult(hits=(), matched=0, truncated=False)
                frequencies = {
                    _key(term): conn.execute(
                        f"SELECT count(*) FROM retrieval_chunks_fts {_FTS_JOIN} {_JOINS} "  # noqa: S608 - code-owned SQL, bound values
                        f"{scope} AND retrieval_chunks_fts MATCH ?",
                        [*params, f'"{term}"'],
                    ).fetchone()[0]
                    for term in terms
                }
                rows = conn.execute(
                    "SELECT c.seq, c.chunk_id, c.corpus, c.source_kind, c.source_ref, c.event_id, "  # noqa: S608 - code-owned SQL, bound values
                    "c.connection_id, c.span_start, c.span_end, c.header, c.text, c.scan_flags, "
                    f"c.lexical_length FROM retrieval_chunks_fts {_FTS_JOIN} {_JOINS} "
                    f"{scope} AND retrieval_chunks_fts MATCH ? ORDER BY c.seq DESC LIMIT ?",
                    [*params, match_all, SCAN_LIMIT + 1],
                ).fetchall()
            finally:
                conn.execute("ROLLBACK")
        truncated = len(rows) > SCAN_LIMIT
        rows = rows[:SCAN_LIMIT]
        scored = sorted(
            ((_bm25(row, frequencies, total, average), row) for row in rows),
            key=lambda pair: (-pair[0], pair[1]["chunk_id"]),
        )
        hits = tuple(_hit(row, score, rank) for rank, (score, row) in enumerate(scored, 1))
        return ChunkSearchResult(
            hits=hits[: query.limit],
            matched=len(rows),
            truncated=truncated or len(hits) > query.limit,
        )


def _kind_of(row: sqlite3.Row) -> str:
    if row["event_kind"] == EventKind.EMAIL.value:
        return "email"
    if row["event_kind"] == EventKind.CALENDAR_CHANGE.value:
        return "calendar"
    return clean_field(row["provider"], cap=32) or "unknown"


def _scope_sql(ctx: TrustedContext, query: ChunkQuery) -> tuple[str, list[Any]]:
    """The WHERE clause every statement of one search shares, so the counts, the document
    frequencies and the candidates all describe the same owner-scoped set."""
    clauses = [
        "c.owner_id=?",
        f"c.corpus IN ({_in(query.corpora)})",
        "(c.expires_at IS NULL OR c.expires_at>?)",
        "(c.corpus='personal' OR c.created_at<=?)",
    ]
    cutoff = to_text(query.cutoff)
    params: list[Any] = [
        ctx.owner_id,
        *(corpus.value for corpus in query.corpora),
        to_text(query.now),
        cutoff,
    ]
    personal = [
        "e.retention='retained'",
        RETRACTED_EVENT,
        "k.state='active'",
        "k.generation=c.connection_generation",
        "e.connection_generation=c.connection_generation",
        "k.provider_principal=e.provider_principal",
        "e.provider_id NOT GLOB ?",
        "e.observed_at<=?",
    ]
    params.extend([OWNER_COMMAND_PROVIDER_PREFIX + "*", cutoff])
    if query.connection_ids is not None:
        personal.append(f"c.connection_id IN ({_in(query.connection_ids)})")
        params.extend(query.connection_ids)
    clauses.append(f"(c.corpus<>'personal' OR ({' AND '.join(personal)}))")
    return "WHERE " + " AND ".join(clauses), params


def _bm25(row: sqlite3.Row, frequencies: dict[str, int], total: int, average: float) -> float:
    in_header = _term_counts(row["header"])
    in_text = _term_counts(row["text"])
    length = row["lexical_length"]
    score = 0.0
    for key, frequency in frequencies.items():
        weighted = HEADER_WEIGHT * in_header[key] + in_text[key]
        if not frequency or not weighted:
            continue
        idf = math.log(1 + (total - frequency + 0.5) / (frequency + 0.5))
        norm = BM25_K1 * (1 - BM25_B + BM25_B * length / average)
        score += idf * weighted * (BM25_K1 + 1) / (weighted + norm)
    return score


def _hit(row: sqlite3.Row, score: float, rank: int) -> ChunkHit:
    return ChunkHit(
        chunk_id=row["chunk_id"],
        corpus=Corpus(row["corpus"]),
        source_kind=row["source_kind"],
        source_ref=row["source_ref"],
        event_id=None if row["event_id"] is None else EventId(row["event_id"]),
        connection_id=None if row["connection_id"] is None else ConnectionId(row["connection_id"]),
        span_start=row["span_start"],
        span_end=row["span_end"],
        header=row["header"],
        text=row["text"],
        scan_flags=tuple(ScanFlag(flag) for flag in json.loads(row["scan_flags"])),
        score=score,
        rank=rank,
    )


def _store_source(
    conn: sqlite3.Connection,
    owner_id: str,
    corpus: Corpus,
    source_ref: str,
    drafts: list[_Draft],
    *,
    source_kind: str,
    created_at: str,
    expires_at: str | None,
    binding: tuple[str, int, str] | None,
) -> bool:
    """Write one source's chunks. True when rows were written, False when the stored chunks
    already matched (only a newer expiry is applied). Runs inside the caller's transaction."""
    connection_id, generation, event_id = binding if binding else (None, None, None)
    new = [
        (
            draft.span.ordinal,
            draft.span.start,
            draft.span.end,
            content_hash(draft.span.text),
            draft.header,
            json.dumps([flag.value for flag in draft.flags]),
            generation,
        )
        for draft in drafts
    ]
    old = [
        tuple(row)
        for row in conn.execute(
            "SELECT ordinal, span_start, span_end, content_hash, header, scan_flags, "
            "connection_generation FROM retrieval_chunks "
            "WHERE owner_id=? AND corpus=? AND source_ref=? AND chunker_version=? ORDER BY ordinal",
            (owner_id, corpus.value, source_ref, CHUNKER_VERSION),
        )
    ]
    if old == new:
        conn.execute(
            "UPDATE retrieval_chunks SET expires_at=? WHERE owner_id=? AND corpus=? "
            "AND source_ref=? AND expires_at IS NOT ?",
            (expires_at, owner_id, corpus.value, source_ref, expires_at),
        )
        return False
    conn.execute(
        "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus=? AND source_ref=?",
        (owner_id, corpus.value, source_ref),
    )
    for draft in drafts:
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref, "
            "event_id, connection_id, connection_generation, ordinal, span_start, span_end, "
            "header, text, content_hash, lexical_length, scan_flags, chunker_version, created_at, "
            "expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _chunk_id(owner_id, corpus, source_ref, draft.span.ordinal),
                owner_id,
                corpus.value,
                source_kind,
                source_ref,
                event_id,
                connection_id,
                generation,
                draft.span.ordinal,
                draft.span.start,
                draft.span.end,
                draft.header,
                draft.span.text,
                content_hash(draft.span.text),
                max(
                    1,
                    sum(1 for _ in _words(draft.header)) + sum(1 for _ in _words(draft.span.text)),
                ),
                json.dumps([flag.value for flag in draft.flags]),
                CHUNKER_VERSION,
                created_at,
                expires_at,
            ),
        )
    return True
