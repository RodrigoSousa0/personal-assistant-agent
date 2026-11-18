"""How the owner names a saved note: the short ID `/memory` shows and the stored `note_` ID.

Pure and shared by the memory view (`pa.ops.memory_view`) and the chat `memory` tool, so an ID the
owner reads in the view works when they say "forget 3fa2c1d0" in chat (D11.12).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pa.core.results import ErrorCategory, PaError

__all__ = ["MIN_REF_CHARS", "SHORT_ID_CHARS", "resolve_note_ref", "short_id"]

SHORT_ID_CHARS = 8
MIN_REF_CHARS = 4  # a shorter prefix is too likely to name two notes
_REF = re.compile(r"#?(?:note_)?(?P<ref>[0-9a-f]{4,64})")


def short_id(note_id: str) -> str:
    """The handle the owner types: the first characters of the ID after its `note_` prefix."""
    return note_id.partition("_")[2][:SHORT_ID_CHARS]


def resolve_note_ref(note_ids: Sequence[str], ref: str) -> str:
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
        found = [n for n in note_ids if n.partition("_")[2].startswith(wanted)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise PaError(ErrorCategory.AMBIGUOUS, "that ID starts more than one memory")
    raise PaError(ErrorCategory.INVALID_INPUT, "unknown note")
