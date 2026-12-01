"""Bounded lexical projection reads always hydrate the owned canonical source revision.

FTS supplies lexical membership and phrase priority before the candidate cap. Subsequent
ranking uses only the selected owner's bounded bodies, never global corpus statistics.
Coverage compares SQL metadata and derived copies;
canonical body hashes are checked only for at most 64 selected candidates (20 direct reads).
Unseen body hash defects and arbitrary FTS posting corruption are outside that coverage claim.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    EventKind,
    EvidenceExcerpt,
    EvidenceRef,
    EvidenceSearchResult,
    IndexStatus,
    RetrievalQuery,
    SelectedConnections,
    SourceEvent,
    TriggerIds,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import event_from_row, to_text
from pa.db.store import Store
from pa.memory.evidence import OBSERVED_PROVIDER_PREFIX
from pa.memory.flags import event_flags
from pa.memory.ingest_scan import ScanFlag
from pa.memory.stopwords import content_words

CANDIDATE_LIMIT = 64
MAX_TERMS = 8
_BODY_BOUNDED = (
    "typeof(b.body)='text' AND length(b.body) BETWEEN 1 AND 16384 "
    "AND length(CAST(b.body AS BLOB))<=65536 AND instr(b.body,char(0))=0"
)
_COPY_VALID = "(d.event_seq IS NOT NULL AND d.content_hash=e.content_hash AND d.body=b.body)"
_SOURCE_ROWS = (
    " FROM source_events e JOIN connections c ON c.owner_id=e.owner_id "
    "AND c.connection_id=e.connection_id "
    "LEFT JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash "
    "AND e.body_ref IS NOT 'dropped' "
    "LEFT JOIN retrieval_documents d ON d.owner_id=e.owner_id AND d.event_seq=e.seq "
)
_CONNECTIONS = TypeAdapter(SelectedConnections)
_TRIGGERS = TypeAdapter(TriggerIds)


def _words(text: str) -> Iterator[tuple[str, int, int]]:
    """Retain original offsets even when diacritic removal or casefold expands a token."""
    start: int | None = None
    for index, char in enumerate(text):
        if char.isalnum() or (start is not None and unicodedata.category(char).startswith("M")):
            if start is None:
                start = index
        elif start is not None:
            yield text[start:index], start, index
            start = None
    if start is not None:
        yield text[start:], start, len(text)


def _without_marks(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFD", text)
        if not unicodedata.category(char).startswith("M")
    )


def _terms(text: str, *, exact: bool) -> tuple[str, ...]:
    """The words a query searches: distinct, without stop words, the first MAX_TERMS. A longer
    question is searched by its first content words instead of being refused (D4.13): a
    preparation for an obligation with a long title used to fail on `invalid_input`."""
    words = tuple(word for word, _, _ in _words(text))
    if any(len(word) > 64 for word in words):
        raise PaError(ErrorCategory.INVALID_INPUT, "lexical query exceeds the fixed term limits")
    # Preserve membership spelling: unicode61 owns its language-specific normalization.
    # Alphanumerics and combining marks cannot carry grammar inside code-owned quotes.
    first: dict[str, str] = {}
    for word in words:
        first.setdefault(_key(word), word)
    terms = content_words(tuple(first.values()))[:MAX_TERMS]
    if any(
        not all(char.isalnum() or unicodedata.category(char).startswith("M") for char in term)
        for term in terms
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "lexical query has an invalid term")
    if not terms and not exact:
        raise PaError(ErrorCategory.INVALID_INPUT, "lexical query has no alphanumeric terms")
    return terms


def _key(text: str) -> str:
    return _without_marks(text).casefold()


def _score(body: str, terms: tuple[str, ...]) -> int:
    counts = Counter(_key(word) for word, _, _ in _words(body))
    return sum(min(counts[_key(term)], 8) for term in terms)


def _scope(
    ctx: TrustedContext,
    connection_ids: tuple[ConnectionId, ...],
    cutoff: datetime,
    since: datetime | None = None,
    event_ids: tuple[EventId, ...] | None = None,
    *,
    search: bool = True,
) -> tuple[str, list[object]]:
    clauses = [
        "e.owner_id=?",
        f"e.connection_id IN ({','.join('?' for _ in connection_ids)})",
        "c.state='active'",
        "c.generation=e.connection_generation",
        "c.provider_principal=e.provider_principal",
        "e.retention='retained'",
        # A revision of a deleted provider object is stored but never retrieved (AD-27).
        "NOT EXISTS (SELECT 1 FROM source_retractions r "
        "WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)",
        "e.observed_at<=?",
    ]
    params: list[object] = [ctx.owner_id, *connection_ids, to_text(cutoff)]
    if search:
        # Owner command text is evidence for its own fact only, never a search hit.
        clauses.append("e.provider_id NOT GLOB ?")
        params.append(OWNER_COMMAND_PROVIDER_PREFIX + "*")
        if event_ids is None:
            # What a page showed (`pa_research:`) is in no search; the specialist reads it
            # only by exact ID, which passes `event_ids`.
            clauses.append("e.provider_id NOT GLOB ?")
            params.append(OBSERVED_PROVIDER_PREFIX + "*")
    if since is not None:
        clauses.append("e.observed_at>=?")
        params.append(to_text(since))
    if event_ids is not None:
        clauses.append(f"e.event_id IN ({','.join('?' for _ in event_ids)})")
        params.extend(event_ids)
    return " WHERE " + " AND ".join(clauses), params


def _coverage(
    conn: sqlite3.Connection, where: str, params: list[object], *, direct: bool = False
) -> tuple[int, int, bool]:
    valid = f"({_BODY_BOUNDED})" if direct else f"({_BODY_BOUNDED} AND {_COPY_VALID})"
    stale = (
        "0" if direct else f"({_BODY_BOUNDED} AND d.event_seq IS NOT NULL AND NOT {_COPY_VALID})"
    )
    row = conn.execute(
        f"SELECT count(*),coalesce(sum({valid}),0),coalesce(sum({stale}),0)" + _SOURCE_ROWS + where,
        params,
    ).fetchone()
    return row[0], row[1], bool(row[2])


def _unavailable(
    conn: sqlite3.Connection, ctx: TrustedContext, connection_ids: tuple[ConnectionId, ...]
) -> tuple[ConnectionId, ...]:
    active = {
        row[0]
        for row in conn.execute(
            "SELECT connection_id FROM connections WHERE owner_id=? AND state='active' "  # noqa: S608 - connection IDs are bound; interpolation is placeholders only
            f"AND connection_id IN ({','.join('?' for _ in connection_ids)})",
            (ctx.owner_id, *connection_ids),
        )
    }
    return tuple(cid for cid in connection_ids if cid not in active)


def _status(*, stale: bool, incomplete: bool) -> IndexStatus:
    if stale:
        return IndexStatus.STALE
    return IndexStatus.INCOMPLETE if incomplete else IndexStatus.COMPLETE


def _checked(rows: Sequence[sqlite3.Row]) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    """Validate only already bounded candidates; corrupt bodies never trigger a refill scan."""
    valid: list[sqlite3.Row] = []
    rejected: list[sqlite3.Row] = []
    for row in rows:
        target = valid if content_hash(row["canonical_body"]) == row["content_hash"] else rejected
        target.append(row)
    return valid, rejected


def _window_start(body: str, keys: set[str], *, chars: int, max_bytes: int) -> int:
    """Maximize distinct complete terms without spending their space on optional context.

    The sliding window visits each matching token once. Byte-prefix offsets constrain the
    winning original span before final clipping, including for multibyte/combining text.
    Equal coverage keeps the earliest span; left context remains when both budgets permit.
    """
    matches = [(_key(word), start, end) for word, start, end in _words(body) if _key(word) in keys]
    if not matches:
        return 0
    byte_offsets = [0]
    for char in body:
        byte_offsets.append(byte_offsets[-1] + len(char.encode("utf-8")))
    left = 0
    counts: Counter[str] = Counter()
    best_count = 0
    best_start = 0
    context = min(64, chars // 4)
    for right, (key, _, end) in enumerate(matches):
        counts[key] += 1
        minimum = max(0, end - chars, bisect_left(byte_offsets, byte_offsets[end] - max_bytes))
        while left <= right and matches[left][1] < minimum:
            previous = matches[left][0]
            counts[previous] -= 1
            if not counts[previous]:
                del counts[previous]
            left += 1
        if left > right:
            continue
        start = max(minimum, matches[left][1] - context)
        if len(counts) > best_count or (len(counts) == best_count and start < best_start):
            best_count = len(counts)
            best_start = start
    # Tiny budgets may not contain even one whole query word. Keep the original
    # deterministic partial excerpt behavior rather than fabricating an empty match.
    return best_start if best_count else max(0, matches[0][1] - context)


def _excerpts(
    rows: Sequence[sqlite3.Row], *, terms: tuple[str, ...], chars: int, max_bytes: int
) -> tuple[tuple[EvidenceExcerpt, ...], bool]:
    result: list[EvidenceExcerpt] = []
    truncated = False
    remaining = max_bytes
    keys = {_key(term) for term in terms}
    for row in rows:
        event: SourceEvent = event_from_row(row)
        body: str = row["canonical_body"]
        start = _window_start(body, keys, chars=chars, max_bytes=remaining) if keys else 0
        text = body[start : start + chars]
        clipped = text.encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
        if not clipped:
            truncated = True
            continue
        end = start + len(clipped)
        truncated |= start > 0 or end < len(body)
        remaining -= len(clipped.encode("utf-8"))
        result.append(
            EvidenceExcerpt(
                evidence=EvidenceRef(
                    source_event_id=event.event_id,
                    revision=event.revision,
                    provider_id=event.provider_id,
                    observed_at=event.observed_at,
                    span_start=start,
                    span_end=end,
                ),
                text=clipped,
                connection_id=event.connection_id,
                connection_generation=event.connection_generation,
                content_hash=event.content_hash,
                anchor=event.anchor,
                event_kind=event.event_kind,
            )
        )
    return tuple(result), truncated


# Neighbours of a chat hit (D4.14b). A hit such as "sim" is only meaningful next to the message it
# answers, so the top chat hits carry the messages that sit next to them in the same chat.
NEIGHBOUR_HITS = 3
NEIGHBOUR_RADIUS = 2
# How many intake positions either side of a hit are searched for them: a chat that has been
# quiet for longer than this has no neighbour worth showing, and the search stays a range read.
NEIGHBOUR_WINDOW = 400
NEIGHBOUR_CHARS = 240
_CHAT_KINDS = (EventKind.MESSAGE, EventKind.EDIT)


@dataclass(frozen=True, slots=True)
class Neighbour:
    """A message next to a hit, by arrival position in the same chat. `offset` is -2, -1, 1 or 2
    messages from the hit `next_to` (an event ID). It is an ordinary excerpt of a checked event, so
    it carries its own evidence reference and can be cited; the label is the relation, which a
    consumer must show with it."""

    excerpt: EvidenceExcerpt
    next_to: EventId
    offset: int
    # The ingestion-scan flags of this message (advisory; empty for a clean or owner-authored one).
    flags: tuple[ScanFlag, ...] = ()


def chat_neighbours(
    store: Store,
    ctx: TrustedContext,
    query: RetrievalQuery,
    hits: Sequence[EvidenceExcerpt],
    *,
    exclude: Collection[EventId] = (),
    max_bytes: int | None = None,
) -> tuple[Neighbour, ...]:
    """Up to NEIGHBOUR_RADIUS eligible messages before and after each of the first NEIGHBOUR_HITS
    chat hits, nearest first, as excerpts of at most NEIGHBOUR_CHARS characters, within
    `max_bytes` (default: what is left of the query's excerpt budget after the hits).

    A neighbour passes exactly the scope a hit passes (owner, selected active connections, current
    generation and principal, not retracted, not erased, not an owner command, observed by the
    cutoff and not before `since`, a readable body whose hash matches), so a message the search
    could not return is not returned here either; ineligible messages are skipped without taking
    a place. The hits themselves, the `exclude`d events (the trigger) and a message already shown
    for an earlier hit are not repeated. Emails and calendar changes have no neighbours."""
    chat = [hit for hit in hits if hit.event_kind in _CHAT_KINDS][:NEIGHBOUR_HITS]
    if not chat:
        return ()
    budget = (
        max_bytes
        if max_bytes is not None
        else query.max_excerpt_bytes - sum(len(hit.text.encode("utf-8")) for hit in hits)
    )
    if budget < 1:
        return ()
    seen = {hit.evidence.source_event_id for hit in hits} | set(exclude)
    where, params = _scope(ctx, query.connection_ids, query.cutoff, query.since)
    plan: list[tuple[int, int, int, str]] = []  # (distance, hit rank, offset, event_id)
    rows: list[sqlite3.Row] = []
    with store.db.reader() as conn:
        conn.execute("BEGIN")
        try:
            for rank, hit in enumerate(chat):
                anchor = conn.execute(
                    "SELECT seq, connection_id, resource_id FROM source_events "
                    "WHERE owner_id=? AND event_id=?",
                    (ctx.owner_id, hit.evidence.source_event_id),
                ).fetchone()
                if anchor is None:
                    continue
                around = conn.execute(
                    "SELECT e.event_id AS event_id"
                    + _SOURCE_ROWS
                    + where
                    + f" AND {_BODY_BOUNDED} AND e.connection_id=? AND e.resource_id=? "
                    f"AND e.event_kind IN ({','.join('?' for _ in _CHAT_KINDS)}) "
                    "AND e.seq BETWEEN ? AND ? ORDER BY e.seq",
                    [
                        *params,
                        anchor["connection_id"],
                        anchor["resource_id"],
                        *(kind.value for kind in _CHAT_KINDS),
                        anchor["seq"] - NEIGHBOUR_WINDOW,
                        anchor["seq"] + NEIGHBOUR_WINDOW,
                    ],
                ).fetchall()
                ordered = [row["event_id"] for row in around]
                if hit.evidence.source_event_id not in ordered:
                    continue
                at = ordered.index(hit.evidence.source_event_id)
                for offset in range(-NEIGHBOUR_RADIUS, NEIGHBOUR_RADIUS + 1):
                    if offset == 0 or not 0 <= at + offset < len(ordered):
                        continue
                    event_id = ordered[at + offset]
                    if event_id in seen:
                        continue
                    seen.add(event_id)
                    plan.append((abs(offset), rank, offset, event_id))
            plan.sort()
            wanted = tuple(EventId(entry[3]) for entry in plan)
            if wanted:
                where_ids, id_params = _scope(
                    ctx, query.connection_ids, query.cutoff, query.since, wanted
                )
                rows = conn.execute(
                    "SELECT e.*,b.body AS canonical_body"
                    + _SOURCE_ROWS
                    + where_ids
                    + f" AND {_BODY_BOUNDED}",
                    id_params,
                ).fetchall()
        finally:
            conn.execute("ROLLBACK")
    valid, _ = _checked(rows)
    by_id = {row["event_id"]: row for row in valid}
    kept: list[tuple[int, int, Neighbour]] = []
    for _, rank, offset, event_id in plan:
        row = by_id.get(event_id)
        if row is None or budget < 1:
            continue
        excerpts, _ = _excerpts([row], terms=(), chars=NEIGHBOUR_CHARS, max_bytes=budget)
        if not excerpts:
            continue
        budget -= len(excerpts[0].text.encode("utf-8"))
        kept.append(
            (rank, row["seq"], Neighbour(excerpts[0], chat[rank].evidence.source_event_id, offset))
        )
    kept.sort(key=lambda item: (item[0], item[1]))
    flags = event_flags(store, ctx, [item[2].excerpt.evidence.source_event_id for item in kept])
    return tuple(
        Neighbour(
            n.excerpt,
            n.next_to,
            n.offset,
            flags.get(n.excerpt.evidence.source_event_id, ()),
        )
        for _, _, n in kept
    )


class EvidenceRetriever:
    def __init__(self, store: Store) -> None:
        self._store = store

    def epoch(self, ctx: TrustedContext) -> int:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()
        return 0 if row is None else row[0]

    def _check_epoch(self, ctx: TrustedContext, expected: int) -> None:
        if self.epoch(ctx) != expected:
            raise PaError(ErrorCategory.STALE_REVISION, "owned context changed during retrieval")

    def search(
        self,
        ctx: TrustedContext,
        query: RetrievalQuery,
        *,
        exclude_event_ids: Sequence[EventId] = (),
    ) -> EvidenceSearchResult:
        """`exclude_event_ids` are events the caller will not use (the trigger it already holds).
        They are left out inside the search, before the AND-then-OR fallback decides whether
        anything matched, so a trigger that alone holds every word cannot hide the partial matches
        behind it."""
        terms = _terms(query.query, exact=bool(query.exact_event_ids))
        phrase_terms = tuple(word for word, _, _ in _words(query.query))
        epoch = self.epoch(ctx)
        where, params = _scope(ctx, query.connection_ids, query.cutoff, query.since)
        with self._store.db.reader() as conn:
            unavailable = _unavailable(conn, ctx, query.connection_ids)
            eligible, indexed, stale = _coverage(conn, where, params)
            exact: list[sqlite3.Row] = []
            if query.exact_event_ids:
                exact_where, exact_params = _scope(
                    ctx, query.connection_ids, query.cutoff, query.since, query.exact_event_ids
                )
                rows = conn.execute(
                    "SELECT e.*,b.body AS canonical_body,"
                    + _COPY_VALID
                    + " AS indexed_copy"
                    + _SOURCE_ROWS
                    + exact_where
                    + f" AND {_BODY_BOUNDED}",
                    exact_params,
                ).fetchall()
                by_id = {row["event_id"]: row for row in rows}
                exact = [by_id[event_id] for event_id in query.exact_event_ids if event_id in by_id]
            lexical: list[sqlite3.Row] = []
            remaining = CANDIDATE_LIMIT - len(exact)
            cap_reached = False
            phrase = '"' + " ".join(phrase_terms) + '"' if len(phrase_terms) > 1 else None

            def fetch(expression: str, limit: int, skip: Sequence[str]) -> list[sqlite3.Row]:
                """Owner-scoped candidates matching `expression`, newest first (a phrase match
                before the rest), without the `skip` events. Authorization and canonical-copy
                checks precede the cap; the phrase test is membership, not a global FTS score."""
                lexical_params: list[object] = [*params, expression]
                exclusions = ""
                if skip:
                    exclusions = f" AND e.event_id NOT IN ({','.join('?' for _ in skip)})"
                    lexical_params.extend(skip)
                priority = ""
                if phrase is not None:
                    priority = (
                        "(e.seq IN (SELECT rowid FROM evidence_fts WHERE evidence_fts MATCH ?)) "
                        "DESC,"
                    )
                    lexical_params.append(phrase)
                lexical_params.append(limit)
                return conn.execute(
                    "SELECT e.*,b.body AS canonical_body,"  # noqa: S608 - SQL is code-owned; all caller values are bound
                    + _COPY_VALID
                    + " AS indexed_copy"
                    + _SOURCE_ROWS
                    + where
                    + f" AND {_BODY_BOUNDED} AND {_COPY_VALID} "  # noqa: S608 - fixed validation predicates, no caller SQL
                    "AND e.seq IN (SELECT rowid FROM evidence_fts WHERE evidence_fts MATCH ?)"
                    + exclusions
                    + " ORDER BY "
                    + priority
                    + "e.observed_at DESC,e.event_id ASC LIMIT ?",
                    lexical_params,
                ).fetchall()

            if terms:
                already = [*exclude_event_ids, *(row["event_id"] for row in exact)]
                lexical = fetch(" AND ".join(f'"{term}"' for term in terms), remaining, already)
                cap_reached = len(lexical) == remaining
                if not lexical and len(terms) > 1:
                    # No message holds every word: take each word's newest matches, the rarest
                    # word first with an equal share of the slots, so a rare word is not behind a
                    # common one's many matches.
                    frequency = {
                        term: conn.execute(
                            "SELECT count(*)"  # noqa: S608 - SQL is code-owned; all caller values are bound
                            + _SOURCE_ROWS
                            + where
                            + f" AND {_BODY_BOUNDED} AND {_COPY_VALID} "  # noqa: S608 - fixed validation predicates, no caller SQL
                            "AND e.seq IN (SELECT rowid FROM evidence_fts "
                            "WHERE evidence_fts MATCH ?)",
                            [*params, f'"{term}"'],
                        ).fetchone()[0]
                        for term in terms
                    }
                    present = sorted(
                        (term for term in terms if frequency[term]),
                        key=lambda term: (frequency[term], _key(term)),
                    )
                    for position, term in enumerate(present):
                        quota = (remaining - len(lexical)) // (len(present) - position)
                        if not quota:
                            cap_reached = True
                            break
                        rows = fetch(
                            f'"{term}"', quota, [*already, *(r["event_id"] for r in lexical)]
                        )
                        lexical.extend(rows)
                        cap_reached |= frequency[term] > len(rows) and len(rows) == quota
        exact, rejected_exact = _checked(exact)
        lexical, rejected_lexical = _checked(lexical)
        rejected = [*rejected_exact, *rejected_lexical]
        stale |= bool(rejected)
        indexed -= sum(bool(row["indexed_copy"]) for row in rejected)
        # Stable sort preserves the preselected observation/ID order for equal own-body scores.
        lexical.sort(key=lambda row: -_score(row["canonical_body"], terms))
        candidates = [*exact, *lexical]
        excerpts, clipped = _excerpts(
            candidates[: query.limit],
            terms=terms,
            chars=query.excerpt_chars,
            max_bytes=query.max_excerpt_bytes,
        )
        self._check_epoch(ctx, epoch)
        return EvidenceSearchResult(
            owner_id=ctx.owner_id,
            owner_epoch=epoch,
            excerpts=excerpts,
            candidate_ids=tuple(EventId(row["event_id"]) for row in candidates),
            index_status=_status(stale=stale, incomplete=indexed != eligible or bool(unavailable)),
            eligible_count=eligible,
            indexed_count=indexed,
            unavailable_connection_ids=unavailable,
            truncated=clipped or len(candidates) > query.limit or cap_reached or bool(rejected),
        )

    def read(
        self,
        ctx: TrustedContext,
        event_ids: Sequence[EventId],
        *,
        connection_ids: Sequence[ConnectionId],
        cutoff: datetime,
        max_excerpt_bytes: int = 4096,
    ) -> EvidenceSearchResult:
        """Read requested canonical triggers in order, without requiring any derived index.

        Here completeness describes requested canonical availability. Unused unavailable
        connections remain diagnostic only. indexed_count is zero because the direct path
        does not consume FTS or retrieval_documents.
        """
        ids = _TRIGGERS.validate_python(tuple(event_ids))
        connections = _CONNECTIONS.validate_python(tuple(connection_ids))
        if type(max_excerpt_bytes) is not int or not 1 <= max_excerpt_bytes <= 4096:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "excerpt byte budget is outside fixed limits"
            )
        epoch = self.epoch(ctx)
        where, params = _scope(ctx, connections, cutoff, event_ids=ids, search=False)
        with self._store.db.reader() as conn:
            unavailable = _unavailable(conn, ctx, connections)
            eligible, readable, stale = _coverage(conn, where, params, direct=True)
            rows = conn.execute(
                "SELECT e.*,b.body AS canonical_body,"
                + _COPY_VALID
                + " AS indexed_copy"
                + _SOURCE_ROWS
                + where
                + f" AND {_BODY_BOUNDED}",
                params,
            ).fetchall()
        by_id = {row["event_id"]: row for row in rows}
        candidates, rejected = _checked([by_id[event_id] for event_id in ids if event_id in by_id])
        readable = len(candidates)
        stale |= bool(rejected)
        excerpts, clipped = _excerpts(candidates, terms=(), chars=512, max_bytes=max_excerpt_bytes)
        self._check_epoch(ctx, epoch)
        return EvidenceSearchResult(
            owner_id=ctx.owner_id,
            owner_epoch=epoch,
            excerpts=excerpts,
            candidate_ids=tuple(EventId(row["event_id"]) for row in candidates),
            index_status=_status(stale=stale, incomplete=readable != len(ids)),
            eligible_count=eligible,
            indexed_count=0,
            unavailable_connection_ids=unavailable,
            truncated=clipped or bool(rejected),
        )

    def rebuild(self, ctx: TrustedContext) -> None:
        """Replace only this owner's derived copies, using trigger-managed transactional FTS."""
        with self._store.writer.transaction() as conn:
            conn.execute("DELETE FROM retrieval_documents WHERE owner_id=?", (ctx.owner_id,))
            conn.execute(
                "INSERT INTO retrieval_documents SELECT * FROM retrieval_eligible WHERE owner_id=?",
                (ctx.owner_id,),
            )
