"""Plain-language actions, one function for every channel that has one (D4.12, D11.2).

"Remind me to call the dentist Friday at 10", "accept that task", "move my 3pm to 4pm" are read by
the intent role and run by `NlActions`. Telegram's ask step and the John AI CLI both call this
function, so a request does the same thing wherever it is typed. It lives here, outside the
supervisor, so neither caller mirrors the other.

The classifier sees the one message, nothing else; code resolves the targets and the times. A
message without an action word is never classified. A question, or no usable classification,
returns None and the caller goes on to answer it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic_ai.models import Model

from pa.agents.intent import IntentLabel, classify_intent, needs_intent
from pa.channel.chat_tools import ChatTools
from pa.channel.nl_actions import NlActions
from pa.core.clock import Clock
from pa.core.models import EpisodeBudget, TrustedContext
from pa.memory.conversation import Exchange, Turn

__all__ = ["PlainOutcome", "plain_action"]

_TOOL_LABELS = frozenset({IntentLabel.TOOL_REQUEST, IntentLabel.CALENDAR_CHANGE})


class Blocking(Protocol):
    """Runs a database function off the event loop (`pa.ops.runtime.BlockingRunner`)."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


@dataclass(frozen=True, slots=True)
class PlainOutcome:
    """What an action did, as text. `log_text` is what the conversation keeps (an approval
    request carries a one-use nonce, which it must not); `send_text` is what the owner sees."""

    log_text: str
    send_text: str
    cited: tuple[str, ...]
    plan: dict[str, object]
    # The notice template of `send_text` when it is an approval request (see `NlReply`).
    template: str | None = None


async def plain_action(
    model: Model,
    clock: Clock,
    actions: NlActions,
    ctx: TrustedContext,
    turn: Turn,
    episode: EpisodeBudget,
    *,
    blocking: Blocking,
    recent: Callable[[], Sequence[Exchange]],
    chat: ChatTools | None = None,
) -> tuple[PlainOutcome | None, EpisodeBudget]:
    """Do what the owner's own message asked, or say what is missing. `blocking` runs a database
    function off the event loop; `recent` reads the turns before `turn`.

    With `chat` (D4.15), the owner's active chat skills are offered to the one classification call,
    which may pick one (`tool_request`) and which sends a calendar move down the same path; the
    skill's tool then fills its slots in a second call and code runs it. A task command (remind,
    accept, dismiss, done, pause, resume, correct) stays one call, as before. Without `chat`
    nothing changes."""
    cues = frozenset() if chat is None else await blocking(lambda: chat.active_cues(ctx))
    if not needs_intent(turn.text, cues):
        return None, episode
    offer = None if chat is None else await blocking(lambda: chat.offer(ctx, turn))
    tools = None if offer is None else offer.catalog
    result = await classify_intent(model, clock, turn.text, episode=episode, tools=tools)
    episode = result.episode or episode
    plan: dict[str, object] = {"model_calls": episode.calls_used}
    if result.intent is None:
        if result.clarify is None:
            return None, episode
        reply = actions.clarify(result.clarify, turn.text)
    elif result.intent.label is IntentLabel.QUESTION:
        return None, episode
    elif chat is not None and result.intent.label in _TOOL_LABELS:
        intent = result.intent
        skill = (
            intent.skill
            if intent.label is IntentLabel.TOOL_REQUEST
            else chat.skill_for_label(intent.label, offer)
        )
        if skill is None or offer is None:
            reply = chat.off_reply(turn)
        else:
            reply, episode = await chat.run(
                model, ctx, turn, skill, offer, episode, blocking=blocking, recent=recent
            )
            plan["model_calls"] = episode.calls_used
            plan["skill"] = skill
    else:
        intent = result.intent
        earlier = await blocking(recent)
        reply = await blocking(lambda: actions.execute(ctx, turn, intent, earlier))
    plan["outcome"] = reply.outcome
    return (
        PlainOutcome(reply.log_text or reply.text, reply.text, reply.cited, plan, reply.template),
        episode,
    )
