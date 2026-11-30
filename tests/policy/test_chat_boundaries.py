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

The ban covers the whole chat path and the inbound question path (D4.17c): the agent, its tools,
the context pack, the confirmation and tap code, the fixed-text catalogs, the CLI ask path and the
inbound loop with the owner router. Structural parsing is the only allowlist, and each entry says
what structure it parses:

- slash commands (`owner_router`, `bare_commands`): the command grammar. Every pattern in them must
  start with `/` (checked below), so none can match free text;
- IDs, URLs and ISO dates are parsed by structure (`date.fromisoformat`, `startswith`), not by a
  pattern, so no module needs an entry for them;
- the D4.17a y/N answer table (`confirmations._YES_ANSWERS`): a closed question's answer, a dict
  of at most three words per language, which the phrase-list check cannot see by design.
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
    "agents/chat_flights.py",
    "agents/chat_web.py",
    "agents/chat_mcp.py",  # D11.7f: tools of programs the owner added
    "mcp_client/args_check.py",  # D11.7f: the structural argument check
    "agents/prepared_offers.py",
    "agents/shipped_skills.py",
    "agents/agent_template.py",
    "agents/ask_sources.py",
    "agents/owner_facts.py",
    "agents/skill_learner.py",
    "ops/setup_steps.py",
    "agents/ask_memory.py",
    "agents/ask_reference.py",
    "agents/ask_text.py",
    "agents/evidence.py",
    "ops/ask_compose.py",
    "ops/move_planner.py",
    "channel/confirmations.py",
    "cli/harness_client.py",  # H2a: the terminal's client of the app API
    "channel/tap_handler.py",
    "channel/button_tap.py",
    "channel/reply_context.py",
    "channel/result_lines.py",
    "channel/conversation_text.py",
    "channel/fallback_text.py",
    "channel/transport_language.py",
    "channel/commands.py",
    "channel/inbound.py",
    "channel/owner_router.py",
    "channel/bare_commands.py",
    "channel/api_lines.py",  # H1a: the structural secret-shape check and the router-read line kind
    "appserver/chat.py",  # H1a: the chat routes; lines are read through api_lines
    "cli/ask.py",
    "cli/lazy_ask.py",
    "cli/local_channel.py",
    "memory/notes.py",
    "skills/listing.py",
    "action_workflows/chat_hooks.py",  # AD-35: the pack lines the model reads
    "action_workflows/commands_service.py",  # AD-35: `/workflows`, owner-facing words by code
    "action_workflows/tracing.py",  # D7.6b: binding classes from structure, never wording
    "action_workflows/trace_hooks.py",
    "action_workflows/admission.py",
    "action_workflows/distil.py",
    "action_workflows/draft.py",  # the prompts of the namer and the labeller
)
# Modules that parse the slash-command grammar with patterns: the only wording-free "language" the
# owner writes to code. They may import `re`, and every pattern they compile must start with `/`.
STRUCTURAL_PARSING_ALLOWLIST: dict[str, str] = {
    "channel/owner_router.py": "the slash-command grammar (/approve, /deny, /tasks, /sites ...)",
    "channel/bare_commands.py": "a slash command typed without its argument",
}
# The names of the slash commands are a closed grammar, not the owner's words.
PHRASE_LIST_ALLOWLIST: dict[str, str] = {
    "channel/bare_commands.py": "the names of the slash commands that need an argument",
}
# Two-letter Unicode general categories ("Cc", "Zl" ...) used to strip control characters: they
# are a standard's codes, not words of any language.
UNICODE_CATEGORIES = frozenset(
    [
        "Lu",
        "Ll",
        "Lt",
        "Lm",
        "Lo",
        "Mn",
        "Mc",
        "Me",
        "Nd",
        "Nl",
        "No",
        "Pc",
        "Pd",
        "Ps",
        "Pe",
        "Pi",
        "Pf",
        "Po",
        "Sm",
        "Sc",
        "Sk",
        "So",
        "Zs",
        "Zl",
        "Zp",
        "Cc",
        "Cf",
        "Cs",
        "Co",
        "Cn",
    ]
)
FORBIDDEN_IMPORTS = ("re", "fnmatch", "difflib", "regex")
OLD_ROUTING_MODULES = (
    "pa.agents.ask",
    "pa.agents.intent",
    "pa.agents.tool_slots",
    "pa.agents.chat_slots",
    "pa.channel.plain_action",
    "pa.channel.nl_actions",
    "pa.channel.chat_tools",
    "pa.skills.chat",
)
OLD_ROUTING_FILES = (
    "agents/ask.py",
    "agents/intent.py",
    "agents/tool_slots.py",
    "agents/chat_slots.py",
    "channel/plain_action.py",
    "channel/nl_actions.py",
    "channel/chat_tools.py",
    "skills/chat.py",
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
    "legacy_ask",
    "_BARE_CONFIRMATIONS",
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
MODEL_FACING = (
    "agents/chat.py",
    "agents/chat_context.py",
    "agents/chat_state.py",
    "action_workflows/chat_hooks.py",
    "action_workflows/draft.py",
)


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
            and item.value not in UNICODE_CATEGORIES
            and len(item.value) > 1
        ]
        if len(words) >= 4:
            found.append((node.lineno, words))
    return found


