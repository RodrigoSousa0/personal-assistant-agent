"""Deterministic views exercise real SQLite retention, ownership and publication fencing."""

from __future__ import annotations

import html
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, get_ident
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQueryStatus,
    FeedbackCommand,
    FeedbackKind,
    ProjectionRequest,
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
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService

T0 = datetime(2026, 10, 24, 10, tzinfo=UTC)
OWNER = OwnerId("owner_projection")
OTHER = OwnerId("owner_other")
CID = ConnectionId("conn_projection")
OTHER_CID = ConnectionId("conn_other")


def ctx(owner: OwnerId = OWNER, channel: TrustedChannel = TrustedChannel.CLI) -> TrustedContext:
    return issue_trusted_context(owner, channel, RuntimeMode.FIXTURE)


@dataclass
class World:
    store: Store
    clock: VirtualClock
    subject: EntityId
    other_subject: EntityId

    def source(self, key: str, *, connection: ConnectionId = CID) -> EvidenceRef:
        body = f"Synthetic evidence {key}"
        event = SourceEvent(
            event_id=EventId(f"evt_{key}"),
            owner_id=OWNER,
            connection_id=connection,
            connection_generation=1,
            provider_id=f"source_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="fixture_principal",
            resource_id="synthetic_thread",
            observed_at=T0,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=T0,
                zone="Europe/Brussels",
            ),
            content_hash=content_hash(body),
        )
        self.store.events.record_source_event(ctx(), event, body)
        return EvidenceRef(
            source_event_id=event.event_id,
            provider_id=event.provider_id,
            revision="1",
            observed_at=T0,
            span_start=0,
            span_end=9,
        )

    def delta(self, key: str = "first", **changes: Any) -> FactDelta:
        data: dict[str, Any] = dict(
            mutation_key=key,
            subject_id=self.subject,
            predicate="destination",
            operation=FactOperation.ASSERT,
            value="north",
            authority=FactAuthority.SOURCE,
            effective=TimeWindow(start=T0, uncertain=False),
            observed_at=T0,
            evidence=(self.source(key),),
            expected_revision=0,
        )
        data.update(changes)
        return FactDelta(**data)

    def request(self, **changes: Any) -> ProjectionRequest:
        data: dict[str, Any] = dict(
            page_id="travel",
            subject_id=self.subject,
            connection_ids=(CID,),
            predicates=("destination",),
            valid_at=T0,
        )
        data.update(changes)
        return ProjectionRequest(**data)

    def service(self) -> Any:
        from pa.memory.core_projection import ProjectionService

        return ProjectionService(self.store, self.clock)


