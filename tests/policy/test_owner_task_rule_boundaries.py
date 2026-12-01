"""DR1a-2 part B: the owner-task rule lives in one SQL place and `ObligationRepository` is the
only writer of `obligations` rows (acceptance items 4 and 5).

Migration 037 inlined the rule "every reference's provider ID starts with `owner_command:task:`"
into four triggers and `_staged_research_of`; 040 stores it once as `obligations.origin` and the
view `chat_erasable_obligations` selects it. A new copy of the rule in SQL would drift from
`is_owner_authored`, and a writer that bypasses the repository could change evidence without the
repository's origin guard. Other spellings (`LIKE 'owner_command:task:%'`, a `substr` comparison)
are not caught here: reviewers check for them. The scans read the string constants of the Python
AST, so a comment or a docstring that explains the rule is not a hit.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"
MIGRATIONS = SRC / "db" / "migrations"
REPOSITORY = SRC / "db" / "obligations.py"
LAST_HISTORY_MIGRATION = 40  # 037-039 are immutable history, 040 holds the one backfill

RULE_SPELLINGS = (re.compile(r"owner_command:task:\*"), re.compile(r"\btask:\*"))
SQL_WORDS = re.compile(r"\b(SELECT|WHERE|GLOB|LIKE|INSERT|UPDATE|DELETE|FROM)\b", re.IGNORECASE)
BYPASS_SHAPES = {
    "an INSERT into obligations": re.compile(
        r"\b(?:INSERT(?:\s+OR\s+\w+)?|REPLACE)\s+INTO\s+obligations\b", re.IGNORECASE
    ),
    "a DELETE from obligations": re.compile(r"\bDELETE\s+FROM\s+obligations\b", re.IGNORECASE),
    "an UPDATE of obligations.evidence_json": re.compile(
        r"\bUPDATE(?:\s+OR\s+\w+)?\s+obligations\s+SET\b[^;]*?\bevidence_json\b",
        re.IGNORECASE | re.DOTALL,
    ),
}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                nodes.add(id(body[0].value))
    return nodes


def sql_strings(source: str) -> Iterator[str]:
    """Every string literal that is code rather than documentation, whitespace collapsed. An
    f-string yields its literal parts joined, with `{name}` left where a value goes."""
    tree = ast.parse(source)
    docs = _docstring_nodes(tree)
    inside_fstring: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                inside_fstring.add(id(value))
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
                elif isinstance(value, ast.FormattedValue):
                    parts.append("{" + ast.unparse(value.value) + "}")
            yield " ".join("".join(parts).split())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docs
            and id(node) not in inside_fstring
        ):
            yield " ".join(node.value.split())


def rule_hits(source: str) -> list[str]:
    """Strings that spell the owner-task rule in SQL: the GLOB pattern, `task:*`, or SQL text that
    interpolates `OWNER_TASK_PREFIX`."""
    hits: list[str] = []
    for text in sql_strings(source):
        spelled = any(p.search(text) for p in RULE_SPELLINGS)
        interpolated = "{OWNER_TASK_PREFIX" in text and SQL_WORDS.search(text) is not None
        if spelled or interpolated:
            hits.append(text)
    return hits


def bypass_hits(source: str) -> list[str]:
    found: list[str] = []
    for text in sql_strings(source):
        found.extend(name for name, shape in BYPASS_SHAPES.items() if shape.search(text))
    return found


def _python_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def _later_migrations() -> list[Path]:
    return [
        path
        for path in sorted(MIGRATIONS.glob("*.sql"))
        if int(path.name.split("_", 1)[0]) > LAST_HISTORY_MIGRATION
    ]


def _sql_without_comments(text: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


# --- the scanners see what they claim to see ----------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "conn.execute(\"SELECT 1 FROM x WHERE p GLOB 'owner_command:task:*'\")",
        "conn.execute('SELECT 1 WHERE p GLOB ' \"'owner_command:task:\" \"*'\")",
        "q = f\"SELECT 1 WHERE p GLOB '{OWNER_TASK_PREFIX}*'\"",
        "q = 'DELETE FROM x WHERE p = ' + \"'task:*'\"",
    ],
)
def test_the_rule_scan_catches_each_spelling_it_names(source: str) -> None:
    assert rule_hits(source)


@pytest.mark.parametrize(
    "source",
    [
        '"""Explains GLOB \'owner_command:task:*\' in a docstring."""\nx = 1',
        "# GLOB 'owner_command:task:*' in a comment\nx = 1",
        'provider_id = f"{OWNER_TASK_PREFIX}{digest}"',
        "OWNER_TASK_PREFIX = 'owner_command:task:'",
    ],
)
def test_the_rule_scan_ignores_documentation_and_the_non_sql_uses(source: str) -> None:
    assert not rule_hits(source)


