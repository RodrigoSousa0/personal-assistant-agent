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

**The chat agent (AD-30, D4.17b).** When the wiring carries the chat agent (`AskDeps.chat_agent`)
every free-text question takes the one path of Telegram: the question is stored first (so the turn
has its ID, session and event before the first tool call), `answer_chat` runs the agent, and the
reply is stored with the references it was built from. No small-talk table, no hourly-cap bypass,
no plain-action step: the model decides, the code checks structure. The old steps below remain
for a wiring without the agent until D4.17c removes them.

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
import ctypes
import locale
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pa.agents.ask import (
    OwnerFact,
    extract_owner_facts,
    owner_statements,
)
from pa.agents.ask_text import (
    MAX_QUESTION_CHARS,
    approval_hint,
    detect_language,
    fixed,
    looks_like_question,
    small_talk,
)
from pa.agents.chat import ChatAgent, compose_text, fallback
from pa.agents.chat_state import ConfirmationRequest
from pa.agents.role_tools import ChatBudget
from pa.channel.chat_tools import ChatTools
from pa.channel.inbound import ASK_WINDOW
from pa.channel.nl_actions import NlActions
from pa.channel.plain_action import plain_action
from pa.cli.lazy_ask import MODEL_LOCK_NAME, RUNNING_LINE, SESSION_BUSY_LINE, LazyCliAsk
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, EpisodeId, new_id
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import CLI_CHAT_ID, MAX_TURN_CHARS, Exchange, Turn
from pa.ops.ask_compose import ASK_RECENT_TURNS, answer_chat, answer_question
from pa.ops.backup import instance_lock
from pa.ops.run_status import lock_is_held
from pa.ops.runtime import AskDeps
from pa.web.commands import SitesService

__all__ = ["CLI_CHAT_ID", "RUNNING_LINE", "SESSION_BUSY_LINE", "CliAsk", "LazyCliAsk"]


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


