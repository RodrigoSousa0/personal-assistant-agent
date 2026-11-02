"""D6.8 fix round: the order `ContextBuilder._fit` cuts a too-large selection in.

Before D6.8 it dropped candidates, then history newest first, then fact slots newest first. The
specialist's own staged search and read are named by ID (`history_exact_ids`) and are the newest
history, so that order cut the evidence the preparation is about first. Now evidence the request
pinned goes last. Without pins the order is exactly what it was.
"""

from __future__ import annotations

import pytest
from test_research_calendar import selection

from pa.agents import context_builder
from pa.agents.context_builder import ContextBuilder
from pa.core.canonical import canonical_json
from pa.core.ids import EntityId, EventId
from pa.core.models import (
    ContextSelection,
    EvidenceExcerpt,
    EvidenceRef,
    FactAssertion,
    FactAuthority,
    FactContext,
    FactQueryStatus,
    TimeWindow,
)
from pa.core.results import PaError


class Limit:
    def __init__(self, value: int) -> None:
        self.input_limit = value


def excerpt(base: EvidenceExcerpt, n: int) -> EvidenceExcerpt:
    ref = base.evidence.model_copy(update={"source_event_id": EventId(f"evt_h{n}")})
    return base.model_copy(update={"evidence": ref})


def fact(base: EvidenceRef, n: int) -> FactContext:
    assertion = FactAssertion(
        fact_id=f"fact_{n}",  # type: ignore[arg-type]  # reason: a synthetic ID
        owner_id=selection().owner_id,
        subject_id=EntityId("ent_1"),
        predicate=f"preference.travel.p{n}",
        value=str(n),
        effective=TimeWindow(start=base.observed_at, uncertain=False),
        authority=FactAuthority.OWNER,
        evidence=(base,),
        observed_at=base.observed_at,
        recorded_at=base.observed_at,
        revision=1,
    )
    return FactContext(
        subject_id=EntityId("ent_1"),
        predicate=assertion.predicate,
        status=FactQueryStatus.SUPPORTED,
        assertions=(assertion,),
    )


def full() -> ContextSelection:
    chosen = selection()
    trigger = chosen.trigger[0]
    return chosen.model_copy(
        update={
            "history": tuple(excerpt(trigger, n) for n in (1, 2, 3)),
            "facts": tuple(fact(trigger.evidence, n) for n in (1, 2)),
            "candidate_ids": (EventId("evt_h1"), EventId("evt_h2"), EventId("evt_h3")),
        }
    )


def fit(chosen: ContextSelection, limit: int, keep: frozenset[EventId]) -> ContextSelection:
    context_builder.TRIAGE_BUDGET = Limit(limit)  # type: ignore[assignment]  # reason: a stub
    return ContextBuilder._fit(chosen, keep)  # pyright: ignore[reportPrivateUsage]  # the unit under test


@pytest.fixture(autouse=True)
def restore_budget() -> object:
    original = context_builder.TRIAGE_BUDGET
    yield original
    context_builder.TRIAGE_BUDGET = original


def history_ids(chosen: ContextSelection) -> list[str]:
    return [e.evidence.source_event_id for e in chosen.history]


def size(chosen: ContextSelection) -> int:
    return len(canonical_json(chosen))


def cut_order(start: ContextSelection, keep: frozenset[EventId]) -> list[tuple[list[str], int]]:
    """The distinct states a shrinking limit passes through: (history IDs, fact slots)."""
    seen: list[tuple[list[str], int]] = []
    for limit in range(size(start), 0, -20):
        try:
            cut = fit(start, limit, keep)
        except PaError:
            break
        state = (history_ids(cut), len(cut.facts))
        if not seen or seen[-1] != state:
            seen.append(state)
    return seen


def test_without_pins_the_order_is_unchanged_history_newest_first_then_facts() -> None:
    assert cut_order(full(), frozenset()) == [
        (["evt_h1", "evt_h2", "evt_h3"], 2),
        (["evt_h1", "evt_h2"], 2),
        (["evt_h1"], 2),
        ([], 2),
        ([], 1),
        ([], 0),
    ]


def test_pinned_evidence_outlives_the_other_history_and_the_facts() -> None:
    keep = frozenset({EventId("evt_h3")})  # the newest: what the old order cut first
    assert cut_order(full(), keep) == [
        (["evt_h1", "evt_h2", "evt_h3"], 2),
        (["evt_h1", "evt_h3"], 2),
        (["evt_h3"], 2),
        (["evt_h3"], 1),
        (["evt_h3"], 0),
        ([], 0),  # the pinned entry only as the very last resort
    ]


def test_a_selection_that_fits_is_returned_whole() -> None:
    start = full()
    assert fit(start, size(start), frozenset({EventId("evt_h3")})) == start
