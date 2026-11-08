"""Load a shipped agent template (AD-30 section 3).

An agent's guidance is a markdown file shipped inside the package (`templates/john.agent.md`):
a header comment (provenance, never sent), a frontmatter block of `key: value` lines that code and
tests read (name, version, role, the core tool names), and the body that the model receives. The
template is package data and is read-only: nothing here writes, and no tool lets the model edit
it. Its content hash is its prompt version, so a changed word is a new version that a test pins
against the role card.

Format after BMAD's agent files and OpenClaw's bootstrap files (both MIT, see
THIRD_PARTY_NOTICES.md). The parser is deliberately tiny: single-line keys, no YAML.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from importlib import resources

from pa.core.results import ErrorCategory, PaError

TEMPLATE_PACKAGE = "pa.agents"
TEMPLATE_DIR = "templates"
_REQUIRED_KEYS = ("name", "version", "role", "tools")
NO_TOOLS = "none"


@dataclass(frozen=True, slots=True)
class AgentTemplate:
    name: str
    version: str
    role: str
    tools: tuple[str, ...]
    body: str  # what the model receives (no comment, no frontmatter)
    content_hash: str  # sha256 of the whole file, hex

    @property
    def prompt_version(self) -> str:
        """`john-agent-<first 12 hex of the file hash>`: pinned by the CHAT role card's test."""
        return f"{self.name}-agent-{self.content_hash[:12]}"


def parse_template(text: str) -> tuple[dict[str, str], str]:
    """The frontmatter keys and the body of a template text, or `invalid_input`."""
    rest = text.lstrip()
    if rest.startswith("<!--"):
        end = rest.find("-->")
        if end < 0:
            raise PaError(ErrorCategory.INVALID_INPUT, "an unterminated header comment")
        rest = rest[end + 3 :].lstrip()
    lines = rest.split("\n")
    if lines[0].strip() != "---" or "---" not in [line.strip() for line in lines[1:]]:
        raise PaError(ErrorCategory.INVALID_INPUT, "a template starts with a --- block")
    close = [line.strip() for line in lines].index("---", 1)
    keys: dict[str, str] = {}
    for line in lines[1:close]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip() or key.strip() in keys:
            raise PaError(ErrorCategory.INVALID_INPUT, "template keys are single-line key: value")
        keys[key.strip()] = value.strip()
    missing = [k for k in _REQUIRED_KEYS if not keys.get(k)]
    if missing:
        raise PaError(ErrorCategory.INVALID_INPUT, f"the template lacks: {', '.join(missing)}")
    body = "\n".join(lines[close + 1 :]).strip()
    if not body:
        raise PaError(ErrorCategory.INVALID_INPUT, "a template needs a body")
    return keys, body


def parse(text: str) -> AgentTemplate:
    keys, body = parse_template(text)
    # `tools: none` is a tool-free role (the owner-facts pass): no tool names, not a tool "none".
    names = () if keys["tools"].strip() == NO_TOOLS else keys["tools"].split(",")
    tools = tuple(part.strip() for part in names if part.strip())
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return AgentTemplate(keys["name"], keys["version"], keys["role"], tools, body, digest)


def load_template(file_name: str) -> AgentTemplate:
    """Read `templates/<file_name>` from the installed package (read-only)."""
    resource = resources.files(TEMPLATE_PACKAGE).joinpath(TEMPLATE_DIR, file_name)
    try:
        text = resource.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the agent template is missing") from exc
    return parse(text.replace("\r\n", "\n"))


JOHN_TEMPLATE_FILE = "john.agent.md"


def john_template() -> AgentTemplate:
    return load_template(JOHN_TEMPLATE_FILE)


OWNER_FACTS_TEMPLATE_FILE = "owner-facts.agent.md"


def owner_facts_template() -> AgentTemplate:
    """The tool-free sibling that reads one owner message for durable facts (D4.17f)."""
    return load_template(OWNER_FACTS_TEMPLATE_FILE)


SKILL_LEARNER_TEMPLATE_FILE = "skill-learner.agent.md"


def skill_learner_template() -> AgentTemplate:
    """The tool-free sibling that reads the owner's recent messages for a repeated ask (D4.17j)."""
    return load_template(SKILL_LEARNER_TEMPLATE_FILE)


__all__ = [
    "JOHN_TEMPLATE_FILE",
    "NO_TOOLS",
    "OWNER_FACTS_TEMPLATE_FILE",
    "SKILL_LEARNER_TEMPLATE_FILE",
    "AgentTemplate",
    "john_template",
    "load_template",
    "owner_facts_template",
    "parse",
    "parse_template",
    "skill_learner_template",
]
