"""The size rule triage admits by, shared with window admission.

A conversation window exists to be triaged once. If it outgrows what one triage prompt can hold,
the by-design no-re-prompt rule would leave it untriaged for good, so window admission asks the
same question triage asks (`window_fits_triage`) and closes the window before it overflows. The
arithmetic is the conservative byte estimate of `request_guard`'s final admission: it is never
loosened here, only used earlier.

Pure and import-light on purpose: `pa.db.windows` imports this module, and `pa.ingest.triage`
imports `pa.db.windows`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.core.models import TriageExtraction
from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt

REPAIR_INSTRUCTION = (
    "\nThe previous answer did not match the schema. "
    "Return a valid JSON answer matching the schema."
)
SCHEMA = json.dumps(TriageExtraction.model_json_schema(), ensure_ascii=False, sort_keys=True)
# The longest label a message can carry: every system flag set and the longer author word.
_WORST_FLAGS = ("from_me", "forwarded", "quoted")


def estimate_tokens(text: str) -> int:
    """Conservative byte estimate plus framing; deliberately not tokenizer accuracy."""
    return len(text.encode("utf-8")) + 256


def window_fits_triage(bodies: Sequence[str]) -> bool:
    """True when these message bodies, as the only NEW messages and with no lead-in, fit one
    triage prompt even if it needs the repair instruction.

    The lead-in (the previous window) is not counted: `fit_context` drops it first, oldest
    message first, so a window that fits alone is always triageable. Every line is costed at its
    worst-case label, and an empty body is skipped, as triage skips it. A retracted message is
    still counted, which can only over-split, never overflow.
    """
    lines = [message_line("contact", "00:00", body, _WORST_FLAGS) for body in bodies if body]
    if not lines:
        return True
    prompt = render_user_prompt([], lines) + REPAIR_INSTRUCTION
    return estimate_tokens(SYSTEM_PROMPT + prompt + SCHEMA) <= TRIAGE_BUDGET.input_limit
