"""Reciprocal Rank Fusion over ranked ID lists (AD-26), a pure function.

Each list ranks items best first. An item's fused score is the sum over the lists that contain it
of `1 / (k + rank)`, with ranks counted from 1 (Cormack et al., 2009; `k=60` is the usual value).
Scores are summed as exact fractions, so equal scores tie exactly instead of by float noise, and
ties go to the item with the best single rank, then to the one seen first.

Exact-ID hits (an identifier the caller already knows is wanted, for example a cited event) are
protected: they come first, in the order given, whatever the rankings say. They still get their
fused score, which is 0 if no list contains them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from pa.core.results import ErrorCategory, PaError

DEFAULT_K = 60


@dataclass(frozen=True, slots=True)
class Fused:
    item_id: str
    score: float
    exact: bool


def rrf(
    rankings: Sequence[Sequence[str]],
    k: int = DEFAULT_K,
    *,
    exact_ids: Sequence[str] = (),
) -> tuple[Fused, ...]:
    """Fuse ranked lists into one list, best first. A repeated ID in one list counts once, at its
    first (best) position."""
    if type(k) is not int or k < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "rrf k must be a positive integer")
    scores: dict[str, Fraction] = {}
    first_seen: dict[str, tuple[int, int]] = {}
    best: dict[str, tuple[int, int]] = {}
    for list_index, ranking in enumerate(rankings):
        seen: set[str] = set()
        rank = 0
        for item in ranking:
            if item in seen:
                continue
            seen.add(item)
            rank += 1
            scores[item] = scores.get(item, Fraction(0)) + Fraction(1, k + rank)
            first_seen.setdefault(item, (list_index, rank))
            best[item] = min(best.get(item, (rank, list_index)), (rank, list_index))
    exact = tuple(dict.fromkeys(exact_ids))
    for item in exact:
        scores.setdefault(item, Fraction(0))
    protected = set(exact)
    rest = sorted(
        (item for item in scores if item not in protected),
        key=lambda item: (-scores[item], best[item], first_seen[item]),
    )
    return tuple(Fused(item, float(scores[item]), item in protected) for item in (*exact, *rest))
