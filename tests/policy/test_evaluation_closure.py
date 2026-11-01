"""AD-30 section 8, the transitive half: nothing the evaluation package reaches may start reaching
a chat module through a NEW import.

`test_evaluation_boundary.py` checks what `pa.evaluation` imports itself. The evaluated conditions
also run code from the rest of `pa`, and some of that code already imports chat-side modules
(the owner router, for one). Those edges exist today; they are listed below as the baseline and
may only shrink. A new import, anywhere in what the evaluation package can reach, that lands on a
chat module fails this test: either the import is wrong, or the module it sits in must stop being
reachable from the evaluation, or a reviewer adds the edge here on purpose, in the same commit,
with the reason.

The graph is static: every `import` and `from ... import` in a file, at any depth, except those
under `if TYPE_CHECKING:` (they never run).
"""

from __future__ import annotations

import ast
from collections import deque
from pathlib import Path

from tests.policy.test_evaluation_boundary import is_chat_module

SRC = Path(__file__).resolve().parents[2] / "src"
ROOT = "pa.evaluation"

# (importing module, chat module it imports) as of S0b. Shrink it, never grow it silently.
# Reason for the current edges: the evaluation harness drives the real owner router for a
# simulated owner's approval, and the router imports the chat-side helpers it shares with the
# Telegram chat. None of these modules is run by an evaluated condition's model path.
BASELINE: frozenset[tuple[str, str]] = frozenset(
    {
        # harness -> owner_router -> skills.chat (and, through it, agents.chat_slots)
        ("pa.channel.owner_router", "pa.skills.chat"),
        # harness -> owner_router / commands -> the fencing helper of the ask path
        ("pa.channel.owner_router", "pa.agents.ask_text"),
        ("pa.channel.commands", "pa.agents.ask_text"),
    }
)


def module_name(path: Path) -> str:
    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def all_modules() -> dict[str, Path]:
    return {module_name(p): p for p in sorted((SRC / "pa").rglob("*.py"))}


def runtime_imports(tree: ast.Module) -> set[str]:
    """Dotted names a module imports, without the ones under `if TYPE_CHECKING:`."""
    found: set[str] = set()

    def visit(nodes: list[ast.stmt]) -> None:
        for node in nodes:
            if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
                visit(node.orelse)
                continue
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                found.add(node.module)
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
            for field in ("body", "orelse", "finalbody", "handlers"):
                inner = getattr(node, field, None)
                if isinstance(inner, list):
                    visit([n for n in inner if isinstance(n, ast.stmt)])
                    for handler in inner:
                        if isinstance(handler, ast.ExceptHandler):
                            visit(handler.body)

    visit(tree.body)
    return found


def edges() -> tuple[dict[str, set[str]], set[str]]:
    """The import graph between `pa` modules, and the modules reachable from `pa.evaluation`."""
    modules = all_modules()
    graph: dict[str, set[str]] = {}
    for name, path in modules.items():
        graph[name] = {
            m for m in runtime_imports(ast.parse(path.read_text("utf-8"))) if m in modules
        }
    reachable: set[str] = set()
    queue = deque(name for name in modules if name == ROOT or name.startswith(ROOT + "."))
    while queue:
        name = queue.popleft()
        if name in reachable:
            continue
        reachable.add(name)
        queue.extend(graph.get(name, ()))
        # Importing `a.b.c` runs the packages `a` and `a.b` first.
        parts = name.split(".")
        queue.extend(
            ".".join(parts[:i]) for i in range(1, len(parts)) if ".".join(parts[:i]) in modules
        )
    return graph, reachable


def chat_edges() -> set[tuple[str, str]]:
    graph, reachable = edges()
    return {
        (name, target)
        for name in reachable
        if not is_chat_module(name)  # an edge inside the chat side is not a way in
        for target in graph[name]
        if is_chat_module(target)
    }


def test_the_graph_sees_the_evaluation_package_and_a_real_chat_module() -> None:
    graph, reachable = edges()
    assert "pa.evaluation.runner" in reachable and "pa.evaluation.sut_freeze" in reachable
    assert "pa.skills.chat" in graph and "pa.memory.notes" in graph
    assert "pa.actions.policy" in reachable


def test_no_new_import_from_what_the_evaluation_reaches_lands_on_a_chat_module() -> None:
    found = chat_edges()
    new = sorted(found - BASELINE)
    assert not new, (
        "a module reachable from pa.evaluation now imports a chat module: "
        f"{new}. Remove the import, or add the edge to BASELINE with the reason."
    )


def test_the_baseline_has_no_edge_that_no_longer_exists() -> None:
    gone = sorted(BASELINE - chat_edges())
    assert not gone, f"remove these from BASELINE, the imports are gone: {gone}"


def test_the_checker_finds_an_edge_in_a_synthetic_graph() -> None:
    tree = ast.parse(
        "import os\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from pa.memory.notes import OwnerNotes\n"
        "def f():\n    from pa.agents.chat_context import build\n"
        "try:\n    import pa.skills.chat\nexcept ImportError:\n    pass\n"
    )
    found = runtime_imports(tree)
    assert "pa.agents.chat_context" in found and "pa.skills.chat" in found
    assert "pa.memory.notes" not in found  # type-checking only
