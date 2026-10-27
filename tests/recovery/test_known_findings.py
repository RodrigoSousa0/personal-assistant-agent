"""T1: gaps the simulation found in the code under test, pinned as strict expected failures.

Nothing here is fixed by the T1 slice (tests only). Each test states what the plan promises and
fails today; `xfail(strict=True)` turns it red the day the code changes, so the fix removes the
marker in the same commit. The shrunk step list is the reproduction. The set-up is a fixture, so
only the final assertion can be the expected failure: a broken set-up is an error, not an xfail.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.recovery.sim_support import Sim, Step
from tests.recovery.test_invariants import adds, retracted_idents, scalar


def _staged_with(sim: Sim, token: str) -> int:
    return scalar(sim, "SELECT COUNT(*) FROM sync_staged_events WHERE body LIKE ?", f"%{token}%")


@pytest.fixture
def breaker_stopped_sim(tmp_path: Path, sim_template: Path) -> Iterator[Sim]:
    """Eight stored objects, then five conflicting rewrites among 14 healthy edits: the breaker
    stops the publication and the batch stays COMPLETE with its text staged."""
    sim = Sim(tmp_path / "staged", sim_template)
    sim.run_steps(
        [
            *adds("o0", "o1", "o2", "o3", "o4", "o5", "o6", "o7"),
            Step("run"),
            *[Step("poison", f"o{n}") for n in range(5)],
            *[Step("edit", f"o{5 + n % 3}") for n in range(14)],
            Step("run"),
        ]
    )
    assert scalar(sim, "SELECT COUNT(*) FROM sync_batches WHERE state = 'complete'") == 1
    yield sim
    sim.close()


@pytest.fixture
def crossed_deletes_sim(tmp_path: Path, sim_template: Path) -> Iterator[Sim]:
    """[delete by alice, delete by bob, message by alice] delivered in that order."""
    sim = Sim(tmp_path / "deletes", sim_template)
    sim.run_steps(
        [
            Step("add", "o0", "alice"),
            Step("delete", "o0", "author"),
            Step("delete", "o0", "other"),
            Step("deliver", arg="rotate"),
            Step("run"),
            Step("index"),
        ]
    )
    assert scalar(sim, "SELECT COUNT(*) FROM source_events WHERE event_kind = 'delete'") == 2
    yield sim
    sim.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FINDING 1 (seed 144 of the first generator, shrunk to 9 steps): erasing an event deletes"
        " the staged copies that have its own content hash (migration 014), so a conflicting"
        " rewrite of the SAME revision that is staged in a batch the breaker keeps COMPLETE stays"
        " in sync_staged_events, readable, after the owner erased that revision. It is dropped at"
        " publication (the manifest lists the identity) or after 24 h without progress, but the"
        " migration's own comment promises that every staged copy of the erased revision goes."
    ),
)
def test_known_a_staged_conflicting_rewrite_of_an_erased_revision_is_deleted_with_it(
    breaker_stopped_sim: Sim,
) -> None:
    sim = breaker_stopped_sim
    rewrite = next(e for e in sim.provider.log if e.ident == ("o0", "r1") and e.tag == "poison")
    assert _staged_with(sim, rewrite.token) == 1  # staged, as the breaker kept the batch

    sim.execute(Step("erase", "o0"))  # the owner erases o0 revision r1

    assert _staged_with(sim, rewrite.token) == 0


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FINDING 2 (found by exploring delivery orders, not by a default seed): head-based"
        " retraction lets a second, non-author delete displace the author's. Delivered as"
        " [author's delete, stranger's delete, message], the stranger's delete becomes the head"
        " (delete over delete), does not bind the message, and the message replaces it as head:"
        " live and retrievable although its author deleted it. The brief's I6 (head is the"
        " author's delete) does not flag it; 'the author deleted it, so it is gone' does."
    ),
)
def test_known_a_strangers_delete_cannot_undo_the_authors_delete_that_arrived_before_the_message(
    crossed_deletes_sim: Sim,
) -> None:
    assert ("o0", "r1") in retracted_idents(crossed_deletes_sim)
