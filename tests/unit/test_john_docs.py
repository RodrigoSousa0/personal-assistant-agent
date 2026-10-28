"""D11.2 acceptance 7: the guides name only `john` commands that exist.

Every `uv run john ...` line in a code block of the README and the setup guide must parse with the
real parser, and every `john <verb>` named in running text must be a verb. A command removed or
renamed in the code fails here until the guide follows.
"""

from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path

import pytest

from pa.app import build_parser

ROOT = Path(__file__).resolve().parents[2]
GUIDES = (ROOT / "README.md", ROOT / "docs" / "setup.md")


def code_blocks(path: Path) -> list[str]:
    lines: list[str] = []
    inside = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            inside = not inside
        elif inside:
            lines.append(line)
    return lines


def john_commands(path: Path) -> list[list[str]]:
    found: list[list[str]] = []
    for line in code_blocks(path):
        if "uv run john" not in line:
            continue
        tail = line.split("uv run john", 1)[1].split("#", 1)[0]
        tail = re.sub(r"<[^>]+>", "placeholder", tail)
        found.append(shlex.split(tail))
    return found


def verbs() -> set[str]:
    parser = build_parser("john")
    (sub,) = (a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(sub.choices)


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: p.name)
def test_every_john_command_in_a_guide_parses(guide: Path) -> None:
    commands = john_commands(guide)
    assert commands, f"{guide.name} shows no john command"
    parser = build_parser("john")
    for argv in commands:
        try:
            parser.parse_args(argv)
        except SystemExit as exc:  # argparse exits on an unknown verb, flag or choice
            raise AssertionError(f"`john {' '.join(argv)}` is not a john command") from exc


def test_the_setup_guide_names_the_main_entry_points() -> None:
    text = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8")
    for needle in (
        "uv run john onboard",
        "--non-interactive",
        "--flow advanced",
        "john onboard google",
        "john pairing list",
        "john pairing approve",
        "john status",
        "john logs",
        "uv run john",
    ):
        assert needle in text, needle


def test_every_john_verb_named_in_the_guides_exists() -> None:
    known = verbs()
    for guide in GUIDES:
        for match in re.finditer(r"`john (\w+)", guide.read_text(encoding="utf-8")):
            assert match.group(1) in known, f"{guide.name}: `john {match.group(1)}`"
