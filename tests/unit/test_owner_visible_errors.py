"""D11.3b: the two rules that keep owner-facing text honest.

1. `PaError(..., owner_visible=True)` may only carry a sentence the code wrote. The owner channel
   shows such a message as written, so a message built from a variable (source text, the owner's
   own words, a library's exception) would reach the chat. Every call site in `src/` is checked
   by its syntax: the message must be a plain string literal, or a module-level constant that is
   one.
2. The product is called "John AI" wherever a person reads it. The command stays `john`, and
   model prompts may keep "John" because the model reads them, but none of the owner-facing files
   below may put a bare "John" in a string a person sees.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from pa.core.results import MAX_MESSAGE_CHARS, ErrorCategory, Failure, PaError

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"


def _module_strings(tree: ast.Module) -> dict[str, str]:
    """Module-level `NAME = "text"` constants (implicit concatenation is already one literal)."""
    found: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value.value
    return found


def _owner_visible_calls() -> list[tuple[Path, ast.Call, dict[str, str]]]:
    calls: list[tuple[Path, ast.Call, dict[str, str]]] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        strings = _module_strings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
            flagged = any(
                kw.arg == "owner_visible"
                and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                for kw in node.keywords
            )
            if name == "PaError" and flagged:
                calls.append((path, node, strings))
    return calls


def _message_of(call: ast.Call) -> ast.expr:
    if len(call.args) > 1:
        return call.args[1]
    (message,) = (kw.value for kw in call.keywords if kw.arg == "message")
    return message


def test_there_are_owner_visible_errors_and_each_message_is_a_literal() -> None:
    from pa.channel import commands

    calls = _owner_visible_calls()
    assert len(calls) >= 6  # the stale and expired refusals of `commands.py`
    for path, call, strings in calls:
        for kw in call.keywords:
            if kw.arg == "owner_visible":
                assert isinstance(kw.value, ast.Constant) and kw.value.value is True, (
                    f"{path.name}:{call.lineno}: owner_visible must be the literal True"
                )
        message = _message_of(call)
        literal = isinstance(message, ast.Constant) and isinstance(message.value, str)
        # A name imported from where the sentence is defined (DR1c: the database openers cannot
        # import the chat module) counts when `commands` holds the same string constant; the
        # next test then requires that text to be registered in `OWNER_SENTENCES`.
        constant = isinstance(message, ast.Name) and (
            message.id in strings or isinstance(getattr(commands, message.id, None), str)
        )
        assert literal or constant, (
            f"{path.name}:{call.lineno}: an owner-visible message must be a string literal or a "
            "module constant, never built from a variable"
        )


def test_the_check_would_catch_a_message_built_from_a_variable() -> None:
    """Prove the guard: an f-string, a name that is not a constant and a call are all refused."""
    tree = ast.parse(
        'PaError(ErrorCategory.INVALID_INPUT, f"you said {text}", owner_visible=True)\n'
        "PaError(ErrorCategory.INVALID_INPUT, text, owner_visible=True)\n"
        "PaError(ErrorCategory.INVALID_INPUT, str(exc), owner_visible=True)\n"
        'PaError(ErrorCategory.INVALID_INPUT, "fixed.", owner_visible=True)\n'
    )
    verdicts: list[bool] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "PaError":
            message = _message_of(node)
            verdicts.append(isinstance(message, ast.Constant))
    assert sorted(verdicts) == [False, False, False, True]


def _bypasses(tree: ast.Module) -> list[str]:
    """Ways to reach `owner_visible` that the call-site check above cannot see: an assignment to
    the attribute, an aliased import of `PaError`, a subclass, and a call that passes keyword or
    positional arguments through `**` or `*`."""
    found: list[str] = []
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr == "owner_visible":
                found.append(f"{getattr(node, 'lineno', 0)}: assigns .owner_visible")
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "PaError" and alias.asname is not None:
                    found.append(f"{node.lineno}: imports PaError under another name")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.endswith("core.results") and alias.asname is not None:
                    found.append(f"{node.lineno}: imports the results module under another name")
        if isinstance(node, ast.ClassDef):
            # Other errors derive from PaError legitimately; one that touches the flag does not.
            for base in node.bases:
                base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
                touches = any(
                    "owner_visible" in (getattr(inner, "id", ""), getattr(inner, "attr", ""))
                    or getattr(inner, "arg", None) == "owner_visible"
                    for inner in ast.walk(node)
                )
                if base_name == "PaError" and touches:
                    found.append(f"{node.lineno}: a subclass of PaError uses owner_visible")
        if isinstance(node, ast.Call):
            callee = node.func
            name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
            if name != "PaError" and any(kw.arg == "owner_visible" for kw in node.keywords):
                found.append(f"{node.lineno}: {name or 'a call'}(..., owner_visible=...)")
            if name == "PaError" and (
                any(kw.arg is None for kw in node.keywords)
                or any(isinstance(arg, ast.Starred) for arg in node.args)
            ):
                found.append(f"{node.lineno}: PaError(...) with ** or * arguments")
    return found


def test_nothing_in_src_reaches_the_flag_by_another_road() -> None:
    allowed = SRC / "core" / "results.py"  # the constructor sets its own attribute
    problems: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        if path == allowed:
            continue
        found = _bypasses(ast.parse(path.read_text(encoding="utf-8")))
        if found:
            problems[path.name] = found
    assert problems == {}


def test_the_bypass_check_sees_each_road() -> None:
    code = (
        "from pa.core.results import PaError as Oops\n"
        "import pa.core.results as res\n"
        "class Mine(PaError):\n    def __init__(self):\n"
        "        super().__init__(c, m, owner_visible=True)\n"
        "class Harmless(PaError):\n    pass\n"
        "error.owner_visible = True\n"
        "PaError(category, text, **flags)\n"
        "PaError(*pair)\n"
    )
    found = _bypasses(ast.parse(code))
    assert len(found) == 7, found
    assert not any("Harmless" in line for line in found)


def test_every_flagged_literal_is_a_registered_sentence() -> None:
    """The runtime boundary and the syntax check agree: each message that a raise site marks
    visible is in `OWNER_SENTENCES`, which is all `_refusal_for` will show."""
    from pa.channel import commands

    registered = commands.OWNER_SENTENCES
    for path, call, strings in _owner_visible_calls():
        message = _message_of(call)
        text = (
            message.value
            if isinstance(message, ast.Constant)
            else strings.get(getattr(message, "id", ""), None)
        )
        if text is None:  # a constant defined in another module: look it up there
            text = getattr(commands, getattr(message, "id", ""), None)
        assert text in registered, f"{path.name}:{call.lineno}: not in OWNER_SENTENCES"


def test_the_flag_defaults_off_and_is_not_part_of_the_stored_failure() -> None:
    plain = PaError(ErrorCategory.STALE_REVISION, "the task changed")
    marked = PaError(ErrorCategory.STALE_REVISION, "the task changed", owner_visible=True)
    assert plain.owner_visible is False and marked.owner_visible is True
    assert plain.failure == marked.failure  # the persisted record is the same either way
    assert "owner_visible" not in Failure.model_fields
    assert str(marked) == "stale_revision: the task changed"


# --- "John AI" ------------------------------------------------------------------------------

# Every file whose strings an owner reads: Telegram replies, notices, reminders, previews, help,
# refusals, the web commands and the obligation texts.
OWNER_FACING = sorted(
    {
        *SRC.joinpath("channel").glob("*.py"),
        SRC / "web" / "commands.py",
        *SRC.joinpath("obligations").glob("*.py"),
    }
)
_BARE_JOHN = re.compile(r"\bJohn\b(?! AI)")


def _docstring_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _owner_strings(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped = _docstring_ids(tree)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skipped
    ]


@pytest.mark.parametrize("path", OWNER_FACING, ids=lambda p: p.name)
def test_no_owner_facing_string_says_john_without_ai(path: Path) -> None:
    bad = [(line, text) for line, text in _owner_strings(path) if _BARE_JOHN.search(text)]
    assert bad == [], f"{path.name}: write 'John AI' where a person reads the name: {bad}"


def test_the_wording_check_sees_the_files_it_is_meant_to() -> None:
    names = {p.name for p in OWNER_FACING}
    assert {"inbound.py", "commands.py", "previews.py", "notifications.py", "reminders.py"} <= names
    sample = ast.parse('X = "John reads it"\ndef f():\n    """John is a docstring."""\n')
    assert any(
        isinstance(c.value, str) and _BARE_JOHN.search(c.value)
        for c in ast.walk(sample)
        if isinstance(c, ast.Constant)
    )


def test_a_message_over_the_limit_is_cut_and_still_a_pa_error() -> None:

    error = PaError(ErrorCategory.PERMISSION_DENIED, "entry " * 400)
    assert len(error.failure.message) == MAX_MESSAGE_CHARS
    assert error.failure.message.endswith("…")
