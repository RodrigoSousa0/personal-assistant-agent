"""D4.17b: the one compose path of the chat agent, through Telegram and the terminal (AD-30).

The world is D4.11's: the production wiring of `pa run` (`_runtime_parts`) over a fake Bot API, a
virtual clock and a seeded calendar, with the chat agent wired in (no `legacy_ask`) and a scripted
model. The Telegram half runs through the real supervisor; the terminal half runs through `CliAsk`
over its own database connection. Everything is synthetic.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import pytest

import pa.ops.runtime as runtime_module
from pa.app import RuntimeSeams, _runtime_parts
from pa.channel.telegram import TelegramEnvironment, telegram_connection_id
from pa.cli.ask import CLI_CHAT_ID, CliAsk
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops.onboarding import find_owner_entity
from pa.ops.runtime import database_path
from tests.integration.chat_support import Call, Script
from tests.integration.telegram_support import BOT_ID, FakeTelegram
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    OWNER,
    QUESTION,
    Prepared,
    prepared,
    running,
    say_and_wait,
    seed_calendar,
    turns,
)
from tests.integration.test_end_to_end import FakeGoogle, World, prepare
from tests.integration.test_run_supervisor import inline

pytestmark = pytest.mark.anyio
CONTROL = telegram_connection_id(BOT_ID)
REMEMBER = Call("memory", {"action": "save", "text": "Owner prefers aisle seats"})
TASK = Call("task_create", {"title": "Pay the invoice", "due": "2026-10-30"})


def chat_world(prepared: Prepared, script: Script, *, minimal: bool = False) -> World:  # noqa: F811
    """The wiring of `pa run` with the chat agent and a scripted model."""
    cfg, vt, secrets = prepared.settings, prepared.vt, prepared.secrets
    seed_calendar(cfg, vt)
    fake = FakeTelegram()
    env = TelegramEnvironment(
        data_dir=cfg.data_dir,
        mode=RuntimeMode.FIXTURE,
        secrets=secrets,
        transport=fake.transport(),
        clock=vt.clock,
        minimal_replies=minimal,
    )
    model = script.model
    parts, close = _runtime_parts(
        cfg,
        OWNER,
        RuntimeSeams(
            secrets=secrets,
            google=FakeGoogle(FakeGmailApi()),
            telegram=env,
            model=lambda: model,
            clock=vt.clock,
        ),
    )
    parts.sleep, parts.blocking, parts.rng = vt.sleep, inline, random.Random(7)  # noqa: S311 - seeded jitter for a test
    parts.poll_gap_s = 1.0
    parts.prepare = None
    return World(vt, secrets, FakeGmailApi(), fake, [], parts, close, cfg)


class Terminal:
    """The John AI side of a world: its own connection to the database and `CliAsk` over the
    same wiring, the way the `john` session builds it."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.store = open_store(database_path(world.settings))
        ask = world.parts.ask
        assert ask is not None
        deps = ask(self.store)
        assert deps is not None and deps.chat_agent is not None
        self.ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        self.ask = CliAsk(
            deps,
            self.ctx,
            world.vt.clock,
            CONTROL,
            db_path=database_path(world.settings),
            per_hour=world.settings.ask_rate_per_hour,
            store=self.store,
            owner_entity=find_owner_entity(self.store, self.ctx) or EntityId("no_owner_entity_yet"),
            language="en",
        )

    def say(self, text: str) -> str:
        return self.ask.answer(text)

    def close(self) -> None:
        self.ask.close()
        self.store.close()


def snapshot(world: World) -> dict[str, Any]:
    """What a turn left behind, without the IDs that differ by transport."""
    notes = world.query("SELECT kind, text, source FROM owner_notes ORDER BY created_at")
    tasks = world.query("SELECT title FROM obligations ORDER BY title")
    rows = world.query(
        "SELECT role, text, cited_json, plan_json FROM conversation_turns ORDER BY seq"
    )
    replies = [r for r in rows if r[0] == "assistant"]
    kinds = sorted(ref.split(":")[0] for ref in json.loads(replies[-1][2]))
    plan = json.loads(replies[-1][3])
    return {
        "notes": notes,
        "tasks": tasks,
        "reply": replies[-1][1],
        "cited_kinds": kinds,
        "outcome": plan["outcome"],
        "model_calls": plan["model_calls"],
        "tools": plan["tools"],
        "alias_names": sorted(plan["aliases"]),
    }


# --- the Telegram path --------------------------------------------------------------------------


async def test_a_telegram_question_is_answered_by_the_chat_agent(prepared: Prepared) -> None:  # noqa: F811
    """The supervisor's ask step runs the agent: one model call, the model's text, the stored
    reply cites what the pack rendered, and nothing violated the fake Bot API."""
    script = Script(["Your meeting is at 14:00."])
    world = chat_world(prepared, script)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, QUESTION)
    assert reply == "Your meeting is at 14:00."
    assert script.calls == 1
    stored = turns(world)
    assert [row[0] for row in stored] == ["owner", "assistant"]
    assert "event:evt_cal_owner_e2e_review_1" in json.loads(stored[1][2])
    assert world.fake.violations == []
    await world.close()


