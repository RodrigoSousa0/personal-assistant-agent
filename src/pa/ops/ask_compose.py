"""The one compose path of the chat agent (AD-30, D4.17b), for Telegram and the `john` session.

`ChatParts` is the static half of the chat agent's wiring (the context reader, the notes, the
skills, the retrieval, the calendar adapter), built once by `pa.app`; each transport adds its own
control IDs and `blocking` function with `ChatParts.agent` and then calls `answer_chat`. Telegram
(the supervisor) and the `john` session take that one path, so the same scripted turn gives
the same reply, effects and provenance in both.

Reading is by owner-bound services; the tools write through the services that own the rule.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic_ai.models import Model

from pa.agents.ask_memory import AskRetrieval
from pa.agents.ask_reference import ReferenceReader
from pa.agents.ask_sources import SourceStatusReader
from pa.agents.chat import ChatAgent, ChatResult
from pa.agents.chat_context import ChatContextReader
from pa.agents.chat_tools import CalendarPort, ChatEnv
from pa.agents.evidence import Retriever
from pa.agents.role_tools import ChatBudget
from pa.channel.skill_confirm import SkillConfirmations
from pa.channel.tools_commands import TELEGRAM_CHANNEL
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.mcp_client.service import McpService
from pa.memory.conversation import Turn
from pa.memory.notes import OwnerNotes
from pa.skills.registry import SkillRegistry
from pa.web.commands import SitesService
from pa.web.search import WebSearch


class Blocking(Protocol):
    """Runs a database function off the event loop (`pa.ops.runtime.BlockingRunner`), or inline."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


JOHN_MD_BYTES = 8_192


def john_md_reader(path: Path) -> Callable[[], str | None]:
    """The owner's own `john.md`, read fresh each turn (they edit it in an editor), at most 8 KiB.
    The model never writes it (AD-30 11.4); a missing or unreadable file is no file."""

    def read() -> str | None:
        try:
            if not path.is_file():
                return None
            with path.open("rb") as handle:
                return handle.read(JOHN_MD_BYTES).decode("utf-8", errors="replace")
        except OSError:
            return None

    return read


# --- the chat agent (AD-30) -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChatParts:
    """What the chat agent needs that does not depend on the transport. `pa.app` builds it from the
    process wiring; a transport turns it into a `ChatAgent` with its own control chat."""

    context: ChatContextReader
    notes: OwnerNotes
    skills: SkillRegistry
    sources: SourceStatusReader
    retrieval: AskRetrieval | None = None
    retriever: Retriever | None = None
    reference: ReferenceReader | None = None
    calendar: CalendarPort | None = None
    calendar_problem: Callable[[], str | None] | None = None
    calendar_id: str = "primary"
    edits_enabled: bool = True
    web: WebSearch | None = None
    mcp: McpService | None = None
    # Where a proposed chat skill waits for the owner's tap; the transport redeems it.
    skill_confirm: SkillConfirmations | None = None

    def agent(
        self,
        model: Model,
        clock: Clock,
        store: Store,
        *,
        owner_id: OwnerId,
        control_connection_id: ConnectionId,
        control_chat_id: str,
        owner_entity: EntityId,
        blocking: Blocking,
        sites: SitesService | None = None,
        confirm_channel: str = TELEGRAM_CHANNEL,
    ) -> ChatAgent:
        env = ChatEnv(
            store=store,
            clock=clock,
            owner_id=owner_id,
            control_connection_id=control_connection_id,
            control_chat_id=control_chat_id,
            owner_entity=owner_entity,
            notes=self.notes,
            skills=self.skills,
            sources=self.sources,
            context=self.context,
            blocking=blocking,
            retrieval=self.retrieval,
            retriever=self.retriever,
            reference=self.reference,
            calendar=self.calendar,
            calendar_problem=self.calendar_problem,
            calendar_id=self.calendar_id,
            sites=sites,
            edits_enabled=self.edits_enabled,
            web=self.web,
            mcp=self.mcp,
            skill_confirm=self.skill_confirm,
            confirm_channel=confirm_channel,
        )
        return ChatAgent(model, clock, env)


async def answer_chat(
    agent: ChatAgent,
    ctx: TrustedContext,
    turn: Turn,
    *,
    budget: ChatBudget,
    language: str | None,
    minimal: bool,
) -> ChatResult:
    """Run the chat agent on one stored owner turn (Telegram and the terminal both store the
    question first, so the turn has its `turn_id`, its session and its event before the first
    tool call). The caller keeps `budget` to read the model calls back after a failure."""
    return await agent.run(
        ctx,
        turn.text,
        sent_at=turn.created_at,
        message_id=turn.provider_message_id or turn.turn_id,
        turn_id=turn.turn_id,
        session_id=turn.session_id,
        before_seq=turn.seq,
        message_event=turn.event_id,
        episode=budget.episode,
        language=language,
        minimal=minimal,
        budget=budget,
    )
