"""H1b-D boundaries of the approval path (AD-38 R5.1, S3), read from the source.

Four things must stay true however the code around them changes: the proof of a spent app code has
one maker and one user; a tap proof never reaches an exact approval; no module on the app or
channel side of the approval routes names `reissue`; and the app package holds no SQL on `actions`
(every read of an action is `pa.channel.interface_approvals`). The checks are AST walks and
name matches over `src/pa`; none reads natural language.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PA = ROOT / "src" / "pa"
APPSERVER = PA / "appserver"
APPROVE = APPSERVER / "approve.py"
CHANNEL_MODULES = ("card_parts.py", "held_changes.py", "interface_approvals.py")

DECISION_METHODS = ("approve_exact_by_code", "deny_exact_here", "answer_confirmation_here")
# Packages that act without the owner in the loop or read third-party text as their job: none may
# import the proof, the refusal enum, the code store, the desk, the approval routes or their reads.
UNTRUSTED_PACKAGES = (
    "agents",
    "mcp_client",
    "mcp_servers",
    "skills",
    "workflows",
    "browser",
    "ingest",
    "evaluation",
)
PROOF_NAMES = {"InterfaceCodeProof", "InterfaceRefusal", "ProofVia"}
FORBIDDEN_MODULES = (
    "pa.appserver",
    "pa.channel.held_changes",
    "pa.channel.interface_approvals",
)


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def relative(path: Path) -> str:
    return path.relative_to(PA).as_posix()


def named(tree: ast.AST) -> set[str]:
    """Every identifier the code names: names, attributes and import aliases (not strings)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.add(node.name.rsplit(".", 1)[-1])
            if node.asname:
                found.add(node.asname)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found.add(node.name)
    return found


def calls_of(name: str) -> set[str]:
    """Files in `src/pa` that call `name` (as a function or a method)."""
    callers: set[str] = set()
    for path in sorted(PA.rglob("*.py")):
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if called == name:
                    callers.add(relative(path))
    return callers


# --- D19: a tap never approves ---------------------------------------------------------------


def test_d19_the_approval_module_names_neither_the_tap_proof_nor_the_proof_types() -> None:
    names = named(parse(APPROVE))

    assert not names & {"tap_proof", "ProofVia", "InterfaceCodeProof"}
    assert "ApprovalService" in names  # and it is the one symbol it imports from actions
    imports = [
        (node.module, [a.name for a in node.names])
        for node in ast.walk(parse(APPROVE))
        if isinstance(node, ast.ImportFrom) and node.module == "pa.actions.approvals"
    ]
    assert imports == [("pa.actions.approvals", ["ApprovalService"])]


def test_d19_the_checker_sees_each_way_of_naming_the_tap_proof() -> None:
    for source in (
        "codes.tap_proof(a, b, c)",
        "from pa.actions.approvals import ProofVia",
        "from pa.actions.approvals import ProofVia as P",
        "x = InterfaceCodeProof(a, b, c, via=v)",
    ):
        assert named(ast.parse(source)) & {"tap_proof", "ProofVia", "InterfaceCodeProof", "P"}


# --- D14: one maker, one user ----------------------------------------------------------------


def test_d14_the_proof_has_one_maker_and_each_decision_method_one_caller() -> None:
    assert calls_of("InterfaceCodeProof") == {"appserver/codes.py"}
    assert calls_of("approve_exact_by_code") == {"appserver/approve.py"}
    assert calls_of("deny_exact_here") == {"appserver/approve.py"}
    assert calls_of("answer_confirmation_here") == {"channel/held_changes.py"}
    assert calls_of("tap_proof") == {"appserver/confirm.py"}


def test_d14_no_untrusted_package_imports_the_proof_the_routes_or_their_reads() -> None:
    for package in UNTRUSTED_PACKAGES:
        for path in sorted((PA / package).rglob("*.py")) if (PA / package).is_dir() else []:
            tree = parse(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    assert not any(
                        node.module == m or node.module.startswith(m + ".")
                        for m in FORBIDDEN_MODULES
                    ), f"{relative(path)} imports {node.module}"
                    if node.module == "pa.actions.approvals":
                        taken = {a.name for a in node.names} & PROOF_NAMES
                        assert not taken, f"{relative(path)} imports {taken}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not any(
                            alias.name == m or alias.name.startswith(m + ".")
                            for m in FORBIDDEN_MODULES
                        ), f"{relative(path)} imports {alias.name}"
            assert not named(tree) & set(DECISION_METHODS), relative(path)