async def test_the_model_sees_the_meeting_in_the_pack_not_in_a_planner_prompt(
    prepared: Prepared,  # noqa: F811
) -> None:
    script = Script(["ok"])
    world = chat_world(prepared, script)
    async with running(world.supervisor):
        await say_and_wait(world, QUESTION)
    shown = script.shown[0]
    assert "Zanzibar review" in shown and "Agenda 2026-10-26..2026-11-01: 2 events" in shown
    assert "You are John AI" in shown  # the template is the instructions
    await world.close()


# --- parity: Telegram, the session and `john ask` -----------------------------------------------


@pytest.fixture
def prepared_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    """A second, separate world: the same turn is run once per channel, each on a fresh one."""
    cfg, vt, secrets, _seams, _lines = prepare(tmp_path / "two", monkeypatch)
    return Prepared(cfg, vt, secrets)


@pytest.mark.parametrize("step", [REMEMBER, TASK], ids=["note", "task"])
async def test_the_same_scripted_turn_gives_the_same_reply_and_effects_in_both_channels(
    prepared: Prepared,  # noqa: F811
    prepared_two: Prepared,
    step: Call,
) -> None:
    """Acceptance 11: the same scripted model through Telegram and the terminal gives an equal
    reply, equal note and task rows, and equal provenance. Rendering (a button or a prompt) is
    not compared."""
    text = "remember that" if step is REMEMBER else "remind me to pay the invoice Friday"
    script_a = Script([step, "Done."])
    telegram = chat_world(prepared, script_a)
    async with running(telegram.supervisor):
        (reply,) = await say_and_wait(telegram, text)
    script_b = Script([step, "Done."])
    other = chat_world(prepared_two, script_b)
    cli = Terminal(other)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, text)
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert shown == reply
    ours, theirs = snapshot(other), snapshot(telegram)
    assert ours == theirs
    assert ours["notes" if step is REMEMBER else "tasks"]  # something was written
    await telegram.close()
    await other.close()


async def test_the_terminal_stores_the_question_first_in_its_own_chat(
    prepared: Prepared,  # noqa: F811
) -> None:
    world = chat_world(prepared, Script(["ok"]))
    cli = Terminal(world)
    try:
        await anyio.to_thread.run_sync(cli.say, QUESTION)
    finally:
        await anyio.to_thread.run_sync(cli.close)
    rows = world.query(
        "SELECT DISTINCT connection_id, resource_id FROM source_events"
        " WHERE provider_id LIKE 'owner_command:chat:%'"
    )
    assert rows == [(str(CONTROL), CLI_CHAT_ID)]
    await world.close()


async def test_a_follow_up_in_the_terminal_replays_the_earlier_turn(
    prepared: Prepared,  # noqa: F811
) -> None:
    """ "3pm" after "what time?" works because the recent chat is in the pack."""
    script = Script(["At what time?", "Booked for 3pm."])
    world = chat_world(prepared, script)
    cli = Terminal(world)
    try:
        await anyio.to_thread.run_sync(cli.say, "add the dentist on Friday")
        await anyio.to_thread.run_sync(cli.say, "3pm")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert "At what time?" in script.shown[1] and "add the dentist on Friday" in script.shown[1]
    await world.close()


# --- the retry rule -----------------------------------------------------------------------------


async def test_a_failure_before_any_model_call_is_retried_once(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `_answer` fix: a question that failed before the model ran is tried again."""
    script = Script(["Your meeting is at 14:00."])
    world = chat_world(prepared, script)
    real = runtime_module.Supervisor._chat_turn  # pyright: ignore[reportPrivateUsage]
    attempts = {"n": 0}

    async def flaky(self: Any, deps: Any, turn: Any, budget: Any) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("the store hiccuped")  # before any model call
        return await real(self, deps, turn, budget)

    monkeypatch.setattr(runtime_module.Supervisor, "_chat_turn", flaky)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, QUESTION, replies=1)
    assert reply == "Your meeting is at 14:00." and attempts["n"] == 2 and script.calls == 1
    await world.close()


async def test_a_failure_after_a_model_call_is_never_retried(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `_answer` fix: once the episode has spent a model call the question is not asked
    again; the owner gets the fixed line and the model is not called a second time."""
    script = Script(["never sent"])
    world = chat_world(prepared, script)

    async def after_a_call(self: Any, deps: Any, turn: Any, budget: Any) -> Any:
        budget.episode = budget.episode.charged(active_ms=10)  # one call was spent
        raise RuntimeError("the store hiccuped after the model")

    monkeypatch.setattr(runtime_module.Supervisor, "_chat_turn", after_a_call)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, QUESTION)
    assert reply == "I could not finish that. Please try again."
    assert script.calls == 0
    await world.close()


async def test_the_fixed_line_follows_the_transport_language(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Added item: a code fallback uses the transport language, English for the rest."""
    world = chat_world(prepared, Script(["never"]))
    world.supervisor.language_for = lambda turn: "pt-PT"

    async def after_a_call(self: Any, deps: Any, turn: Any, budget: Any) -> Any:
        budget.episode = budget.episode.charged(active_ms=10)
        raise RuntimeError("x")

    monkeypatch.setattr(runtime_module.Supervisor, "_chat_turn", after_a_call)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, QUESTION)
    assert reply == "Não consegui terminar isso. Tenta outra vez."
    await world.close()


def test_the_helpers_stay_importable() -> None:
    assert Callable and inline
