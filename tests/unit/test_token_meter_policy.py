"""S0a policy: no module estimates tokens as bytes (AD-30 section 4).

One estimator lives in `pa.agents.tokens`. This test walks every module under `src/pa` and fails
on a private bytes-as-tokens estimate: a function whose name says it estimates and that takes
`len` of encoded or serialised text, or a comparison of such a length with a token limit.

Four modules keep the old byte rule on purpose, because evaluation conditions B0 to B3 and C0
run through them and the frozen experiment must select the same text (AD-30 section 8). They are
named here, each with the reason, so a later change to any of them is a deliberate decision.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "pa"

# path (relative to src/pa) -> why it keeps the byte rule
FROZEN_BYTE_RULE = {
    "ingest/triage_fit.py": "triage window admission and fitting (B0-B3, C0)",
    "ingest/triage.py": "triage lead-in trimming (B0-B3, C0)",
    "agents/runtime.py": "specialist procedure pre-check, run by the evaluation runner",
    "agents/context_builder.py": "context pre-fit, run by the evaluation runner",
}
# modules that must use the shared estimator, because they render or admit a model request
RENDERERS = (
    "agents/request_guard.py",
    "agents/ask.py",
    "agents/intent.py",
    "agents/tool_slots.py",
    "agents/prompt_compiler.py",
    "skills/learning.py",
    "workflows/distill.py",
)
_LIMIT_NAME = re.compile(r"(input_limit|INPUT_LIMIT|input_cap|_BUDGET\b)")
_SERIALISERS = {"dumps", "canonical_json", "model_dump_json"}


def _modules() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts)


def _calls_encode(node: ast.AST) -> bool:
    return any(
        isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Attribute)
        and sub.func.attr == "encode"
        for sub in ast.walk(node)
    )


def _serialises(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _SERIALISERS:
                return True
    return False


def _byte_lengths(node: ast.AST) -> list[ast.Call]:
    """`len(<something encoded or serialised>)`: a size in bytes."""
    found: list[ast.Call] = []
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Name)
            and sub.func.id == "len"
            and sub.args
            and (_calls_encode(sub.args[0]) or _serialises(sub.args[0]))
        ):
            found.append(sub)
    return found


def violations(source: str) -> list[str]:
    """What is wrong in one module's source; empty when it is clean."""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            lowered = node.name.lower()
            if "estimat" in lowered and _byte_lengths(node):
                found.append(f"{node.name}() measures bytes: use pa.agents.tokens")
            if node.name == "estimate_tokens":
                found.append("a private estimate_tokens(): use pa.agents.tokens.estimate_text")
            if _byte_lengths(node) and any(
                _LIMIT_NAME.search(ast.unparse(sub))
                for sub in ast.walk(node)
                if isinstance(sub, ast.Name | ast.Attribute)
            ):
                found.append(f"{node.name}() weighs bytes against a token limit")
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            sizes = [o for o in operands if _byte_lengths(o)]
            limits = [o for o in operands if _LIMIT_NAME.search(ast.unparse(o))]
            if sizes and limits:
                found.append(f"line {node.lineno}: a byte length compared with a token limit")
    return found


def test_no_module_estimates_tokens_as_bytes() -> None:
    problems: dict[str, list[str]] = {}
    for path in _modules():
        relative = path.relative_to(SRC).as_posix()
        if relative in FROZEN_BYTE_RULE or relative == "agents/tokens.py":
            continue
        found = violations(path.read_text(encoding="utf-8"))
        if found:
            problems[relative] = found
    assert not problems, problems


def test_every_frozen_module_exists_and_really_does_byte_arithmetic() -> None:
    """The list is a set of deliberate exceptions, not a place to park modules: each entry must
    still exist and still contain the byte rule it is excused for."""
    for relative in FROZEN_BYTE_RULE:
        source = (SRC / relative).read_text(encoding="utf-8")
        assert ".encode(" in source or "canonical_json(" in source, relative


@pytest.mark.parametrize("relative", RENDERERS)
def test_each_renderer_imports_the_shared_estimator(relative: str) -> None:
    tree = ast.parse((SRC / relative).read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    assert "pa.agents.tokens" in imported, f"{relative} does not use pa.agents.tokens"


def test_the_detector_catches_the_patterns_it_exists_for() -> None:
    assert violations("def estimate_tokens(text):\n    return len(text.encode('utf-8')) + 256\n")
    assert violations("def _estimate(wire):\n    return len(json.dumps(wire).encode()) + 512\n")
    assert violations(
        "def fits(text):\n    return len(text.encode()) + 256 <= TRIAGE_BUDGET.input_limit\n"
    )
    assert violations("def f(x):\n    return len(canonical_json(x)) > INPUT_LIMIT\n")
    # ordinary byte caps that are not token estimates are fine
    assert not violations("def f(body):\n    return len(body.encode()) <= MAX_BODY_BYTES\n")
    assert not violations("def f(x):\n    return estimate_text(x) <= TRIAGE_BUDGET.input_limit\n")
