"""D4.2's shared records preserve uncertainty and reject malformed mutations."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pa.core import models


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
    assert hasattr(models, "FactDelta"), "missing shared memory contract: FactDelta"
    common = {
        "mutation_key": "synthetic_change",
        "subject_id": "entity_a",
        "predicate": "place",
        "effective": {"uncertain": False, "start": datetime(2026, 10, 23, tzinfo=UTC)},
        "observed_at": datetime(2026, 10, 23, tzinfo=UTC),
        "evidence": [],
        "expected_revision": 0,
    }
    with pytest.raises(ValidationError):
        models.FactDelta(**common, operation="retract", value=None)
    with pytest.raises(ValidationError):
        models.FactDelta(**common, operation="assert", value=1.25)


def test_fact_delta_requires_evidence_and_a_nonempty_definite_interval() -> None:
    assert hasattr(models, "FactDelta"), "missing shared memory contract: FactDelta"
    stamp = datetime(2026, 10, 23, tzinfo=UTC)
    common = {
        "mutation_key": "synthetic_change",
        "subject_id": "entity_a",
        "predicate": "place",
        "effective": {"uncertain": False, "start": stamp, "end": stamp},
        "observed_at": stamp,
        "evidence": [],
        "expected_revision": 0,
        "operation": "assert",
        "value": "synthetic room",
    }
    with pytest.raises(ValidationError):
        models.FactDelta(**common)
