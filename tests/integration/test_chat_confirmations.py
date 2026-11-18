# ruff: noqa: F811  (a pytest fixture is imported and named again as a test parameter)
"""D4.17d items 1 to 3: a confirmation the chat agent asks for reaches the owner on the transport
they are using (AD-30 5.2), with one token and one dispatch, in the right language.

The Telegram half runs the real supervisor over the production wiring (`_runtime_parts`), a fake
Bot API and a fake calendar handed in through `RuntimeSeams.calendar`. The terminal half runs
`CliAsk` with the `CliConfirmations` the `john` session builds. The model is scripted. Synthetic
data only.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

import pa.ops.runtime as runtime_module
from pa.actions.adapters import FakeCalendar
from pa.app import RuntimeSeams, _runtime_parts
from pa.channel.confirmations import (
    CliConfirmations,
    ConfirmationPort,
    ConfirmationRequest,
    ConfirmationResult,
    ConfirmationStatus,
    calendar_writers,
)
from pa.channel.result_lines import EN_DASH
from pa.channel.telegram import BUTTON_LABELS, TelegramEnvironment, telegram_connection_id
from pa.cli.ask import CliAsk
from pa.connectors.fake_gmail import FakeGmailApi
from pa.core.ids import EntityId
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops.onboarding import find_owner_entity
from pa.ops.runtime import database_path
from tests.integration.chat_support import Call, Script
from tests.integration.d6_support import CALENDAR_CONN
from tests.integration.telegram_support import (
    BOT_ID,
    FakeTelegram,
    callback,
    message,
    update,
    user,
)
from tests.integration.test_ask_john import (  # noqa: F401  (`prepared` is a fixture)
    OWNER,
    Prepared,
    prepared,
    running,
    say_and_wait,
    seed_calendar,
    settle,
)
from tests.integration.test_end_to_end import FakeGoogle, World
from tests.integration.test_run_supervisor import inline

pytestmark = pytest.mark.anyio
CONTROL = telegram_connection_id(BOT_ID)
FRIDAY = "2026-10-30"
ADDED = f"\u2705 Added: Lunch \u00b7 2026-10-30 13:00{EN_DASH}14:00"
# Reading a trusted site's search taints the turn (third-party text may have entered it), so the
# calendar write that follows asks for a tap. Nothing needs to be stored for that.
TAINT = Call("search", {"q": "lunch", "scope": "sites"})
CREATE = Call("calendar_create", {"title": "Lunch", "start": f"{FRIDAY}T13:00"})
ASKED = [TAINT, CREATE, "I asked you to confirm it."]


def confirm_world(
    prepared: Prepared, script: Script, calendar: FakeCalendar | None = None
) -> World:
    """The wiring of `pa run` with the chat agent, a scripted model and the fake calendar."""
    cfg, vt, secrets = prepared.settings, prepared.vt, prepared.secrets
    seed_calendar(cfg, vt)
    fake = FakeTelegram()
    env = TelegramEnvironment(
        data_dir=cfg.data_dir,
        mode=RuntimeMode.FIXTURE,
        secrets=secrets,
        transport=fake.transport(),
        clock=vt.clock,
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
            calendar=FakeCalendar(vt.clock, CALENDAR_CONN) if calendar is None else calendar,
        ),
    )
    parts.sleep, parts.blocking, parts.rng = vt.sleep, inline, random.Random(7)  # noqa: S311 - seeded jitter for a test
    parts.poll_gap_s = 1.0
    parts.prepare = None
    return World(vt, secrets, FakeGmailApi(), fake, [], parts, close, cfg)


def calendar_of(world: World) -> FakeCalendar:
    writers = world.parts.effect_adapters
    adapter = next(iter(writers.values()))
    assert isinstance(adapter, FakeCalendar)
    return adapter


def keyboard(world: World, index: int) -> list[dict[str, str]]:
    return world.fake.sent[index]["reply_markup"]["inline_keyboard"][0]


def data_of(world: World, index: int, symbol: str) -> str:
    return next(b["callback_data"] for b in keyboard(world, index) if b["text"] == symbol)


def tap(world: World, data: str, message_id: int) -> None:
    update_id = 5000 + len(world.fake.pending) + len(world.fake.answers)
    world.fake.pending.append(callback(update_id, data, message_id=message_id))


def token_count(world: World) -> int:
    return int(world.query("SELECT COUNT(*) FROM confirmation_tokens")[0][0])


def states(world: World) -> list[str]:
    return [
        r[0] for r in world.query("SELECT state FROM actions WHERE capability LIKE 'calendar_%'")
    ]


# --- 1. Telegram: the agent's confirmation becomes buttons --------------------------------------


async def test_a_tainted_create_becomes_buttons_then_one_tap_dispatches_once(
    prepared: Prepared,
) -> None:
    """Item 1, Telegram: reply, then a notice with Confirm and Cancel; the tap spends the one
    token, sends the event once and tells the owner the code line. A second tap does nothing."""
    world = confirm_world(prepared, Script(ASKED))
    calendar = calendar_of(world)
    async with running(world.supervisor):
        reply, notice = await say_and_wait(world, "add the lunch Ana proposed", replies=2)
        assert "Needs confirmation" in reply
        assert calendar.creates == 0 and states(world) == ["awaiting_approval"]
        assert [b["text"] for b in keyboard(world, 1)] == [
            BUTTON_LABELS[k] for k in _confirm_cancel()
        ]
        assert token_count(world) == 1  # one token: the agent minted none of its own
        confirm = data_of(world, 1, BUTTON_LABELS[_confirm_cancel()[0]])

        tap(world, confirm, 9002)
        await settle(world, lambda: len(world.replies()) >= 3)
        assert world.replies()[2] == ADDED
        assert calendar.creates == 1 and states(world) == ["confirmed"]

        tap(world, confirm, 9002)  # the same button again
        await settle(world, lambda: len(world.fake.answers) >= 3)
    assert calendar.creates == 1
    assert token_count(world) == 1
    assert [a["text"] for a in world.fake.answers][-1] == "✗"
    assert len(world.replies()) == 3  # no second result line
    assert notice  # the notice carries the preview, not a token
    await world.close()


def _confirm_cancel() -> tuple[Any, Any]:
    from pa.actions.notice_buttons import ButtonKind

    return ButtonKind.CONFIRM, ButtonKind.CANCEL


async def test_a_cancel_tap_sends_nothing(prepared: Prepared) -> None:
    world = confirm_world(prepared, Script(ASKED))
    calendar = calendar_of(world)
    async with running(world.supervisor):
        await say_and_wait(world, "add the lunch Ana proposed", replies=2)
        tap(world, data_of(world, 1, BUTTON_LABELS[_confirm_cancel()[1]]), 9002)
        await settle(world, lambda: len(world.fake.answers) >= 1)
    assert calendar.creates == 0 and states(world) == ["denied"]
    assert len(world.replies()) == 2
    await world.close()


async def test_a_notice_nobody_tapped_is_redacted_by_the_supervisors_outbox_step(
    prepared: Prepared,
) -> None:
    """Item 3: the sweep of ended confirmation notices (D4.17a) runs in the supervisor's outbox
    step after the merge. Without a tap the notice holds a preview and a clear token until it
    expires; the step then drops both."""
    world = confirm_world(prepared, Script(ASKED))
    async with running(world.supervisor):
        await say_and_wait(world, "add the lunch Ana proposed", replies=2)
        held = world.query(
            "SELECT redacted, payload_json IS NOT NULL FROM actions WHERE capability='notify_owner'"
            " AND json_extract(payload_json, '$.arguments.template') = 'confirmation_request'"
        )
        assert held == [(0, 1)]
        await world.vt.run_for(timedelta(minutes=12))
    after = world.query(
        "SELECT redacted, payload_json IS NULL FROM actions WHERE capability='notify_owner'"
        " AND redacted = 1 AND preview IS NULL"
    )
    assert len(after) >= 1
    assert world.query(
        "SELECT COUNT(*) FROM actions WHERE capability='notify_owner' AND redacted = 0"
        " AND payload_json LIKE '%confirmation_request%'"
    ) == [(0,)]
    await world.close()


async def test_a_notice_that_could_not_be_shown_is_told_to_the_owner(
    prepared: Prepared,
) -> None:
    """A request never just disappears: when the button notice cannot be sent, the typed line
    says so (the reply already carries `Needs confirmation`)."""
    world = confirm_world(prepared, Script(ASKED))
    async with running(world.supervisor):
        original = runtime_module.TelegramConfirmations.present

        def refuse(self: Any, request: Any) -> Any:
            from pa.channel.confirmations import ConfirmationResult, ConfirmationStatus

            return ConfirmationResult(
                ConfirmationStatus.NOT_DONE, "\u274c Not done: not sent — nothing changed"
            )

        runtime_module.TelegramConfirmations.present = refuse  # type: ignore[method-assign]
        try:
            replies = await say_and_wait(world, "add the lunch Ana proposed", replies=2)
        finally:
            runtime_module.TelegramConfirmations.present = original  # type: ignore[method-assign]
    assert replies[1] == "\u274c Not done: not sent — nothing changed"
    await world.close()


# --- 2. the transport language reaches the agent ------------------------------------------------


async def test_telegram_language_code_feeds_the_fallback_without_any_override(
    prepared: Prepared,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 2: `from.language_code` of the question, kept by provider message ID, picks the
    language of the fixed line. Nothing sets `Supervisor.language_for` by hand."""
    world = confirm_world(prepared, Script(["never"]))

    async def after_a_call(self: Any, deps: Any, turn: Any, budget: Any) -> Any:
        budget.episode = budget.episode.charged(active_ms=10)  # a model call was spent
        raise RuntimeError("the store hiccuped after the model")

    monkeypatch.setattr(runtime_module.Supervisor, "_chat_turn", after_a_call)
    when = int(world.vt.clock.now().timestamp())
    portuguese = {**user(), "language_code": "pt-PT"}
    world.fake.pending.append(
        update(1, message(1, "What time is my meeting today?", date=when, sender=portuguese))
    )
    async with running(world.supervisor):
        await settle(world, lambda: len(world.replies()) >= 1)
        assert world.replies()[0] == "Não consegui terminar isso. Tenta outra vez."
        world.fake.pending.append(
            update(2, message(2, "What is my next meeting?", date=when, sender=user()))
        )
        await settle(world, lambda: len(world.replies()) >= 2)
    assert world.replies()[1] == "I could not finish that. Please try again."  # no code: English
    await world.close()


