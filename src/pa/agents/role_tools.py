"""Durable per-request charging for nested roles; a failed call remains spent."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from anyio import fail_after
from pydantic_ai import ModelSettings
from pydantic_ai.messages import ModelMessage, ModelResponse, RetryPromptPart, ToolCallPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel

from pa.agents.context_budget import CHAT_BUDGET
from pa.agents.request_guard import observe_requests
from pa.agents.tokens import estimate_request
from pa.core.clock import Clock
from pa.core.models import EpisodeBudget, RequestAccounting, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.runs import EpisodeRepository
from pa.db.store import Store


class ActiveBudget:
    """One monotonic cursor charges nested execution once, including MCP and context I/O."""

    def __init__(
        self, store: Store, clock: Clock, ctx: TrustedContext, episode: EpisodeBudget
    ) -> None:
        self.store, self.clock, self.ctx, self.episode = store, clock, ctx, episode
        self.cursor = time.monotonic()

    def checkpoint(self) -> None:
        with self.store.writer.transaction() as conn:
            now = time.monotonic()
            elapsed = max(0, math.ceil((now - self.cursor) * 1000))
            self.cursor = now
            conn.execute(
                "UPDATE episodes SET active_ms_used=active_ms_used+?,updated_at=?"
                " WHERE owner_id=? AND episode_id=?",
                (elapsed, to_text(self.clock.now()), self.ctx.owner_id, self.episode.episode_id),
            )

    def unsettled_ms(self) -> int:
        return max(0, math.ceil((time.monotonic() - self.cursor) * 1000))


class ChargedRoleModel(WrapperModel):
    def __init__(
        self,
        model: Model,
        store: Store,
        clock: Clock,
        ctx: TrustedContext,
        episode: EpisodeBudget,
        request_key: str,
        epoch: int,
        active: ActiveBudget,
        required_tools: Callable[[], tuple[str, ...]] = lambda: (),
        fence: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(model)
        self.store, self.clock, self.ctx = store, clock, ctx
        self.episode_id, self.request_key, self.epoch = episode.episode_id, request_key, epoch
        self.calls = 0
        self.accounting: list[RequestAccounting] = []
        self.active = active
        self.required_tools = required_tools
        # A caller that is not a specialist run (the planner, AD-37) passes its own fence. The
        # default is the specialist-run fence below, unchanged.
        self._fence = fence

    def fence(self) -> None:
        if self._fence is not None:
            self._fence()
            return
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT r.state,v.epoch FROM specialist_runs r JOIN context_versions v"
                " ON v.owner_id=r.owner_id WHERE r.owner_id=? AND r.request_key=?",
                (self.ctx.owner_id, self.request_key),
            ).fetchone()
        if row is None or row["state"] != "pending" or row["epoch"] != self.epoch:
            raise PaError(ErrorCategory.STALE_REVISION, "specialist context changed")

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self.fence()
        self.active.checkpoint()
        episodes = EpisodeRepository(self.store.db)
        repair = bool(messages and any(isinstance(p, RetryPromptPart) for p in messages[-1].parts))
        with self.store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM episodes WHERE owner_id=? AND episode_id=?",
                (self.ctx.owner_id, self.episode_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "specialist episode disappeared")
            budget = EpisodeBudget(
                episode_id=self.episode_id,
                max_calls=row["max_calls"],
                max_active_ms=row["max_active_ms"],
                max_repairs=row["max_repairs"],
                calls_used=row["calls_used"],
                active_ms_used=row["active_ms_used"],
                repairs_used=row["repairs_used"],
                cancelled=bool(row["cancelled"]),
            )
            budget.check_call(repair=repair)
            episodes.save_in(
                conn, self.ctx, budget.charged(active_ms=0, repair=repair), self.clock.now()
            )
        self.calls += 1

        def account(value: RequestAccounting, body: dict[str, Any]) -> None:
            self.accounting.append(value)

        try:
            # A native JSON schema can otherwise let the model answer before reading.
            # Code owns this phase: require a missing scoped tool, then close tool use
            # once every mandatory read/delegation has actually returned.
            missing = self.required_tools()
            settings: ModelSettings = {
                **(model_settings or {}),
                "tool_choice": list(missing) if missing else "none",
                "parallel_tool_calls": False,
            }
            parameters = model_request_parameters
            if missing and parameters.output_mode == "native":
                # Ollama prioritizes response_format over a forced function call. Keep
                # native JSON only for the final draft after the required reads return.
                parameters = replace(
                    parameters, output_mode="text", output_object=None, allow_text_output=False
                )
            with fail_after(min(60, budget.remaining_ms / 1000)), observe_requests(account):
                return await self.wrapped.request(messages, settings, parameters)
        finally:
            self.active.checkpoint()


# --- the chat agent's model (AD-30, D4.17b) ------------------------------------------------------

CHAT_CALL_TIMEOUT_S = 60.0


class Stage(StrEnum):
    """Where a chat turn is, for the interface that asked (AD-38 H2b). `waiting` is never stored:
    the route says it for a queued turn that is not the supervisor's active one."""

    MODEL = "model"
    TOOL = "tool"
    WRITING = "writing"


