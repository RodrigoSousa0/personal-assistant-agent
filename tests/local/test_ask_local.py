"""The real local model as the `ask` role (D4.11 part a).

Never offline CI. The integration owner runs it, one at a time (single GPU):
`uv run pytest -m local_model -k ask_local`.
The store, the calendar event and the question are synthetic. The prompt is built by code, counted
against the 8k profile and sent to the real model through the admitted local client; the answer
must state the event's time and cite the event, and the request must stay inside the input cap.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai import models
from tests.integration.ask_support import build_world, put_event, start_world

from pa.agents import ask
from pa.agents.ask import AskOutcome, AskService
from pa.agents.llm import build_agent_model
from pa.core.clock import ModelReplayClock
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

SENT_AT = datetime(2026, 10, 28, 8, 30, tzinfo=UTC)  # 09:30 in Brussels


async def test_the_real_model_answers_the_meeting_question_from_the_calendar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    world = start_world(build_world(tmp_path))
    try:
        event_id = put_event(
            world,
            "review",
            "Design review",
            "2026-10-28T14:00:00+01:00",
            "2026-10-28T15:00:00+01:00",
        )
        put_event(
            world,
            "tomorrow",
            "Planning",
            "2026-10-29T09:30:00+01:00",
            "2026-10-29T10:00:00+01:00",
        )
        # BaseSettings supports _env_file; its synthesized signature omits that private option.
        settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
        service = AskService(world.store, ModelReplayClock(SENT_AT), build_agent_model(settings))

        reply = await service.ask(world.ctx, "What time is my meeting today?", sent_at=SENT_AT)

        assert reply.outcome is AskOutcome.ANSWERED, reply
        assert "14:00" in reply.text
        assert reply.cited_refs == (f"event:{event_id}",)
        assert "09:30" not in reply.text  # tomorrow's meeting is not today's
        assert 0 < reply.estimated_input_tokens <= ask.ASK_BUDGET.input_limit
        assert 0 < reply.input_tokens <= ask.ASK_BUDGET.input_limit  # as the server counted it
        assert reply.model_calls <= 2 and reply.active_ms <= 120_000
    finally:
        world.store.close()
