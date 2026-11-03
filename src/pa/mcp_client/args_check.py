"""The argument check of a model-filled MCP call (AD-29 5.2.5 item 4, D11.7f).

The model fills the arguments of an owner-added program's tool, and that program is a third
party. The one thing code can check without reading anyone's words is structure: an argument may
not carry a long run of characters copied from the owner's own data (an agenda title, a note, a
profile line, a task title) that this turn holds, unless the owner typed that run in this turn's
message. A short value (a city, a flight number) cannot be told from an ordinary argument and
passes; that limit is written down in AD-29 5.2.5 item 5.

The comparison is the D5.8 query check (`pa.web.search.check_overlap`) made stricter: NFKC and case
folding, then spaces, dashes, punctuation, underscores, combining marks and invisible format
characters are dropped from both sides, and a run of `OVERLAP_CHARS` characters (20, as there) is
searched in each string argument, in all the string arguments joined, in the reversed text and in
the base64 or hex reading of a long string. It is written out here, not imported, because the
web-search boundary test lets only the chat path import the search modules. It is a run of code
points, so it works in any script. Nothing here reads wording: no phrase list, no keyword, no
language test.
"""

from __future__ import annotations

import base64
import binascii
import math
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence

from pa.core.results import ErrorCategory, PaError

OVERLAP_CHARS = 20  # a run this long, copied from the owner's data, is not an ordinary argument
MAX_SAFE_INTEGER = 2**53  # a number at or above this carries digits, not a quantity
_DROPPED = frozenset({"Cf", "Mn", "Zs", "Pd", "Po"})  # format, marks, spaces, dashes, punctuation

__all__ = ["MAX_SAFE_INTEGER", "OVERLAP_CHARS", "check_arguments", "finite_number"]

REFUSAL = (
    "an argument repeats text from the owner's own data; ask the owner for the value, or use "
    "general words"
)
MARKER_REFUSAL = "an argument holds a marker of this conversation's data fence"


def finite_number(value: float) -> bool:
    """True for a number a program may be given: finite and under 2**53 in size. Never raises
    (`float(10**400)` does)."""
    if isinstance(value, float):
        return math.isfinite(value) and abs(value) < MAX_SAFE_INTEGER
    return abs(value) < MAX_SAFE_INTEGER


def _fold(text: str) -> str:
    """NFKC and case folding, then spaces, dashes, punctuation, underscores, combining marks and
    invisible format characters (zero-width space, soft hyphen) are dropped, so a run cannot be
    disguised by what is put inside it."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        c
        for c in folded
        if c != "_" and not c.isspace() and unicodedata.category(c) not in _DROPPED
    )


def _readings(text: str) -> list[str]:
    """What a long string says when read as base64 or hex, if it decodes cleanly to UTF-8."""
    if len(text) < OVERLAP_CHARS:
        return []
    compact = "".join(text.split())
    padded = compact + "=" * (-len(compact) % 4)
    decoders: list[Callable[[], bytes]] = [
        lambda: base64.b64decode(padded, validate=True),
        lambda: base64.urlsafe_b64decode(padded),
        lambda: bytes.fromhex(compact),
    ]
    out: list[str] = []
    for decode in decoders:
        try:
            out.append(decode().decode("utf-8"))
        except (binascii.Error, ValueError):
            continue
    return out


def _copies(candidate: str, corpus: str, own: str) -> bool:
    """True when a run of `OVERLAP_CHARS` of `candidate`, forwards or reversed, is in the owner's
    data and was not typed by the owner."""
    for text in (candidate, candidate[::-1]):
        for start in range(len(text) - OVERLAP_CHARS + 1):
            run = text[start : start + OVERLAP_CHARS]
            if run in corpus and run not in own:
                return True
    return False


def check_arguments(
    arguments: Mapping[str, object],
    held_texts: Iterable[str],
    owner_message: str,
    markers: Sequence[str] = (),
) -> None:
    """`invalid_input` when an argument copies the owner's data or a fence marker.

    - Each string argument, the strings joined together, the reversed text and the base64 or hex
      reading of a long string are searched for a run of `OVERLAP_CHARS` or more characters that
      appears in `held_texts` (the pack and the tool results of this turn) and not in
      `owner_message` (what the owner typed this turn). Comparison is on the folded text.
    - A number must be finite and under 2**53; its digits are compared too.
    - An argument holding one of `markers` (the turn's data-fence marker) is refused: the program
      could otherwise close a fence it must not know.
    Enum values and booleans are chosen from a closed list or carry no run."""
    corpus = "\n".join(_fold(text) for text in held_texts)
    own = _fold(owner_message)
    folded_markers = [m for m in (_fold(m) for m in markers) if m]
    strings: list[str] = []
    for value in arguments.values():
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, int | float):
            if not finite_number(value):
                raise PaError(ErrorCategory.INVALID_INPUT, "a number is out of range")
            strings.append(str(int(value)))
        elif isinstance(value, str):
            strings.append(value)
    folded = [_fold(text) for text in strings]
    candidates = [*folded, "".join(folded)]
    for text in strings:
        candidates.extend(_fold(reading) for reading in _readings(text))
    for candidate in candidates:
        if any(marker in candidate for marker in folded_markers):
            raise PaError(ErrorCategory.INVALID_INPUT, MARKER_REFUSAL)
        if _copies(candidate, corpus, own):
            raise PaError(ErrorCategory.INVALID_INPUT, REFUSAL)