# --- 1. the terminal: the same request is a y/N prompt ------------------------------------------


class Terminal:
    """`CliAsk` over the wiring of `pa run`, with the `CliConfirmations` the `john` session
    builds. `answers` are what the owner types at each prompt."""

    def __init__(
        self,
        world: World,
        answers: list[str],
        *,
        interactive: bool = True,
        port: Callable[[], ConfirmationPort | None] | None = None,
    ) -> None:
        self.prompts: list[str] = []
        self.store = open_store(database_path(world.settings))
        ask = world.parts.ask
        assert ask is not None
        deps = ask(self.store)
        assert deps is not None and deps.chat_agent is not None
        self.ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)

        def prompt(text: str) -> str:
            self.prompts.append(text)
            return answers.pop(0)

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
            confirmations=CliConfirmations(
                self.ctx,
                self.store,
                world.vt.clock,
                calendar_writers(deps.chat_agent.calendar),
                prompt=prompt,
                interactive=interactive,
            )
            if port is None
            else port(),
        )

    def close(self) -> None:
        self.ask.close()
        self.store.close()


async def terminal_turn(
    world: World, answers: list[str], **kwargs: Any
) -> tuple[Terminal, str, list[str]]:
    cli = Terminal(world, answers, **kwargs)
    reply = await anyio.to_thread.run_sync(cli.ask.answer, "add the lunch Ana proposed")
    lines = await anyio.to_thread.run_sync(cli.ask.confirm_pending)
    return cli, reply, lines


