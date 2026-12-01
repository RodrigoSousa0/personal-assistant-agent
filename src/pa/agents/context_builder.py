"""Select owned evidence under the experiment allowlist before complete prompt admission.

Selections carry a construction epoch. The later output gateway must still fence that pin
atomically before releasing any model output or derivative.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, EventId
from pa.core.models import (
    BuiltContext,
    ConnectionState,
    ContextRequest,
    ContextSelection,
    ContextTrace,
    EntityReference,
    EvidenceExcerpt,
    EvidenceSearchResult,
    FactAssertion,
    FactAuthority,
    FactContext,
    FactQuery,
    FactQueryStatus,
    FrozenProfile,
    IndexStatus,
    RetentionState,
    RetrievalQuery,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import entity_in, validate_evidence
from pa.memory.facts import FactService
from pa.memory.travel_preferences import PREFERENCE_PREDICATES
from pa.ops.config import RetrievalProfile

if TYPE_CHECKING:
    from pa.memory.chunk_index import ChunkIndex, HybridEvidenceRetriever
    from pa.memory.memory_index import MemoryIndex
    from pa.memory.retrieval import EvidenceRetriever

MAX_FACT_SLOTS = 8
# Slots that are also read from the owner's own control connection, owner authority only.
OWNER_SCOPE_PREDICATES = frozenset(PREFERENCE_PREDICATES)
MAX_ASSERTIONS = 4
MAX_RELATION_TARGETS = 4
MAX_TRIGGER_CHARS = 512
MAX_TRIGGER_BYTES = 4096


@dataclass(frozen=True, slots=True)
class RetrievalProvenance:
    """How a context's history evidence was selected: the retrieval profile that ran, and for
    `hybrid` whether the result was the full fusion. Content-free. The profile is also recorded on
    `ContextTrace.retrieval_profile`; the degraded reasons travel only here."""

    profile: RetrievalProfile
    degraded_reasons: tuple[str, ...] = ()
    generation_id: int | None = None
    pinned_chunks: int = 0

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons)


class ContextBuilder:
    """`retrieval_profile` picks how history evidence is selected. `lexical` (the default) is the
    whole-message projection and is unchanged. `hybrid` needs a `ChunkIndex` with a dense lane and
    selects through the fused chunk search; everything after selection (the owner-scope re-checks,
    the byte budget, the fit) is the same code for both.

    `memory` (D4.14b) lets the question add fact slots: the facts the memory index finds for
    `history_query` are read as extra slots after the request's own, through the same
    `FactService` query and the same support checks as every slot, so retrieval chooses which
    slots to read and decides nothing about what they say. Without it the slots are exactly the
    request's."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        retriever: EvidenceRetriever | None = None,
        *,
        retrieval_profile: RetrievalProfile = RetrievalProfile.LEXICAL,
        chunks: ChunkIndex | None = None,
        memory: MemoryIndex | None = None,
        owner_connections: Sequence[ConnectionId] = (),
    ) -> None:
        if retriever is None:
            from pa.memory.retrieval import EvidenceRetriever

            retriever = EvidenceRetriever(store)
        self._store = store
        self._clock = clock
        self._retriever: EvidenceRetriever = retriever
        self._retrieval_profile = retrieval_profile
        self._memory = memory
        # The owner's own control connection(s), trusted wiring. The owner's stated travel
        # preferences are typed in the control chat, while the trigger of a trip is some other
        # chat; a preference slot is therefore also read from these connections, and only the
        # owner-authority assertions count there (D6.8).
        self._owner_connections = tuple(owner_connections)
        self._hybrid: HybridEvidenceRetriever | None = None
        if retrieval_profile is RetrievalProfile.HYBRID:
            if chunks is None or chunks.dense is None:
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "the hybrid retrieval profile needs a chunk index with a dense lane",
                )
            from pa.memory.chunk_index import HybridEvidenceRetriever

            self._hybrid = HybridEvidenceRetriever(store, chunks, retriever)

    def build(
        self,
        ctx: TrustedContext,
        request: ContextRequest,
        profile: FrozenProfile | None = None,
    ) -> ContextSelection:
        return self.build_with_trace(ctx, request, profile).selection

    def build_with_trace(
        self,
        ctx: TrustedContext,
        request: ContextRequest,
        profile: FrozenProfile | None = None,
    ) -> BuiltContext:
        return self.build_with_provenance(ctx, request, profile)[0]

    def build_with_provenance(
        self,
        ctx: TrustedContext,
        request: ContextRequest,
        profile: FrozenProfile | None = None,
    ) -> tuple[BuiltContext, RetrievalProvenance]:
        provenance = RetrievalProvenance(profile=self._retrieval_profile)
        # Evidence the request named by ID (the specialist's own staged search and read) is cut
        # last: it is what the preparation is about, and the fit drops the newest first.
        pinned = frozenset(request.history_exact_ids)
        if request.cutoff > ensure_utc(self._clock.now()):
            raise PaError(ErrorCategory.INVALID_INPUT, "knowledge cutoff is in the future")
        admitted_profile = self._profile(ctx, request, profile)
        epoch = self._retriever.epoch(ctx)
        self._require_complete_trigger(ctx, request)
        trigger = self._retriever.read(
            ctx,
            request.trigger_event_ids,
            connection_ids=request.connection_ids,
            cutoff=request.cutoff,
            max_excerpt_bytes=MAX_TRIGGER_BYTES,
        )
        self._check_result(ctx, trigger, epoch)
        if trigger.truncated:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "trigger exceeds the evidence read budget"
            )
        if (
            tuple(e.evidence.source_event_id for e in trigger.excerpts) != request.trigger_event_ids
            or trigger.index_status is not IndexStatus.COMPLETE
        ):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "complete trigger is unavailable")
        self._check_excerpts(ctx, request, trigger.excerpts, complete=True)
        selection = ContextSelection(
            owner_id=ctx.owner_id,
            owner_epoch=epoch,
            condition=request.condition,
            connection_ids=request.connection_ids,
            cutoff=request.cutoff,
            valid_at=request.valid_at,
            question=request.question,
            trigger=trigger.excerpts,
            profile=admitted_profile,
            operational=request.operational,
        )
        # Mandatory content cannot disappear to make room for optional memory.
        self._fit(selection, keep=pinned)
        if request.condition.allows_history:
            if request.history_query.strip() or request.history_exact_ids:
                history_query = RetrievalQuery(
                    connection_ids=request.connection_ids,
                    cutoff=request.cutoff,
                    since=request.history_since,
                    query=request.history_query,
                    exact_event_ids=request.history_exact_ids,
                    limit=request.history_limit,
                )
                if self._hybrid is None:
                    history = self._retriever.search(
                        ctx, history_query, exclude_event_ids=request.trigger_event_ids
                    )
                else:
                    found = self._hybrid.search_with_provenance(
                        ctx, history_query, exclude=request.trigger_event_ids
                    )
                    history = found.result
                    if found.search is not None:
                        provenance = RetrievalProvenance(
                            profile=self._retrieval_profile,
                            degraded_reasons=tuple(r.value for r in found.search.degraded_reasons),
                            generation_id=found.search.generation_id,
                            pinned_chunks=len(found.search.pinned_chunk_ids),
                        )
                self._check_result(ctx, history, epoch)
                self._check_excerpts(ctx, request, history.excerpts)
                self._check_candidates(ctx, request, history.candidate_ids)
                trigger_ids = set(request.trigger_event_ids)
                selection = selection.model_copy(
                    update={
                        "history": tuple(
                            e
                            for e in history.excerpts
                            if e.evidence.source_event_id not in trigger_ids
                        ),
                        "candidate_ids": tuple(
                            e for e in history.candidate_ids if e not in trigger_ids
                        ),
                        "history_index_status": history.index_status,
                        "truncated": history.truncated or bool(history.unavailable_connection_ids),
                    }
                )
            else:
                selection = selection.model_copy(
                    update={"history_index_status": IndexStatus.COMPLETE}
                )
        if request.condition.allows_temporal:
            facts = self._facts(ctx, request)
            selection = selection.model_copy(
                update={
                    "facts": facts,
                    "truncated": selection.truncated or any(f.truncated for f in facts),
                }
            )
        origins = ContextTrace(
            candidate_event_ids=selection.candidate_ids,
            selected_event_ids=tuple(
                e.evidence.source_event_id for e in (*selection.trigger, *selection.history)
            ),
            selected_fact_ids=tuple(
                dict.fromkeys(a.fact_id for f in selection.facts for a in f.assertions)
            ),
            truncated=selection.truncated,
        )
        selection = self._fit(selection, keep=pinned)
        if self._retriever.epoch(ctx) != epoch:
            raise PaError(ErrorCategory.STALE_REVISION, "context changed during selection")
        built = BuiltContext(
            selection=ContextSelection.model_validate(selection.model_dump()),
            trace=origins.model_copy(
                update={
                    "truncated": selection.truncated,
                    "retrieval_profile": provenance.profile.value,
                }
            ),
        )
        return built, provenance

    @staticmethod
    def _profile(
        ctx: TrustedContext, request: ContextRequest, profile: FrozenProfile | None
    ) -> FrozenProfile | None:
        if not request.condition.allows_history:
            return None
        if profile is None:
            if request.expected_profile_hash is not None:
                raise PaError(ErrorCategory.INVALID_INPUT, "pinned profile is missing")
            return None
        if profile.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "profile belongs to another owner")
        if request.expected_profile_hash is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "profile requires an explicit content pin")
        if (
            profile.content_hash != request.expected_profile_hash
            or content_hash(profile.content) != request.expected_profile_hash
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "frozen profile pin does not match")
        return profile

    def _require_complete_trigger(self, ctx: TrustedContext, request: ContextRequest) -> None:
        total_bytes = 0
        with self._store.db.reader() as conn:
            for event_id in request.trigger_event_ids:
                event = self._eligible_source(conn, ctx, request, event_id, bounded=False)
                if event is None:
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "trigger source is unavailable")
                # Read lengths before hydration; exact reads cannot carry a clipped trigger.
                chars, byte_count, has_nul = event["chars"], event["bytes"], event["has_nul"]
                if chars > MAX_TRIGGER_CHARS or has_nul:
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED, "trigger exceeds the excerpt limit"
                    )
                total_bytes += byte_count
        if total_bytes > MAX_TRIGGER_BYTES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "trigger exceeds the evidence byte limit")

    @staticmethod
    def _check_result(ctx: TrustedContext, result: EvidenceSearchResult, epoch: int) -> None:
        if result.owner_id != ctx.owner_id:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "retrieval result belongs to another owner"
            )
        if result.owner_epoch != epoch:
            raise PaError(
                ErrorCategory.STALE_REVISION, "retrieval result has another context epoch"
            )

    def _check_excerpts(
        self,
        ctx: TrustedContext,
        request: ContextRequest,
        excerpts: tuple[EvidenceExcerpt, ...],
        *,
        complete: bool = False,
    ) -> None:
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            for excerpt in excerpts:
                row = self._eligible_source(conn, ctx, request, excerpt.evidence.source_event_id)
                if row is None:
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE, "selected evidence is unavailable"
                    )
                event, _ = validate_evidence(conn, ctx, excerpt.evidence, observed_ok=True)
                body = conn.execute(
                    "SELECT b.body FROM source_events e JOIN source_bodies b"
                    " ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
                    " WHERE e.owner_id=? AND e.event_id=? AND e.body_ref IS NOT 'dropped'",
                    (ctx.owner_id, event.event_id),
                ).fetchone()[0]
                if (
                    excerpt.connection_id != event.connection_id
                    or excerpt.connection_generation != event.connection_generation
                    or excerpt.content_hash != event.content_hash
                    or excerpt.anchor != event.anchor
                    or excerpt.event_kind is not event.event_kind
                    or excerpt.text != excerpt.evidence.quote(body)
                ):
                    raise PaError(
                        ErrorCategory.INVALID_INPUT, "excerpt does not match canonical evidence"
                    )
                if complete and (
                    excerpt.evidence.span_start != 0 or excerpt.evidence.span_end != len(body)
                ):
                    raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "trigger excerpt is incomplete")

    def _check_candidates(
        self, ctx: TrustedContext, request: ContextRequest, event_ids: tuple[EventId, ...]
    ) -> None:
        with self._store.db.reader() as conn:
            for event_id in event_ids:
                if self._eligible_source(conn, ctx, request, event_id) is None:
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE, "retrieval candidate is unavailable"
                    )

    @staticmethod
    def _eligible_source(
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        request: ContextRequest,
        event_id: EventId,
        *,
        bounded: bool = True,
        text_dropped_ok: bool = False,
    ) -> sqlite3.Row | None:
        """The source row when the source is in scope. A message whose text retention dropped
        (D3.21) is in scope as support for a fact (`text_dropped_ok`), never as text to quote."""
        row = conn.execute(
            "SELECT e.connection_id, e.observed_at, e.retention, e.connection_generation,"
            " e.provider_principal, c.state, c.generation, c.provider_principal AS principal,"
            " length(b.body) AS chars, length(CAST(b.body AS BLOB)) AS bytes,"
            " instr(b.body, char(0)) AS has_nul"
            " FROM source_events e"
            " JOIN connections c ON c.owner_id=e.owner_id AND c.connection_id=e.connection_id"
            " LEFT JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash"
            " AND e.body_ref IS NOT 'dropped'"
            " WHERE e.owner_id=? AND e.event_id=?"
            # A revision of a deleted provider object is never context (AD-27 owner decision 2).
            " AND NOT EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id=e.owner_id AND r.event_id=e.event_id)",
            (ctx.owner_id, event_id),
        ).fetchone()
        if (
            row is None
            or row["connection_id"] not in request.connection_ids
            or row["retention"] != RetentionState.RETAINED.value
            or row["state"] != ConnectionState.ACTIVE.value
            or row["connection_generation"] != row["generation"]
            or row["provider_principal"] != row["principal"]
            or row["observed_at"] > to_text(request.cutoff)
            or (row["chars"] is None and not text_dropped_ok)
            or row["chars"] == 0
            or (
                bounded
                and row["chars"] is not None
                and (row["chars"] > 16384 or row["bytes"] > 65536 or row["has_nul"])
            )
        ):
            return None
        return row

    def _facts(self, ctx: TrustedContext, request: ContextRequest) -> tuple[FactContext, ...]:
        service = FactService(self._store, self._clock)
        slots = [
            self._fact_slot(service, ctx, request, query, degrade=True)
            for query in request.fact_queries
        ]
        slots.extend(self._memory_slots(service, ctx, request, slots))
        # Initial slots do not exhaust an entity's other requested predicates. Only
        # deduplicate targets here; the slot set below handles subject/predicate repeats.
        visited: set[EntityId] = set()
        targets: list[EntityId] = []
        capped = False
        for slot in slots:
            if slot.status is not FactQueryStatus.SUPPORTED or slot.truncated:
                continue
            for assertion in slot.assertions:
                if not isinstance(assertion.value, EntityReference):
                    continue
                if not service.can_traverse(ctx, assertion):
                    continue
                target = assertion.value.entity_id
                if target in visited:
                    continue
                visited.add(target)
                if len(targets) == MAX_RELATION_TARGETS:
                    capped = bool(request.related_predicates)
                    continue
                with self._store.db.reader() as conn:
                    if entity_in(conn, ctx, target) is not None:
                        targets.append(target)
        selected = {(slot.subject_id, slot.predicate) for slot in slots}
        for target in targets:
            for predicate in request.related_predicates:
                if len(predicate) > 100:
                    raise PaError(
                        ErrorCategory.INVALID_INPUT, "related predicate exceeds the slot limit"
                    )
                key = (target, predicate)
                if key in selected:
                    continue
                if len(slots) == MAX_FACT_SLOTS:
                    capped = True
                    continue
                selected.add(key)
                slots.append(
                    self._fact_slot(
                        service,
                        ctx,
                        request,
                        FactQuery(subject_id=target, predicate=predicate),
                        from_relation=True,
                    )
                )
        if capped and slots:
            # The last retained slot carries the visible expansion cap without adding a
            # private control record to the frozen intermediate contract.
            slots[-1] = slots[-1].model_copy(update={"truncated": True})
        return tuple(slots)

    def _memory_slots(
        self,
        service: FactService,
        ctx: TrustedContext,
        request: ContextRequest,
        slots: list[FactContext],
    ) -> list[FactContext]:
        """Slots the question points at that the request did not name, read like any other slot.
        An unavailable memory index, or a slot that cannot be read, adds nothing."""
        if self._memory is None or not request.history_query.strip():
            return []
        room = MAX_FACT_SLOTS - len(slots)
        if room <= 0:
            return []
        try:
            found = self._memory.fact_slots(
                ctx,
                request.history_query,
                valid_at=request.valid_at,
                connection_ids=request.connection_ids,
                known_at=request.cutoff,
                limit=room,
            )
        except PaError:
            return []
        taken = {(slot.subject_id, slot.predicate) for slot in slots}
        extra: list[FactContext] = []
        for query in found:
            if (query.subject_id, query.predicate) in taken:
                continue
            try:
                extra.append(self._fact_slot(service, ctx, request, query))
            except PaError:
                continue
        return extra

    def _fact_slot(
        self,
        service: FactService,
        ctx: TrustedContext,
        request: ContextRequest,
        query: FactQuery,
        *,
        from_relation: bool = False,
        degrade: bool = False,
    ) -> FactContext:
        """One slot's context. With `degrade`, a slot the fact service refuses as over its
        mutation or byte limit becomes an empty, truncated, uncertain slot ("may exist") instead
        of failing the whole build: a shared slot (the owner's candidate dates) grows with every
        dated mail and must not take every preparation down. The other paths keep raising."""
        owner_scope = query.predicate in OWNER_SCOPE_PREDICATES and bool(self._owner_connections)
        if owner_scope:
            extra = tuple(c for c in self._owner_connections if c not in request.connection_ids)
            request = request.model_copy(
                update={"connection_ids": (*request.connection_ids, *extra)[:8]}
            )
        try:
            result = service.query(
                ctx,
                query.subject_id,
                query.predicate,
                valid_at=request.valid_at,
                known_at=request.cutoff,
                connection_ids=request.connection_ids,
            )
        except PaError as exc:
            if not degrade or exc.category is not ErrorCategory.BUDGET_EXHAUSTED:
                raise
            return FactContext(
                subject_id=query.subject_id,
                predicate=query.predicate,
                status=FactQueryStatus.UNCERTAIN,
                from_relation=from_relation,
                truncated=True,
            )
        if owner_scope:
            # Beyond the trigger's own connection only the owner's word counts.
            result = result.model_copy(
                update={
                    "assertions": tuple(
                        a for a in result.assertions if a.authority is FactAuthority.OWNER
                    )
                }
            )
        allowed: list[FactAssertion] = []
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            for assertion in result.assertions:
                if (
                    assertion.owner_id != ctx.owner_id
                    or assertion.subject_id != query.subject_id
                    or assertion.predicate != query.predicate
                    or assertion.observed_at > request.cutoff
                    or assertion.recorded_at > request.cutoff
                    or not assertion.evidence
                ):
                    continue
                try:
                    for ref in assertion.evidence:
                        if (
                            self._eligible_source(
                                conn, ctx, request, ref.source_event_id, text_dropped_ok=True
                            )
                            is None
                        ):
                            raise PaError(
                                ErrorCategory.SOURCE_UNAVAILABLE, "fact support is outside scope"
                            )
                        # A fact outlives the text it was read from (retention, AD-31).
                        validate_evidence(conn, ctx, ref, text_dropped_ok=True)
                except PaError:
                    continue
                allowed.append(assertion)
        truncated = (
            result.truncated
            or len(allowed) != len(result.assertions)
            or len(allowed) > MAX_ASSERTIONS
        )
        status = result.status
        if truncated and status is FactQueryStatus.SUPPORTED:
            status = FactQueryStatus.UNCERTAIN
        return FactContext(
            subject_id=query.subject_id,
            predicate=query.predicate,
            status=status,
            assertions=tuple(allowed[:MAX_ASSERTIONS]),
            from_relation=from_relation,
            truncated=truncated,
        )

    @staticmethod
    def _fit(
        selection: ContextSelection, keep: frozenset[EventId] = frozenset()
    ) -> ContextSelection:
        while len(canonical_json(selection)) > TRIAGE_BUDGET.input_limit:
            history_ids = {e.evidence.source_event_id for e in selection.history}
            unused = tuple(e for e in selection.candidate_ids if e not in history_ids)
            if unused:
                selection = selection.model_copy(
                    update={
                        "candidate_ids": tuple(
                            e for e in selection.candidate_ids if e != unused[-1]
                        ),
                        "truncated": True,
                    }
                )
            elif any(e.evidence.source_event_id not in keep for e in selection.history):
                index = max(
                    i
                    for i, e in enumerate(selection.history)
                    if e.evidence.source_event_id not in keep
                )
                removed = selection.history[index].evidence.source_event_id
                selection = selection.model_copy(
                    update={
                        "history": (*selection.history[:index], *selection.history[index + 1 :]),
                        "candidate_ids": tuple(e for e in selection.candidate_ids if e != removed),
                        "truncated": True,
                    }
                )
            elif selection.facts:
                selection = selection.model_copy(
                    update={"facts": selection.facts[:-1], "truncated": True}
                )
            elif selection.history:
                removed = selection.history[-1].evidence.source_event_id
                selection = selection.model_copy(
                    update={
                        "history": selection.history[:-1],
                        "candidate_ids": tuple(e for e in selection.candidate_ids if e != removed),
                        "truncated": True,
                    }
                )
            else:
                raise PaError(
                    ErrorCategory.BUDGET_EXHAUSTED, "mandatory context exceeds the byte budget"
                )
        return selection
