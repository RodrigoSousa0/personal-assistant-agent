"""The five experimental conditions as configuration (D8.4; plan 15 and 24.4).

A condition is data, never a code path. The runner reads a `ConditionConfig` and passes the same
steps everywhere; what differs between C0 and B0-B3 is only what the config lets a request
carry. Plan 24.4, frozen:

| component                        | C0     | B0 / B2 | B1 / B3 |
|----------------------------------|--------|---------|---------|
| trigger window, identity, ledger | same   | same    | same    |
| historical evidence retrieval    | denied | allowed | allowed |
| frozen learned profile           | denied | allowed | allowed |
| bitemporal fact projection       | denied | denied  | allowed |
| procedure                        | none   | B0 authored, B2 learned | B1 authored, B3 learned |

The first four rows follow from `ContextCondition.allows_history` and `allows_temporal`, which
the context builder itself enforces, so the config derives from them instead of restating them.
Only the procedure column is a table of its own, because no property of the enum carries it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from pa.core.models import ContextCondition


class ProcedureKind(StrEnum):
    NONE = "none"  # tool descriptions and shared safety instructions only
    AUTHORED = "authored"  # the fixed authored procedure
    LEARNED = "learned"  # the frozen validated learned procedure


_PROCEDURE: Mapping[ContextCondition, ProcedureKind] = {
    ContextCondition.C0: ProcedureKind.NONE,
    ContextCondition.B0: ProcedureKind.AUTHORED,
    ContextCondition.B1: ProcedureKind.AUTHORED,
    ContextCondition.B2: ProcedureKind.LEARNED,
    ContextCondition.B3: ProcedureKind.LEARNED,
}


@dataclass(frozen=True, slots=True)
class ConditionConfig:
    """What one condition lets a model stage's request carry."""

    condition: ContextCondition
    historical_retrieval: bool
    frozen_profile: bool
    temporal_projection: bool
    procedure: ProcedureKind


def config_for(condition: ContextCondition) -> ConditionConfig:
    return ConditionConfig(
        condition=condition,
        historical_retrieval=condition.allows_history,
        frozen_profile=condition.allows_history,
        temporal_projection=condition.allows_temporal,
        procedure=_PROCEDURE[condition],
    )


CONDITION_CONFIGS: Mapping[ContextCondition, ConditionConfig] = {
    condition: config_for(condition) for condition in ContextCondition
}


def procedure_ready(config: ConditionConfig) -> bool:
    """Whether the condition's treatment actually reaches the model today.

    The fixed authored procedure is the specialist's own role instructions, so it is applied.
    A learned procedure has no injection seam in `NextStepService` yet: B2 and B3 would run
    exactly as B0 and B1, and a contrast drawn from them would credit a treatment that was
    never given. Flip this when the seam exists."""
    return config.procedure is not ProcedureKind.LEARNED
