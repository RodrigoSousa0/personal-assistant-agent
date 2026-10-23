"""Shared retrieval/selection records keep evaluation inputs structurally separated."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pa.core import models
from pa.core.canonical import content_hash


def test_retrieval_and_selection_records_exist_once_in_core() -> None:
    for name in (
        "ContextCondition",
        "IndexStatus",
        "RetrievalQuery",
        "EvidenceExcerpt",
        "EvidenceSearchResult",
        "FrozenProfile",
        "FactQuery",
        "FactContext",
        "OperationalObligation",
        "ContextRequest",
        "ContextSelection",
    ):
        assert hasattr(models, name), f"missing canonical contract: {name}"


@pytest.mark.parametrize(
    "condition,history,temporal",
    [
        ("C0", False, False),
        ("B0", True, False),
        ("B1", True, True),
        ("B2", True, False),
        ("B3", True, True),
    ],
)
def test_condition_permissions(condition: str, history: bool, temporal: bool) -> None:
    value = models.ContextCondition(condition)
    assert value.allows_history is history
    assert value.allows_temporal is temporal


def test_retrieval_rejects_unscoped_duplicate_and_unbounded_input() -> None:
    common = {"cutoff": datetime(2026, 10, 23, tzinfo=UTC), "query": "synthetic"}
    for connections in ((), ("conn", "conn"), tuple(str(i) for i in range(9))):
        with pytest.raises(ValidationError):
            models.RetrievalQuery.model_validate(dict(common, connection_ids=connections))
    with pytest.raises(ValidationError):
        models.RetrievalQuery.model_validate(dict(common, connection_ids=("conn",), limit=9))


def test_profile_integrity_and_minimal_ledger_contract() -> None:
    text = "Synthetic preference: morning."
    profile = models.FrozenProfile.model_validate(
        dict(
            owner_id="synthetic_owner", revision="v1", content=text, content_hash=content_hash(text)
        )
    )
    assert profile.content == text
    with pytest.raises(ValidationError):
        models.FrozenProfile.model_validate(
            dict(
                owner_id="synthetic_owner",
                revision="v1",
                content="changed",
                content_hash=profile.content_hash,
            )
        )
    with pytest.raises(ValidationError):
        models.OperationalObligation.model_validate(
            {
                "obligation_id": "synthetic_obligation",
                "state": "active",
                "revision": 1,
                "title": "Answer smuggled into ledger",
            }
        )
