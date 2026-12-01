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

Candidate selection (D4.13). BM25 is computed over at most SCAN_LIMIT candidates, and which ones
they are is decided per query word, not by recency: first the chunks holding every query word
that occurs in the scope, then each remaining word's newest matches with the rarest word first
(an equal share of the free slots, a word with fewer matches leaving its share to the next). One
frequent word therefore cannot push an older chunk with the rare word out of the candidates.
For a search of the owner's messages only, Portuguese and English stop words are dropped from the
query first (`memory/stopwords.py`); other corpora are matched on every word.

Erasure is done by triggers (migration 016) and, for expiry, by `purge_expired`. Personal text is
stored byte for byte; the ingestion scan only adds flags.

Hybrid search (D4.9). `hybrid_search` runs the lexical lane above and a dense lane over the same
scoped candidate set, in one read snapshot, and fuses them with RRF (k=60). The dense lane reads
only vectors of the one generation that matches the current embedder, joined to the same scope
clause, so a chunk outside the scope has no way into either lane whatever its vector says. The
query is embedded before the snapshot opens (a network call never runs inside a transaction). A
lane that cannot run, or a vector that is missing, never fails the search: the result is the other
lane's and says why it is degraded. Exact IDs named in the query (a provider ID, an event ID, an
observation source ref, an obligation ID) are looked up inside the same scope and pinned first.
`HybridEvidenceRetriever` adapts the fused result to the evidence contract the context builder
reads, hydrating every excerpt from the canonical body.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from enum import StrEnum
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
    EvidenceExcerpt,
    EvidenceRef,
    EvidenceSearchResult,
    IndexStatus,
    Record,
    RetrievalQuery,
    SelectedConnections,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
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
from pa.memory.dense import (
    MAX_CACHED_VECTORS,
    DenseIndex,
    QueryVector,
    generation_id_for,
    order_by_score,
)
from pa.memory.evidence import OBSERVED_LABEL, OBSERVED_PROVIDER_PREFIX, is_observed
from pa.memory.fusion import Fused, rrf
from pa.memory.ingest_scan import ScanFlag, overlong_line_spans, scan_text
from pa.memory.retrieval import (
    _BODY_BOUNDED,
    _SOURCE_ROWS,
    CANDIDATE_LIMIT,
    EvidenceRetriever,
    Neighbour,
    _checked,
    _scope,
    _unavailable,
    _window_start,
    chat_neighbours,
)
from pa.memory.stopwords import content_words

SCAN_LIMIT = 512
# Exact cosine over this many scoped vectors (the newest ones when the scope holds more) is a
# matrix product over the dense index's vector cache; more than this is reported as a capped,
# degraded dense lane. Raised from 8,192 with the cache (D4.14b).
DENSE_SCAN_LIMIT = MAX_CACHED_VECTORS
LANE_TOP = CANDIDATE_LIMIT
# At most this many chunks, in total, may precede the ranked results as pins.
MAX_PINNED = 2
MAX_EXACT_TOKENS = 16
# Crowding limits applied after fusion and before the result limit: one source (a long
# email, a page) cannot fill the result with its own chunks, and a text that appears in
# many sources (a hub, a forwarded copy) appears once.
MAX_CHUNKS_PER_SOURCE = 2
# The only identifiers a query's own words may pin: the event and obligation IDs this system
# issues (`new_id`). Words in a query can come from source text, so any other word, including a
# provider's message ID, pins nothing unless the trusted caller passes it as an exact ID.
_ISSUED_ID = re.compile(r"(?:evt|obl)_[0-9a-f]{32}")
_EDGE_PUNCTUATION = ".,;:!?()[]{}<>\"'`"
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
    "e.retention='retained' AND e.body_ref IS NOT 'dropped' AND k.state='active' "
    "AND k.generation=e.connection_generation "
    "AND k.provider_principal=e.provider_principal AND e.provider_id NOT GLOB ? "
    "AND e.event_kind<>'delete' AND " + RETRACTED_EVENT
)
_JOINS = (
    "LEFT JOIN source_events e ON e.owner_id=c.owner_id AND e.event_id=c.event_id "
    "LEFT JOIN connections k ON k.owner_id=c.owner_id AND k.connection_id=c.connection_id"
)
# CROSS JOIN, not JOIN: SQLite never reorders across it, so the text index is read first and each
# match is one primary-key lookup. With a plain JOIN and no statistics (nothing runs ANALYZE) the
# planner walked every chunk in the scope and probed the text index once per chunk, which made a
# one-corpus search take seconds on a few thousand chunks.
_FTS_JOIN = "CROSS JOIN retrieval_chunks c ON c.seq=retrieval_chunks_fts.rowid"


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
        tuple[Corpus, ...], Field(min_length=1, max_length=5), AfterValidator(_unique_corpora)
    ]
    query: Annotated[str, Field(max_length=256)]
    cutoff: UtcDatetime
    now: UtcDatetime
    connection_ids: SelectedConnections | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=CANDIDATE_LIMIT)] = 8
    # Personal events observed before this are out of scope (the context request's
    # `history_since`). None changes nothing.
    since: UtcDatetime | None = None
    # The day range of a question ("last Tuesday") as a half-open interval of the message's own
    # time (`source_at`, from its anchor), not of when it was ingested. It narrows personal
    # messages only; a message whose anchor has no usable instant is outside any range.
    source_from: UtcDatetime | None = None
    source_until: UtcDatetime | None = None

    @model_validator(mode="after")
    def _has_query(self) -> ChunkQuery:
        if not self.query.strip():
            raise ValueError("chunk search needs query text")
        if self.since is not None and self.since > self.cutoff:
            raise ValueError("chunk search interval is reversed")
        if (
            self.source_from is not None
            and self.source_until is not None
            and self.source_from >= self.source_until
        ):
            raise ValueError("chunk search source range is empty or reversed")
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
    ordinal: int = 0


class ChunkSearchResult(Record):
    hits: tuple[ChunkHit, ...]
    matched: int
    truncated: bool


class DegradedReason(StrEnum):
    """Why a hybrid result is not the full fusion. None of these is an error: the result is
    still the best the available lanes could give."""

    EMBEDDER_UNAVAILABLE = "embedder_unavailable"
    NO_GENERATION = "no_generation"
    MISSING_VECTORS = "missing_vectors"
    LEXICAL_SCAN_CAPPED = "lexical_scan_capped"
    DENSE_SCAN_CAPPED = "dense_scan_capped"
    LEXICAL_QUERY_TRUNCATED = "lexical_query_truncated"


