"""DR1c: every `Database(` constructor in `src/pa` is named here, so a new opener cannot bypass the
rule that only `open_runtime_store` upgrades an existing database (finding F8).

An opener that is not listed fails this test; adding one means deciding, in review, whether it
holds the instance lock and the deletion manifest (then it may upgrade after a backup) or refuses
a pending upgrade like `open_store`.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"

# (file under src/pa, enclosing function): does the constructor pass `migrate=False`?
# The restore building copy is a private file, not the live one, so it keeps migrating.
OPENERS: dict[tuple[str, str], bool] = {
    ("db/store.py", "open_store"): True,
    ("ops/backup.py", "_reconcile_live_database"): True,
    ("ops/backup.py", "restore_backup"): False,
    ("ops/runtime.py", "open_runtime_store"): True,
}


def constructors(source: str) -> dict[str, list[ast.Call]]:
    """`Database(...)` calls (by name or as an attribute), keyed by the function around them."""
    found: dict[str, list[ast.Call]] = {}

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else scope
            )
            if isinstance(child, ast.Call):
                callee = child.func
                name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
                if name == "Database":
                    found.setdefault(scope, []).append(child)
            visit(child, inner)

    visit(ast.parse(source), "<module>")
    return found


def _passes_migrate_false(call: ast.Call) -> bool:
    return any(
        kw.arg == "migrate" and isinstance(kw.value, ast.Constant) and kw.value.value is False
        for kw in call.keywords
    )


def _all_constructors() -> dict[tuple[str, str], list[ast.Call]]:
    result: dict[tuple[str, str], list[ast.Call]] = {}
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        if relative == "db/connection.py":
            continue  # the class itself
        for scope, calls in constructors(path.read_text(encoding="utf-8")).items():
            result[(relative, scope)] = calls
    return result


def test_every_database_constructor_is_a_listed_opener() -> None:
    assert set(_all_constructors()) == set(OPENERS)


def test_each_listed_opener_passes_migrate_false_unless_it_builds_a_private_copy() -> None:
    found = _all_constructors()
    for key, expected in OPENERS.items():
        calls = found[key]
        assert len(calls) == 1, key
        assert _passes_migrate_false(calls[0]) is expected, key


def test_the_check_sees_a_new_opener_by_name_or_attribute() -> None:
    code = (
        "def sneaky(path):\n    return Database(path)\n"
        "def also(path):\n    return db.Database(path)\n"
        "def fine(path):\n    return other(path)\n"
    )
    found = constructors(code)
    assert set(found) == {"sneaky", "also"}
    assert not _passes_migrate_false(found["sneaky"][0])
