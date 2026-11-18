"""How the owner names a saved note: the short ID `/memory` shows and the stored `note_` ID.

Pure and shared by the memory view (`pa.ops.memory_view`) and the chat `memory` tool, so an ID the
owner reads in the view works when they say "forget 3fa2c1d0" in chat (D11.12).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pa.core.results import ErrorCategory, PaError

__all__ = [
    "ENTRY_SEPARATOR",
    "MIN_REF_CHARS",
    "SHORT_ID_CHARS",
    "entry_texts",
    "resolve_note_ref",
    "short_id",
]

SHORT_ID_CHARS = 8
MIN_REF_CHARS = 4  # a shorter prefix is too likely to name two notes
_REF = re.compile(r"#?(?:note_)?(?P<ref>[0-9a-f]{4,64})")
# One entry line of the `/memory` listing: `#<id> · <source> · <text>`. The text is whatever
# follows the second separator, so a note that holds the separator itself is read whole.
ENTRY_SEPARATOR = " \u00b7 "
_ENTRY = re.compile(rf"#[0-9a-f]{{{SHORT_ID_CHARS}}} \u00b7 [^\n]*?\u00b7 (?P<text>[^\n]*)")


def short_id(note_id: str) -> str:
    """The handle the owner types: the first characters of the ID after its `note_` prefix."""
    return note_id.partition("_")[2][:SHORT_ID_CHARS]


def entry_texts(listing: str) -> tuple[str, ...]:
    """The note text of each entry line of a code-written `/memory` listing, in order. Read by
    structure (the ID, then two separators), so the voice can require each text verbatim."""
    return tuple(m["text"] for m in map(_ENTRY.fullmatch, listing.split(chr(10))) if m)


def resolve_note_ref(note_ids: Sequence[str], ref: str, *, min_chars: int = MIN_REF_CHARS) -> str:
    """The stored ID that `ref` names among `note_ids` (the owner's own, so a foreign or made-up
    ID gets the same answer as an unknown one): the full ID, or a prefix of at least
    `MIN_REF_CHARS` characters of its suffix, with an optional `#`. Raises `INVALID_INPUT` when
    nothing matches and `AMBIGUOUS` when the prefix starts more than one."""
    text = ref.strip() if isinstance(ref, str) else ""
    if text in note_ids:
        return text
    matched = _REF.fullmatch(text.lower())
    if matched is not None:
        wanted = matched["ref"]
        if len(wanted) < min_chars:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")
        found = [n for n in note_ids if n.partition("_")[2].startswith(wanted)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise PaError(ErrorCategory.AMBIGUOUS, "that ID starts more than one memory")
    raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")
