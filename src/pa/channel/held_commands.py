"""Which commands an API session runs, proposes, holds or refuses, and the book that holds them
(AD-38 R4, S2, N3; H1c).

The owner router reads a line into a typed request. `behaviour` maps that request, by its class and
its action enum and never by its words, through one closed table:

* `RUN`: the command runs at once, as in Telegram and the terminal;
* `PROPOSE`: the service makes its own confirmation item (a site change, a disconnect); the API
  answers with the item's ID and never the book code or the text that carries it;
* `HOLD`: the command widens what John reaches or erases, so the exact parsed request waits in
  `CommandHolds` as a `command` item and runs only when the owner decides it with an app code;
* `REFUSE`: anything the table does not list (fail closed).

`lan_allows` is the fixed read-only set a `lan` session may run (S1).

`CommandHolds` is a `ConfirmationBook` of `HeldCommand`, behind its own lock like the sites and
disconnect services. The code the book issues is never shown: the item is decided only through the
confirmation desk, with an app code. A held command carries the router-parsed token (a note ID, a
skill name, a host, a sender), never a chat text.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from pa.channel.owner_router import (
    ConversationAction,
    ConversationRequest,
    HelpRequest,
    MemoryAction,
    MemoryRequest,
    ObligationDecision,
    ObligationDecisionKind,
    SitesAction,
    SitesRequest,
    SkillsAction,
    SkillsRequest,
    ToolsAction,
    ToolsRequest,
    WorkflowsAction,
    WorkflowsRequest,
)
from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.models import OwnerCommand, OwnerCommandKind, OwnerInterface
from pa.web.confirm import Binding, ConfirmationBook, Decided, HeldItem, Issued, Redeemed

HELD_REPLY = "Confirm it on the card with a code."


class Behaviour(StrEnum):
    RUN = "run"
    PROPOSE = "propose"
    HOLD = "hold"
    REFUSE = "refuse"


class HeldCommandKind(StrEnum):
    """One member per held row of AD-38 N3. The value is the card's key and part of the digest."""

    FORGET_CHAT = "forget_chat"
    FORGET_NOTE = "forget_note"
    FORGET_NOTE_MESSAGES = "forget_note_messages"
    SKILL_ENABLE = "skill_enable"
    SKILLS_LEARNING_ON = "skills_learning_on"
    SITES_REFRESH = "sites_refresh"
    INCLUDE_SENDER = "include_sender"


ERASING = frozenset(
    {
        HeldCommandKind.FORGET_CHAT,
        HeldCommandKind.FORGET_NOTE,
        HeldCommandKind.FORGET_NOTE_MESSAGES,
    }
)


@dataclass(frozen=True, slots=True)
class HeldCommand:
    """The exact parsed command. `argument` is the router's token (empty when none), already
    free of control characters."""

    kind: HeldCommandKind
    argument: str = ""

    def digest(self) -> str:
        return payload_hash({"kind": self.kind.value, "argument": self.argument})

    @property
    def subject(self) -> str:
        return f"command:{self.kind.value}:{self.argument}"


@dataclass(frozen=True, slots=True)
class Decision:
    behaviour: Behaviour
    held: HeldCommand | None = None


_RUN = Decision(Behaviour.RUN)
_PROPOSE = Decision(Behaviour.PROPOSE)
_REFUSE = Decision(Behaviour.REFUSE)

