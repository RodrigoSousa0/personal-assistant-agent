from __future__ import annotations

import pytest

from pa.agents.context_budget import TRIAGE_BUDGET, PromptBudget


def test_measured_profile_reserves_output_and_safety_exactly_once() -> None:
    assert TRIAGE_BUDGET.input_limit == 6144
    assert TRIAGE_BUDGET.output_tokens == 1024
    assert TRIAGE_BUDGET.safety_tokens == 1024
    assert (
        TRIAGE_BUDGET.input_limit + TRIAGE_BUDGET.output_tokens + TRIAGE_BUDGET.safety_tokens
        == 8192
    )


def test_explicit_smaller_cap_is_never_auto_enlarged() -> None:
    policy = PromptBudget(8192, 2048, 1024, 1024)
    assert policy.input_limit == 2048


def test_input_cap_is_clamped_by_real_remaining_context() -> None:
    policy = PromptBudget(4096, 6144, 1024, 512)
    assert policy.input_limit == 2560


@pytest.mark.parametrize(
    "values",
    [
        (0, 6144, 1024, 1024),
        (8192, 0, 1024, 1024),
        (8192, 6144, 0, 1024),
        (8192, 6144, 1024, -1),
        (8192, 6144, 8192, 1024),
        (8192, 6144, 4000, 1024),
        (True, 6144, 1024, 1024),
        (8192, True, 1024, 1024),
    ],
)
def test_invalid_or_unmeasured_profiles_fail(values: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        PromptBudget(*values)


def test_zero_safety_is_explicit_and_small_context_remains_bounded() -> None:
    assert PromptBudget(2048, 1000, 512, 0).input_limit == 1000
