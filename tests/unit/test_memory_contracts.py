"""D4.2's shared records preserve uncertainty and reject malformed mutations."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pa.core import models


def delta(**changes: object) -> models.FactDelta:
    stamp = datetime(2026, 10, 23, tzinfo=UTC)
    data: dict[str, object] = {
        "mutation_key": "synthetic_change",
        "subject_id": "entity_a",
        "predicate": "place",
        "operation": "assert",
        "value": "synthetic room",
        "authority": "source",
        "effective": {"uncertain": False, "start": stamp},
        "observed_at": stamp,
        "evidence": [
            {
                "source_event_id": "event_a",
                "revision": "r1",
                "provider_id": "message_a",
                "span_start": 0,
                "span_end": 4,
                "observed_at": stamp,
            }
        ],
        "expected_revision": 0,
    }
    return models.FactDelta.model_validate(data | changes)


def test_memory_records_are_shared_core_contracts() -> None:
    for name in (
        "Entity",
        "EntityReference",
        "FactDelta",
        "FactAssertion",
        "FactReceipt",
        "FactOperation",
        "FactAuthority",
        "FactQueryResult",
        "FactQueryStatus",
    ):
        assert hasattr(models, name), f"missing shared memory contract: {name}"


def test_fact_delta_rejects_empty_retraction_and_float_value() -> None:
    with pytest.raises(ValidationError):
        delta(operation="retract", value=None)
    with pytest.raises(ValidationError):
        delta(value=1.25)


def test_fact_delta_requires_evidence_and_a_nonempty_definite_interval() -> None:
    stamp = datetime(2026, 10, 23, tzinfo=UTC)
    with pytest.raises(ValidationError):
        delta(evidence=[])
    with pytest.raises(ValidationError):
        delta(effective={"uncertain": False, "start": stamp, "end": stamp})


@pytest.mark.parametrize(
    "value",
    [
        "synthetic room",
        {"amount_minor": 125, "currency": "EUR"},
        {"uncertain": True, "label": "next meeting"},
        {"entity_id": "entity_b"},
    ],
)
def test_fact_values_roundtrip_without_losing_type_or_uncertainty(value: object) -> None:
    change = delta(value=value)
    restored = models.FactDelta.model_validate_json(change.model_dump_json())
    assert restored == change
    assert restored.value == change.value


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_revision": True},
        {"expected_revision": -1},
        {"owner_id": "foreign"},
        {"authority": "candidate", "supersedes": ["fact_a"]},
        {"supersedes": ["fact_a", "fact_a"]},
        {"effective": {"uncertain": False}},
        {"observed_at": "2026-10-23T00:00:00"},
        {"observed_at": "2026-10-22T00:00:00Z"},
    ],
)
def test_invalid_fact_commands_cannot_reinterpret_authority_or_time(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        delta(**changes)