def os_language() -> str | None:
    """The terminal's language for the fixed texts code writes itself (AD-30 11.7): the first two
    letters of the locale, or None (English). Reading the OS locale is the CLI's equivalent of
    Telegram's `language_code`; the owner's words are never inspected."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name, "")
        if len(value) >= 2 and value[:2].isalpha() and value[:2].islower():
            return value[:2]
    if sys.platform == "win32":
        # `windll` exists on Windows only, hence the getattr.
        kernel = getattr(getattr(ctypes, "windll", None), "kernel32", None)
        if kernel is not None:
            buffer = ctypes.create_unicode_buffer(85)
            if kernel.GetUserDefaultLocaleName(buffer, 85):
                value = buffer.value
                return value[:2].lower() if value[:2].isalpha() else None
    found = locale.getlocale()[0]
    return found[:2].lower() if found and found[:2].isalpha() else None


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
        chat: ChatTools | None = None,
        closer: Callable[[], Awaitable[None]] | None = None,
        store: Store | None = None,
        owner_entity: EntityId | None = None,
        sites: SitesService | None = None,
        language: str | None = None,
    ) -> None:
        self._deps = deps
        self._ctx = ctx
        self._clock = clock
        self._connection = control_connection
        self._db = db_path
        self._per_hour = max(1, per_hour)
        self._actions = actions
        self._chat = chat
        self._closer = closer
        self._runner = asyncio.Runner()  # one loop for the session: the model keeps its client
        self._chat_store = store
        self._owner_entity = owner_entity
        self._sites = sites
        self._language = language if language is not None else os_language()
        self._agent: ChatAgent | None = None
        # Confirmations the last reply asked for. The session shows them as a y/N prompt (D4.17a);
        # the model never sees them.
        self.pending: tuple[ConfirmationRequest, ...] = ()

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
        if self._deps.chat_agent is not None:
            return self._answer_chat(text, now)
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

    # --- the chat agent ---------------------------------------------------------------------

    def _answer_chat(self, text: str, now: datetime) -> str:
        """One free-text turn through the chat agent, in this process, under the model lock."""
        language = self._language
        if len(text.strip()) > MAX_TURN_CHARS:
            return fallback("too_long", language)
        if lock_is_held(self._db):
            return RUNNING_LINE  # `pa run` owns the model; it is not run beside it
        if not self._admit(now):
            return fallback("rate", language)
        try:
            with instance_lock(model_lock_base(self._db)):
                return self._chat_locked(text, now)
        except PaError as exc:
            if "instance lock" in str(exc):
                return SESSION_BUSY_LINE
            raise

    def _chat_agent(self) -> ChatAgent:
        parts = self._deps.chat_agent
        if parts is None or self._chat_store is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the chat agent is not wired")
        if self._agent is None:
            self._agent = parts.agent(
                self._deps.model,
                self._clock,
                self._chat_store,
                owner_id=self._ctx.owner_id,
                control_connection_id=self._connection,
                control_chat_id=CLI_CHAT_ID,
                owner_entity=self._owner_entity or EntityId("no_owner_entity_yet"),
                blocking=_inline,
                sites=self._sites,
            )
        return self._agent

    def _chat_locked(self, text: str, now: datetime) -> str:
        deps = self._deps
        self.pending = ()
        turn = deps.log.record_owner_message(
            self._ctx,
            connection_id=self._connection,
            chat_id=CLI_CHAT_ID,
            provider_message_id=f"cli_{uuid.uuid4().hex}",
            text=text,
            sent_at=now,
        )
        budget = ChatBudget(EpisodeBudget(episode_id=EpisodeId(new_id("episode"))))
        try:
            result = self._runner.run(
                answer_chat(
                    self._chat_agent(),
                    self._ctx,
                    turn,
                    budget=budget,
                    language=self._language,
                    minimal=False,  # the terminal shows the reply; minimal is for Telegram
                )
            )
        except BaseException as exc:
            self._settle_chat(turn)
            if isinstance(exc, Exception) and not isinstance(exc, PaError):
                return fallback("unreliable", self._language)
            raise
        # What the tools already did is the record. If the reply cannot be stored, the owner
        # still gets the result lines (and the code, if one was made), never a bare failure.
        shown = result.text + (f"\n\n{result.private_text}" if result.private_text else "")
        try:
            stored = deps.log.record_reply(
                self._ctx, turn, result.text, cited=result.cited, plan=result.plan
            )
            live = stored is not None and deps.log.live_cited(self._ctx, result.cited)
            if stored is not None and not live:
                # A source the reply rests on was erased while the model worked: nothing is shown.
                deps.log.erase_reply(self._ctx, turn)
        except Exception:  # a store fault after the effects: show what was done
            self.pending = result.confirmations
            lines = "\n".join(result.state.effects) if result.state is not None else ""
            return compose_text(
                fallback("unreliable", self._language), [lines] if lines else [], ""
            )
        if stored is None:
            return fallback("unreliable", self._language)
        if not live:
            return fallback("empty", self._language)
        self.pending = result.confirmations
        return shown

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

    def _settle_chat(self, turn: Turn) -> None:
        """A turn stored without a reply gets the fixed "unreliable" one. Never raises."""
        with contextlib.suppress(Exception):  # the original failure is the one to report
            self._deps.log.record_reply(
                self._ctx,
                turn,
                fallback("unreliable", self._language),
                plan={"outcome": "unreliable"},
            )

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
                chat=self._chat,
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
        answered = await answer_question(
            self._deps,
            self._ctx,
            text,
            sent_at=now,
            session_id=session,
            before_seq=None,
            question_event=stored[0].event_id if stored else None,
            episode=episode,
            blocking=_inline,
        )
        composed = _Composed(answered.text, answered.text, answered.cited, answered.plan)
        if stored:  # the facts path stored the question; it only needs its reply
            self._reply_to(stored[0], composed.text, composed.cited, composed.plan)
            kept = self._live(composed, stored[0], answered.reply.language)
            stored.clear()
            return kept
        return self._store(message_id, text, now, composed, answered.reply.language)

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
