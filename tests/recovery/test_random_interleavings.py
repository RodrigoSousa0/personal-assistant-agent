"""T1: seeded random interleavings of sync, publication, quarantine, erasure and retraction.

Each seed expands to a step list (`generate_steps`), which `Sim` runs against the real runner and
stores with a crash injected at a chosen transaction boundary, checking invariants I1-I9 after every
step and at quiescence. The seed is in the test ID, so a failure replays with
`uv run pytest tests/recovery -k seed0042`. A failing seed is shrunk (delta debugging) and the
minimal step list is printed.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from tests.recovery.sim_support import (
    InvariantViolation,
    Sim,
    Step,
    ddmin,
    format_steps,
    generate_steps,
    shrink,
    simulate,
    steps_digest,
)

DEFAULT_SEEDS = 200
SLOW_SEEDS = 5_000


def run_seed(seed: int, make_dir: Callable[[], Path], template: Path) -> None:
    steps = generate_steps(seed)
    try:
        simulate(steps, make_dir(), template, seed=seed)
    except InvariantViolation as first:
        minimal = shrink(steps, make_dir, template, seed=seed)
        try:
            simulate(minimal, make_dir(), template, seed=seed)
            why = "(the minimal list no longer fails: the failure depends on the generator's RNG)"
        except InvariantViolation as small:
            why = str(small)
        pytest.fail(
            f"seed {seed}: {first}\n"
            f"minimal steps ({len(minimal)} of {len(steps)}):\n{format_steps(minimal)}\n"
            f"minimal failure: {why}",
            pytrace=False,
        )


@pytest.mark.parametrize("seed", range(DEFAULT_SEEDS), ids=lambda s: f"seed{s:04d}")
def test_random_interleavings(seed: int, make_dir: Callable[[], Path], sim_template: Path) -> None:
    run_seed(seed, make_dir, sim_template)


@pytest.mark.slow
@pytest.mark.parametrize(
    "seed", range(DEFAULT_SEEDS, SLOW_SEEDS + DEFAULT_SEEDS), ids=lambda s: f"seed{s:04d}"
)
def test_random_interleavings_slow(
    seed: int, make_dir: Callable[[], Path], sim_template: Path
) -> None:
    run_seed(seed, make_dir, sim_template)


# --- the harness itself ---------------------------------------------------------------------


def test_the_same_seed_gives_the_same_steps_on_every_platform() -> None:
    """Pinned digests: if a Python or platform change altered the stream, this fails before any
    seed number loses its meaning. The step list is built from ints and strings only."""
    assert generate_steps(7) == generate_steps(7)
    assert generate_steps(7) != generate_steps(8)
    assert {s: steps_digest(generate_steps(s)) for s in (0, 7, 199)} == PINNED_DIGESTS


PINNED_DIGESTS: dict[int, str] = {
    0: "cc8e82f729af024e",  # pragma: allowlist secret - a step-list digest
    7: "f6b8d5d7c8af8c3c",  # pragma: allowlist secret - a step-list digest
    199: "ee216deb3acdbde3",  # pragma: allowlist secret - a step-list digest
}


def test_ddmin_finds_the_minimal_failing_sublist() -> None:
    items = [Step("run", arg=str(n)) for n in range(30)]
    needed = {items[3], items[17]}

    def fails(candidate: Sequence[Step]) -> bool:
        return needed <= set(candidate)

    assert ddmin(items, fails) == [items[3], items[17]]
    assert ddmin(items, lambda c: items[29] in c) == [items[29]]


def test_a_failing_run_is_shrunk_to_the_few_steps_that_cause_it(
    monkeypatch: pytest.MonkeyPatch, make_dir: Callable[[], Path], sim_template: Path
) -> None:
    """End to end: a real simulation fails (a synthetic invariant, so the test does not depend on
    a bug existing), and the shrinker returns the three steps that matter out of twelve."""
    original = Sim.check

    def failing(self: Sim, *, quiescent: bool = False) -> None:
        original(self, quiescent=quiescent)
        if self.forgotten and any(e.tag == "poison" for e in self.provider.log):
            raise self.fail("I5", "synthetic failure for the shrinker")

    monkeypatch.setattr(Sim, "check", failing)
    steps = [
        Step("add", "o0", "alice"),
        Step("add", "o1", "bob"),
        Step("run"),
        Step("edit", "o1"),
        Step("fault", arg="unavailable"),
        Step("run"),
        Step("poison", "o0"),
        Step("deliver", arg="reverse"),
        Step("run"),
        Step("forget"),
        Step("run"),
        Step("edit", "o0"),
    ]
    with pytest.raises(InvariantViolation, match="synthetic"):
        simulate(steps, make_dir(), sim_template)

    minimal = shrink(steps, make_dir, sim_template)

    assert [s.label() for s in minimal] == ["add:o0:alice", "poison:o0", "forget"]
    assert format_steps(minimal).splitlines()[0] == "   0. add:o0:alice"


def _final_state(seed: int, workdir: Path, template: Path) -> tuple[object, ...]:
    sim = Sim(workdir, template, seed=seed)
    try:
        sim.run_steps(generate_steps(seed))
        sim.settle()
        stored = sorted((i, e["content_hash"], e["retention"]) for i, e in sim.stored().items())
        held = sorted(
            (i, r["reason"], r["released_at"] is None) for i, r in sim.quarantine().items()
        )
        return (stored, held, sim.last_token, sim.crashes, sim.forgotten, sorted(sim.erased))
    finally:
        sim.close()


@pytest.mark.parametrize("seed", [3, 11, 42], ids=lambda s: f"seed{s:04d}")
def test_a_seed_replays_to_the_same_final_state(
    seed: int, make_dir: Callable[[], Path], sim_template: Path
) -> None:
    """Random batch IDs and timestamps differ between runs; everything the invariants look at
    (stored identities, quarantine rows, the cursor, crashes, erasures) does not."""
    assert _final_state(seed, make_dir(), sim_template) == _final_state(
        seed, make_dir(), sim_template
    )
