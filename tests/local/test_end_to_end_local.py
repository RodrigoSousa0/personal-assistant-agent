"""The D3.14 end-to-end scenario on the real local model (integration owner only, one GPU job).

Scenario 3 of the parent brief with everything but the language model faked: `pa setup` and
`pa connect`, the production wiring (`pa.app._runtime_parts`) over an in-memory Gmail, a fake
Telegram transport and an in-memory keyring, and the real guarded local model for triage. An email
asking for something by Friday is synced, triaged, becomes an obligation with a temporal fact, is
listed by `/tasks`, explained by `/why` and reminded at its due time.

Only triage needs the model. The approval round trip does not call it, so it stays in
`tests/integration/test_end_to_end.py`. Time is virtual for scheduling, but the clock keeps real
monotonic time (`ModelReplayClock`), so the triage episode budget measures real inference.

Run it alone: `uv run pytest tests/local/test_end_to_end_local.py -m local_model -q`. Synthetic data
only; nothing is written outside `tmp_path`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import anyio
import pytest
from pydantic_ai import models
from tests.integration.test_end_to_end import (
    START,
    World,
    build_mailbox,
    prepare,
    start_world,
)
from tests.integration.test_run_supervisor import running

from pa.app import build_parser
from pa.channel.owner_text import task_handle
from pa.core.clock import ModelReplayClock
from pa.db.codec import from_text
from pa.ops.onboarding import run_onboarding_command

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]

PATIENCE_S = 240.0  # real seconds one stage may wait for the model


@pytest.fixture
def local_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """Set up and connected before any event loop runs, with the real model behind triage."""
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    settings, vt, secrets, seams, lines = prepare(tmp_path, monkeypatch)
    vt.clock = ModelReplayClock(START)  # virtual wall time, real active time
    seams.clock = vt.clock
    code = run_onboarding_command(
        build_parser().parse_args(["connect", "gmail"]), settings, lines.append, seams
    )
    assert code == 0, lines
    return start_world(settings, vt, secrets, build_mailbox(), real_model=True)


async def until(world: World, ready: Callable[[], bool], what: str) -> None:
    """Advance virtual time in steps while the model works in real time, until `ready`.

    Small steps: virtual time must not outrun a real model call, or the triage job's lease
    (`TRIAGE_LEASE`, three virtual minutes) lapses while the model is still answering and the
    publish is refused as stale. 2 virtual seconds per 0.5 real seconds keeps a 45 s call inside."""
    deadline = time.monotonic() + PATIENCE_S
    while time.monotonic() < deadline:
        await world.vt.run_for(timedelta(seconds=2))
        if ready():
            return
        await anyio.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}")


async def test_an_email_becomes_a_task_with_a_fact_a_why_and_a_reminder_on_the_real_model(
    local_world: World,
) -> None:
    world = local_world
    vt = world.vt

    async with running(world.supervisor):
        # 3.1 The email is synced and triaged by the real model into one obligation.
        await until(world, lambda: bool(world.query("SELECT 1 FROM obligations")), "an obligation")
        obligations = world.query("SELECT obligation_id, state, title FROM obligations")
        assert len(obligations) == 1, obligations
        obligation_id, state = str(obligations[0][0]), str(obligations[0][1])
        assert state in {"active", "proposed"}, state
        runs = world.query("SELECT status, model_calls, input_tokens FROM runs ORDER BY rowid")
        assert runs and runs[0][0] == "completed" and runs[0][1] >= 1
        evidence = world.query("SELECT evidence_json FROM obligations")[0][0]
        (m1,) = world.query("SELECT event_id FROM source_events WHERE provider_id = 'm1'")
        assert str(m1[0]) in evidence  # cites the email

        # ... with a temporal fact for the deadline, about the owner's own entity.
        await until(
            world,
            lambda: bool(world.query("SELECT 1 FROM fact_slots")),
            "the deadline fact",
        )
        facts = world.query("SELECT predicate FROM fact_slots")
        assert [row[0] for row in facts] == ["obligation.deadline.when"], facts

        # 3.3 /tasks lists it by its short handle (D11.10).
        world.say("/tasks")
        await until(
            world,
            lambda: any(task_handle(obligation_id) in text for text in world.replies()),
            "the /tasks reply",
        )

        # 3.4 /why explains it by its handle and cites the evidence by date, never an event ID.
        world.say(f"/why {obligation_id}")

        def why_reply(text: str) -> bool:
            return (
                text.startswith("\u2139\ufe0f Why this task") and task_handle(obligation_id) in text
            )

        await until(world, lambda: any(why_reply(t) for t in world.replies()), "the /why reply")
        why = next(t for t in world.replies() if why_reply(t))
        assert "evt_" not in why and str(m1[0]) not in why

        # The owner was told once, content-minimally, when it became a task.
        # Its second line is code only, with no ID or handle (9 Nov).
        notices = [
            t for t in world.replies() if t.splitlines()[1:2] and "New task" in t.splitlines()[1]
        ]
        assert len(notices) == 1
        assert obligation_id not in notices[0] and task_handle(obligation_id) not in notices[0]

        # 3.2 An active task is reminded at the digest time and not before.
        if state == "active":
            (due,) = world.query(
                "SELECT run_at FROM jobs WHERE kind = 'obligation_reminder' AND state = 'pending'"
            )
            run_at = from_text(due[0])
            assert run_at > vt.clock.now()
            before = len(world.fake.sent)
            lead = run_at - vt.clock.now() - timedelta(minutes=1)
            await vt.fast_forward(lead - timedelta(minutes=30))  # days of quiet, half-hourly
            await vt.run_for(timedelta(minutes=30))
            assert not [t for t in world.replies()[before:] if t.startswith("\u23f0 ")]
            await vt.run_for(timedelta(minutes=3))
            assert [t for t in world.replies()[before:] if t.startswith("\u23f0 ")]

    assert world.fake.violations == []
    await world.close()