class HybridSearchResult(Record):
    """`hits` are in fused order with `score` the RRF score; pinned exact-ID chunks lead. The lane
    lists are the chunk IDs each lane ranked (best first, at most 64), for diagnostics and the
    evaluation. `scoped_chunks` is how many chunks the scope admitted."""

    hits: tuple[ChunkHit, ...]
    matched: int
    truncated: bool
    scoped_chunks: int = 0
    degraded_reasons: tuple[DegradedReason, ...] = ()
    generation_id: int | None = None
    lexical_chunk_ids: tuple[str, ...] = ()
    dense_chunk_ids: tuple[str, ...] = ()
    pinned_chunk_ids: tuple[str, ...] = ()

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons)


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
class MemoryEntry:
    """The index entry of one typed record. `source_ref` names the record by identity
    (`fact:<id>` or `obligation:<id>`); `texts` are the words that help find it, one chunk each
    (the lines of an owner-profile section are separate chunks); `at` is when the record became
    known, the time the as-of cutoff compares with. The words are never shown to a model."""

    source_ref: str
    source_kind: str
    texts: tuple[str, ...]
    at: datetime
    source_at: datetime | None = None
    zone: str = OWNER_TIMEZONE


@dataclass(frozen=True, slots=True)
class MemorySyncReport:
    indexed: int
    unchanged: int
    removed: int


_MEMORY_REF = re.compile(r"(?:fact|obligation):[A-Za-z0-9_-]{1,128}")
MEMORY_TEXT_CHARS = 480
MAX_MEMORY_ENTRIES = 5000
MAX_MEMORY_LINES = 16


@dataclass(frozen=True, slots=True)
class _Draft:
    span: ChunkSpan
    header: str
    flags: tuple[ScanFlag, ...]


SOURCE_AT_EARLIEST = datetime(1970, 1, 1, tzinfo=UTC)
SOURCE_AT_LATEST = datetime(2200, 12, 31, 23, 59, 59, tzinfo=UTC)


# The same band as `anchor_source_at`, as text for the backfill's SQL. A date-only anchor sits at
# its zone's local midnight, up to a day away from the date, so the date bounds keep a day clear
# of the band's ends: nothing selected can end up outside the band, and nothing is selected twice.
_BACKFILL_AT_FROM = "1970-01-01T00:00:00"
_BACKFILL_AT_TO = "2200-12-31T23:59:59"
_BACKFILL_DAY_FROM = "1970-01-02"
_BACKFILL_DAY_TO = "2200-12-31"


def anchor_source_at(anchor: TemporalAnchor) -> datetime | None:
    """The instant a message says it was sent: the anchor's own instant, or the local midnight
    that starts the anchor's day when only a date (and its zone) is known. None when the anchor
    does not say, so the message is outside every source-time range instead of guessed into one."""
    instant: datetime | None = None
    if anchor.precision is TemporalPrecision.INSTANT and anchor.at is not None:
        instant = anchor.at
    elif anchor.precision is TemporalPrecision.DATE and anchor.day is not None and anchor.zone:
        try:
            instant = datetime.combine(
                anchor.day, time.min, tzinfo=ZoneInfo(anchor.zone)
            ).astimezone(UTC)
        except (ValueError, OverflowError, LookupError):
            return None
    # The anchor is a provider's claim. A year far from now is a corrupt or hostile timestamp: it
    # would not even format into the fixed column pattern, and one such message must not stop the
    # indexing of every message after it. It is simply outside every range.
    if instant is None or not SOURCE_AT_EARLIEST <= instant <= SOURCE_AT_LATEST:
        return None
    return instant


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


def _all_query_terms(query: str) -> tuple[str, ...]:
    """Every distinct query word (by folded form), in order. Alphanumerics only, so quoting them
    for FTS5 is safe and no query text can reach the match grammar."""
    seen: dict[str, str] = {}
    for word in _words(query):
        if len(word) > MAX_TERM_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "chunk query term is too long")
        seen.setdefault(_key(word), word)
    if not seen:
        raise PaError(ErrorCategory.INVALID_INPUT, "chunk query has no alphanumeric terms")
    return tuple(seen.values())


def _is_personal_only(query: ChunkQuery) -> bool:
    """Stop words are dropped only from a search of the owner's own messages, whose queries are
    questions in prose. Workflow, reference and observation text is matched on exact terms: a
    workflow request such as "flight search site a" must keep the letter that names its site."""
    return query.corpora == (Corpus.PERSONAL,)


def _query_terms(query: str, *, stop_words: bool = True) -> tuple[str, ...]:
    """The lexical profile's terms: more than MAX_QUERY_TERMS distinct words is refused (the
    raw count, as before), then the stop words are dropped from what is searched."""
    terms = _all_query_terms(query)
    if len(terms) > MAX_QUERY_TERMS:
        raise PaError(ErrorCategory.INVALID_INPUT, "chunk query has too many terms")
    return content_words(terms) if stop_words else terms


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
    if is_observed(event.provider_id):
        return AuthorRole.UNKNOWN  # what a page showed is never the owner's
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


def _source_at_text(row: sqlite3.Row) -> str | None:
    instant = anchor_source_at(event_from_row(row).anchor)
    return None if instant is None else to_text(instant)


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
    elif is_observed(event.provider_id):
        kind, structure = OBSERVED_LABEL, Structure.MESSAGE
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


_REDACTED_OBLIGATION_TITLE = "Source erased"  # what the erasure redaction of migration 010 leaves


def _memory_ref_dead(conn: sqlite3.Connection, owner_id: str, source_ref: str) -> bool:
    """True when the record a memory entry names is known to be gone: a fact that is erased,
    superseded or whose support was retracted, an obligation whose title was redacted. A record
    that does not exist is not "dead" here (a caller may index an entry ahead of its record)."""
    kind, _, record_id = source_ref.partition(":")
    if kind == "fact":
        row = conn.execute(
            "SELECT f.erased=1 OR EXISTS (SELECT 1 FROM fact_supersessions s "
            "WHERE s.owner_id=f.owner_id AND s.target_fact_id=f.fact_id) OR EXISTS ("
            "SELECT 1 FROM fact_supports p JOIN source_retractions r "
            "ON r.owner_id=p.owner_id AND r.event_id=p.source_event_id "
            "WHERE p.owner_id=f.owner_id AND p.fact_id=f.fact_id) "
            "FROM fact_changes f WHERE f.owner_id=? AND f.fact_id=?",
            (owner_id, record_id),
        ).fetchone()
        return bool(row and row[0])
    if kind == "obligation":
        row = conn.execute(
            "SELECT title FROM obligations WHERE owner_id=? AND obligation_id=?",
            (owner_id, record_id),
        ).fetchone()
        return bool(row and row[0] == _REDACTED_OBLIGATION_TITLE)
    return False


def _sweep_dead_memory(conn: sqlite3.Connection, owner_id: str) -> int:
    """Delete the owner's memory chunks whose record is dead (see `_memory_ref_dead`); the
    full-text copy and the vectors go with them. Returns how many records were swept."""
    refs = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT source_ref FROM retrieval_chunks WHERE owner_id=? AND corpus='memory'",
            (owner_id,),
        )
    ]
    dead = [ref for ref in refs if _memory_ref_dead(conn, owner_id, ref)]
    for ref in dead:
        conn.execute(
            "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus='memory' AND source_ref=?",
            (owner_id, ref),
        )
    return len(dead)


