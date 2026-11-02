"""Immutable, code-owned predicate meaning; models cannot extend this registry."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from pa.core.models import EntityKind, EntityReference, FactAuthority, FactValue, Money, TimeWindow
from pa.core.results import ErrorCategory, PaError

CONTRACT_VERSION = "predicates-v1"
LEGACY_VERSION = "legacy-v1"
_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){0,7}")
_RESERVED = frozenset(
    {
        "permission",
        "permissions",
        "policy",
        "policies",
        "capability",
        "capabilities",
        "approval",
        "approvals",
        "consent",
    }
)


class Cardinality(StrEnum):
    SCALAR = "scalar"
    SET = "set"


@dataclass(frozen=True)
class PredicateSpec:
    value_types: tuple[type, ...]
    subject_kinds: frozenset[EntityKind] = frozenset(EntityKind)
    object_kinds: frozenset[EntityKind] = frozenset()
    authorities: frozenset[FactAuthority] = frozenset(FactAuthority)
    cardinality: Cardinality = Cardinality.SCALAR
    traversable: bool = False
    constraint: str = ""

    def validate(
        self,
        subject: EntityKind,
        value: FactValue | None,
        authority: FactAuthority,
        target: EntityKind | None = None,
    ) -> None:
        if subject not in self.subject_kinds or authority not in self.authorities:
            raise PaError(ErrorCategory.INVALID_INPUT, "fact kind or authority violates predicate")
        if value is None:
            return  # retraction targets are validated by the canonical service
        if not isinstance(value, self.value_types):
            raise PaError(ErrorCategory.INVALID_INPUT, "fact value violates predicate type")
        if (
            isinstance(value, EntityReference)
            and self.object_kinds
            and target not in self.object_kinds
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "relation target kind violates predicate")
        if self.constraint == "stops" and value not in {"0", "1", "2", "3"}:
            raise PaError(ErrorCategory.INVALID_INPUT, "maximum stops is outside supported values")
        if self.constraint == "airport" and (
            not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value)
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "airport must be a three-letter code")


@dataclass(frozen=True)
class PredicateRegistry:
    specs: Mapping[str, PredicateSpec]
    feedback_families: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "specs", MappingProxyType(dict(self.specs)))

    def get(self, name: str) -> PredicateSpec | None:
        if len(name) > 100 or not _NAME.fullmatch(name):
            return None
        if set(re.findall(r"[a-z0-9]+", name)) & _RESERVED:
            return None
        if name in self.specs:
            return self.specs[name]
        if self.feedback_families and name.startswith(("preference.", "style.", "timing.")):
            return PredicateSpec((str,), authorities=frozenset({FactAuthority.OWNER}))
        return None

    def require(self, name: str) -> PredicateSpec:
        spec = self.get(name)
        if spec is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown or reserved predicate")
        return spec


_specs = {
    f"calendar.{name}": PredicateSpec((TimeWindow,))
    for name in ("available", "meeting", "busy", "appointment")
}
_specs.update(
    {
        f"obligation.{kind}.when": PredicateSpec((TimeWindow,))
        for kind in ("travel", "bill", "deadline", "meeting", "other")
    }
)
_specs.update(
    {
        # The destination and origin of one trip, an airport code looked up in code from a quote
        # that was verified word for word (D6.8). The text constraint keeps anything else out.
        "obligation.travel.destination": PredicateSpec((str,), constraint="airport"),
        "obligation.travel.origin": PredicateSpec((str,), constraint="airport"),
        "preference.travel.max_price": PredicateSpec((Money,)),
        "preference.travel.max_stops": PredicateSpec((str,), constraint="stops"),
        "preference.travel.departure_airport": PredicateSpec(
            (str,),
            subject_kinds=frozenset({EntityKind.CONTEXT}),
            authorities=frozenset({FactAuthority.OWNER}),
            constraint="airport",
        ),
        "project.membership": PredicateSpec(
            (EntityReference,),
            subject_kinds=frozenset({EntityKind.PERSON}),
            object_kinds=frozenset({EntityKind.PROJECT}),
            cardinality=Cardinality.SET,
            traversable=True,
        ),
        # Existing demonstration contracts stay scalar and cannot open relation expansion.
        "destination": PredicateSpec((str, Money, TimeWindow, EntityReference)),
        "location": PredicateSpec((str,)),
        "deadline.due": PredicateSpec((TimeWindow,)),
    }
)
PRODUCTION_REGISTRY = PredicateRegistry(_specs)
DEFAULT_REGISTRY = PRODUCTION_REGISTRY
