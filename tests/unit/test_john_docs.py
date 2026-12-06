"""D11.2 acceptance 7: the guides name only `john` commands that exist.

Every `john ...` line in a code block of the README and the setup guide must parse with the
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
        if "john" not in line:
            continue
        tail = line.split("john", 1)[1].split("#", 1)[0]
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
        "john onboard",
        "--non-interactive",
        "--flow advanced",
        "john onboard google",
        "john pairing list",
        "john pairing approve",
        "john status",
        "john logs",
        "john",
    ):
        assert needle in text, needle


def test_every_john_verb_named_in_the_guides_exists() -> None:
    known = verbs()
    for guide in GUIDES:
        for match in re.finditer(r"`john (\w+)", guide.read_text(encoding="utf-8")):
            assert match.group(1) in known, f"{guide.name}: `john {match.group(1)}`"


RELEASE_DOCS = (
    ROOT / "docs" / "archive" / "release-v1.md",
    ROOT / "docs" / "archive" / "release-v1.1.md",
    ROOT / "docs" / "release-v2.md",
    ROOT / "docs" / "archive" / "HANDOFF-2026-11-09.md",
)


def inline_john_commands(text: str) -> list[list[str]]:
    """Every `john ...` span in running text whose words are all plain (no placeholder text)."""
    found: list[list[str]] = []
    for span in re.findall(r"`(john(?: [^`]*)?)`", text):
        tail = re.sub(r"<[^>]+>", "placeholder", span.split("john", 1)[1])
        words = shlex.split(tail)
        if all(re.fullmatch(r"[A-Za-z0-9_./=-]+", w) for w in words):
            found.append(words)
    return found


def troubleshooting_block() -> str:
    text = (ROOT / "docs" / "operations.md").read_text(encoding="utf-8")
    return text.split("## Troubleshooting v1", 1)[1]


@pytest.mark.parametrize("path", RELEASE_DOCS, ids=lambda p: p.name)
def test_release_docs_name_only_john_commands_that_exist(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    commands = inline_john_commands(text)
    assert commands, f"{path.name} shows no john command"
    parser = build_parser("john")
    for argv in commands:
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            raise AssertionError(f"`john {' '.join(argv)}` is not a john command") from exc


def test_the_v1_troubleshooting_block_names_only_john_commands_that_exist() -> None:
    commands = inline_john_commands(troubleshooting_block())
    assert commands
    parser = build_parser("john")
    for argv in commands:
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            raise AssertionError(f"`john {' '.join(argv)}` is not a john command") from exc
