"""Free text in the John AI session: the same chat agent as Telegram, answered in the terminal.

Telegram stores a question (`OwnerChannelLoop._question`) and the supervisor's ask step answers it
(`Supervisor._chat_turn`). The session answers at once and in this process, with the same building
blocks: the conversation log, `answer_chat` (the one compose path of the chat agent), the hourly
cap, the same minimal-replies switch. Only the transport differs.

Owner identity is the local trusted transport: the `TrustedContext` of `LocalOwnerChannel`
(`TrustedChannel.CLI`, the owner from `PA_RUN_OWNER`). The message is stored on the paired
Telegram bot's control connection, because the conversation log accepts the owner's own chat
message only there (D4.11 review note D9). That keeps one memory for one owner and leaves the guard
untouched. Without a Telegram pairing there is no control connection, so there is nothing to ask
against and the session says so, as `pa run` does.

Every free-text question takes the path of Telegram: the question is stored first (so the turn has
its ID, session and event before the first tool call), `answer_chat` runs the agent, and the reply
is stored with the references it was built from. No small-talk table, no plain-action step: the
model decides, the code checks structure. A change the agent asks the owner to confirm is put to
them as a `y/N` prompt after the reply (`CliAsk.confirm_pending`).

**One process runs the model at a time.** `Supervisor.model_lock` is in-process only, so this
module takes two locks of its own. While `pa run` holds the instance lock no model is called
here: the owner is told to ask on Telegram or to stop `john run`. Two `john` sessions share an OS
file lock in the data directory, held only around the model call. With the hosted Claude model
(D11.13, `beside_run`) there is no GPU or resident model to protect, so the first lock is not
checked and a question is answered while `john run` runs; the second lock stays.

**A terminal question is never left for `pa run`.** The supervisor's ask step ignores this chat
(`CLI_CHAT_ID`), and any failure after a question was stored gives it the fixed "unreliable" reply,
so no turn stays unanswered.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from pa.agents.chat import ChatAgent, compose_text, fallback
from pa.agents.hosted_wait import FALLBACK_KEY, HostedWait
from pa.agents.role_tools import ChatBudget
from pa.channel.confirmations import CliConfirmations, ConfirmationPort, ConfirmationRequest
from pa.channel.edit_confirm import HeldEdit
from pa.channel.inbound import ASK_WINDOW
from pa.channel.result_lines import not_done
from pa.channel.transport_language import cli_language
from pa.cli.lazy_ask import MODEL_LOCK_NAME, RUNNING_LINE, SESSION_BUSY_LINE, LazyCliAsk
from pa.cli.reply import Reply, split_reply
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, EpisodeId, new_id
from pa.core.models import EpisodeBudget, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import CLI_CHAT_ID, MAX_TURN_CHARS, Turn
from pa.ops.ask_compose import answer_chat
from pa.ops.backup import instance_lock
from pa.ops.run_status import lock_is_held
from pa.ops.runtime import AskDeps
from pa.web.commands import SitesService

__all__ = ["CLI_CHAT_ID", "RUNNING_LINE", "SESSION_BUSY_LINE", "CliAsk", "LazyCliAsk"]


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
        closer: Callable[[], Awaitable[None]] | None = None,
        store: Store | None = None,
        owner_entity: EntityId | None = None,
        sites: SitesService | None = None,
        language: str | None = None,
        confirmations: ConfirmationPort | None = None,
        beside_run: bool = False,
    ) -> None:
        # `beside_run` (D11.13): answer while `john run` holds its lock. Set only for the hosted
        # model, which takes concurrent requests; the local model stays one process at a time.
        self._beside_run = beside_run
        self._deps = deps
        self._ctx = ctx
        self._clock = clock
        self._connection = control_connection
        self._db = db_path
        self._per_hour = max(1, per_hour)
        self._closer = closer
        self._runner = asyncio.Runner()  # one loop for the session: the model keeps its client
        self._chat_store = store
        self._owner_entity = owner_entity
        self._sites = sites
        self._language = language if language is not None else cli_language()
        self._confirmations = confirmations
        self._agent: ChatAgent | None = None
        # Confirmations the last reply asked for. The session puts them to the owner as a y/N
        # prompt after it has shown the reply (`confirm_pending`); the model never sees them.
        self.pending: tuple[ConfirmationRequest, ...] = ()
        # Task and note changes of a tainted turn (D4.20), asked the same way after the reply.
        self.pending_edits: tuple[HeldEdit, ...] = ()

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

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str:
        """The reply to one question: the chat agent's text and the lines code wrote under it, or
        a fixed line. In this process, under the model lock. `on_activity` is told the name and
        result category of each tool call (the session's activity lines), nothing else."""
        now = self._clock.now()
        language = self._language
        if len(text.strip()) > MAX_TURN_CHARS:
            return fallback("too_long", language)
        if not self._beside_run and lock_is_held(self._db):
            return RUNNING_LINE  # `pa run` owns the local model; it is not run beside it
        if not self._admit(now):
            return fallback("rate", language)
        try:
            with instance_lock(model_lock_base(self._db)):
                return self._chat_locked(text, now, on_activity)
        except PaError as exc:
            if "instance lock" in str(exc):
                return SESSION_BUSY_LINE
            raise

    def confirm_pending(self) -> list[str]:
        """Put the confirmations the last reply asked for to the owner, one at a time, and return
        the code-written line of each (`Added: ...`, `Not done: declined`, or `Not done: needs
        confirmation` plus the `john` command when nobody can answer). The session calls this
        after it has printed the reply, so the owner reads what is asked before the prompt. Each
        request is put once: `pending` is cleared first."""
        requests, self.pending = self.pending, ()
        edits, self.pending_edits = self.pending_edits, ()
        port = self._confirmations
        lines: list[str] = [] if port is None else [port.present(req).line for req in requests]
        if isinstance(port, CliConfirmations):
            lines.extend(port.present_edit(edit).line for edit in edits)
        else:
            # The reply already said a tap is needed. With no terminal prompt to ask on, each held
            # change ends with the typed `Not done` line, as on Telegram without a book (D4.20).
            missing = not_done(ErrorCategory.SOURCE_UNAVAILABLE.value, self._language)
            lines.extend(missing for _ in edits)
        return lines

    # --- the chat agent ---------------------------------------------------------------------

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

    def _chat_locked(
        self,
        text: str,
        now: datetime,
        on_activity: Callable[[str, str | None], None] | None = None,
    ) -> str:
        deps = self._deps
        self.pending = ()
        self.pending_edits = ()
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
                    on_activity=on_activity,
                )
            )
        except BaseException as exc:
            if isinstance(exc, HostedWait):
                # The hosted model is not taking calls: the sentence of the reason, not a failure.
                key = FALLBACK_KEY[exc.reason]
                self._settle_chat(turn, key)
                return fallback(key, self._language)
            self._settle_chat(turn)
            if isinstance(exc, Exception) and not isinstance(exc, PaError):
                return fallback("unreliable", self._language)
            raise
        # What the tools already did is the record. If the reply cannot be stored, the owner
        # still gets the result lines (and the code, if one was made), never a bare failure.
        shown = result.text + (f"\n\n{result.private_text}" if result.private_text else "")
        effects = tuple(result.state.effects) if result.state is not None else ()
        model, records = split_reply(result.text, effects)
        reply = Reply(shown, model=model, records=records, private=result.private_text or "")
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
            self.pending_edits = result.edits
            lines = "\n".join(result.state.effects) if result.state is not None else ""
            return compose_text(
                fallback("unreliable", self._language), [lines] if lines else [], ""
            )
        if stored is None:
            return fallback("unreliable", self._language)
        if not live:
            return fallback("empty", self._language)
        self.pending = result.confirmations
        self.pending_edits = result.edits
        return reply

    def _admit(self, now: datetime) -> bool:
        """The hourly cap on accepted questions, counted in the conversation log: the questions
        asked in Telegram count here too. (The Telegram loop keeps its own window in memory.)"""
        asked = self._deps.log.owner_questions_since(self._ctx, now - ASK_WINDOW)
        return asked < self._per_hour

    def _settle_chat(self, turn: Turn, key: str = "unreliable") -> None:
        """A turn stored without a reply gets a fixed one ("unreliable", or the sentence of a
        hosted wait). Never raises."""
        with contextlib.suppress(Exception):  # the original failure is the one to report
            self._deps.log.record_reply(
                self._ctx,
                turn,
                fallback(key, self._language),
                plan={"outcome": "unreliable" if key == "unreliable" else "model_unavailable"},
            )