class ChunkIndex:
    """`dense` adds the vector lane. With `embed_on_index` (the default) every indexing call ends
    by embedding the owner's chunks that lack a vector, after its write transaction has closed;
    an embedder failure there never fails the indexing (the chunks stay pending)."""

    def __init__(
        self, store: Store, dense: DenseIndex | None = None, *, embed_on_index: bool = True
    ) -> None:
        self._store = store
        self._dense = dense
        self._embed_on_index = embed_on_index

    @property
    def dense(self) -> DenseIndex | None:
        return self._dense

    def _embed_pending(self, ctx: TrustedContext) -> None:
        if self._dense is not None and self._embed_on_index:
            self._dense.embed_pending(ctx)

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
                    source_at=_source_at_text(row),
                )
                done.add(row["event_id"])
                if result:
                    indexed += 1
                else:
                    unchanged += 1
        self._embed_pending(ctx)
        return IndexReport(indexed, unchanged, tuple(i for i in ids if i not in done))

    def index_missing_personal(
        self, ctx: TrustedContext, limit: int = MAX_INDEX_BATCH
    ) -> IndexReport:
        """Index the owner's eligible events that have no chunks yet, oldest first, at most
        `limit` per call. The catch-up the supervisor runs after a sync publication; repeat until
        `indexed` is 0.

        An event whose text yields no chunk (blank, or a body that no longer matches its hash)
        keeps having none, so it is offered again by a naive "first N without chunks" query and
        256 of them would hide every later message for good. The walk therefore goes by position:
        it moves past such events and stops only after `limit` events were indexed or the table
        has none left (D4.13). `skipped` is capped at one batch of IDs."""
        if not 1 <= limit <= MAX_INDEX_BATCH:
            raise PaError(ErrorCategory.INVALID_INPUT, "index batch size is outside the limits")
        indexed = unchanged = 0
        skipped: list[str] = []
        after = 0
        while indexed + unchanged < limit:
            with self._store.db.reader() as conn:
                rows = conn.execute(
                    "SELECT e.seq, e.event_id FROM source_events e "  # noqa: S608 - code-owned SQL, bound values
                    "JOIN connections k ON k.owner_id=e.owner_id "
                    "AND k.connection_id=e.connection_id "
                    "JOIN source_bodies b ON b.owner_id=e.owner_id "
                    "AND b.content_hash=e.content_hash "
                    f"WHERE e.owner_id=? AND {_ELIGIBLE_EVENT} "
                    "AND length(b.body) BETWEEN 1 AND ? AND instr(b.body, char(0))=0 "
                    # ASCII whitespace only: a cheap first cut; the walk handles the rest.
                    "AND trim(b.body, ' ' || char(9) || char(10) || char(11) || char(12) "
                    "|| char(13))<>'' "
                    "AND e.seq>? "
                    "AND NOT EXISTS (SELECT 1 FROM retrieval_chunks c "
                    "WHERE c.owner_id=e.owner_id AND c.event_id=e.event_id) "
                    "ORDER BY e.seq LIMIT ?",
                    (
                        ctx.owner_id,
                        OWNER_COMMAND_PROVIDER_PREFIX + "*",
                        MAX_SOURCE_CHARS,
                        after,
                        limit - indexed - unchanged,
                    ),
                ).fetchall()
            if not rows:
                break
            after = rows[-1]["seq"]
            report = self.index_personal(ctx, [EventId(row["event_id"]) for row in rows])
            indexed += report.indexed
            unchanged += report.unchanged
            skipped.extend(report.skipped[: MAX_INDEX_BATCH - len(skipped)])
        # The same catch-up gives chunks written before migration 026 their message time.
        self.backfill_source_at(ctx, limit)
        return IndexReport(indexed, unchanged, tuple(skipped))

    def index_memory(
        self, ctx: TrustedContext, entries: Sequence[MemoryEntry], *, complete: bool = False
    ) -> MemorySyncReport:
        """Write the `memory` corpus entries of typed records. Idempotent per record: unchanged
        words leave the rows (and their vectors) alone, changed words replace them. With
        `complete` the given entries are the owner's whole current set and every other memory
        chunk is deleted, which is how a record that went stale between two syncs (a retraction, a
        redaction, a state change the triggers do not name) leaves the index. The words are
        cleaned and capped like a header field; the scan flags are stored as for any chunk."""
        if len(entries) > MAX_MEMORY_ENTRIES:
            raise PaError(ErrorCategory.INVALID_INPUT, "too many memory records to index")
        prepared: list[tuple[MemoryEntry, list[_Draft]]] = []
        for entry in entries:
            if not _MEMORY_REF.fullmatch(entry.source_ref):
                raise PaError(ErrorCategory.INVALID_INPUT, "memory record reference is malformed")
            drafts: list[_Draft] = []
            kind = clean_field(entry.source_kind) or "record"
            fields = HeaderFields(
                corpus=Corpus.MEMORY,
                source_kind=kind,
                day=entry.at.astimezone(ZoneInfo(entry.zone)).date(),
                zone=entry.zone,
            )
            header = build_header(fields)
            for text in entry.texts[:MAX_MEMORY_LINES]:
                cleaned = clean_field(text, cap=MEMORY_TEXT_CHARS)
                if not cleaned:
                    continue
                drafts.append(
                    _Draft(
                        ChunkSpan(len(drafts), 0, len(cleaned), cleaned),
                        header,
                        scan_text(cleaned),
                    )
                )
            prepared.append((entry, drafts))
        indexed = unchanged = removed = 0
        with self._store.writer.transaction() as conn:
            live: set[str] = set()
            # A record can be erased, superseded or retracted between the caller's read and this
            # write; the triggers then found no chunk to delete. The state is read again here, in
            # the writer's own transaction (nothing can change under it), so a dead record is not
            # written and a dead chunk that an earlier racing write left behind is swept out.
            removed += _sweep_dead_memory(conn, ctx.owner_id)
            for entry, drafts in prepared:
                if not drafts or _memory_ref_dead(conn, ctx.owner_id, entry.source_ref):
                    continue
                live.add(entry.source_ref)
                written = _store_source(
                    conn,
                    ctx.owner_id,
                    Corpus.MEMORY,
                    entry.source_ref,
                    drafts,
                    source_kind=clean_field(entry.source_kind) or "record",
                    created_at=to_text(entry.at),
                    expires_at=None,
                    binding=None,
                    source_at=None if entry.source_at is None else to_text(entry.source_at),
                )
                if written:
                    indexed += 1
                else:
                    unchanged += 1
            if complete:
                stale = [
                    row[0]
                    for row in conn.execute(
                        "SELECT DISTINCT source_ref FROM retrieval_chunks "
                        "WHERE owner_id=? AND corpus='memory'",
                        (ctx.owner_id,),
                    )
                    if row[0] not in live
                ]
                for ref in stale:
                    conn.execute(
                        "DELETE FROM retrieval_chunks "
                        "WHERE owner_id=? AND corpus='memory' AND source_ref=?",
                        (ctx.owner_id, ref),
                    )
                removed += len(stale)
        if removed:
            self._store.writer.checkpoint()
        self._embed_pending(ctx)
        return MemorySyncReport(indexed, unchanged, removed)

    def backfill_source_at(self, ctx: TrustedContext, limit: int = MAX_INDEX_BATCH) -> int:
        """Give the owner's personal chunks that predate migration 026 the message time of their
        event (its anchor), at most `limit` events per call, oldest first; returns how many events
        were updated. Only the time column changes, so no text is re-chunked and no vector is
        lost. Events whose anchor says nothing usable are never selected (the SQL filters on the
        anchor's precision and zone), so they cannot hold up the later ones."""
        if not 1 <= limit <= MAX_INDEX_BATCH:
            raise PaError(ErrorCategory.INVALID_INPUT, "backfill batch size is outside the limits")
        done = 0
        after = 0
        while done < limit:
            with self._store.db.reader() as conn:
                rows = conn.execute(
                    "SELECT min(c.seq) AS seq, c.event_id AS event_id, "
                    "e.anchor_json AS anchor_json "
                    "FROM retrieval_chunks c JOIN source_events e "
                    "ON e.owner_id=c.owner_id AND e.event_id=c.event_id "
                    "WHERE c.owner_id=? AND c.corpus='personal' AND c.source_at IS NULL "
                    "AND c.seq>? "
                    # The year band is part of the selection: a row that can never be filled
                    # (an absurd year is outside every range) must not be selected again and
                    # again, or enough of them would take every batch and starve the valid ones.
                    # ISO text compares like time for four-digit years.
                    "AND ((json_extract(e.anchor_json, '$.precision')='instant' "
                    "AND json_extract(e.anchor_json, '$.at')>=? "
                    "AND json_extract(e.anchor_json, '$.at')<?) "
                    "OR (json_extract(e.anchor_json, '$.precision')='date' "
                    "AND json_extract(e.anchor_json, '$.zone') IS NOT NULL "
                    "AND json_extract(e.anchor_json, '$.day')>=? "
                    "AND json_extract(e.anchor_json, '$.day')<?)) "
                    "GROUP BY c.event_id ORDER BY min(c.seq) LIMIT ?",
                    (
                        ctx.owner_id,
                        after,
                        _BACKFILL_AT_FROM,
                        _BACKFILL_AT_TO,
                        _BACKFILL_DAY_FROM,
                        _BACKFILL_DAY_TO,
                        limit - done,
                    ),
                ).fetchall()
            if not rows:
                break
            after = rows[-1]["seq"]
            updates: list[tuple[str, str]] = []
            for row in rows:
                try:
                    anchor = TemporalAnchor.model_validate_json(row["anchor_json"])
                except ValueError:
                    continue
                instant = anchor_source_at(anchor)
                if instant is not None:
                    updates.append((to_text(instant), row["event_id"]))
            with self._store.writer.transaction() as conn:
                for text, event_id in updates:
                    conn.execute(
                        "UPDATE retrieval_chunks SET source_at=? WHERE owner_id=? AND event_id=? "
                        "AND corpus='personal' AND source_at IS NULL",
                        (text, ctx.owner_id, event_id),
                    )
            done += len(rows)
        return done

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
        self._embed_pending(ctx)
        return IndexReport(indexed, unchanged, tuple(skipped))

    def purge_expired(
        self, ctx: TrustedContext, now: datetime, *, corpus: Corpus | None = None
    ) -> int:
        """Delete this owner's chunks whose lifetime ended at or before `now`; returns how many.
        Text is gone from the FTS copy too, the vectors go with their chunks (foreign-key
        cascade), and the WAL is checkpointed so it does not linger. `corpus` narrows the purge
        to one corpus: the observation time-to-live purge (D5.6e) must not also remove another
        corpus's expiry markers, which their own callers purge."""
        sql = (
            "DELETE FROM retrieval_chunks WHERE owner_id=? AND expires_at IS NOT NULL "
            "AND expires_at<=?"
        )
        params: list[str] = [ctx.owner_id, to_text(now)]
        if corpus is not None:
            sql += " AND corpus=?"
            params.append(corpus.value)
        with self._store.writer.transaction() as conn:
            deleted = conn.execute(sql, params).rowcount
        if deleted:
            self._store.writer.checkpoint()
        return deleted

    # --- search ---------------------------------------------------------------------------

    def search(self, ctx: TrustedContext, query: ChunkQuery) -> ChunkSearchResult:
        terms = _query_terms(query.query, stop_words=_is_personal_only(query))
        scope, params = _scope_sql(ctx, query)
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")  # one snapshot for the counts and the candidates
            try:
                lane = _lexical_lane(conn, terms, scope, params)
            finally:
                conn.execute("ROLLBACK")
        if lane is None:
            return ChunkSearchResult(hits=(), matched=0, truncated=False)
        hits = tuple(_hit(row, score, rank) for rank, (score, row) in enumerate(lane.scored, 1))
        return ChunkSearchResult(
            hits=hits[: query.limit],
            matched=len(lane.scored),
            truncated=lane.truncated or len(hits) > query.limit,
        )

    def hybrid_search(
        self, ctx: TrustedContext, query: ChunkQuery, *, exact_ids: Sequence[str] = ()
    ) -> HybridSearchResult:
        """The lexical lane and the dense lane over the same scoped candidates, fused by RRF
        (k=60), with exact IDs pinned first. Raises only for a query with no usable word or a
        word over the length limit; an embedder or vector problem degrades the result. A query of
        more than 8 distinct words gives the lexical lane its first 8 (the dense lane embeds all of
        it) and says so; `search` still refuses it."""
        dense = self._dense
        if dense is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "hybrid search needs a dense index")
        every_term = _all_query_terms(query.query)
        if _is_personal_only(query):
            every_term = content_words(every_term)
        terms = every_term[:MAX_QUERY_TERMS]
        scope, params = _scope_sql(ctx, query, pinned=tuple(exact_ids))
        reasons: set[DegradedReason] = set()
        if len(every_term) > MAX_QUERY_TERMS:
            reasons.add(DegradedReason.LEXICAL_QUERY_TRUNCATED)
        query_vector: QueryVector | None = None
        try:
            # Before the snapshot: a network call never runs inside a transaction.
            query_vector = dense.embed_query(query.query)
        except PaError:
            reasons.add(DegradedReason.EMBEDDER_UNAVAILABLE)
        tokens = _exact_tokens(query.query, exact_ids)
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")  # one snapshot for both lanes, the pins and the hit rows
            try:
                lane = _lexical_lane(conn, terms, scope, params)
                if lane is None:
                    return HybridSearchResult(hits=(), matched=0, truncated=False)
                generation: int | None = None
                dense_ids: list[str] = []
                if query_vector is not None:
                    generation = generation_id_for(
                        conn, ctx.owner_id, query_vector.identity, dense.chunker_version
                    )
                    if generation is None:
                        reasons.add(DegradedReason.NO_GENERATION)
                    else:
                        dense_ids, capped, usable = _dense_lane(
                            conn,
                            dense,
                            ctx.owner_id,
                            scope,
                            params,
                            generation,
                            query_vector,
                        )
                        if capped:
                            reasons.add(DegradedReason.DENSE_SCAN_CAPPED)
                        elif usable < lane.total:
                            reasons.add(DegradedReason.MISSING_VECTORS)
                if lane.truncated:
                    reasons.add(DegradedReason.LEXICAL_SCAN_CAPPED)
                lexical_ids = _thin(
                    [row["chunk_id"] for _, row in lane.scored],
                    {
                        row["chunk_id"]: (row["corpus"], row["source_ref"], row["content_hash"])
                        for _, row in lane.scored
                    },
                )[:LANE_TOP]
                dense_ids = dense_ids[:LANE_TOP]
                ranks: dict[str, int] = {}
                for lane_ids in (lexical_ids, dense_ids):
                    for position, chunk_id in enumerate(lane_ids):
                        ranks[chunk_id] = min(position, ranks.get(chunk_id, position))
                pinned = _pinned_chunks(conn, ctx, scope, params, tokens, ranks)
                fused = rrf([lexical_ids, dense_ids], exact_ids=pinned)
                known = {row["chunk_id"]: row for _, row in lane.scored}
                absent = [f.item_id for f in fused if f.item_id not in known]
                if absent:
                    known.update(_rows_by_id(conn, scope, params, absent))
                kept = _diversify(fused, known, set(pinned))
                shown = kept[: query.limit]
            finally:
                conn.execute("ROLLBACK")
        hits = tuple(
            _hit(known[f.item_id], f.score, rank)
            for rank, f in enumerate(shown, 1)
            if f.item_id in known
        )
        everything = {*lexical_ids, *dense_ids, *pinned}
        return HybridSearchResult(
            hits=hits,
            matched=len(everything),
            truncated=len(kept) > query.limit
            or bool(
                reasons & {DegradedReason.LEXICAL_SCAN_CAPPED, DegradedReason.DENSE_SCAN_CAPPED}
            ),
            scoped_chunks=lane.total,
            degraded_reasons=tuple(r for r in DegradedReason if r in reasons),
            generation_id=generation,
            lexical_chunk_ids=tuple(lexical_ids),
            dense_chunk_ids=tuple(dense_ids),
            pinned_chunk_ids=tuple(pinned),
        )


