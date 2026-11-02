"""Bounded original evidence reads against the real synthetic SQLite store."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    IndexStatus,
    RetrievalQuery,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.retrieval import EvidenceRetriever

T0 = datetime(2026, 10, 23, 10, tzinfo=UTC)
OWNER = OwnerId("synthetic_owner")
OTHER = OwnerId("synthetic_other")
CID = ConnectionId("synthetic_connection")


def context(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)


@dataclass
class World:
    store: Store

    def connection(self, cid: ConnectionId, owner: OwnerId = OWNER) -> None:
        self.store.connections.register_connection(
            context(owner),
            Connection(
                connection_id=cid,
                owner_id=owner,
                provider="fixture",
                provider_principal="synthetic_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )

    def source(
        self,
        key: str,
        body: str = "synthetic needle evidence",
        *,
        owner: OwnerId = OWNER,
        cid: ConnectionId = CID,
        observed: datetime = T0,
        generation: int = 1,
        kind: EventKind = EventKind.MESSAGE,
        provider_id: str | None = None,
    ) -> SourceEvent:
        event = SourceEvent(
            event_id=EventId(f"event_{key}"),
            owner_id=owner,
            connection_id=cid,
            connection_generation=generation,
            provider_id=provider_id or f"object_{key}",
            revision="revision_one",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=kind,
            provider_principal="synthetic_principal",
            resource_id="synthetic_thread",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=observed,
                zone="Europe/Brussels",
            ),
            observed_at=observed,
            content_hash=content_hash(body),
        )
        if event.provider_id.startswith(OWNER_COMMAND_PROVIDER_PREFIX):
            # Only the owner-command path may write the reserved prefix.
            with self.store.writer.transaction() as conn:
                self.store.events.record_owner_command_event(conn, context(owner), event, body)
        else:
            self.store.events.record_source_event(context(owner), event, body)
        return event

    def query(self, text: str = "needle", **changes: object) -> RetrievalQuery:
        return RetrievalQuery.model_validate(
            {"connection_ids": (CID,), "cutoff": T0, "query": text, **changes}
        )


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "retrieval.db") as store:
        result = World(store)
        result.connection(CID)
        result.connection(ConnectionId("other_connection"), OTHER)
        yield result


def retriever(world: World) -> EvidenceRetriever:
    return EvidenceRetriever(world.store)


def test_exact_first_lexical_ranking_and_original_provenance(world: World) -> None:
    exact = world.source("exact", "needle", kind=EventKind.EDIT)
    high = world.source("high", "needle needle needle")
    world.source("low", "needle only")
    found = retriever(world).search(
        context(), world.query(exact_event_ids=(exact.event_id,), limit=2)
    )
    assert [item.evidence.source_event_id for item in found.excerpts] == [
        exact.event_id,
        high.event_id,
    ]
    assert len(found.candidate_ids) == 3
    assert found.index_status is IndexStatus.COMPLETE
    assert found.eligible_count == found.indexed_count == 3
    assert found.truncated
    for excerpt in found.excerpts:
        event = world.store.events.get_event(context(), excerpt.evidence.source_event_id)
        assert event is not None
        body = world.store.events.get_body(context(), event.event_id)
        assert body is not None
        assert excerpt.evidence.quote(body) == excerpt.text
        assert excerpt.anchor == event.anchor
        assert excerpt.event_kind == event.event_kind
        assert excerpt.content_hash == event.content_hash
        assert excerpt.evidence.provider_id == event.provider_id
        assert excerpt.evidence.revision == event.revision


def test_scope_and_liveness_filters_precede_candidate_cap(world: World) -> None:
    expected = world.source("wanted")
    paused = ConnectionId("paused_connection")
    world.connection(paused)
    denied_ids = []
    for index in range(90):
        category = index % 6
        owner = OTHER if category == 0 else OWNER
        cid = ConnectionId("other_connection") if category == 0 else CID
        if category == 4:
            cid = paused
        event = world.source(
            f"denied_{index}",
            "needle " * 30,
            owner=owner,
            cid=cid,
            observed=T0 + timedelta(seconds=index + 1) if category == 1 else T0,
        )
        denied_ids.append(event.event_id)
        if category in (2, 3, 5):
            field, value = {
                2: ("retention", "erased"),
                3: ("connection_generation", 0),
                5: ("provider_principal", "different_principal"),
            }[category]
            with world.store.writer.transaction() as conn:
                conn.execute(
                    f"UPDATE source_events SET {field}=? WHERE event_id=?",  # noqa: S608 - field is a fixed test allowlist
                    (value, event.event_id),
                )
                # A stale derived copy cannot override canonical authorization.
                conn.execute(
                    "INSERT INTO retrieval_documents SELECT e.seq,e.owner_id,e.content_hash,b.body "
                    "FROM source_events e JOIN source_bodies b ON b.owner_id=e.owner_id "
                    "AND b.content_hash=e.content_hash WHERE e.event_id=?",
                    (event.event_id,),
                )
    world.store.connections.set_connection_state(context(), paused, ConnectionState.PAUSED, T0)
    result = retriever(world).search(context(), world.query(connection_ids=(CID, paused)))
    assert result.candidate_ids == (expected.event_id,)
    assert [item.evidence.source_event_id for item in result.excerpts] == [expected.event_id]
    assert result.unavailable_connection_ids == (paused,)
    assert result.index_status is IndexStatus.INCOMPLETE
    assert not set(denied_ids) & set(result.candidate_ids)


def test_query_terms_are_literal_and_unicode_late_matches_keep_spans(world: World) -> None:
    body = "opening " * 1300 + "Café 東京 meeting tomorrow"
    expected = world.source("unicode", body)
    service = retriever(world)
    result = service.search(context(), world.query('"CAFÉ" + (東京)'))
    assert len(result.excerpts) == 1
    excerpt = result.excerpts[0]
    assert excerpt.evidence.source_event_id == expected.event_id
    assert excerpt.evidence.span_start > 9000
    assert "Café 東京" in excerpt.text
    assert excerpt.evidence.quote(body) == excerpt.text
    assert result.truncated
    # "or" is a stop word (D4.13) and would be dropped; "not" is an FTS operator and a plain word.
    world.source("literal_operator", "alpha NOT beta")
    world.source("near_miss", "alpha beta")
    literal = service.search(context(), world.query("alpha NOT beta"))
    assert [item.evidence.source_event_id for item in literal.excerpts] == [
        EventId("event_literal_operator")
    ]


@pytest.mark.parametrize("text", ["*** () :", "x" * 65])
def test_invalid_lexical_input_is_typed(world: World, text: str) -> None:
    with pytest.raises(PaError) as caught:
        retriever(world).search(context(), world.query(text))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_foreign_corpus_does_not_change_rank_or_owner_epoch(world: World) -> None:
    world.source("two", "needle needle")
    world.source("one", "needle")
    service = retriever(world)
    before = service.search(context(), world.query())
    for index in range(65):
        world.source(
            f"foreign_{index}",
            "needle " * 200,
            owner=OTHER,
            cid=ConnectionId("other_connection"),
        )
    after = service.search(context(), world.query())
    assert before == after


def test_newest_prefilter_is_bounded_and_since_is_applied(world: World) -> None:
    for index in range(70):
        world.source(f"ordered_{index:03}", observed=T0 - timedelta(seconds=index))
    service = retriever(world)
    result = service.search(context(), world.query())
    assert len(result.candidate_ids) == 64
    assert EventId("event_ordered_069") not in result.candidate_ids
    assert result.truncated
    narrow = service.search(context(), world.query(since=T0 - timedelta(seconds=1)))
    assert narrow.candidate_ids == (EventId("event_ordered_000"), EventId("event_ordered_001"))
    assert narrow.eligible_count == 2


def test_phrase_candidate_survives_newer_scattered_matches_without_bypassing_scope(
    world: World,
) -> None:
    exact = world.source("direct_priority", "exact original", observed=T0 - timedelta(days=2))
    expected = world.source("older_phrase", "alpha beta", observed=T0 - timedelta(days=1))
    for index in range(70):
        world.source(f"scattered_{index:03}", "alpha unrelated beta")
    foreign = world.source(
        "foreign_phrase", "alpha beta", owner=OTHER, cid=ConnectionId("other_connection")
    )
    future = world.source("future_phrase", "alpha beta", observed=T0 + timedelta(seconds=1))
    paused = ConnectionId("paused_phrase_connection")
    world.connection(paused)
    inactive = world.source("inactive_phrase", "alpha beta", cid=paused)
    world.store.connections.set_connection_state(context(), paused, ConnectionState.PAUSED, T0)

    result = retriever(world).search(
        context(),
        world.query(
            "alpha beta",
            exact_event_ids=(exact.event_id,),
            connection_ids=(CID, paused, ConnectionId("other_connection")),
            limit=2,
        ),
    )
    assert len(result.candidate_ids) == 64
    assert result.candidate_ids[:2] == (exact.event_id, expected.event_id)
    assert [item.evidence.source_event_id for item in result.excerpts] == [
        exact.event_id,
        expected.event_id,
    ]
    assert not {foreign.event_id, future.event_id, inactive.event_id} & set(result.candidate_ids)
    assert result.index_status is IndexStatus.INCOMPLETE
    assert result.truncated
    since = retriever(world).search(
        context(), world.query("alpha beta", since=T0 - timedelta(hours=1))
    )
    assert expected.event_id not in since.candidate_ids


def test_excerpt_selects_later_complete_query_with_original_negation(world: World) -> None:
    body = "alpha opening " + "unrelated padding " * 50
    body += "do not allow alpha beta gamma until verified."
    world.source("later_complete_query", body)
    result = retriever(world).search(context(), world.query("alpha beta gamma", excerpt_chars=96))
    excerpt = result.excerpts[0]
    assert excerpt.evidence.span_start > 700
    assert "do not allow alpha beta gamma" in excerpt.text
    assert excerpt.evidence.quote(body) == excerpt.text
    assert len(excerpt.text) <= 96
    assert result.truncated


def test_repeated_query_phrase_keeps_priority_independent_of_case(world: World) -> None:
    expected = world.source("repeated_phrase", "alpha alpha", observed=T0 - timedelta(days=1))
    for index in range(70):
        world.source(f"single_alpha_{index:03}", "alpha")
    service = retriever(world)
    repeated = service.search(context(), world.query("alpha alpha", limit=1))
    mixed_case = service.search(context(), world.query("alpha ALPHA", limit=1))
    assert repeated.candidate_ids[0] == expected.event_id
    assert repeated.excerpts[0].evidence.source_event_id == expected.event_id
    assert len(repeated.candidate_ids) == 64
    assert repeated.candidate_ids == mixed_case.candidate_ids
    assert repeated.truncated


def test_excerpt_uses_available_width_before_optional_left_context(world: World) -> None:
    body = "intro " * 10 + "alpha " + "x" * 27 + " beta ending"
    world.source("wide_terms", body)
    result = retriever(world).search(context(), world.query("alpha beta", excerpt_chars=40))
    excerpt = result.excerpts[0]
    assert "alpha " + "x" * 27 + " beta" in excerpt.text
    assert excerpt.evidence.quote(body) == excerpt.text
    assert len(excerpt.text) <= 40


def test_excerpt_best_window_respects_utf8_budget_and_combining_offsets(world: World) -> None:
    body = "cafe opening " + "unrelated padding " * 40
    body += "😀" * 20 + " not ca\u0301fe 東京 ending"
    world.source("byte_window", body)
    result = retriever(world).search(
        context(), world.query("cafe 東京", excerpt_chars=96, max_excerpt_bytes=31)
    )
    excerpt = result.excerpts[0]
    assert "ca\u0301fe 東京" in excerpt.text
    assert excerpt.evidence.span_start > 700
    assert excerpt.evidence.quote(body) == excerpt.text
    assert len(excerpt.text.encode("utf-8")) <= 31
    assert len(excerpt.text) <= 96
    assert result.truncated


def test_excerpt_equal_coverage_prefers_earliest_original_passage(world: World) -> None:
    body = "prefix alpha beta first ending " + "padding " * 30 + "alpha beta second ending"
    world.source("equal_windows", body)
    result = retriever(world).search(context(), world.query("alpha beta", excerpt_chars=40))
    assert result.excerpts[0].evidence.span_start == 0
    assert "alpha beta first" in result.excerpts[0].text


def test_exact_only_search_keeps_beginning_when_query_has_no_terms(world: World) -> None:
    body = "original beginning " * 50 + "unrelated ending"
    event = world.source("exact_beginning", body)
    result = retriever(world).search(
        context(), world.query("", exact_event_ids=(event.event_id,), excerpt_chars=40)
    )
    assert result.excerpts[0].evidence.span_start == 0
    assert result.excerpts[0].text == body[:40]


def test_exact_read_order_and_no_index_requirement(world: World) -> None:
    first = world.source("first", "first trigger")
    second = world.source("second", "second trigger")
    with world.store.writer.transaction() as conn:
        conn.execute("DELETE FROM retrieval_documents WHERE owner_id=?", (OWNER,))
    result = retriever(world).read(
        context(), (second.event_id, first.event_id), connection_ids=(CID,), cutoff=T0
    )
    assert result.candidate_ids == (second.event_id, first.event_id)
    assert [item.text for item in result.excerpts] == ["second trigger", "first trigger"]
    assert result.index_status is IndexStatus.COMPLETE
    assert not result.truncated


def test_direct_reads_validate_requested_scope_and_caps(world: World) -> None:
    event = world.source("owned")
    service = retriever(world)
    missing = service.read(
        context(), (EventId("missing"), event.event_id), connection_ids=(CID,), cutoff=T0
    )
    assert missing.index_status is IndexStatus.INCOMPLETE
    assert len(missing.excerpts) == 1
    for event_ids in [(), (event.event_id,) * 2, tuple(EventId(f"id_{i}") for i in range(21))]:
        with pytest.raises((PaError, ValueError)):
            service.read(context(), event_ids, connection_ids=(CID,), cutoff=T0)
    for cap in [0, 4097, True]:
        with pytest.raises((PaError, ValueError)):
            service.read(
                context(),
                (event.event_id,),
                connection_ids=(CID,),
                cutoff=T0,
                max_excerpt_bytes=cap,
            )


def test_excerpt_char_and_utf8_limits_are_visible(world: World) -> None:
    ids = tuple(world.source(f"bytes_{i}", "😀" * 600).event_id for i in range(5))
    service = retriever(world)
    result = service.read(context(), ids, connection_ids=(CID,), cutoff=T0)
    assert sum(len(item.text.encode("utf-8")) for item in result.excerpts) == 4096
    assert all(len(item.text) <= 512 for item in result.excerpts)
    assert result.truncated
    tiny = service.read(context(), ids[:1], connection_ids=(CID,), cutoff=T0, max_excerpt_bytes=5)
    assert tiny.excerpts[0].text == "😀"
    assert tiny.excerpts[0].evidence.span_end == 1
    assert tiny.truncated


@pytest.mark.parametrize("defect", ["missing", "oversized", "nul", "gap", "derived", "hash"])
def test_coverage_and_canonical_validation_reject_defects(world: World, defect: str) -> None:
    event = world.source("defective")
    with world.store.writer.transaction() as conn:
        if defect == "missing":
            conn.execute("DELETE FROM source_bodies WHERE owner_id=?", (OWNER,))
        elif defect in ("oversized", "nul", "hash"):
            body = {"oversized": "needle" * 3000, "nul": "needle\x00hidden", "hash": "bad needle"}[
                defect
            ]
            conn.execute("UPDATE source_bodies SET body=? WHERE owner_id=?", (body, OWNER))
        elif defect == "gap":
            conn.execute("DELETE FROM retrieval_documents WHERE owner_id=?", (OWNER,))
        else:
            conn.execute(
                "UPDATE retrieval_documents SET body='forged needle' WHERE owner_id=?", (OWNER,)
            )
    result = retriever(world).search(context(), world.query())
    assert result.eligible_count == 1
    assert result.indexed_count == 0
    assert result.index_status is (
        IndexStatus.STALE if defect in ("derived", "hash") else IndexStatus.INCOMPLETE
    )
    assert result.excerpts == ()
    if defect == "gap":
        exact = retriever(world).search(context(), world.query(exact_event_ids=(event.event_id,)))
        assert exact.excerpts[0].text == "synthetic needle evidence"
        assert exact.index_status is IndexStatus.INCOMPLETE


def test_rebuild_is_owned_transactional_and_survives_restart(world: World) -> None:
    event = world.source("restore")
    world.source("foreign_restore", owner=OTHER, cid=ConnectionId("other_connection"))
    service = retriever(world)
    with world.store.writer.transaction() as conn:
        conn.execute("DELETE FROM retrieval_documents WHERE owner_id=?", (OWNER,))
    foreign_epoch = service.epoch(context(OTHER))
    before = service.epoch(context())
    service.rebuild(context())
    assert service.epoch(context()) > before
    assert service.epoch(context(OTHER)) == foreign_epoch
    assert service.search(context(), world.query()).candidate_ids == (event.event_id,)
    with open_store(world.store.db.path) as reopened:
        assert EvidenceRetriever(reopened).search(context(), world.query()).excerpts[0].text
    with world.store.writer.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER synthetic_rebuild_failure BEFORE INSERT ON retrieval_documents "
            "WHEN NEW.owner_id='synthetic_owner' BEGIN SELECT RAISE(ABORT,'synthetic failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        service.rebuild(context())
    assert service.search(context(), world.query()).candidate_ids == (event.event_id,)


def test_forget_reactivation_rebuild_never_resurrects_old_generation(world: World) -> None:
    old = world.source("old")
    service = retriever(world)
    world.store.connections.set_connection_state(context(), CID, ConnectionState.FORGOTTEN, T0)
    with pytest.raises(PaError) as refused:  # forgotten is terminal (D2.9)
        world.store.connections.set_connection_state(context(), CID, ConnectionState.ACTIVE, T0)
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    # The index must still never resurrect data from a database reactivated in SQL.
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state='active', generation=generation+1 WHERE connection_id=?",
            (CID,),
        )
    service.rebuild(context())
    assert service.search(context(), world.query()).excerpts == ()
    assert service.read(
        context(), (old.event_id,), connection_ids=(CID,), cutoff=T0
    ).index_status is (IndexStatus.INCOMPLETE)
    fresh = world.source("fresh", generation=3)
    assert service.search(context(), world.query()).candidate_ids == (fresh.event_id,)


def test_epoch_change_during_selection_is_rejected(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.source("before")
    service = retriever(world)
    original = service.epoch
    calls = 0

    def changing(ctx: TrustedContext) -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            world.source("during")
        return original(ctx)

    monkeypatch.setattr(service, "epoch", changing)
    with pytest.raises(PaError) as caught:
        service.search(context(), world.query())
    assert caught.value.category is ErrorCategory.STALE_REVISION


@pytest.mark.parametrize(
    ("query", "matched"), [("cafe", "CAFÉ"), ("cafe", "ca\u0301fe"), ("straße", "Straße")]
)
def test_normalization_never_loses_original_late_offsets(
    world: World, query: str, matched: str
) -> None:
    body = "unrelated prefix " * 800 + matched + " original ending"
    world.source("normalization", body)
    result = retriever(world).search(context(), world.query(query))
    assert len(result.excerpts) == 1
    excerpt = result.excerpts[0]
    assert excerpt.evidence.span_start > 12000
    assert matched in excerpt.text
    assert excerpt.evidence.quote(body) == excerpt.text


def test_unicode61_does_not_invent_transliteration_matches(world: World) -> None:
    world.source("eszett", "unrelated prefix " * 800 + "Straße")
    result = retriever(world).search(context(), world.query("strasse"))
    assert result.excerpts == ()
    assert result.index_status is IndexStatus.COMPLETE


def test_unknown_and_foreign_selected_connections_are_unavailable(world: World) -> None:
    world.source("same_body")
    world.source("same_body_foreign", owner=OTHER, cid=ConnectionId("other_connection"))
    selected = (CID, ConnectionId("missing_connection"), ConnectionId("other_connection"))
    result = retriever(world).search(context(), world.query(connection_ids=selected))
    assert result.candidate_ids == (EventId("event_same_body"),)
    assert result.unavailable_connection_ids == selected[1:]
    assert result.index_status is IndexStatus.INCOMPLETE


def test_exact_only_search_and_shared_candidate_cap(world: World) -> None:
    old = world.source("old_exact", "unrelated original", observed=T0 - timedelta(days=1))
    for index in range(70):
        world.source(f"new_{index:03}", observed=T0 - timedelta(seconds=index))
    service = retriever(world)
    exact = service.search(context(), world.query("", exact_event_ids=(old.event_id,)))
    assert exact.candidate_ids == (old.event_id,)
    assert exact.excerpts[0].text == "unrelated original"
    result = service.search(context(), world.query(exact_event_ids=(old.event_id,)))
    assert len(result.candidate_ids) == 64
    assert result.candidate_ids[0] == old.event_id
    assert len(set(result.candidate_ids)) == 64
    assert result.truncated


@pytest.mark.parametrize("defect", ["missing", "oversized", "nul", "hash"])
def test_direct_reads_fail_closed_on_unavailable_canonical_bodies(
    world: World, defect: str
) -> None:
    event = world.source("direct_defect")
    with world.store.writer.transaction() as conn:
        if defect == "missing":
            conn.execute("DELETE FROM source_bodies WHERE owner_id=?", (OWNER,))
        else:
            body = {"oversized": "x" * 16385, "nul": "x\x00needle", "hash": "tampered"}[defect]
            conn.execute("UPDATE source_bodies SET body=? WHERE owner_id=?", (body, OWNER))
    result = retriever(world).read(context(), (event.event_id,), connection_ids=(CID,), cutoff=T0)
    assert result.excerpts == ()
    assert result.index_status is (
        IndexStatus.STALE if defect == "hash" else IndexStatus.INCOMPLETE
    )
    assert result.indexed_count == 0


def test_direct_reads_reject_epoch_change(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    event = world.source("read_before")
    service = retriever(world)
    original = service.epoch
    calls = 0

    def changing(ctx: TrustedContext) -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            world.source("read_during")
        return original(ctx)

    monkeypatch.setattr(service, "epoch", changing)
    with pytest.raises(PaError) as caught:
        service.read(context(), (event.event_id,), connection_ids=(CID,), cutoff=T0)
    assert caught.value.category is ErrorCategory.STALE_REVISION


def test_hash_validation_is_bounded_and_corrupt_candidates_do_not_refill(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.memory.retrieval as retrieval_module

    for index in range(70):
        world.source(
            f"corrupt_{index:03}",
            f"needle original {index}",
            observed=T0 - timedelta(seconds=index),
        )
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE source_bodies SET body=body || ' tampered' WHERE owner_id=?", (OWNER,))
    world.source("uncapped_fallback", "needle safe fallback", observed=T0 - timedelta(days=1))
    calls = 0

    def counting(body: str) -> str:
        nonlocal calls
        calls += 1
        return content_hash(body)

    monkeypatch.setattr(retrieval_module, "content_hash", counting)
    result = retriever(world).search(context(), world.query())
    assert calls == 64
    assert result.excerpts == ()
    assert result.candidate_ids == ()
    assert result.index_status is IndexStatus.STALE
    assert result.truncated
    assert result.eligible_count == 71
    # SQL-copy parity does not promise to hash corruption outside the admitted candidates.
    assert result.indexed_count == 7


def test_direct_read_accepts_twenty_bounded_triggers(world: World) -> None:
    ids = tuple(world.source(f"trigger_{i}", f"trigger {i}").event_id for i in range(20))
    result = retriever(world).read(context(), ids, connection_ids=(CID,), cutoff=T0)
    assert result.candidate_ids == ids
    assert len(result.excerpts) == 20
    assert result.index_status is IndexStatus.COMPLETE
    assert not result.truncated


def test_direct_read_available_trigger_ignores_unused_unavailable_connection(world: World) -> None:
    event = world.source("available_trigger")
    missing = ConnectionId("missing_selected_connection")
    result = retriever(world).read(
        context(), (event.event_id,), connection_ids=(CID, missing), cutoff=T0
    )
    assert result.index_status is IndexStatus.COMPLETE
    assert result.unavailable_connection_ids == (missing,)
    assert result.candidate_ids == (event.event_id,)
    assert len(result.excerpts) == 1
    assert not result.truncated


@pytest.mark.parametrize("word", ["Αθήνα", "हिन्दी"])
def test_unicode_fts_membership_preserves_greek_and_indic_self_matches(
    world: World, word: str
) -> None:
    body = "unrelated prefix " * 800 + word + " original ending"
    event = world.source("unicode_self_match", body)
    with world.store.db.reader() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM evidence_fts WHERE evidence_fts MATCH ?", (f'"{word}"',)
            ).fetchone()[0]
            == 1
        )
    result = retriever(world).search(context(), world.query(word))
    assert result.index_status is IndexStatus.COMPLETE
    assert len(result.excerpts) == 1
    excerpt = result.excerpts[0]
    assert excerpt.evidence.source_event_id == event.event_id
    assert excerpt.evidence.span_start > 12000
    assert word in excerpt.text
    assert excerpt.evidence.quote(body) == excerpt.text


def test_owner_command_text_is_never_a_search_hit_but_stays_hydratable(world: World) -> None:
    # A /correct argument is stored as an event on the control connection so its fact has
    # evidence; free-text search must not return it as if it were a source message.
    command = world.source(
        "command", "needle in an owner correction", provider_id="owner_command:msg_1"
    )
    message = world.source("message", "needle in a source message")
    found = retriever(world).search(context(), world.query())
    ids = [item.evidence.source_event_id for item in found.excerpts]
    assert ids == [message.event_id]
    assert found.eligible_count == 1
    exact = retriever(world).search(context(), world.query(exact_event_ids=(command.event_id,)))
    assert command.event_id not in [item.evidence.source_event_id for item in exact.excerpts]
    supports = retriever(world).read(
        context(), (command.event_id,), connection_ids=(CID,), cutoff=T0
    )
    assert [item.evidence.source_event_id for item in supports.excerpts] == [command.event_id]


# --- D4.13: function words, a long question, and AND first then OR ----------------------------


def test_function_words_do_not_have_to_occur_in_the_evidence(world: World) -> None:
    """The lexical profile used to require every query word: "de" in the question made a message
    without "de" unreachable."""
    wanted = world.source("wanted", "o voo para lisboa em dezembro")
    found = retriever(world).search(context(), world.query("o voo de lisboa"))
    assert [e.evidence.source_event_id for e in found.excerpts] == [wanted.event_id]


def test_a_question_of_many_words_is_searched_by_its_first_eight_content_words(
    world: World,
) -> None:
    """More than eight words used to raise `invalid_input`, which failed a whole preparation for a
    long obligation title."""
    wanted = world.source("wanted", "book flight lisbon december christmas family trip hotel")
    question = "please help me to book the flight to lisbon in december for christmas with family"
    found = retriever(world).search(context(), world.query(question))
    assert [e.evidence.source_event_id for e in found.excerpts] == [wanted.event_id]


def test_when_no_message_holds_every_word_the_messages_holding_some_are_returned(
    world: World,
) -> None:
    partial = world.source("partial", "voo para lisboa")
    world.source("none", "reuniao de equipa")
    found = retriever(world).search(context(), world.query("voo lisboa dezembro"))
    assert [e.evidence.source_event_id for e in found.excerpts] == [partial.event_id]


def test_a_message_with_every_word_is_not_pushed_out_by_partial_matches(world: World) -> None:
    """AND first: when some message has every word the partial matches are not added."""
    every = world.source("every", "voo lisboa dezembro")
    world.source("partial", "voo lisboa")
    found = retriever(world).search(context(), world.query("voo lisboa dezembro"))
    assert [e.evidence.source_event_id for e in found.excerpts] == [every.event_id]


def test_the_or_fallback_keeps_a_rare_word_behind_many_newer_common_word_matches(
    world: World,
) -> None:
    old = world.source("old", "zebrafishneedle was agreed", observed=T0)
    for n in range(1, 101):  # more than the 64 candidate slots
        world.source(f"n{n:03d}", f"meeting number {n}", observed=T0 + timedelta(minutes=n))
    found = retriever(world).search(
        context(), world.query("zebrafishneedle meeting", cutoff=T0 + timedelta(days=1))
    )
    assert found.excerpts[0].evidence.source_event_id == old.event_id
    assert found.truncated


def test_an_and_match_that_is_only_the_excluded_trigger_still_runs_the_or_fallback(
    world: World,
) -> None:
    """The trigger message holds every query word, so the AND search matches only it. The caller
    drops the trigger afterwards, which used to leave an empty history while a message holding
    some of the words existed. Excluding the trigger inside the search lets the OR run."""
    trigger = world.source("trigger", "voo lisboa dezembro", observed=T0 + timedelta(hours=1))
    partial = world.source("partial", "voo para lisboa", observed=T0)
    query = world.query("voo lisboa dezembro", cutoff=T0 + timedelta(days=1))

    found = retriever(world).search(context(), query, exclude_event_ids=(trigger.event_id,))

    assert [e.evidence.source_event_id for e in found.excerpts] == [partial.event_id]
    assert trigger.event_id not in found.candidate_ids
    plain = retriever(world).search(context(), query)  # without the exclusion: only the trigger
    assert [e.evidence.source_event_id for e in plain.excerpts] == [trigger.event_id]