async def test_in_the_terminal_y_confirms_and_dispatches_once(prepared: Prepared) -> None:
    world = confirm_world(prepared, Script(ASKED))
    cli, reply, lines = await terminal_turn(world, ["y"])
    try:
        assert "Needs confirmation" in reply
        assert lines == [ADDED]
        assert calendar_of(world).creates == 1 and states(world) == ["confirmed"]
        assert token_count(world) == 1
        assert len(cli.prompts) == 1 and "[y/N]" in cli.prompts[0]
        assert cli.ask.confirm_pending() == []  # asked once: nothing is put twice
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


async def test_in_the_terminal_n_declines_and_sends_nothing(prepared: Prepared) -> None:
    world = confirm_world(prepared, Script(ASKED))
    cli, _reply, lines = await terminal_turn(world, ["n"])
    try:
        assert lines == ["\u274c Not done: declined"]
        assert calendar_of(world).creates == 0 and states(world) == ["denied"]
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


async def test_in_the_terminal_without_a_tty_nothing_is_asked(prepared: Prepared) -> None:
    world = confirm_world(prepared, Script(ASKED))
    cli, _reply, lines = await terminal_turn(world, ["y"], interactive=False)
    try:
        assert len(lines) == 1 and lines[0].startswith("\u274c Not done: needs your confirmation")
        assert "`john`" in lines[0]
        assert cli.prompts == [] and calendar_of(world).creates == 0
        assert states(world) == ["awaiting_approval"]
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