def _diversify(
    fused: Sequence[Fused], rows: dict[str, sqlite3.Row], pinned: set[str]
) -> list[Fused]:
    """The fused order with crowding removed, before the result limit is applied: at most
    MAX_CHUNKS_PER_SOURCE chunks of one source (event or source ref), and a chunk text that
    already appeared (an identical copy in another source, a hub) is dropped. A pin is kept
    whatever its source or text, and counts towards both limits for the chunks after it."""
    per_source: Counter[tuple[str, str]] = Counter()
    texts: set[str] = set()
    kept: list[Fused] = []
    for item in fused:
        row = rows.get(item.item_id)
        if row is None:
            continue
        source = (row["corpus"], row["source_ref"])
        text = row["content_hash"]
        if item.item_id not in pinned and (
            text in texts or per_source[source] >= MAX_CHUNKS_PER_SOURCE
        ):
            continue
        per_source[source] += 1
        texts.add(text)
        kept.append(item)
    return kept


def _kind_of(row: sqlite3.Row) -> str:
    if is_observed(row["provider_id"]):
        return OBSERVED_LABEL
    if row["event_kind"] == EventKind.EMAIL.value:
        return "email"
    if row["event_kind"] == EventKind.CALENDAR_CHANGE.value:
        return "calendar"
    return clean_field(row["provider"], cap=32) or "unknown"


