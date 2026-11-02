"""Web reference evidence for the `ask` role (D5.7, AD-26): text from the owner's trusted sites.

The owner registered some sites (`/sites add`); John reads them on a schedule and keeps their
pages in the `reference` corpus of the retrieval index. This module is how a question reaches
them, and it keeps the rules that make that safe:

* **Only when a site exists.** With no registered site nothing is searched, so no web text can
  reach a prompt. Registered sites are the owner's choice; open web search is a different feature
  that happens only when the owner asks for it (D5.8).
* **Its own corpus, its own block.** The search names `reference` alone. Personal evidence and web
  references are two searches, rendered in two differently labelled fences by `ask.render_prompt`,
  and are never merged into one list, one score or one alias run.
* **Data, never the owner's words and never support for a fact.** A reference hit has no source
  event, so it cannot be an `EvidenceRef`; a fact, an alias or an obligation cannot rest on it.
  It becomes an `EvidenceItem` of kind `REFERENCE` with the ref `reference:<host>/<path>`, quoted
  like every other untrusted line. The model may cite it (the owner sees the page in the sources
  list) but it cannot write the address or follow an instruction in it: `ask.validate_answer`
  refuses links and forged references in the answer.
* **Relevance, not just recall.** The lexical lane matches any word, so a hit must share at least
  two of the question's content words (one when the question has one), or be a dense-lane hit
  that cleared the cosine floor. A registered site does not decorate every answer.
* **Failure is silence.** A search that fails gives no items; it never fails the question.

Nothing here writes, enqueues or calls a model, and nothing is logged.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

from pa.agents.ask_text import fold, quote
from pa.agents.evidence import EvidenceItem, EvidenceKind
from pa.core.models import TrustedContext
from pa.core.results import PaError
from pa.db.store import Store
from pa.memory.chunk_index import ChunkHit, ChunkIndex, ChunkQuery
from pa.memory.chunks import Corpus
from pa.memory.conversation import MAX_CITED_CHARS
from pa.memory.ingest_scan import ScanFlag
from pa.memory.stopwords import content_words
from pa.web.registry import SiteRegistry

MAX_REFERENCE_ITEMS = 3
MAX_REFERENCE_CHARS = 320
MAX_REFERENCE_TERMS = 8
MAX_QUERY_CHARS = 256  # `ChunkQuery.query`
REFERENCE_PREFIX = "reference:"
_WORD_MIN, _WORD_MAX = 3, 40
_FETCHED_MARK = "| fetched "
_FETCHED_ZONE_MAX = 64


def _words(text: str) -> list[str]:
    """Runs of letters and digits, three to forty characters (a split on every other character;
    no pattern, so no wording is matched)."""
    words: list[str] = []
    run: list[str] = []
    for char in [*text, " "]:
        if char.isalnum():
            run.append(char)
            continue
        if _WORD_MIN <= len(run) <= _WORD_MAX:
            words.append("".join(run))
        run.clear()
    return words


def fetched_date(header: str) -> date | None:
    """The fetch date of `[reference | host | title | fetched 2026-10-28 Europe/Brussels]`: the
    header's last field, written by code. The title is page text and may say "fetched 2099-01-01"
    too, so only the trailing field counts. An ISO date or nothing."""
    tail = header.rstrip()
    start = tail.rfind(_FETCHED_MARK)
    if not tail.endswith("]") or start < 0:
        return None
    field = tail[start + len(_FETCHED_MARK) : -1]
    text, _, zone = field.partition(" ")
    if "|" in field or "]" in field or len(zone) > _FETCHED_ZONE_MAX or len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def question_terms(question: str) -> tuple[str, ...]:
    """The question's content words, folded, distinct, in order, at most eight and at most as
    long together as a search query may be."""
    words = list(dict.fromkeys(_words(fold(question))))
    kept: list[str] = []
    used = 0
    for word in content_words(words)[:MAX_REFERENCE_TERMS]:
        used += len(word) + 1
        if used > MAX_QUERY_CHARS:
            break
        kept.append(word)
    return tuple(kept)


def _words_of(hit: ChunkHit) -> frozenset[str]:
    return frozenset(_words(fold(f"{hit.header} {hit.text}")))


def _flag_note(flags: tuple[ScanFlag, ...]) -> str:
    return f" | flags: {', '.join(flag.value for flag in flags)}" if flags else ""


def reference_item(hit: ChunkHit) -> EvidenceItem | None:
    """One reference chunk as a citable, quoted line, or None when its citation would not fit the
    conversation log (`MAX_CITED_CHARS`)."""
    ref = f"{REFERENCE_PREFIX}{hit.source_ref}"
    if len(ref) > MAX_CITED_CHARS:
        return None
    fetched = fetched_date(hit.header)
    when = f"fetched {fetched.isoformat()}" if fetched else "fetched, date unknown"
    # The page's address is the owner's registered host plus a path the crawler canonicalised; the
    # text, the title in the header and the flags are the page's. The line says what it is.
    line = (
        f"web page of a trusted site | {quote(hit.source_ref, 120)} | {when} | "
        f"text: {quote(hit.text, MAX_REFERENCE_CHARS)}{_flag_note(hit.scan_flags)}"
    )
    return EvidenceItem(ref, EvidenceKind.REFERENCE, line, when)


def search_reference(
    chunks: ChunkIndex,
    registry: SiteRegistry,
    ctx: TrustedContext,
    query: str,
    *,
    now: datetime,
    limit: int = MAX_REFERENCE_ITEMS,
) -> list[EvidenceItem]:
    """The pages of the owner's registered sites that answer `query`, best first, as quoted items:
    each has its `reference:<host>/<path>` ref, the line of quoted text and flags, and the fetch
    date in `when`. A plain function of a query: the prompt block of `ask` uses it, and so can a
    read tool later. Empty without a registered site, without a usable query, or when the search
    fails; it never raises for a search problem.

    With a dense lane the search is hybrid (lexical and vectors fused by RRF); without one it is
    the lexical lane, the reference. Both are scoped to the owner's `reference` corpus and to live
    registered sites, and the index never returns an expired chunk."""
    try:
        if registry.count(ctx) == 0:
            return []
    except (PaError, sqlite3.Error):
        return []
    terms = question_terms(query)
    if not terms:
        return []
    needed = min(2, len(terms))
    try:
        found = ChunkQuery(
            corpora=(Corpus.REFERENCE,),
            query=" ".join(terms),
            cutoff=now,
            now=now,
            limit=limit * 3,
        )
        if chunks.dense is None:
            hits, dense_ids = chunks.search(ctx, found).hits, frozenset[str]()
        else:
            fused = chunks.hybrid_search(ctx, found)
            hits, dense_ids = fused.hits, frozenset(fused.dense_chunk_ids)
    except (PaError, sqlite3.Error, ValueError):
        return []
    items: list[EvidenceItem] = []
    for hit in hits:
        if hit.corpus is not Corpus.REFERENCE:
            continue  # the query named one corpus; anything else is a bug, not evidence
        shared = len(set(terms) & _words_of(hit))
        if shared < needed and hit.chunk_id not in dense_ids:
            continue
        item = reference_item(hit)
        if item is not None and all(item.ref != other.ref for other in items):
            items.append(item)  # one line per page: the best chunk of it
        if len(items) >= limit:
            break
    return items


class ReferenceReader:
    """`ask`'s `ReferenceSource`: `search_reference` over one chunk index and registry."""

    def __init__(self, store: Store, chunks: ChunkIndex, *, limit: int = MAX_REFERENCE_ITEMS):
        self._registry = SiteRegistry(store)
        self._chunks = chunks
        self._limit = limit

    def has_sites(self, ctx: TrustedContext) -> bool:
        try:
            return self._registry.count(ctx) > 0
        except (PaError, sqlite3.Error):
            return False

    def reference_items(
        self, ctx: TrustedContext, question: str, *, now: datetime
    ) -> list[EvidenceItem]:
        return search_reference(
            self._chunks, self._registry, ctx, question, now=now, limit=self._limit
        )
