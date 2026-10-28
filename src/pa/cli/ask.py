"""Free text in the John AI session: the same ask path as Telegram, answered in the terminal.

Telegram stores a question (`OwnerChannelLoop._question`) and the supervisor's ask step answers it
(`Supervisor._compose`). The session answers at once and in this process, with the same building
blocks: the quick fixed replies, the hourly cap, the plain-language actions (`plain_action`, the
one function the supervisor calls too), owner-fact extraction, the conversation context (`ASK_*`
sizes), `AskService` and `render_reply`, the same minimal-replies switch, and the same
conversation log. Only the transport differs.

Owner identity is the local trusted transport: the `TrustedContext` of `LocalOwnerChannel`
(`TrustedChannel.CLI`, the owner from `PA_RUN_OWNER`). The message is stored on the paired
Telegram bot's control connection, because `OwnerProfile` accepts the owner's own chat message
only there (D4.11 review note D9). That keeps one memory for one owner and leaves the guard
untouched: the event still needs the reserved chat provider prefix that only `ConversationLog`
writes, an owner turn, and that connection. Without a Telegram pairing there is no control
connection, so there is nothing to ask against and the session says so, as `pa run` does.

**One process runs the model at a time.** `Supervisor.model_lock` is in-process only, so this
module takes two locks of its own. While `pa run` holds the instance lock no model is called
here: the owner is told to ask on Telegram or to stop `john run`. Two `john` sessions share an OS
file lock in the data directory, held only around the model call.

**A terminal question is never left for `pa run`.** The answer is composed first and the question
and its reply are stored together in ONE transaction (`ConversationLog.record_exchange`), and the
supervisor's ask step ignores this chat anyway (`CLI_CHAT_ID`). The one path that must store the
question first is owner facts (the fact cites the stored message); any failure after a question
was stored gives it the fixed "unreliable" reply, so no turn stays unanswered.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pa.agents.ask import (
    OwnerFact,
    ProfileLine,
    extract_owner_facts,
    owner_statements,
    render_reply,
)
from pa.agents.ask_text import (
    MAX_QUESTION_CHARS,
    approval_hint,
    detect_language,
    fixed,
    looks_like_question,
    small_talk,
)
from pa.channel.inbound import ASK_WINDOW, HELP_TEXT
from pa.channel.nl_actions import NlActions
from pa.channel.plain_action import plain_action
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EpisodeId, new_id
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import PaError
from pa.memory.conversation import CLI_CHAT_ID, Exchange, Turn
from pa.ops.backup import instance_lock
from pa.ops.run_status import lock_is_held
from pa.ops.runtime import (
    ASK_PROFILE_LINES,
    ASK_RECENT_TURNS,
    ASK_RELATED_TURNS,
    AskDeps,
    _chat_turns,
    _dedupe,
    _plan,
)

__all__ = ["CLI_CHAT_ID", "RUNNING_LINE", "SESSION_BUSY_LINE", "CliAsk", "LazyCliAsk"]

# Shown instead of an answer while `pa run` is up: the model is that process's.
RUNNING_LINE = "John AI is running, so ask on Telegram, or stop `john run` to ask here."
SESSION_BUSY_LINE = "Another John AI session is thinking right now. Ask again in a moment."
MODEL_LOCK_NAME = "john-model"  # `<data dir>/john-model.instance.lock`


@dataclass(frozen=True, slots=True)
class _Composed:
    text: str  # what the conversation keeps
    shown: str  # what the owner sees (an approval request carries the exact line)
    cited: tuple[str, ...]
    plan: dict[str, object]


async def _inline[T](fn: Callable[[], T]) -> T:
    return fn()


def model_lock_base(db_path: Path) -> Path:
    return db_path.with_name(MODEL_LOCK_NAME)


class CliAsk:
    """Answer the owner's free text. One instance per session; `close` ends its event loop."""

    def __init__(
        self,
        deps: AskDeps,
        ctx: TrustedContext,
        clock: Clock,
        control_connection: ConnectionId,
        *,
        db_path: Path,
        per_hour: int,
        actions: NlActions | None = None,
        closer: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._deps = deps
        self._ctx = ctx
        self._clock = clock
        self._connection = control_connection
        self._db = db_path
        self._per_hour = max(1, per_hour)
        self._actions = actions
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
        quick = small_talk(text) or approval_hint(text)
        if quick is not None:
            return quick  # thanks, goodbye, "approve that": no model, nothing stored
        if lock_is_held(self._db):
            return RUNNING_LINE  # `pa run` owns the model; it is not run beside it
        if not self._admit(now):
            return fixed("rate", language)
        try:
            with instance_lock(model_lock_base(self._db)):
                return self._answer_locked(text, now, language)
        except PaError as exc:
            if "instance lock" in str(exc):
                return SESSION_BUSY_LINE
            raise

    def _admit(self, now: datetime) -> bool:
        """The hourly cap on accepted questions, counted in the conversation log: the questions
        asked in Telegram count here too. (The Telegram loop keeps its own window in memory.)"""
        asked = self._deps.log.owner_questions_since(self._ctx, now - ASK_WINDOW)
        return asked < self._per_hour

    def _answer_locked(self, text: str, now: datetime, language: str) -> str:
        stored: list[Turn] = []  # the turn the facts path had to store before its reply
        try:
            composed = self._runner.run(self._compose(text, now, language, stored))
            return composed.shown
        except BaseException as exc:
            self._settle(stored, language)
            if isinstance(exc, Exception) and not isinstance(exc, PaError):
                # A bug or a store fault ends as the fixed reply the supervisor gives after its
                # retries; the details are not shown.
                return fixed("unreliable", language)
            raise

    def _settle(self, stored: list[Turn], language: str) -> None:
        """Give a question that was stored without a reply the fixed "unreliable" one, so no turn
        is left for anyone to answer later. Never raises."""
        for turn in stored:
            with contextlib.suppress(Exception):  # the original failure is the one to report
                self._deps.log.record_reply(
                    self._ctx, turn, fixed("unreliable", language), plan={"outcome": "unreliable"}
                )

    async def _compose(
        self, text: str, now: datetime, language: str, stored: list[Turn]
    ) -> _Composed:
        deps = self._deps
        message_id = f"cli_{uuid.uuid4().hex}"
        session = deps.log.current_session(self._ctx)
        # Not stored yet: the plain-language actions only need the message's own identity.
        turn = Turn(
            seq=0,
            session_id=session or "",
            role="owner",
            text=text,
            created_at=now,
            provider_message_id=message_id,
        )
        episode = EpisodeBudget(episode_id=EpisodeId(new_id("episode")))
        if self._actions is not None:
            outcome, episode = await plain_action(
                deps.model,
                self._clock,
                self._actions,
                self._ctx,
                turn,
                episode,
                blocking=_inline,
                recent=lambda: self._recent(session),
            )
            if outcome is not None:
                composed = _Composed(
                    outcome.log_text, outcome.send_text, outcome.cited, outcome.plan
                )
                return self._store(message_id, text, now, composed, language)
        # What the owner says about themself is kept first, so the answer to a mixed message
        # already knows it. A question is not a statement: no extraction call for it.
        if owner_statements(text) and not looks_like_question(text):
            extracted = await extract_owner_facts(deps.model, self._clock, text, episode=episode)
            episode = extracted.episode or episode
            if extracted.facts:
                # The fact cites the stored message, so this is the one path that stores first.
                first = deps.log.record_owner_message(
                    self._ctx,
                    connection_id=self._connection,
                    chat_id=CLI_CHAT_ID,
                    provider_message_id=message_id,
                    text=text,
                    sent_at=now,
                )
                stored.append(first)
                if self._record_facts(first, extracted.facts):
                    reply = fixed("noted", language)
                    self._reply_to(first, reply, (), {"outcome": "noted"})
                    stored.clear()
                    return _Composed(reply, reply, (), {"outcome": "noted"})
        return await self._answer(text, now, language, message_id, session, episode, stored)

    async def _answer(
        self,
        text: str,
        now: datetime,
        language: str,
        message_id: str,
        session: str | None,
        episode: EpisodeBudget,
        stored: list[Turn],
    ) -> _Composed:
        deps, ctx = self._deps, self._ctx
        recent = () if session is None else deps.log.recent(ctx, session, ASK_RECENT_TURNS)
        related = deps.log.related(
            ctx, text, ASK_RELATED_TURNS, exclude=frozenset(e.owner.seq for e in recent)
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
        composed = _Composed(rendered, rendered, _dedupe(reply.cited_refs), _plan(reply))
        if stored:  # the facts path stored the question; it only needs its reply
            self._reply_to(stored[0], composed.text, composed.cited, composed.plan)
            kept = self._live(composed, stored[0], reply.language)
            stored.clear()
            return kept
        return self._store(message_id, text, now, composed, reply.language)

    # --- storing ----------------------------------------------------------------------------

    def _store(
        self, message_id: str, text: str, now: datetime, composed: _Composed, language: str
    ) -> _Composed:
        """The question and its reply in one transaction. A source the answer rests on that was
        erased while the model worked is dropped first: the fixed line is stored instead."""
        deps = self._deps
        if not deps.log.live_cited(self._ctx, composed.cited):
            composed = _Composed(
                fixed("abstain", language), fixed("abstain", language), (), {"outcome": "erased"}
            )
        deps.log.record_exchange(
            self._ctx,
            connection_id=self._connection,
            chat_id=CLI_CHAT_ID,
            provider_message_id=message_id,
            text=text,
            reply=composed.text,
            sent_at=now,
            cited=composed.cited,
            plan=composed.plan,
        )
        return composed

    def _reply_to(
        self, turn: Turn, text: str, cited: tuple[str, ...], plan: dict[str, object]
    ) -> None:
        if self._deps.log.record_reply(self._ctx, turn, text, cited=cited, plan=plan) is None:
            # The turn already has a reply or was erased meanwhile: nothing was stored. A plain
            # error, so the caller gives the question the fixed "unreliable" reply.
            raise RuntimeError("the reply was not stored")

    def _live(self, composed: _Composed, turn: Turn, language: str) -> _Composed:
        if self._deps.log.live_cited(self._ctx, composed.cited):
            return composed
        self._deps.log.erase_reply(self._ctx, turn)
        line = fixed("abstain", language)
        return _Composed(line, line, (), {"outcome": "erased"})

    def _recent(self, session: str | None) -> Sequence[Exchange]:
        return (
            () if session is None else self._deps.log.recent(self._ctx, session, ASK_RECENT_TURNS)
        )

    def _record_facts(self, turn: Turn, facts: Sequence[OwnerFact]) -> bool:
        if turn.event_id is None:
            return False
        try:
            update = self._deps.profile.record(
                self._ctx, turn.event_id, [(f.section, f.label, f.value) for f in facts]
            )
        except PaError:
            return False
        return bool(update.facts)


class LazyCliAsk:
    """The ask path built on the first question, so a session that never asks never builds a model
    client. `available` says whether there is anything to ask against (a paired control
    connection); without it a question gets the help text, as in the Telegram loop without a
    conversation. While `pa run` is up it answers with `RUNNING_LINE` without building anything."""

    def __init__(
        self,
        build: Callable[[], CliAsk | None],
        *,
        available: bool,
        db_path: Path | None = None,
    ) -> None:
        self._build = build
        self._available = available
        self._db = db_path
        self._real: CliAsk | None = None

    @property
    def available(self) -> bool:
        return self._available

    def answer(self, text: str) -> str:
        if self._db is not None and lock_is_held(self._db):
            quick = small_talk(text) or approval_hint(text)
            return quick if quick is not None else RUNNING_LINE
        if self._real is None:
            self._real = self._build()
        if self._real is None:
            return HELP_TEXT
        return self._real.answer(text)

    def close(self) -> None:
        if self._real is not None:
            self._real.close()
