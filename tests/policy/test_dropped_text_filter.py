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

# Statements that must also see dropped events: the retention pass looks for excluded-chat texts
# again after a soft cap left one behind (audit 2, finding 14).
ALLOWED_STATEMENTS = {"db/retention.py": "e.resource_id IN"}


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
            if (marker := ALLOWED_STATEMENTS.get(relative)) and marker in segment:
                continue
            unfiltered.append(f"{relative}:{line}")
    assert seen > 20, "the scan found almost no query: the rule is not being checked"
    assert unfiltered == [], (
        "these statements read source_bodies without `e.body_ref IS NOT 'dropped'`: "
        + ", ".join(unfiltered)
    )


def _newest_sql_objects() -> dict[str, str]:
    """The last definition of each trigger and view across the migrations, in order."""
    found: dict[str, str] = {}
    for path in sorted((PA / "db" / "migrations").glob("*.sql")):
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))  # comments
        for match in re.finditer(
            r"^CREATE (?:TRIGGER|VIEW) (\w+)\b.*?(?=^CREATE |^DROP |^INSERT |^UPDATE |\Z)",
            text,
            re.DOTALL | re.MULTILINE,
        ):
            found[match.group(1)] = match.group(0)
    return found


# Triggers that only maintain the search copy of a body row itself: no event is involved, so the
# dropped mark does not apply. (retrieval_body_insert reads the filtered `retrieval_eligible`.)
SQL_ALLOWED = {
    "retrieval_body_insert",
    "retrieval_body_delete",
    "retrieval_body_update",
    "context_source_bodies_insert",
    "context_source_bodies_delete",
    "context_source_bodies_update",
}


def test_every_trigger_and_view_reading_source_bodies_skips_dropped_events() -> None:
    reading = {
        name: sql
        for name, sql in _newest_sql_objects().items()
        if "source_bodies" in sql and name not in SQL_ALLOWED
    }
    assert "forget_connection_sources" in reading, "the scan no longer sees the forget trigger"
    unfiltered = [name for name, sql in reading.items() if "body_ref IS NOT 'dropped'" not in sql]
    assert unfiltered == [], (
        f"newest SQL of these objects reads source_bodies without the dropped filter: {unfiltered}"
    )
