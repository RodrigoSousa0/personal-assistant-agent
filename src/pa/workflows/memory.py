"""Workflow memory: approved workflows as retrievable procedures (D5.6b; AD-26 item 3, AWM).

An approved workflow is indexed in corpus `workflow` of the shared chunk index as one short
document: the task family and its everyday words, the site, the typed inputs it sends, and a
summary of its steps by operation. Everything in that text is something code owns (the family
lexicon below, the registered site and host, field names, operation names). No page text, locator
value or literal from a URL ever enters it, so nothing a site says can make a workflow easier or
harder to find, and the corpus holds a procedure, never evidence.

A request finds a workflow by retrieval over those documents, not by name. The index only
nominates: the ladder then loads each nominee from the store and runs only an approved version
owned by the same owner, so a stale index row can never replay a retired workflow. Retiring a
workflow removes it from the index through the index's own expiry (`index_texts` with an expiry
that has passed, then `purge_expired`), because `memory/` offers no delete and is not edited here.

Under the hybrid retrieval profile the memory shares the process's `ChunkIndex(dense=...)`, so a
request in other words still nominates the workflow (AD-26, D5.6e). The lexical lane stays the
reference and the fallback: without a dense index, or while the embedder is down, the result is
exactly what `ChunkIndex.search` gives. Retrieval only nominates; the ladder checks family, site
and approval state in code before anything runs.

The second half of this module is the observation cache (AD-26 decision 1, corpus `observation`):
the typed results of a workflow run, kept for a short time per kind and served again to the
identical typed request. They are observed, untrusted data. They are read back by exact key, are
re-validated as typed records on every read, belong to no source event and so can never be
evidence, and nothing here ever reads another corpus.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ValidationError

from pa.core.clock import Clock, ensure_utc, to_owner_local
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory.chunk_index import (
    MAX_QUERY_TERMS,
    ChunkHit,
    ChunkIndex,
    ChunkQuery,
    DegradedReason,
    TextItem,
)
from pa.memory.chunks import Corpus, Structure
from pa.workflows.model import (
    ClickStep,
    ExtractListStep,
    FillStep,
    GotoStep,
    Workflow,
    WorkflowRole,
    WorkflowState,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

SOURCE_PREFIX = "workflow:"
SOURCE_KIND = "workflow"
HIT_LIMIT = 8
# The dense lane embeds the whole request, not only the first eight words the lexical lane may use:
# "...to Lisbon for the twentieth" is where the destination is. `ChunkQuery.query` caps the length.
DENSE_QUERY_TERMS = 24
MAX_QUERY_CHARS = 256
# Without these the dense lane did not run, so the fused list is not a real hybrid result: the
# lexical reference answers instead.
_NO_DENSE_LANE = frozenset({DegradedReason.EMBEDDER_UNAVAILABLE, DegradedReason.NO_GENERATION})
# What owners call each family, in plain words. Code-owned and finite: a new family adds a row.
FAMILY_WORDS = {
    "flight_search": (
        "flight flights plane airplane airfare ticket tickets airline fare fares trip travel "
        "price prices cheapest compare search find"
    ),
}
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "from",
        "with",
        "that",
        "this",
        "you",
        "your",
        "please",
        "can",
        "could",
        "would",
        "should",
        "what",
        "when",
        "where",
        "which",
        "have",
        "has",
        "had",
        "are",
        "was",
        "were",
        "not",
        "any",
        "all",
        "some",
        "into",
        "onto",
        "about",
        "over",
        "under",
        "then",
        "than",
        "its",
        "our",
        "out",
        "get",
        "got",
        "let",
        "lets",
        "need",
        "want",
        "like",
        "just",
    }
)
_WORD = re.compile(r"[a-z0-9]+")


def _plain(name: str) -> str:
    return name.replace("_", " ")


def task_text(workflow: Workflow) -> str:
    """The indexed description: family words, site, inputs and a step summary by operation."""
    route = any(isinstance(step, GotoStep) for step in workflow.steps) and not any(
        isinstance(step, FillStep | ClickStep) for step in workflow.steps
    )
    method = (
        "opens the search results page from a route over the typed inputs"
        if route
        else "fills the search form clicks search and waits for the results"
    )
    reads = sum(1 for step in workflow.steps if isinstance(step, ExtractListStep))
    return "\n".join(
        [
            f"Task {_plain(workflow.task_family)}: {FAMILY_WORDS.get(workflow.task_family, '')}.",
            f"Site {_plain(workflow.site_key)} at {' '.join(workflow.approved_hosts)}.",
            "Inputs " + " ".join(_plain(name) for name in workflow.outbound_fields) + ".",
            f"Steps: {len(workflow.steps)} in total; it {method}; "
            f"then reads {reads} list of flight offers as typed records.",
        ]
    )


def build_query(
    task_family: str, site_key: str | None, phrase: str, *, limit: int = MAX_QUERY_TERMS
) -> str:
    """At most `limit` (default eight) distinct words, family first, then the site, then the
    owner's own words. A longer list starts with the shorter one, so the lexical lane of a wide
    query sees exactly the words a plain query would."""
    words: list[str] = []

    def add(text: str, *, keep_short: bool = False) -> None:
        for word in _WORD.findall(text.lower()):
            if word in _STOPWORDS or (len(word) < 3 and not keep_short):
                continue
            if word not in words and len(words) < limit:
                words.append(word)

    add(_plain(task_family))
    if site_key is not None:
        add(_plain(site_key), keep_short=True)  # `site a` and `site b` differ in one letter
    add(phrase)
    while len(" ".join(words)) > MAX_QUERY_CHARS and len(words) > 1:
        words.pop()
    return " ".join(words)


@dataclass(frozen=True, slots=True)
class WorkflowHit:
    workflow_id: str
    rank: int
    score: float


class WorkflowMemory:
    """`chunks` is the process's shared chunk index. With a dense lane (the hybrid profile) a
    search is fused by meaning; without one, or with None (the lexical profile), it is today's
    keyword search."""

    def __init__(
        self,
        store: Store,
        workflows: WorkflowStore,
        clock: Clock,
        *,
        chunks: ChunkIndex | None = None,
    ) -> None:
        self._store = store
        self._index = chunks if chunks is not None else ChunkIndex(store)
        self._workflows = workflows
        self._clock = clock

    def _item(self, stored: StoredWorkflow, *, expires_at: datetime | None = None) -> TextItem:
        workflow = stored.workflow
        return TextItem(
            source_kind=SOURCE_KIND,
            source_ref=SOURCE_PREFIX + workflow.workflow_id,
            text=task_text(workflow),
            structure=Structure.DOCUMENT,
            label=workflow.task_family,
            title=f"{workflow.task_family} on {workflow.site_key}",
            at=stored.created_at,
            expires_at=expires_at,
        )

    def refresh(self, ctx: TrustedContext, workflow_id: str) -> None:
        """Make the index agree with the store for one workflow: its approved version is indexed
        (replacing an older version's text), and a workflow with none is removed."""
        versions = self._workflows.versions(ctx, workflow_id)
        approved = [
            stored
            for stored in versions
            if stored.state is WorkflowState.APPROVED
            and stored.workflow.role is WorkflowRole.WORKFLOW
        ]
        if approved:
            self._index.index_texts(ctx, Corpus.WORKFLOW, [self._item(approved[-1])])
            return
        if not versions:
            return
        last = versions[-1]
        expires = max(self._clock.now(), last.created_at + timedelta(microseconds=1))
        self._index.index_texts(ctx, Corpus.WORKFLOW, [self._item(last, expires_at=expires)])
        self._index.purge_expired(ctx, expires, corpus=Corpus.WORKFLOW)

    def sync(self, ctx: TrustedContext) -> None:
        """Reconcile the whole corpus with the store, for recovery after a crash between an
        approval and its indexing. Idempotent; the ladder does not call it per request."""
        for workflow_id in sorted(
            {v.workflow.workflow_id for v in self._workflows.list_versions(ctx)}
        ):
            self.refresh(ctx, workflow_id)

    def search(
        self,
        ctx: TrustedContext,
        *,
        task_family: str,
        site_key: str | None,
        phrase: str,
    ) -> tuple[WorkflowHit, ...]:
        """Nominees for a request, best first. Typed family and site come from trusted routing;
        the phrase is the owner's own words."""
        now = self._clock.now()
        found = self._nominees(ctx, task_family, site_key, phrase, now)
        seen: set[str] = set()
        hits: list[WorkflowHit] = []
        for hit in found:
            if hit.source_ref.startswith(SOURCE_PREFIX) and hit.source_ref not in seen:
                seen.add(hit.source_ref)
                hits.append(
                    WorkflowHit(
                        hit.source_ref.removeprefix(SOURCE_PREFIX), len(hits) + 1, hit.score
                    )
                )
        return tuple(hits)

    def _nominees(
        self,
        ctx: TrustedContext,
        task_family: str,
        site_key: str | None,
        phrase: str,
        now: datetime,
    ) -> tuple[ChunkHit, ...]:
        def query(text: str) -> ChunkQuery:
            return ChunkQuery(
                corpora=(Corpus.WORKFLOW,),
                query=text,
                cutoff=now,
                now=now,
                limit=HIT_LIMIT,
            )

        if self._index.dense is not None:
            wide = build_query(task_family, site_key, phrase, limit=DENSE_QUERY_TERMS)
            fused = self._index.hybrid_search(ctx, query(wide))
            if not _NO_DENSE_LANE & set(fused.degraded_reasons):
                return fused.hits
        # The reference, and the fallback while the embedder is down or has built no vectors.
        return self._index.search(ctx, query(build_query(task_family, site_key, phrase))).hits

    def indexed(self, ctx: TrustedContext) -> bool:
        """Whether this owner has any workflow chunk (a forget leaves none)."""
        with self._store.db.reader() as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM retrieval_chunks WHERE owner_id=? AND corpus=? LIMIT 1",
                    (ctx.owner_id, Corpus.WORKFLOW.value),
                ).fetchone()
                is not None
            )

    def forget_all(self, ctx: TrustedContext) -> int:
        """Erase this owner's workflow chunks, text and vectors (`pa forget`); returns how many.
        The approved workflows stay in the store, so `sync` can index them again; this is the
        index's erasure, and retiring a workflow is the owner's own, separate act."""
        erased = _erase(self._store, ctx, Corpus.WORKFLOW)
        _erase_snapshots(self._store, ctx)
        return erased


