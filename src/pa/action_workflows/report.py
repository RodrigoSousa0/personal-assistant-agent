"""The result type every idle pass returns (apart, so the passes and `idle.py` do not cycle)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PassReport:
    """What one pass did: rows it settled, model calls it spent, and whether the model was
    unavailable (the step then waits longer)."""

    count: int = 0
    model_calls: int = 0
    unavailable: bool = False
