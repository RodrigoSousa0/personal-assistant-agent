"""D6.9 through the supervisor: the outbox pass holds a non-urgent reminder and a new-task notice
until quiet hours end, and the briefing step sends one briefing in the morning. Same harness as
`test_run_supervisor` (a virtual clock, the in-memory owner channel)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from pa.channel.quiet_hours import QuietHours
from pa.core.models import TimeWindow
from pa.db.codec import to_text
from pa.ops.runtime import BriefingDeps
from tests.integration.d6_support import OWNER as WORLD_OWNER
from tests.integration.d6_support import count, rows
from tests.integration.test_run_supervisor import (
    FakeChannel,
    Rig,
    VirtualTime,
    make_rig,
    running,
)

NIGHT = QuietHours(time(22, 0), time(8, 0))
EVENING = datetime(2026, 10, 24, 20, 30, tzinfo=UTC)  # 22:30 CEST
END = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # 08:00 CET after the clocks went back


def night_rig(
    tmp_path: Path, *, start: datetime, briefing: bool = False
) -> tuple[Rig, FakeChannel]:
    """The D6 world (one reminder job), moved to `start` and run with quiet hours on."""
    from pa.actions.adapters import FakeOwnerChannel
    from tests.integration.d6_support import CONTROL_CHAT, CONTROL_CONN, OWNER_HANDLE, build_world

    world = build_world(tmp_path)
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE jobs SET run_at = ?", (to_text(EVENING),))
    world.store.close()
    vt = VirtualTime(start)
    channel = FakeChannel(
        FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock, owner_handle=OWNER_HANDLE)
    )
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", channel=channel, start=start)
    rig.parts.quiet_hours = NIGHT
    if briefing:
        rig.parts.briefing = lambda store: BriefingDeps(model=None)
    return rig, channel


@pytest.mark.anyio
async def test_a_reminder_due_at_night_is_sent_once_when_quiet_hours_end(tmp_path: Path) -> None:
    rig, channel = night_rig(tmp_path, start=EVENING + timedelta(minutes=5))

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.fast_forward(END - timedelta(minutes=10) - rig.vt.clock.now())
        before = list(channel.adapter.log)
        await rig.vt.run_for(timedelta(minutes=30))  # 07:50Z to 08:20Z
        (job,) = rows(sup.store, "SELECT state FROM jobs WHERE kind = 'obligation_reminder'")
        attempts = count(sup.store, "dispatch_attempts")

    assert before == []  # nothing all night, across midnight and the repeated 02:00 hour
    assert len(channel.adapter.log) == 1
    assert job["state"] == "succeeded" and attempts == 1


@pytest.mark.anyio
async def test_the_same_reminder_goes_out_at_night_without_quiet_hours(tmp_path: Path) -> None:
    """The control for the test above: only the window holds it."""
    rig, channel = night_rig(tmp_path, start=EVENING + timedelta(minutes=5))
    rig.parts.quiet_hours = None

    async with running(rig.supervisor(WORLD_OWNER)):
        await rig.vt.run_for(timedelta(minutes=5))

    assert len(channel.adapter.log) == 1


@pytest.mark.anyio
async def test_a_new_task_notice_waits_for_the_morning_too(tmp_path: Path) -> None:
    rig, channel = night_rig(tmp_path, start=EVENING + timedelta(minutes=5))
    rig.parts.announce_new_tasks = True
    rig.parts.quiet_hours = NIGHT

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        # The world's task was created at 24 Oct 19:05 CEST, inside the 24 h look-back.
        await rig.vt.fast_forward(END - timedelta(minutes=10) - rig.vt.clock.now())
        night_messages = list(channel.adapter.log)
        await rig.vt.run_for(timedelta(minutes=30))
        morning_messages = [r.text for r in channel.adapter.log]
        templates = [r["payload_json"] for r in rows(sup.store, "SELECT payload_json FROM actions")]

    assert night_messages == []
    assert len(morning_messages) == 2  # the reminder and the one new-task notice, each once
    assert sum('"template":"new_task"' in (t or "").replace(" ", "") for t in templates) == 1


@pytest.mark.anyio
async def test_the_briefing_step_sends_one_briefing_after_quiet_hours_across_ticks(
    tmp_path: Path,
) -> None:
    rig, channel = night_rig(tmp_path, start=END + timedelta(minutes=1), briefing=True)
    # A task due this morning, so there is something to say.
    with sqlite3.connect(tmp_path / "pa.db") as conn:
        due = TimeWindow(start=END + timedelta(hours=2), uncertain=False)
        conn.execute("UPDATE obligations SET due_json = ?", (due.model_dump_json(),))

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(hours=3))
        texts = [r.text for r in channel.adapter.log]
        states = [r["state"] for r in rows(sup.store, "SELECT state FROM actions")]

    assert (
        sum(t.startswith("\U0001f4c5 Daily briefing") for t in texts) == 1
    )  # 180 ticks, one briefing
    assert set(states) == {"confirmed"}


@pytest.mark.anyio
async def test_a_hosted_wait_sends_the_briefing_by_code_without_asking_the_model(
    tmp_path: Path,
) -> None:
    """D1.7e items 1 and 2, briefing: while the hosted model is not taking calls the briefing
    still goes out, composed by code, with no call made or counted and the reason named; once the
    reason ends the next day's briefing asks the model and the line goes."""
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from pa.agents.hosted_wait import HostedWait, WaitReason

    asked: list[int] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(1)
        return ModelResponse(parts=[TextPart("Good morning.")])

    model = FunctionModel(answer)
    waiting: list[HostedWait | None] = [HostedWait(WaitReason.MONTHLY_BUDGET)]
    model.current_wait = lambda: waiting[0]  # type: ignore[attr-defined]  # the wait accessor
    rig, channel = night_rig(tmp_path, start=END + timedelta(minutes=1), briefing=True)
    rig.parts.briefing = lambda store: BriefingDeps(model=model, weekly=False)
    with sqlite3.connect(tmp_path / "pa.db") as conn:
        due = TimeWindow(start=END + timedelta(hours=2), uncertain=False)
        conn.execute("UPDATE obligations SET due_json = ?", (due.model_dump_json(),))

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(hours=3))
        texts = [r.text for r in channel.adapter.log]
        used = rows(sup.store, "SELECT COALESCE(MAX(calls_used), 0) AS used FROM episodes")
        lines = sup.health.status_lines()
        assert sum(t.startswith("📅 Daily briefing") for t in texts) == 1
        assert asked == [] and used[0]["used"] == 0
        assert "briefing: waiting for the Claude API: monthly_budget" in lines, lines
        waiting[0] = None
        with sqlite3.connect(tmp_path / "pa.db") as conn:
            due = TimeWindow(start=END + timedelta(days=1, hours=2), uncertain=False)
            conn.execute("UPDATE obligations SET due_json = ?", (due.model_dump_json(),))
        await rig.vt.run_for(timedelta(hours=26))
        assert len(asked) == 1  # the next day's briefing asked the model once
        assert not any(x.startswith("briefing:") for x in sup.health.status_lines())
