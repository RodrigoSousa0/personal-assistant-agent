"""D11.2 fix round: plain-language requests (D4.12) typed in the John AI CLI take the same path as
in Telegram: the one `plain_action` function, the same intent role, the same `NlActions`.

The world is D4.12's own (production wiring of `pa run` over a fake Bot API and a scripted model
that plays the classifier). The Telegram half runs through the supervisor; the John AI half through
`CliAsk` over the same database. Everything is synthetic.
"""

from __future__ import annotations

import re
from typing import Any

import anyio
import pytest

from pa.core.models import RuntimeMode
from tests.integration.test_john_ask import CONTROL, Cli
from tests.integration.test_nl_actions import (  # noqa: F401  (`prepared` is a fixture)
    CHAT_OWNER,
    Mind,
    Prepared,
    chat_world,
    obligation_rows,
    prepared,
    rec,
    running,
    say,
    seed_invitations,
)

pytestmark = pytest.mark.anyio


def same_words(text: str) -> str:
    return re.sub(r"\b(obl|fact|act|evt)_[0-9a-f]{32}\b", r"\1_ID", text)


def classify(text: str) -> dict[str, Any]:
    if text.startswith("remind me to call the dentist"):
        return rec(
            intent="create_task",
            title="call the dentist",
            when_text="Friday at 10",
            day_text="Friday",
        )
    if text == "mark that as done":
        return rec(intent="complete_task", target_text="that task")
    return rec()


async def test_a_reminder_typed_in_the_cli_does_what_telegram_does(
    prepared: Prepared,  # noqa: F811
) -> None:
    mind = Mind(classify)
    chat = chat_world(prepared, mind)
    world = chat.world
    said = "remind me to call the dentist Friday at 10"
    async with running(world.supervisor):
        (telegram_reply,) = await say(world, said)
    cli = Cli(world)
    try:
        ours = await anyio.to_thread.run_sync(cli.say, said)
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert same_words(ours) == same_words(telegram_reply)
    assert "call the dentist" in ours and "2026-10-30 10:00 CET" in ours
    rows = obligation_rows(world)
    assert len(rows) == 2 and {r[1] for r in rows} == {"active"}  # one per channel
    assert len(mind.of("intent")) == 2 and all(said in p for p in mind.of("intent"))
    await world.close()


async def test_a_cli_request_for_an_effect_prepares_it_and_sends_nothing_to_telegram(
    prepared: Prepared,  # noqa: F811
) -> None:
    """The exact approve line is shown in the terminal only: it is not in the conversation log,
    nothing is sent to the Telegram chat, and only that exact line approves."""
    said = "move my 3pm to 4pm"
    mind = Mind(
        lambda text: (
            rec(intent="calendar_change", old_when_text="3pm", when_text="4pm")
            if text == said
            else rec()
        )
    )
    chat = chat_world(prepared, mind)
    world = chat.world
    cli = Cli(world)
    sent = len(world.replies())
    try:
        reply = await anyio.to_thread.run_sync(cli.say, said)
        match = re.search(r"Approve: (/approve (\S+) (\S+) (\S+))", reply)
        assert match is not None, reply
        action_id, nonce = match.group(2), match.group(4)
        assert world.query("SELECT state FROM actions WHERE action_id = ?", action_id) == [
            ("awaiting_approval",)
        ]
        assert len(world.replies()) == sent and world.fake.violations == []
        stored = world.query("SELECT text FROM conversation_turns WHERE role = 'assistant'")
        assert stored and all(nonce not in str(row[0]) for row in stored)
        from pa.cli.local_channel import LocalOwnerChannel

        channel = LocalOwnerChannel(
            cli.store, CHAT_OWNER, world.vt.clock, RuntimeMode.FIXTURE, control_connection=CONTROL
        )
        # Plain agreement approves nothing; the exact line does.
        assert channel.run("yes do it").category == "ambiguous"
        assert world.query("SELECT state FROM actions WHERE action_id = ?", action_id) == [
            ("awaiting_approval",)
        ]
        assert channel.run(match.group(1)).text.startswith(f"Approved {action_id}")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


async def test_accepting_a_task_by_words_in_the_cli_uses_the_owners_own_tasks(
    prepared: Prepared,  # noqa: F811
) -> None:
    mind = Mind(
        lambda text: (
            rec(intent="decide_task", decision="accept", target_text="that task")
            if text == "accept that task"
            else rec()
        )
    )
    chat = chat_world(prepared, mind)
    world = chat.world
    (task,) = seed_invitations(world, ["Return the drill"])
    cli = Cli(world)
    try:
        reply = await anyio.to_thread.run_sync(cli.say, "accept that task")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert task in reply
    assert obligation_rows(world)[0][1] == "active"
    await world.close()