def test_the_helpers_stay_importable() -> None:
    assert Callable and Path


# --- D4.20: a task change of a tainted turn waits for the owner's tap -----------------------------

HELD = [TAINT, Call("task_create", {"title": "Book the lunch", "due": FRIDAY}), "Tap to confirm."]
BOOKED = "SELECT COUNT(*) FROM obligations WHERE title = 'Book the lunch'"


def _yes_no() -> tuple[Any, Any]:
    from pa.actions.notice_buttons import ButtonKind

    return ButtonKind.EDIT_YES, ButtonKind.EDIT_NO


async def test_a_held_change_walks_the_supervisor_to_buttons_and_one_tap_makes_it(
    prepared: Prepared,
) -> None:
    """The production path: the tainted turn's held change goes through `Supervisor._show_edits`
    to one notice with Yes and No buttons, on the book `app.py` shares with the tap handler; the
    yes tap makes the change once and a second tap does nothing."""
    world = confirm_world(prepared, Script(HELD))
    yes, no = _yes_no()
    async with running(world.supervisor):
        reply, notice = await say_and_wait(
            world, "remind me to book the lunch Ana proposed", replies=2
        )
        assert "Needs confirmation" in reply
        assert "Book the lunch" in notice
        assert [b["text"] for b in keyboard(world, 1)] == [BUTTON_LABELS[yes], BUTTON_LABELS[no]]
        assert world.query(BOOKED) == [(0,)]  # nothing yet
        data = data_of(world, 1, BUTTON_LABELS[yes])

        tap(world, data, 9002)
        await settle(world, lambda: len(world.replies()) >= 3)
        assert "Book the lunch" in world.replies()[2]
        assert world.query(BOOKED) == [(1,)]

        answered = len(world.fake.answers)
        tap(world, data, 9002)  # the same button again
        await settle(world, lambda: len(world.fake.answers) > answered)
    assert world.query(BOOKED) == [(1,)]
    assert len(world.replies()) == 3  # no second result line
    assert data not in notice  # the notice shows the change, never the code
    await world.close()


async def test_in_the_terminal_y_makes_a_held_change(prepared: Prepared) -> None:
    world = confirm_world(prepared, Script(HELD))
    cli, reply, lines = await terminal_turn(world, ["y"])
    try:
        assert "Needs confirmation" in reply
        assert len(lines) == 1 and "Book the lunch" in lines[0]
        assert world.query(BOOKED) == [(1,)]
        assert cli.ask.confirm_pending() == []  # asked once
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()


class _CalendarOnlyPort:
    """A confirmation port that can put a calendar request but has no y/N prompt for a held
    task or note change."""

    def present(self, request: ConfirmationRequest) -> ConfirmationResult:
        return ConfirmationResult(ConfirmationStatus.DECLINED, "\u274c Not done: declined")


@pytest.mark.parametrize("port", [lambda: None, _CalendarOnlyPort], ids=["no_port", "other_port"])
async def test_in_the_terminal_a_held_change_with_no_prompt_ends_not_done(
    prepared: Prepared, port: Callable[[], ConfirmationPort | None]
) -> None:
    """The reply already said a tap is needed, so the change never just disappears: with no
    y/N prompt to ask on it ends with the typed `Not done` line, and nothing changes."""
    from pa.channel.result_lines import not_done

    world = confirm_world(prepared, Script(HELD))
    cli, reply, lines = await terminal_turn(world, [], port=port)
    try:
        assert "Needs confirmation" in reply
        assert lines == [not_done("source_unavailable", "en")]
        assert world.query(BOOKED) == [(0,)]
        assert cli.ask.confirm_pending() == []
    finally:
        await anyio.to_thread.run_sync(cli.close)
    await world.close()
