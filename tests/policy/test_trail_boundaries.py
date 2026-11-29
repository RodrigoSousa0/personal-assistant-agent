"""H4a: the follow-through trail is read-only, selects no secret, and never reaches a model.

Three scans over the source tree (acceptance item 32):

1. no module under `agents`, `ingest`, `skills`, `workflows` or `memory` imports
   `pa.obligations.trail`, so the trail cannot drift into a prompt, a pack or a skill;
2. the string literals of `trail.py` name none of the columns that hold approval material, a
   provider reference, a run's output or a conversation's words, except the one
   `json_extract(payload_json, '$.arguments.template')` that tells a notice's kind;
3. `trail.py` writes nothing, calls no model and compares no ID with `LIKE`.

The scans read the AST, so a docstring that explains a rule is not a hit. Each scan has a
self-test that proves it catches a planted violation.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"
TRAIL = SRC / "obligations" / "trail.py"
MODEL_SIDE = ("agents", "ingest", "skills", "workflows", "memory")
TRAIL_MODULE = "pa.obligations.trail"

# Columns the trail must never select (the brief's list). `text` is `conversation_turns.text`.
FORBIDDEN_COLUMNS = (
    "payload_json",
    "preview",
    "nonce_hash",
    "token_hash",
    "replaced_nonce_hash",
    "claim_token",
    "provider_reference",
    "output_json",
    "failure_message",
    "plan_json",
    "text",
)
ALLOWED = "json_extract(payload_json, '$.arguments.template')"
WRITES = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|PRAGMA|VACUUM)\b")
LIKE = re.compile(r"\bLIKE\b", re.IGNORECASE)
MODEL_IMPORTS = ("pydantic_ai", "httpx", "openai", "anthropic", "pa.agents", "pa.hosted")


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


def code_strings(source: str) -> Iterator[str]:
    """Every string literal that is code rather than documentation."""
    tree = ast.parse(source)
    docs = _docstring_nodes(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.value


def forbidden_columns(source: str) -> list[str]:
    """The forbidden column names that appear as whole words in the code strings of `source`,
    after the one allowed `json_extract` is taken out."""
    found: set[str] = set()
    for text in code_strings(source):
        stripped = text.replace(ALLOWED, "")
        for column in FORBIDDEN_COLUMNS:
            if re.search(rf"\b{column}\b", stripped, re.IGNORECASE):
                found.add(column)
    return sorted(found)


def imports_of(source: str) -> list[str]:
    """Every module a source file imports, with `from pa.obligations import trail` spelled as
    `pa.obligations.trail`."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            names.append(node.module)
            names += [f"{node.module}.{alias.name}" for alias in node.names]
    return names


def importers_of_trail(root: Path) -> list[str]:
    hits: list[str] = []
    for folder in MODEL_SIDE:
        for path in sorted((root / folder).rglob("*.py")):
            if TRAIL_MODULE in imports_of(path.read_text(encoding="utf-8")):
                hits.append(str(path.relative_to(root)))
    return hits


def sql_statements(source: str) -> list[str]:
    return [t for t in code_strings(source) if re.search(r"\b(SELECT|FROM|WHERE)\b", t)]


# --- the real tree ------------------------------------------------------------------------------


def test_no_model_side_module_imports_the_trail() -> None:
    assert importers_of_trail(SRC) == []


def test_the_trail_selects_no_secret_column() -> None:
    assert forbidden_columns(TRAIL.read_text(encoding="utf-8")) == []


def test_the_one_allowed_json_extract_is_really_in_the_trail() -> None:
    """The scan's exception is used: without it the notice kind could not be told."""
    assert any(ALLOWED in text for text in code_strings(TRAIL.read_text(encoding="utf-8")))


def test_the_trail_reads_only_and_never_matches_an_id_with_like() -> None:
    statements = sql_statements(TRAIL.read_text(encoding="utf-8"))
    assert statements  # the scan found the SQL it is about
    for statement in statements:
        assert not WRITES.search(statement), statement
        assert not LIKE.search(statement), statement


def test_the_trail_imports_no_model_or_network_code() -> None:
    bad = [m for m in imports_of(TRAIL.read_text(encoding="utf-8")) if m.startswith(MODEL_IMPORTS)]
    assert bad == []


# --- the scans catch what they are for ----------------------------------------------------------


@pytest.mark.parametrize("column", FORBIDDEN_COLUMNS)
def test_the_column_scan_catches_each_forbidden_column(column: str) -> None:
    planted = f'SQL = "SELECT action_id, {column} FROM actions WHERE owner_id = ?"\n'  # noqa: S608 - planted text
    assert column in forbidden_columns(planted)


def test_the_column_scan_allows_the_one_json_extract_and_nothing_else_of_payload_json() -> None:
    allowed = f'SQL = "SELECT {ALLOWED} AS template FROM actions"\n'  # noqa: S608 - planted text
    assert forbidden_columns(allowed) == []
    sneaky = f'SQL = "SELECT {ALLOWED}, payload_json FROM actions"\n'  # noqa: S608 - planted text
    assert forbidden_columns(sneaky) == ["payload_json"]
    other_path = "SQL = \"SELECT json_extract(payload_json, '$.arguments.body') FROM actions\"\n"
    assert forbidden_columns(other_path) == ["payload_json"]


def test_the_column_scan_ignores_a_docstring_that_explains_the_rule() -> None:
    documented = '"""No preview, no nonce_hash and no text is selected."""\nX = 1\n'
    assert forbidden_columns(documented) == []


def test_the_import_scan_catches_every_spelling(tmp_path: Path) -> None:
    for spelling in (
        "import pa.obligations.trail\n",
        "from pa.obligations.trail import build_trail\n",
        "from pa.obligations import trail\n",
    ):
        folder = tmp_path / "memory"
        folder.mkdir(exist_ok=True)
        (folder / "planted.py").write_text(spelling, encoding="utf-8")
        for other in MODEL_SIDE[:-1]:
            (tmp_path / other).mkdir(exist_ok=True)
        assert importers_of_trail(tmp_path) == [str(Path("memory") / "planted.py")], spelling
    (tmp_path / "memory" / "planted.py").write_text("from pa.obligations import steps\n")
    assert importers_of_trail(tmp_path) == []


def test_the_write_and_like_scans_catch_planted_statements() -> None:
    assert WRITES.search("UPDATE actions SET state = 'x'")
    assert WRITES.search("INSERT INTO runs VALUES (1)")
    assert LIKE.search("WHERE action_id like 'obl_%'")
    assert not WRITES.search("SELECT updated_at FROM jobs")  # a column that merely contains a word
