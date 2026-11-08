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
import re
import unicodedata
from collections.abc import Sequence

from pa.agents.context_budget import TRIAGE_BUDGET
from pa.core.models import TriageExtraction
from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt

# The rule that rebuilds an oversized window instead of refusing it. It is written into every run
# that was cut and into a fit failure's stage, so a requeue keyed on the old rule can never meet
# a run made under this one. Changing how a window is cut means a new value.
FIT_VERSION = "fit-v2"
# What a window that no rule could fit reports, and where. Runs written before `fit-v2` carry
# exactly this message with the bare stage `context`; the requeue keys on that pair, and a
# failure under `fit-v2` carries `FIT_FAILURE_STAGE` instead, so it is never requeued again.
FIT_FAILURE_MESSAGE = "triage context exceeds input budget"
OLD_FIT_FAILURE_STAGE = "context"
FIT_FAILURE_STAGE = f"context:{FIT_VERSION}"
# Per-message excerpt sizes tried in turn (characters). The last two apply only to the one
# newest message when even the 500-character excerpts of several messages do not fit.
EXCERPT_CAPS = (4000, 2000, 1000, 500)
LAST_RESORT_CAPS = (250, 100)

REPAIR_INSTRUCTION = (
    "\nThe previous answer did not match the schema. "
    "Return a valid JSON answer matching the schema."
)
SCHEMA = json.dumps(TriageExtraction.model_json_schema(), ensure_ascii=False, sort_keys=True)
# The longest label a message can carry: every system flag set and the longer author word.
_WORST_FLAGS = ("from_me", "forwarded", "quoted")


def estimate_tokens(text: str) -> int:
    """Conservative byte estimate plus framing; deliberately not tokenizer accuracy.

    This is the one estimator that stays on the byte rule after S0a (AD-30 section 8): triage
    feeds evaluation conditions B0 to B3 and C0, and what a window may hold, which lead-in is
    dropped and which window is refused must select the same text as in the frozen experiment.
    The admission guard and the chat roles count real tokens through `pa.agents.tokens`; the guard
    is looser than this, so triage cannot newly fail. `tests/unit/test_triage_selection_pinned.py`
    pins the outcome, so changing this rule is a deliberate, recorded decision.
    """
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


_JOINERS = frozenset({"\u200d", "\ufe0e", "\ufe0f"})
_EMOJI_MODIFIERS = range(0x1F3FB, 0x1F400)


def _continues(ch: str) -> bool:
    """True for a character that only extends the one before it (joiner, variation selector,
    skin-tone modifier, combining mark, the second half of a surrogate pair)."""
    return (
        ch in _JOINERS
        or ord(ch) in _EMOJI_MODIFIERS
        or "\udc00" <= ch <= "\udfff"
        or unicodedata.category(ch) in {"Mn", "Me"}
    )


def cut_point(body: str, limit: int) -> int:
    """Where to cut `body` so at most `limit` characters stay, on a character boundary: never
    between a joiner or modifier and its base, nor inside a surrogate pair. Returns len(body)
    when it already fits. The kept text is always a prefix of the stored body."""
    if limit >= len(body):
        return len(body)
    end = max(0, limit)
    while end > 0 and (
        _continues(body[end]) or body[end - 1] == "\u200d" or "\ud800" <= body[end - 1] <= "\udbff"
    ):
        end -= 1
    # A body that opens with a run of combining marks or joiners has no clean boundary before
    # the cap. An empty excerpt would give an empty evidence span and fail the window, so cut at
    # the cap instead: evidence is checked against the shown prefix, so a split cluster is safe.
    return end if end > 0 else max(0, limit)


def fit_stage(cut: int, left_out: int) -> str | None:
    """The run's `failure_stage` for a window read in part or with shortened messages (a
    completed run, not a failure: it says what coverage the answer has). None when nothing was
    cut."""
    if cut == 0 and left_out == 0:
        return None
    return f"{FIT_VERSION}:cut={cut},left_out={left_out}"


_FIT_STAGE = re.compile(rf"{re.escape(FIT_VERSION)}:cut=([0-9]+),left_out=([0-9]+)")


def parse_fit_stage(stage: str | None) -> tuple[int, int] | None:
    """(messages shortened, messages left out) from a run's stage, or None for any other."""
    if stage is None:
        return None
    for part in stage.split(";"):
        match = _FIT_STAGE.fullmatch(part)
        if match is not None:
            return int(match[1]), int(match[2])
    return None
