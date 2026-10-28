"""Free text in the John AI session: the same ask path as Telegram, answered in the terminal.

Telegram stores a question (`OwnerChannelLoop._question`) and the supervisor's ask step answers it
(`Supervisor._compose`). The session answers at once and in this process, with the same building
blocks: the quick fixed replies, the hourly cap, owner-fact extraction, the conversation context
(`ASK_*` sizes), `AskService` and `render_reply`, the same minimal-replies switch, and the same
conversation log (`record_owner_message` / `record_reply`). Only the transport differs.

Owner identity is the local trusted transport: the `TrustedContext` of `LocalOwnerChannel`
(`TrustedChannel.CLI`, the owner from `PA_RUN_OWNER`). The message is stored on the paired
Telegram bot's control connection, because `OwnerProfile` accepts the owner's own chat message
only there (D4.11 review note D9). That keeps one memory for one owner and leaves the guard
untouched: the event still needs the reserved chat provider prefix that only `ConversationLog`
writes, an owner turn, and that connection. Without a Telegram pairing there is no control
connection, so there is nothing to ask against and the session says so, as `pa run` does.

Order differs on purpose in one place. The supervisor stores the question first, then answers it.
Here the answer is composed first and the question and its reply are stored together, so a running
`pa run` (whose ask step also looks for unanswered questions) never finds this question
unanswered and never sends its answer to the Telegram chat.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from pa.agents.ask import (
    OwnerFact,
    ProfileLine,
    extract_owner_facts,
    owner_statements,
    render_reply,
)
from pa.agents.ask_text import (
    MAX_QUESTION_CHARS,
    action_hint,
    detect_language,
    fixed,
    looks_like_question,
    small_talk,
)
from pa.channel.inbound import ASK_WINDOW, HELP_TEXT
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EpisodeId, new_id
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import PaError
from pa.memory.conversation import Turn
from pa.ops.runtime import (
    ASK_PROFILE_LINES,
    ASK_RECENT_TURNS,
    ASK_RELATED_TURNS,
    AskDeps,
    _chat_turns,
    _dedupe,
    _plan,
)

__all__ = ["CLI_CHAT_ID", "CliAsk", "LazyCliAsk"]

CLI_CHAT_ID = "john-cli"  # the resource of the owner's terminal messages; not a Telegram chat


class CliAsk:
    """Answer the owner's free text. One instance per session; `close` ends its event loop."""

    def __init__(
        self,
        deps: AskDeps,
        ctx: TrustedContext,
        clock: Clock,
        control_connection: ConnectionId,
        *,
        per_hour: int,
        closer: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._deps = deps
        self._ctx = ctx
        self._clock = clock
        self._connection = control_connection
        self._per_hour = max(1, per_hour)
        self._asked: deque[datetime] = deque()
        self._closer = closer
        self._runner = asyncio.Runner()  # one loop for the session: the model keeps its client

    def close(self) -> None:
        try:
            closer = self._closer
            if closer is not None:

                async def finish() -> None:
                    await closer()

                self._runner.run(finish())
        finally:
            self._runner.close()

    # --- the question -----------------------------------------------------------------------

    def answer(self, text: str) -> str:
        """The reply to one question: a fixed text, or the answer rendered like Telegram's."""
        now = self._clock.now()
        language = detect_language(text)
        if len(text.strip()) > MAX_QUESTION_CHARS:
            return fixed("too_long", language)
        quick = small_talk(text) or action_hint(text)
        if quick is not None:
            return quick  # thanks, goodbye, "remind me to ...": no model, nothing stored
        if not self._admit(now):
            return fixed("rate", language)
        try:
            return self._runner.run(self._compose(text, now, language))
        except PaError:
            raise
        except Exception:
            # A bug or a store fault ends as the fixed reply the supervisor gives after its
            # retries; the details are not shown.
            return fixed("unreliable", language)

    def _admit(self, now: datetime) -> bool:
        """The hourly cap on accepted questions (in memory, like the loop's)."""
        while self._asked and now - self._asked[0] >= ASK_WINDOW:
            self._asked.popleft()
        if len(self._asked) >= self._per_hour:
            return False
        self._asked.append(now)
        return True

    async def _compose(self, text: str, now: datetime, language: str) -> str:
        deps = self._deps
        episode = EpisodeBudget(episode_id=EpisodeId(new_id("episode")))
        # What the owner says about themself is kept first, so the answer to a mixed message
        # already knows it. A question is not a statement: no extraction call for it.
        if owner_statements(text) and not looks_like_question(text):
            extracted = await extract_owner_facts(deps.model, self._clock, text, episode=episode)
            episode = extracted.episode or episode
            if extracted.facts:
                turn = self._store_question(text, now)
                noted = self._record_facts(turn, extracted.facts)
                if noted:
                    reply = fixed("noted", language)
                    self._store_reply(turn, reply, (), {"outcome": "noted"})
                    return reply
                # Nothing recorded: the question is stored below with its answer as usual.
                return await self._answer(text, now, episode, turn)
        return await self._answer(text, now, episode, None)

    async def _answer(
        self, text: str, now: datetime, episode: EpisodeBudget, stored: Turn | None
    ) -> str:
        deps, ctx = self._deps, self._ctx
        session = deps.log.current_session(ctx)
        recent = () if session is None else deps.log.recent(ctx, session, ASK_RECENT_TURNS)
        related = deps.log.related(
            ctx,
            text,
            ASK_RELATED_TURNS,
            exclude=frozenset(e.owner.seq for e in recent),
        )
        profile = [
            ProfileLine(entry.text, f"event:{entry.event_id}")
            for entry in deps.profile.entries(ctx, max_lines=ASK_PROFILE_LINES)
        ]
        reply = await deps.service.ask(
            ctx,
            text,
            sent_at=now,
            recent_turns=_chat_turns(deps.log, ctx, recent),
            related_turns=_chat_turns(deps.log, ctx, related),
            profile_lines=profile,
            episode=episode,
        )
        rendered = render_reply(reply, minimal=deps.minimal_replies)
        cited = _dedupe(reply.cited_refs)
        turn = stored or self._store_question(text, now)
        self._store_reply(turn, rendered, cited, _plan(reply))
        if not deps.log.live_cited(ctx, cited):
            # A source the answer rests on was erased while the model worked: the text goes.
            deps.log.erase_reply(ctx, turn)
            return fixed("abstain", reply.language)
        return rendered

    # --- storing ----------------------------------------------------------------------------

    def _store_question(self, text: str, now: datetime) -> Turn:
        return self._deps.log.record_owner_message(
            self._ctx,
            connection_id=self._connection,
            chat_id=CLI_CHAT_ID,
            provider_message_id=f"cli_{uuid.uuid4().hex}",
            text=text,
            sent_at=now,
        )

    def _store_reply(
        self, turn: Turn, text: str, cited: tuple[str, ...], plan: dict[str, object]
    ) -> None:
        self._deps.log.record_reply(self._ctx, turn, text, cited=cited, plan=plan)

    def _record_facts(self, turn: Turn, facts: Sequence[OwnerFact]) -> bool:
        if turn.event_id is None:
            return False
        try:
            update = self._deps.profile.record(
                self._ctx,
                turn.event_id,
                [(f.section, f.label, f.value) for f in facts],
            )
        except PaError:
            return False
        return bool(update.facts)


class LazyCliAsk:
    """The ask path built on the first question, so a session that never asks never builds a model
    client. `available` says whether there is anything to ask against (a paired control
    connection); without it a question gets the help text, as in the Telegram loop without a
    conversation."""

    def __init__(self, build: Callable[[], CliAsk | None], *, available: bool) -> None:
        self._build = build
        self._available = available
        self._real: CliAsk | None = None

    @property
    def available(self) -> bool:
        return self._available

    def answer(self, text: str) -> str:
        if self._real is None:
            self._real = self._build()
        if self._real is None:
            return HELP_TEXT
        return self._real.answer(text)

    def close(self) -> None:
        if self._real is not None:
            self._real.close()