# --- The observation cache (D5.6e) -----------------------------------------------------------

OBSERVATION_PREFIX = "observation:"
MAX_OBSERVATION_RECORDS = 16
MAX_OBSERVATION_TTL = timedelta(days=7)
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


class ObservationKind(StrEnum):
    """What was observed. The kind decides how long it stays true enough to serve again."""

    FLIGHT_OFFERS = "flight_offers"
    PRICES_AVAILABILITY = "prices_availability"
    DEADLINES = "deadlines"
    OPENING_HOURS = "opening_hours"


@dataclass(frozen=True, slots=True)
class ObservationTtls:
    """How long an observation of each kind is served. Offers, prices and availability change
    within the hour; deadlines and opening hours change at most daily. Each is a setting."""

    flight_offers: timedelta = timedelta(minutes=30)
    prices_availability: timedelta = timedelta(minutes=30)
    deadlines: timedelta = timedelta(hours=24)
    opening_hours: timedelta = timedelta(hours=24)

    def __post_init__(self) -> None:
        for kind in ObservationKind:
            if not timedelta(0) < self.for_kind(kind) <= MAX_OBSERVATION_TTL:
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "an observation lifetime is out of range"
                )

    def for_kind(self, kind: ObservationKind) -> timedelta:
        match kind:
            case ObservationKind.FLIGHT_OFFERS:
                return self.flight_offers
            case ObservationKind.PRICES_AVAILABILITY:
                return self.prices_availability
            case ObservationKind.DEADLINES:
                return self.deadlines
            case ObservationKind.OPENING_HOURS:
                return self.opening_hours