# The closed tables: every member of every action enum is named, so a new one fails
# `test_every_grammar_entry_is_classified` until someone decides what an API session does with it.
CONVERSATION: Mapping[ConversationAction, Behaviour] = MappingProxyType(
    {
        ConversationAction.NEW: Behaviour.RUN,
        ConversationAction.FORGET_ASK: Behaviour.RUN,
        ConversationAction.FORGET_CONFIRM: Behaviour.HOLD,
        ConversationAction.STOP: Behaviour.RUN,
    }
)
SKILLS: Mapping[SkillsAction, Behaviour] = MappingProxyType(
    {
        SkillsAction.LIST: Behaviour.RUN,
        SkillsAction.DETAIL: Behaviour.RUN,
        SkillsAction.DISABLE: Behaviour.RUN,
        SkillsAction.ENABLE: Behaviour.HOLD,
        SkillsAction.LEARNING: Behaviour.HOLD,  # `learning off` narrows: see `behaviour`
    }
)
MEMORY: Mapping[MemoryAction, Behaviour] = MappingProxyType(
    {
        MemoryAction.SHOW: Behaviour.RUN,
        MemoryAction.FORGET: Behaviour.RUN,
        MemoryAction.FORGET_SOURCES: Behaviour.RUN,
        MemoryAction.PIN: Behaviour.RUN,
        MemoryAction.UNPIN: Behaviour.RUN,
        MemoryAction.FORGET_CONFIRM: Behaviour.HOLD,
        MemoryAction.FORGET_SOURCES_CONFIRM: Behaviour.HOLD,
    }
)
SITES: Mapping[SitesAction, Behaviour] = MappingProxyType(
    {
        SitesAction.LIST: Behaviour.RUN,
        SitesAction.ADD: Behaviour.PROPOSE,
        SitesAction.REMOVE: Behaviour.PROPOSE,
        SitesAction.REFRESH: Behaviour.HOLD,
        SitesAction.CONFIRM: Behaviour.REFUSE,  # carries a book code: refused earlier
    }
)
TOOLS: Mapping[ToolsAction, Behaviour] = MappingProxyType(
    {
        ToolsAction.HUB: Behaviour.RUN,
        ToolsAction.SOURCES: Behaviour.RUN,
        ToolsAction.SOURCE: Behaviour.RUN,
        ToolsAction.TEST: Behaviour.RUN,
        ToolsAction.CONNECT: Behaviour.RUN,
        ToolsAction.SENDERS: Behaviour.RUN,
        ToolsAction.EXCLUDE_SENDER: Behaviour.RUN,
        ToolsAction.MCP: Behaviour.RUN,
        ToolsAction.MCP_SERVER: Behaviour.RUN,
        ToolsAction.MCP_DISABLE: Behaviour.RUN,
        ToolsAction.MCP_OFF: Behaviour.RUN,
        ToolsAction.MCP_LOCAL: Behaviour.RUN,  # the router's own "terminal only" answer (AD-29)
        ToolsAction.DISCONNECT: Behaviour.PROPOSE,
        ToolsAction.INCLUDE_SENDER: Behaviour.HOLD,
        ToolsAction.CONFIRM: Behaviour.REFUSE,
    }
)

# `/workflows` (AD-35): every verb runs. `off`, `delete` and `pin` only narrow or tidy; `on` for a
# `reads` workflow is the owner's own switch, and for a `changes` one the service only asks the desk
# for its `workflow_on` item, which the owner decides with a code, so nothing here activates it.
WORKFLOWS: Mapping[WorkflowsAction, Behaviour] = MappingProxyType(
    {
        WorkflowsAction.LIST: Behaviour.RUN,
        WorkflowsAction.ALL: Behaviour.RUN,
        WorkflowsAction.DETAIL: Behaviour.RUN,
        WorkflowsAction.OFF: Behaviour.RUN,
        WorkflowsAction.ON: Behaviour.RUN,
        WorkflowsAction.DELETE: Behaviour.RUN,
        WorkflowsAction.PIN: Behaviour.RUN,
        WorkflowsAction.UNPIN: Behaviour.RUN,
    }
)

_HELD_OF_MEMORY = {
    MemoryAction.FORGET_CONFIRM: HeldCommandKind.FORGET_NOTE,
    MemoryAction.FORGET_SOURCES_CONFIRM: HeldCommandKind.FORGET_NOTE_MESSAGES,
}


def _sites_host(argument: str) -> str:
    """The host of `refresh [host]`: the router matched the whole line, so it is token two."""
    tokens = argument.split()
    return tokens[1] if len(tokens) > 1 else ""


def behaviour(routed: object) -> Decision:
    """What an API session does with this router result. Decided on types only; a result the
    table does not name is refused."""
    if isinstance(routed, OwnerCommand | ObligationDecision | HelpRequest):
        return _RUN
    if isinstance(routed, ConversationRequest):
        if CONVERSATION.get(routed.action) is Behaviour.HOLD:
            return Decision(Behaviour.HOLD, HeldCommand(HeldCommandKind.FORGET_CHAT))
        return _RUN if routed.action in CONVERSATION else _REFUSE
    if isinstance(routed, SkillsRequest):
        found = SKILLS.get(routed.action)
        if found is None:
            return _REFUSE
        if found is Behaviour.RUN:
            return _RUN
        if routed.action is SkillsAction.ENABLE:
            return Decision(
                Behaviour.HOLD, HeldCommand(HeldCommandKind.SKILL_ENABLE, routed.argument)
            )
        # `learning on` widens what John drafts; `learning off` only narrows, so it runs.
        if routed.argument == "off":  # fail closed: only the narrowing value runs at once
            return _RUN
        return Decision(Behaviour.HOLD, HeldCommand(HeldCommandKind.SKILLS_LEARNING_ON))
    if isinstance(routed, WorkflowsRequest):
        found = WORKFLOWS.get(routed.action)
        return Decision(found) if found is not None else _REFUSE
    if isinstance(routed, MemoryRequest):
        found = MEMORY.get(routed.action)
        if found is None:
            return _REFUSE
        if found is Behaviour.RUN:
            return _RUN
        return Decision(
            Behaviour.HOLD, HeldCommand(_HELD_OF_MEMORY[routed.action], routed.argument)
        )
    if isinstance(routed, SitesRequest):
        found = SITES.get(routed.action)
        if found is Behaviour.HOLD:
            return Decision(
                Behaviour.HOLD,
                HeldCommand(HeldCommandKind.SITES_REFRESH, _sites_host(routed.argument)),
            )
        return Decision(found) if found is not None else _REFUSE
    if isinstance(routed, ToolsRequest):
        found = TOOLS.get(routed.action)
        if found is Behaviour.HOLD:
            return Decision(
                Behaviour.HOLD, HeldCommand(HeldCommandKind.INCLUDE_SENDER, routed.argument)
            )
        return Decision(found) if found is not None else _REFUSE
    return _REFUSE


