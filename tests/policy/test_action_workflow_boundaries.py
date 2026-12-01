"""AD-35, D7.6a: learned action workflows add no capability (static rules over the package).

Every module is classified, none imports a browser, shell, network client or connector, none runs
dynamic code or takes an owner, URL or script from a caller, no module but `chat_tool.py` registers
a tool, only `store.py` writes the active state, only `channel/held_changes.py` names the
owner-code way of switching on, the passes that run without the owner never import `pa.channel`, and
the web workflow package and the evaluation never import this one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PA = Path(__file__).resolve().parents[2] / "src" / "pa"
PACKAGE = PA / "action_workflows"

# One module per line so that a later slice adds its own line without touching another's.
CLASSES: dict[str, str] = {
    "__init__.py": "record",
    "report.py": "record",
    "held.py": "offer",
    "offers.py": "offer",
    "store.py": "store",
    "lifecycle.py": "store",
    "services.py": "store",
    "traces.py": "trace",
    "trace_hooks.py": "trace",
    "tracing.py": "trace",
    "admission.py": "draft",
    "distil.py": "draft",
    "hooks.py": "trace",
    "runner.py": "run",
    "invoker.py": "run",
    "chooser.py": "run",
    "memory.py": "run",
    "pack.py": "run",
    "chat_hooks.py": "run",
    "chat_tool.py": "run",
    "check.py": "run",
    "draft.py": "draft",
    "idle.py": "draft",
    "upkeep.py": "upkeep",
    "signals.py": "upkeep",
    "review.py": "upkeep",
    "curator.py": "upkeep",
    "commands_service.py": "upkeep",
    "eval_families.py": "upkeep",
    "eval_score.py": "upkeep",
}
FORBIDDEN_IMPORTS = {
    "subprocess",
    "os",
    "importlib",
    "socket",
    "httpx",
    "urllib.request",
    "requests",
    "aiohttp",
    "shutil",
    "ctypes",
    "pickle",
    "runpy",
    "playwright",
    "fastmcp",
    "mcp",
}
FORBIDDEN_PREFIXES = (
    "pa.connectors",
    "pa.browser",
    "pa.workflows",
    "pa.mcp",  # pa.mcp_servers and pa.mcp_client: a workflow step is never an MCP tool
    "pa.web",
)
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "getattr", "setattr", "open"}
BANNED_ARGUMENTS = {"owner", "owner_id", "url", "uri", "href", "script", "code", "html"}
NO_CHANNEL = {  # they run without the owner
    "draft.py",
    "check.py",
    "upkeep.py",
    "signals.py",
    "review.py",
    "curator.py",
}
# The one pass that may read `deps.channel`: it sends the single notice of a reads workflow it
# switched on, and only to name where an Undo could not be held (D7.6c). Nothing reads `undos`.
CHANNEL_READERS: dict[str, set[str]] = {"check.py": {"channel"}}
# Upkeep makes no model call and asks the owner nothing: it reads neither the model, its lock nor
# the offers off the deps object.
UPKEEP = {"upkeep.py", "signals.py", "review.py", "curator.py"}

MODULES = sorted(PACKAGE.glob("*.py"))


def tree_of(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def imported(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def test_every_module_is_classified() -> None:
    found = {p.name for p in MODULES}
    assert found <= set(CLASSES), f"classify these in CLASSES: {sorted(found - set(CLASSES))}"
    assert found >= set(CLASSES) - {"chat_tool.py"}  # D7.6c adds chat_tool.py
    assert set(CLASSES.values()) <= {"record", "store", "trace", "run", "draft", "offer", "upkeep"}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_module_imports_a_shell_network_browser_or_connector(path: Path) -> None:
    names = imported(tree_of(path))
    assert not names & FORBIDDEN_IMPORTS, names & FORBIDDEN_IMPORTS
    assert not {n for n in names if n.startswith(FORBIDDEN_PREFIXES)}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_module_runs_dynamic_code_or_takes_an_owner_url_or_script(path: Path) -> None:
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}: {node.func.id}()"
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not node.name.startswith(
            "_"
        ):
            args = {a.arg for a in (*node.args.args, *node.args.kwonlyargs)}
            assert not args & BANNED_ARGUMENTS, f"{path.name}:{node.name} takes {args}"


def test_only_chat_tool_registers_a_tool() -> None:
    for path in MODULES:
        if path.name == "chat_tool.py":
            continue
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                assert name != "Tool" and not name.endswith((".Tool", ".tool", ".tool_plain")), (
                    f"{path.name} registers a tool"
                )
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for decorator in node.decorator_list:
                    assert "tool" not in ast.unparse(decorator).lower(), path.name


def test_only_the_store_writes_the_active_state() -> None:
    for path in MODULES:
        text = path.read_text(encoding="utf-8")
        assert "'active'" not in text or path.name == "store.py", path.name


def test_only_the_desk_names_the_owner_code_way() -> None:
    """`ActivationVia.OWNER_CODE` is the spent one-use code: nothing but the held-change desk may
    name it (the store checks it, `core` defines it, tests use it)."""
    users = {
        path.relative_to(PA).as_posix()
        for path in PA.rglob("*.py")
        if "OWNER_CODE" in path.read_text(encoding="utf-8")
    }
    assert users <= {
        "core/action_workflows.py",
        "action_workflows/store.py",
        "channel/held_changes.py",
    }, users


@pytest.mark.parametrize("name", sorted(NO_CHANNEL))
def test_the_passes_that_run_without_the_owner_never_import_the_channel(name: str) -> None:
    path = PACKAGE / name
    assert not {n for n in imported(tree_of(path)) if n.startswith("pa.channel")}


def test_the_web_workflows_and_the_evaluation_never_import_this_package() -> None:
    for folder in ("workflows", "evaluation", "browser"):
        for path in (PA / folder).rglob("*.py"):
            assert not {n for n in imported(tree_of(path)) if n.startswith("pa.action_workflows")}


def test_the_hooks_module_only_delegates() -> None:
    for node in tree_of(PACKAGE / "hooks.py").body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            calls = [n for n in ast.walk(node) if isinstance(n, ast.Call)]
            assert len(node.body) <= 2 and len(calls) == 1, node.name


def test_importers_of_the_offers_module_are_the_desk_the_skill_book_and_the_wiring() -> None:
    importers = {
        path.relative_to(PA).as_posix()
        for path in PA.rglob("*.py")
        if PACKAGE not in path.parents
        and any(n.startswith("pa.action_workflows.offers") for n in imported(tree_of(path)))
    }
    # `ops/awf_wiring.py` builds the one `HeldOffers` over the shared book (D7.6w).
    allowed = {"channel/held_changes.py", "channel/skill_confirm.py", "ops/awf_wiring.py"}
    assert importers <= allowed, importers


@pytest.mark.parametrize("name", sorted(NO_CHANNEL))
def test_the_passes_that_run_without_the_owner_never_read_the_channel_or_the_undo_book(
    name: str,
) -> None:
    """`IdleDeps` still carries `channel` and `undos`, so the import rule alone is not enough: a
    pass that runs with no owner in the loop must not read either one off the deps object."""
    attributes = {n.attr for n in ast.walk(tree_of(PACKAGE / name)) if isinstance(n, ast.Attribute)}
    banned = {"channel", "undos"} - CHANNEL_READERS.get(name, set())
    assert not attributes & banned, f"{name} reads {attributes & banned}"


def test_only_the_check_the_lifecycle_the_store_and_core_name_the_automatic_way() -> None:
    """`ActivationVia.AUTO_READS` switches a `reads` workflow on without the owner; nothing but the
    check pass that earns it, the lifecycle that applies it, the store that checks it and core that
    defines it may name it (tests use it)."""
    users = {
        path.relative_to(PA).as_posix()
        for path in PA.rglob("*.py")
        if "AUTO_READS" in path.read_text(encoding="utf-8")
    }
    assert users <= {
        "core/action_workflows.py",
        "action_workflows/store.py",
        "action_workflows/check.py",
        "action_workflows/lifecycle.py",
    }, users


def test_f9_the_runner_reaches_only_step_tools_never_the_whole_tool_table() -> None:
    """A step names a `StepTool` or a `UseTarget`, and the invoker indexes by those members: the
    edit tools of `TOOL_FUNCTIONS` (memory, skill, source switches, sites) are out of reach, and no
    module of the package walks or looks up that table by a name from outside."""
    from pa.action_workflows.invoker import BODIES
    from pa.agents.chat_tools import TOOL_FUNCTIONS
    from pa.core.action_workflows import StepTool, UseTarget

    assert all(isinstance(key, StepTool | UseTarget) for key in BODIES)
    assert {k for k in BODIES if isinstance(k, StepTool)} == set(StepTool)
    unreachable = {"memory", "skill", "source_set", "site_add"}
    assert unreachable <= set(TOOL_FUNCTIONS)  # they exist, and the invoker cannot reach them
    assert not {fn.__name__ for fn in BODIES.values()} & unreachable
    for path in MODULES:
        parents = {c: n for n in ast.walk(tree_of(path)) for c in ast.iter_child_nodes(n)}
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.Name) and node.id == "TOOL_FUNCTIONS":
                parent = parents.get(node)
                if path.name != "invoker.py":
                    assert parent is None or isinstance(parent, ast.ImportFrom | ast.alias), (
                        f"{path.name} reads the whole tool table"
                    )
    uses = [
        n
        for n in ast.walk(tree_of(PACKAGE / "invoker.py"))
        if isinstance(n, ast.Subscript) and ast.unparse(n.value) == "TOOL_FUNCTIONS"
    ]
    assert [ast.unparse(n.slice) for n in uses] == ["tool.value"]  # one StepTool-keyed lookup


@pytest.mark.parametrize("name", sorted(UPKEEP))
def test_upkeep_never_reads_the_model_its_lock_or_the_offers(name: str) -> None:
    attributes = {n.attr for n in ast.walk(tree_of(PACKAGE / name)) if isinstance(n, ast.Attribute)}
    banned = {"model", "model_lock", "offers"}
    assert not attributes & banned, f"{name} reads {attributes & banned}"