@dataclass(frozen=True, slots=True)
class CachedObservation[R: BaseModel]:
    """Typed records read back from the cache, and when they were observed and stop being served."""

    records: tuple[R, ...]
    observed_at: datetime
    expires_at: datetime


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def observed_at_note(observed_at: datetime, now: datetime) -> str:
    """The words that go with a cached answer, in the owner's own time zone and day: "observed at
    14:05" today, "observed yesterday at 23:50" the day before, else "observed Mon 26 Oct 23:50".

    The day is the owner's calendar day (a Brussels date), not 24 elapsed hours, so it is right
    on the 23- and 25-hour days. Names are fixed English tables, not the host's locale. The
    repeated hour of 25 October 2026 shows the same clock time twice, which is what the owner's
    clock showed."""
    seen = to_owner_local(observed_at)
    days = (to_owner_local(now).date() - seen.date()).days
    if days == 0:
        return f"observed at {seen:%H:%M}"
    if days == 1:
        return f"observed yesterday at {seen:%H:%M}"
    # Older, or ahead of now (a clock set back): the date is the one thing that is never wrong.
    weekday, month = _WEEKDAYS[seen.weekday()], _MONTHS[seen.month - 1]
    return f"observed {weekday} {seen.day} {month} {seen:%H:%M}"