@pytest.mark.parametrize(
    "source",
    [
        'c.execute("INSERT INTO obligations (a) VALUES (1)")',
        'c.execute("INSERT OR REPLACE INTO obligations (a) VALUES (1)")',
        'c.execute("REPLACE INTO obligations (a) VALUES (1)")',
        'c.execute("INSERT OR IGNORE\\n  INTO   obligations (a) VALUES (1)")',
        'c.execute("DELETE FROM obligations WHERE a = 1")',
        'c.execute("UPDATE obligations SET title = ?,"\n" evidence_json = ? WHERE a = 1")',
        'c.execute("update or abort obligations set evidence_json = ?")',
    ],
)
def test_the_bypass_scan_catches_each_write_shape(source: str) -> None:
    assert bypass_hits(source)


@pytest.mark.parametrize(
    "source",
    [
        'c.execute("INSERT INTO obligation_steps (a) VALUES (1)")',
        'c.execute("INSERT INTO obligations_archive (a) VALUES (1)")',
        'c.execute("UPDATE obligations SET title = ? WHERE a = 1")',
        'c.execute("SELECT evidence_json FROM obligations WHERE a = 1")',
    ],
)
def test_the_bypass_scan_leaves_other_tables_and_other_columns_alone(source: str) -> None:
    assert not bypass_hits(source)


# --- the rule ---------------------------------------------------------------------------------


def test_no_python_file_spells_the_owner_task_rule_in_sql() -> None:
    """Item 5: only migrations 037 to 040 and `is_owner_authored` hold the rule."""
    found = {
        path.relative_to(SRC).as_posix(): rule_hits(path.read_text(encoding="utf-8"))
        for path in _python_files()
    }
    assert {name: hits for name, hits in found.items() if hits} == {}


def test_no_later_migration_spells_the_owner_task_rule() -> None:
    for path in _later_migrations():
        text = _sql_without_comments(path.read_text(encoding="utf-8"))
        assert not any(p.search(text) for p in RULE_SPELLINGS), path.name


def test_the_scan_reads_the_migration_that_holds_the_rule() -> None:
    """Not vacuous: the comment-stripped scan finds the GLOB in 040, so it would find it in 041."""
    text = _sql_without_comments(
        (MIGRATIONS / "040_obligation_origin.sql").read_text(encoding="utf-8")
    )
    assert RULE_SPELLINGS[0].search(text)


# --- the one writer ----------------------------------------------------------------------------


def test_only_the_obligation_repository_writes_obligation_rows_in_src() -> None:
    """Item 4: no `INSERT OR REPLACE`, no delete-then-insert and no insert outside the
    repository, and no write of `evidence_json` that skips its origin guard."""
    found = {
        path.relative_to(SRC).as_posix(): bypass_hits(path.read_text(encoding="utf-8"))
        for path in _python_files()
        if path != REPOSITORY
    }
    assert {name: hits for name, hits in found.items() if hits} == {}


def test_the_repository_is_where_the_scan_expects_to_find_the_writes() -> None:
    """Not vacuous: the repository does write obligations, so the scan reads the right file."""
    hits = bypass_hits(REPOSITORY.read_text(encoding="utf-8"))
    assert "an INSERT into obligations" in hits
    assert "an UPDATE of obligations.evidence_json" in hits
