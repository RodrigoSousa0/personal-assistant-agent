"""The one place a stored question becomes an `AskService` call (D4.14c).

`pa run` (the supervisor's ask step) and the `john` session (`pa.cli.ask.CliAsk`) answer the same
way: the conversation context (recent turns, earlier turns that match, the owner's profile) is read
as plain data, `AskService.ask` gets it with the question, its time and the question's own event
(which the retrieval must not repeat), and the reply is rendered, cited and summarised the same
way. Before this module each had its own copy, so a change to the memory retrieval reached only
one of them. Only the transport differs: where the context is read (a worker thread or inline),
when the question is stored, and how the answer is sent.

Reading is by owner-bound services; nothing here writes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from pa.agents.ask import AskOutcome, AskReply, ChatTurn, ProfileLine, render_reply
from pa.core.ids import EventId
from pa.core.models import EpisodeBudget, TrustedContext
from pa.memory.conversation import ConversationLog, Exchange

if TYPE_CHECKING:
    from pa.ops.runtime import AskDeps

ASK_RECENT_TURNS = 3
ASK_RELATED_TURNS = 3
ASK_PROFILE_LINES = 12

# A reply is shown to the model again as "John, earlier reply (not evidence)" only when it was a
# real answer (grounded or a chat answer, which "and times 3?" follows); a fixed refusal, a budget
# message, a notice about a missing source or an acknowledgement is not worth the tokens.
_REPLAYED_OUTCOMES = frozenset(
    {AskOutcome.ANSWERED.value, AskOutcome.GENERAL.value, AskOutcome.ABSTAINED.value}
)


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