class Family(StrEnum):
    CALENDAR = "calendar"
    TASKS = "tasks"
    NOTES = "notes"
    MEMORY = "memory"
    SEARCH = "search"
    WEB = "web"
    FLIGHTS = "flights"
    SITES = "sites"
    SKILLS = "skills"
    OTHER = "other"


# Exact tool names only; an unknown name is `other`. The name is looked up and never kept, and the
# call's arguments are never read, so nothing a source wrote can reach a stage.
FAMILY: dict[str, Family] = {
    "calendar_read": Family.CALENDAR,
    "calendar_create": Family.CALENDAR,
    "calendar_move": Family.CALENDAR,
    "calendar_delete": Family.CALENDAR,
    "task_create": Family.TASKS,
    "task_update": Family.TASKS,
    "memory": Family.MEMORY,
    "search": Family.SEARCH,
    "web_search": Family.WEB,
    "web_read": Family.WEB,
    "flight_search": Family.FLIGHTS,
    "site_add": Family.SITES,
    "source_set": Family.SITES,
    "skill": Family.SKILLS,
}


class TurnStopped(Exception):
    """The owner sent `/stop`: raised at the top of the next model call, never inside a tool."""


class ChatBudget:
    """The episode of one chat turn, kept in memory and charged by `ChargedChatModel`.

    A chat turn has no specialist run, context version or stored episode row: the shared
    `EpisodeBudget` (8 calls, 120 s active time) lives here for the turn, and the owner of the turn
    reads it back when the run ends. `estimates` records the token count of every request that was
    counted, so a test and the health lines can show that each one was counted before it was sent.
    """

    def __init__(self, episode: EpisodeBudget) -> None:
        self.episode = episode
        self.estimates: list[int] = []
        self.sent = 0  # requests that reached the wrapped model
        self.stage: Stage | None = None
        self.family: Family | None = None
        self.since: datetime | None = None
        self.stop_requested = False


class ChargedChatModel(WrapperModel):
    """Counts and charges every request of the chat agent before it reaches the model.

    `ChargedRoleModel` is pinned for the specialist: it fences on a specialist run, forces
    `tool_choice` and closes tool use. The chat agent has neither a run nor a phase, so this
    separate wrapper shares the accounting idea and sets no `tool_choice` of its own (the model
    chooses to call a tool or to answer). Per request it:

    1. counts the whole request (messages, instructions and tool schemas, after the wrapped model
       has customised the parameters) with the S0a meter and refuses above the chat profile's input
       limit (`budget_exhausted`), so an oversized request never reaches the transport. The
       wire-level `request_hook` stays the authoritative last check;
    2. charges one call to the turn's episode before it runs, failed calls included;
    3. turns parallel tool calls off and bounds the call by the remaining active time;
    4. refuses a reply that was cut off by the output limit while it carried a tool call, because
       truncated arguments must never be executed (Hermes, `agent/turn_tool_validation.py`).
    """

    def __init__(
        self,
        model: Model,
        clock: Clock,
        budget: ChatBudget,
        *,
        input_limit: int = CHAT_BUDGET.input_limit,
    ) -> None:
        super().__init__(model)
        self._clock = clock
        self.budget = budget
        self._input_limit = input_limit

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        budget = self.budget
        if budget.stop_requested:  # the boundary: before the call is counted, so a stop costs none
            raise TurnStopped
        budget.stage, budget.family, budget.since = Stage.MODEL, None, self._clock.now()
        parts = model_request_parameters.instruction_parts or []
        instructions = "\n\n".join(part.content for part in parts) or None
        tools = [*model_request_parameters.function_tools, *model_request_parameters.output_tools]
        estimate = estimate_request(messages, tools, instructions=instructions)
        self.budget.estimates.append(estimate)
        if estimate > self._input_limit:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                f"the request is about {estimate} tokens, above {self._input_limit}",
            )
        episode = self.budget.episode
        episode.check_call()
        self.budget.episode = episode.charged(active_ms=0)  # counted before it runs
        settings: ModelSettings = {**(model_settings or {}), "parallel_tool_calls": False}
        started = self._clock.monotonic()
        self.budget.sent += 1
        try:
            with fail_after(min(CHAT_CALL_TIMEOUT_S, max(1.0, episode.remaining_ms / 1000))):
                response = await self.wrapped.request(messages, settings, model_request_parameters)
        finally:
            spent = max(0, math.ceil((self._clock.monotonic() - started) * 1000))
            current = self.budget.episode
            self.budget.episode = current.model_copy(
                update={"active_ms_used": current.active_ms_used + spent}
            )
        if response.finish_reason == "length" and any(
            isinstance(part, ToolCallPart) for part in response.parts
        ):
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "a tool call was cut off, so it is not run"
            )
        call = next((p for p in response.parts if isinstance(p, ToolCallPart)), None)
        budget.since = self._clock.now()
        if call is None:
            budget.stage, budget.family = Stage.WRITING, None
        else:
            budget.stage, budget.family = Stage.TOOL, FAMILY.get(call.tool_name, Family.OTHER)
        return response
