"""D5.8: where web search may exist (AD-30 6, 8).

- It is reachable from the chat agent only: the tools are built in one place, and no triage,
  extraction, preparation, specialist, worker or evaluation module imports the search modules.
- The one regular-expression module of the path is a structural data-loss guard, allowlisted here
  with its reason; the chat tools (`agents/chat_web.py`) are in the no-regex list of
  `test_chat_boundaries.py`.
- The one outbound host is a constant in one file.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from pa.agents.agent_template import john_template
from pa.agents.chat_web import WEB_TOOL_NAMES
from pa.agents.roles import ROLE_CARDS, RoleName

PA = Path(__file__).resolve().parents[2] / "src" / "pa"
TEMPLATES = PA / "agents" / "templates"

SEARCH_MODULES = ("pa.web.search", "pa.connectors.tavily", "pa.agents.chat_web")

# Modules that may import a search module. Each says why; a new entry is a review decision.
IMPORTERS: dict[str, str] = {
    "agents/chat.py": "builds the chat agent's tool list (the only `web_tools()` call)",
    "agents/chat_tools.py": "ChatEnv holds the service; the skill view checks it is ready",
    "agents/chat_web.py": "the tools themselves",
    "action_workflows/invoker.py": "a web_search step calls the same tool body (AD-35, D7.6c)",
    "app.py": "builds the process's service and the pack's skill lines",
    "cli/program.py": "the web-search line of `john status`",
    "cli/views.py": "the web-search line of `john status`",
    "ops/ask_compose.py": "carries the service from the process to the chat environment",
    "ops/app_setup.py": "the app's setup (AD-40): stores the key, as `john onboard web`",
    "ops/onboard.py": "`john onboard web`: stores the key",
    "web/search.py": "the service",
    "agents/chat_state.py": "annotation only (TYPE_CHECKING): the per-turn hit table",
}

# The only module of the web-search path that uses `re`. It strips shapes of personal data (an
# e-mail address, an IBAN, a phone or card digit run) from a query before it leaves the machine.
# That is a data-loss guard on characters, not routing or checking of wording (AD-30 2): it reads no
# word of any language and decides nothing about what the owner meant.
STRUCTURAL_GUARD_ALLOWLIST: dict[str, str] = {
    "web/search.py": "query scrubbing: e-mail, IBAN and digit-run shapes, not words",
}


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def relative(path: Path) -> str:
    return path.relative_to(PA).as_posix()


def test_only_the_listed_modules_import_a_search_module() -> None:
    offenders: dict[str, set[str]] = {}
    for path in sorted(PA.rglob("*.py")):
        hit = {m for m in imports_of(path) if m in SEARCH_MODULES}
        if hit and relative(path) not in IMPORTERS:
            offenders[relative(path)] = hit
    assert offenders == {}, offenders


def test_the_allowlist_has_no_stale_entry() -> None:
    for module in IMPORTERS:
        assert (PA / module).is_file(), module


def test_the_evaluation_package_imports_no_search_module() -> None:
    for path in sorted((PA / "evaluation").glob("*.py")):
        assert not {m for m in imports_of(path) if m in SEARCH_MODULES}, path.name


def test_the_web_tools_are_built_only_by_the_chat_agent() -> None:
    callers = [
        relative(path)
        for path in sorted(PA.rglob("*.py"))
        if any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "web_tools"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    ]
    assert callers == ["agents/chat.py"]


def test_no_agent_template_but_the_chat_skill_names_a_web_tool() -> None:
    """A registry check over every role's template: triage, extraction, digest, owner facts and the
    chat template itself list no web tool (the skill file offers them, after a view)."""
    assert not set(WEB_TOOL_NAMES) & set(john_template().tools)
    for path in sorted(TEMPLATES.glob("*.agent.md")):
        text = path.read_text(encoding="utf-8")
        assert not any(name in text for name in WEB_TOOL_NAMES), path.name


def test_only_roles_that_hold_tools_could_ever_be_given_one() -> None:
    """The tool-free roles stay tool-free, so none can be handed `web_search`."""
    free = {card.role for card in ROLE_CARDS.values() if card.tool_calls_limit == 0}
    assert {
        RoleName.TRIAGE,
        RoleName.SKILL_AUTHOR,
        RoleName.LABELLER,
        RoleName.OWNER_FACTS,
        RoleName.DIGEST,
    } <= free


@pytest.mark.parametrize("module", sorted(SEARCH_MODULES))
def test_regex_is_confined_to_the_allowlisted_structural_guard(module: str) -> None:
    path = PA / (module.removeprefix("pa.").replace(".", "/") + ".py")
    uses_re = "re" in imports_of(path)
    assert uses_re == (relative(path) in STRUCTURAL_GUARD_ALLOWLIST), relative(path)


def test_the_guards_patterns_are_shapes_not_words() -> None:
    """No pattern of the guard holds a run of three letters: it cannot name a word of any
    language, only character classes, separators and digits."""
    tree = ast.parse((PA / "web" / "search.py").read_text(encoding="utf-8"))
    patterns = [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]
    # An adjacent-string pattern is one Constant after parsing; this module has four patterns.
    assert len(patterns) >= 4
    for pattern in patterns:
        stripped = re.sub(r"\\.", "", pattern)
        assert not re.findall(r"[A-Za-z]{3,}", stripped.replace("A-Za-z", "")), pattern


def test_the_one_outbound_host_is_written_in_one_file() -> None:
    """The host is a constant of the client; no other module spells an address for it (display
    text such as the status line may name the host, but never as a URL)."""
    defined: list[str] = []
    urls: list[str] = []
    for path in sorted(PA.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value == "api.tavily.com":
                    defined.append(relative(path))
                if "tavily" in node.value and node.value.startswith(("http://", "https://")):
                    urls.append(relative(path))
    assert "connectors/tavily.py" in defined
    assert urls == []


def test_setup_doc_names_the_host_and_what_is_sent() -> None:
    text = (PA.parents[1] / "docs" / "setup.md").read_text(encoding="utf-8")
    assert "api.tavily.com" in text and "john onboard web" in text