# A page of a trusted web site (D5.7) is served only while its site is registered and the page
# lies under a prefix the owner registered: `source_ref` is `host/path[?query]`. A chunk a crash or
# an older version left behind with no such site never answers, whatever the table holds. The
# prefix test is `urls.path_in_prefixes` in SQL: `/` admits all, else the path is the prefix or
# lies below it at a segment boundary.
LIVE_REFERENCE_SITE = (
    "(c.corpus<>'reference' OR EXISTS (SELECT 1 FROM web_sites s, json_each(s.prefixes_json) p "
    "WHERE s.owner_id=c.owner_id AND substr(c.source_ref, 1, length(s.host)+1)=s.host||'/' "
    "AND (p.value='/' OR "
    "substr(substr(c.source_ref, length(s.host)+1) || '?', 1, "
    "instr(substr(c.source_ref, length(s.host)+1) || '?', '?')-1)=p.value OR "
    "substr(c.source_ref, length(s.host)+1, length(p.value)+1)=p.value||'/')))"
)


def _scope_sql(
    ctx: TrustedContext, query: ChunkQuery, *, pinned: Collection[str] = ()
) -> tuple[str, list[Any]]:
    """The WHERE clause every statement of one search shares, so the counts, the document
    frequencies and the candidates all describe the same owner-scoped set.

    The cutoff, and the lower bound `since` for a search of the owner's messages only, are plain
    top-level comparisons on the chunk's `created_at`, so the (owner, corpus, created_at) index
    can answer them as a range (D4.14b). They say what the event-level checks inside the personal
    group already say: a personal chunk's `created_at` is its event's `observed_at`
    (`_store_source`), and every other corpus used `created_at` for the cutoff before. The group
    keeps its own `observed_at` checks.

    Observed web data (`pa_research:`) is in no search: only an event the caller names in
    `pinned` (the specialist's own exact IDs) is in scope, so a personal search, the ask step
    and the neighbours never return what a page showed."""
    cutoff = to_text(query.cutoff)
    clauses = ["c.owner_id=?", f"c.corpus IN ({_in(query.corpora)})"]
    params: list[Any] = [ctx.owner_id, *(corpus.value for corpus in query.corpora)]
    clauses += ["(c.expires_at IS NULL OR c.expires_at>?)", "c.created_at<=?"]
    params += [to_text(query.now), cutoff]
    if query.since is not None and _is_personal_only(query):
        clauses.append("c.created_at>=?")
        params.append(to_text(query.since))
    # The message's own time, as a top-level range too when only messages are searched, so the
    # (owner, corpus, source_at) index answers it; the personal group below says the same.
    if query.source_from is not None and _is_personal_only(query):
        clauses.append("c.source_at>=?")
        params.append(to_text(query.source_from))
    if query.source_until is not None and _is_personal_only(query):
        clauses.append("c.source_at<?")
        params.append(to_text(query.source_until))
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
    if pinned:
        personal.append(f"(e.provider_id NOT GLOB ? OR e.event_id IN ({_in(tuple(pinned))}))")
        params.extend([OBSERVED_PROVIDER_PREFIX + "*", *pinned])
    else:
        personal.append("e.provider_id NOT GLOB ?")
        params.append(OBSERVED_PROVIDER_PREFIX + "*")
    if query.since is not None:
        personal.append("e.observed_at>=?")
        params.append(to_text(query.since))
    if query.source_from is not None:
        personal.append("c.source_at>=?")
        params.append(to_text(query.source_from))
    if query.source_until is not None:
        personal.append("c.source_at<?")
        params.append(to_text(query.source_until))
    if query.connection_ids is not None:
        personal.append(f"c.connection_id IN ({_in(query.connection_ids)})")
        params.extend(query.connection_ids)
    clauses.append(f"(c.corpus<>'personal' OR ({' AND '.join(personal)}))")
    clauses.append(LIVE_REFERENCE_SITE)
    return "WHERE " + " AND ".join(clauses), params


