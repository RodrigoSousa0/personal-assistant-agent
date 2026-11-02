"""The chat skills that ship with John AI, and the tools each one offers (AD-30 3, D4.17d).

A shipped skill is package data (`templates/skills/<name>/SKILL.md`), read-only like the agent
template: a frontmatter block (name, version, role, description, the tools it offers) and a short
body. It is not a model-written chat skill (`SkillRegistry.write_chat_skill`) and it is not the
procedure-scope skills of D7: nothing the model writes can create, change or shadow one.

**Progressive disclosure.** The core prompt carries the 11 core tools (1,997 of the 2,000 tokens
of schema the chat profile allows), so a tool that is only sometimes needed is not in it. Instead
the pack lists each shipped skill's index line (`name: use when ...`), and `skill view <name>`
shows the body and adds the skill's tools to the request for the rest of the turn
(`TurnState.loaded_skills`, read by the tools' `prepare` gate in `pa.agents.chat_flights`). The
skill adds no capability: the tools stay code, with typed arguments, provenance and the same
guards as the core ones. Loading is the model's call; no code looks at the owner's words to decide
it.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import resources

from pa.agents.agent_template import TEMPLATE_DIR, TEMPLATE_PACKAGE, parse_template
from pa.core.results import ErrorCategory, PaError

SKILLS_DIR = "skills"
SKILL_FILE = "SKILL.md"
MAX_DESCRIPTION_CHARS = 100


@dataclass(frozen=True, slots=True)
class ShippedSkill:
    name: str
    description: str  # "Use when ...": what the pack's index line says
    body: str
    tools: tuple[str, ...]

    @property
    def index_line(self) -> str:
        return f"{self.name}: {self.description}"


def parse_skill(text: str) -> ShippedSkill:
    """A shipped skill from its file text, or `invalid_input`."""
    keys, body = parse_template(text.replace("\r\n", "\n"))
    if keys["role"] != "skill":
        raise PaError(ErrorCategory.INVALID_INPUT, "a shipped skill has the role skill")
    description = keys.get("description", "")
    if not description or len(description) > MAX_DESCRIPTION_CHARS or "\n" in description:
        raise PaError(ErrorCategory.INVALID_INPUT, "a shipped skill has a short description")
    tools = tuple(part.strip() for part in keys["tools"].split(",") if part.strip())
    if not tools:
        raise PaError(ErrorCategory.INVALID_INPUT, "a shipped skill offers at least one tool")
    return ShippedSkill(keys["name"], description, body, tools)


@cache
def shipped_skills() -> tuple[ShippedSkill, ...]:
    """Every skill under `templates/skills`, by name. A file that does not parse is a packaging
    fault and raises (a test pins the shipped set)."""
    root = resources.files(TEMPLATE_PACKAGE).joinpath(TEMPLATE_DIR, SKILLS_DIR)
    found: list[ShippedSkill] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir():
            continue
        skill = parse_skill(entry.joinpath(SKILL_FILE).read_text(encoding="utf-8"))
        if skill.name != entry.name:
            raise PaError(ErrorCategory.INVALID_INPUT, "a shipped skill's folder is its name")
        found.append(skill)
    return tuple(found)


def shipped_skill(name: str) -> ShippedSkill | None:
    return next((s for s in shipped_skills() if s.name == name), None)


def shipped_names() -> frozenset[str]:
    return frozenset(s.name for s in shipped_skills())


__all__ = [
    "ShippedSkill",
    "parse_skill",
    "shipped_names",
    "shipped_skill",
    "shipped_skills",
]
