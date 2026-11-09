"""Read what the owner typed for a task (`/done #859af5`) as the start of one obligation ID
(D11.10).

The text is an identifier, not language: it is read by shape (an optional `#`, an optional
`obl_`, then hex characters of a minimum length), never by words. Finding the task, among the
current owner's own, is `pa.channel.commands._find_task`.
"""

from __future__ import annotations

import re

__all__ = ["MIN_REF_CHARS", "task_ref_start"]

MIN_REF_CHARS = 6
# `#` and `obl_` are each optional; what remains must be hex of at least MIN_REF_CHARS.
_REF = re.compile(rf"#?(?:obl_)?(?P<hex>[0-9A-Fa-f]{{{MIN_REF_CHARS},32}})")


def task_ref_start(typed: str) -> str | None:
    """The lower-case hex start of an ID that `typed` names, or None when it is not that shape
    (too short, not hex, whitespace)."""
    found = _REF.fullmatch(typed)
    return None if found is None else found["hex"].lower()
