"""Typed memory as a retrieval source (D4.14b, owner decision of 28 October 2026).

Facts, obligations and the owner's profile lines are found by the same hybrid search that finds
messages, but what the model reads never comes from the index. Two rules keep the guarantees the
rest of the system gives:

1. **Selection by retrieval, content from the record.** `sync` writes one index entry per current
   record into the `memory` corpus of the chunk index (migration 026): the words that help find it
   (entity name, predicate words, value text, an obligation's title), named by the record's
   identity (`fact:<id>`, `obligation:<id>`). `search` returns only identities from that index and
   then re-reads each record from its own table after the checks the rest of the system applies:
   owner scope, the fact's validity window and support (`FactService.query`, which rejects an
   erased, superseded, retracted, out-of-scope or uncertain value), a still-quotable source for
   every owner-profile line, and an obligation whose title and evidence are still there. A stale
   index entry therefore cannot put an erased or superseded value in front of a model; the entry
   itself is deleted by triggers (migration 026) and by the next `sync`.
2. **Typed and labelled.** A hit is a `MemoryRecord` with its kind, its reference (`fact:<id>`,
   `obligation:<id>`, `profile:<section>`), the events that support it, and its validity. It is
   never message text. John's own replies are not indexed: only records with a source behind them.

Candidate facts (the triage extraction's output before the owner confirms) are not indexed: the
fact service does not call them supported either.

Nothing here writes a record or decides anything; `sync` only maintains the derived index.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, EventId
from pa.core.models import (
    EntityReference,
    EvidenceRef,
    FactAssertion,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQuery,
    FactQueryStatus,
    Money,
    Obligation,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import PaError
from pa.db.codec import from_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.memory.chunk_index import (
    MAX_MEMORY_ENTRIES,
    ChunkHit,
    ChunkIndex,
    ChunkQuery,
    MemoryEntry,
    MemorySyncReport,
)
from pa.memory.chunks import Corpus
from pa.memory.conversation import CHAT_PROVIDER_PREFIX
from pa.memory.evidence import entity_in, validate_evidence
from pa.memory.facts import FactService
from pa.memory.owner_profile import PROFILE_PREDICATE_PREFIX

MAX_FACT_ENTRIES = 3000
MAX_OBLIGATION_ENTRIES = 1500
MAX_QUERY_CHARS = 256
HIT_POOL = 24
MAX_RECORDS = 8
MAX_PROFILE_LINES = 3
MAX_VALUE_CHARS = 200
REDACTED_TITLE = "Source erased"  # what the erasure redaction of migration 010 leaves
_WORDS = re.compile(r"\w+", re.UNICODE)
_MAX_LEXICAL_WORDS = 8


class MemoryKind(StrEnum):
    FACT = "fact"
    OBLIGATION = "obligation"
    PROFILE = "profile"


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """One typed record, read from its own row just now.

    `ref` is the typed reference the evidence carries (`fact:<id>`, `obligation:<id>`,
    `profile:<section>`). `label` is the subject's display name (fact), the obligation's kind, or
    the profile section; `text` is the value (fact), the title (obligation) or the stated lines
    (profile), all still untrusted text for the caller to quote. `supports` are the source events
    the record rests on; `effective` is the fact's validity window; `obligation` is the full
    record for an obligation hit."""

    kind: MemoryKind
    ref: str
    label: str
    text: str
    score: float
    supports: tuple[EventId, ...] = ()
    effective: TimeWindow | None = None
    observed_at: datetime | None = None
    predicate: str | None = None
    subject_id: EntityId | None = None
    lines: tuple[str, ...] = ()
    obligation: Obligation | None = None


def _predicate_words(predicate: str) -> str:
    return predicate.replace(".", " ").replace("_", " ")


def _value_text(conn: sqlite3.Connection, ctx: TrustedContext, value: object) -> str | None:
    """A plain text for a fact value, for the index and for rendering. None when the value has no
    text form (an entity that is gone)."""
    if isinstance(value, str):
        return value[:MAX_VALUE_CHARS]
    if isinstance(value, Money):
        return f"{value.amount_minor} minor units {value.currency}"
    if isinstance(value, TimeWindow):
        if value.label:
            return value.label[:MAX_VALUE_CHARS]
        bounds = [b for b in (value.start, value.end, value.start_day, value.end_day) if b]
        return " ".join(b.isoformat() for b in bounds) or None
    if isinstance(value, EntityReference):
        entity = entity_in(conn, ctx, value.entity_id)
        return None if entity is None else entity.display_name
    return None


def _profile_lines(value: str) -> list[tuple[str, str]]:
    """The well-formed `label=value` lines of a stored profile value, in order."""
    found: list[tuple[str, str]] = []
    for raw in value.split("\n"):
        label, sep, text = raw.partition("=")
        if sep and label.strip() and text.strip():
            found.append((label.strip(), text.strip()))
    return found


class MemoryIndex:
    """The `memory` corpus of a chunk index, kept in step with the live records, and a search over
    it that returns re-read, re-checked records (see the module docstring)."""

    def __init__(
        self,
        store: Store,
        chunks: ChunkIndex,
        clock: Clock,
        *,
        owner_entity: EntityId | None = None,
    ) -> None:
        """`owner_entity`, when the caller knows it, is the only subject an owner-profile line may
        be about; without it the line is still refused unless the owner's own chat message
        supports it."""
        self._owner_entity = owner_entity
        self._store = store
        self._chunks = chunks
        self._clock = clock
        self._facts = FactService(store, clock)
        self._obligations = ObligationRepository(store.db)

    # --- keeping the index in step -----------------------------------------------------------

    def sync(self, ctx: TrustedContext) -> MemorySyncReport:
        """Index every current record and drop the entries of records that are not current any
        more. Reading happens outside the write transaction; the chunk index writes the result in
        one. Safe to repeat: an unchanged record leaves its rows and vectors alone."""
        entries = [*self._fact_entries(ctx), *self._obligation_entries(ctx)]
        return self._chunks.index_memory(ctx, entries[:MAX_MEMORY_ENTRIES], complete=True)

    def _fact_entries(self, ctx: TrustedContext) -> list[MemoryEntry]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT fc.fact_id, fc.predicate, fc.payload_json, fc.recorded_at,"
                " en.display_name FROM fact_changes fc JOIN entities en"
                " ON en.owner_id=fc.owner_id AND en.entity_id=fc.subject_id"
                " WHERE fc.owner_id=? AND fc.operation='assert' AND fc.erased=0"
                " AND fc.payload_json IS NOT NULL"
                # Candidates are filtered before the LIMIT: triage publishes one per dated
                # window, and thousands of newer ones must not push confirmed facts out of the
                # index. json_valid guards the bare json_extract, which fails on bad JSON.
                " AND COALESCE(CASE WHEN json_valid(fc.payload_json)"
                " THEN json_extract(fc.payload_json, '$.authority') END, '') <> ?"
                " AND NOT EXISTS ("
                "SELECT 1 FROM fact_supersessions s WHERE s.owner_id=fc.owner_id"
                " AND s.target_fact_id=fc.fact_id) ORDER BY fc.rowid DESC LIMIT ?",
                (ctx.owner_id, FactAuthority.CANDIDATE.value, MAX_FACT_ENTRIES),
            ).fetchall()
            entries: list[MemoryEntry] = []
            for row in rows:
                try:
                    delta = FactDelta.model_validate_json(row["payload_json"])
                except ValueError:
                    continue
                if (
                    delta.operation is not FactOperation.ASSERT
                    or delta.value is None
                    or delta.authority is FactAuthority.CANDIDATE
                    or not self._supported(conn, ctx, delta.evidence)
                ):
                    continue
                value = _value_text(conn, ctx, delta.value)
                if value is None:
                    continue
                recorded = from_text(row["recorded_at"])
                if row["predicate"].startswith(PROFILE_PREDICATE_PREFIX):
                    if not self._owner_stated(
                        conn, ctx, delta.authority, delta.subject_id, delta.evidence
                    ):
                        continue
                    section = row["predicate"].removeprefix(PROFILE_PREDICATE_PREFIX)
                    texts = tuple(
                        f"{section} {label} {text}"
                        for label, text in _profile_lines(str(delta.value))
                    )
                    kind = "profile"
                else:
                    texts = (f"{row['display_name']} {_predicate_words(row['predicate'])} {value}",)
                    kind = "fact"
                if texts:
                    entries.append(
                        MemoryEntry(
                            f"fact:{row['fact_id']}", kind, texts, recorded, delta.observed_at
                        )
                    )
            return entries

    def _obligation_entries(self, ctx: TrustedContext) -> list[MemoryEntry]:
        entries: list[MemoryEntry] = []
        obligations = self._obligations.list_obligations(ctx)[-MAX_OBLIGATION_ENTRIES:]
        with self._store.db.reader() as conn:
            for obligation in obligations:
                if obligation.title == REDACTED_TITLE or not self._supported(
                    conn, ctx, obligation.evidence, any_ref=True
                ):
                    continue
                entries.append(
                    MemoryEntry(
                        f"obligation:{obligation.obligation_id}",
                        "obligation",
                        (f"{obligation.kind.value} {obligation.title}",),
                        obligation.created_at,
                    )
                )
        return entries

    def _own_chat_events(
        self, conn: sqlite3.Connection, ctx: TrustedContext, event_ids: Sequence[EventId]
    ) -> set[str]:
        """The given events that are the owner's own chat messages with John: a retained event
        with the reserved chat provider prefix (only `ConversationLog` stores that) that has an
        owner turn. A third party's message, a source-adapter event or a reply never qualifies."""
        wanted = tuple(dict.fromkeys(event_ids))
        if not wanted:
            return set()
        rows = conn.execute(
            "SELECT e.event_id FROM source_events e JOIN conversation_turns t"  # noqa: S608 - placeholders only
            " ON t.owner_id=e.owner_id AND t.event_id=e.event_id AND t.role='owner'"
            " WHERE e.owner_id=? AND e.retention='retained' AND substr(e.provider_id, 1, ?)=?"
            f" AND e.event_id IN ({','.join('?' for _ in wanted)})",
            (ctx.owner_id, len(CHAT_PROVIDER_PREFIX), CHAT_PROVIDER_PREFIX, *wanted),
        ).fetchall()
        return {row[0] for row in rows}

    def _owner_stated(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        authority: FactAuthority,
        subject: EntityId,
        refs: Sequence[EvidenceRef],
    ) -> bool:
        """An owner-profile fact is what the owner said: owner authority, about the owner (when
        known), resting only on the owner's own chat messages."""
        if authority is not FactAuthority.OWNER:
            return False
        if self._owner_entity is not None and subject != self._owner_entity:
            return False
        events = [ref.source_event_id for ref in refs]
        return bool(events) and set(events) <= self._own_chat_events(conn, ctx, events)

    def _in_scope(
        self, ctx: TrustedContext, refs: Sequence[EvidenceRef], connection_ids: Sequence[str]
    ) -> bool:
        """At least one evidence event sits on one of the given connections."""
        events = tuple(dict.fromkeys(ref.source_event_id for ref in refs))
        if not events or not connection_ids:
            return False
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT 1 FROM source_events WHERE owner_id=?"  # noqa: S608 - placeholders only
                f" AND event_id IN ({','.join('?' for _ in events)})"
                f" AND connection_id IN ({','.join('?' for _ in connection_ids)}) LIMIT 1",
                (ctx.owner_id, *events, *connection_ids),
            ).fetchone()
        return row is not None

    def _supported(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        refs: Sequence[EvidenceRef],
        *,
        any_ref: bool = False,
    ) -> bool:
        """Every (or, with `any_ref`, at least one) evidence span is still retained, unretracted
        and quotable. The same check a fact read applies, without a connection scope."""
        ok = 0
        for ref in refs:
            try:
                validate_evidence(conn, ctx, ref, publishing=False)
            except PaError:
                if not any_ref:
                    return False
            else:
                ok += 1
        return ok > 0 if any_ref else True

    # --- searching ---------------------------------------------------------------------------

    def search(
        self,
        ctx: TrustedContext,
        query: str,
        *,
        valid_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        known_at: datetime | None = None,
        limit: int = MAX_RECORDS,
    ) -> tuple[MemoryRecord, ...]:
        """The records that answer `query`, best first, each re-read from its own row.

        `valid_at` is the instant the question is about (a fact must hold then); `known_at` is the
        as-of cutoff (default now). `connection_ids` (one to eight active connections) scope the
        support of facts as every other fact read does; the owner-profile facts rest on the
        control connection, so a caller that wants them includes it. A hit whose record is no
        longer servable is skipped and takes no place."""
        hits = self._hits(ctx, query, known_at)
        if not hits or not connection_ids:
            return ()
        valid_at = ensure_utc(valid_at)
        known = ensure_utc(known_at or self._clock.now())
        records: dict[str, MemoryRecord] = {}
        profile: dict[str, list[MemoryRecord]] = {}
        for rank, hit in enumerate(hits):
            kind, _, record_id = hit.source_ref.partition(":")
            score = 1.0 / (1 + rank)
            if kind == "obligation":
                found = self._obligation(ctx, record_id, score, connection_ids)
                if found is not None:
                    records.setdefault(found.ref, found)
            elif kind == "fact":
                found = self._fact(ctx, record_id, hit, score, valid_at, known, connection_ids)
                if found is None:
                    continue
                if found.kind is MemoryKind.PROFILE:
                    profile.setdefault(found.ref, []).append(found)
                else:
                    records.setdefault(found.ref, found)
        for ref, parts in profile.items():
            records.setdefault(ref, _merge_profile(ref, parts))
        ordered = sorted(records.values(), key=lambda r: -r.score)
        return tuple(ordered[: min(limit, MAX_RECORDS)])

    def fact_slots(
        self,
        ctx: TrustedContext,
        query: str,
        *,
        valid_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
        known_at: datetime | None = None,
        limit: int = 4,
    ) -> tuple[FactQuery, ...]:
        """The fact slots (subject and predicate) of the fact hits, for a caller that reads facts
        itself and validates them its own way (the context builder). Owner-profile slots are left
        out: the profile reaches a model through its own block."""
        records = self.search(
            ctx, query, valid_at=valid_at, connection_ids=connection_ids, known_at=known_at
        )
        slots: dict[tuple[str, str], FactQuery] = {}
        for record in records:
            if record.kind is MemoryKind.FACT and record.subject_id and record.predicate:
                slots.setdefault(
                    (record.subject_id, record.predicate),
                    FactQuery(subject_id=record.subject_id, predicate=record.predicate),
                )
        return tuple(slots.values())[:limit]

    def _hits(
        self, ctx: TrustedContext, text: str, known_at: datetime | None
    ) -> tuple[ChunkHit, ...]:
        question = " ".join(text.split())[:MAX_QUERY_CHARS]
        if not _WORDS.search(question):
            return ()
        with self._store.db.reader() as conn:
            present = conn.execute(
                "SELECT 1 FROM retrieval_chunks WHERE owner_id=? AND corpus='memory' LIMIT 1",
                (ctx.owner_id,),
            ).fetchone()
        if present is None:
            return ()  # nothing indexed: no embedding call, no search
        cutoff = ensure_utc(known_at or self._clock.now())
        words_only = self._chunks.dense is None
        if words_only:
            # The lexical lane refuses a query of more than eight words; take the longest.
            words = sorted(set(_WORDS.findall(question)), key=lambda w: (-len(w), w))
            question = " ".join(words[:_MAX_LEXICAL_WORDS])
        try:
            query = ChunkQuery(
                corpora=(Corpus.MEMORY,),
                query=question,
                cutoff=cutoff,
                now=cutoff,
                limit=HIT_POOL,
            )
            if words_only:
                return self._chunks.search(ctx, query).hits
            return self._chunks.hybrid_search(ctx, query).hits
        except (PaError, ValueError):
            return ()

    # --- reading a record from its own row ---------------------------------------------------

    def _obligation(
        self,
        ctx: TrustedContext,
        obligation_id: str,
        score: float,
        connection_ids: tuple[ConnectionId, ...],
    ) -> MemoryRecord | None:
        obligation = self._obligations.get_obligation(ctx, obligation_id)
        if obligation is None or obligation.owner_id != ctx.owner_id:
            return None
        with self._store.db.reader() as conn:
            supported = self._supported(conn, ctx, obligation.evidence, any_ref=True)
        if (
            obligation.title == REDACTED_TITLE
            or not supported
            or not self._in_scope(ctx, obligation.evidence, connection_ids)
        ):
            return None
        return MemoryRecord(
            kind=MemoryKind.OBLIGATION,
            ref=f"obligation:{obligation.obligation_id}",
            label=obligation.kind.value,
            text=obligation.title,
            score=score,
            supports=tuple(dict.fromkeys(r.source_event_id for r in obligation.evidence)),
            obligation=obligation,
        )

    def _fact(
        self,
        ctx: TrustedContext,
        fact_id: str,
        hit: ChunkHit,
        score: float,
        valid_at: datetime,
        known_at: datetime,
        connection_ids: tuple[ConnectionId, ...],
    ) -> MemoryRecord | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT subject_id, predicate FROM fact_changes WHERE owner_id=? AND fact_id=?",
                (ctx.owner_id, fact_id),
            ).fetchone()
        if row is None:
            return None
        try:
            result = self._facts.query(
                ctx,
                EntityId(row["subject_id"]),
                row["predicate"],
                valid_at=valid_at,
                known_at=known_at,
                connection_ids=connection_ids,
            )
        except PaError:
            return None
        if result.status is not FactQueryStatus.SUPPORTED:
            return None
        assertion = next((a for a in result.assertions if a.fact_id == fact_id), None)
        if assertion is None:
            return None  # superseded, retracted, erased or not valid at that time
        if assertion.predicate.startswith(PROFILE_PREDICATE_PREFIX):
            return self._profile_line(ctx, assertion, hit, score)
        with self._store.db.reader() as conn:
            text = _value_text(conn, ctx, assertion.value)
            entity = entity_in(conn, ctx, assertion.subject_id)
        if text is None or entity is None:
            return None
        return MemoryRecord(
            kind=MemoryKind.FACT,
            ref=f"fact:{assertion.fact_id}",
            label=entity.display_name,
            text=text,
            score=score,
            supports=tuple(dict.fromkeys(r.source_event_id for r in assertion.evidence)),
            effective=assertion.effective,
            observed_at=assertion.observed_at,
            predicate=assertion.predicate,
            subject_id=assertion.subject_id,
        )

    def _profile_line(
        self, ctx: TrustedContext, assertion: FactAssertion, hit: ChunkHit, score: float
    ) -> MemoryRecord | None:
        """The one stated line the hit points at, if its value is still quotable from a source
        that supports the section (the rule `OwnerProfile` applies). The record's reference
        is the head fact's (`fact:<id>`); the section is its label."""
        lines = _profile_lines(str(assertion.value))
        if not 0 <= hit.ordinal < len(lines):
            return None
        with self._store.db.reader() as conn:
            stated = self._owner_stated(
                conn, ctx, assertion.authority, assertion.subject_id, assertion.evidence
            )
        if not stated:
            return None
        label, text = lines[hit.ordinal]
        quotes: dict[str, EventId] = {}
        for ref in assertion.evidence:
            body = self._store.events.get_body(ctx, ref.source_event_id)
            if body is None:
                continue
            try:
                quotes.setdefault(ref.quote(body), ref.source_event_id)
            except PaError:
                continue
        source = quotes.get(text)
        if source is None:
            return None
        section = assertion.predicate.removeprefix(PROFILE_PREDICATE_PREFIX)
        return MemoryRecord(
            kind=MemoryKind.PROFILE,
            # Cited by the head fact that states it, which the erasure triggers know by identity;
            # the section is only the label.
            ref=f"fact:{assertion.fact_id}",
            label=section,
            text=text,
            score=score,
            supports=(source,),
            effective=assertion.effective,
            observed_at=assertion.observed_at,
            predicate=assertion.predicate,
            subject_id=assertion.subject_id,
            lines=(f"{label}={text}",),
        )


def _merge_profile(ref: str, parts: list[MemoryRecord]) -> MemoryRecord:
    """The hits of one profile section as one record: its best line first, at most three."""
    first = parts[0]
    lines = tuple(dict.fromkeys(line for part in parts for line in part.lines))[:MAX_PROFILE_LINES]
    supports = tuple(dict.fromkeys(event for part in parts for event in part.supports))
    return MemoryRecord(
        kind=MemoryKind.PROFILE,
        ref=ref,
        label=first.label,
        text="; ".join(lines),
        score=first.score,
        supports=supports,
        effective=first.effective,
        observed_at=first.observed_at,
        predicate=first.predicate,
        subject_id=first.subject_id,
        lines=lines,
    )
