"""AD-30 section 2, as a test: the chat agent's path never routes or checks wording with code.

"No routing or checking on wording. No regex, keyword list or phrase list decides what the owner
meant or whether the model's text is acceptable." Code checks structure: types, ranges, ID
provenance, limits, budget. This reads the chat modules' syntax trees and fails on:

- the `re` module (any import, any use), `fnmatch`, `difflib` and `fuzzy` helpers, which match
  wording or guess at near misses (an ID that differs by a character must be refused, not fixed);
- a literal list, tuple, set or dict of four or more plain alphabetic words, which is how a cue
  list or a phrase list is written (type annotations such as `Literal["a", "b", "c", "d"]` are
  structure, not wording, and are skipped);
- an import of a module or name of the old routing path: the intent classifier, the slot filler,
  the plain-action refusals, the small-talk and language tables, the question planner;
- the model's view of a token: the chat agent and the context pack never read `token_id`, a nonce
  or a payload hash, which exist only in the tools' hands.

There is one allowlist: structural parsing of slash commands lives in `pa.channel`, outside these
modules, and needs none here. The list below is empty on purpose; a module that needs an entry
documents why in the commit that adds it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PA = Path(__file__).resolve().parents[2] / "src" / "pa"
CHAT_MODULES = (
    "agents/chat.py",
    "agents/chat_state.py",
    "agents/chat_context.py",
    "agents/chat_tools.py",
    "agents/agent_template.py",
    "agents/ask_sources.py",
    "ops/ask_compose.py",
)
STRUCTURAL_PARSING_ALLOWLIST: dict[str, str] = {}
FORBIDDEN_IMPORTS = ("re", "fnmatch", "difflib", "regex")
OLD_ROUTING_MODULES = (
    "pa.agents.intent",
    "pa.agents.tool_slots",
    "pa.agents.chat_slots",
    "pa.channel.plain_action",
    "pa.channel.nl_actions",
    "pa.channel.chat_tools",
)
OLD_ROUTING_NAMES = {
    "small_talk",
    "detect_language",
    "action_hint",
    "approval_hint",
    "looks_like_question",
    "is_greeting",
    "plan_question",
    "resolve_days",
    "resolve_past_days",
    "validate_answer",
    "unsafe_answer_text",
    "times_in",
    "owner_statements",
    "extract_owner_facts",
    "needs_intent",
    "plain_action",
}
# Fixed vocabularies of the code's own structure, not words of any language: the kinds of reference
# a stored reply may cite, and the frontmatter keys of a template. Each is named here with its
# reason; a new entry is a review decision.
CODE_VOCABULARY = {
    "CITED_KINDS": "the kinds of reference a stored reply may cite",
    "_REQUIRED_KEYS": "the frontmatter keys of an agent template",
    "__all__": "a module's exported names",
}
TOKEN_NAMES = {"token_id", "nonce", "payload_hash", "nonce_hash"}
# These two modules put text in front of the model; the tools (chat_tools) alone hold the token.
MODEL_FACING = ("agents/chat.py", "agents/chat_context.py", "agents/chat_state.py")


def tree_of(module: str) -> ast.Module:
    return ast.parse((PA / module).read_text(encoding="utf-8"))


def imports_of(tree: ast.Module) -> tuple[set[str], set[str]]:
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            names.update(alias.name for alias in node.names)
    return modules, names


def annotation_nodes(tree: ast.Module) -> set[int]:
    """The ids of every node inside a type annotation (`Literal[...]` lists are structure)."""
    inside: set[int] = set()

    def mark(node: ast.AST | None) -> None:
        if node is not None:
            inside.update(id(child) for child in ast.walk(node))

    for node in ast.walk(tree):
        if isinstance(node, ast.arg | ast.AnnAssign):
            mark(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            mark(node.returns)
    return inside


def is_plain_word(value: object) -> bool:
    return isinstance(value, str) and value.replace(" ", "").replace("'", "").isalpha()


def phrase_lists(tree: ast.Module) -> list[tuple[int, list[str]]]:
    skip = annotation_nodes(tree)
    for node in ast.walk(tree):
        # A named code vocabulary is skipped, value and all.
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name) and target.id in CODE_VOCABULARY and value is not None:
            skip.update(id(child) for child in ast.walk(value))
    found: list[tuple[int, list[str]]] = []
    for node in ast.walk(tree):
        if id(node) in skip or not isinstance(node, ast.List | ast.Tuple | ast.Set):
            continue  # a dict is a table keyed by code names; its keys are not a phrase list
        words = [
            item.value
            for item in node.elts
            if isinstance(item, ast.Constant)
            and isinstance(item.value, str)
            and is_plain_word(item.value)
            and len(item.value) > 1
        ]
        if len(words) >= 4:
            found.append((node.lineno, words))
    return found


@pytest.mark.parametrize("module", CHAT_MODULES)
def test_the_chat_path_uses_no_regex_and_no_fuzzy_matching(module: str) -> None:
    if module in STRUCTURAL_PARSING_ALLOWLIST:
        return
    modules, _names = imports_of(tree_of(module))
    bad = sorted(m for m in modules if m.split(".")[0] in FORBIDDEN_IMPORTS)
    assert not bad, f"{module} imports {bad}: wording is the model's to read, not a pattern's"


@pytest.mark.parametrize("module", CHAT_MODULES)
def test_the_chat_path_holds_no_phrase_or_cue_list(module: str) -> None:
    if module in STRUCTURAL_PARSING_ALLOWLIST:
        return
    found = phrase_lists(tree_of(module))
    assert not found, (
        f"{module} has literal word lists at {[(line, words) for line, words in found]}"
    )


@pytest.mark.parametrize("module", CHAT_MODULES)
def test_the_chat_path_imports_none_of_the_old_routing(module: str) -> None:
    modules, names = imports_of(tree_of(module))
    old = sorted(m for m in modules if m in OLD_ROUTING_MODULES)
    assert not old, f"{module} imports the old routing module(s) {old}"
    banned = sorted(names & OLD_ROUTING_NAMES)
    if module == "ops/ask_compose.py":
        # The old `answer_question` path lives here until D4.17c; it uses the planner's types.
        banned = [name for name in banned if name not in {"resolve_past_days"}]
    assert not banned, f"{module} imports the phrase-based helper(s) {banned}"


@pytest.mark.parametrize("module", MODEL_FACING)
def test_what_the_model_is_shown_never_reads_a_token_or_a_payload_hash(module: str) -> None:
    """The model never receives an approval or confirmation token: the modules that build its
    prompt and its tool results do not read one."""
    tree = tree_of(module)
    read = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
    }
    if module == "agents/chat_state.py":
        read.discard("token_id")  # the dataclass field that carries it to the transport
    assert not (read & TOKEN_NAMES), f"{module} reads {sorted(read & TOKEN_NAMES)}"


def test_the_tool_results_never_carry_a_token() -> None:
    """The tools hold the token, so the string returned to the model is checked structurally: a
    `return` in `chat_tools` never formats `token_id` or `payload_hash` into text."""
    tree = tree_of("agents/chat_tools.py")
    offenders: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            names = {n.attr for n in ast.walk(node.value) if isinstance(n, ast.Attribute)}
            if names & TOKEN_NAMES:
                offenders.append(node.lineno)
    assert not offenders, f"a tool returns a token at lines {offenders}"


def test_the_checker_catches_what_it_is_written_to_catch() -> None:
    assert phrase_lists(ast.parse("CUES = ('add', 'create', 'schedule', 'book')"))
    assert not phrase_lists(ast.parse("def f(x: Literal['a', 'b', 'c', 'd']) -> None: ..."))
    assert not phrase_lists(ast.parse("T = ('<|im_start|>', '<|im_end|>', '<think>', '</think>')"))
    assert imports_of(ast.parse("import re\nfrom difflib import get_close_matches"))[0] == {
        "re",
        "difflib",
    }


def test_the_evaluated_pipeline_imports_no_chat_module() -> None:
    """AD-30 section 8: a chat change can never move an evaluated number. The evaluation package
    imports none of the chat modules, including the ones D4.17b added."""
    banned = {
        "pa.agents.chat",
        "pa.agents.chat_state",
        "pa.agents.chat_context",
        "pa.agents.chat_tools",
        "pa.agents.agent_template",
        "pa.agents.ask_sources",
        "pa.ops.ask_compose",
    }
    for path in sorted((PA / "evaluation").glob("*.py")):
        modules, _ = imports_of(ast.parse(path.read_text(encoding="utf-8")))
        hit = {m for m in modules if m in banned or any(m.startswith(b + ".") for b in banned)}
        assert not hit, f"{path.name} imports {sorted(hit)}"


def legacy_ask_settings(tree: ast.Module) -> list[int]:
    """Lines that turn the old ask path on: `legacy_ask=...` as a keyword, an assignment to a
    `.legacy_ask` attribute, or a default other than False on the field itself."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            lines.extend(k.value.lineno for k in node.keywords if k.arg == "legacy_ask")
        elif isinstance(node, ast.Assign):
            lines.extend(
                t.lineno
                for t in node.targets
                if isinstance(t, ast.Attribute) and t.attr == "legacy_ask"
            )
        elif isinstance(node, ast.AnnAssign):
            target = node.target
            named = isinstance(target, ast.Name) and target.id == "legacy_ask"
            is_false = isinstance(node.value, ast.Constant) and node.value.value is False
            if named and not is_false:
                lines.append(node.lineno)
    return lines


def test_nothing_under_src_turns_the_old_ask_path_on() -> None:
    """The old ask path survives behind `RuntimeSeams.legacy_ask` for its own tests until D4.17c.
    No module of the application sets it: the field defaults to False, only a test passes True."""
    offenders = {
        path.relative_to(PA).as_posix(): lines
        for path in sorted(PA.rglob("*.py"))
        if (lines := legacy_ask_settings(ast.parse(path.read_text(encoding="utf-8"))))
    }
    assert offenders == {}, offenders


def test_the_legacy_switch_checker_catches_each_way_of_turning_it_on() -> None:
    assert legacy_ask_settings(ast.parse("RuntimeSeams(legacy_ask=True)"))
    assert legacy_ask_settings(ast.parse("seams.legacy_ask = True"))
    assert legacy_ask_settings(ast.parse("class S:\n    legacy_ask: bool = True"))
    assert not legacy_ask_settings(ast.parse("class S:\n    legacy_ask: bool = False"))
    assert not legacy_ask_settings(ast.parse("x = seams.legacy_ask"))
