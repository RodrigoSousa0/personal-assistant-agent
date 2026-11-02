"""The one place a stored question becomes an `AskService` call (D4.14c).

`pa run` (the supervisor's ask step) and the `john` session (`pa.cli.ask.CliAsk`) answer the same
way: the conversation context (recent turns, earlier turns that match, the owner's profile) is read
as plain data, `AskService.ask` gets it with the question, its time and the question's own event
(which the retrieval must not repeat), and the reply is rendered, cited and summarised the same
way. Before this module each had its own copy, so a change to the memory retrieval reached only
one of them. Only the transport differs: where the context is read (a worker thread or inline),
when the question is stored, and how the answer is sent.

Reading is by owner-bound services; nothing here writes.

**The chat agent (AD-30, D4.17b).** `ChatParts` is the static half of the chat agent's wiring (the
context reader, the notes, the skills, the retrieval, the calendar adapter), built once by
`pa.app`; each transport adds its own control IDs and `blocking` function with `ChatParts.agent`
and then calls `answer_chat`. Telegram (the supervisor), the `john` session and `john ask` all
take that one path, so the same scripted turn gives the same reply, effects and provenance in all
three. The old path (`answer_question`) stays below until D4.17c removes it; it is not reached
when `AskDeps.chat` carries `ChatParts`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from pydantic_ai.models import Model

from pa.agents.ask import (
    AskOutcome,
    AskReply,
    ChatTurn,
    ProfileLine,
    Retriever,
    render_reply,
)
from pa.agents.ask_memory import AskRetrieval
from pa.agents.ask_reference import ReferenceReader
from pa.agents.ask_sources import SourceStatusReader
from pa.agents.chat import ChatAgent, ChatResult
from pa.agents.chat_context import ChatContextReader
from pa.agents.chat_tools import CalendarPort, ChatEnv
from pa.agents.role_tools import ChatBudget
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import EpisodeBudget, TrustedContext
from pa.db.store import Store
from pa.memory.conversation import ConversationLog, Exchange, Turn
from pa.memory.notes import OwnerNotes
from pa.skills.registry import SkillRegistry
from pa.web.commands import SitesService

if TYPE_CHECKING:
    from pa.ops.runtime import AskDeps

ASK_RECENT_TURNS = 3
ASK_RELATED_TURNS = 3
ASK_PROFILE_LINES = 12

# A reply is shown to the model again as "John, earlier reply (not evidence)" only when it was a
# real answer; a fixed refusal, a budget message or an acknowledgement is not worth the tokens.
_REPLAYED_OUTCOMES = frozenset({AskOutcome.ANSWERED.value, AskOutcome.ABSTAINED.value})


class Blocking(Protocol):
    """Runs a database function off the event loop (`pa.ops.runtime.BlockingRunner`), or inline."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


@dataclass(frozen=True, slots=True)
class Answered:
    """What one question produced: the reply, the text to keep and send, the sources it was
    built from (`event:`, `obligation:`, `fact:` references) and a content-free plan
    (outcome and counts)."""

    reply: AskReply
    text: str
    cited: tuple[str, ...]
    plan: dict[str, object]


def dedupe(refs: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(refs))


def reply_plan(reply: AskReply) -> dict[str, object]:
    return {
        "outcome": reply.outcome.value,
        "model_calls": reply.model_calls,
        "active_ms": reply.active_ms,
        "evidence": reply.evidence_count,
    }


def chat_turns(
    log: ConversationLog, ctx: TrustedContext, found: Sequence[Exchange]
) -> list[ChatTurn]:
    out: list[ChatTurn] = []
    for exchange in found:
        owner, reply = exchange.owner, exchange.reply
        out.append(
            ChatTurn(
                "owner",
                owner.text,
                owner.created_at,
                None if owner.event_id is None else f"event:{owner.event_id}",
            )
        )
        if (
            reply is not None
            and (reply.plan or {}).get("outcome") in _REPLAYED_OUTCOMES
            and log.live_cited(ctx, reply.cited)
        ):
            out.append(ChatTurn("assistant", reply.text, reply.created_at))
    return out


def recent_exchanges(
    deps: AskDeps, ctx: TrustedContext, session_id: str | None, before_seq: int | None
) -> tuple[Exchange, ...]:
    """The newest exchanges of the session before the question; none without a session."""
    if not session_id:
        return ()
    return deps.log.recent(ctx, session_id, ASK_RECENT_TURNS, before_seq=before_seq)


def conversation_context(
    deps: AskDeps,
    ctx: TrustedContext,
    text: str,
    *,
    session_id: str | None,
    before_seq: int | None,
) -> tuple[list[ChatTurn], list[ChatTurn], list[ProfileLine]]:
    """The recent turns of this session, the earlier turns that match the question (any session)
    and the owner's profile, as plain data. John's own earlier replies come back as turns of role
    "assistant" only while everything they were built from still exists."""
    log = deps.log
    recent = recent_exchanges(deps, ctx, session_id, before_seq)
    related = log.related(
        ctx,
        text,
        ASK_RELATED_TURNS,
        exclude=frozenset(e.owner.seq for e in recent),
        before_seq=before_seq,
    )
    profile = [
        ProfileLine(entry.text, f"event:{entry.event_id}")
        for entry in deps.profile.entries(ctx, max_lines=ASK_PROFILE_LINES)
    ]
    return chat_turns(log, ctx, recent), chat_turns(log, ctx, related), profile


async def answer_question(
    deps: AskDeps,
    ctx: TrustedContext,
    text: str,
    *,
    sent_at: datetime,
    session_id: str | None,
    before_seq: int | None,
    question_event: EventId | None,
    episode: EpisodeBudget,
    blocking: Blocking,
) -> Answered:
    """Read the context (through `blocking`, so the supervisor keeps it off the event loop) and
    ask. `question_event` is the stored question's own event, when it is stored yet: the service
    gets it as the event the retrieval must not repeat. The whole prompt is still counted by
    `AskService` before the model is called."""
    recent, related, profile = await blocking(
        lambda: conversation_context(deps, ctx, text, session_id=session_id, before_seq=before_seq)
    )
    reply = await deps.service.ask(
        ctx,
        text,
        sent_at=sent_at,
        recent_turns=recent,
        related_turns=related,
        profile_lines=profile,
        episode=episode,
        exclude_events=() if question_event is None else (question_event,),
    )
    rendered = render_reply(reply, minimal=deps.minimal_replies)
    return Answered(reply, rendered, dedupe(reply.stored_refs), reply_plan(reply))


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
