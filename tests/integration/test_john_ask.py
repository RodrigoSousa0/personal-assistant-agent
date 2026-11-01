"""D11.2 part 2: free text in the John AI session takes the same ask path as Telegram.

The world is D4.11's own: the production wiring of `pa run` (`_runtime_parts`) over a fake Bot API,
a scripted `FunctionModel` that records every request, a virtual clock and a seeded calendar. The
Telegram half runs through the real supervisor; the John AI half runs through `CliAsk` and the
session, over the same database and the same scripted model. Everything is synthetic.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from pa import app
from pa.agents.ask_text import fixed
from pa.channel.inbound import HELP_TEXT
from pa.channel.nl_actions import NlActions
from pa.channel.telegram import telegram_connection_id
from pa.cli.ask import (
    CLI_CHAT_ID,
    RUNNING_LINE,
    SESSION_BUSY_LINE,
    CliAsk,
    LazyCliAsk,
    model_lock_base,
)
from pa.cli.local_channel import LocalOwnerChannel
from pa.cli.program import ProgramSeams
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.ops.backup import instance_lock
from pa.ops.onboarding import find_owner_entity
from pa.ops.runtime import AskDeps, database_path
from tests.integration.telegram_support import BOT_ID
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    MEETING,
    OWNER,
    QUESTION,
    Models,
    Prepared,
    ask_world,
    prepared,
    running,
    say_and_wait,
)
from tests.integration.test_end_to_end import World
from tests.integration.test_john_cli_session import Script

CONTROL = telegram_connection_id(BOT_ID)
DENTIST = {"items": [{"section": "health", "label": "dentist", "value": "Dr Silva"}]}


class Cli:
    """The John AI side of a world: its own connection to the same database, and the ask path
    `open_world` builds (`CliAsk` behind a `LazyCliAsk`)."""

    def __init__(self, world: World, *, per_hour: int | None = None) -> None:
        self.world = world
        self.store: Store = open_store(database_path(world.settings))
        self.deps: AskDeps = _deps(world, self.store)
        self.ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        self.db = database_path(world.settings)
        self.actions = NlActions(
            self.store,
            world.vt.clock,
            owner_id=OWNER,
            control_connection_id=CONTROL,
            control_chat_id=CLI_CHAT_ID,
            owner_entity=find_owner_entity(self.store, self.ctx) or EntityId("no_owner_entity_yet"),
            minimal=self.deps.minimal_replies,
            channel=TrustedChannel.CLI,
        )
        self.ask = CliAsk(
            self.deps,
            self.ctx,
            world.vt.clock,
            CONTROL,
            db_path=self.db,
            per_hour=per_hour or world.settings.ask_rate_per_hour,
            actions=self.actions,
        )

    def say(self, text: str) -> str:
        return self.ask.answer(text)

    def turns(self) -> list[tuple[Any, ...]]:
        return self.world.query("SELECT role, text FROM conversation_turns ORDER BY seq")

    def close(self) -> None:
        self.ask.close()
        self.store.close()


def _deps(world: World, store: Store) -> AskDeps:
    ask = world.parts.ask
    assert ask is not None
    deps = ask(store)
    assert deps is not None  # the world is paired
    return deps


@pytest.fixture
def cli_of(prepared: Prepared) -> Any:  # noqa: F811  (the fixture of the Ask John AI tests)
    made: list[Cli] = []

    def make(models: Models, *, per_hour: int | None = None, **settings: Any) -> tuple[Cli, World]:
        world = ask_world(prepared, models, **settings)
        cli = Cli(world, per_hour=per_hour)
        made.append(cli)
        return cli, world

    yield make
    for cli in made:
        cli.close()


# --- the same answer as Telegram ---------------------------------------------------------------


@pytest.mark.anyio
async def test_the_cli_gives_the_same_answer_as_telegram_to_the_same_question(
    prepared: Prepared,  # noqa: F811
) -> None:
    """Acceptance (parity, free text): one question, two channels, one answer. The model is the
    same scripted one, the retrieval and the sources are the same, and so is the rendering."""
    models = Models()
    world = ask_world(prepared, models)
    async with running(world.supervisor):
        (telegram_reply,) = await say_and_wait(world, QUESTION)
    cli = Cli(world)
    try:
        cli_reply = await anyio.to_thread.run_sync(cli.say, QUESTION)
    finally:
        await anyio.to_thread.run_sync(cli.close)  # its own loop runs in a thread
    assert cli_reply == telegram_reply
    assert "14:00" in cli_reply and "Sources:" in cli_reply
    assert "event:evt_cal_owner_e2e_review_1" in cli_reply
    await world.close()


@pytest.mark.anyio
async def test_the_fixed_replies_are_the_same_in_both_channels(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models()
    world = ask_world(prepared, models)
    lines = ("thanks", "remind me to call the dentist", "x" * 700)
    async with running(world.supervisor):
        telegram = [(await say_and_wait(world, line))[0] for line in lines]
    cli = Cli(world)
    try:
        ours = [await anyio.to_thread.run_sync(cli.say, line) for line in lines]
    finally:
        await anyio.to_thread.run_sync(cli.close)  # its own loop runs in a thread
    assert ours == telegram
    assert models.kinds().count("ask") == 0  # neither channel called the model for these
    await world.close()


def test_the_cli_enforces_the_hourly_cap_with_the_same_fixed_line(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models, per_hour=2)
    assert "Sources:" in cli.say(QUESTION)
    assert "Sources:" in cli.say("and tomorrow?")
    assert cli.say("and the day after?") == fixed("rate", "en")
    assert models.kinds().count("ask") == 2
    assert len(cli.turns()) == 4  # the refused question was not stored


# --- memory and facts -----------------------------------------------------------------------------


def test_a_follow_up_uses_the_earlier_turns_and_the_turns_are_stored(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    cli.say(QUESTION)
    second = cli.say("and tomorrow?")
    assert "09:30" in second and "event:evt_cal_owner_e2e_sync_1" in second
    prompts = models.of("ask")
    assert QUESTION in prompts[1] and "<recent-turns-data>" in prompts[1]
    assert [role for role, _ in cli.turns()] == ["owner", "assistant", "owner", "assistant"]


def test_a_fact_told_in_the_cli_is_kept_and_answers_a_question_in_a_new_session(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models(profile=lambda prompt: DENTIST)
    cli, world = cli_of(models)
    noted = cli.say("my dentist is Dr Silva")
    assert "remember" in noted and models.kinds().count("ask") == 0
    channel = _channel(cli)
    assert channel.run("/new").text.startswith("Started a new conversation")
    answer = cli.say("who is my dentist?")
    assert "Dr Silva" in answer and "Sources:" in answer
    assert "dentist=Dr Silva" in models.of("ask")[0]
    # The fact rests on the owner's own message, stored on the paired control connection.
    assert world.query(
        "SELECT predicate FROM fact_slots WHERE predicate LIKE 'preference.profile.%'"
    ) == [("preference.profile.health",)]
    assert world.query(
        "SELECT DISTINCT connection_id, resource_id FROM source_events"
        " WHERE provider_id LIKE 'owner_command:chat:%'"
    ) == [(str(CONTROL), CLI_CHAT_ID)]


def test_the_cli_message_qualifies_as_the_owners_own_and_a_source_event_does_not(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """D4.11 review note D9: the profile guard is not weakened. The owner's terminal message is
    a chat message on the control connection; a calendar event or another owner's event is not."""
    models = Models()
    cli, world = cli_of(models)
    cli.say(QUESTION)
    (turn,) = [
        t for t in cli.deps.log.recent(cli.ctx, cli.deps.log.current_session(cli.ctx) or "", 5)
    ]
    assert turn.owner.event_id is not None
    update = cli.deps.profile.record(cli.ctx, turn.owner.event_id, [("health", "dentist", "x")])
    assert update.skipped == 1 and update.facts == ()  # accepted as support; "x" is not in it
    calendar_event = world.query(
        "SELECT event_id FROM source_events WHERE provider_id NOT LIKE 'owner_command:%' LIMIT 1"
    )[0][0]
    with pytest.raises(PaError) as refused:
        cli.deps.profile.record(cli.ctx, calendar_event, [("health", "dentist", "Dr Silva")])
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED


# --- never left for `pa run` ---------------------------------------------------------------------


def test_a_cli_question_is_answered_before_it_is_visible_to_a_running_assistant(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """`pa run`'s ask step answers any stored question without a reply. The CLI composes first
    and stores the question and its reply together, so nothing is left for it to send to the
    Telegram chat."""
    models = Models()
    cli, world = cli_of(models)
    seen: list[int] = []

    def peek() -> None:  # called inside the model call: the question is not stored yet
        seen.append(world.query("SELECT count(*) FROM conversation_turns")[0][0])

    models.on_ask = peek
    cli.say(QUESTION)
    assert seen == [0]
    since = world.vt.clock.now().replace(year=2000)
    assert cli.deps.log.unanswered(cli.ctx, since) == ()


def test_forget_chat_erases_what_the_cli_stored(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models(profile=lambda prompt: DENTIST)
    cli, world = cli_of(models)
    cli.say("my dentist is Dr Silva")
    cli.say(QUESTION)
    assert len(cli.turns()) == 4
    channel = _channel(cli)
    assert "/forget chat confirm" in channel.run("/forget chat").text
    assert len(cli.turns()) == 4  # asking erased nothing
    assert channel.run("/forget chat confirm").text.startswith("Done.")
    assert cli.turns() == []
    assert world.query("SELECT count(*) FROM source_bodies WHERE body LIKE '%Silva%'") == [(0,)]


def test_minimal_replies_apply_to_the_cli_too(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    cli.deps = AskDeps(  # the switch is PA_TELEGRAM_MINIMAL_REPLIES, read once by the wiring
        service=cli.deps.service,
        model=cli.deps.model,
        log=cli.deps.log,
        profile=cli.deps.profile,
        minimal_replies=True,
    )
    cli.ask._deps = cli.deps
    reply = cli.say(QUESTION)
    assert MEETING not in reply and "14:00" in reply
    assert reply.startswith("Sources:")


# --- through the session and the entry ------------------------------------------------------------


def _channel(cli: Cli) -> LocalOwnerChannel:
    from pa.channel.commands import ConversationCommands

    return LocalOwnerChannel(
        cli.store,
        OWNER,
        cli.world.vt.clock,
        RuntimeMode.FIXTURE,
        control_connection=CONTROL,
        conversation=ConversationCommands(cli.deps.log, cli.deps.profile),
        ask=LazyCliAsk(lambda: cli.ask, available=True),
    )


def test_the_entry_answers_free_text_in_the_session_and_greets_with_the_help_text(
    prepared: Prepared,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`john` alone: a greeting gets Telegram's help text, a question the answer with its
    sources, and the identity is the paired owner of the local data directory."""
    models = Models()
    world = ask_world(prepared, models)
    settings = world.settings
    monkeypatch.chdir(Path(settings.data_dir).parent)
    monkeypatch.setenv("PA_MODE", "fixture")
    monkeypatch.setenv("PA_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("PA_RUN_OWNER", str(OWNER))
    closed: list[bool] = []

    async def close() -> None:
        closed.append(True)

    def deps(_s: Any, _o: Any, store: Store, _secrets: Any) -> tuple[AskDeps | None, Any]:
        assert world.parts.ask is not None
        return world.parts.ask(store), close

    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1", "JOHN_CMD_PREFIX": ""},
        read=Script("hello", QUESTION, "/quit"),
        stdin_tty=lambda: False,
        secrets=prepared.secrets,
        clock=world.vt.clock,
        history=False,
        ask_deps=deps,
    )
    with contextlib.redirect_stdout(out):
        assert app.main([], prog="john", seams=seams) == 0
    text = out.getvalue()
    assert HELP_TEXT.split(".")[0] in text  # "Hi, I'm John AI ..."
    assert "It is at 14:00." in text and "Sources:" in text
    assert models.kinds().count("ask") == 1
    assert closed == [True]  # the model client is closed when the session ends


def test_without_a_pairing_free_text_gets_the_help_text_and_no_model(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    unpaired = LocalOwnerChannel(cli.store, OWNER, cli.world.vt.clock, RuntimeMode.FIXTURE)
    assert unpaired.run("what is due?").text == HELP_TEXT
    assert not unpaired.can_ask and models.calls == []


# --- one process runs the model at a time (security review S1) ------------------------------------


def test_while_pa_run_holds_the_instance_lock_no_model_is_called(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    with instance_lock(cli.db):  # what `pa run` holds for as long as it runs
        assert cli.say(QUESTION) == RUNNING_LINE
        assert cli.say("thanks") == "You're welcome."  # fixed replies need no model
        lazy = LazyCliAsk(
            lambda: pytest.fail("built a model client"), available=True, db_path=cli.db
        )
        assert lazy.answer(QUESTION) == RUNNING_LINE
    assert models.calls == [] and cli.turns() == []
    assert "Sources:" in cli.say(QUESTION)  # the lock is gone: the same question is answered


def test_two_sessions_do_not_run_the_model_at_once(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    with instance_lock(model_lock_base(cli.db)):  # another john session is inside its model call
        assert cli.say(QUESTION) == SESSION_BUSY_LINE
    assert models.calls == [] and cli.turns() == []
    assert "Sources:" in cli.say(QUESTION)
    # The lock is held only around the model call, never between questions.
    with instance_lock(model_lock_base(cli.db)):
        pass


# --- nothing is left for Telegram to answer (security review S3) ----------------------------------


def test_a_failing_ask_after_a_refused_fact_leaves_no_unanswered_turn(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's reproduction: the profile refuses the fact, then the ask raises a PaError.
    The stored question gets the fixed reply, and the error still reaches the caller."""
    models = Models(profile=lambda prompt: DENTIST)
    cli, world = cli_of(models)

    def refuse(*_a: object, **_k: object) -> object:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "refused")

    async def broken(*_a: object, **_k: object) -> object:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the model is gone")

    monkeypatch.setattr(cli.deps.profile, "record", refuse)
    monkeypatch.setattr(cli.deps.service, "ask", broken)
    with pytest.raises(PaError):
        cli.say("my dentist is Dr Silva")
    since = world.vt.clock.now().replace(year=2000)
    assert cli.deps.log.unanswered(cli.ctx, since) == ()
    assert [role for role, _ in cli.turns()] == ["owner", "assistant"]
    assert "couldn't answer" in cli.turns()[1][1]


def test_a_crash_before_the_reply_stores_nothing_at_all(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    cli, _ = cli_of(models)

    async def broken(*_a: object, **_k: object) -> object:
        raise RuntimeError("a bug")

    monkeypatch.setattr(cli.deps.service, "ask", broken)
    assert "couldn't answer" in cli.say(QUESTION)  # the fixed reply, no details
    assert cli.turns() == []  # the question was never stored without its reply


def test_the_question_and_its_reply_are_one_transaction(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    cli, _ = cli_of(models)

    def explode(*_a: object, **_k: object) -> object:
        raise RuntimeError("the reply could not be written")

    monkeypatch.setattr(cli.deps.log, "record_exchange", explode)
    assert "couldn't answer" in cli.say(QUESTION)
    assert cli.turns() == []  # neither row exists


def test_a_running_assistant_ignores_questions_from_the_terminal_chat(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """Even a terminal question that was stored without a reply (a crash) is not one `pa run`
    would answer on Telegram: its fresh-question look skips this chat."""
    models = Models()
    cli, world = cli_of(models)
    cli.deps.log.record_owner_message(
        cli.ctx,
        connection_id=str(CONTROL),
        chat_id=CLI_CHAT_ID,
        provider_message_id="cli_orphan",
        text=QUESTION,
    )
    cli.deps.log.record_owner_message(
        cli.ctx,
        connection_id=str(CONTROL),
        chat_id="555000111",
        provider_message_id="900",
        text="and tomorrow?",
    )
    since = world.vt.clock.now().replace(year=2000)
    both = cli.deps.log.unanswered(cli.ctx, since)
    only_telegram = cli.deps.log.unanswered(cli.ctx, since, exclude_chats=(CLI_CHAT_ID,))
    assert [t.text for t in both] == [QUESTION, "and tomorrow?"]
    assert [t.text for t in only_telegram] == ["and tomorrow?"]


@pytest.mark.anyio
async def test_the_supervisor_never_answers_a_terminal_question_on_telegram(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models()
    world = ask_world(prepared, models)
    cli = Cli(world)
    cli.deps.log.record_owner_message(
        cli.ctx,
        connection_id=str(CONTROL),
        chat_id=CLI_CHAT_ID,
        provider_message_id="cli_orphan",
        text=QUESTION,
    )
    async with running(world.supervisor):
        await world.vt.run_for(timedelta(seconds=90))
    assert world.replies() == [] and models.calls == []
    await anyio.to_thread.run_sync(cli.close)
    await world.close()


def test_the_hourly_cap_counts_the_questions_asked_in_telegram_too(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models, per_hour=2)
    for n in (1, 2):
        cli.deps.log.record_owner_message(
            cli.ctx,
            connection_id=str(CONTROL),
            chat_id="555000111",
            provider_message_id=str(n),
            text=f"question {n}",
        )
    assert cli.say(QUESTION) == fixed("rate", "en")
    assert models.calls == []


# --- D4.16: John AI works as a chat, the same in both channels ----------------------------------

GENERAL_ANSWER = {"text": "1 + 1 is 2.", "evidence_ids": [], "kind": "general"}
CALENDAR_MISSING = (
    "Your Google Calendar isn't connected yet. Run `john onboard --flow advanced` to connect it."
)


@pytest.mark.anyio
async def test_a_general_question_gets_the_same_chat_answer_in_both_channels(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models(ask=lambda prompt: GENERAL_ANSWER)
    world = ask_world(prepared, models)
    async with running(world.supervisor):
        (telegram_reply,) = await say_and_wait(world, "whats 1+1?")
    cli = Cli(world)
    try:
        cli_reply = await anyio.to_thread.run_sync(cli.say, "whats 1+1?")
    finally:
        await anyio.to_thread.run_sync(cli.close)  # its own loop runs in a thread
    assert cli_reply == telegram_reply == "1 + 1 is 2."  # no "Sources:" for a chat answer
    assert models.kinds().count("ask") == 2  # one model call in each channel
    await world.close()


@pytest.mark.anyio
async def test_a_meeting_question_with_no_day_gets_the_same_week_answer_in_both_channels(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models()
    world = ask_world(prepared, models)
    async with running(world.supervisor):
        (telegram_reply,) = await say_and_wait(world, "Do I have any meetings?")
    cli = Cli(world)
    try:
        cli_reply = await anyio.to_thread.run_sync(cli.say, "Do I have any meetings?")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert cli_reply == telegram_reply
    assert "Sources:" in cli_reply and "event:evt_cal_owner_e2e_review_1" in cli_reply
    await world.close()


@pytest.mark.anyio
async def test_a_missing_calendar_is_named_the_same_way_in_both_channels_with_no_model_call(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models()
    world = ask_world(prepared, models, seed_events=False)
    async with running(world.supervisor):
        (telegram_reply,) = await say_and_wait(world, "Do I have any meetings?")
    cli = Cli(world)
    try:
        cli_reply = await anyio.to_thread.run_sync(cli.say, "Do I have any meetings?")
    finally:
        await anyio.to_thread.run_sync(cli.close)
    assert cli_reply == telegram_reply == CALENDAR_MISSING
    assert models.kinds().count("ask") == 0
    await world.close()
