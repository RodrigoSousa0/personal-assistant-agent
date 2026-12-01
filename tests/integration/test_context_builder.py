"""Condition-aware context selection against synthetic canonical sources and temporal facts."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    ContextSelection,
    EntityReference,
    EventKind,
    EvidenceExcerpt,
    EvidenceRef,
    EvidenceSearchResult,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQuery,
    FactQueryStatus,
    FrozenProfile,
    IndexStatus,
    RetrievalQuery,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService

if TYPE_CHECKING:
    from pa.memory.retrieval import EvidenceRetriever

pytestmark = pytest.mark.usefixtures("fixture_relation_predicates")

T0 = datetime(2026, 10, 23, 10, tzinfo=UTC)
HOUR = timedelta(hours=1)
OWNER = OwnerId("owner_context_a")
OTHER = OwnerId("owner_context_b")
CID = ConnectionId("conn_context_a")
DENIED = ConnectionId("conn_context_denied")


def context(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


class ExactEvidence:
    """Exact-ID test seam only; hydration and epochs come from the real migrated store.

    Lexical ranking belongs to the retrieval slice. This seam deliberately has no lexical
    implementation, so selection tests cannot accidentally rely on a second search engine.
    """

    def __init__(self, store: Store) -> None:
        self.store = store
        self.search_count = 0
        self.read_count = 0
        self.after_read: Any = None
        self.after_search: Any = None
        self.result_owner = OWNER
        self.epoch_offset = 0
        self.force_truncated = False

    def epoch(self, ctx: TrustedContext) -> int:
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
            ).fetchone()
        return 0 if row is None else row[0]

    def read(
        self,
        ctx: TrustedContext,
        event_ids: Sequence[EventId],
        *,
        connection_ids: Sequence[ConnectionId],
        cutoff: datetime,
        max_excerpt_bytes: int = 4096,
    ) -> EvidenceSearchResult:
        self.read_count += 1
        excerpts: list[EvidenceExcerpt] = []
        for event_id in event_ids:
            event = self.store.events.get_event(ctx, event_id)
            body = self.store.events.get_body(ctx, event_id)
            if event is None or not body or event.connection_id not in connection_ids:
                continue
            if event.observed_at > cutoff or len(body) > 16384:
                continue
            connection = self.store.connections.get_connection(ctx, event.connection_id)
            if (
                connection is None
                or connection.state is not ConnectionState.ACTIVE
                or connection.generation != event.connection_generation
                or connection.provider_principal != event.provider_principal
            ):
                continue
            text = body[:512]
            if (
                sum(len(e.text.encode("utf-8")) for e in excerpts) + len(text.encode("utf-8"))
                > max_excerpt_bytes
            ):
                break
            excerpts.append(
                EvidenceExcerpt(
                    evidence=EvidenceRef(
                        source_event_id=event_id,
                        provider_id=event.provider_id,
                        revision=event.revision,
                        observed_at=event.observed_at,
                        span_start=0,
                        span_end=len(text),
                    ),
                    text=text,
                    connection_id=event.connection_id,
                    connection_generation=event.connection_generation,
                    content_hash=event.content_hash,
                    anchor=event.anchor,
                    event_kind=event.event_kind,
                )
            )
        result = EvidenceSearchResult(
            owner_id=self.result_owner,
            owner_epoch=self.epoch(ctx) + self.epoch_offset,
            excerpts=tuple(excerpts),
            candidate_ids=tuple(e.evidence.source_event_id for e in excerpts),
            truncated=self.force_truncated,
        )
        if self.after_read is not None:
            self.after_read()
        return result

    def search(
        self,
        ctx: TrustedContext,
        query: RetrievalQuery,
        *,
        exclude_event_ids: Sequence[EventId] = (),
    ) -> EvidenceSearchResult:
        self.search_count += 1
        result = self.read(
            ctx,
            query.exact_event_ids,
            connection_ids=query.connection_ids,
            cutoff=query.cutoff,
        )
        if self.after_search is not None:
            self.after_search()
        return result


@dataclass
class World:
    store: Store
    clock: VirtualClock
    retriever: ExactEvidence
    subject: EntityId
    facts: FactService

    def source(
        self,
        key: str,
        body: str = "Synthetic source evidence",
        *,
        connection_id: ConnectionId = CID,
        owner: OwnerId = OWNER,
        observed_at: datetime = T0,
    ) -> EvidenceRef:
        event = SourceEvent(
            event_id=EventId(f"evt_context_{key}"),
            owner_id=owner,
            connection_id=connection_id,
            connection_generation=1,
            provider_id=f"message_context_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="synthetic_principal",
            resource_id="synthetic_resource",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=observed_at,
                zone="Europe/Brussels",
            ),
            observed_at=observed_at,
            content_hash=content_hash(body),
        )
        self.store.events.record_source_event(context(owner), event, body)
        return EvidenceRef(
            source_event_id=event.event_id,
            provider_id=event.provider_id,
            revision="1",
            observed_at=observed_at,
            span_start=0,
            span_end=min(len(body), 9),
        )

    def request(
        self, condition: ContextCondition = ContextCondition.C0, **changes: Any
    ) -> ContextRequest:
        fields: dict[str, Any] = {
            "condition": condition,
            "connection_ids": (CID,),
            "trigger_event_ids": (EventId("evt_context_trigger"),),
            "cutoff": self.clock.now(),
            "valid_at": T0,
        }
        fields.update(changes)
        return ContextRequest(**fields)

    def profile(self, content: str = "A frozen synthetic preference") -> FrozenProfile:
        return FrozenProfile(
            owner_id=OWNER, revision="frozen_1", content=content, content_hash=content_hash(content)
        )

    def assert_fact(self, key: str, **changes: Any) -> None:
        ref = self.source(key)
        fields: dict[str, Any] = {
            "mutation_key": key,
            "subject_id": self.subject,
            "predicate": "destination",
            "operation": FactOperation.ASSERT,
            "value": "north",
            "effective": TimeWindow(start=T0, uncertain=False),
            "observed_at": T0,
            "evidence": (ref,),
            "authority": FactAuthority.SOURCE,
            "expected_revision": 0,
        }
        fields.update(changes)
        self.facts.apply(context(), FactDelta(**fields))

    def build(
        self, request: ContextRequest, profile: FrozenProfile | None = None
    ) -> ContextSelection:
        from pa.agents.context_builder import ContextBuilder

        return ContextBuilder(
            self.store, self.clock, cast("EvidenceRetriever", self.retriever)
        ).build(context(), request, profile)


@contextmanager
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "context.db") as store:
        clock = VirtualClock(T0 + HOUR)
        for owner, cid in ((OWNER, CID), (OWNER, DENIED), (OTHER, ConnectionId("conn_context_b"))):
            store.connections.register_connection(
                context(owner),
                Connection(
                    connection_id=cid,
                    owner_id=owner,
                    provider="synthetic",
                    provider_principal="synthetic_principal",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                T0,
            )
        subject = (
            IdentityService(store, clock).create_entity(context(), "Synthetic Subject").entity_id
        )
        w = World(store, clock, ExactEvidence(store), subject, FactService(store, clock))
        w.source("trigger", "Current synthetic trigger")
        yield w


@pytest.mark.parametrize("condition", tuple(ContextCondition))
def test_condition_matrix_preserves_only_permitted_context(
    tmp_path: Path, condition: ContextCondition
) -> None:
    with world(tmp_path) as w:
        history = w.source("history", "Earlier synthetic evidence")
        w.assert_fact("fact")
        profile = w.profile()
        request = w.request(
            condition,
            history_exact_ids=(history.source_event_id, EventId("evt_context_trigger")),
            fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            expected_profile_hash=profile.content_hash,
        )
        result = w.build(request, profile)
        assert [e.text for e in result.trigger] == ["Current synthetic trigger"]
        assert [e.text for e in result.history] == (
            ["Earlier synthetic evidence"] if condition.allows_history else []
        )
        assert result.profile == (profile if condition.allows_history else None)
        assert bool(result.facts) is condition.allows_temporal
        assert w.retriever.search_count == int(condition.allows_history)
        assert (
            not result.candidate_ids if condition is ContextCondition.C0 else result.candidate_ids
        )
        assert result.history_index_status is (
            None if condition is ContextCondition.C0 else IndexStatus.COMPLETE
        )


def test_baselines_do_not_call_temporal_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("temporal service is forbidden in this condition")

    monkeypatch.setattr(FactService, "query", forbidden)
    with world(tmp_path) as w:
        for condition in (ContextCondition.C0, ContextCondition.B0, ContextCondition.B2):
            result = w.build(
                w.request(
                    condition,
                    fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
                )
            )
            assert result.facts == ()


@pytest.mark.parametrize("mode", ("missing", "unrequested", "mismatch", "foreign"))
def test_profiles_require_exact_owner_bound_caller_pin(tmp_path: Path, mode: str) -> None:
    with world(tmp_path) as w:
        profile = w.profile()
        pin = profile.content_hash
        if mode == "missing":
            profile = None
        elif mode == "unrequested":
            pin = None
        elif mode == "mismatch":
            pin = content_hash("different")
        else:
            profile = profile.model_copy(update={"owner_id": OTHER})
        with pytest.raises(PaError) as caught:
            w.build(w.request(ContextCondition.B0, expected_profile_hash=pin), profile)
        assert caught.value.category in (
            ErrorCategory.INVALID_INPUT,
            ErrorCategory.PERMISSION_DENIED,
            ErrorCategory.STALE_REVISION,
        )


def test_future_knowledge_cutoff_rejected_but_future_valid_time_allowed(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        with pytest.raises(PaError) as caught:
            w.build(w.request(cutoff=w.clock.now() + HOUR))
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert w.build(w.request(valid_at=T0 + 100 * HOUR)).valid_at == T0 + 100 * HOUR


@pytest.mark.parametrize("body", ("x" * 513, "x" * 16385))
def test_mandatory_trigger_never_silently_clips(tmp_path: Path, body: str) -> None:
    with world(tmp_path) as w:
        ref = w.source("large_trigger", body)
        with pytest.raises(PaError) as caught:
            w.build(w.request(trigger_event_ids=(ref.source_event_id,)))
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_missing_trigger_fails_without_partial_selection(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        with pytest.raises(PaError) as caught:
            w.build(
                w.request(trigger_event_ids=(EventId("evt_context_trigger"), EventId("evt_absent")))
            )
        assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


@pytest.mark.parametrize("mutation", ("source", "fact"))
def test_selection_fences_mutations_during_construction(tmp_path: Path, mutation: str) -> None:
    with world(tmp_path) as w:
        if mutation == "source":
            w.retriever.after_read = lambda: w.source("racing_source")
        else:
            w.retriever.after_read = lambda: w.assert_fact("racing_fact")
        with pytest.raises(PaError) as caught:
            w.build(w.request())
        assert caught.value.category is ErrorCategory.STALE_REVISION


@pytest.mark.parametrize("mismatch", ("owner", "epoch"))
def test_retrieval_result_must_match_owner_and_pinned_epoch(tmp_path: Path, mismatch: str) -> None:
    with world(tmp_path) as w:
        if mismatch == "owner":
            w.retriever.result_owner = OTHER
        else:
            w.retriever.epoch_offset = 1
        with pytest.raises(PaError) as caught:
            w.build(w.request())
        assert caught.value.category in (
            ErrorCategory.PERMISSION_DENIED,
            ErrorCategory.STALE_REVISION,
        )


def test_temporal_selection_uses_valid_and_known_cutoffs(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.assert_fact("old")
        w.clock.advance(HOUR)
        w.assert_fact("new", value="south", expected_revision=1)
        request = w.request(
            ContextCondition.B1,
            cutoff=T0 + HOUR,
            fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
        )
        result = w.build(request)
        assert result.facts[0].status is FactQueryStatus.SUPPORTED
        assert [a.value for a in result.facts[0].assertions] == ["north"]
        assert (
            w.build(request.model_copy(update={"valid_at": T0 - HOUR})).facts[0].status
            is FactQueryStatus.MISSING
        )


def test_all_assertion_support_must_be_selected_and_partial_conflict_stays_uncertain(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        w.assert_fact("visible")
        denied = w.source("denied", "Denied synthetic support", connection_id=DENIED)
        w.assert_fact("hidden", value="south", evidence=(denied,), expected_revision=1)
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        slot = result.facts[0]
        assert slot.status in (FactQueryStatus.CONFLICT, FactQueryStatus.UNCERTAIN)
        assert [a.value for a in slot.assertions] == ["north"]
        assert slot.truncated and result.truncated
        assert denied.source_event_id not in canonical_json(result).decode("utf-8")


def test_fact_with_even_one_denied_support_is_not_exposed(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        visible = w.source("visible_support")
        denied = w.source("other_support", connection_id=DENIED)
        w.assert_fact("mixed_support", value="private_value", evidence=(visible, denied))
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        assert result.facts[0].assertions == ()
        assert "private_value" not in canonical_json(result).decode("utf-8")


def test_relation_expansion_is_one_hop_and_cycle_safe(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        identities = IdentityService(w.store, w.clock)
        target = identities.create_entity(context(), "Synthetic Target").entity_id
        farther = identities.create_entity(context(), "Synthetic Farther").entity_id
        w.assert_fact("relation", predicate="related", value=EntityReference(entity_id=target))
        w.assert_fact(
            "target_relation",
            subject_id=target,
            predicate="related",
            value=EntityReference(entity_id=farther),
        )
        w.assert_fact("target_value", subject_id=target, value="target_answer")
        w.assert_fact("far_value", subject_id=farther, value="must_not_expand")
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="related"),),
                related_predicates=("destination", "related"),
            )
        )
        assert {(f.subject_id, f.predicate) for f in result.facts} == {
            (w.subject, "related"),
            (target, "destination"),
            (target, "related"),
        }
        assert all(f.from_relation for f in result.facts[1:])
        assert "must_not_expand" not in canonical_json(result).decode("utf-8")
        w.assert_fact("self_relation", predicate="self", value=EntityReference(entity_id=w.subject))
        cycle = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="self"),),
                related_predicates=("self",),
            )
        )
        assert len(cycle.facts) == 1


def test_optional_context_is_pruned_to_canonical_byte_cap(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        refs = tuple(w.source(f"history_{i}", "é" * 250) for i in range(8))
        result = w.build(
            w.request(ContextCondition.B0, history_exact_ids=tuple(r.source_event_id for r in refs))
        )
        assert len(canonical_json(result)) <= 6144
        assert result.truncated
        assert result.trigger[0].text == "Current synthetic trigger"
        assert 0 < len(result.history) < 8


def test_over_budget_mandatory_profile_and_question_fail(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        profile = w.profile("😀" * 1024)
        with pytest.raises(PaError) as caught:
            w.build(
                w.request(
                    ContextCondition.B0,
                    question="😀" * 512,
                    expected_profile_hash=profile.content_hash,
                ),
                profile,
            )
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_oversized_fact_support_is_not_hydrated_into_context(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        ref = w.source("oversized_fact", "x" * 16385)
        w.assert_fact("oversized_assertion", value="oversized_private_value", evidence=(ref,))
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        assert result.facts[0].assertions == ()
        assert result.facts[0].truncated


@pytest.mark.parametrize("defect", ("oversized", "unselected"))
def test_fact_support_is_filtered_before_python_body_hydration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    defect: str,
) -> None:
    import pa.memory.evidence as validation

    with world(tmp_path) as w:
        body = "unique guarded support " + ("x" * 16385 if defect == "oversized" else "bounded")
        ref = w.source("guarded", body, connection_id=DENIED if defect == "unselected" else CID)
        w.assert_fact("guard_assertion", evidence=(ref,))
        original = validation.content_hash
        seen: list[str] = []

        def record(text: str) -> str:
            seen.append(text)
            return original(text)

        monkeypatch.setattr(validation, "content_hash", record)
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        assert body not in seen
        assert result.facts[0].assertions == ()
        assert result.facts[0].status is FactQueryStatus.UNCERTAIN
        assert result.truncated


@pytest.mark.parametrize("change", ("paused", "generation", "principal", "revision", "provider"))
def test_fact_support_requires_current_exact_source_metadata(tmp_path: Path, change: str) -> None:
    with world(tmp_path) as w:
        ref = w.source("scope_fact", connection_id=DENIED)
        w.assert_fact("scope_assertion", value="must_not_surface", evidence=(ref,))
        with w.store.writer.transaction() as conn:
            if change == "paused":
                conn.execute(
                    "UPDATE connections SET state='paused' WHERE connection_id=?", (DENIED,)
                )
            elif change == "generation":
                conn.execute("UPDATE connections SET generation=2 WHERE connection_id=?", (DENIED,))
            elif change == "principal":
                conn.execute(
                    "UPDATE connections SET provider_principal='changed_principal'"
                    " WHERE connection_id=?",
                    (DENIED,),
                )
            elif change == "revision":
                conn.execute(
                    "UPDATE source_events SET revision='changed_revision' WHERE event_id=?",
                    (ref.source_event_id,),
                )
            else:
                conn.execute(
                    "UPDATE source_events SET provider_id='changed_provider' WHERE event_id=?",
                    (ref.source_event_id,),
                )
        result = w.build(
            w.request(
                ContextCondition.B1,
                connection_ids=(CID, DENIED),
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        assert result.facts[0].status is not FactQueryStatus.SUPPORTED
        assert result.facts[0].assertions == ()
        assert "must_not_surface" not in canonical_json(result).decode("utf-8")


def test_c0_excludes_even_foreign_unpinned_profile_without_access(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        profile = w.profile().model_copy(update={"owner_id": OTHER})
        result = w.build(
            w.request(
                history_query='" OR NEAR(raw syntax)',
                expected_profile_hash=content_hash("different"),
            ),
            profile,
        )
        assert result.profile is None
        assert result.history == result.facts == result.candidate_ids == ()
        assert result.history_index_status is None
        assert w.retriever.read_count == 1 and w.retriever.search_count == 0


def test_trigger_order_and_full_text_are_mandatory(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        second = w.source("second_trigger", "Second complete synthetic trigger")
        ids = (second.source_event_id, EventId("evt_context_trigger"))
        result = w.build(w.request(trigger_event_ids=ids))
        assert tuple(e.evidence.source_event_id for e in result.trigger) == ids
        assert tuple(e.text for e in result.trigger) == (
            "Second complete synthetic trigger",
            "Current synthetic trigger",
        )
        w.retriever.force_truncated = True
        with pytest.raises(PaError) as caught:
            w.build(w.request(trigger_event_ids=ids))
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_trigger_total_bytes_fail_before_optional_context(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        refs = tuple(w.source(f"large_{i}", "😀" * 512) for i in range(3))
        with pytest.raises(PaError) as caught:
            w.build(
                w.request(
                    ContextCondition.B0,
                    trigger_event_ids=tuple(ref.source_event_id for ref in refs),
                    history_query="synthetic",
                )
            )
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert w.retriever.search_count == 0


@pytest.mark.parametrize("authority", (FactAuthority.CANDIDATE, FactAuthority.SOURCE))
def test_uncertain_or_conflicting_relations_do_not_expand(
    tmp_path: Path, authority: FactAuthority
) -> None:
    with world(tmp_path) as w:
        identities = IdentityService(w.store, w.clock)
        target = identities.create_entity(context(), "Synthetic Relation Target").entity_id
        w.assert_fact(
            "untrusted_relation",
            predicate="related",
            value=EntityReference(entity_id=target),
            authority=authority,
        )
        w.assert_fact("untrusted_target", subject_id=target, value="must_not_expand")
        if authority is FactAuthority.SOURCE:
            different = identities.create_entity(
                context(), "Synthetic Conflicting Target"
            ).entity_id
            w.assert_fact(
                "conflicting_relation",
                predicate="related",
                value=EntityReference(entity_id=different),
                expected_revision=1,
            )
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="related"),),
                related_predicates=("destination",),
            )
        )
        assert result.facts[0].status in (FactQueryStatus.UNCERTAIN, FactQueryStatus.CONFLICT)
        assert len(result.facts) == 1
        assert "must_not_expand" not in canonical_json(result).decode("utf-8")


def test_fact_assertion_cap_retains_uncertainty(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for i in range(5):
            w.assert_fact(f"repeated_{i}", expected_revision=i)
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
            )
        )
        assert result.truncated
        assert len(result.facts) == 1
        assert len(result.facts[0].assertions) == 4
        assert result.facts[0].truncated
        assert result.facts[0].status is FactQueryStatus.UNCERTAIN


def test_relation_fanout_and_total_slot_caps_are_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = FactService.query
    queried: list[tuple[EntityId, str]] = []

    def capture(
        self: FactService, ctx: TrustedContext, subject_id: EntityId, predicate: str, **kwargs: Any
    ) -> Any:
        queried.append((subject_id, predicate))
        return original(self, ctx, subject_id, predicate, **kwargs)

    monkeypatch.setattr(FactService, "query", capture)
    with world(tmp_path) as w:
        identities = IdentityService(w.store, w.clock)
        queries: list[FactQuery] = []
        for i in range(5):
            target = identities.create_entity(context(), f"Synthetic Target {i}").entity_id
            predicate = f"relation_{i}"
            w.assert_fact(
                f"fanout_{i}", predicate=predicate, value=EntityReference(entity_id=target)
            )
            queries.append(FactQuery(subject_id=w.subject, predicate=predicate))
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=tuple(queries),
                related_predicates=("destination", "location", "deadline", "related"),
            )
        )
        assert len(queried) == 8
        assert len({subject for subject, _ in queried if subject != w.subject}) <= 4
        assert len(result.facts) <= 8
        assert result.truncated


def test_initial_target_query_does_not_hide_a_different_related_predicate(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        company = (
            IdentityService(w.store, w.clock)
            .create_entity(context(), "Synthetic Company")
            .entity_id
        )
        w.assert_fact("employment", predicate="employer", value=EntityReference(entity_id=company))
        w.assert_fact("company_city", subject_id=company, predicate="city", value="north")
        w.assert_fact("company_deadline", subject_id=company, predicate="deadline", value="Friday")
        root_query = FactQuery(subject_id=w.subject, predicate="employer")
        root_only = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(root_query,),
                related_predicates=("deadline",),
            )
        )
        with_city = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(root_query, FactQuery(subject_id=company, predicate="city")),
                related_predicates=("deadline",),
            )
        )
        for result in (root_only, with_city):
            deadlines = [
                f for f in result.facts if f.subject_id == company and f.predicate == "deadline"
            ]
            assert len(deadlines) == 1
            assert deadlines[0].assertions[0].value == "Friday"
            assert not result.truncated


def test_fact_mutation_after_fact_read_invalidates_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = FactService.query
    with world(tmp_path) as w:
        w.assert_fact("before_fact_query")

        def racing(self: FactService, *args: Any, **kwargs: Any) -> Any:
            result = original(self, *args, **kwargs)
            w.assert_fact("during_fact_query", expected_revision=1)
            return result

        monkeypatch.setattr(FactService, "query", racing)
        with pytest.raises(PaError) as caught:
            w.build(
                w.request(
                    ContextCondition.B1,
                    fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
                )
            )
        assert caught.value.category is ErrorCategory.STALE_REVISION


def test_build_trace_retains_origins_when_selection_is_pruned(tmp_path: Path) -> None:
    from pa.agents.context_builder import ContextBuilder

    with world(tmp_path) as w:
        refs = [w.source(f"trace_{n}", "bounded history " + "x" * 430) for n in range(8)]
        result = ContextBuilder(
            w.store, w.clock, cast("EvidenceRetriever", w.retriever)
        ).build_with_trace(
            context(),
            w.request(
                ContextCondition.B0, history_exact_ids=tuple(r.source_event_id for r in refs)
            ),
        )
        assert result.trace.candidate_event_ids == tuple(r.source_event_id for r in refs)
        assert set(r.source_event_id for r in refs) <= set(result.trace.selected_event_ids)
        assert len(result.selection.history) < len(refs)
        assert result.trace.admitted_event_ids == ()


def test_budget_pruning_keeps_candidate_provenance_for_retained_history(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        refs = tuple(w.source(f"provenance_{i}", "é" * 250) for i in range(8))
        result = w.build(
            w.request(
                ContextCondition.B0, history_exact_ids=tuple(ref.source_event_id for ref in refs)
            )
        )
        retained = {excerpt.evidence.source_event_id for excerpt in result.history}
        assert retained
        assert retained <= set(result.candidate_ids)


def test_history_body_limit_is_checked_before_hydration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.agents.context_builder as module

    original = module.validate_evidence
    with world(tmp_path) as w:
        ref = w.source("unbounded_history", "x" * 16385)
        event = w.store.events.get_event(context(), ref.source_event_id)
        assert event is not None
        excerpt = EvidenceExcerpt(
            evidence=ref.model_copy(update={"span_end": 512}),
            text="x" * 512,
            connection_id=event.connection_id,
            connection_generation=event.connection_generation,
            content_hash=event.content_hash,
            anchor=event.anchor,
            event_kind=event.event_kind,
        )
        response = EvidenceSearchResult(
            owner_id=OWNER,
            owner_epoch=w.retriever.epoch(context()),
            excerpts=(excerpt,),
            candidate_ids=(ref.source_event_id,),
        )
        monkeypatch.setattr(w.retriever, "search", lambda *args, **kwargs: response)

        def bounded(conn: Any, ctx: TrustedContext, evidence: EvidenceRef, **kwargs: Any) -> Any:
            if evidence.source_event_id == ref.source_event_id:
                raise AssertionError("out-of-bounds history must be rejected before hydration")
            return original(conn, ctx, evidence, **kwargs)

        monkeypatch.setattr(module, "validate_evidence", bounded)
        with pytest.raises(PaError) as caught:
            w.build(w.request(ContextCondition.B0, history_exact_ids=(ref.source_event_id,)))
        assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_unavailable_unused_connection_does_not_discard_current_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with world(tmp_path) as w:
        w.store.connections.set_connection_state(
            context(), DENIED, ConnectionState.PAUSED, w.clock.now()
        )
        original = w.retriever.read

        def read_with_diagnostic(*args: Any, **kwargs: Any) -> EvidenceSearchResult:
            return original(*args, **kwargs).model_copy(
                update={"unavailable_connection_ids": (DENIED,)}
            )

        monkeypatch.setattr(w.retriever, "read", read_with_diagnostic)
        result = w.build(w.request(connection_ids=(CID, DENIED)))
        assert result.trigger[0].text == "Current synthetic trigger"
        assert result.history == ()


def test_a_fact_stays_in_context_after_retention_dropped_the_text_it_rests_on(
    tmp_path: Path,
) -> None:
    """D3.21 (AD-31): a retained message with no body row is a message whose text was dropped
    after processing. Facts derived from it stay usable, but its text is never offered."""
    with world(tmp_path) as w:
        w.assert_fact("kept")
        with w.store.writer.transaction() as conn:
            conn.execute(
                "DELETE FROM source_bodies WHERE content_hash = (SELECT content_hash"
                " FROM source_events WHERE event_id = 'evt_context_kept')"
            )
        request = w.request(
            ContextCondition.B1,
            fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
        )

        result = w.build(request)

        assert result.facts[0].status is FactQueryStatus.SUPPORTED
        assert [a.value for a in result.facts[0].assertions] == ["north"]
        assert all(h.evidence.source_event_id != "evt_context_kept" for h in result.history)


# --- DR1d: a slot with too many mutation rows degrades instead of failing the build ---------


def fill_candidate_slot(w: World, rows: int, predicate: str = "obligation.bill.when") -> None:
    ref = w.source("growth_support")
    for n in range(rows):
        w.facts.apply(
            context(),
            FactDelta(
                mutation_key=f"growth_{n}",
                subject_id=w.subject,
                predicate=predicate,
                operation=FactOperation.ASSERT,
                value=TimeWindow(label=f"label {n}", uncertain=True),
                effective=TimeWindow(uncertain=True),
                observed_at=T0,
                evidence=(ref,),
                authority=FactAuthority.CANDIDATE,
                expected_revision=n,
            ),
        )


def slot_rows(w: World, predicate: str) -> int:
    with w.store.db.reader() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM fact_changes WHERE owner_id=? AND subject_id=? AND predicate=?",
            (OWNER, w.subject, predicate),
        ).fetchone()[0]


@pytest.mark.parametrize("erased", (0, 200))
def test_a_capped_slot_becomes_an_uncertain_truncated_slot(tmp_path: Path, erased: int) -> None:
    with world(tmp_path) as w:
        w.assert_fact(
            "calendar_fact",
            predicate="calendar.busy",
            value=TimeWindow(start=T0, end=T0 + HOUR, uncertain=False),
        )
        rows = 300 if erased == 0 else 257
        fill_candidate_slot(w, rows)
        if erased:
            with w.store.writer.transaction() as conn:
                conn.execute(
                    "UPDATE fact_changes SET erased=1, payload_json=NULL WHERE rowid IN"
                    " (SELECT rowid FROM fact_changes"
                    " WHERE predicate='obligation.bill.when' LIMIT ?)",
                    (erased,),
                )
        assert slot_rows(w, "obligation.bill.when") == rows
        with pytest.raises(PaError) as direct:  # the service itself is unchanged
            w.facts.query(
                context(),
                w.subject,
                "obligation.bill.when",
                valid_at=T0,
                known_at=w.clock.now(),
                connection_ids=(CID,),
            )
        assert direct.value.category is ErrorCategory.BUDGET_EXHAUSTED
        result = w.build(
            w.request(
                ContextCondition.B3,
                fact_queries=(
                    FactQuery(subject_id=w.subject, predicate="obligation.bill.when"),
                    FactQuery(subject_id=w.subject, predicate="calendar.busy"),
                ),
            )
        )
        capped, calendar = result.facts
        assert (capped.predicate, capped.status, capped.truncated, capped.assertions) == (
            "obligation.bill.when",
            FactQueryStatus.UNCERTAIN,
            True,
            (),
        )
        assert calendar.status is FactQueryStatus.SUPPORTED and not calendar.truncated
        assert len(calendar.assertions) == 1
        assert result.truncated is True


def test_the_memory_lane_slot_query_still_raises_on_a_capped_slot(tmp_path: Path) -> None:
    """`_memory_slots` drops a slot whose query raises (it catches PaError). Only the primary
    path degrades, so the shared slot builder keeps raising unless asked to degrade."""
    with world(tmp_path) as w:
        fill_candidate_slot(w, 257)
        from pa.agents.context_builder import ContextBuilder

        builder = ContextBuilder(w.store, w.clock, cast("EvidenceRetriever", w.retriever))
        query = FactQuery(subject_id=w.subject, predicate="obligation.bill.when")
        service = FactService(w.store, w.clock)
        with pytest.raises(PaError) as caught:
            builder._fact_slot(service, context(), w.request(), query)
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED


@pytest.mark.parametrize("category", (ErrorCategory.STALE_REVISION, ErrorCategory.INVALID_INPUT))
def test_other_slot_errors_still_fail_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: ErrorCategory
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise PaError(category, "synthetic")

    monkeypatch.setattr(FactService, "query", refuse)
    with world(tmp_path) as w:
        with pytest.raises(PaError) as caught:
            w.build(
                w.request(
                    ContextCondition.B3,
                    fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
                )
            )
        assert caught.value.category is category
