"""AD-30 section 8: the evaluated conditions (B0 to B3, C0) are frozen and the chat agent has its
own evaluation, so `pa.evaluation` must not import a chat module, now or when the chat agent
grows. A chat change can then never move an evaluated number.

The check is on what each evaluation module imports itself (an `import` or `from ... import`
statement, aliased or not, at any depth in the file). The shared helpers that other roles also use
(for example `pa.agents.ask_text`'s fencing) reach the evaluation package through modules that are
not chat modules; that is a known, narrower dependency, not covered here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

EVALUATION = Path(__file__).resolve().parents[2] / "src" / "pa" / "evaluation"
MODULES = sorted(EVALUATION.glob("*.py"))

# Whole modules (and anything below them) that belong to the chat agent.
BANNED_MODULES = (
    "pa.channel.chat_tools",
    "pa.agents.chat_slots",
    "pa.agents.chat_context",
    "pa.agents.ask_sources",
    "pa.agents.ask",
    "pa.agents.ask_memory",
    "pa.agents.ask_text",
    "pa.memory.notes",
    "pa.skills.chat",
    # Added with D4.17c/d: the modules the chat path gained or kept under new names. Not
    # `pa.channel.conversation_text`: it is the wording of the slash commands /new and /forget,
    # which `pa.channel.commands` (driven by the evaluation harness) shares with the chat.
    "pa.agents.evidence",
    "pa.agents.prepared_offers",
    "pa.agents.shipped_skills",
    "pa.channel.confirmations",
    "pa.channel.tap_handler",
    "pa.channel.fallback_text",
    "pa.skills.listing",
    "pa.ops.ask_compose",
)
# Prefixes for modules that do not exist yet (`pa.agents.chat*` is the future chat agent).
BANNED_PREFIXES = ("pa.agents.chat", "pa.agents.ask", "pa.channel.chat")
# Names of the chat-skill registry API (the registry module itself is shared with the study).
BANNED_NAMES = {
    "write_chat_skill",
    "remove_chat_skill",
    "chat_skills",
    "get_chat_skill",
    "chat_skill_history",
    "parse_chat_skill_md",
    "ChatSkill",
    "ChatSkillWrite",
    "OwnerNotes",
    "render_notes",
}


def imported(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The dotted modules a file imports (a `from pa.agents import ask` counts as
    `pa.agents.ask`) and every name it imports."""
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            for alias in node.names:
                modules.add(f"{node.module}.{alias.name}")
                names.add(alias.name)
    return modules, names


def is_chat_module(name: str) -> bool:
    return any(
        name == banned or name.startswith(banned + ".") for banned in BANNED_MODULES
    ) or name.startswith(BANNED_PREFIXES)


def test_the_evaluation_package_exists() -> None:
    assert {p.name for p in MODULES} >= {"freeze.py", "runner.py", "harness.py", "conditions.py"}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_evaluation_module_imports_a_chat_module_or_the_chat_skill_api(path: Path) -> None:
    modules, names = imported(ast.parse(path.read_text(encoding="utf-8")))
    chat = sorted(m for m in modules if is_chat_module(m))
    assert not chat, f"{path.name} imports chat module(s): {chat}"
    assert not names & BANNED_NAMES, f"{path.name} imports {sorted(names & BANNED_NAMES)}"


def test_the_checker_itself_catches_each_way_of_importing_a_chat_module() -> None:
    cases = [
        "import pa.agents.chat_slots",
        "from pa.agents import chat_slots",
        "from pa.agents.chat_context import build",
        "from pa.agents.chatty import x",  # a future chat* module
        "from pa.agents import ask",
        "from pa.agents.ask_sources import read",
        "import pa.memory.notes as n",
        "from pa.memory import notes",
        "from pa.channel import chat_tools",
        "from pa.skills.chat import ChatSkills",
        "from pa.skills.registry import write_chat_skill",
        "def f():\n    from pa.memory.notes import OwnerNotes",
    ]
    for source in cases:
        modules, names = imported(ast.parse(source))
        assert any(is_chat_module(m) for m in modules) or names & BANNED_NAMES, source


def test_the_checker_lets_the_shared_modules_through() -> None:
    allowed = [
        "from pa.skills.registry import SkillRegistry",
        "from pa.agents.roles import RoleName",
        "from pa.agents.runtime import run_role",
        "from pa.memory.retrieval import search",
        "from pa.actions.policy import POLICY_REVISION",
    ]
    for source in allowed:
        modules, names = imported(ast.parse(source))
        assert not any(is_chat_module(m) for m in modules), source
        assert not names & BANNED_NAMES, source


def test_the_system_under_test_freeze_names_no_chat_role() -> None:
    from pa.evaluation.freeze import EVALUATION_ROLES

    assert not [role for role in EVALUATION_ROLES if "chat" in role or role.startswith("ask")]