@dataclass(frozen=True, slots=True)
class _Lexical:
    """The lexical lane's candidates: `scored` is BM25 order (best first) over at most
    SCAN_LIMIT rows, `total` the scoped chunk count, `truncated` that the scan cap cut it."""

    total: int
    scored: list[tuple[float, sqlite3.Row]]
    truncated: bool


def _lexical_lane(
    conn: sqlite3.Connection, terms: tuple[str, ...], scope: str, params: list[Any]
) -> _Lexical | None:
    """Counts, document frequencies and candidates from one snapshot (the caller opened it).
    None when the scope holds no chunk at all.

    Which SCAN_LIMIT chunks reach BM25 is decided here, and it must not be "the newest ones that
    match any word": in a large mailbox one frequent word then fills the cap and an older chunk
    holding the rare word is never scored (D4.13). Instead the candidates are, in this order:
    the chunks that hold every word that occurs in the scope at all (AND), then each remaining
    word's newest matches with the rarest word first and an equal share of the free slots, a word
    with fewer matches than its share leaving the rest to the words after it. All of it is inside
    the caller's scope clause and uses the owner-scoped frequencies, so no other owner's data can
    take a slot or change an order. The final ranking is unchanged (owner-scoped BM25)."""
    total, average = conn.execute(
        "SELECT count(*), avg(c.lexical_length) FROM retrieval_chunks c "  # noqa: S608 - code-owned SQL, bound values
        f"{_JOINS} {scope}",
        params,
    ).fetchone()
    if not total:
        return None
    frequencies = {
        _key(term): conn.execute(
            f"SELECT count(*) FROM retrieval_chunks_fts {_FTS_JOIN} {_JOINS} "  # noqa: S608 - code-owned SQL, bound values
            f"{scope} AND retrieval_chunks_fts MATCH ?",
            [*params, f'"{term}"'],
        ).fetchone()[0]
        for term in terms
    }
    present = sorted(
        (term for term in terms if frequencies[_key(term)]),
        key=lambda term: (frequencies[_key(term)], _key(term)),
    )
    select = (
        "SELECT c.seq, c.chunk_id, c.corpus, c.source_kind, c.source_ref, c.event_id, "  # noqa: S608 - code-owned SQL, bound values
        "c.connection_id, c.ordinal, c.span_start, c.span_end, c.header, c.text, c.scan_flags, "
        f"c.content_hash, c.lexical_length FROM retrieval_chunks_fts {_FTS_JOIN} {_JOINS} "
        f"{scope} AND retrieval_chunks_fts MATCH ? ORDER BY c.seq DESC LIMIT ?"
    )
    chosen: dict[int, sqlite3.Row] = {}
    capped = False
    if len(present) > 1:
        rows = conn.execute(
            select, [*params, " AND ".join(f'"{term}"' for term in present), SCAN_LIMIT + 1]
        ).fetchall()
        capped = len(rows) > SCAN_LIMIT
        chosen.update((row["seq"], row) for row in rows[:SCAN_LIMIT])
    for position, term in enumerate(present):
        quota = (SCAN_LIMIT - len(chosen)) // (len(present) - position)
        if not quota:
            capped = True  # a word with matches and no free slot
            break
        rows = conn.execute(select, [*params, f'"{term}"', quota + len(chosen) + 1]).fetchall()
        added = 0
        for row in rows:
            if row["seq"] in chosen:
                continue
            if added == quota:
                capped = True
                break
            chosen[row["seq"]] = row
            added += 1
    scored = sorted(
        ((_bm25(row, frequencies, total, average), row) for row in chosen.values()),
        key=lambda pair: (-pair[0], pair[1]["chunk_id"]),
    )
    return _Lexical(total, scored, capped)


def _thin(ordered: Sequence[str], crowding: dict[str, tuple[str, str, str]]) -> list[str]:
    """One lane's ranking with crowding removed *before* the lane is cut to its top 64: at most
    MAX_CHUNKS_PER_SOURCE chunks of one source and each chunk text once. Without this a source
    with a hundred matching chunks fills both lanes and nothing else is ever fused."""
    per_source: Counter[tuple[str, str]] = Counter()
    texts: set[str] = set()
    thinned: list[str] = []
    for chunk_id in ordered:
        corpus, source_ref, text = crowding[chunk_id]
        if text in texts or per_source[(corpus, source_ref)] >= MAX_CHUNKS_PER_SOURCE:
            continue
        per_source[(corpus, source_ref)] += 1
        texts.add(text)
        thinned.append(chunk_id)
    return thinned


def _dense_lane(
    conn: sqlite3.Connection,
    dense: DenseIndex,
    owner_id: str,
    scope: str,
    params: list[Any],
    generation: int,
    query: QueryVector,
) -> tuple[list[str], bool, int]:
    """Chunk IDs by exact cosine to the query, over the vectors of one generation that belong to
    chunks inside the scope. Returns (order, capped, vectors usable).

    The scope SQL runs on every query and returns IDs and hashes only (no vector blob, no sort of
    blobs); it alone decides which chunks are candidates, so erasure, retraction and the time
    range apply at once. The vectors of those chunks come from the dense index's cache and are
    loaded only when new. A vector whose hash no longer matches its chunk, or that is malformed,
    is not in the candidate set at all."""
    rows = conn.execute(
        "SELECT c.chunk_id, c.corpus, c.source_ref, c.content_hash "  # noqa: S608 - code-owned SQL, bound values
        "FROM retrieval_chunks c "
        "JOIN chunk_vectors v ON v.generation_id=? AND v.chunk_id=c.chunk_id "
        f"AND v.content_hash=c.content_hash {_JOINS} {scope} AND c.chunker_version=? "
        "ORDER BY c.seq DESC LIMIT ?",
        [
            generation,
            *params,
            dense.chunker_version,
            min(DENSE_SCAN_LIMIT, dense.vectors.capacity(query.identity.dimension)) + 1,
        ],
    ).fetchall()
    limit = min(DENSE_SCAN_LIMIT, dense.vectors.capacity(query.identity.dimension))
    capped = len(rows) > limit
    rows = rows[:limit]
    usable, scores = dense.vectors.score(
        conn,
        owner_id,
        generation,
        query.identity.dimension,
        [(row["chunk_id"], row["content_hash"]) for row in rows],
        query.vector,
    )
    ordered = order_by_score(usable, scores, dense.min_cosine)
    crowding = {
        row["chunk_id"]: (row["corpus"], row["source_ref"], row["content_hash"]) for row in rows
    }
    return _thin(ordered, crowding), capped, len(usable)


