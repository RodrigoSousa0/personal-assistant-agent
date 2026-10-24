"""Durable per-request charging for nested roles; a failed call remains spent."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from anyio import fail_after
from pydantic_ai import ModelSettings
from pydantic_ai.messages import ModelMessage, ModelResponse, RetryPromptPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel

from pa.agents.request_guard import observe_requests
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
    ) -> None:
        super().__init__(model)
        self.store, self.clock, self.ctx = store, clock, ctx
        self.episode_id, self.request_key, self.epoch = episode.episode_id, request_key, epoch
        self.calls = 0
        self.accounting: list[RequestAccounting] = []
        self.active = active
        self.required_tools = required_tools

    def fence(self) -> None:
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
