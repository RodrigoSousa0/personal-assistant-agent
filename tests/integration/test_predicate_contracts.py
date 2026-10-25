"""Production registry acceptance uses the real writer, source validation and history."""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.core.models import (
    EntityKind,
    EntityReference,
    FactAuthority,
    FactOperation,
    FactQueryStatus,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.memory.identity import IdentityService
from tests.integration.test_temporal_facts import T0, context, world


def test_unknown_and_policy_predicates_cannot_publish(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for name in ("not.registered", "style.permission", "preference.policy.enabled"):
            with pytest.raises(PaError) as error:
                w.service.apply(context(), w.delta(predicate=name))
            assert error.value.category is ErrorCategory.INVALID_INPUT
        with w.store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM fact_changes").fetchone()[0] == 0


def test_set_memberships_coexist_retract_one_and_preserve_known_history(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        identities = IdentityService(w.store, w.clock)
        person = identities.create_entity(context(), "Person", kind=EntityKind.PERSON)
        projects = [
            identities.create_entity(context(), name, kind=EntityKind.PROJECT)
            for name in ("Project A", "Project B")
        ]
        fields = {"subject_id": person.entity_id, "predicate": "project.membership"}
        first = w.service.apply(
            context(), w.delta(**fields, value=EntityReference(entity_id=projects[0].entity_id))
        )
        second = w.service.apply(
            context(),
            w.delta(
                **fields,
                mutation_key="second",
                value=EntityReference(entity_id=projects[1].entity_id),
                expected_revision=1,
            ),
        )
        known_before = w.clock.now()
        result = w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=known_before
        )
        assert result.status is FactQueryStatus.SUPPORTED
        assert {a.fact_id for a in result.assertions} == {first.fact_id, second.fact_id}
        from datetime import timedelta

        w.clock.advance(timedelta(hours=1))
        w.service.apply(
            context(),
            w.delta(
                **fields,
                mutation_key="retract",
                operation=FactOperation.RETRACT,
                value=None,
                supersedes=(first.fact_id,),
                expected_revision=2,
            ),
        )
        current = w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=w.clock.now()
        )
        earlier = w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=known_before
        )
        assert current.status is FactQueryStatus.SUPPORTED
        assert [a.fact_id for a in current.assertions] == [second.fact_id]
        assert len(earlier.assertions) == 2
        with pytest.raises(PaError):
            w.service.apply(
                context(),
                w.delta(
                    **fields,
                    mutation_key="cross_member",
                    value=EntityReference(entity_id=projects[0].entity_id),
                    supersedes=(second.fact_id,),
                    expected_revision=3,
                ),
            )


def test_scalar_contexts_do_not_conflict_but_competing_values_in_one_scope_do(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        ids = IdentityService(w.store, w.clock)
        contexts = [
            ids.create_entity(context(), name, kind=EntityKind.CONTEXT)
            for name in ("Trip A", "Trip B")
        ]
        for index, (entity, airport) in enumerate(zip(contexts, ("BRU", "LIS"), strict=True)):
            w.service.apply(
                context(),
                w.delta(
                    mutation_key=f"airport_{index}",
                    subject_id=entity.entity_id,
                    predicate="preference.travel.departure_airport",
                    value=airport,
                    authority=FactAuthority.OWNER,
                ),
            )
        for entity in contexts:
            assert (
                w.service.query(
                    context(),
                    entity.entity_id,
                    "preference.travel.departure_airport",
                    valid_at=T0,
                    known_at=w.clock.now(),
                ).status
                is FactQueryStatus.SUPPORTED
            )
        w.service.apply(
            context(),
            w.delta(
                mutation_key="conflict",
                subject_id=contexts[0].entity_id,
                predicate="preference.travel.departure_airport",
                value="AMS",
                authority=FactAuthority.OWNER,
                expected_revision=1,
            ),
        )
        assert (
            w.service.query(
                context(),
                contexts[0].entity_id,
                "preference.travel.departure_airport",
                valid_at=T0,
                known_at=w.clock.now(),
            ).status
            is FactQueryStatus.CONFLICT
        )


def test_wrong_kinds_authority_and_value_reject_without_partial_changes(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        for changes in (
            {"predicate": "project.membership", "value": EntityReference(entity_id=w.subject)},
            {"predicate": "calendar.busy", "value": "tomorrow"},
            {"predicate": "style.response", "value": "short", "authority": FactAuthority.SOURCE},
        ):
            with pytest.raises(PaError):
                w.service.apply(context(), w.delta(**changes))
        with w.store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM fact_changes").fetchone()[0] == 0


def test_legacy_set_named_rows_stay_uncertain_and_receipt_replay_is_unchanged(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        ids = IdentityService(w.store, w.clock)
        person = ids.create_entity(context(), "Person", kind=EntityKind.PERSON)
        project = ids.create_entity(context(), "Project", kind=EntityKind.PROJECT)
        delta = w.delta(
            subject_id=person.entity_id,
            predicate="project.membership",
            value=EntityReference(entity_id=project.entity_id),
        )
        receipt = w.service.apply(context(), delta)
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE fact_changes SET contract_version='legacy-v1'")
            before = tuple(
                conn.execute("SELECT payload_json,payload_hash FROM fact_changes").fetchone()
            )
        result = w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=w.clock.now()
        )
        assert result.status is FactQueryStatus.UNCERTAIN
        assert w.service.apply(context(), delta) == receipt
        with w.store.db.reader() as conn:
            assert (
                tuple(conn.execute("SELECT payload_json,payload_hash FROM fact_changes").fetchone())
                == before
            )
        erase_event_body(w.store, context(), w.ref.source_event_id)
        assert not w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=w.clock.now()
        ).assertions


def test_supported_nontraversable_reference_does_not_expand_context(tmp_path: Path) -> None:
    from pa.core.models import ContextCondition, FactQuery
    from tests.integration.test_context_builder import context as builder_context
    from tests.integration.test_context_builder import world as builder_world

    with builder_world(tmp_path) as w:
        target = IdentityService(w.store, w.clock).create_entity(builder_context(), "Target")
        w.assert_fact("opaque_reference", value=EntityReference(entity_id=target.entity_id))
        w.assert_fact(
            "target_location", subject_id=target.entity_id, predicate="location", value="north"
        )
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(FactQuery(subject_id=w.subject, predicate="destination"),),
                related_predicates=("location",),
            )
        )
        assert len(result.facts) == 1
        assert result.facts[0].status is FactQueryStatus.SUPPORTED


