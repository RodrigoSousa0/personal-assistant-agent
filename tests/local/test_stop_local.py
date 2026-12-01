"""H3 on the real local model: `/stop` during the first model call ends the turn `stopped` at the
next boundary (AD-38). Never offline CI. The integration owner runs it on the laptop, one at a time
(single GPU): `uv run pytest -m local_model tests/local/test_stop_local.py`. Collected, not run.

The store and calendar are synthetic. The flag is set from the test the way the supervisor's
`/stop` sets it: on the turn's `ChatBudget`, while its first model call is running."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from pydantic_ai import models
from tests.integration.chat_support import ChatRig, make_rig

from pa.agents.chat import ChatAgent, ChatOutcome, fallback
from pa.agents.llm import build_agent_model
from pa.agents.role_tools import ChatBudget
from pa.core.clock import ModelReplayClock
from pa.core.ids import EpisodeId, new_id
from pa.core.models import EpisodeBudget
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

NOW = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChatRig:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    made = make_rig(tmp_path)
    made.event(
        "evt_review", "Design review", "2026-10-27T14:00:00+01:00", "2026-10-27T15:00:00+01:00"
    )
    return made


async def test_a_stop_during_the_first_call_ends_the_turn_stopped_at_the_next_boundary(
    rig: ChatRig,
) -> None:
    # A day far outside the pack's agenda window, so the first call must ask calendar_read and a
    # second call would follow (measured: "this week" was answered from the pack in one call).
    text = "What is on my calendar on 2027-03-15?"
    event = rig.message("owner_stop", text)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    agent = ChatAgent(build_agent_model(settings), ModelReplayClock(NOW), rig.env)
    budget = ChatBudget(EpisodeBudget(episode_id=EpisodeId(new_id("episode"))))

    async def stop_during_the_first_call() -> None:
        with anyio.fail_after(120):
            while budget.sent < 1:  # noqa: ASYNC110 - polls a plain counter on the budget
                await anyio.sleep(0.05)  # the first request has reached the model
        budget.stop_requested = True  # what `/stop` sets on the running turn

    results = []
    async with anyio.create_task_group() as tg:
        tg.start_soon(stop_during_the_first_call)
        outcome = await agent.run(
            rig.ctx,
            text,
            sent_at=NOW,
            message_id="stop",
            turn_id="turn_stop",
            session_id=None,
            before_seq=None,
            message_event=event,
            episode=budget.episode,
            budget=budget,
        )
        results.append(outcome)
    (result,) = results
    assert result.outcome is ChatOutcome.STOPPED, result.plan
    assert result.text.startswith(fallback("stopped", "en"))
    assert result.plan["outcome"] == "stopped" and budget.sent == 1
    assert result.model_calls == 1  # the second call was never made
