# SPDX-License-Identifier: AGPL-3.0-or-later
"""Explicit local prompt admission, adapted from Odysseus's reserve arithmetic.

Upstream: odysseus-dev/odysseus, 01566b158e627748f70ac402571f2f78241fb6f9,
src/context_budget.py:75-106. See licenses/Odysseus-AGPL-3.0.txt and
docs/upstream-reuse.md. Adaptation: strict measured profiles, no auto-budget sentinel,
unknown-window fallback or provider-driven enlargement; refuse a reduced output reservation.
"""

from __future__ import annotations

from dataclasses import dataclass


def _trim_context_window(
    input_budget: int, context_length: int, requested_reserve: int
) -> tuple[int, int]:
    """Odysseus's input-plus-reserve convention: count the output reservation once."""
    reserve = min(requested_reserve, context_length // 2)
    trim_window = min(input_budget + reserve, context_length)
    return max(1, trim_window), reserve


@dataclass(frozen=True, slots=True)
class PromptBudget:
    """One explicit profile shared by admission and generation, not a tokenizer estimate.

    The caller still counts the entire rendered input, including instructions, schemas,
    selected skill bodies and repairs. Context length is an evidenced local profile;
    advertised provider capacity must not silently enlarge it.
    """

    context_window: int
    input_cap: int
    output_tokens: int
    safety_tokens: int

    def __post_init__(self) -> None:
        values = (self.context_window, self.input_cap, self.output_tokens, self.safety_tokens)
        if any(type(value) is not int for value in values):
            raise ValueError("prompt budget requires integer values, not booleans")
        if min(self.context_window, self.input_cap, self.output_tokens) < 1:
            raise ValueError("context, input cap and output reservation must be positive")
        if self.safety_tokens < 0:
            raise ValueError("safety reservation cannot be negative")
        usable = self.context_window - self.safety_tokens
        if usable < 1 or self.output_tokens > usable // 2:
            raise ValueError("profile cannot honor the full output reservation")

    @property
    def input_limit(self) -> int:
        trim_window, reserve = _trim_context_window(
            self.input_cap, self.context_window - self.safety_tokens, self.output_tokens
        )
        return trim_window - reserve


TRIAGE_BUDGET = PromptBudget(
    context_window=8192, input_cap=6144, output_tokens=1024, safety_tokens=1024
)


CHAT_BUDGET = PromptBudget(
    context_window=8192, input_cap=6144, output_tokens=1024, safety_tokens=1024
)
"""The chat agent's profile (AD-30): the measured 8k window, at most 6,144 input tokens, 1,024
output and 1,024 headroom. These are real tokens, counted by `pa.agents.tokens`; they are the same
numbers as the admission guard's `INPUT_LIMIT` and `CONTEXT_WINDOW`
(`tests/unit/test_token_meter_chat.py` keeps them equal)."""


# The three roles of learned action workflows (AD-35): each input cap is its own, well under the
# chat profile's, with the same 8k window and headroom.
ACTION_CHOOSER_BUDGET = PromptBudget(
    context_window=8192, input_cap=3072, output_tokens=96, safety_tokens=1024
)
ACTION_NAMER_BUDGET = PromptBudget(
    context_window=8192, input_cap=2048, output_tokens=192, safety_tokens=1024
)
ACTION_LABELLER_BUDGET = PromptBudget(
    context_window=8192, input_cap=1536, output_tokens=128, safety_tokens=1024
)
