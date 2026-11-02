"""S0a: every renderer and admission check uses the one shared, calibrated estimator.

A private copy of an estimator would ignore a raised calibration factor and keep its own byte
arithmetic. The lever below (a provider count above the estimate) moves the shared factors; a
role that really uses the shared estimator then reports a larger estimate for the same input.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from tests.unit.test_prompt_compiler import _built, _compile  # pyright: ignore[reportPrivateUsage] - shared synthetic builders

from pa.agents import tokens
from pa.agents.agent_template import john_template
from pa.skills import learning
from pa.workflows import distill


def _chat_estimate() -> int:
    """The chat agent request as the guard counts it: the template and a message."""
    return tokens.estimate_chat_request(john_template().body, "what is on tomorrow?")


def _learning_estimate() -> int:
    return learning.admission_estimate("Adapt the procedure to these preferences. " * 10)


def _distill_estimate() -> int:
    return distill.admission_estimate(distill.LabelKind.RECORDS, ["title", "date"], [])


ROLES: dict[str, Callable[[], int]] = {
    "chat": _chat_estimate,
    "learning": _learning_estimate,
    "labeller": _distill_estimate,
}


def _raise_the_factors() -> None:
    """A provider count well above the estimate for ordinary words: the Latin factor rises."""
    sample = {"messages": [{"role": "user", "content": "synthetic quarterly meeting " * 120}]}
    estimate = tokens.estimate_wire(sample)
    tokens.calibration.observe(estimate, estimate.total * 2)
    assert tokens.calibration.factor(tokens.Script.LATIN) > 1.0


@pytest.mark.parametrize("role", sorted(ROLES))
def test_the_role_follows_the_shared_calibration(role: str) -> None:
    before = ROLES[role]()
    assert before > 0
    _raise_the_factors()
    assert ROLES[role]() > before


def test_the_prompt_compiler_packs_the_same_whatever_this_machine_has_learned() -> None:
    """Unlike the other roles it must be deterministic: what it keeps and drops, and the numbers
    in its trace, come from the starting weights and never from the persisted calibration."""
    before = _compile(_built())
    _raise_the_factors()
    after = _compile(_built())
    assert after.trace.estimated_input_tokens == before.trace.estimated_input_tokens
    assert after.trace.costs == before.trace.costs
    assert after.selection == before.selection
    # while the real request the guard counts does follow the calibration
    wire = {"messages": [{"role": "user", "content": after.user_prompt}]}
    assert (
        tokens.estimate_wire(wire).total
        > tokens.estimate_wire(wire, calibration=tokens.BASELINE).total
    )
