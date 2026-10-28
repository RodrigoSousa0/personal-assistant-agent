"""The closed list of chat tools and the slots the model may fill for each (D4.15, AD-28).

A chat tool is code: a typed handler that is either `read` (answers from the owner's data and
changes nothing) or `effect` (becomes an `ActionProposal` the owner approves with the exact
`/approve` line). The model never sees a tool as something it can call. It sees, for each *active*
skill, one line of prose, picks at most one skill name, and then fills the **slots** of that
skill's tool: short text copied from the owner's own message. Everything else (the time, the
calendar, the connection, the event, the event ID) is resolved by code from trusted values.

This module is data and pure checks. It reads and writes nothing and holds no secret. A skill is
tied to its tool by name here, in code: no skill text can add a tool, a slot or a capability, and a
skill whose name is not in this list is refused when it is stored and never offered.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from pa.core.models import CapabilityId, Record

MAX_PHRASE_CHARS = 80
MAX_TITLE_CHARS = 120
CHAT_SKILL_FAMILY = "chat-tools"

Phrase = Annotated[str, Field(max_length=MAX_PHRASE_CHARS)]


class CreateEventSlots(Record):
    """What the model returns for `calendar-create-event`. Every field is checked by code."""

    title: Annotated[str, Field(max_length=MAX_TITLE_CHARS)] | None
    when_text: Phrase | None
    duration_text: Phrase | None
    ambiguous: bool


class MoveEventSlots(Record):
    """What the model returns for `calendar-move-event` (the D4.12 move slots)."""

    when_text: Phrase | None
    old_when_text: Phrase | None
    day_text: Phrase | None
    target_text: Phrase | None
    ambiguous: bool


class AgendaSlots(Record):
    day_text: Phrase | None
    ambiguous: bool


class TaskListSlots(Record):
    """The task list has nothing to fill: it is the same list `/tasks` shows."""

    ambiguous: bool


class FlightSlots(Record):
    destination_text: Phrase | None
    when_text: Phrase | None
    ambiguous: bool


@dataclass(frozen=True, slots=True)
class ChatTool:
    """One tool of the closed list. `skill` is the built-in SKILL.md that teaches the model how to
    fill `slots`; `cues` are the folded words that make a message worth one model call while the
    skill is active (a skill that is off costs nothing)."""

    tool_id: str
    skill: str
    effect: bool
    capability: CapabilityId | None
    slots: type[Record]
    cues: frozenset[str]
    summary: str


def _tool(
    tool_id: str,
    skill: str,
    slots: type[Record],
    cues: str,
    summary: str,
    capability: CapabilityId | None = None,
) -> ChatTool:
    return ChatTool(
        tool_id, skill, capability is not None, capability, slots, frozenset(cues.split()), summary
    )


# Folded (casefolded, accents removed), English and Portuguese. Over-inclusive on purpose: the
# model then says "none" and the message goes on to the ask step.
CHAT_TOOLS: Mapping[str, ChatTool] = MappingProxyType(
    {
        tool.skill: tool
        for tool in (
            _tool(
                "calendar_create_event",
                "calendar-create-event",
                CreateEventSlots,
                "add create schedule book put block meeting appointment event "
                "adiciona adicionar cria criar marca marcar agenda agendar reuniao evento consulta",
                "Add an event to your calendar",
                CapabilityId.CALENDAR_CREATE_EVENT,
            ),
            _tool(
                "calendar_move_event",
                "calendar-move-event",
                MoveEventSlots,
                "move reschedule postpone delay push mover muda mudar adia adiar remarca remarcar",
                "Move an event in your calendar",
                CapabilityId.CALENDAR_MOVE_EVENT,
            ),
            _tool(
                "agenda_lookup",
                "agenda-lookup",
                AgendaSlots,
                "agenda calendar calendario schedule meetings events reunioes eventos",
                "Show what is in your calendar on a day",
            ),
            _tool(
                "task_list",
                "task-list",
                TaskListSlots,
                "tasks task todo tarefas tarefa",
                "List your open tasks",
            ),
            _tool(
                "flight_search",
                "flight-search",
                FlightSlots,
                "flight flights fly voo voos voar",
                "Note a flight search as a task",
            ),
        )
    }
)


@dataclass(frozen=True, slots=True)
class ToolCatalog:
    """What one message may be offered: the active chat skills, as `(name, summary)`.

    Built by code from the owner's own active skills for this episode; the classifier sees the
    lines, and a name it returns is accepted only if it is one of `names` (an unknown or inactive
    name changes nothing)."""

    entries: tuple[tuple[str, str], ...]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(name for name, _ in self.entries)

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(f"{name}: {summary}" for name, summary in self.entries)

    @property
    def cues(self) -> frozenset[str]:
        """The words that make a message worth a model call because an active skill takes it."""
        found: set[str] = set()
        for name, _ in self.entries:
            tool = CHAT_TOOLS.get(name)
            if tool is not None:
                found |= tool.cues
        return frozenset(found)

    def __bool__(self) -> bool:
        return bool(self.entries)


def tool_for_skill(name: str) -> ChatTool | None:
    """The tool a skill name is tied to, or None when no tool of the closed list has that name."""
    return CHAT_TOOLS.get(name)


def slot_fields(tool: ChatTool) -> tuple[str, ...]:
    return tuple(tool.slots.model_fields)


__all__ = [
    "CHAT_SKILL_FAMILY",
    "CHAT_TOOLS",
    "MAX_PHRASE_CHARS",
    "MAX_TITLE_CHARS",
    "AgendaSlots",
    "ChatTool",
    "CreateEventSlots",
    "FlightSlots",
    "MoveEventSlots",
    "TaskListSlots",
    "ToolCatalog",
    "slot_fields",
    "tool_for_skill",
]
