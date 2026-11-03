"""D11.7f acceptance 10: Telegram, the `john` session and `john ask` give the same answer when the
chat agent calls an owner-added program.

The wiring is `pa run`'s own (`_runtime_parts`: the registry, the skill index and the service are
built there), a scripted model, and the real fake FastMCP server of `tests/fixtures/mcp`, started
through the real launch gate and runner. The same scripted turn runs once per channel, each on a
fresh world. Synthetic data only; nothing leaves the machine.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import anyio
import pytest

from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.mcp_client.service import McpService
from pa.ops.runtime import database_path
from tests.integration.chat_support import Call, Script
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    OWNER,
    Prepared,
    prepared,
    running,
)
from tests.integration.test_chat_compose import Terminal, chat_world, snapshot
from tests.integration.test_end_to_end import World, prepare
from tests.mcp_support import FAKE_SERVER

pytestmark = pytest.mark.anyio

QUESTION = "Will it rain in Ghent tomorrow?"
VIEW = Call("skill", {"action": "view", "name": "weather"})
CALL = Call("mcp_weather_forecast", {"city": "Ghent", "days": 1})


@pytest.fixture
def prepared_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    """A second, separate world: the same turn is run once per channel, each on a fresh one."""
    cfg, vt, secrets, _seams, _lines = prepare(tmp_path / "two", monkeypatch)
    return Prepared(cfg, vt, secrets)


async def settle_with_real_time(world: World) -> None:
    """The program is a real process, so virtual time alone would run out first: a bounded loop
    that moves the virtual clock and also waits a little real time (50 x 0.2 s at most)."""
    for _ in range(50):
        await world.vt.run_for(timedelta(seconds=2))
        if world.replies():
            return
        await anyio.sleep(0.2)


def add_weather(world: World) -> None:
    """`john mcp add weather ...` and `enable forecast`, done through the service the shell uses."""
    store = open_store(database_path(world.settings))
    try:
        ctx = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
        service = McpService(store, world.vt.clock, data_dir=world.settings.data_dir, secrets=None)
        plan = service.prepare_add(ctx, "weather", [sys.executable, str(FAKE_SERVER)])
        found = service.start_for_add(plan, {})
        service.finish_add(ctx, plan, {}, found)
        service.registry.enable_tool(
            ctx, "weather", "forecast", "the weather forecast", world.vt.clock.now()
        )
    finally:
        store.close()


async def test_the_same_scripted_turn_gives_the_same_answer_in_both_channels(
    prepared: Prepared,  # noqa: F811
    prepared_two: Prepared,
) -> None:
    script_a = Script([VIEW, CALL, "Rain in the afternoon."])
    telegram = chat_world(prepared, script_a)
    await anyio.to_thread.run_sync(add_weather, telegram)
    async with running(telegram.supervisor):
        telegram.say(QUESTION)
        await settle_with_real_time(telegram)
        (reply,) = telegram.replies()

    script_b = Script([VIEW, CALL, "Rain in the afternoon."])
    other = chat_world(prepared_two, script_b)
    await anyio.to_thread.run_sync(add_weather, other)
    cli = Terminal(other)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, QUESTION)
    finally:
        await anyio.to_thread.run_sync(cli.close)

    assert shown == reply
    assert "From weather, a program you added," in reply and reply.endswith(
        "John AI did not check it."
    )
    for run in (script_a, script_b):  # the program's answer reached the model in both
        assert "rain in the afternoon" in run.shown[2]
        assert "- weather: the weather forecast (program you added)" in run.shown[0]
    ours, theirs = snapshot(other), snapshot(telegram)
    assert ours == theirs
    assert "mcp_call" in ours["cited_kinds"] and ours["outcome"] == "answered"
    for world in (telegram, other):
        calls = world.query("SELECT server, tool, outcome FROM mcp_calls")
        assert [tuple(c) for c in calls] == [("weather", "forecast", "answered")]
    await telegram.close()
    await other.close()
