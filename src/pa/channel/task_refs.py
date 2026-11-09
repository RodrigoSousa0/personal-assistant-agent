"""Resolve what the owner typed (`/done #859af5`) to one of their obligation IDs (D11.10).

The text is an identifier, not language: it is read by shape (an optional `#`, an optional
`obl_`, then hex characters of a minimum length), never by words. The caller passes the IDs of
the current owner only, so another owner's obligation with the same start can never match.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

__all__ = ["MIN_REF_CHARS", "TaskRefMatch", "resolve_task_ref"]

MIN_REF_CHARS = 6
_PREFIX = "obl_"
# `#` and `obl_` are each optional; what remains must be hex of at least MIN_REF_CHARS.
_REF = re.compile(rf"#?(?:{_PREFIX})?(?P<hex>[0-9A-Fa-f]{{{MIN_REF_CHARS},32}})")


@dataclass(frozen=True, slots=True)
class TaskRefMatch:
    """One ID, no match, or more than one (never guessed)."""

    full: str | None = None
    ambiguous: bool = False

    @classmethod
    def found(cls, full: str) -> TaskRefMatch:
        return cls(full=full)

    @classmethod
    def none(cls) -> TaskRefMatch:
        return cls()


def resolve_task_ref(typed: str, ids: Iterable[str]) -> TaskRefMatch:
    owned = list(ids)
    if typed in owned:
        return TaskRefMatch.found(typed)
    found = _REF.fullmatch(typed)
    if found is None:
        return TaskRefMatch.none()
    start = found["hex"].lower()
    matches = [
        full
        for full in owned
        if full.startswith(_PREFIX) and full[len(_PREFIX) :].startswith(start)
    ]
    if len(matches) == 1:
        return TaskRefMatch.found(matches[0])
    return TaskRefMatch(ambiguous=bool(matches))
