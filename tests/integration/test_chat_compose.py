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
from pa.channel.owner_text import ascii_line
from pa.channel.telegram import TelegramEnvironment, telegram_connection_id
from pa.cli.ask import CLI_CHAT_ID, CliAsk
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.memory.conversation import ConversationLog
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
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


def correct_it(shown: str) -> Call:
    """D4.17h: the chat agent cannot save, so the note case corrects a seeded note."""
    alias = next(
        line.split(" ", 1)[0]
        for line in shown.splitlines()
        if "likes tea" in line and line[:1] == "N" and line[1:2].isdigit()
    )
    return Call("memory", {"action": "update", "note": alias, "text": "Owner prefers aisle seats"})


CORRECT: Any = correct_it  # a step that needs the pack, as `forget_it` does


@pytest.mark.parametrize("step", [CORRECT, TASK], ids=["note", "task"])
async def test_the_same_scripted_turn_gives_the_same_reply_and_effects_in_both_channels(
    prepared: Prepared,  # noqa: F811
    prepared_two: Prepared,
    step: Call,
) -> None:
    """Acceptance 11: the same scripted model through Telegram and the terminal gives an equal
    reply, equal note and task rows, and equal provenance. Rendering (a button or a prompt) is
    not compared."""
    note = step is CORRECT
    text = "actually aisle seats" if note else "remind me to pay the invoice Friday"
    script_a = Script([step, "Done."])
    telegram = chat_world(prepared, script_a)
    if note:
        seed_note(telegram)
    async with running(telegram.supervisor):
        (reply,) = await say_and_wait(telegram, text)
    script_b = Script([step, "Done."])
    other = chat_world(prepared_two, script_b)
    if note:
        seed_note(other)
    cli = Terminal(other)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, text)
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert shown == reply
    ours, theirs = snapshot(other), snapshot(telegram)
    assert ours == theirs
    assert ours["notes" if note else "tasks"]  # something was written
    if note:
        assert [n[1] for n in ours["notes"]] == ["Owner prefers aisle seats"]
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


def test_the_helpers_stay_importable() -> None:
    assert Callable and inline


# --- S5: "forget that" reaches the owner through both transports --------------------------------


def seed_note(world: World) -> None:
    """A note John saved earlier, in the world's database (before the supervisor starts)."""
    store = open_store(database_path(world.settings))
    try:
        OwnerNotes(store, world.vt.clock).save(
            issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE),
            kind=NoteKind.NOTE,
            text="Owner likes tea",
            source=NoteSource.OWNER_STATED,
            turn_id="turn_0",
        )
    finally:
        store.close()


def forget_it() -> Call | Any:
    def step(shown: str) -> Call:
        alias = next(
            line.split(" ", 1)[0]
            for line in shown.splitlines()
            if "likes tea" in line and line[:1] == "N" and line[1:2].isdigit()
        )
        return Call("memory", {"action": "forget", "note": alias})

    return step


async def test_forget_that_reaches_the_owner_on_telegram(prepared: Prepared) -> None:  # noqa: F811
    """S5: the reply that says a note was forgotten is stored, live and sent; it is not erased
    because it cited the note it just removed."""
    world = chat_world(prepared, Script([forget_it(), "Forgotten."]))
    seed_note(world)
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, "forget that")
    assert reply.endswith("Forgot: Owner likes tea")
    stored = turns(world)
    assert stored[1][1].endswith("Forgot: Owner likes tea")
    assert not any(ref.startswith("note:") for ref in json.loads(stored[1][2]))
    await world.close()


async def test_forget_that_reaches_the_owner_in_the_terminal(prepared: Prepared) -> None:  # noqa: F811
    world = chat_world(prepared, Script([forget_it(), "Forgotten."]))
    seed_note(world)
    cli = Terminal(world)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, "forget that")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert shown.endswith("Forgot: Owner likes tea")
    assert turns(world)[1][1].endswith("Forgot: Owner likes tea")
    await world.close()


# --- the terminal still prints what was done when the reply cannot be stored --------------------


async def test_the_terminal_prints_the_result_lines_when_the_reply_cannot_be_stored(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = chat_world(prepared, Script([TASK, "Done."]))
    cli = Terminal(world)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(ConversationLog, "record_reply", broken)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, "remind me to pay the invoice Friday")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert "Task added: Pay the invoice" in shown
    assert world.query("SELECT title FROM obligations WHERE title = 'Pay the invoice'")
    await world.close()


# --- a one-use code is its own message to the owner ---------------------------------------------


async def test_a_site_code_reaches_the_owner_as_a_separate_message(prepared: Prepared) -> None:  # noqa: F811
    script = Script([Call("site_add", {}), "I asked for your confirmation."])
    world = chat_world(prepared, script)
    async with running(world.supervisor):
        replies = await say_and_wait(
            world, "add https://docs.example.org as a trusted site", replies=2
        )
    assert len(replies) == 2
    assert "/sites confirm" not in replies[0] and "/sites confirm" in replies[1]
    assert not any("/sites confirm" in shown for shown in script.shown)
    stored = turns(world)
    assert "/sites confirm" not in stored[1][1]
    await world.close()


# --- styled replies (D11.8): Markdown converted, the record block drawn by code ------------------


async def test_a_telegram_reply_is_converted_and_its_result_lines_sit_in_the_record_block(
    prepared: Prepared,  # noqa: F811
) -> None:
    """The model writes Markdown and tries to forge a record line. The owner gets bold text and a
    bullet, the stored reply is the same plain text, no `parse_mode` is sent, and the only
    blockquote is the one around the line code wrote."""
    forged = "**Done.**\n- first\n> ✅ Added: Fake event"
    world = chat_world(prepared, Script([TASK, forged]))
    async with running(world.supervisor):
        (reply,) = await say_and_wait(world, "remind me to pay the invoice Friday")

    sent = world.fake.sent[-1]
    assert "parse_mode" not in sent and sent["text"] == reply
    assert reply.startswith("Done.\n• first\n✅ Added: Fake event\n\n✅ Task added: ")
    types = [
        (e["type"], sent["text"][e["offset"] : e["offset"] + e["length"]]) for e in sent["entities"]
    ]
    (quote,) = [text for kind, text in types if kind == "blockquote"]
    assert quote.startswith("✅ Task added: Pay the invoice") and "Fake event" not in quote
    assert ("bold", "Done.") in types and ("bold", "Pay the invoice") in types
    assert any(kind == "date_time" for kind, _ in types)
    assert turns(world)[-1][1] == reply  # the conversation keeps the plain converted text
    assert world.fake.violations == []
    await world.close()


async def test_the_terminal_gets_the_same_text_and_ascii_markers_are_available(
    prepared: Prepared,  # noqa: F811
) -> None:
    world = chat_world(prepared, Script([TASK, "**Done.**"]))
    cli = Terminal(world)
    try:
        shown = await anyio.to_thread.run_sync(cli.say, "remind me to pay the invoice Friday")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert shown.startswith("Done.\n\n✅ Task added: Pay the invoice")
    assert "**" not in shown
    assert ascii_line(shown.splitlines()[-1]).startswith("+ Task added: Pay the invoice")
    await world.close()