def _exact_tokens(text: str, explicit: Sequence[str]) -> tuple[str, ...]:
    """Candidate identifiers: the caller's own exact IDs (trusted: they come from the request,
    never from text) first, then the words of the query that have the shape of an event or
    obligation ID this system issued. Whether a candidate names anything in scope is decided by
    the scoped lookup."""
    found: dict[str, None] = {}
    for value in explicit:
        if 1 <= len(str(value)) <= 128:
            found.setdefault(str(value))
    for raw in text.split():
        token = raw.strip(_EDGE_PUNCTUATION)
        if _ISSUED_ID.fullmatch(token):
            found.setdefault(token)
    return tuple(found)[:MAX_EXACT_TOKENS]


def _evidence_event_ids(raw: str) -> tuple[str, ...]:
    try:
        data = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(data, list):
        return ()
    ids = (
        item["source_event_id"]
        for item in data
        if isinstance(item, dict) and isinstance(item.get("source_event_id"), str)
    )
    return tuple(dict.fromkeys(ids))[:8]


def _pinned_chunks(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    scope: str,
    params: list[Any],
    tokens: tuple[str, ...],
    ranks: dict[str, int],
) -> list[str]:
    """Chunk IDs to pin: for each identifier in order, the chunks of the in-scope source it names
    (a provider ID, an event ID, a source ref, or an obligation's cited events), MAX_PINNED chunks
    in all. The lookup carries the search's own scope clause, so naming an identifier cannot
    reach a chunk the search could not."""
    if not tokens:
        return []
    cited = {
        row["obligation_id"]: _evidence_event_ids(row["evidence_json"])
        for row in conn.execute(
            "SELECT obligation_id, evidence_json FROM obligations "  # noqa: S608 - placeholders only
            f"WHERE owner_id=? AND obligation_id IN ({_in(tokens)})",
            (ctx.owner_id, *tokens),
        )
    }
    lookup = tuple(dict.fromkeys((*tokens, *(e for events in cited.values() for e in events))))
    rows = conn.execute(
        "SELECT c.chunk_id, c.ordinal, c.source_ref, c.event_id, e.provider_id AS provider_id "  # noqa: S608 - code-owned SQL, bound values
        f"FROM retrieval_chunks c {_JOINS} {scope} AND (e.provider_id IN ({_in(lookup)}) "
        f"OR c.event_id IN ({_in(lookup)}) OR c.source_ref IN ({_in(lookup)}))",
        [*params, *lookup, *lookup, *lookup],
    ).fetchall()
    pinned: list[str] = []
    unranked = len(ranks) + 1
    for token in tokens:
        names = {token, *cited.get(token, ())}
        matching = sorted(
            (
                row
                for row in rows
                if names & {row["provider_id"], row["event_id"], row["source_ref"]}
            ),
            key=lambda row: (ranks.get(row["chunk_id"], unranked), row["ordinal"], row["chunk_id"]),
        )
        for row in matching:
            if row["chunk_id"] not in pinned and len(pinned) < MAX_PINNED:
                pinned.append(row["chunk_id"])
    return pinned


def _rows_by_id(
    conn: sqlite3.Connection, scope: str, params: list[Any], chunk_ids: Sequence[str]
) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT c.seq, c.chunk_id, c.corpus, c.source_kind, c.source_ref, c.event_id, "  # noqa: S608 - code-owned SQL, bound values
        "c.connection_id, c.ordinal, c.span_start, c.span_end, c.header, c.text, c.scan_flags, "
        f"c.content_hash, c.lexical_length FROM retrieval_chunks c {_JOINS} {scope} "
        f"AND c.chunk_id IN ({_in(chunk_ids)})",
        [*params, *chunk_ids],
    ).fetchall()
    return {row["chunk_id"]: row for row in rows}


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
        ordinal=row["ordinal"],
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
    source_at: str | None = None,
) -> bool:
    """Write one source's chunks. True when rows were written, False when the stored chunks
    already matched (only a newer expiry or a message time is applied, neither of which touches
    the text or its vectors). Runs inside the caller's transaction."""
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
        conn.execute(
            "UPDATE retrieval_chunks SET source_at=? WHERE owner_id=? AND corpus=? "
            "AND source_ref=? AND source_at IS NOT ?",
            (source_at, owner_id, corpus.value, source_ref, source_at),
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
            "expires_at, source_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                source_at,
            ),
        )
    return True


# --- the evidence-contract adapter the context builder reads ------------------------------------


@dataclass(frozen=True, slots=True)
class HybridEvidence:
    """An evidence result and how it was found. `search` is None when the lexical projection
    answered (a request with no query text, only exact IDs)."""

    result: EvidenceSearchResult
    search: HybridSearchResult | None
    # The messages next to the top chat hits, labelled by relation; empty unless asked for.
    neighbours: tuple[Neighbour, ...] = ()