# --- the `lan` read-only set (S1) ---------------------------------------------------------------

_LAN_COMMANDS = frozenset({OwnerCommandKind.STATUS, OwnerCommandKind.TASKS, OwnerCommandKind.WHY})
_LAN_SKILLS = frozenset({SkillsAction.LIST, SkillsAction.DETAIL})
_LAN_SITES = frozenset({SitesAction.LIST})
_LAN_WORKFLOWS = frozenset({WorkflowsAction.LIST, WorkflowsAction.ALL, WorkflowsAction.DETAIL})
_LAN_TOOLS = frozenset(
    {
        ToolsAction.HUB,
        ToolsAction.SOURCES,
        ToolsAction.SOURCE,
        ToolsAction.SENDERS,
        ToolsAction.MCP,
        ToolsAction.MCP_SERVER,
    }
)
_LAN_MEMORY = frozenset({MemoryAction.SHOW})


def lan_allows(routed: object) -> bool:
    """Is this router result in the fixed read-only set? Anything unlisted is not."""
    if isinstance(routed, OwnerCommand):
        return routed.kind in _LAN_COMMANDS
    if isinstance(routed, ObligationDecision):
        return routed.kind is ObligationDecisionKind.PLAN
    if isinstance(routed, HelpRequest):
        return True
    if isinstance(routed, SkillsRequest):
        return routed.action in _LAN_SKILLS
    if isinstance(routed, SitesRequest):
        return routed.action in _LAN_SITES
    if isinstance(routed, WorkflowsRequest):
        return routed.action in _LAN_WORKFLOWS
    if isinstance(routed, ToolsRequest):
        return routed.action in _LAN_TOOLS
    if isinstance(routed, MemoryRequest):
        return routed.action in _LAN_MEMORY
    return False


# --- the book -----------------------------------------------------------------------------------


class CommandHolds:
    """Held commands, one book for the process. Every method holds one lock and does no I/O under
    it (the app server's worker threads and the supervisor's both reach it)."""

    def __init__(self, clock: Clock) -> None:
        self._book: ConfirmationBook[HeldCommand] = ConfirmationBook(clock)
        self._lock = threading.RLock()

    def hold(self, binding: Binding, command: HeldCommand, asked_in: OwnerInterface) -> Issued:
        """Hold the exact command. The book's code is returned only so the caller can drop it:
        nothing shows it, and the item is decided with an app code through the desk. A newer
        identical request keeps the item's ID."""
        with self._lock:
            return self._book.issue(
                binding,
                command,
                digest=command.digest(),
                subject=command.subject,
                asked_in=asked_in,
                turn_id="",
            )

    def held(self, owner_id: str, now: datetime | None = None) -> tuple[HeldItem[HeldCommand], ...]:
        with self._lock:
            return self._book.held(owner_id, now)

    def decided(self, owner_id: str, item_id: str) -> Decided | None:
        with self._lock:
            return self._book.decided(owner_id, item_id)

    def take(
        self, owner_id: str, item_id: str, digest: str, *, decider: str, answer: str = "yes"
    ) -> Redeemed[HeldCommand]:
        """Decide one item by its ID; it is removed under the lock before it is returned, so one
        of any number of concurrent deciders gets it."""
        with self._lock:
            return self._book.take(owner_id, item_id, digest, decider=decider, answer=answer)

    def purge(self, owner_id: str, drop: Callable[[HeldItem[HeldCommand]], bool]) -> int:
        # The verdict may read the store, so it runs outside the lock.
        return self._book.purge(owner_id, drop)


__all__ = [
    "ERASING",
    "HELD_REPLY",
    "Behaviour",
    "CommandHolds",
    "Decision",
    "HeldCommand",
    "HeldCommandKind",
    "behaviour",
    "lan_allows",
]
