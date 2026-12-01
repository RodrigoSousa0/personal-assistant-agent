"""Static boundaries of the personal-procedure modules (H-3: skills are data, never authority).

These read the source of `pa.skills` and fail if a module gains a way to run code, reach the
network, add a tool or hand a model more than one typed output.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "src" / "pa" / "skills"
MODULES = sorted(p for p in SKILLS.glob("*.py") if p.name != "__init__.py")
NEW_MODULES = [p for p in MODULES if p.name != "context.py"]
FORBIDDEN_IMPORTS = {
    "subprocess",
    "os",
    "importlib",
    "socket",
    "httpx",
    "urllib",
    "playwright",
    "fastmcp",
    "shutil",
    "ctypes",
    "pickle",
    "runpy",
}
FORBIDDEN_PREFIXES = ("pa.browser", "pa.connectors", "pa.mcp_servers", "pa.ops", "pa.channel")
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open"}


def tree_of(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def imported_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_skill_modules_exist() -> None:
    assert {p.name for p in NEW_MODULES} >= {
        "learning.py",
        "registry.py",
        "selection.py",
        "skillmd.py",
    }


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_skill_module_runs_code_reaches_out_or_touches_a_provider(path: Path) -> None:
    tree = tree_of(path)
    for name in imported_names(tree):
        assert name.split(".")[0] not in FORBIDDEN_IMPORTS, f"{path.name} imports {name}"
        assert not name.startswith(FORBIDDEN_PREFIXES), f"{path.name} imports {name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name} calls {node.func.id}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_skill_module_defines_a_tool_or_toolset(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for marker in ("@agent.tool", "toolsets", "Tool(", "FunctionToolset", "MCPToolset"):
        assert marker not in text, f"{path.name} mentions {marker}"


def test_an_owner_consent_is_made_in_one_place() -> None:
    """The consent that lets an effect skill be switched on is a sealed value. Only the registry
    defines it and only the owner view (`/skills enable`, D11.7g) calls it; no agent, channel,
    worker or connector module makes or imports it."""
    root = SKILLS.parent
    users = {
        p.relative_to(root).as_posix()  # the same on Windows and POSIX
        for p in root.rglob("*.py")
        if "issue_owner_consent" in p.read_text(encoding="utf-8")
        or "OwnerConsent(" in p.read_text(encoding="utf-8")
    }
    assert users == {"skills/registry.py", "skills/listing.py"}


def _imports_listing(path: Path) -> bool:
    """Does this file import `pa.skills.listing` (or `listing` from `pa.skills`) in any form?"""
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.Import) and any(
            alias.name == "pa.skills.listing" for alias in node.names
        ):
            return True
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        if module == "pa.skills.listing" or (node.level > 0 and module.endswith("listing")):
            return True
        names_it = any(alias.name == "listing" for alias in node.names)
        if names_it and (module == "pa.skills" or (node.level > 0 and module in ("", "skills"))):
            return True
    return False


def test_only_the_owners_own_surfaces_import_the_skill_switches() -> None:
    """D11.7g (H-3 as amended by AD-30): `SkillListing.switch` is the one caller of
    `issue_owner_consent`, and the only modules that import it are the Telegram loop, the terminal
    channel and program, and the one-tap workflow switch-on (AD-33 part 2, whose tap handler hands
    it the context the transport built from the owner's own channel), and the confirmation desk
    (H1b-C), which switches on exactly the offered version only after the owner's typed app code
    for it (a loopback session reaches the desk, never a tool or an agent). The worker, the
    agents, the connectors and the learning code never import it, so nothing but an owner command
    can turn a learned skill on. The check reads the syntax tree, so
    `from pa.skills import listing` and `import pa.skills.listing as x` count too."""
    root = SKILLS.parent
    importers = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if _imports_listing(p)}
    assert importers == {
        "channel/held_changes.py",
        "channel/inbound.py",
        "channel/workflow_switch.py",
        "cli/local_channel.py",
        "cli/program.py",
    }


def test_the_import_check_catches_every_spelling(tmp_path: Path) -> None:
    spellings = {
        "a.py": "from pa.skills.listing import SkillListing\n",
        "b.py": "from pa.skills import listing\n",
        "c.py": "import pa.skills.listing as switches\n",
        "d.py": "def f():\n    from pa.skills import listing as x\n",
        "e.py": "from .listing import SkillListing\n",
        "f.py": "from pa.skills.registry import SkillRegistry\n",
    }
    for name, source in spellings.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    found = {name for name in spellings if _imports_listing(tmp_path / name)}
    assert found == {"a.py", "b.py", "c.py", "d.py", "e.py"}


def test_the_switch_is_refused_unless_the_context_is_an_owner_channel() -> None:
    """The code path that mints the consent checks the channel before anything else."""
    text = (SKILLS / "listing.py").read_text(encoding="utf-8")
    for method in ("def switch", "def delete", "def render", "def detail"):
        body = text.split(method, 1)[1].split("\n    def ", 1)[0]
        assert "require_owner_channel(ctx)" in body, method


def test_the_learning_role_is_tool_free_and_typed() -> None:
    calls = [
        node
        for node in ast.walk(tree_of(SKILLS / "learning.py"))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Agent"
    ]
    assert len(calls) == 1
    assert {k.arg for k in calls[0].keywords} == {"output_type", "instructions", "retries"}
    retries = next(k.value for k in calls[0].keywords if k.arg == "retries")
    assert isinstance(retries, ast.Constant) and retries.value == 0


def test_selection_and_registry_involve_no_model() -> None:
    for name in ("selection.py", "registry.py", "skillmd.py"):
        assert not any(
            n.startswith(("pydantic_ai", "openai", "pa.agents"))
            for n in imported_names(tree_of(SKILLS / name))
        ), name


def test_only_the_registry_writes_the_catalog_tables() -> None:
    owned = (
        "skill_pointers",
        "skill_catalog_heads",
        "skill_activation_audit",
        "chat_skills",
        "chat_skill_history",
        "chat_skill_derivations",
    )
    for path in NEW_MODULES:
        if path.name == "registry.py":
            continue
        text = path.read_text(encoding="utf-8")
        for table in owned:
            assert f"INTO {table}" not in text and f"UPDATE {table}" not in text, path.name


# --- AD-30: the chat scope ---------------------------------------------------------------------

WRITES = ("INSERT INTO {t}", "INSERT OR IGNORE INTO {t}", "UPDATE {t}", "DELETE FROM {t}")


def sources_writing(table: str) -> set[str]:
    """Every module under src/pa whose text writes `table` (a literal SQL statement)."""
    root = SKILLS.parent
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if any(w.format(t=table) in p.read_text(encoding="utf-8") for w in WRITES)
    }


def test_the_model_writes_chat_skills_through_the_registry_api_and_nowhere_else() -> None:
    """AD-30 5.1: a text-only skill is the one thing in the skill system a model may write, and
    only through `SkillRegistry.write_chat_skill` / `remove_chat_skill`. No other module holds the
    SQL that changes the chat-scope tables, so there is no second door."""
    for table in ("chat_skills", "chat_skill_history", "chat_skill_derivations"):
        assert sources_writing(table) == {"skills/registry.py"}, table


def test_the_chat_skill_api_has_no_way_to_name_a_capability_a_tool_or_a_consent() -> None:
    import inspect

    from pa.skills.registry import SkillRegistry

    for method in (SkillRegistry.write_chat_skill, SkillRegistry.remove_chat_skill):
        names = set(inspect.signature(method).parameters)
        assert not {n for n in names if any(w in n for w in ("capab", "tool", "consent"))}, names
    tree = tree_of(SKILLS / "registry.py")
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name in {"write_chat_skill", "parse_chat_skill_md"}
    }
    assert set(functions) == {"write_chat_skill", "parse_chat_skill_md"}
    for node in functions.values():
        called = {
            n.func.id
            for n in ast.walk(node)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        assert not called & {"issue_owner_consent", "OwnerConsent", "is_effect_bearing", "spec_for"}


def test_a_chat_skill_never_reaches_the_procedure_catalog_tables() -> None:
    """The write path for a chat skill must not touch the procedure catalog: the statements that
    write `chat_skills` sit in functions that mention none of the procedure tables."""
    tree = tree_of(SKILLS / "registry.py")
    procedure_tables = (
        "skill_versions",
        "skill_pointers",
        "skill_catalog_heads",
        "episode_skill_pins",
    )
    source = (SKILLS / "registry.py").read_text(encoding="utf-8")
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in {"remove_chat_skill", "chat_skills"}:
            text = ast.get_source_segment(source, node) or ""
            assert not any(t in text for t in procedure_tables), node.name


def test_the_owner_notes_tables_are_written_by_the_notes_service_only() -> None:
    for table in ("owner_notes", "owner_note_history", "owner_note_derivations"):
        assert sources_writing(table) == {"memory/notes.py"}, table


def test_nothing_that_runs_without_the_owner_imports_the_workflow_switch_on() -> None:
    """AD-33 part 2: the owner's tap is the consent. The worker, the agents, the connectors, the
    ingest and learning code never import `pa.channel.workflow_switch`; only the owner's channel
    (the tap handler, the skill book it holds) and the supervisor's notice step (which only sends
    the notice) do."""
    root = SKILLS.parent
    importers = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(tree_of(path)):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if any(n.endswith("workflow_switch") for n in names):
                importers.add(path.relative_to(root).as_posix())
    assert importers == {
        "channel/skill_confirm.py",
        "channel/tap_handler.py",
        "ops/runtime.py",
    }


def test_the_sweep_that_offers_a_workflow_never_calls_activate() -> None:
    """The supervisor's step reads the registry and sends a notice: `offer_pending` and
    `pending_versions` contain no call to `activate`, `issue_owner_consent` or a switch."""
    tree = tree_of(SKILLS.parent / "channel" / "workflow_switch.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in {
            "offer_pending",
            "pending_versions",
            "_present",
            "render_notice",
        }:
            called = {
                n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                for n in ast.walk(node)
                if isinstance(n, ast.Call)
            }
            assert not called & {
                "activate",
                "issue_owner_consent",
                "switch_on",
                "switch_on_offered",
                "rollback",
            }, node.name


def _called_names(tree: ast.AST) -> set[str]:
    called: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            called.add(
                n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            )
        elif isinstance(n, ast.ImportFrom):
            called.update(alias.name for alias in n.names)
    return called


FORBIDDEN_SWITCHES = {
    "activate",
    "issue_owner_consent",
    "OwnerConsent",
    "switch_on",
    "switch_on_offered",
    "rollback",
}


@pytest.mark.parametrize("name", ["validation.py", "background.py"])
def test_the_development_validator_and_the_idle_pass_never_activate(name: str) -> None:
    """AD-33 part 2 (owner decision 8 Nov): John drafts and tests alone, the owner's Switch-on tap
    is the only activation. Neither module calls or imports `activate`, a consent or a switch."""
    path = SKILLS / name
    assert not _called_names(tree_of(path)) & FORBIDDEN_SWITCHES, name
    if name == "validation.py":
        assert "set_learning_policy" not in _called_names(tree_of(path))
    assert "issue_owner_consent" not in path.read_text(encoding="utf-8")


def test_the_supervisor_step_that_drafts_and_tests_never_activates() -> None:
    tree = tree_of(SKILLS.parent / "ops" / "runtime.py")
    steps = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_skill_work_step"
    ]
    assert len(steps) == 1
    assert not _called_names(steps[0]) & FORBIDDEN_SWITCHES


def test_validation_involves_no_model() -> None:
    for name in ("validation.py",):
        assert not any(
            n.startswith(("pydantic_ai", "openai", "pa.agents"))
            for n in imported_names(tree_of(SKILLS / name))
        ), name


def test_the_whole_supervisor_never_activates_or_switches_on() -> None:
    """Nothing in `ops/runtime.py` calls `activate`, a switch or a consent: the owner's tap path
    lives in the channel modules, never in the supervisor."""
    tree = tree_of(SKILLS.parent / "ops" / "runtime.py")
    assert not _called_names(tree) & (FORBIDDEN_SWITCHES | {"set_learning_policy"})


@pytest.mark.parametrize(
    "name", ["signals.py", "review.py", "curator.py", "upkeep.py", "draft.py", "trace_hooks.py"]
)
def test_the_action_workflow_passes_that_run_alone_never_activate_or_use_a_consent(
    name: str,
) -> None:
    """AD-35, as AD-33 for skills: drafting, reviewing and curating run without the owner and
    never switch anything on. Only the check pass (a `reads` workflow, by its own rule), the
    lifecycle and the owner's command do."""
    path = SKILLS.parent / "action_workflows" / name
    assert not _called_names(tree_of(path)) & FORBIDDEN_SWITCHES, name
    assert "issue_owner_consent" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["signals.py", "review.py", "curator.py", "upkeep.py"])
def test_the_upkeep_modules_involve_no_model(name: str) -> None:
    path = SKILLS.parent / "action_workflows" / name
    assert not any(
        n.startswith(("pydantic_ai", "openai", "anthropic", "pa.agents"))
        for n in imported_names(tree_of(path))
    ), name
