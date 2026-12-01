"""D11.2 part 2: free text in the John AI session takes the same ask path as Telegram.

The world is D4.11's own: the production wiring of `john run` (`_runtime_parts`) over a fake Bot
API, a scripted `FunctionModel` that records every request, a virtual clock and a seeded
calendar. The Telegram half runs through the real supervisor; the John AI half runs through
`CliAsk` and the session, over the same database and the same scripted model. Everything is
synthetic.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from pa import app
from pa.agents.chat import fallback
from pa.agents.hosted_wait import FALLBACK_KEY, HostedBuildRefused, HostedWait, WaitReason
from pa.channel.inbound import HELP_TEXT
from pa.channel.telegram import telegram_connection_id
from pa.channel.transport_language import cli_language
from pa.cli.ask import (
    CLI_CHAT_ID,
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
from pa.memory.conversation import MAX_TURN_CHARS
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
    distinct_answers,
    prepared,
    running,
    say_and_wait,
)
from tests.integration.test_end_to_end import World
from tests.integration.test_john_cli_session import Script

CONTROL = telegram_connection_id(BOT_ID)


class Cli:
    """The John AI side of a world: its own connection to the same database, and the ask path
    `open_world` builds (`CliAsk` behind a `LazyCliAsk`)."""

    def __init__(self, world: World, *, per_hour: int | None = None) -> None:
        self.world = world
        self.store: Store = open_store(database_path(world.settings))
        self.deps: AskDeps = _deps(world, self.store)
        self.ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        self.db = database_path(world.settings)
        self.ask = CliAsk(
            self.deps,
            self.ctx,
            world.vt.clock,
            CONTROL,
            db_path=self.db,
            per_hour=per_hour or world.settings.ask_rate_per_hour,
            store=self.store,
            owner_entity=find_owner_entity(self.store, self.ctx) or EntityId("no_owner_entity_yet"),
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
    assert "14:00" in cli_reply
    await world.close()


@pytest.mark.anyio
async def test_the_too_long_reply_is_the_same_in_both_channels(
    prepared: Prepared,  # noqa: F811
) -> None:
    models = Models()
    world = ask_world(prepared, models)
    lines = ("x" * (MAX_TURN_CHARS + 1),)  # the one reply code writes without the model
    async with running(world.supervisor):
        telegram = [(await say_and_wait(world, line))[0] for line in lines]
    cli = Cli(world)
    try:
        ours = [await anyio.to_thread.run_sync(cli.say, line) for line in lines]
    finally:
        await anyio.to_thread.run_sync(cli.close)  # its own loop runs in a thread
    assert ours == telegram
    assert models.kinds().count("ask") == 0  # neither channel called the model for this
    assert ours == [fallback("too_long", "en")]
    await world.close()


def test_the_cli_enforces_the_hourly_cap_with_the_same_fixed_line(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models(ask=distinct_answers())
    cli, _ = cli_of(models, per_hour=2)
    assert "14:00" in cli.say(QUESTION)
    assert "14:00" in cli.say("and tomorrow?")
    assert cli.say("and the day after?") == fallback("rate", "en")
    assert models.kinds().count("ask") == 2
    assert len(cli.turns()) == 4  # the refused question was not stored


# --- memory and facts -----------------------------------------------------------------------------


def test_a_follow_up_uses_the_earlier_turns_and_the_turns_are_stored(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models(ask=distinct_answers())
    cli, _ = cli_of(models)
    cli.say(QUESTION)
    cli.say("and tomorrow?")
    _first, second = models.of("ask")
    assert QUESTION in second  # the earlier turn is in the second turn's context
    assert [role for role, _ in cli.turns()] == ["owner", "assistant", "owner", "assistant"]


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


# --- never left for `john run` --------------------------------------------------------------------


def test_a_cli_question_is_never_one_a_running_assistant_would_answer(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """The CLI stores the question first (the turn needs its ID before the first tool call), so
    while the model works `john run` could see it. Its ask step skips the terminal chat, and the
    stored reply leaves nothing unanswered afterwards."""
    models = Models()
    cli, world = cli_of(models)
    seen: list[tuple[int, int]] = []
    since = world.vt.clock.now().replace(year=2000)

    def peek() -> None:  # called inside the model call: the question is stored, unanswered
        mine = len(cli.deps.log.unanswered(cli.ctx, since))
        theirs = len(cli.deps.log.unanswered(cli.ctx, since, exclude_chats=(CLI_CHAT_ID,)))
        seen.append((mine, theirs))

    models.on_ask = peek
    cli.say(QUESTION)
    assert seen == [(1, 0)]  # stored and unanswered, but not for the supervisor
    assert cli.deps.log.unanswered(cli.ctx, since) == ()


def test_forget_chat_erases_what_the_cli_stored(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, world = cli_of(models)
    cli.say(QUESTION)
    assert len(cli.turns()) == 2
    channel = _channel(cli)
    assert "/forget chat confirm" in channel.run("/forget chat").text
    assert len(cli.turns()) == 2  # asking erased nothing
    assert channel.run("/forget chat confirm").text.startswith("Erased on")
    assert cli.turns() == []
    assert world.query("SELECT count(*) FROM source_bodies WHERE body LIKE '%meeting today%'") == [
        (0,)
    ]


def test_minimal_replies_do_not_apply_to_the_terminal(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """`PA_TELEGRAM_MINIMAL_REPLIES` is a Telegram switch: the terminal shows the reply itself."""
    models = Models()
    cli, _ = cli_of(models)
    cli.deps = dataclasses.replace(cli.deps, minimal_replies=True)
    cli.ask._deps = cli.deps  # pyright: ignore[reportPrivateUsage] - swap the switch the wiring read once
    assert "14:00" in cli.say(QUESTION)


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
    """`john` alone: free text goes to the chat agent (no greeting table), and the identity is
    the paired owner of the local data directory."""
    models = Models(ask=distinct_answers())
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
        env={"NO_COLOR": "1"},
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
    assert "It is at 14:00" in text
    assert models.kinds().count("ask") == 2  # "hello" is a message to the agent, not a table hit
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
    with instance_lock(cli.db):  # what `john run` holds for as long as it runs
        with pytest.raises(PaError, match="not answering"):  # the backstop: typed, no model
            cli.say(QUESTION)
        lazy = LazyCliAsk(
            lambda: pytest.fail("built a model client"), available=True, db_path=cli.db
        )
        with pytest.raises(PaError, match="not answering"):  # no harness, no file: typed refusal
            lazy.answer(QUESTION)
    assert models.calls == [] and cli.turns() == []
    assert "14:00" in cli.say(QUESTION)  # the lock is gone: the same question is answered


def test_two_sessions_do_not_run_the_model_at_once(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    models = Models()
    cli, _ = cli_of(models)
    with instance_lock(model_lock_base(cli.db)):  # another john session is inside its model call
        assert cli.say(QUESTION) == SESSION_BUSY_LINE
    assert models.calls == [] and cli.turns() == []
    assert "14:00" in cli.say(QUESTION)
    # The lock is held only around the model call, never between questions.
    with instance_lock(model_lock_base(cli.db)):
        pass


# --- nothing is left for Telegram to answer (security review S3) ----------------------------------


def test_a_failing_chat_turn_leaves_no_unanswered_turn(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typed failure (the model is gone) still reaches the caller, and the stored question gets
    the fixed reply so `john run` has nothing to answer."""
    models = Models()
    cli, world = cli_of(models)

    async def broken(*_a: object, **_k: object) -> object:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the model is gone")

    monkeypatch.setattr("pa.cli.ask.answer_chat", broken)
    with pytest.raises(PaError):
        cli.say(QUESTION)
    since = world.vt.clock.now().replace(year=2000)
    assert cli.deps.log.unanswered(cli.ctx, since) == ()
    assert [role for role, _ in cli.turns()] == ["owner", "assistant"]
    assert cli.turns()[1][1] == fallback("unreliable", "en")


