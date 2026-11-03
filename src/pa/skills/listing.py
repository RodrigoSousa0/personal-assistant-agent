"""`/skills`: the skills John AI has (D4.17c, AD-30 11.3).

There is nothing to switch on or off any more: the calendar and task tools are core tools of the
chat agent, and the skills are text. The listing shows the skills that ship with John AI (read-only
package data, which add tools when the agent reads them) and the chat skills John AI wrote for the
owner on request, with the date each was last changed. It is the same text in the Telegram chat
and in the terminal, written by code from stored records, and it is language-neutral.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.agents.shipped_skills import ShippedSkill, shipped_skills
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.skills.registry import SkillRegistry

__all__ = ["SkillListing"]


class SkillListing:
    """Reads the skills for one owner. Read-only."""

    def __init__(
        self, store: Store, clock: Clock, shipped: Sequence[ShippedSkill] | None = None
    ) -> None:
        self._registry = SkillRegistry(store, clock)
        # By name, whatever order the caller or the file system gave: every channel lists the same.
        self._shipped = tuple(
            sorted(shipped_skills() if shipped is None else shipped, key=lambda s: s.name)
        )

    def render(self, ctx: TrustedContext) -> str:
        require_owner_channel(ctx)
        lines = ["Skills John AI has (it reads one when it fits what you ask):"]
        for skill in self._shipped:
            lines.append(f"{skill.index_line} (ships with John AI)")
        for written in self._registry.chat_skills(ctx):
            lines.append(f"{written.name}: {written.description} (written in chat)")
        lines.append("Ask John AI in the chat to write a skill, change one or forget it.")
        return "\n".join(lines)
