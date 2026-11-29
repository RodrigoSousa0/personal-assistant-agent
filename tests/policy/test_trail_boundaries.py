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
# Also kept away from the trail: the model's tool servers, the research web, the ops layer and
# the button handler (which reaches `/why` through the command handler, never the builder).
EXTRA_DIRS = ("ops", "mcp_client", "web")
EXTRA_FILES = ("channel/tap_handler.py",)
# The one reviewed exception, reported to the orchestrator: the Why button builds a `/why`
# command and sends the handler's reply, which is how it gets the trail with no edit of its own.
KNOWN_USES = {"channel/tap_handler.py": ("OwnerCommandKind.WHY",)}
TRAIL_NAMES = frozenset({"build_trail", "trail_to_json", "draw_trail"})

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


def imports_of(source: str, package: tuple[str, ...] = ()) -> list[str]:
    """Every module a source file imports, with `from pa.obligations import trail` spelled as
    `pa.obligations.trail`. A relative import is resolved against `package` (the file's package,
    for example `("pa", "memory")`), so `from ..obligations import trail` counts too."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module
            else:
                keep = len(package) - (node.level - 1)
                parts = [*package[: max(keep, 0)], *([node.module] if node.module else [])]
                base = ".".join(parts) if keep >= 0 else None
            if base is None:
                continue
            names.append(base)
            names += [f"{base}.{alias.name}" for alias in node.names]
    return names


def used_names(source: str) -> set[str]:
    """The trail's public names a file touches: imported, read as a name or as an attribute, and
    `OwnerCommandKind.WHY` (the command the Why button and `/why` run)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom | ast.Import):
            found |= {a.name.rsplit(".", 1)[-1] for a in node.names} & TRAIL_NAMES
        elif isinstance(node, ast.Name) and node.id in TRAIL_NAMES:
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr in TRAIL_NAMES:
                found.add(node.attr)
            if (
                node.attr == "WHY"
                and isinstance(node.value, ast.Name)
                and node.value.id == "OwnerCommandKind"
            ):
                found.add("OwnerCommandKind.WHY")
    return found


def scanned_files(root: Path) -> list[Path]:
    files = [p for folder in MODEL_SIDE + EXTRA_DIRS for p in (root / folder).rglob("*.py")]
    files += [root / name for name in EXTRA_FILES if (root / name).is_file()]
    return sorted(files)


def package_of(path: Path, root: Path) -> tuple[str, ...]:
    return ("pa", *path.relative_to(root).parent.parts)


def importers_of_trail(root: Path) -> list[str]:
    hits: list[str] = []
    for path in scanned_files(root):
        text = path.read_text(encoding="utf-8")
        if TRAIL_MODULE in imports_of(text, package_of(path, root)):
            hits.append(str(path.relative_to(root)))
    return hits


def users_of_trail_api(root: Path) -> list[str]:
    """`file: name` for every use of the trail's builder, renderers or the why command in a file
    that must not reach them. The app server is not scanned: its D7 route will call
    `trail_to_json` on purpose."""
    hits: list[str] = []
    for path in scanned_files(root):
        relative = path.relative_to(root).as_posix()
        for name in sorted(used_names(path.read_text(encoding="utf-8"))):
            if name in KNOWN_USES.get(relative, ()):
                continue
            hits.append(f"{Path(relative)}: {name}")
    return hits


def string_literals(source: str) -> list[str]:
    return list(code_strings(source))


def star_in_sql(source: str) -> list[str]:
    """SQL strings with a `*` other than `COUNT(*)`."""
    return [
        text
        for text in code_strings(source)
        if re.search(r"\b(SELECT|FROM|WHERE|ORDER)\b", text) and "*" in text.replace("COUNT(*)", "")
    ]