def _digest(request_hash: str) -> str:
    if not _SHA256.fullmatch(request_hash):
        raise PaError(ErrorCategory.INVALID_INPUT, "an observation is keyed by a sha256 hash")
    return request_hash.removeprefix("sha256:")


def _erase(store: Store, ctx: TrustedContext, corpus: Corpus, prefix: str | None = None) -> int:
    """Delete this owner's chunks of one corpus (optionally one source-ref prefix). The vectors go
    with the chunks (foreign-key cascade) and the FTS copy by trigger; the WAL is then
    checkpointed so the text does not linger."""
    sql = "DELETE FROM retrieval_chunks WHERE owner_id=? AND corpus=?"
    params: list[object] = [ctx.owner_id, corpus.value]
    if prefix is not None:
        sql += " AND substr(source_ref, 1, ?)=?"
        params += [len(prefix), prefix]
    with store.writer.transaction() as conn:
        deleted = conn.execute(sql, params).rowcount
    if deleted:
        store.writer.checkpoint()
    return deleted


def _erase_snapshots(store: Store, ctx: TrustedContext) -> None:
    """The regions that replays kept for honing (D5.6c) are page text; a forget empties them."""
    with store.writer.transaction() as conn:
        conn.execute("DELETE FROM workflow_step_snapshots WHERE owner_id = ?", (ctx.owner_id,))
    store.writer.checkpoint()


