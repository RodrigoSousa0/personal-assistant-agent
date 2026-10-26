"""Strict, dependency-free reader for the SKILL.md subset the assistant imports (plan 3.4, D7.1).

The format is deliberately smaller than the public one: a frontmatter block of six single-line
`key: value` pairs and a plain-text body. Everything that could make an import act as more than
text is refused rather than sanitised: code fences, HTML, links and images (resources are not
supported, so an unread or changed resource cannot bypass validation), control characters and
multi-line values. Nothing here executes, fetches or resolves anything, and there is no YAML
parser to surprise us. `body_problems` is shared with development validation so a learned body
is held to the same rules as an imported one.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

MAX_SOURCE_BYTES = 32_768
MAX_BODY_BYTES = 32_768  # same limit as pa.skills.context.MAX_BODY_BYTES and the schema
KEYS = ("name", "version", "family", "description", "preconditions", "stop")

RESOURCE_MESSAGE = "resource references (links, images, files) are unsupported"

_FENCE = re.compile(r"```|~~~")
_HTML = re.compile(r"<\s*/?\s*[A-Za-z!?][^<>]*>")
# [text](target), ![alt](target) and [text][ref]. The text and the target may span lines: a
# renderer joins them, so excluding a newline would let "[see\nscript](run.sh)" through.
_MD_LINK = re.compile(r"!?\[[^\]]*\]\s*[(\[][^)\]]*[)\]]")
# [ref]: target
_MD_DEFINITION = re.compile(r"^\s*\[[^\]]+\]:\s*\S", re.MULTILINE)
_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://|\bwww\.|\bmailto:")
_LINE = re.compile(r"([a-z]+): (\S(?:.*\S)?)")
_FOLDED = frozenset({">", "|", ">-", "|-", ">+", "|+"})
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


class SkillFormatError(ValueError):
    """The bytes are not an acceptable skill file; the message names the first violation."""


@dataclass(frozen=True, slots=True)
class ParsedSkill:
    """Syntax-level result; the importer turns it into a validated manifest."""

    name: str
    version: str
    family: str
    description: str
    preconditions: tuple[tuple[str, tuple[str, ...]], ...]
    stop_conditions: tuple[str, ...]
    body: str


def body_problems(text: str) -> tuple[str, ...]:
    """Stable, content-free reasons the text is not plain procedure prose. Empty means clean."""
    problems: list[str] = []
    if any(ch != "\n" and unicodedata.category(ch) in _BAD_CATEGORIES for ch in text):
        problems.append("control characters (including tabs) are not allowed")
    if _FENCE.search(text):
        problems.append("fenced code blocks are not allowed")
    if _HTML.search(text):
        problems.append("HTML is not allowed")
    if _MD_LINK.search(text) or _MD_DEFINITION.search(text) or _URL.search(text):
        problems.append(RESOURCE_MESSAGE)
    return tuple(problems)


def parse_skill_md(data: bytes) -> ParsedSkill:
    if len(data) > MAX_SOURCE_BYTES:
        raise SkillFormatError(f"skill file exceeds {MAX_SOURCE_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SkillFormatError("skill file is not valid UTF-8") from None
    if "\r" in text:
        raise SkillFormatError("use LF line endings (a carriage return was found)")
    problems = body_problems(text)
    if problems:
        raise SkillFormatError(problems[0])
    lines = text.split("\n")
    if lines[0] != "---":
        raise SkillFormatError("skill file must start with a '---' frontmatter block")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise SkillFormatError("frontmatter block is not closed with '---'") from None
    values: dict[str, str] = {}
    for line in lines[1:end]:
        match = _LINE.fullmatch(line)
        if match is None:
            raise SkillFormatError("frontmatter lines must be single-line 'key: value' pairs")
        key, value = match.group(1), match.group(2)
        if key not in KEYS:
            raise SkillFormatError(f"unknown frontmatter key {key!r}")
        if key in values:
            raise SkillFormatError(f"duplicate frontmatter key {key!r}")
        if value in _FOLDED:
            raise SkillFormatError("multi-line values are not supported")
        values[key] = value
    missing = [key for key in KEYS if key not in values]
    if missing:
        raise SkillFormatError(f"missing frontmatter key(s): {', '.join(missing)}")
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise SkillFormatError("skill body is empty")
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise SkillFormatError(f"skill body exceeds {MAX_BODY_BYTES} bytes")
    return ParsedSkill(
        name=values["name"],
        version=values["version"],
        family=values["family"],
        description=values["description"],
        preconditions=_parse_preconditions(values["preconditions"]),
        stop_conditions=_parse_stop(values["stop"]),
        body=body,
    )


def _parse_preconditions(value: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    parsed: list[tuple[str, tuple[str, ...]]] = []
    for part in value.split(";"):
        field, separator, raw = part.strip().partition("=")
        allowed = tuple(item.strip() for item in raw.split(","))
        if not separator or not field.strip() or not all(allowed):
            raise SkillFormatError("preconditions must look like 'field=v1,v2; field=v3'")
        parsed.append((field.strip(), allowed))
    return tuple(parsed)


def _parse_stop(value: str) -> tuple[str, ...]:
    parts = tuple(part.strip() for part in value.split("|"))
    if not all(parts):
        raise SkillFormatError("stop conditions must look like 'a | b' with no empty entry")
    return parts
