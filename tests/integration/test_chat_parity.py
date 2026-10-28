"""D11.2 parity for D4.15: a plain-language tool request means the same in Telegram and in the
John AI session (`john`), because both go through the same `plain_action` with the same chat tools.

The Telegram half runs the real supervisor over the synthetic world; the John AI half is built by
the program's own `_ask_builder` over the same database, the same scripted model and the same
wiring (`AskDeps.chat`), so what is compared is what the owner would see. Synthetic data only.
"""

from __future__ import annotations

import re
from typing import Any

import anyio
import pytest

from pa.channel.telegram import telegram_connection_id
from pa.cli.program import ProgramSeams, _ask_builder
from pa.connectors.calendar_write import NO_WRITE_SCOPE_REPLY
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops.runtime import database_path
from tests.integration.telegram_support import BOT_ID
from tests.integration.test_chat_runtime import (
    CHAT_OWNER,
    ToolMind,
    prepared,  # noqa: F401  (a fixture)
    script,
    tool_chat,
)
from tests.integration.test_nl_actions import Prepared, say
from tests.integration.test_run_supervisor import running

pytestmark = pytest.mark.anyio

CONTROL = telegram_connection_id(BOT_ID)
REQUEST = "add dentist Friday at 3pm"
IDS = re.compile(r"/approve \S+ \S+ \S+|/deny \S+|/reissue \S+")


def shape(reply: str) -> str:
    """The reply with the per-action ids and hashes blanked, so two proposals compare by wording."""
    return IDS.sub("<line>", reply)


def john_session(world: Any, fixture: Prepared) -> Any:
    """The John AI session's ask path, built by the program's own wiring over `world`'s database."""
    settings = world.settings
    store = open_store(database_path(settings))
    parts = world.parts
    assert parts.ask is not None

    def factory(*_args: Any) -> tuple[Any, Any]:
        async def closer() -> None:
            return None

        return parts.ask(store), closer

    ctx = issue_trusted_context(CHAT_OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    build = _ask_builder(
        settings,
        CHAT_OWNER,
        store,
        fixture.secrets,
        ctx,
        fixture.vt.clock,
        CONTROL,
        ProgramSeams(ask_deps=factory),
        database_path(settings),
    )
    ask = build()
    assert ask is not None
    return ask, store


async def test_the_same_request_gets_the_same_proposal_in_telegram_and_in_the_session(
    prepared: Prepared,  # noqa: F811
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        (enabled,) = await say(world, "/skills enable calendar-create-event")
        (telegram,) = await say(world, REQUEST)
    ask, store = john_session(world, prepared)
    try:
        # The session shares the database, so the skill is already on: the owner switched it on
        # once, in either channel.
        john = await anyio.to_thread.run_sync(ask.answer, REQUEST)
    finally:
        await anyio.to_thread.run_sync(ask.close)  # its own loop runs in a thread
        store.close()
    assert "calendar-create-event" in enabled
    assert "Approve: /approve" in telegram and "Approve: /approve" in john
    assert shape(telegram) == shape(john)
    # Two proposals, two different approval lines: neither channel reuses the other's.
    lines = re.findall(r"/approve \S+ \S+ \S+", telegram + "\n" + john)
    assert len(lines) == 2 and lines[0] != lines[1]
    assert world.query(
        "SELECT COUNT(*) FROM actions WHERE capability = 'calendar_create_event'"
    ) == [(2,)]
    # One selection call and one slot call for each of the two requests.
    assert (len(mind.of("intent")), len(mind.of("slots"))) == (2, 2)
    await world.close()


async def test_without_write_consent_both_channels_give_the_same_reply_and_prepare_nothing(
    prepared: Prepared,  # noqa: F811
) -> None:
    mind = script(ToolMind())
    chat = tool_chat(prepared, mind, problem=NO_WRITE_SCOPE_REPLY)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")
        (telegram,) = await say(world, REQUEST)
    ask, store = john_session(world, prepared)
    try:
        john = await anyio.to_thread.run_sync(ask.answer, REQUEST)
    finally:
        await anyio.to_thread.run_sync(ask.close)  # its own loop runs in a thread
        store.close()
    assert telegram == john and "john google consent" in john
    assert world.query(
        "SELECT COUNT(*) FROM actions WHERE capability = 'calendar_create_event'"
    ) == [(0,)]
    assert len(mind.of("slots")) == 0
    await world.close()


async def test_a_task_command_in_the_session_is_still_one_model_call(
    prepared: Prepared,  # noqa: F811
) -> None:
    from tests.integration.test_chat_runtime import record

    mind = script(ToolMind())
    mind.intents["accept that task"] = record(
        intent="decide_task", decision="accept", target_text="that task"
    )
    chat = tool_chat(prepared, mind)
    world = chat.world
    async with running(world.supervisor):
        await say(world, "/skills enable calendar-create-event")
        before = len(mind.of("intent"))
    ask, store = john_session(world, prepared)  # `pa run` is stopped: the session owns the model
    try:
        await anyio.to_thread.run_sync(ask.answer, "accept that task")
    finally:
        await anyio.to_thread.run_sync(ask.close)  # its own loop runs in a thread
        store.close()
    assert len(mind.of("intent")) - before == 1
    assert len(mind.of("slots")) == 0
    await world.close()