def proof_via_misuse(tree: ast.AST) -> list[str]:
    """Ways to reach a tap proof without the `ProofVia.TAP` attribute: a call of `ProofVia`
    (by value), an aliased import of it, or `getattr(ProofVia, ...)`."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "ProofVia":
                found.append("call")
            if isinstance(func, ast.Attribute) and func.attr == "ProofVia":
                found.append("call")
            if (
                isinstance(func, ast.Name)
                and func.id == "getattr"
                and any(isinstance(a, ast.Name) and a.id == "ProofVia" for a in node.args)
            ):
                found.append("getattr")
        if (
            isinstance(node, ast.alias)
            and node.name.rsplit(".", 1)[-1] == "ProofVia"
            and node.asname is not None
        ):
            found.append("alias")
    return found


def test_d14_a_tap_proof_cannot_be_built_by_value_or_through_an_alias() -> None:
    """`ProofVia.TAP` is pinned to `appserver/codes.py` by the appserver policy test. Here: no
    `ProofVia(...)` call and no aliased import of it, outside the two modules that own it, so a
    tap proof cannot be made from a string (`ProofVia("tap")`) or a renamed handle."""
    owners = {"appserver/codes.py", "actions/approvals.py"}
    for path in sorted(PA.rglob("*.py")):
        if relative(path) not in owners:
            assert proof_via_misuse(parse(path)) == [], relative(path)


@pytest.mark.parametrize(
    ("planted", "expected"),
    [
        ('ProofVia("tap")', ["call"]),
        ("mod.ProofVia('tap')", ["call"]),
        ("from x import ProofVia as V", ["alias"]),
        ("getattr(ProofVia, 'TAP')", ["getattr"]),
        ("from x import ProofVia; ProofVia.CODE", []),
    ],
)
def test_d14_the_by_value_scan_sees_each_way_in_and_not_an_ordinary_use(
    planted: str, expected: list[str]
) -> None:
    assert proof_via_misuse(ast.parse(planted)) == expected


# --- D13: reissue is not on this side of the API ------------------------------------------------


def test_d13_no_module_of_the_app_or_the_three_channel_modules_names_reissue() -> None:
    paths = [*sorted(APPSERVER.glob("*.py")), *(PA / "channel" / m for m in CHANNEL_MODULES)]
    assert paths and all(p.exists() for p in paths)
    for path in paths:
        tree = parse(path)
        assert not {n for n in named(tree) if "reissue" in n.lower()}, relative(path)
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        # Docstrings may explain the rule; code never carries the word in a string it might run.
        strings = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ]
        assert not [s for s in strings if "reissue" in s.lower()], relative(path)


# --- D12: no SQL on `actions` in the app package ------------------------------------------------


def test_d12_no_sql_string_in_the_decision_routes_names_the_actions_table() -> None:
    """Every read of an action for the approval routes is `pa.channel.interface_approvals`. The
    scope is the three modules that decide or hold codes: `views.py` (H0) reads `actions` columns
    that are not an approval's secrets for the inbox, and the appserver boundary test already
    forbids it a payload, a preview or a nonce."""
    for path in (APPSERVER / "approve.py", APPSERVER / "confirm.py", APPSERVER / "codes.py"):
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                words = node.value.lower().replace("\n", " ").split()
                for before in ("from", "join", "into", "update"):
                    for index, word in enumerate(words[:-1]):
                        assert not (word == before and words[index + 1].strip("(") == "actions"), (
                            f"{relative(path)}: SQL on `actions`"
                        )


def test_d12_the_interface_reads_live_in_the_channel_module_and_it_calls_no_decision() -> None:
    path = PA / "channel" / "interface_approvals.py"
    names = named(parse(path))

    assert not names & set(DECISION_METHODS)
    assert not names & {"record", "issue_confirmation", "consume_confirmation"}
    assert "nonce_hash" not in path.read_text(encoding="utf-8")
