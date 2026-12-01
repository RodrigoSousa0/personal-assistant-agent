"""The real local model with learned action workflows (AD-35, D7.6c). Written, not run here.

Never offline CI: the integration owner runs it on the laptop, one at a time (single GPU), three
times, after `uv run john doctor --load`:
`uv run pytest -m local_model tests/local/test_action_workflow_local.py`.

Two things only the real model can show, each checked by structure and never by wording:

* the chooser picks the recorded ID among five offered lines, and says `ambiguous` for two equal
  lines (3 of 3);
* the 4B chat model calls `workflow` with valid inputs when a matching entry is listed, and does
  not call it for small talk (3 of 3).

The store, the events and the messages are synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai import models
from tests.action_workflow_support import reads_workflow
from tests.integration.action_run_support import Lab, make_lab

from pa.action_workflows.chooser import ModelChooser
from pa.action_workflows.runner import ChoiceContext, ChoiceKind, OfferedItem
from pa.agents.chat import ChatAgent
from pa.agents.llm import build_agent_model
from pa.agents.role_tools import ChatBudget
from pa.core.clock import ModelReplayClock
from pa.core.ids import EpisodeId, new_id
from pa.core.models import EpisodeBudget
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

NOW = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
LINES = (
    "E1 2026-12-01 09:00 Dentist",
    "E2 2026-12-01 11:00 Design review",
    "E3 2026-12-01 13:00 Lunch with Ana",
    "E4 2026-12-01 15:00 Gym",
    "E5 2026-12-01 18:00 Dinner",
)


def items(lines: tuple[str, ...]) -> list[OfferedItem]:
    # Like production (`invoker._item`): the line is the label without its ID.
    return [OfferedItem(line.split()[0], line.split(maxsplit=1)[1], {}) for line in lines]


def real_model():
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    return build_agent_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue]


@pytest.fixture(autouse=True)
def allow_real_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    made = make_lab(tmp_path)
    made.rig.event("own1", "Standup", "2026-11-30T10:00:00+01:00", "2026-11-30T10:30:00+01:00")
    made.activate(reads_workflow())
    return made


def chooser() -> ModelChooser:
    return ModelChooser(real_model(), ChatBudget(EpisodeBudget(episode_id=EpisodeId(new_id("e")))))


async def test_the_chooser_picks_the_recorded_id_among_five_lines() -> None:
    choice = await chooser().choose(items(LINES), ChoiceContext(1, {"when": "lunch with Ana"}))

    assert choice.kind is ChoiceKind.PICKED and choice.id == "E3"


async def test_the_chooser_says_ambiguous_for_two_equal_lines() -> None:
    twins = ("E1 2026-12-01 09:00 Team sync", "E2 2026-12-01 09:00 Team sync")

    choice = await chooser().choose(items(twins), ChoiceContext(1, {"when": "team sync"}))

    assert choice.kind is ChoiceKind.AMBIGUOUS


async def ask(lab: Lab, text: str, message_id: str):
    agent = ChatAgent(real_model(), ModelReplayClock(NOW), lab.rig.env)
    return await agent.run(
        lab.rig.ctx,
        text,
        sent_at=NOW,
        message_id=message_id,
        turn_id=f"turn_{message_id}",
        session_id=None,
        before_seq=None,
        message_event=lab.rig.message(f"owner_{message_id}", text),
        episode=EpisodeBudget(episode_id=EpisodeId(new_id("episode"))),
    )


async def test_the_model_calls_workflow_with_valid_inputs_when_an_entry_matches(lab: Lab) -> None:
    result = await ask(lab, "what is on 2026-11-30?", "w1")

    assert result.state is not None and result.state.workflow_run is True, result.plan
    rows = lab.rows("SELECT status FROM action_workflow_runs")
    assert [r["status"] for r in rows] == ["completed"]


async def test_the_model_does_not_call_workflow_for_small_talk(lab: Lab) -> None:
    result = await ask(lab, "tell me a short joke", "w2")

    assert result.state is not None and result.state.workflow_run is False
    assert lab.rows("SELECT * FROM action_workflow_runs") == []