@pytest.mark.parametrize("module", CHAT_MODULES)
def test_the_chat_path_uses_no_regex_and_no_fuzzy_matching(module: str) -> None:
    if module in STRUCTURAL_PARSING_ALLOWLIST:
        return  # the slash grammar: its patterns are checked in the next-but-one test
    modules, _names = imports_of(tree_of(module))
    bad = sorted(m for m in modules if m.split(".")[0] in FORBIDDEN_IMPORTS)
    assert not bad, f"{module} imports {bad}: wording is the model's to read, not a pattern's"


@pytest.mark.parametrize("module", CHAT_MODULES)
def test_the_chat_path_holds_no_phrase_or_cue_list(module: str) -> None:
    if module in PHRASE_LIST_ALLOWLIST:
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
    imports none of the chat modules, including the ones D4.17b to D4.17d added."""
    banned = {
        "pa.agents.chat",
        "pa.agents.chat_state",
        "pa.agents.chat_context",
        "pa.agents.chat_tools",
        "pa.agents.agent_template",
        "pa.agents.ask_sources",
        "pa.agents.owner_facts",
        "pa.agents.skill_learner",
        "pa.ops.setup_steps",
        "pa.agents.chat_flights",
        "pa.agents.chat_web",
        "pa.web.search",
        "pa.connectors.tavily",
        "pa.agents.prepared_offers",
        "pa.agents.shipped_skills",
        "pa.agents.ask_memory",
        "pa.agents.ask_reference",
        "pa.agents.ask_text",
        "pa.agents.evidence",
        "pa.ops.ask_compose",
        "pa.channel.confirmations",
        "pa.channel.tap_handler",
        "pa.channel.conversation_text",
        "pa.channel.fallback_text",
        "pa.cli.ask",
        "pa.skills.listing",
    }
    for path in sorted((PA / "evaluation").glob("*.py")):
        modules, _ = imports_of(ast.parse(path.read_text(encoding="utf-8")))
        hit = {m for m in modules if m in banned or any(m.startswith(b + ".") for b in banned)}
        assert not hit, f"{path.name} imports {sorted(hit)}"


def compiled_patterns(tree: ast.Module) -> list[ast.expr]:
    """The first argument of every `re.compile(...)` call."""
    return [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "re"
        and node.args
    ]


def starts_with_slash(pattern: ast.expr) -> bool:
    """A pattern literal (plain or an f-string) whose first characters are `/`."""
    if isinstance(pattern, ast.Constant) and isinstance(pattern.value, str):
        return pattern.value.startswith("/")
    if isinstance(pattern, ast.JoinedStr) and pattern.values:
        head = pattern.values[0]
        return (
            isinstance(head, ast.Constant)
            and isinstance(head.value, str)
            and head.value.startswith("/")
        )
    return False


@pytest.mark.parametrize("module", sorted(STRUCTURAL_PARSING_ALLOWLIST))
def test_the_slash_grammar_allowlist_holds_only_slash_patterns(module: str) -> None:
    """The one place a pattern is allowed is the command grammar: every pattern starts with `/`, so
    free text, which cannot be a command, never reaches one."""
    patterns = compiled_patterns(tree_of(module))
    assert patterns, f"{module} no longer compiles a pattern: remove it from the allowlist"
    loose = [p.lineno for p in patterns if not starts_with_slash(p)]
    assert not loose, f"{module} compiles a pattern that does not start with '/' at {loose}"
    for node in ast.walk(tree_of(module)):  # and nothing but compile is used from `re`
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "re"
        ):
            assert node.attr in {"compile", "Pattern", "Match", "MULTILINE", "IGNORECASE"}


def test_the_checker_for_the_slash_grammar_catches_a_loose_pattern() -> None:
    tree = ast.parse(
        'import re\nA = re.compile(r"/ok")\nB = re.compile(rf"/ok {x}")\nC = re.compile(r"hi")'
    )
    flags = [starts_with_slash(p) for p in compiled_patterns(tree)]
    assert flags == [True, True, False]


@pytest.mark.parametrize("relative", OLD_ROUTING_FILES)
def test_the_old_routing_modules_are_gone(relative: str) -> None:
    """D4.17c deleted them: a model decides, code checks structure. A file coming back is a
    review decision, not a merge accident."""
    assert not (PA / relative).exists(), f"src/pa/{relative} is back"


def names_in(tree: ast.Module) -> set[str]:
    """Every name a module defines or refers to: functions, classes, variables, attributes,
    parameters and keyword arguments."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg | ast.keyword) and node.arg is not None:
            names.add(node.arg)
    return names