@contextmanager
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "projection.db") as store:
        clock = VirtualClock(T0 + timedelta(hours=1))
        for owner, connection in ((OWNER, CID), (OTHER, OTHER_CID)):
            store.connections.register_connection(
                ctx(owner),
                Connection(
                    connection_id=connection,
                    owner_id=owner,
                    provider="synthetic",
                    provider_principal="fixture_principal",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                T0,
            )
        identity = IdentityService(store, clock)
        subject = identity.create_entity(ctx(), "Synthetic Subject").entity_id
        other = identity.create_entity(ctx(OTHER), "Other Synthetic Subject").entity_id
        yield World(store, clock, subject, other)


def test_owned_projection_roundtrip_has_exact_hash_metadata_and_restart(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        fact = FactService(w.store, w.clock).apply(ctx(), w.delta())
        page = w.service().publish(ctx(), w.request())
        assert page.revision == 1
        assert page.cutoff == T0 + timedelta(hours=1)
        assert page.content_hash == content_hash(page.markdown)
        assert page.facts[0].status is FactQueryStatus.SUPPORTED
        assert page.fact_pins == (fact,)
        assert page.source_event_ids == (EventId("evt_first"),)
        assert "north" in page.markdown
        assert str(fact.fact_id) in html.unescape(page.markdown)
        assert "generation" in page.markdown.lower()
        assert "2026-10-24" in html.unescape(page.markdown)
        assert w.service().get(ctx(), "travel") == page
        assert w.service().get(ctx(OTHER), "travel") is None
    with open_store(tmp_path / "projection.db") as store:
        from pa.memory.core_projection import ProjectionService

        assert ProjectionService(store, VirtualClock(page.cutoff)).get(ctx(), "travel") == page


def test_same_snapshot_rebuild_is_deterministic_and_cas_rejects_lost_update(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        first = w.service().publish(ctx(), w.request())
        with pytest.raises(PaError) as caught:
            w.service().publish(ctx(), w.request())
        assert caught.value.category is ErrorCategory.STALE_REVISION
        refreshed = w.service().publish(ctx(), w.request(expected_revision=1))
        assert refreshed.revision == 2
        assert first.facts == refreshed.facts
        assert w.service().get(ctx(), "travel") == refreshed


def test_owner_channel_subject_and_selected_connections_are_enforced(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for request, context in (
            (w.request(), ctx(channel=TrustedChannel.WORKER)),
            (w.request(subject_id=w.other_subject), ctx()),
            (w.request(connection_ids=(OTHER_CID,)), ctx()),
        ):
            with pytest.raises(PaError):
                w.service().publish(context, request)
        assert w.service().get(ctx(), "travel") is None


def test_copied_request_is_revalidated_before_any_sql_publication(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for changes in (
            {"page_id": "../outside"},
            {"predicates": ("a",) * 9},
            {"links": ("https://example.invalid",)},
        ):
            with pytest.raises(PaError) as caught:
                w.service().publish(ctx(), w.request().model_copy(update=changes))
            assert caught.value.category is ErrorCategory.INVALID_INPUT
        with pytest.raises(PaError):
            w.service().get(ctx(), "../outside")


def test_markup_is_inert_and_links_are_local_owned_ids(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(
            ctx(), w.delta(value="<script>x</script>\n[click](https://evil.invalid) `code`")
        )
        w.service().publish(ctx(), w.request(page_id="details"))
        page = w.service().publish(ctx(), w.request(links=("details",)))
        assert "<script>" not in page.markdown
        assert "[click](https://evil.invalid)" not in page.markdown
        assert "[details](details.md)" in page.markdown
        with pytest.raises(PaError):
            w.service().publish(
                ctx(OTHER),
                ProjectionRequest(
                    page_id="other",
                    subject_id=w.other_subject,
                    connection_ids=(OTHER_CID,),
                    predicates=("destination",),
                    valid_at=T0,
                    links=("details",),
                ),
            )


def test_fact_mutation_invalidates_old_payload_until_explicit_refresh(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        facts = FactService(w.store, w.clock)
        first = facts.apply(ctx(), w.delta())
        w.service().publish(ctx(), w.request())
        facts.apply(
            ctx(),
            w.delta("corrected", value="south", expected_revision=1, supersedes=(first.fact_id,)),
        )
        assert w.service().get(ctx(), "travel") is None
        page = w.service().refresh(ctx(), "travel")
        assert page is not None and page.revision == 2
        assert "south" in page.markdown and "north" not in page.markdown


def test_mixed_support_refresh_drops_erased_fact_and_never_reuses_old_body(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        facts = FactService(w.store, w.clock)
        facts.apply(ctx(), w.delta("private", value="private_value"))
        kept = facts.apply(
            ctx(),
            w.delta(
                "retained", predicate="destination", value="retained_value", expected_revision=1
            ),
        )
        w.service().publish(ctx(), w.request())
        erase_event_body(w.store, ctx(), EventId("evt_private"))
        assert w.service().get(ctx(), "travel") is None
        page = w.service().refresh(ctx(), "travel")
        assert page is not None
        assert "private_value" not in html.unescape(page.markdown)
        assert "retained_value" in html.unescape(page.markdown)
        assert page.fact_pins == (kept,)
        assert page.source_event_ids == (EventId("evt_retained"),)


def test_sole_support_erasure_is_permanent_even_after_reconnect_and_republish(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        w.service().publish(ctx(), w.request())
        w.store.connections.set_connection_state(
            ctx(), CID, ConnectionState.FORGOTTEN, w.clock.now()
        )
        with pytest.raises(PaError) as refused:  # forgotten is terminal (D2.9)
            w.store.connections.set_connection_state(
                ctx(), CID, ConnectionState.ACTIVE, w.clock.now()
            )
        assert refused.value.category is ErrorCategory.PERMISSION_DENIED
        # The projection must still never resurrect data from a database reactivated in SQL.
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE connections SET state='active', generation=generation+1"
                " WHERE connection_id=?",
                (CID,),
            )
        assert w.service().get(ctx(), "travel") is None
        assert w.service().refresh(ctx(), "travel") is None
        with pytest.raises(PaError):
            w.service().publish(ctx(), w.request(expected_revision=1))
    with open_store(tmp_path / "projection.db") as store:
        from pa.memory.core_projection import ProjectionService

        assert (
            ProjectionService(store, VirtualClock(T0 + timedelta(hours=2))).refresh(ctx(), "travel")
            is None
        )


def test_direct_sql_epoch_or_retention_change_never_releases_old_payload(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        w.service().publish(ctx(), w.request())
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=?", (OWNER,))
            row = conn.execute("SELECT state,page_json FROM memory_pages").fetchone()
            assert tuple(row) == ("stale", None)
        assert w.service().get(ctx(), "travel") is None
        assert w.service().refresh(ctx(), "travel") is not None
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE source_events SET retention='erased' WHERE event_id='evt_first'")
            row = conn.execute("SELECT state,page_json FROM memory_pages").fetchone()
            assert tuple(row) == ("erased", None)
        assert w.service().get(ctx(), "travel") is None
        assert w.service().refresh(ctx(), "travel") is None


def test_epoch_change_between_fact_query_and_writer_rejects_entire_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        query = FactService.query

        def racing_query(service: FactService, *args: Any, **kwargs: Any) -> Any:
            result = query(service, *args, **kwargs)
            with w.store.writer.transaction() as conn:
                conn.execute("UPDATE context_versions SET epoch=epoch+1 WHERE owner_id=?", (OWNER,))
            return result

        monkeypatch.setattr(FactService, "query", racing_query)
        with pytest.raises(PaError) as caught:
            w.service().publish(ctx(), w.request())
        assert caught.value.category is ErrorCategory.STALE_REVISION
        assert w.service().get(ctx(), "travel") is None


def test_source_edge_failure_rolls_back_page_replacement(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        page = w.service().publish(ctx(), w.request())
        with w.store.writer.transaction() as conn:
            conn.execute(
                "CREATE TRIGGER reject_projection_edge BEFORE INSERT ON memory_page_sources "
                "BEGIN SELECT RAISE(ABORT, 'synthetic edge failure'); END"
            )
        with pytest.raises(sqlite3.IntegrityError, match="synthetic edge failure"):
            w.service().publish(ctx(), w.request(expected_revision=1))
        assert w.service().get(ctx(), "travel") == page


def test_concurrent_publish_has_one_revision_winner(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())

        def publish() -> str:
            try:
                w.service().publish(ctx(), w.request())
                return "published"
            except PaError as exc:
                return exc.category.value

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = tuple(pool.map(lambda _: publish(), range(2)))
        assert sorted(results) == ["published", "stale_revision"]


def test_projection_preserves_conflict_with_bounded_current_assertions(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for index in range(6):
            FactService(w.store, w.clock).apply(
                ctx(), w.delta(f"conflict_{index}", value=f"place_{index}", expected_revision=index)
            )
        page = w.service().publish(ctx(), w.request())
        assert page.facts[0].status is FactQueryStatus.CONFLICT
        assert page.facts[0].truncated
        assert len(page.facts[0].assertions) == 4
        assert "conflict" in page.markdown and "truncated" in page.markdown


def test_mixed_page_refresh_drops_erased_owned_link_and_retains_surviving_facts(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        first = w.delta()
        style = w.delta(
            "style", predicate="style.response", value="concise", authority=FactAuthority.OWNER
        )
        facts = FactService(w.store, w.clock)
        facts.apply(ctx(), first)
        receipt = facts.apply(ctx(), style)
        w.service().publish(ctx(), w.request(page_id="sole"))
        mixed = w.service().publish(
            ctx(),
            w.request(
                page_id="mixed", predicates=("destination", "style.response"), links=("sole",)
            ),
        )
        erase_event_body(w.store, ctx(), first.evidence[0].source_event_id)
        page = w.service().refresh(ctx(), "mixed")
        assert page is not None and page.revision == mixed.revision + 1
        assert page.request.links == () and page.fact_pins == (receipt,)
        assert w.service().refresh(ctx(), "sole") is None
        assert first.evidence[0].source_event_id not in page.source_event_ids


def test_final_markdown_and_page_byte_budgets_reject_without_partial_write(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta(value="x" * 33000))
        with pytest.raises(PaError) as caught:
            w.service().publish(ctx(), w.request())
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert w.service().get(ctx(), "travel") is None


def test_future_recorded_facts_cannot_enter_trusted_current_cutoff(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.clock.advance(timedelta(hours=1))
        FactService(w.store, w.clock).apply(ctx(), w.delta(value="future_value"))
        w.clock.set_wall(T0 + timedelta(hours=1))
        page = w.service().publish(ctx(), w.request())
        assert page.facts[0].status is FactQueryStatus.MISSING
        assert "future_value" not in page.markdown


def test_typed_page_edits_reject_conflicting_pins_and_wrong_channel(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        delta = w.delta(authority=FactAuthority.OWNER)
        command = FeedbackCommand(
            feedback_key="edit",
            kind=FeedbackKind.FACT,
            delta=delta,
            page_id="different",
            expected_page_hash=content_hash("different"),
        )
        with pytest.raises(PaError):
            w.service().submit_edit(ctx(), "travel", content_hash("body"), command)
        with pytest.raises(PaError) as caught:
            w.service().submit_edit(
                ctx(channel=TrustedChannel.WORKER), "travel", content_hash("body"), command
            )
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_typed_edit_uses_real_feedback_hash_check_and_receipt_replay(tmp_path: Path) -> None:
    pytest.importorskip("pa.memory.feedback")
    with world(tmp_path) as w:
        first = FactService(w.store, w.clock).apply(ctx(), w.delta())
        command = FeedbackCommand(
            feedback_key="page-edit",
            kind=FeedbackKind.FACT,
            delta=w.delta(
                "feedback",
                value="south",
                authority=FactAuthority.OWNER,
                supersedes=(first.fact_id,),
                expected_revision=1,
            ),
        )
        # w.delta admits its source. Capture the edit preview only after that input,
        # because any later source arrival correctly invalidates an older page.
        page = w.service().publish(ctx(), w.request())
        service = w.service()
        receipt = service.submit_edit(ctx(), "travel", page.content_hash, command)
        assert receipt.fact.revision == 2
        assert service.submit_edit(ctx(), "travel", page.content_hash, command) == receipt
        changed = command.model_copy(update={"feedback_key": "stale-edit"})
        with pytest.raises(PaError) as caught:
            service.submit_edit(ctx(), "travel", page.content_hash, changed)
        assert caught.value.category is ErrorCategory.STALE_REVISION


def test_rebuilding_disposable_rows_at_same_snapshot_is_byte_deterministic(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        page = w.service().publish(ctx(), w.request())
        with w.store.writer.transaction() as conn:
            conn.execute("DELETE FROM memory_pages WHERE owner_id=?", (OWNER,))
        rebuilt = w.service().publish(ctx(), w.request())
        assert rebuilt == page
        assert rebuilt.markdown.encode("utf-8") == page.markdown.encode("utf-8")


def test_page_json_utf8_budget_rejects_shorter_multibyte_markdown(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta(value="界" * 23000))
        with pytest.raises(PaError) as caught:
            w.service().publish(ctx(), w.request())
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert w.service().get(ctx(), "travel") is None


@pytest.mark.usefixtures("fixture_projection_predicates")
def test_support_fanout_above_128_cannot_commit_a_partial_view(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for slot in range(3):
            for index in range(3):
                refs = tuple(w.source(f"fanout_{slot}_{index}_{source}") for source in range(16))
                FactService(w.store, w.clock).apply(
                    ctx(),
                    w.delta(
                        f"fanout_fact_{slot}_{index}",
                        predicate=f"slot{slot}",
                        value="retained",
                        expected_revision=index,
                        evidence=refs,
                    ),
                )
        with pytest.raises(PaError) as caught:
            w.service().publish(ctx(), w.request(predicates=("slot0", "slot1", "slot2")))
        assert caught.value.category is ErrorCategory.BUDGET_EXHAUSTED
        assert w.service().get(ctx(), "travel") is None


def test_mixed_connections_refresh_with_only_retained_current_support(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        extra = ConnectionId("conn_retained")
        w.store.connections.register_connection(
            ctx(),
            Connection(
                connection_id=extra,
                owner_id=OWNER,
                provider="synthetic",
                provider_principal="fixture_principal",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        facts = FactService(w.store, w.clock)
        facts.apply(ctx(), w.delta("forgotten", value="private"))
        retained_ref = w.source("retained_connection", connection=extra)
        retained = facts.apply(
            ctx(),
            w.delta("retained_fact", value="public", expected_revision=1, evidence=(retained_ref,)),
        )
        w.service().publish(ctx(), w.request(connection_ids=(CID, extra)))
        w.store.connections.set_connection_state(
            ctx(), CID, ConnectionState.FORGOTTEN, w.clock.now()
        )
        page = w.service().refresh(ctx(), "travel")
        assert page is not None and page.fact_pins == (retained,)
        assert tuple(a.value for f in page.facts for a in f.assertions) == ("public",)
        assert page.source_event_ids == (retained_ref.source_event_id,)


def test_old_generation_source_is_omitted_before_page_serialization(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        w.store.connections.set_connection_state(ctx(), CID, ConnectionState.PAUSED, w.clock.now())
        w.store.connections.set_connection_state(ctx(), CID, ConnectionState.ACTIVE, w.clock.now())
        page = w.service().publish(ctx(), w.request())
        assert not page.fact_pins and not page.source_event_ids
        assert not page.facts[0].assertions and page.facts[0].truncated
        assert "north" not in page.markdown


def test_links_allow_cycles_without_recursive_hydration(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.service().publish(ctx(), w.request(page_id="first"))
        w.service().publish(ctx(), w.request(page_id="second", links=("first",)))
        page = w.service().publish(
            ctx(), w.request(page_id="first", links=("second",), expected_revision=1)
        )
        assert w.service().get(ctx(), "first") == page
        assert "[second](second.md)" in page.markdown
        assert "[first](first.md)" not in page.markdown


def test_display_keeps_distinct_brussels_dst_offsets_for_repeated_local_hour(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        w.clock.set_wall(datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
        page = w.service().publish(ctx(), w.request(valid_at=w.clock.now()))
        before = html.unescape(page.markdown)
        assert "2026-10-25T02:30:00.000000+02:00" in before
        assert "Europe/Brussels" in before
        w.clock.set_wall(datetime(2026, 10, 25, 1, 30, tzinfo=UTC))
        page = w.service().publish(ctx(), w.request(valid_at=w.clock.now(), expected_revision=1))
        after = html.unescape(page.markdown)
        assert "2026-10-25T02:30:00.000000+01:00" in after
        assert "2026-10-25T01:30:00.000000Z" in after


def test_get_admission_serializes_with_source_erase_without_stale_wal_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.memory import core_projection

    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        page = w.service().publish(ctx(), w.request())
        validated = Event()
        release_getter = Event()
        erase_attempted = Event()
        erase_acknowledged = Event()
        eraser_thread: list[int] = []
        admission_order: list[str] = []
        source_validation = core_projection._sources
        writer_lock = w.store.writer._lock

        class ObservedWriterLock:
            """Expose contention while retaining the writer's real mutex and semantics."""

            def __enter__(self) -> None:
                if eraser_thread and get_ident() == eraser_thread[0]:
                    if writer_lock.acquire(blocking=False):
                        return
                    # The real erase is now waiting for the local admission fence.
                    erase_attempted.set()
                writer_lock.acquire()

            def __exit__(self, *args: object) -> None:
                writer_lock.release()

        def pause_validated_getter(*args: Any, **kwargs: Any) -> Any:
            sources = source_validation(*args, **kwargs)
            validated.set()
            assert release_getter.wait(5), "getter release gate timed out"
            admission_order.append("page_admitted")
            return sources

        def erase() -> bool:
            eraser_thread.append(get_ident())
            erased = erase_event_body(w.store, ctx(), EventId("evt_first"))
            admission_order.append("erase_acknowledged")
            erase_acknowledged.set()
            # Without the getter fence, this signals only after erasure has committed.
            erase_attempted.set()
            return erased

        monkeypatch.setattr(w.store.writer, "_lock", ObservedWriterLock())
        monkeypatch.setattr(core_projection, "_sources", pause_validated_getter)
        with ThreadPoolExecutor(max_workers=2) as pool:
            getter = pool.submit(w.service().get, ctx(), "travel")
            assert validated.wait(5), "getter validation gate timed out"
            eraser = pool.submit(erase)
            try:
                assert erase_attempted.wait(5), "erase attempt gate timed out"
                assert not erase_acknowledged.is_set(), (
                    "erase acknowledged while an old page snapshot could still escape"
                )
            finally:
                release_getter.set()
            assert getter.result(timeout=5) == page
            assert eraser.result(timeout=5)
        assert admission_order == ["page_admitted", "erase_acknowledged"]
        assert w.service().get(ctx(), "travel") is None
        assert w.service().refresh(ctx(), "travel") is None


def test_erase_before_get_denies_page_without_republishing_payload(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        FactService(w.store, w.clock).apply(ctx(), w.delta())
        w.service().publish(ctx(), w.request())
        erase_event_body(w.store, ctx(), EventId("evt_first"))
        assert w.service().get(ctx(), "travel") is None
        with w.store.db.reader() as conn:
            row = conn.execute("SELECT state,page_json,revision FROM memory_pages").fetchone()
            assert tuple(row) == ("erased", None, 1)
