"""D11.5: the owner types one command, `john`. Nothing the owner reads may say `uv` or `pa`.

Owner-facing text is every string in `src/pa` that is not a docstring (screens, hints, fixes,
refusals, `--help` text, Telegram replies, `--json` fix commands), the README, the setup guide,
the owner sections of the operations guide and the installers' own output. `uv` is a developer
tool (AGENTS.md, CI, the integration owner); `pa` stays as a hidden alias that works but is never
shown. The program name is spelled in one place, `pa.ops.install.owner_command`.

A developer allowlist is allowed and small: see `DEVELOPER_STRINGS` and `DEVELOPER_BLOCK`.
"""

from __future__ import annotations

import ast
import functools
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pa.app import build_parser
from pa.cli.parser import john_help
from pa.ops import install

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "pa"

# What a person must never be told to type. A `pa <verb>` is matched against the real verbs of the
# parser, so an English sentence that happens to contain "pa" is not a hit.
# `uv-build` is the name of a package in a lock file and in the dry-run listing, not a command.
UV = re.compile(r"\buv\b(?![-_]build)", re.IGNORECASE)
PA_TOKEN = re.compile(r"`pa(?![\w.])|\bpa --|\"pa(?![\w.])|\(pa(?![\w.])")


def verbs() -> set[str]:
    parser = build_parser("pa")
    for action in parser._actions:  # pyright: ignore[reportPrivateUsage] - the only way to list the verbs
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict) and "doctor" in choices:
            return set(choices)
    raise AssertionError("no verbs found")


@functools.cache
def pa_verb_pattern() -> re.Pattern[str]:
    names = "|".join(sorted(verbs(), key=len, reverse=True))
    return re.compile(rf"(?<![\w./-])pa (?:{names})\b")


def leaks(text: str) -> list[str]:
    found = [m.group(0) for m in UV.finditer(text)]
    found += [m.group(0) for m in pa_verb_pattern().finditer(text)]
    found += [m.group(0) for m in PA_TOKEN.finditer(text)]
    return found


# Strings under src/pa that legitimately name uv or pa because they are for a developer, with the
# reason. Keep this empty if you can; each entry is "relative/path.py:text-fragment".
DEVELOPER_STRINGS: frozenset[tuple[str, str]] = frozenset(
    # The launch gate compares the typed program's name with `uv`; never shown to the owner.
    {("mcp_client/launch.py", "uv")}
)


