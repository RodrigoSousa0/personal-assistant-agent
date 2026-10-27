"""Bitemporal persistence and safety tests use only synthetic sources and the real writer."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, FactId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EntityReference,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQueryResult,
    FactQueryStatus,
    FactReceipt,
    Money,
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

if TYPE_CHECKING:
    from pa.memory.facts import FactService

T0 = datetime(2026, 10, 23, 10, tzinfo=UTC)
HOUR = timedelta(hours=1)
OWNER = OwnerId("owner_a")
OTHER = OwnerId("owner_b")
CID = ConnectionId("conn_a")


def context(owner: OwnerId = OWNER, channel: TrustedChannel = TrustedChannel.CLI) -> TrustedContext:
    return issue_trusted_context(owner, channel, RuntimeMode.FIXTURE)


@dataclass
class World:
    store: Store
    clock: VirtualClock
    service: FactService
    subject: EntityId
    other_subject: EntityId
    ref: EvidenceRef = field(init=False)

    def source(
        self,
        key: str,
        *,
        observed: datetime = T0,
        owner: OwnerId = OWNER,
        generation: int = 1,
        connection_id: ConnectionId | None = None,
    ) -> EvidenceRef:
        body = f"Synthetic fact evidence for {key}"
        event = SourceEvent(
            event_id=EventId(f"evt_{key}"),
            owner_id=owner,
            connection_id=connection_id or (CID if owner == OWNER else ConnectionId("conn_b")),
            connection_generation=generation,
            provider_id=f"message_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="principal_a",
            resource_id="synthetic_chat",
            author_handle="handle_a",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=observed,
                zone="Europe/Brussels",
            ),
            observed_at=observed,
            content_hash=content_hash(body),
        )
        self.store.events.record_source_event(context(owner), event, body)
        return EvidenceRef(
            source_event_id=event.event_id,
            provider_id=event.provider_id,
            revision=event.revision,
            observed_at=observed,
            span_start=0,
            span_end=9,
        )

    def delta(self, **changes: Any) -> FactDelta:
        fields: dict[str, Any] = {
            "mutation_key": "first",
            "subject_id": self.subject,
            "predicate": "destination",
            "operation": FactOperation.ASSERT,
            "value": "north",
            "effective": TimeWindow(start=T0, uncertain=False),
            "observed_at": T0,
            "evidence": (self.ref,),
            "authority": FactAuthority.SOURCE,
            "expected_revision": 0,
        }
        fields.update(changes)
        return FactDelta(**fields)

    def query(self, valid: datetime = T0, known: datetime | None = None) -> FactQueryResult:
        return self.service.query(
            context(),
            self.subject,
            "destination",
            valid_at=valid,
            known_at=known or self.clock.now(),
        )


@contextmanager
def world(tmp_path: Path) -> Iterator[World]:
    from pa.memory.facts import FactService
    from pa.memory.identity import IdentityService

    with open_store(tmp_path / "facts.db") as store:
        clock = VirtualClock(T0 + HOUR)
        for owner, cid in ((OWNER, CID), (OTHER, ConnectionId("conn_b"))):
            store.connections.register_connection(
                context(owner),
                Connection(
                    connection_id=cid,
                    owner_id=owner,
                    provider="synthetic",
                    provider_principal="principal_a",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                T0,
            )
        identity = IdentityService(store, clock)
        subject = identity.create_entity(context(), "Synthetic Person").entity_id
        other = identity.create_entity(context(OTHER), "Synthetic Person").entity_id
        instance = World(store, clock, FactService(store, clock), subject, other)
        instance.ref = instance.source("first")
        yield instance


def values(result: FactQueryResult) -> tuple[object, ...]:
    return tuple(item.value for item in result.assertions)


def test_fact_publication_joins_and_rolls_back_with_callers_transaction(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        with (
            pytest.raises(RuntimeError, match="synthetic rollback"),
            w.store.writer.transaction() as conn,
        ):
            w.service.apply_in(conn, context(), w.delta())
            assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 1
            raise RuntimeError("synthetic rollback")
        assert w.query().status is FactQueryStatus.MISSING
        assert w.service.apply(context(), w.delta()).revision == 1


def test_scoped_context_rejects_oversized_fact_before_payload_hydration(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta(value="synthetic" * 5000))
        with pytest.raises(PaError) as exc:
            w.service.query(
                context(),
                w.subject,
                "destination",
                valid_at=T0,
                known_at=w.clock.now(),
                connection_ids=(CID,),
            )
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_supported_fact_persists_across_restart_and_recorded_cutoff(tmp_path: Path) -> None:
    from pa.memory.facts import FactService

    with world(tmp_path) as w:
        assert w.query().status is FactQueryStatus.MISSING
        receipt = w.service.apply(context(), w.delta())
        assert receipt.revision == 1
        assert w.query(known=T0).status is FactQueryStatus.MISSING
        result = w.query()
        assert result.status is FactQueryStatus.SUPPORTED
        assert values(result) == ("north",)
        assert result.assertions[0].observed_at == T0
        assert result.assertions[0].recorded_at == T0 + HOUR
        subject = w.subject
    with open_store(tmp_path / "facts.db") as store:
        result = FactService(store, VirtualClock(T0 + 2 * HOUR)).query(
            context(), subject, "destination", valid_at=T0, known_at=T0 + HOUR
        )
        assert result.status is FactQueryStatus.SUPPORTED
        assert result.assertions[0].fact_id == receipt.fact_id


def test_retroactive_partial_correction_preserves_then_and_outside_interval(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        correction = w.source("correction", observed=T0 + HOUR)
        w.clock.set_wall(T0 + 2 * HOUR)
        w.service.apply(
            context(),
            w.delta(
                mutation_key="correction",
                value="south",
                expected_revision=1,
                supersedes=(first.fact_id,),
                effective=TimeWindow(start=T0, end=T0 + HOUR, uncertain=False),
                evidence=(correction,),
                observed_at=T0 + HOUR,
            ),
        )
        assert values(w.query(known=T0 + HOUR)) == ("north",)
        assert w.query(known=T0 + HOUR).revision == 1
        assert values(w.query()) == ("south",)
        assert w.query().revision == 2
        assert values(w.query(valid=T0 + HOUR)) == ("north",)
        assert values(w.query(valid=T0 - HOUR)) == ()


def test_late_contradiction_never_wins_by_arrival_and_identical_support_coexists(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta())
        w.clock.set_wall(T0 + 2 * HOUR)
        w.service.apply(context(), w.delta(mutation_key="same", expected_revision=1))
        assert w.query().status is FactQueryStatus.SUPPORTED
        assert values(w.query()) == ("north", "north")
        w.service.apply(context(), w.delta(mutation_key="late", value="south", expected_revision=2))
        assert w.query().status is FactQueryStatus.CONFLICT
        assert set(values(w.query())) == {"north", "south"}


def test_retraction_is_half_open_and_only_suppresses_named_assertion(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        w.clock.set_wall(T0 + 2 * HOUR)
        w.service.apply(
            context(),
            w.delta(
                mutation_key="retract",
                operation=FactOperation.RETRACT,
                value=None,
                supersedes=(first.fact_id,),
                expected_revision=1,
                effective=TimeWindow(start=T0, end=T0 + HOUR, uncertain=False),
            ),
        )
        assert w.query().status is FactQueryStatus.MISSING
        assert values(w.query(known=T0 + HOUR)) == ("north",)
        assert values(w.query(valid=T0 + HOUR)) == ("north",)


def test_idempotency_is_complete_delta_hash_and_receipt_survives_erasure(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        delta = w.delta()
        first = w.service.apply(context(), delta)
        assert w.service.apply(context(), delta) == first
        for changed in (
            w.delta(value="south"),
            w.delta(expected_revision=1),
            w.delta(predicate="another"),
        ):
            with pytest.raises(PaError) as exc:
                w.service.apply(context(), changed)
            assert exc.value.category is ErrorCategory.INVALID_INPUT
        erase_event_body(w.store, context(), w.ref.source_event_id)
        assert w.service.apply(context(), delta) == first
        assert values(w.query()) == ()
        with w.store.db.reader() as db:
            row = db.execute("SELECT payload_json, erased FROM fact_changes").fetchone()
            assert tuple(row) == (None, 1)


def test_slot_cas_concurrent_writers_and_failure_roll_back(tmp_path: Path) -> None:
    with world(tmp_path) as w:

        def publish(key: str) -> FactReceipt | ErrorCategory:
            try:
                return w.service.apply(context(), w.delta(mutation_key=key))
            except PaError as error:
                return error.category

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(publish, ("race_a", "race_b")))
        assert sum(isinstance(result, FactReceipt) for result in outcomes) == 1
        assert ErrorCategory.STALE_REVISION in outcomes
        with w.store.writer.transaction() as db:
            db.execute(
                "CREATE TRIGGER fail_fact_support BEFORE INSERT ON fact_supports "
                "BEGIN SELECT RAISE(ABORT, 'synthetic insertion failure'); END"
            )
        with pytest.raises(sqlite3.IntegrityError):
            w.service.apply(context(), w.delta(mutation_key="rolled_back", expected_revision=1))
        with w.store.db.reader() as db:
            assert db.execute("SELECT revision FROM fact_slots").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM fact_changes").fetchone()[0] == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"revision": "forged"},
        {"provider_id": "forged"},
        {"observed_at": T0 - HOUR},
        {"span_end": 10000},
    ],
)
def test_forged_support_fails_without_publishing(tmp_path: Path, fields: dict[str, Any]) -> None:
    with world(tmp_path) as w:
        forged = w.ref.model_copy(update=fields)
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(evidence=(forged,)))
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        assert w.query().revision == 0


def test_foreign_erased_missing_or_missing_body_support_is_unavailable(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        foreign = w.source("foreign", owner=OTHER)
        missing = w.ref.model_copy(update={"source_event_id": EventId("evt_absent")})
        erased = w.source("erased")
        erase_event_body(w.store, context(), erased.source_event_id)
        no_body = w.source("no_body")
        with w.store.writer.transaction() as db:
            db.execute(
                "DELETE FROM source_bodies WHERE owner_id=? AND content_hash="
                "(SELECT content_hash FROM source_events WHERE event_id=?)",
                (OWNER, no_body.source_event_id),
            )
        for ref in (foreign, missing, erased, no_body):
            with pytest.raises(PaError) as exc:
                w.service.apply(context(), w.delta(evidence=(ref,)))
            assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        assert w.query().revision == 0


def test_observed_max_future_and_backwards_record_clock_are_rejected(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(observed_at=T0 + HOUR))
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        future = w.source("future", observed=T0 + 2 * HOUR)
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(observed_at=T0 + 2 * HOUR, evidence=(future,)))
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        w.service.apply(context(), w.delta())
        w.clock.set_wall(T0)
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(mutation_key="clock_back", expected_revision=1))
        assert exc.value.category is ErrorCategory.STALE_REVISION


def test_worker_can_apply_source_but_cannot_claim_owner_authority(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        worker = context(channel=TrustedChannel.WORKER)
        with pytest.raises(PaError) as exc:
            w.service.apply(worker, w.delta(authority=FactAuthority.OWNER))
        assert exc.value.category is ErrorCategory.PERMISSION_DENIED
        w.service.apply(worker, w.delta())
        assert w.query().status is FactQueryStatus.SUPPORTED


def test_candidate_and_uncertain_value_timing_remain_uncertain(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta(authority=FactAuthority.CANDIDATE))
        assert w.query().status is FactQueryStatus.UNCERTAIN
        w.service.apply(context(), w.delta(mutation_key="supported", expected_revision=1))
        assert w.query().status is FactQueryStatus.UNCERTAIN
        w.service.apply(
            context(),
            w.delta(
                mutation_key="uncertain_time",
                expected_revision=2,
                effective=TimeWindow(label="later", uncertain=True),
            ),
        )
        assert w.query().status is FactQueryStatus.UNCERTAIN
        result = w.service.query(
            context(OTHER), w.subject, "destination", valid_at=T0, known_at=w.clock.now()
        )
        assert result.status is FactQueryStatus.MISSING
        assert result.revision == 0


@pytest.mark.parametrize(
    "value",
    [
        TimeWindow(label="later", uncertain=True),
        TimeWindow(start_day=date(2026, 10, 25), uncertain=False),
    ],
)
def test_unknown_time_value_is_uncertain_even_with_definite_effective_interval(
    tmp_path: Path, value: TimeWindow
) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta(value=value))
        assert w.query().status is FactQueryStatus.UNCERTAIN


def test_relation_values_and_targets_cannot_cross_owner_or_slot(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for changes in (
            {"subject_id": w.other_subject},
            {"value": EntityReference(entity_id=w.other_subject)},
            {"value": EntityReference(entity_id=EntityId("entity_absent"))},
        ):
            with pytest.raises(PaError) as exc:
                w.service.apply(context(), w.delta(**changes))
            assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        valid = w.service.apply(context(), w.delta(value=EntityReference(entity_id=w.subject)))
        assert values(w.query()) == (EntityReference(entity_id=w.subject),)
        for changes in (
            {"predicate": "another", "expected_revision": 0},
            {"subject_id": w.other_subject, "expected_revision": 0},
        ):
            with pytest.raises(PaError):
                w.service.apply(
                    context(),
                    w.delta(mutation_key="bad_target", supersedes=(valid.fact_id,), **changes),
                )
        foreign = w.service.apply(
            context(OTHER),
            w.delta(
                mutation_key="foreign",
                subject_id=w.other_subject,
                evidence=(w.source("foreign_target", owner=OTHER),),
            ),
        )
        with pytest.raises(PaError) as exc:
            w.service.apply(
                context(),
                w.delta(
                    mutation_key="cross_owner", expected_revision=1, supersedes=(foreign.fact_id,)
                ),
            )
        assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_retraction_cannot_be_a_target_and_missing_target_cannot_publish(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        retract = w.service.apply(
            context(),
            w.delta(
                mutation_key="retract",
                operation=FactOperation.RETRACT,
                value=None,
                expected_revision=1,
                supersedes=(first.fact_id,),
            ),
        )
        with pytest.raises(PaError) as exc:
            w.service.apply(
                context(),
                w.delta(
                    mutation_key="bad_retarget", expected_revision=2, supersedes=(retract.fact_id,)
                ),
            )
        assert exc.value.category is ErrorCategory.INVALID_INPUT
        with pytest.raises(PaError) as exc:
            w.service.apply(
                context(),
                w.delta(
                    mutation_key="absent_target",
                    expected_revision=2,
                    supersedes=(FactId("fact_absent"),),
                ),
            )
        assert exc.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_paused_generation_principal_fence_and_retained_history(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta())
        w.store.connections.set_connection_state(
            context(), CID, ConnectionState.PAUSED, w.clock.now()
        )
        result = w.query()
        assert result.status is FactQueryStatus.UNCERTAIN
        assert values(result) == ("north",)
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(mutation_key="paused", expected_revision=1))
        assert exc.value.category is ErrorCategory.STALE_REVISION
        w.store.connections.set_connection_state(
            context(), CID, ConnectionState.ACTIVE, w.clock.now()
        )
        with pytest.raises(PaError) as exc:
            w.service.apply(context(), w.delta(mutation_key="old_generation", expected_revision=1))
        assert exc.value.category is ErrorCategory.STALE_REVISION
        current = w.source("current", generation=3)
        with w.store.writer.transaction() as db:
            db.execute(
                "UPDATE connections SET provider_principal='changed' WHERE connection_id=?", (CID,)
            )
        with pytest.raises(PaError) as exc:
            w.service.apply(
                context(),
                w.delta(mutation_key="principal", evidence=(current,), expected_revision=1),
            )
        assert exc.value.category is ErrorCategory.STALE_REVISION


def test_erasing_correction_never_resurrects_target_and_independent_fact_survives(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        correction = w.source("correction")
        independent = w.source("independent")
        w.clock.set_wall(T0 + 2 * HOUR)
        w.service.apply(
            context(),
            w.delta(
                mutation_key="correction",
                value="south",
                expected_revision=1,
                supersedes=(first.fact_id,),
                effective=TimeWindow(start=T0, end=T0 + HOUR, uncertain=False),
                evidence=(correction,),
            ),
        )
        w.service.apply(
            context(),
            w.delta(
                mutation_key="independent",
                value="east",
                expected_revision=2,
                evidence=(independent,),
            ),
        )
        erase_event_body(w.store, context(), correction.source_event_id)
        assert w.query().status is FactQueryStatus.UNCERTAIN
        assert values(w.query()) == ("east",)
        assert values(w.query(valid=T0 + 5 * HOUR)) == ("east",)
        assert values(w.query(known=T0 + HOUR)) == ("north",)
        with w.store.db.reader() as db:
            row = db.execute(
                "SELECT payload_json FROM fact_changes WHERE mutation_key='correction'"
            ).fetchone()
            assert row[0] is None
            assert db.execute("SELECT COUNT(*) FROM fact_supersessions").fetchone()[0] == 1


def test_multisource_erasure_purges_payload_without_losing_safe_receipt(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        second = w.source("second")
        delta = w.delta(evidence=(w.ref, second))
        receipt = w.service.apply(context(), delta)
        erase_event_body(w.store, context(), second.source_event_id)
        assert values(w.query()) == ()
        assert w.service.apply(context(), delta) == receipt


def test_erasing_prior_support_keeps_independently_retained_correction(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        correction = w.source("correction")
        w.service.apply(
            context(),
            w.delta(
                mutation_key="correction",
                value="south",
                expected_revision=1,
                supersedes=(first.fact_id,),
                evidence=(correction,),
            ),
        )
        erase_event_body(w.store, context(), w.ref.source_event_id)
        assert w.query().status is FactQueryStatus.SUPPORTED
        assert values(w.query()) == ("south",)


@pytest.mark.parametrize("state", [ConnectionState.REVOKED, ConnectionState.FORGOTTEN])
def test_revoked_and_forgotten_support_cannot_expose_historical_payload(
    tmp_path: Path, state: ConnectionState
) -> None:
    with world(tmp_path) as w:
        w.service.apply(context(), w.delta())
        w.store.connections.set_connection_state(context(), CID, state, w.clock.now())
        result = w.query()
        assert result.status is FactQueryStatus.UNCERTAIN
        assert result.assertions == ()


def test_uncertain_supersession_abstains_without_selecting_prior_as_supported(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta())
        w.service.apply(
            context(),
            w.delta(
                mutation_key="uncertain_correction",
                value="south",
                expected_revision=1,
                supersedes=(first.fact_id,),
                effective=TimeWindow(label="unclear", uncertain=True),
            ),
        )
        assert w.query().status is FactQueryStatus.UNCERTAIN


def test_confirmed_correction_can_replace_a_candidate_without_lingering_uncertainty(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(context(), w.delta(authority=FactAuthority.CANDIDATE))
        w.service.apply(
            context(),
            w.delta(
                mutation_key="confirmed_correction",
                value="south",
                expected_revision=1,
                supersedes=(first.fact_id,),
            ),
        )
        assert w.query().status is FactQueryStatus.SUPPORTED
        assert values(w.query()) == ("south",)


def test_typed_money_date_window_and_query_limit_are_preserved(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        money = Money(amount_minor=1250, currency="EUR")
        w.service.apply(
            context(),
            w.delta(
                value=money,
                effective=TimeWindow(
                    start_day=date(2026, 10, 25),
                    end_day=date(2026, 10, 26),
                    zone="Europe/Brussels",
                    uncertain=False,
                ),
            ),
        )
        assert (
            w.query(valid=datetime(2026, 10, 24, 22, tzinfo=UTC)).status
            is FactQueryStatus.SUPPORTED
        )
        assert values(w.query(valid=datetime(2026, 10, 25, 1, 30, tzinfo=UTC))) == (money,)
        assert (
            w.query(valid=datetime(2026, 10, 25, 23, tzinfo=UTC)).status is FactQueryStatus.MISSING
        )
        for n in range(1, 257):
            w.service.apply(context(), w.delta(mutation_key=f"bounded_{n}", expected_revision=n))
        with pytest.raises(PaError) as exc:
            w.query()
        assert exc.value.category is ErrorCategory.BUDGET_EXHAUSTED


def test_naive_query_cutoffs_are_typed_invalid_input(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        naive = T0.replace(tzinfo=None)
        for valid_at, known_at in ((naive, T0), (T0, naive)):
            with pytest.raises(PaError) as exc:
                w.service.query(
                    context(), w.subject, "destination", valid_at=valid_at, known_at=known_at
                )
            assert exc.value.category is ErrorCategory.INVALID_INPUT


def test_forget_purges_memory_before_reactivation_without_affecting_other_owner(
    tmp_path: Path,
) -> None:
    from pa.memory.identity import IdentityService

    with world(tmp_path) as w:
        identity = IdentityService(w.store, w.clock)
        identity.confirm_alias(context(), w.subject, CID, "handle_a", w.ref)
        first = w.delta()
        receipt = w.service.apply(context(), first)
        spare = ConnectionId("conn_spare")
        w.store.connections.register_connection(
            context(),
            Connection(
                connection_id=spare,
                owner_id=OWNER,
                provider="synthetic",
                provider_principal="principal_a",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        spare_ref = w.source("spare", connection_id=spare)
        mixed = w.service.apply(
            context(),
            w.delta(
                mutation_key="mixed",
                value="south",
                expected_revision=1,
                evidence=(w.ref, spare_ref),
                supersedes=(receipt.fact_id,),
            ),
        )
        w.service.apply(
            context(),
            w.delta(
                mutation_key="independent",
                value="east",
                expected_revision=2,
                evidence=(spare_ref,),
            ),
        )
        other_ref = w.source("other_owner", owner=OTHER)
        w.service.apply(
            context(OTHER),
            w.delta(
                mutation_key="other",
                subject_id=w.other_subject,
                evidence=(other_ref,),
            ),
        )
        w.store.connections.set_connection_state(
            context(), CID, ConnectionState.FORGOTTEN, w.clock.now()
        )
        with w.store.db.reader() as conn:
            row = conn.execute(
                "SELECT payload_json, erased FROM fact_changes WHERE fact_id=?",
                (receipt.fact_id,),
            ).fetchone()
            assert tuple(row) == (None, 1), "forget must purge retained memory payloads"
            assert tuple(
                conn.execute(
                    "SELECT payload_json, erased FROM fact_changes WHERE fact_id=?",
                    (mixed.fact_id,),
                ).fetchone()
            ) == (None, 1)
            assert (
                conn.execute(
                    "SELECT target_fact_id FROM fact_supersessions WHERE fact_id=?",
                    (mixed.fact_id,),
                ).fetchone()[0]
                == receipt.fact_id
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM identity_aliases WHERE owner_id=?", (OWNER,)
                ).fetchone()[0]
                == 0
            )
        with pytest.raises(PaError) as refused:  # forgotten is terminal (D2.9)
            w.store.connections.set_connection_state(
                context(), CID, ConnectionState.ACTIVE, w.clock.now()
            )
        assert refused.value.category is ErrorCategory.PERMISSION_DENIED
        # Memory must still never resurrect data from a database reactivated in SQL.
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE connections SET state='active', generation=generation+1"
                " WHERE connection_id=?",
                (CID,),
            )
        assert values(w.query()) == ("east",)
        assert identity.resolve_handle(context(), CID, "handle_a") is None
        assert w.service.apply(context(), first) == receipt
        result = w.service.query(
            context(OTHER), w.other_subject, "destination", valid_at=T0, known_at=w.clock.now()
        )
        assert values(result) == ("north",)
    from pa.memory.facts import FactService

    with open_store(tmp_path / "facts.db") as reopened:
        result = FactService(reopened, w.clock).query(
            context(), w.subject, "destination", valid_at=T0, known_at=w.clock.now()
        )
        assert values(result) == ("east",)
