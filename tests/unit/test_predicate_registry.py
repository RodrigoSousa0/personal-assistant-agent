"""Production contracts remain code-owned and independent of generic fixture declarations."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from pa.core.models import EntityKind, FactAuthority
from pa.core.results import PaError
from pa.memory.predicates import PRODUCTION_REGISTRY, PredicateRegistry, PredicateSpec


def test_registry_copies_input_and_prevents_mutation() -> None:
    table = {"one": PredicateSpec((str,))}
    registry = PredicateRegistry(table, feedback_families=False)
    table["two"] = PredicateSpec((str,))
    assert registry.get("two") is None
    with pytest.raises(TypeError):
        registry.specs["two"] = table["two"]  # type: ignore[index] - exercise immutable runtime mapping
    with pytest.raises(FrozenInstanceError):
        registry.feedback_families = True  # type: ignore[misc] - exercise frozen runtime record


def test_specialized_contract_precedes_owner_feedback_family() -> None:
    generic = PRODUCTION_REGISTRY.require("preference.reply")
    generic.validate(EntityKind.GENERIC, "short", FactAuthority.OWNER)
    with pytest.raises(PaError):
        generic.validate(EntityKind.GENERIC, "short", FactAuthority.SOURCE)
    specialized = PRODUCTION_REGISTRY.require("preference.travel.max_price")
    with pytest.raises(PaError):
        specialized.validate(EntityKind.GENERIC, "free text", FactAuthority.OWNER)


@pytest.mark.parametrize(
    "name", ("related", "slot0", "arbitrary", "style.permission", "style..reply")
)
def test_default_registry_does_not_admit_fixture_or_reserved_names(name: str) -> None:
    with pytest.raises(PaError):
        PRODUCTION_REGISTRY.require(name)