class ObservationCache:
    """Typed results of a workflow run in corpus `observation`, keyed by the hash of the typed
    request (`ladder.request_hash`), each kind with its own time to live.

    One chunk per record, holding the record as canonical JSON, so that what comes back is a typed
    record again, re-validated on every read: a stored row that was changed, cut short or given an
    extra field is a miss, never an answer. Reads are by exact key and never search text, and the
    corpus holds no source event, so an observation cannot be cited as evidence of anything the
    owner said or did. Lifetimes are enforced when reading (an expired row is never returned) and
    again by the purge, which also removes the vectors.
    """

    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        chunks: ChunkIndex | None = None,
        ttls: ObservationTtls | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._index = chunks if chunks is not None else ChunkIndex(store)
        self._ttls = ttls or ObservationTtls()

    @staticmethod
    def _prefix(kind: ObservationKind, request_hash: str) -> str:
        return f"{OBSERVATION_PREFIX}{kind.value}:{_digest(request_hash)}:"

    def store(
        self,
        ctx: TrustedContext,
        kind: ObservationKind,
        request_hash: str,
        records: Sequence[BaseModel],
        *,
        observed_at: datetime,
    ) -> int:
        """Keep `records` as the observation for this request, replacing an earlier one. Returns
        how many were kept: none for an empty result (nothing was seen, so there is nothing to
        serve again) or for one that has already outlived its time to live. An observation is
        counted from when it was seen, and a time ahead of the clock is taken as now, so a wrong
        record cannot lengthen its own life."""
        prefix = self._prefix(kind, request_hash)
        # Expired rows are already unservable; do not let them sit on disk until the daily pass.
        # Before anything else, so a store that keeps nothing clears them too.
        self.purge(ctx)
        if len(records) > MAX_OBSERVATION_RECORDS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "too many records to keep")
        now = self._clock.now()
        seen = min(ensure_utc(observed_at), now)
        expires = seen + self._ttls.for_kind(kind)
        _erase(self._store, ctx, Corpus.OBSERVATION, prefix)
        if not records or expires <= now:
            return 0
        items = [
            TextItem(
                source_kind=kind.value,
                source_ref=f"{prefix}{len(records):03d}:{number:03d}",
                text=record.model_dump_json(),
                structure=Structure.MESSAGE,
                label=kind.value,
                at=seen,
                expires_at=expires,
            )
            for number, record in enumerate(records)
        ]
        return self._index.index_texts(ctx, Corpus.OBSERVATION, items).indexed

    def lookup[R: BaseModel](
        self,
        ctx: TrustedContext,
        kind: ObservationKind,
        request_hash: str,
        record_type: type[R],
    ) -> CachedObservation[R] | None:
        """The live observation for this request as typed records, or None."""
        prefix = self._prefix(kind, request_hash)
        now = to_text(self._clock.now())
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT source_ref, ordinal, text, created_at, expires_at FROM retrieval_chunks "
                "WHERE owner_id=? AND corpus='observation' AND substr(source_ref, 1, ?)=? "
                "AND expires_at>? AND created_at<=? ORDER BY source_ref, ordinal",
                (ctx.owner_id, len(prefix), prefix, now, now),
            ).fetchall()
        if not rows:
            return None
        try:
            total = int(rows[0]["source_ref"].removeprefix(prefix).split(":")[0])
        except ValueError:
            return None
        whole = (
            len(rows) == total
            and len({(row["created_at"], row["expires_at"]) for row in rows}) == 1
            and all(
                row["ordinal"] == 0 and row["source_ref"] == f"{prefix}{total:03d}:{number:03d}"
                for number, row in enumerate(rows)
            )
        )
        if not whole:
            return None
        # The lifetime is also the current setting counted from when the row was seen, so that
        # shortening a setting takes effect for rows already stored. A longer setting cannot
        # revive a row: the stored expiry above still ends it.
        seen = from_text(rows[0]["created_at"])
        if seen + self._ttls.for_kind(kind) <= self._clock.now():
            return None
        records: list[R] = []
        for row in rows:
            try:
                record = record_type.model_validate_json(row["text"])
            except ValidationError:
                return None
            if record.model_dump_json() != row["text"]:
                return None
            records.append(record)
        return CachedObservation(
            tuple(records), from_text(rows[0]["created_at"]), from_text(rows[0]["expires_at"])
        )

    def purge(self, ctx: TrustedContext) -> int:
        """Delete this owner's expired observations with their vectors; returns how many."""
        return self._index.purge_expired(ctx, self._clock.now(), corpus=Corpus.OBSERVATION)

    def forget_all(self, ctx: TrustedContext) -> int:
        """Erase every observation of this owner, text and vectors (`pa forget`)."""
        erased = _erase(self._store, ctx, Corpus.OBSERVATION)
        _erase_snapshots(self._store, ctx)  # the page regions behind an observation go with it
        return erased