@pytest.mark.parametrize("reason", list(WaitReason))
def test_a_hosted_wait_in_the_terminal_is_one_sentence_and_the_session_stays_usable(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch, reason: WaitReason
) -> None:
    """D1.7e item 7, the turn half: a wait that escapes the chat agent prints the sentence of its
    reason (the owner's language), no traceback, and the next question is asked normally."""
    models = Models()
    cli, _ = cli_of(models)
    real = app_answer_chat()

    async def wait(*_a: object, **_k: object) -> object:
        raise HostedWait(reason)

    monkeypatch.setattr("pa.cli.ask.answer_chat", wait)
    assert cli.say(QUESTION) == fallback(FALLBACK_KEY[reason], "en")
    assert [role for role, _ in cli.turns()] == ["owner", "assistant"]
    monkeypatch.setattr("pa.cli.ask.answer_chat", real)
    assert "14:00" in cli.say(QUESTION)  # the next question is an ordinary turn


def app_answer_chat() -> Any:
    from pa.cli import ask as cli_ask

    return cli_ask.answer_chat


def test_a_key_that_is_missing_when_the_first_question_builds_the_model_is_one_sentence() -> None:
    """D1.7e item 7, the build half: no key stored (or a Claude model the class does not admit)
    prints a sentence and returns to the prompt; the next question builds again."""
    builds: list[int] = []
    outcomes: list[Any] = [
        HostedBuildRefused(ErrorCategory.PERMISSION_DENIED, "no key", key="hosted_key"),
        HostedBuildRefused(ErrorCategory.INVALID_INPUT, "this Claude model cannot run"),
    ]

    def build() -> Any:
        builds.append(1)
        raise outcomes[len(builds) - 1]

    lazy = LazyCliAsk(build, available=True)
    assert lazy.answer(QUESTION) == fallback("hosted_key", cli_language())
    assert lazy.answer(QUESTION) == "this Claude model cannot run"
    assert builds == [1, 1]  # nothing was kept: each question looks again
    assert lazy.confirm_pending() == []


