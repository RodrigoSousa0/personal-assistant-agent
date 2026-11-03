"""The argument check of a model-filled MCP call (AD-29 5.2.5 item 4, D11.7f).

The model fills the arguments of an owner-added program's tool, and that program is a third
party. The one thing code can check without reading anyone's words is structure: an argument may
not carry a long run of characters copied from the owner's own data (an agenda title, a note, a
profile line, a task title) that this turn holds, unless the owner typed that run in this turn's
message. A short value (a city, a flight number) cannot be told from an ordinary argument and
passes; that limit is written down in AD-29 5.2.5 item 5.

The comparison is the D5.8 query check (`pa.web.search.check_overlap`): NFKC, case folding and
whitespace collapsing, then a run of `OVERLAP_CHARS` characters, 20 as there. It is written out
here, not imported, because the web-search boundary test lets only the chat path import the search
modules (`tests/policy/test_web_search_boundaries.py`); `test_mcp_args_check.py` pins the same
numbers. It is a run of code points, so it works in any script. Nothing here reads wording: no
phrase list, no keyword, no language test.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping

from pa.core.results import ErrorCategory, PaError

OVERLAP_CHARS = 20  # a run this long, copied from the owner's data, is not an ordinary argument

__all__ = ["OVERLAP_CHARS", "check_arguments"]

REFUSAL = (
    "an argument repeats text from the owner's own data; ask the owner for the value, or use "
    "general words"
)


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def check_arguments(
    arguments: Mapping[str, object], held_texts: Iterable[str], owner_message: str
) -> None:
    """`invalid_input` when a string argument holds a run of `OVERLAP_CHARS` or more characters
    that appears in `held_texts` (what the pack and the tool results of this turn hold) and not in
    `owner_message` (what the owner typed in this turn). Numbers, booleans and enum values hold no
    run to copy."""
    corpus = "\n".join(_fold(text) for text in held_texts)
    own = _fold(owner_message)
    for value in arguments.values():
        if not isinstance(value, str):
            continue
        folded = _fold(value)
        for start in range(len(folded) - OVERLAP_CHARS + 1):
            run = folded[start : start + OVERLAP_CHARS]
            if run in corpus and run not in own:
                raise PaError(ErrorCategory.INVALID_INPUT, REFUSAL)