def string_literals(path: Path) -> list[tuple[int, str]]:
    """Every string constant that is not a docstring, with its line."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstrings.add(id(first.value))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


# A command built in pieces: f"pa {verb}", "uv " + rest, f"run uv {x}". The pieces on their own
# ("pa ", "run uv ") match no whole-command pattern, so a fragment that starts with `pa ` or
# `uv `, or ends with one, is a command being started.
FRAGMENT = re.compile(r"^\s*(?:uv|pa) |(?<![\w./`-])(?:uv|pa) $")


def fragments(source: str) -> list[str]:
    """String pieces of f-strings and `+` concatenations that start or end a `pa`/`uv` command.
    A best-effort AST pass: the constants directly inside a `JoinedStr` or a `BinOp(Add)`."""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        parts: list[ast.expr] = []
        if isinstance(node, ast.JoinedStr):
            parts = list(node.values)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = [node.left, node.right]
        for part in parts:
            if (
                isinstance(part, ast.Constant)
                and isinstance(part.value, str)
                and FRAGMENT.search(part.value)
            ):
                found.append(part.value)
    return found


def test_the_fragment_pass_sees_a_command_built_in_pieces() -> None:
    assert fragments('x = f"pa {verb} now"') == ["pa "]
    assert fragments('x = "uv " + rest') == ["uv "]
    assert fragments('x = f"run pa {verb}"') == ["run pa "]
    assert fragments('x = "run " + "uv " + rest') == ["uv "]
    assert fragments('x = f"{owner_command(name)} first"') == []
    assert fragments('x = "a pa is here " + rest') == []


def test_no_command_is_built_in_pieces_that_starts_with_uv_or_pa() -> None:
    hits = []
    for path in sorted(SRC.rglob("*.py")):
        for piece in fragments(path.read_text(encoding="utf-8")):
            hits.append(f"src/pa/{path.relative_to(SRC).as_posix()}: {piece!r}")
    assert not hits, "\n".join(hits)


def test_no_string_in_the_program_tells_the_owner_to_type_uv_or_pa() -> None:
    hits: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        for line, text in string_literals(path):
            for hit in leaks(text):
                if (relative, hit) not in DEVELOPER_STRINGS:
                    hits.append(f"src/pa/{relative}:{line}: {hit!r} in {text[:70]!r}")
    assert not hits, "owner-facing text names uv or pa:\n" + "\n".join(hits)


def test_the_guard_itself_catches_what_it_is_for() -> None:
    assert leaks("Run: uv run pa onboard")
    assert leaks("run `pa run` first") and leaks("then pa telegram pair") and leaks("(pa run)")
    assert leaks("uv sync --locked") and leaks("use the Python that uv installs")
    assert not leaks("Run: john onboard") and not leaks("a pa is not a command in this sentence")
    assert not leaks("Per-user data in the Documents folder")  # "uv" inside a word is not a hit


def test_john_help_never_mentions_pa_or_uv() -> None:
    assert not leaks(john_help())


def test_every_screen_of_the_root_help_and_a_verb_help_is_clean(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for argv in (["--help"], ["doctor", "--help"], ["onboard", "--help"], ["update", "--help"]):
        parser = build_parser("john")
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
        assert not leaks(capsys.readouterr().out), argv


def test_the_hidden_alias_still_runs_but_is_never_shown() -> None:
    """`pa` is a developer alias: it parses the same verbs, and its argparse usage line is the only
    place the name appears (a developer typed it)."""
    assert "doctor" in verbs() and "onboard" in verbs()
    done = subprocess.run(
        [sys.executable, "-c", "import pa.app; print(pa.app.build_parser('pa').prog)"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout.strip() == "pa"


# --- documents ------------------------------------------------------------------------------------

DEVELOPER_BLOCK = re.compile(
    r"<!-- developer:start -->.*?<!-- developer:end -->", re.DOTALL | re.IGNORECASE
)
# The sections of the operations guide an owner reads. Every other section is a developer note
# (how a slice was built and verified) and is marked as such at the top of the file.
OWNER_SECTIONS = (
    "Start-up order",
    "Effects and owner decisions",
    "Erasure and forget",
    "Backup, restore and the deletion manifest",
    "Telegram control channel",
    "Onboarding, real sources and `/status` health",
    "Guided setup",
    "The John AI command line",
    "Windows autostart",
    "Installing and updating John AI",
)


def owner_text(path: Path) -> str:
    return DEVELOPER_BLOCK.sub("", path.read_text(encoding="utf-8"))


def sections(text: str) -> dict[str, str]:
    """`## heading` -> its body, up to the next `## ` heading (sub-sections belong to it)."""
    parts = re.split(r"(?m)^## ", text)
    return {part.split("\n", 1)[0].strip(): part for part in parts[1:]}


def doc_leaks(text: str) -> list[str]:
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        for hit in leaks(line):
            hits.append(f"{number}: {hit!r} in {line.strip()[:80]!r}")
    return hits


def test_the_readme_quick_start_never_needs_uv_or_pa() -> None:
    assert not doc_leaks(owner_text(ROOT / "README.md"))


def test_the_setup_guide_never_needs_uv_or_pa() -> None:
    assert not doc_leaks(owner_text(ROOT / "docs" / "setup.md"))


def test_the_owner_sections_of_the_operations_guide_never_need_uv_or_pa() -> None:
    text = owner_text(ROOT / "docs" / "operations.md")
    found = sections(text)
    hits: list[str] = []
    for wanted in OWNER_SECTIONS:
        matches = [name for name in found if name.startswith(wanted)]
        assert matches, f"operations.md has no section starting {wanted!r}"
        for name in matches:
            hits += [f"[{name}] {hit}" for hit in doc_leaks(found[name])]
    assert not hits, "\n".join(hits)


def test_the_operations_guide_says_which_sections_are_for_developers() -> None:
    head = "\n".join(
        (ROOT / "docs" / "operations.md").read_text(encoding="utf-8").splitlines()[:12]
    )
    assert "developer" in head.lower() and "uv" in head


def test_the_readme_says_developers_use_uv_and_owners_never_do() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8").lower()
    assert "developers use `uv sync --locked`" in text
    assert "owners never need uv" in text


def test_the_installer_output_names_only_john(tmp_path: Path) -> None:
    """Every line the installer prints, in a real run and a dry run, on both systems, and the text
    of the two scripts themselves (their messages are the first thing a person reads)."""
    from tests.unit.test_install import Rig

    for name, windows in (("posix", False), ("windows", True)):
        folder = tmp_path / name
        folder.mkdir()
        rig = Rig(folder, windows=windows)
        assert install.run_install(rig.host, rig.repo) == 0
        assert not leaks(rig.said()), (name, rig.said())
        assert rig.lines[-1] == "Installed. From now on, type john."
        rig.lines.clear()
        assert install.run_install(rig.host, rig.repo, dry_run=True) == 0
        assert not leaks(rig.said())
    for script in ("install.ps1", "install.sh"):
        text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
        assert not leaks(text), script


def test_no_pinned_screen_says_uv_or_pa() -> None:
    """The CLI snapshots (the screens as drawn) carry no `uv run` and no `pa <verb>`."""
    snapshots = sorted((ROOT / "tests" / "snapshots" / "cli").glob("*.txt"))
    assert snapshots
    for path in snapshots:
        assert not leaks(path.read_text(encoding="utf-8")), path.name


# --- the developer docs say john too (D4.17c) ----------------------------------------------------
# `pa` is a hidden alias and `python -m pa.evaluation` a module entry for scripts: every document a
# person or a developer reads names `john <verb>` and `john eval`. This reads the whole file,
# developer blocks included, and checks `pa <verb>` forms only (`uv run pytest` stays: it is the
# developer's test runner, and `pa-qwen3.5-4b:8k` is a model name, not a command).
MODULE_ENTRY = re.compile(r"python -m pa\.evaluation\b")
JOHN_DOCS = (
    ROOT / "README.md",
    ROOT / "docs" / "setup.md",
    ROOT / "docs" / "operations.md",
    *sorted((ROOT / "docs" / "probes").glob("*.md")),
)


def alias_forms(text: str) -> list[str]:
    found = [m.group(0) for m in pa_verb_pattern().finditer(text)]
    return found + [m.group(0) for m in MODULE_ENTRY.finditer(text)]


@pytest.mark.parametrize("path", JOHN_DOCS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_document_tells_anyone_to_type_the_hidden_alias_or_the_module_entry(path: Path) -> None:
    hits = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        hits += [f"{number}: {hit!r} in {line.strip()[:80]!r}" for hit in alias_forms(line)]
    assert not hits, "write `john <verb>` / `john eval`:\n" + "\n".join(hits)


def test_the_alias_guard_catches_a_probe_and_an_evaluation_but_not_a_model_name() -> None:
    assert alias_forms("uv run pa probe tokens") == ["pa probe"]
    assert alias_forms("uv run python -m pa.evaluation validate x") == ["python -m pa.evaluation"]
    assert alias_forms("john eval validate x; john probe tools") == []
    assert alias_forms("the model pa-qwen3.5-4b:8k and a pa is here") == []
    assert verbs() >= {"probe", "eval"}  # both are real verbs of the parser, so both are matched
