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

import re
import sqlite3
from datetime import datetime

from pa.agents.ask import EvidenceItem, EvidenceKind
from pa.agents.ask_text import fold, quote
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
_WORD = re.compile(r"[^\W_]{3,40}")
# The header is `[reference | host | title | fetched 2026-10-28 Europe/Brussels]`; the fetch date is
# its last field, written by code. The title is page text: it may say "fetched 2099-01-01" too, so
# only the trailing field counts.
_FETCHED = re.compile(r"\| fetched (\d{4}-\d{2}-\d{2})(?: [^|\]]{1,64})?\]\s*$")


def question_terms(question: str) -> tuple[str, ...]:
    """The question's content words, folded, distinct, in order, at most eight and at most as
    long together as a search query may be."""
    words = list(dict.fromkeys(_WORD.findall(fold(question))))
    kept: list[str] = []
    used = 0
    for word in content_words(words)[:MAX_REFERENCE_TERMS]:
        used += len(word) + 1
        if used > MAX_QUERY_CHARS:
            break
        kept.append(word)
    return tuple(kept)


def _words_of(hit: ChunkHit) -> frozenset[str]:
    return frozenset(_WORD.findall(fold(f"{hit.header} {hit.text}")))


def _flag_note(flags: tuple[ScanFlag, ...]) -> str:
    return f" | flags: {', '.join(flag.value for flag in flags)}" if flags else ""


def reference_item(hit: ChunkHit) -> EvidenceItem | None:
    """One reference chunk as a citable, quoted line, or None when its citation would not fit the
    conversation log (`MAX_CITED_CHARS`)."""
    ref = f"{REFERENCE_PREFIX}{hit.source_ref}"
    if len(ref) > MAX_CITED_CHARS:
        return None
    fetched = _FETCHED.search(hit.header)
    when = f"fetched {fetched.group(1)}" if fetched else "fetched, date unknown"
    # The page's address is the owner's registered host plus a path the crawler canonicalised; the
    # text, the title in the header and the flags are the page's. The line says what it is.
    line = (
        f"web page of a trusted site | {quote(hit.source_ref, 120)} | {when} | "
        f"text: {quote(hit.text, MAX_REFERENCE_CHARS)}{_flag_note(hit.scan_flags)}"
    )
    return EvidenceItem(ref, EvidenceKind.REFERENCE, line, when)


class ReferenceReader:
    """Finds the pages of the owner's registered sites that answer a question.

    `chunks` is the retrieval index. With a dense lane the search is hybrid (lexical and vectors
    fused by RRF); without one it is the lexical lane, the reference. Both are scoped to the
    `reference` corpus of the owner, and the index never returns an expired chunk."""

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
        """Up to `limit` items, best first. Empty without a registered site, without a usable
        question, or when the search fails."""
        if not self.has_sites(ctx):
            return []
        terms = question_terms(question)
        if not terms:
            return []
        needed = min(2, len(terms))
        try:
            query = ChunkQuery(
                corpora=(Corpus.REFERENCE,),
                query=" ".join(terms),
                cutoff=now,
                now=now,
                limit=self._limit * 3,
            )
            dense = self._chunks.dense
            if dense is None:
                hits, dense_ids = self._chunks.search(ctx, query).hits, frozenset[str]()
            else:
                fused = self._chunks.hybrid_search(ctx, query)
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
            if len(items) >= self._limit:
                break
        return items