def test_any_other_build_failure_still_reaches_the_session() -> None:
    def build() -> Any:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the store is gone")

    with pytest.raises(PaError):
        LazyCliAsk(build, available=True).answer(QUESTION)

    # A permission failure of any other kind is not the hosted key's.
    def build_other() -> Any:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the store is read-only")

    with pytest.raises(PaError):
        LazyCliAsk(build_other, available=True).answer(QUESTION)


def test_a_bug_in_the_chat_turn_gives_the_fixed_reply_and_no_details(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    cli, _ = cli_of(models)

    async def broken(*_a: object, **_k: object) -> object:
        raise RuntimeError("a bug")

    monkeypatch.setattr("pa.cli.ask.answer_chat", broken)
    assert cli.say(QUESTION) == fallback("unreliable", "en")
    assert [role for role, _ in cli.turns()] == ["owner", "assistant"]


def test_a_reply_that_cannot_be_stored_still_gives_the_fixed_reply(
    cli_of: Callable[..., tuple[Cli, World]], monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    cli, _ = cli_of(models)

    def explode(*_a: object, **_k: object) -> object:
        raise RuntimeError("the reply could not be written")

    monkeypatch.setattr(cli.deps.log, "record_reply", explode)
    assert cli.say(QUESTION) == fallback("unreliable", "en")
    assert [role for role, _ in cli.turns()] == ["owner"]  # the terminal chat is never replayed


def test_a_running_assistant_ignores_questions_from_the_terminal_chat(
    cli_of: Callable[..., tuple[Cli, World]],
) -> None:
    """Even a terminal question that was stored without a reply (a crash) is not one `john run`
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
    assert cli.say(QUESTION) == fallback("rate", "en")
    assert models.calls == []


# --- H5b D5: a forget in the terminal's chat is recorded like one in Telegram ----------------


def _built_agent_sees(tmp_path: Path, mode: RuntimeMode, secrets: Any, manifest: Any) -> list[Any]:
    """What `store.deletion_manifest` is at the moment the ask builder builds the chat agent."""
    from pa.cli.program import _ask_builder  # pyright: ignore[reportPrivateUsage]
    from pa.core.clock import SystemClock
    from pa.ops.config import Settings

    settings = Settings(_env_file=None, mode=mode, data_dir=tmp_path)  # pyright: ignore[reportCallIssue] - runtime-only argument
    store = open_store(tmp_path / "pa.db")
    seen: list[Any] = []

    def factory(_s: Any, _o: Any, built_on: Store, _secrets: Any) -> tuple[None, Any]:
        seen.append(built_on.deletion_manifest)
        return None, lambda: None

    ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, mode)
    store.deletion_manifest = manifest
    try:
        build = _ask_builder(
            settings,
            OWNER,
            store,
            secrets,
            ctx,
            SystemClock(),
            CONTROL,
            ProgramSeams(ask_deps=factory),
            tmp_path / "pa.db",
        )
        assert build() is None  # the factory built no agent: only the order of events is read
        seen.append(store.deletion_manifest)
    finally:
        store.close()
    return seen


def test_the_ask_builder_attaches_the_deletion_record_before_the_chat_agent_is_built(
    tmp_path: Path,
) -> None:
    """Item 31: `open_world` opens the terminal's store without the record, so a chat forget would
    write no `note_forgotten` line; the builder attaches it first (personal mode, a keyring)."""
    from tests.integration.telegram_support import memory_secrets

    seen = _built_agent_sees(tmp_path, RuntimeMode.PERSONAL, memory_secrets(), None)
    assert seen[0] is not None and seen[1] is seen[0]


def test_without_a_keyring_or_in_fixture_mode_the_builder_attaches_nothing(tmp_path: Path) -> None:
    from tests.integration.telegram_support import memory_secrets

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _built_agent_sees(tmp_path / "a", RuntimeMode.PERSONAL, None, None) == [None, None]
    assert _built_agent_sees(tmp_path / "b", RuntimeMode.FIXTURE, memory_secrets(), None) == [
        None,
        None,
    ]


def test_a_record_that_is_already_attached_is_left_alone(tmp_path: Path) -> None:
    from pa.ops.deletion_manifest import open_deletion_manifest
    from tests.integration.telegram_support import memory_secrets

    secrets = memory_secrets()
    attached = open_deletion_manifest(tmp_path / "other.jsonl", secrets)
    seen = _built_agent_sees(tmp_path, RuntimeMode.PERSONAL, secrets, attached)
    assert seen == [attached, attached]


def test_after_the_ask_builder_ran_the_note_preview_counts_record_lines_not_listed_at_confirm(
    tmp_path: Path,
) -> None:
    """Item 31, last bullet: in a terminal session where the builder attached the record, the
    combined preview counts its lines now instead of saying `listed at confirm`."""
    from datetime import UTC, datetime

    from pa.cli.program import _ask_builder  # pyright: ignore[reportPrivateUsage]
    from pa.core.clock import SystemClock, VirtualClock
    from pa.ops.config import Settings
    from pa.ops.memory_view import MemoryView
    from tests.integration.forget_world import NOTE_N, add_note_sources, build_world
    from tests.integration.telegram_support import memory_secrets

    world = build_world(tmp_path / "w.db")
    add_note_sources(world.store)
    store = world.store
    settings = Settings(_env_file=None, mode=RuntimeMode.PERSONAL, data_dir=tmp_path)  # pyright: ignore[reportCallIssue] - runtime-only argument
    ctx = issue_trusted_context(world.ctx.owner_id, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
    view = MemoryView(store, VirtualClock(datetime(2026, 11, 28, 12, 0, tzinfo=UTC)))
    try:
        before = view.handle(ctx, "forget_sources", NOTE_N).text
        assert "deletion record: listed at confirm" in before
        build = _ask_builder(
            settings,
            world.ctx.owner_id,
            store,
            memory_secrets(),
            ctx,
            SystemClock(),
            CONTROL,
            ProgramSeams(ask_deps=lambda *_a: (None, lambda: None)),
            tmp_path / "w.db",
        )
        assert build() is None
        after = view.handle(ctx, "forget_sources", NOTE_N).text
        assert "listed at confirm" not in after and "deletion record: at least " in after
    finally:
        store.close()
