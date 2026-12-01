"""D6.7 on the real local model (integration owner only, one GPU job).

The synthetic Christmas chat is triaged by the real guarded model into a travel obligation, then
`pa run`'s prepare task prepares its next step on the same model: code runs the specialist, which
reads the pinned context and the owner's busy time over MCP, and the planner then adds typed
steps. The scenario is the offline one in `tests/integration/test_run_prepares.py`
(`christmas_world`); only the model differs. Nothing is booked and no effect is proposed.

Run it alone: `uv run pytest tests/local/test_prepare_local.py -m local_model -q`. Time is
virtual for scheduling and real for the episode budget (`ModelReplayClock`). Synthetic data only.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import anyio
import pytest
from pydantic_ai import models
from tests.integration.test_run_prepares import (
    christmas_world,
    prepared_notices,
    query,
)
from tests.integration.test_run_supervisor import running

from pa.agents.llm import build_local_model
from pa.app import FIXTURE_OWNER
from pa.channel.task_refs import MIN_REF_CHARS
from pa.ops.config import Settings
from pa.ops.prepare import PREPARE_PROMPT_VERSION

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

PATIENCE_S = 300.0  # real seconds the model may take


async def until(vt_run: Callable[[timedelta], Awaitable[None]], ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + PATIENCE_S
    while time.monotonic() < deadline:
        await vt_run(timedelta(seconds=2))
        if ready():
            return
        await anyio.sleep(0.5)
    raise AssertionError("timed out waiting for the preparation")


async def test_the_christmas_travel_obligation_prepares_on_the_real_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    model = build_local_model(settings)
    try:
        rig, channel = await christmas_world(tmp_path, model, model)
        (obligation,) = query(rig.db, "SELECT obligation_id, kind, state FROM obligations")
        assert obligation[2] in {"active", "proposed"}
        if obligation[2] != "active":
            pytest.skip("the real model triaged the chat as an invitation; nothing to prepare")

        async with running(rig.supervisor(FIXTURE_OWNER)):
            await until(rig.vt.run_for, lambda: bool(prepared_notices(channel)))
            await rig.vt.run_for(timedelta(minutes=5))

        # One preparation within the episode budget, announced once without source text.
        (notice,) = prepared_notices(channel)
        # Notices name a task by its short reference (`/why #a80049`, D11.8), never its full ID.
        short = "#" + str(obligation[0]).removeprefix("obl_")[:MIN_REF_CHARS]
        assert short in notice and "Natal" not in notice
        (run,) = query(
            rig.db,
            "SELECT status, model_calls FROM runs WHERE prompt_version = ?",
            PREPARE_PROMPT_VERSION,
        )
        assert run[0] == "completed" and 1 <= run[1] <= 6  # the specialist's own limit (AD-37)
        (budget,) = query(rig.db, "SELECT MAX(calls_used), MAX(active_ms_used) FROM episodes")
        assert budget[0] <= 8 and budget[1] <= 120_000
        (stored,) = query(
            rig.db, "SELECT output_json FROM specialist_runs WHERE state = 'completed'"
        )
        result = json.loads(stored[0])["result"]
        assert result["source_event_ids"] and result["offers"] == []
        # Preparing is not acting: the obligation is untouched and no effect was proposed.
        assert query(rig.db, "SELECT state FROM obligations") == [("active",)]
        assert query(rig.db, "SELECT COUNT(*) FROM actions WHERE capability <> 'notify_owner'") == [
            (0,)
        ]
    finally:
        await model.client.close()
