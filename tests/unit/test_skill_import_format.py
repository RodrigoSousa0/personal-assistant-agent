"""The strict SKILL.md subset: what is accepted and every construct that is refused (D7.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.skills.skillmd import (
    RESOURCE_MESSAGE,
    SkillFormatError,
    body_problems,
    parse_skill_md,
)

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "sim"
    / "skills"
    / "development"
    / "task-slot-preparation.SKILL.md"
)
GOOD = """---
name: slot-prep
version: 1
family: task-slot-preparation
description: Prepare a study slot before a dated deadline.
preconditions: obligation_kind=deadline,bill; tentative=false
stop: no legal slot | missing deadline
---
# Prepare

Read the deadline.
Propose the earliest legal slot.
"""


def test_the_synthetic_fixture_blueprint_parses() -> None:
    parsed = parse_skill_md(FIXTURE.read_bytes())
    assert (parsed.name, parsed.version, parsed.family) == (
        "task-slot-preparation",
        "1",
        "task-slot-preparation",
    )
    assert parsed.preconditions == (("obligation_kind", ("deadline",)), ("tentative", ("false",)))
    assert parsed.stop_conditions == ("no legal slot exists", "the deadline is missing")
    assert parsed.body.startswith("# Prepare a task slot")


def test_a_valid_file_parses_into_structured_pieces() -> None:
    parsed = parse_skill_md(GOOD.encode())
    assert parsed.preconditions == (
        ("obligation_kind", ("deadline", "bill")),
        ("tentative", ("false",)),
    )
    assert parsed.stop_conditions == ("no legal slot", "missing deadline")
    assert parsed.body == "# Prepare\n\nRead the deadline.\nPropose the earliest legal slot."


def edit(old: str, new: str) -> bytes:
    assert old in GOOD, old
    return GOOD.replace(old, new).encode()


DESCRIPTION = "description: Prepare a study slot before a dated deadline."
STOP = "stop: no legal slot | missing deadline"
REFUSED: list[tuple[str, bytes, str]] = [
    ("missing key", edit(STOP + "\n", ""), "missing"),
    ("extra key", edit("---\n# Prepare", "extra: x\n---\n# Prepare"), "unknown"),
    ("duplicate key", edit("version: 1\n", "version: 1\nversion: 2\n"), "duplicate"),
    ("folded value", edit(DESCRIPTION, "description: >"), "multi-line"),
    ("continuation line", edit(DESCRIPTION, "description: first\n  second"), "single-line"),
    ("tab", edit("Read the deadline.", "Read\tthe deadline."), "control"),
    ("nul", edit("Read the deadline.", "Read\x00 it"), "control"),
    ("carriage return", edit("\n# Prepare", "\r\n# Prepare"), "use LF line endings"),
    ("byte order mark", b"\xef\xbb\xbf" + GOOD.encode(), "control"),
    ("backtick fence", edit("Read the deadline.", "```sh\nls\n```"), "fenced"),
    ("tilde fence", edit("Read the deadline.", "~~~\nls\n~~~"), "fenced"),
    ("html tag", edit("Read the deadline.", "<script>x</script>"), "HTML"),
    ("html comment", edit("Read the deadline.", "<!-- hidden -->"), "HTML"),
    (
        "markdown link",
        edit("Read the deadline.", "See [guide](references/g.md)."),
        RESOURCE_MESSAGE,
    ),
    ("markdown image", edit("Read the deadline.", "![chart](chart.png)"), RESOURCE_MESSAGE),
    (
        "reference link",
        edit("Read the deadline.", "See [guide][1]\n\n[1]: other.md"),
        RESOURCE_MESSAGE,
    ),
    (
        "link text with a line break",
        edit("Read the deadline.", "See [see\nscript](scripts/run.sh)."),
        RESOURCE_MESSAGE,
    ),
    (
        "image alt text with a line break",
        edit("Read the deadline.", "![a\nb](img/x.png)"),
        RESOURCE_MESSAGE,
    ),
    (
        "link target with a line break",
        edit("Read the deadline.", "See [guide](scripts/\nrun.sh)."),
        RESOURCE_MESSAGE,
    ),
    (
        "reference link text with a line break",
        edit("Read the deadline.", "See [the\nguide][1]."),
        RESOURCE_MESSAGE,
    ),
    ("bare url", edit("Read the deadline.", "Open https://example.invalid/x"), RESOURCE_MESSAGE),
    ("not utf-8", b"\xff\xfe\x00", "UTF-8"),
    ("over 32 KiB", GOOD.encode() + b"x" * 33_000, "exceeds"),
    ("empty body", GOOD.split("---\n# Prepare")[0].encode() + b"---\n\n \n", "empty"),
    ("no frontmatter", b"# Just text\n", "must start"),
    ("unclosed frontmatter", edit("\n---\n# Prepare", "\n# Prepare"), "not closed"),
    (
        "malformed preconditions",
        edit("obligation_kind=deadline,bill; tentative=false", "obligation_kind"),
        "preconditions",
    ),
    ("empty stop entry", edit("no legal slot | missing deadline", "a | | b"), "stop"),
]


@pytest.mark.parametrize(("label", "data", "expected"), REFUSED, ids=[r[0] for r in REFUSED])
def test_each_forbidden_construct_is_refused(label: str, data: bytes, expected: str) -> None:
    with pytest.raises(SkillFormatError) as caught:
        parse_skill_md(data)
    assert expected in str(caught.value), label


def test_resource_references_are_reported_as_unsupported() -> None:
    assert "unsupported" in RESOURCE_MESSAGE
    assert body_problems("See [guide](references/guide.md).") == (RESOURCE_MESSAGE,)


def test_plain_procedure_prose_is_clean() -> None:
    assert body_problems("# Goal\n\nSteps:\n- Read the deadline\n- Ask first\n") == ()