def test_unknown_contract_version_cannot_publish_a_supported_projection(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        receipt = w.service.apply(context(), w.delta())
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE fact_changes SET contract_version='future-v9'")
        result = w.query()
        assert result.status is FactQueryStatus.UNCERTAIN
        assert result.assertions == ()
        assert w.service.apply(context(), w.delta()) == receipt


@pytest.mark.parametrize("candidate", (False, True))
def test_only_supported_registered_membership_expands_one_hop(
    tmp_path: Path, candidate: bool
) -> None:
    from pa.core.models import ContextCondition, FactQuery
    from tests.integration.test_context_builder import context as builder_context
    from tests.integration.test_context_builder import world as builder_world

    with builder_world(tmp_path) as w:
        ids = IdentityService(w.store, w.clock)
        person = ids.create_entity(builder_context(), "Person", kind=EntityKind.PERSON)
        project = ids.create_entity(builder_context(), "Project", kind=EntityKind.PROJECT)
        loaded = ids.get_entity(builder_context(), person.entity_id)
        assert loaded is not None and loaded.kind is EntityKind.PERSON
        w.assert_fact(
            "membership",
            subject_id=person.entity_id,
            predicate="project.membership",
            value=EntityReference(entity_id=project.entity_id),
            authority=FactAuthority.CANDIDATE if candidate else FactAuthority.SOURCE,
        )
        w.assert_fact(
            "project_location", subject_id=project.entity_id, predicate="location", value="north"
        )
        result = w.build(
            w.request(
                ContextCondition.B1,
                fact_queries=(
                    FactQuery(subject_id=person.entity_id, predicate="project.membership"),
                ),
                related_predicates=("location",),
            )
        )
        assert len(result.facts) == (1 if candidate else 2)
        assert result.facts[0].status is (
            FactQueryStatus.UNCERTAIN if candidate else FactQueryStatus.SUPPORTED
        )
        if not candidate:
            assert result.facts[1].from_relation
            assert result.facts[1].subject_id == project.entity_id


def test_membership_rejects_wrong_object_kind_and_foreign_object(tmp_path: Path) -> None:
    from tests.integration.test_temporal_facts import OTHER

    with world(tmp_path) as w:
        ids = IdentityService(w.store, w.clock)
        person = ids.create_entity(context(), "Person", kind=EntityKind.PERSON)
        wrong = ids.create_entity(context(), "Wrong", kind=EntityKind.CONTEXT)
        foreign = ids.create_entity(context(OTHER), "Foreign", kind=EntityKind.PROJECT)
        for target in (wrong, foreign):
            with pytest.raises(PaError):
                w.service.apply(
                    context(),
                    w.delta(
                        subject_id=person.entity_id,
                        predicate="project.membership",
                        value=EntityReference(entity_id=target.entity_id),
                    ),
                )
        with w.store.db.reader() as conn:
            assert conn.execute("SELECT COUNT(*) FROM fact_changes").fetchone()[0] == 0


def test_legacy_set_retraction_cannot_hide_incomplete_semantics(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        ids = IdentityService(w.store, w.clock)
        person = ids.create_entity(context(), "Person", kind=EntityKind.PERSON)
        projects = [
            ids.create_entity(context(), name, kind=EntityKind.PROJECT) for name in ("One", "Two")
        ]
        first = w.service.apply(
            context(),
            w.delta(
                subject_id=person.entity_id,
                predicate="project.membership",
                value=EntityReference(entity_id=projects[0].entity_id),
            ),
        )
        second = w.service.apply(
            context(),
            w.delta(
                mutation_key="second",
                subject_id=person.entity_id,
                predicate="project.membership",
                value=EntityReference(entity_id=projects[1].entity_id),
                expected_revision=1,
            ),
        )
        retired = w.service.apply(
            context(),
            w.delta(
                mutation_key="retire",
                subject_id=person.entity_id,
                predicate="project.membership",
                operation=FactOperation.RETRACT,
                value=None,
                supersedes=(first.fact_id,),
                expected_revision=2,
            ),
        )
        with w.store.writer.transaction() as conn:
            conn.execute(
                "UPDATE fact_changes SET contract_version='legacy-v1' WHERE fact_id=?",
                (retired.fact_id,),
            )
        result = w.service.query(
            context(), person.entity_id, "project.membership", valid_at=T0, known_at=w.clock.now()
        )
        assert result.status is FactQueryStatus.UNCERTAIN
        assert [a.fact_id for a in result.assertions] == [second.fact_id]


def insert_legacy_delta(w, delta) -> str:
    """Seed the exact old publisher representation, without opening new admission."""
    from pa.core.canonical import canonical_json, payload_hash
    from pa.db.codec import to_text

    fact_id = "fact_legacy_fixture"
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO fact_slots VALUES (?,?,?,?,?) ON CONFLICT(owner_id,subject_id,predicate) "
            "DO UPDATE SET revision=excluded.revision,updated_at=excluded.updated_at",
            (
                context().owner_id,
                delta.subject_id,
                delta.predicate,
                delta.expected_revision + 1,
                to_text(w.clock.now()),
            ),
        )
        conn.execute(
            "INSERT INTO fact_changes (fact_id,owner_id,subject_id,predicate,revision,mutation_key,"
            "payload_hash,operation,observed_at,recorded_at,payload_json,contract_version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                fact_id,
                context().owner_id,
                delta.subject_id,
                delta.predicate,
                delta.expected_revision + 1,
                delta.mutation_key,
                payload_hash(delta),
                delta.operation.value,
                to_text(delta.observed_at),
                to_text(w.clock.now()),
                canonical_json(delta).decode("utf-8"),
                "legacy-v1",
            ),
        )
        for ref in delta.evidence:
            conn.execute(
                "INSERT INTO fact_supports VALUES (?,?,?)",
                (context().owner_id, fact_id, ref.source_event_id),
            )
        for target in delta.supersedes:
            conn.execute(
                "INSERT INTO fact_supersessions VALUES (?,?,?)",
                (context().owner_id, fact_id, target),
            )
    return fact_id


def test_unknown_legacy_predicate_keeps_receipt_and_uncertainty(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        delta = w.delta(predicate="legacy.unknown")
        fact_id = insert_legacy_delta(w, delta)
        result = w.service.query(
            context(), w.subject, delta.predicate, valid_at=T0, known_at=w.clock.now()
        )
        assert result.status is FactQueryStatus.UNCERTAIN
        assert w.service.apply(context(), delta).fact_id == fact_id
        assert result.assertions == ()


def test_legacy_source_style_retraction_suppresses_but_stays_uncertain(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        first = w.service.apply(
            context(), w.delta(predicate="style.response", authority=FactAuthority.OWNER)
        )
        retraction = w.delta(
            mutation_key="legacy_retract",
            predicate="style.response",
            operation=FactOperation.RETRACT,
            value=None,
            authority=FactAuthority.SOURCE,
            supersedes=(first.fact_id,),
            expected_revision=1,
        )
        insert_legacy_delta(w, retraction)
        result = w.service.query(
            context(), w.subject, "style.response", valid_at=T0, known_at=w.clock.now()
        )
        assert result.assertions == ()
        assert result.status is FactQueryStatus.UNCERTAIN
