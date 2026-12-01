"""Audit finding 5: a message whose text retention dropped never shows that text again.

A body is stored once per content hash, so a new message with the same words stores it again, and
a query that joins `source_bodies` on the hash would hand the old message the new copy. Every
statement in `src/pa` that reads `source_bodies` therefore says `e.body_ref IS NOT 'dropped'` (or
runs through `_ELIGIBLE_EVENT`, which does), unless it is on the allow-list of deletion and
erasure-reach paths, which must see dropped events too. A new query that forgets the filter fails
here, not in a review.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

PA = Path(__file__).resolve().parents[2] / "src" / "pa"

_FILTERED = re.compile(r"body_ref IS (NOT )?'dropped'|_ELIGIBLE_EVENT")
_WRITE = re.compile(r"(INSERT( OR \w+)? INTO|DELETE FROM) source_bodies")

# Whole modules that must see dropped events: the erasure preview counts every stored text and
# every sharer of it, whatever its state.
ALLOWED_MODULES = {"db/erasure_reach.py"}


def _statements(path: Path) -> list[tuple[int, str]]:
    """Each call or assignment whose source mentions `source_bodies`, innermost only."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call | ast.Assign):
            continue
        segment = ast.get_source_segment(text, node) or ""
        if "source_bodies" not in segment:
            continue
        inner = any(
            isinstance(child, ast.Call | ast.Assign)
            and "source_bodies" in (ast.get_source_segment(text, child) or "")
            for child in ast.walk(node)
            if child is not node
        )
        if not inner:
            found.append((node.lineno, segment))
    return found


def test_every_read_of_source_bodies_skips_dropped_events() -> None:
    unfiltered: list[str] = []
    seen = 0
    for path in sorted(PA.rglob("*.py")):
        relative = path.relative_to(PA).as_posix()
        if relative in ALLOWED_MODULES:
            continue
        for line, segment in _statements(path):
            seen += 1
            if _WRITE.search(segment) or _FILTERED.search(segment):
                continue
            unfiltered.append(f"{relative}:{line}")
    assert seen > 20, "the scan found almost no query: the rule is not being checked"
    assert unfiltered == [], (
        "these statements read source_bodies without `e.body_ref IS NOT 'dropped'`: "
        + ", ".join(unfiltered)
    )