def test_no_module_of_the_application_defines_or_uses_an_old_routing_name() -> None:
    """The phrase-based helpers and the switch that kept the old ask path reachable are gone from
    every module under `src/pa`, not only from the chat path: nothing defines them, and nothing
    refers to them."""
    offenders = {
        path.relative_to(PA).as_posix(): hit
        for path in sorted(PA.rglob("*.py"))
        if (
            hit := sorted(names_in(ast.parse(path.read_text(encoding="utf-8"))) & OLD_ROUTING_NAMES)
        )
    }
    assert offenders == {}, offenders


def test_the_old_routing_names_are_found_in_every_shape() -> None:
    source = (
        "def small_talk(): ...\n"
        "RuntimeSeams(legacy_ask=True)\n"
        "x = seams.approval_hint\n"
        "def f(detect_language): ...\n"
        "class plain_action: ..."
    )
    assert names_in(ast.parse(source)) & OLD_ROUTING_NAMES == {
        "small_talk",
        "legacy_ask",
        "approval_hint",
        "detect_language",
        "plain_action",
    }


def test_notes_are_touched_from_one_helper_that_checks_the_turns_limits() -> None:
    """AD-38 N1: a read-only (`lan`) turn writes nothing, so no tool may touch notes on its own.
    Every `<x>.notes.touch(...)` in the source is inside `touch_notes`, which checks
    `limits.writes` (and that edits are on) before it writes."""
    found: list[tuple[str, str]] = []
    for path in sorted(PA.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions: dict[int, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for child in ast.walk(node):
                    functions[id(child)] = node.name
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "touch"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "notes"
            ):
                found.append((path.relative_to(PA).as_posix(), functions.get(id(node), "")))
    assert found == [("agents/chat_tools.py", "touch_notes")], found
    helper = next(
        n
        for n in ast.walk(tree_of("agents/chat_tools.py"))
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "touch_notes"
    )
    checked = {a.attr for a in ast.walk(helper) if isinstance(a, ast.Attribute)}
    assert {"edits_enabled", "limits", "writes"} <= checked