def names_writer(source: str) -> bool:
    """Whether code (not a docstring) names `writer`: an identifier, an attribute or a string."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id == "writer":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "writer":
            return True
        if isinstance(node, ast.alias) and node.name.rsplit(".", 1)[-1] == "writer":
            return True
    return any(re.search(r"\bwriter\b", text) for text in code_strings(source))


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
    source = TRAIL.read_text(encoding="utf-8")
    assert sql_statements(source)  # the scan found the SQL it is about
    # every string literal, not only the ones that look like a query: a write assembled from
    # fragments has fragments
    for text in string_literals(source):
        assert not WRITES.search(text), text
        assert not LIKE.search(text), text


def test_the_trail_selects_no_star_and_never_names_the_writer() -> None:
    source = TRAIL.read_text(encoding="utf-8")
    assert star_in_sql(source) == []
    assert not names_writer(source)


def test_the_trail_builder_and_renderers_are_used_only_where_intended() -> None:
    """No agent, ops, MCP, web or tap-handler file calls the builder or a renderer or builds
    the why command; the app server is not scanned (decision D7)."""
    assert users_of_trail_api(SRC) == []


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


def plant(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("relative", "text"),
    [
        ("agents/x.py", "from pa.obligations.trail import build_trail\n"),
        ("memory/x.py", "from ..obligations import trail\n"),
        ("ingest/x.py", "from ..obligations.trail import Trail\n"),
        ("web/x.py", "from pa.obligations import trail\n"),
        ("ops/sub/x.py", "from ...obligations import trail\n"),
        ("mcp_client/x.py", "import pa.obligations.trail\n"),
        ("channel/tap_handler.py", "from pa.obligations.trail import build_trail\n"),
    ],
)
def test_the_import_scan_covers_relative_imports_and_the_extra_places(
    tmp_path: Path, relative: str, text: str
) -> None:
    plant(tmp_path, relative, text)
    assert importers_of_trail(tmp_path) == [str(Path(relative))]


@pytest.mark.parametrize(
    ("relative", "text", "name"),
    [
        ("agents/x.py", "from pa.cli.views import trail_to_json\n", "trail_to_json"),
        ("ops/x.py", "def f(s):\n    return build_trail(s)\n", "build_trail"),
        ("web/x.py", "import pa.cli.screens as s\ns.draw_trail(1)\n", "draw_trail"),
        ("mcp_client/x.py", "x = OwnerCommandKind.WHY\n", "OwnerCommandKind.WHY"),
        ("channel/tap_handler.py", "x = build_trail(1)\n", "build_trail"),
    ],
)
def test_the_name_scan_catches_a_planted_use(
    tmp_path: Path, relative: str, text: str, name: str
) -> None:
    plant(tmp_path, relative, text)
    assert users_of_trail_api(tmp_path) == [f"{Path(relative)}: {name}"]


def test_the_name_scan_leaves_the_app_server_and_other_commands_alone(tmp_path: Path) -> None:
    plant(tmp_path, "appserver/x.py", "from pa.cli.views import trail_to_json\n")
    plant(tmp_path, "ops/y.py", "k = OwnerCommandKind.TASKS\n")
    assert users_of_trail_api(tmp_path) == []


def test_the_star_scan_allows_count_star_and_catches_select_star() -> None:
    assert star_in_sql('Q = "SELECT COUNT(*) FROM runs WHERE owner_id = ?"\n') == []
    assert star_in_sql('Q = "SELECT * FROM runs WHERE owner_id = ?"\n')
    assert star_in_sql('Q = "SELECT r.*, e.id FROM runs r WHERE owner_id = ?"\n')


def test_the_write_scan_covers_a_fragment_that_looks_like_no_query() -> None:
    fragments = string_literals('A = "UPDATE"\nB = " jobs SET state = 1"\n')
    assert any(WRITES.search(text) for text in fragments)
    assert not any(WRITES.search(text) for text in string_literals('A = "updated_at"\n'))


@pytest.mark.parametrize(
    "planted",
    [
        "store.writer.transaction()\n",
        "w = writer\n",
        "from pa.db import writer\n",
        'name = "the writer"\n',
    ],
)
def test_the_writer_scan_catches_every_way_of_naming_it(planted: str) -> None:
    assert names_writer(planted)
    assert not names_writer('"""A docstring about the writer."""\nX = 1\n')


def test_the_one_known_use_is_still_there_and_is_only_the_why_command() -> None:
    """If the button stops building `/why`, drop the exception; if it starts calling the builder,
    the scan above fails."""
    tap = SRC / "channel" / "tap_handler.py"
    assert used_names(tap.read_text(encoding="utf-8")) == {"OwnerCommandKind.WHY"}