class HybridEvidenceRetriever:
    """History evidence selected by the fused chunk search instead of the whole-message lexical
    projection. It returns the same `EvidenceSearchResult`, every excerpt cut from the canonical
    body and checked against its hash, so the context builder's own checks apply unchanged."""

    def __init__(
        self, store: Store, chunks: ChunkIndex, lexical: EvidenceRetriever | None = None
    ) -> None:
        if chunks.dense is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "hybrid retrieval needs a dense index")
        self._store = store
        self._chunks = chunks
        self._lexical = lexical or EvidenceRetriever(store)

    def epoch(self, ctx: TrustedContext) -> int:
        return self._lexical.epoch(ctx)

    def search(self, ctx: TrustedContext, query: RetrievalQuery) -> EvidenceSearchResult:
        return self.search_with_provenance(ctx, query).result

    def search_with_provenance(
        self,
        ctx: TrustedContext,
        query: RetrievalQuery,
        *,
        neighbours: bool = False,
        exclude: Collection[EventId] = (),
        source_range: tuple[datetime | None, datetime | None] | None = None,
    ) -> HybridEvidence:
        """`neighbours` adds `chat_neighbours` of the returned excerpts, inside the excerpt budget
        the hits left; a consumer that does not render them leaves it off and pays nothing.
        `exclude` are events the consumer shows anyway (the trigger), never repeated as
        neighbours. `source_range` is the day range a question named, `(from, until)` half-open on
        the message's own time (`source_at`); either end may be None."""
        if not query.query.strip():
            # Exact identifiers only: nothing to rank, the exact read is already the answer.
            return HybridEvidence(self._lexical.search(ctx, query), None)
        epoch = self.epoch(ctx)
        found = self._chunks.hybrid_search(
            ctx,
            ChunkQuery(
                corpora=(Corpus.PERSONAL,),
                query=query.query,
                cutoff=query.cutoff,
                now=query.cutoff,
                connection_ids=query.connection_ids,
                since=query.since,
                source_from=None if source_range is None else source_range[0],
                source_until=None if source_range is None else source_range[1],
                limit=CANDIDATE_LIMIT,
            ),
            exact_ids=query.exact_event_ids,
        )
        first: dict[str, ChunkHit] = {}
        for hit in found.hits:
            if hit.event_id is not None:
                first.setdefault(hit.event_id, hit)
        wanted = tuple(EventId(event_id) for event_id in first)
        rows: list[sqlite3.Row] = []
        with self._store.db.reader() as conn:
            unavailable = _unavailable(conn, ctx, query.connection_ids)
            eligible, indexed = _event_coverage(conn, ctx, query, found.generation_id)
            if wanted:
                where, params = _scope(ctx, query.connection_ids, query.cutoff, query.since, wanted)
                rows = conn.execute(
                    "SELECT e.*,b.body AS canonical_body"
                    + _SOURCE_ROWS
                    + where
                    + f" AND {_BODY_BOUNDED}",
                    params,
                ).fetchall()
        valid, rejected = _checked(rows)
        by_event = {row["event_id"]: row for row in valid}
        # The events the caller shows anyway (the trigger) never fill a slot, so a partial match
        # behind them is not cut by the limit.
        ordered = [e for e in first if e in by_event and e not in exclude]
        excerpts, clipped, stale = _hybrid_excerpts(
            [(by_event[event_id], first[event_id]) for event_id in ordered[: query.limit]],
            query,
        )
        missing_exact = any(event_id not in by_event for event_id in query.exact_event_ids)
        if stale or rejected:
            status = IndexStatus.STALE
        elif found.degraded or missing_exact or unavailable or indexed != eligible:
            status = IndexStatus.INCOMPLETE
        else:
            status = IndexStatus.COMPLETE
        around = (
            chat_neighbours(self._store, ctx, query, excerpts, exclude=exclude)
            if neighbours
            else ()
        )
        if self.epoch(ctx) != epoch:
            raise PaError(ErrorCategory.STALE_REVISION, "owned context changed during retrieval")
        result = EvidenceSearchResult(
            owner_id=ctx.owner_id,
            owner_epoch=epoch,
            excerpts=excerpts,
            candidate_ids=tuple(EventId(event_id) for event_id in ordered),
            index_status=status,
            eligible_count=eligible,
            indexed_count=indexed,
            unavailable_connection_ids=unavailable,
            truncated=(clipped or len(ordered) > query.limit or bool(rejected) or found.truncated),
        )
        return HybridEvidence(result, found, around)


def _event_coverage(
    conn: sqlite3.Connection, ctx: TrustedContext, query: RetrievalQuery, generation: int | None
) -> tuple[int, int]:
    """(eligible, indexed): the events a history search of this scope may return, and how many of
    those the hybrid lanes can actually reach. Eligible is the same population the lexical
    projection counts (in scope, readable, bounded body). Indexed means the event has chunks and,
    when a dense generation is in use, a current vector for every one of them. An event the
    index has not caught up with makes the result incomplete instead of looking complete."""
    where, params = _scope(ctx, query.connection_ids, query.cutoff, query.since)
    has_chunks = (
        "EXISTS (SELECT 1 FROM retrieval_chunks k WHERE k.owner_id=e.owner_id "
        "AND k.event_id=e.event_id)"
    )
    covered = has_chunks
    bound: list[object] = []
    if generation is not None:
        covered = (
            f"({has_chunks} AND NOT EXISTS (SELECT 1 FROM retrieval_chunks k "  # noqa: S608 - code-owned fragments, bound values
            "WHERE k.owner_id=e.owner_id AND k.event_id=e.event_id AND NOT EXISTS ("
            "SELECT 1 FROM chunk_vectors v WHERE v.generation_id=? AND v.chunk_id=k.chunk_id "
            "AND v.content_hash=k.content_hash)))"
        )
        bound.append(generation)
    row = conn.execute(
        f"SELECT count(*), coalesce(sum({covered}), 0)"
        + _SOURCE_ROWS
        + where
        + f" AND {_BODY_BOUNDED}",
        [*bound, *params],
    ).fetchone()
    return row[0], row[1]


def _hybrid_excerpts(
    chosen: Sequence[tuple[sqlite3.Row, ChunkHit]], query: RetrievalQuery
) -> tuple[tuple[EvidenceExcerpt, ...], bool, bool]:
    """One excerpt per event, from the best chunk, as an exact slice of the canonical body.
    Returns (excerpts, clipped, stale); a chunk that no longer matches its body is skipped and
    makes the result stale. Query words inside the chunk centre the window; a dense-only hit
    starts at the chunk."""
    excerpts: list[EvidenceExcerpt] = []
    clipped_any = stale = False
    remaining = query.max_excerpt_bytes
    keys = {_key(word) for word in _words(query.query)}
    for row, hit in chosen:
        body: str = row["canonical_body"]
        if body[hit.span_start : hit.span_end] != hit.text:
            stale = True
            continue
        offset = (
            _window_start(hit.text, keys, chars=query.excerpt_chars, max_bytes=remaining)
            if keys
            else 0
        )
        start = hit.span_start + offset
        window = body[start : start + query.excerpt_chars].encode("utf-8")[:remaining]
        text = window.decode("utf-8", errors="ignore")
        if not text:
            clipped_any = True
            continue
        end = start + len(text)
        clipped_any |= start > 0 or end < len(body)
        remaining -= len(text.encode("utf-8"))
        event = event_from_row(row)
        excerpts.append(
            EvidenceExcerpt(
                evidence=EvidenceRef(
                    source_event_id=event.event_id,
                    revision=event.revision,
                    provider_id=event.provider_id,
                    observed_at=event.observed_at,
                    span_start=start,
                    span_end=end,
                ),
                text=text,
                connection_id=event.connection_id,
                connection_generation=event.connection_generation,
                content_hash=event.content_hash,
                anchor=event.anchor,
                event_kind=event.event_kind,
            )
        )
    return tuple(excerpts), clipped_any, stale
