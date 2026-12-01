"""S0a: every renderer and admission check uses the one shared, calibrated estimator.

A private copy of an estimator would ignore a raised calibration factor and keep its own byte
arithmetic. The lever below (a provider count above the estimate) moves the shared factors; a
role that really uses the shared estimator then reports a larger estimate for the same input.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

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
