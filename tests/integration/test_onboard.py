"""D3.18 acceptance: `john onboard`, the guided and resumable setup, against a fake Bot API, an
in-memory keyring and a scripted console. Everything is synthetic; no test reaches a network, the
Credential Manager or the owner's data directory.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.app import build_parser, main
from pa.channel.telegram import (
    BINDING_KEY,
    TOKEN_KEY,
    TelegramBinding,
    TelegramEnvironment,
    TelegramSettings,
    run_telegram_command,
    telegram_connection_id,
)
from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode
from pa.ops import onboard
from pa.ops.backup import instance_lock
from pa.ops.config import Settings
from pa.ops.onboard import (
    MODE_QUESTION,
    NOT_SET_UP,
    OWNER_QUESTION,
    SOURCES_QUESTION,
    OnboardSeams,
    PlainConsole,
    Section,
    SectionStatus,
    StepState,
    earlier_next_action,
    first_run_gate,
    not_set_up,
    onboarding_status,
    register_section,
    run_onboard,
)
from pa.ops.runtime import database_path
from pa.ops.secrets import SecretStore
from tests.integration.telegram_support import (
    BOT_ID,
    GROUP_ID,
    OTHER_USER_ID,
    TOKEN,
    USER_ID,
    USERNAME,
    FakeTelegram,
    failure,
    memory_secrets,
    message,
    update,
    user,
)
from tests.integration.test_run_supervisor import guard

START = datetime(2026, 10, 28, 9, tzinfo=UTC)
DATE = int(START.timestamp())
BINDING = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID)
ENV_BYTES = b"PA_MODE=personal\nPA_RUN_OWNER=owner_alice\n"
SETUP_LINE = "Setup complete; try /status"


# --- harness ----------------------------------------------------------------------------------


@dataclass
class ScriptedConsole:
    """A `Console` that answers from queues and refuses any prompt nobody scripted."""

    asks: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    confirms: list[bool] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    steps: list[tuple[str, StepState, str]] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    kinds: list[tuple[str, str]] = field(default_factory=list)  # (kind, text) of every `say`
    countdowns: list[int] = field(default_factory=list)
    on_ask: Callable[[str], None] | None = None  # a test's hook: the world reacts to a question
    sources: list[bool] = field(default_factory=list)  # "Connect Gmail and Google Calendar now?"
    travel: list[bool] = field(default_factory=list)  # consent, env line, workflow approval
    in_travel: bool = False
    # D11.7d: each has its own queue like sources and travel; unscripted, the optional step is
    # declined (WhatsApp, web search), skipped (a web site address) or leaves no chat out.
    whatsapp: list[bool] = field(default_factory=list)  # "Connect WhatsApp now?"
    exclude: list[str] = field(default_factory=list)  # "Chats to leave out, for example 1 3"
    sites: list[str] = field(default_factory=list)  # "Add a web site ..." answers
    site_yes: list[bool] = field(default_factory=list)  # "Let John AI read pages under ...?"
    search: list[bool] = field(default_factory=list)  # "Turn on web search? ..."
    claude: list[bool] = field(default_factory=list)  # "Send John AI's prompts to the Claude API?"

    def say(self, text: str, *, kind: str = "text") -> None:
        self.kinds.append((kind, text))
        self.lines.append(text)

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        self.prompts.append(prompt)
        if self.on_ask is not None:
            self.on_ask(prompt)
        if prompt.startswith("Add a web site") or prompt.startswith("Add another web site"):
            return self.sites.pop(0) if self.sites else ""
        if prompt == onboard.EXCLUDE_QUESTION:
            return self.exclude.pop(0) if self.exclude else ""
        if prompt == "Home airport" and not self.asks:
            return default or "BRU"  # the travel section (D6.8): an older test does not care
        assert self.asks, f"unexpected prompt: {prompt}"
        return self.asks.pop(0) or (default or "")

    def ask_secret(self, prompt: str) -> str:
        self.prompts.append(prompt)
        assert self.secrets, f"unexpected hidden prompt: {prompt}"
        return self.secrets.pop(0)  # never recorded: a secret is not output

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self.prompts.append(prompt)
        # The travel section (D6.8) has its own queue, so an older test that scripted the
        # confirmations of another section is not shifted by it; unscripted, it answers no.
        if prompt.startswith("Let John AI read flight prices"):
            answer = self.travel.pop(0) if self.travel else False
            self.in_travel = answer
            return answer
        if self.in_travel and (
            prompt.startswith("Add this line to") or prompt.startswith("Approve the flight")
        ):
            return self.travel.pop(0) if self.travel else False
        if prompt == onboard.WHATSAPP_QUESTION:
            return self.whatsapp.pop(0) if self.whatsapp else False
        if prompt.startswith("Let John AI read pages under"):
            return self.site_yes.pop(0) if self.site_yes else True
        if prompt == onboard.SEARCH_QUESTION:
            return self.search.pop(0) if self.search else False
        if prompt == onboard.CLAUDE_QUESTION:
            return self.claude.pop(0) if self.claude else False  # D1.7c: unscripted, a no
        if prompt == SOURCES_QUESTION:
            # Sources (D11.7c) has its own queue, like the travel section: unscripted, a no.
            return self.sources.pop(0) if self.sources else False
        assert self.confirms, f"unexpected question: {prompt}"
        return self.confirms.pop(0)

    def step(self, name: str, state: StepState, detail: str = "") -> None:
        self.steps.append((name, state, detail))
        self.lines.append(f"{state.value} {name}: {detail}")

    def countdown(self, label: str, remaining_s: int) -> None:
        self.countdowns.append(remaining_s)
        self.lines.append(f"{label}: {remaining_s}s")

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def states(self, name: str) -> list[StepState]:
        return [state for step_name, state, _ in self.steps if step_name == name]

    def code(self) -> str | None:
        found = re.search(r"\?start=([A-Z2-9]{8})", self.text)
        return found.group(1) if found else None


@dataclass
class World:
    tmp: Path
    fake: FakeTelegram
    secrets: SecretStore
    clock: VirtualClock
    console: ScriptedConsole
    mode: RuntimeMode
    encrypted: bool = True
    # What the "owner" sends once the pairing code is on screen: code -> updates to deliver.
    deliver: Callable[[str], list[dict[str, Any]]] | None = None
    delivered: bool = False
    ollama: str = "up"  # up, down or no_model

    def __post_init__(self) -> None:
        self.fake.on_poll = self._on_poll

    def _on_poll(self, fake: FakeTelegram) -> None:
        # A real long poll takes time; without this a pairing that never arrives would loop
        # forever on a clock that stands still instead of failing the test.
        self.clock.advance(timedelta(seconds=1))
        code = self.console.code()
        if code is not None and self.deliver is not None and not self.delivered:
            self.delivered = True
            fake.pending.extend(self.deliver(code))

    @property
    def env_path(self) -> Path:
        return self.tmp / ".env"

    @property
    def data_dir(self) -> Path:
        return self.tmp / "data"

    def settings(self, path: Path) -> Settings:
        return Settings(_env_file=path, data_dir=self.data_dir)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument

    def ollama_transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if self.ollama == "down":
                raise httpx.ConnectError("connection refused")
            if request.url.path == "/api/version":
                return httpx.Response(200, json={"version": "0.40.0"})
            if request.url.path == "/api/show":
                if self.ollama == "no_model":
                    return httpx.Response(404, json={"error": "model not found"})
                return httpx.Response(
                    200, json={"parameters": "num_ctx 8192", "capabilities": ["tools"]}
                )
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    def seams(self) -> OnboardSeams:
        return OnboardSeams(
            secrets=self.secrets,
            guard=guard(self.tmp, encrypted=self.encrypted),
            clock=self.clock,
            transport=self.fake.transport(),
            env_path=self.env_path,
            settings_factory=self.settings,
            os_user=lambda: "Alice Example",
            ollama_transport=self.ollama_transport(),
        )

    def run(
        self,
        section: str | None = None,
        *,
        non_interactive: bool = False,
        flow: str | None = None,
    ) -> int:
        return run_onboard(
            section,
            non_interactive=non_interactive,
            console=self.console,
            seams=self.seams(),
            flow=flow,
        )

    def status(self, *, advanced: bool = False) -> list[SectionStatus]:
        return onboarding_status(
            self.settings(self.env_path),
            env_path=self.env_path,
            secrets=self.secrets,
            guard=guard(self.tmp, encrypted=self.encrypted),
            ollama_transport=self.ollama_transport(),
            advanced=advanced,
        )

    @property
    def db(self) -> Path:
        return database_path(self.settings(self.env_path))

    def new_console(self, **fields: Any) -> ScriptedConsole:
        self.console = ScriptedConsole(**fields)
        self.delivered = False
        return self.console


def owner_sends_start(code: str) -> list[dict[str, Any]]:
    """What Telegram delivers when the owner taps the deep link."""
    return [update(1, message(10, f"/start {code}", date=DATE))]


def make_world(
    tmp_path: Path, *, mode: RuntimeMode = RuntimeMode.PERSONAL, **console_fields: Any
) -> World:
    clock = VirtualClock(START)
    world = World(
        tmp=tmp_path,
        fake=FakeTelegram(),
        secrets=memory_secrets(),
        clock=clock,
        console=ScriptedConsole(**console_fields),
        mode=mode,
        deliver=owner_sends_start,
    )
    return world


def fresh_answers() -> dict[str, Any]:
    return {"asks": ["owner_alice"], "secrets": [TOKEN]}


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path, **fresh_answers())


def everything_under(folder: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file())


def sent_texts(fake: FakeTelegram) -> list[str]:
    return [str(body["text"]) for body in fake.sent]


def next_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Next:")]


# --- 1. the whole path from nothing -----------------------------------------------------------


def test_one_run_from_nothing_pairs_connects_and_says_hello(world: World) -> None:
    code = world.run()

    assert code == 0, world.console.text
    assert world.env_path.read_bytes() == ENV_BYTES  # no BOM, only the two keys, LF
    assert world.db.is_file()
    assert world.secrets.get(TOKEN_KEY) == TOKEN
    assert world.fake.count("deleteWebhook") == 1
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING
    assert sent_texts(world.fake) == [SETUP_LINE]  # exactly one, to the paired chat only
    assert world.fake.violations == []
    assert world.console.countdowns, "the owner saw a countdown"
    assert f"https://t.me/{USERNAME}?start={world.console.code()}" in world.console.text
    assert world.console.states("telegram: connection") == [StepState.DONE]
    assert world.fake.methods() <= {"getMe", "getUpdates", "sendMessage", "deleteWebhook"}
    assert all(state is not StepState.FAILED for _, state, _ in world.console.steps)
    assert str(USER_ID) not in world.console.text  # the account is shown masked only
    assert all(s.done for s in world.status() if s.required)


def test_the_setup_message_goes_through_the_outbox_and_is_receipted(world: World) -> None:
    from contextlib import closing

    from pa.db.store import open_store

    assert world.run() == 0

    with closing(open_store(world.db)) as store, store.db.reader() as conn:
        actions = conn.execute("SELECT capability, state FROM actions").fetchall()
        attempts = conn.execute("SELECT COUNT(*) FROM dispatch_attempts").fetchone()[0]
        receipts = conn.execute("SELECT COUNT(*) FROM action_receipts").fetchone()[0]
    assert [tuple(row) for row in actions] == [("notify_owner", "confirmed")]
    assert attempts == 1 and receipts == 1


def test_the_pair_command_text_also_works(world: World) -> None:
    world.deliver = lambda code: [update(1, message(10, f"/pair {code}", date=DATE))]

    assert world.run() == 0, world.console.text
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING


# --- 2. a second run does nothing new ---------------------------------------------------------


def test_running_again_skips_every_step_and_changes_nothing(world: World) -> None:
    assert world.run() == 0
    env_before, db_before = world.env_path.read_bytes(), world.db.read_bytes()
    calls_before = len(world.fake.calls)
    again = world.new_console()

    assert world.run() == 0, again.text

    already = {name for name, state, _ in again.steps if state is StepState.ALREADY}
    assert already == {"settings", "instance", "telegram"}
    # The checks ask the machine every time; a run that just asked says so instead of claiming
    # they were "already done". The model check is not in the quickstart flow (S9).
    assert again.states("doctor") == [StepState.DONE]
    assert again.states("model") == [StepState.DONE]  # D11.7c: the quickstart checks it
    # A row inside a step ("skills: by you  none installed") is a dash, not a skipped step.
    assert not any(state is StepState.SKIPPED and ":" not in name for name, state, _ in again.steps)
    assert again.states("next") == [StepState.START, StepState.DONE]  # the summary always shows
    assert world.env_path.read_bytes() == env_before
    assert world.db.read_bytes() == db_before
    assert len(world.fake.calls) == calls_before  # not even a getMe: nothing new to do
    assert sent_texts(world.fake) == [SETUP_LINE]
    # The optional accounts are still not connected, so both offers are made again.
    assert again.prompts == [SOURCES_QUESTION, onboard.WHATSAPP_QUESTION]


def test_the_telegram_section_alone_reports_each_inner_step_as_already_done(world: World) -> None:
    assert world.run() == 0
    again = world.new_console()

    assert world.run("telegram") == 0, again.text

    for name in ("token", "pairing", "connection", "setup message"):
        assert again.states(f"telegram: {name}") == [StepState.ALREADY], name
    assert sent_texts(world.fake) == [SETUP_LINE]  # never a second hello
    assert world.fake.count("sendMessage") == 1
    assert again.prompts == []


# --- 3. resume --------------------------------------------------------------------------------


def test_killed_right_after_the_token_step_the_next_run_continues_at_pairing(world: World) -> None:
    def killed(fake: FakeTelegram) -> None:
        if world.console.code() is not None:  # the pairing wait has begun
            raise KeyboardInterrupt

    world.fake.on_poll = killed

    first = world.run()

    assert first == 130 and "Nothing is half-written" in world.console.text
    assert world.secrets.get(TOKEN_KEY) == TOKEN and world.secrets.get(BINDING_KEY) is None
    world.fake.on_poll = world._on_poll
    resumed = world.new_console()  # no asks and no secrets: nothing may be asked again

    assert world.run() == 0, resumed.text

    assert resumed.states("settings") == [StepState.ALREADY]
    assert resumed.states("instance") == [StepState.ALREADY]
    assert resumed.states("telegram: token") == [StepState.ALREADY]
    assert resumed.states("telegram: pairing")[-1] is StepState.DONE
    assert resumed.prompts == [SOURCES_QUESTION, onboard.WHATSAPP_QUESTION]  # nothing else
    assert sent_texts(world.fake) == [SETUP_LINE]


def test_an_expired_code_stops_with_one_next_action_and_the_next_run_resumes(world: World) -> None:
    world.deliver = None  # nobody answers

    def lapse(fake: FakeTelegram) -> None:
        if world.console.code() is not None:
            world.clock.advance(timedelta(minutes=6))

    world.fake.on_poll = lapse

    assert world.run() == 1

    text = world.console.text
    assert "expired" in text and "not a different bot" in text
    assert next_lines(text) == ["Next: john onboard telegram"]
    assert world.secrets.get(BINDING_KEY) is None
    world.fake.on_poll = world._on_poll
    # six minutes later: the owner's message is dated now, not at the first session's time
    world.deliver = lambda code: [
        update(1, message(10, f"/start {code}", date=int(world.clock.now().timestamp())))
    ]
    resumed = world.new_console()
    assert world.run() == 0, resumed.text


# --- 4. a bad token ---------------------------------------------------------------------------


def test_a_revoked_token_is_named_as_such_and_asked_for_again(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN, TOKEN])
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]

    assert world.run() == 0, world.console.text

    assert "revoked or mistyped" in world.console.text and "Try 1 of 3" in world.console.text
    assert world.secrets.get(TOKEN_KEY) == TOKEN


def test_the_third_wrong_token_ends_the_run_and_stores_nothing(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN] * 3)
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")] * 3

    assert world.run() == 1

    assert world.console.text.count("revoked or mistyped") == 3
    assert "Try 3 of 3" in world.console.text
    assert "Three tokens in a row were rejected" in world.console.text
    assert world.secrets.get(TOKEN_KEY) is None
    assert next_lines(world.console.text) == [
        "Next: get a fresh token from @BotFather, then run john onboard telegram"
    ]
    assert world.fake.count("deleteWebhook") == 0


def test_a_malformed_token_is_refused_before_any_network_call(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=["not-a-token", "12345", TOKEN])

    assert world.run() == 0

    assert world.console.text.count("does not look like a bot token") == 2
    assert world.fake.count("getMe") == 1  # only the well-formed one was sent
    assert "not-a-token" not in world.console.text


def test_a_stored_token_that_stopped_working_is_offered_for_replacement(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN], confirms=[True])
    world.secrets.set(TOKEN_KEY, TOKEN)  # the fake rejects its first getMe, as a revoked one
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]

    assert world.run() == 0, world.console.text

    assert "revoked or replaced" in world.console.text
    assert world.console.prompts.count("Replace it with a new token?") == 1
    assert world.console.secrets == []  # the new token was asked for and consumed
    assert world.secrets.get(TOKEN_KEY) == TOKEN


def test_a_network_failure_is_not_blamed_on_the_token(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    world.fake.script["getMe"] = [lambda _r: httpx.Response(502)]

    assert world.run() == 1

    assert "could not reach Telegram" in world.console.text
    assert "revoked" not in world.console.text
    assert world.secrets.get(TOKEN_KEY) is None


# --- 4b. a token that is already stored is checked with getMe, never trusted ------------------


class CountingBackend:
    """An in-memory keyring that remembers every write, so a test can tell "kept" from
    "rewritten with the same value"."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.writes: list[str] = []

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.writes.append(username)
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.values.pop((service, username), None)


def world_with_stored_token(tmp_path: Path, **console_fields: Any) -> tuple[World, CountingBackend]:
    """Settings and the instance exist and the keyring already holds a token (the owner stored
    a fresh one after revoking the old one); nothing is paired yet."""
    backend = CountingBackend()
    world = make_world(tmp_path, asks=["owner_alice"])
    world.secrets = SecretStore(backend)
    assert world.run("settings") == 0 and world.run("instance") == 0
    backend.values[("personal-assistant-agent", TOKEN_KEY)] = TOKEN
    backend.writes.clear()
    world.new_console(**console_fields)
    return world, backend


def test_a_stored_token_is_validated_with_getme_and_kept_without_asking(tmp_path: Path) -> None:
    world, backend = world_with_stored_token(tmp_path)  # no secret is scripted: asking fails

    assert world.run("telegram") == 0, world.console.text

    assert world.fake.count("getMe") == 1  # validated against Telegram, not assumed
    assert world.console.states("telegram: token") == [StepState.ALREADY]
    assert f"@{USERNAME} answers" in world.console.text
    assert TOKEN_KEY not in backend.writes  # kept, not rewritten
    assert world.console.prompts == []
    assert world.secrets.get(TOKEN_KEY) == TOKEN
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING


def test_a_stored_token_that_telegram_rejects_is_replaced_after_the_owner_agrees(
    tmp_path: Path,
) -> None:
    world, backend = world_with_stored_token(tmp_path, secrets=[TOKEN], confirms=[True])
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]  # the old, revoked one

    assert world.run("telegram") == 0, world.console.text

    assert world.fake.count("getMe") == 2  # the stored token, then the new one
    assert world.console.prompts == ["Replace it with a new token?", "Bot token"]
    assert backend.writes.count(TOKEN_KEY) == 1  # replaced exactly once
    assert "revoked or replaced" in world.console.text


def test_declining_the_replacement_keeps_the_stored_token_and_names_the_one_action(
    tmp_path: Path,
) -> None:
    world, backend = world_with_stored_token(tmp_path, confirms=[False])
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]

    assert world.run("telegram") == 1

    assert next_lines(world.console.text) == ["Next: john onboard telegram"]
    assert backend.writes == [] and world.secrets.get(TOKEN_KEY) == TOKEN  # nothing deleted
    assert world.fake.count("deleteWebhook") == 0 and world.fake.count("sendMessage") == 0


def test_a_rejected_stored_token_never_prompts_when_non_interactive(tmp_path: Path) -> None:
    world, backend = world_with_stored_token(tmp_path)
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]

    assert world.run("telegram", non_interactive=True) == 1

    assert world.console.prompts == [] and backend.writes == []
    assert next_lines(world.console.text) == ["Next: john onboard telegram"]


def test_a_malformed_stored_value_is_treated_as_rejected_without_a_network_call(
    tmp_path: Path,
) -> None:
    world, backend = world_with_stored_token(tmp_path, secrets=[TOKEN], confirms=[True])
    backend.values[("personal-assistant-agent", TOKEN_KEY)] = "garbage"

    assert world.run("telegram") == 0, world.console.text

    assert world.fake.count("getMe") == 1  # only the new, well-formed token went out
    assert "garbage" not in world.console.text
    assert world.secrets.get(TOKEN_KEY) == TOKEN


def test_a_stored_token_is_not_blamed_when_telegram_cannot_be_reached(tmp_path: Path) -> None:
    world, backend = world_with_stored_token(tmp_path)
    world.fake.script["getMe"] = [lambda _r: httpx.Response(502)]

    assert world.run("telegram") == 1

    assert "could not reach Telegram" in world.console.text
    assert "revoked" not in world.console.text and "Replace it" not in world.console.prompts
    assert backend.writes == [] and world.secrets.get(TOKEN_KEY) == TOKEN


def test_a_stored_token_for_a_different_bot_replaces_the_old_pairing(tmp_path: Path) -> None:
    world, _ = world_with_stored_token(tmp_path)
    old = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID + 7)
    world.secrets.set(BINDING_KEY, old.to_json())

    assert world.run("telegram") == 0, world.console.text

    assert "belongs to another bot" in world.console.text
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING
    assert world.fake.count("sendMessage") == 1  # the new pairing gets its own hello


def test_the_stored_token_never_appears_when_it_is_validated_or_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(0)
    world, _ = world_with_stored_token(tmp_path, secrets=[TOKEN], confirms=[True])
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]

    assert world.run("telegram") == 0

    captured = capsys.readouterr()
    secret_part = TOKEN.split(":", 1)[1]
    for haystack in (world.console.text, captured.out, captured.err, caplog.text):
        assert TOKEN not in haystack and secret_part not in haystack
    assert secret_part.encode() not in everything_under(tmp_path)


# --- 5. the webhook ---------------------------------------------------------------------------


def test_a_set_webhook_is_removed_and_said_so(world: World) -> None:
    world.fake.script["getUpdates"] = [lambda _r: failure(409, "Conflict: webhook is active")]

    assert world.run() == 0, world.console.text

    assert world.fake.count("deleteWebhook") == 1
    assert "A webhook would have blocked John AI from reading your messages" in world.console.text


def test_another_program_polling_the_bot_stops_the_setup(world: World) -> None:
    conflict = lambda _r: failure(409, "Conflict: terminated by other getUpdates")  # noqa: E731
    world.fake.script["getUpdates"] = [conflict, conflict]

    assert world.run() == 1

    assert "another program is polling this bot" in world.console.text
    assert world.secrets.get(BINDING_KEY) is None


# --- 6. pairing refusals each get a plain hint ------------------------------------------------


def test_a_group_chat_start_does_not_pair_and_says_why(world: World) -> None:
    world.deliver = lambda code: [
        update(
            1,
            message(
                10,
                f"/start {code}",
                date=DATE,
                chat_id=GROUP_ID,
                chat_type="supergroup",
                sender=user(USER_ID),
            ),
        )
    ]

    assert world.run() == 1

    assert world.secrets.get(BINDING_KEY) is None
    assert "group or channel" in world.console.text
    assert next_lines(world.console.text) == ["Next: john onboard telegram"]


def test_another_account_guessing_does_not_pair_and_the_owner_still_can(world: World) -> None:
    world.deliver = lambda code: [
        update(
            1,
            message(
                10, "/start AAAA2222", date=DATE, sender=user(OTHER_USER_ID), chat_id=OTHER_USER_ID
            ),
        ),
        update(
            2, message(11, "hello", date=DATE, sender=user(OTHER_USER_ID), chat_id=OTHER_USER_ID)
        ),
        update(3, message(12, f"/start {code}", date=DATE)),
    ]

    assert world.run() == 0, world.console.text

    assert "does not match" in world.console.text
    binding = TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "")
    assert binding.user_id == USER_ID  # the account that sent the code, by numeric ID


def test_opening_the_bot_without_the_link_hints_and_costs_no_attempt(world: World) -> None:
    world.deliver = lambda code: [
        update(1, message(10, "/start", date=DATE)),
        update(2, message(11, f"/start {code}", date=DATE)),
    ]

    assert world.run() == 0, world.console.text
    assert "without the code" in world.console.text


def test_a_forwarded_start_does_not_pair(world: World) -> None:
    world.deliver = lambda code: [
        update(1, message(10, f"/start {code}", date=DATE, forward_origin={"type": "user"}))
    ]

    assert world.run() == 1

    assert world.secrets.get(BINDING_KEY) is None
    assert "forwarded" in world.console.text


def test_a_pairing_for_another_bot_is_replaced_not_reused(world: World) -> None:
    other = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID + 1)
    world.secrets.set(BINDING_KEY, other.to_json())

    assert world.run() == 0, world.console.text

    assert "belongs to another bot" in world.console.text
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING


# --- 7. the token never leaks -----------------------------------------------------------------


def test_the_token_is_in_no_output_log_or_file(
    world: World,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(0)  # every level, every logger

    assert world.run() == 0
    assert world.run("telegram") == 0  # and again, through the already-done paths
    status_out: list[str] = []
    env = TelegramEnvironment(
        data_dir=world.data_dir,
        mode=RuntimeMode.PERSONAL,
        secrets=world.secrets,
        transport=world.fake.transport(),
        clock=world.clock,
    )
    run_telegram_command(
        argparse.Namespace(telegram_command="status", db=world.db), status_out.append, env
    )

    secret_part = TOKEN.split(":", 1)[1]
    captured = capsys.readouterr()
    for haystack in (world.console.text, captured.out, captured.err, caplog.text, *status_out):
        assert TOKEN not in haystack and secret_part not in haystack
    on_disk = everything_under(tmp_path)
    assert TOKEN.encode() not in on_disk and secret_part.encode() not in on_disk
    assert world.secrets.get(TOKEN_KEY) == TOKEN  # the keyring is the only place it lives
    assert on_disk, "the scan looked at real files"


def test_the_leak_scan_would_catch_a_token_written_to_disk(tmp_path: Path) -> None:
    (tmp_path / "leak.txt").write_text(f"token={TOKEN}", encoding="utf-8")

    assert TOKEN.encode() in everything_under(tmp_path)


def test_the_token_is_read_only_through_the_hidden_prompt(world: World) -> None:
    assert world.run() == 0

    assert "Bot token" in world.console.prompts
    assert world.console.asks == [] and world.console.secrets == []  # all consumed
    assert not any("Bot token" in p for p in world.console.prompts if p not in {"Bot token"})


# --- 8. settings: the .env file ---------------------------------------------------------------


def test_the_dotenv_loader_tolerates_a_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_bytes(b"\xef\xbb\xbfPA_MODE=personal\r\nPA_RUN_OWNER=owner_bom\r\n")

    settings = Settings(_env_file=path)  # pyright: ignore[reportCallIssue] - runtime-only argument

    assert settings.mode is RuntimeMode.PERSONAL and settings.run_owner == "owner_bom"


def test_a_utf16_dotenv_is_reported_with_one_fix_instead_of_a_traceback(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    original = "PA_MODE=personal PA_RUN_OWNER=owner_x".encode("utf-16")  # as PowerShell's >
    world.env_path.write_bytes(original)

    assert world.run() == 1

    assert "not UTF-8 text" in world.console.text
    assert next_lines(world.console.text) == [
        "Next: rename it to .env.old, then run john onboard settings"
    ]
    assert world.env_path.read_bytes() == original and world.console.prompts == []


def test_the_telegram_settings_loader_tolerates_a_utf8_bom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PA_TELEGRAM_MINIMAL_REPLIES", raising=False)
    (tmp_path / ".env").write_bytes(b"\xef\xbb\xbfPA_TELEGRAM_MINIMAL_REPLIES=true\n")

    assert TelegramSettings().telegram_minimal_replies is True


def test_an_existing_dotenv_is_never_overwritten_and_its_secret_looking_keys_are_flagged(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    original = (
        b"\xef\xbb\xbfPA_MODE=fixture\r\nPA_RUN_OWNER=owner_hand\r\nPA_OLLAMA_URL=http://127.0.0.1:11434\r\n"
        b"PA_SOME_TOKEN=hunter2hunter2\r\n"
    )
    world.env_path.write_bytes(original)

    assert world.run("settings") == 0, world.console.text

    assert world.env_path.read_bytes() == original
    text = world.console.text
    assert "PA_MODE=fixture" in text and "PA_RUN_OWNER=owner_hand" in text
    assert "PA_OLLAMA_URL" in text and "http://127.0.0.1" not in text  # names only
    assert "hunter2" not in text and "looks like a secret" in text
    assert world.console.prompts == []


def test_an_invalid_owner_is_asked_again_with_the_rule(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["Bad Owner!", "x", "owner_ok"])

    assert world.run("settings") == 0

    assert world.console.text.count("lower-case letters, digits and underscores") >= 2
    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"PA_MODE=personal\nPA_RUN_OWNER=owner_ok\n"


def test_the_owner_default_comes_from_the_os_user(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", ""])

    assert world.run("settings") == 0

    # pragma: allowlist nextline secret
    expected = b"PA_MODE=personal\nPA_RUN_OWNER=owner_aliceexample\n"
    assert world.env_path.read_bytes() == expected


def test_an_invalid_mode_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_ok", "weird", "weird", "weird"])

    assert world.run("settings", flow="advanced") == 1

    assert not world.env_path.exists()


# --- 9. doctor --------------------------------------------------------------------------------


def test_the_first_failing_storage_check_stops_the_run_with_its_fix(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"])
    world.encrypted = False

    assert world.run() == 1

    text = world.console.text
    assert "volume_encryption" in text and "BitLocker" in text
    assert next_lines(text) and "john onboard doctor" in next_lines(text)[0]
    assert not world.db.exists() and world.secrets.get(TOKEN_KEY) is None
    assert world.console.states("instance") == []  # never reached


# --- 10. refuses while john run holds the lock --------------------------------------------------


def test_it_refuses_while_pa_run_holds_the_instance_lock(world: World) -> None:
    assert world.run() == 0
    again = world.new_console()

    with instance_lock(world.db):
        code = world.run()

    assert code == 1 and "john run is running; stop it first" in again.text
    assert next_lines(again.text) and "stop john run" in next_lines(again.text)[0]


# --- 11. non-interactive ----------------------------------------------------------------------


def test_non_interactive_without_settings_names_the_one_next_action(tmp_path: Path) -> None:
    world = make_world(tmp_path)  # any prompt would fail the test: nothing is scripted

    assert world.run(non_interactive=True) == 1

    assert next_lines(world.console.text) == ["Next: john onboard settings"]
    assert world.console.prompts == [] and not world.env_path.exists()


def test_non_interactive_without_a_token_never_asks_for_one(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"])
    assert world.run("settings") == 0 and world.run("instance") == 0
    world.new_console()

    assert world.run(non_interactive=True) == 1

    assert next_lines(world.console.text) == ["Next: john onboard telegram"]
    assert world.console.prompts == []
    assert world.secrets.get(TOKEN_KEY) is None


def test_non_interactive_does_not_wait_for_a_pairing(world: World) -> None:
    world.secrets.set(TOKEN_KEY, TOKEN)
    assert world.run("settings") == 0 and world.run("instance") == 0
    world.new_console()

    assert world.run(non_interactive=True) == 1

    assert "pairing needs you" in world.console.text and world.console.countdowns == []


def test_non_interactive_finishes_when_nothing_needs_asking(world: World) -> None:
    assert world.run() == 0
    again = world.new_console()

    assert world.run(non_interactive=True) == 0, again.text


# --- 12. status without prompting -------------------------------------------------------------


def test_status_walks_from_nothing_to_done_without_prompting_or_the_network(
    world: World,
) -> None:
    before = {s.name: s for s in world.status()}

    assert [s.name for s in world.status()] == [  # D11.7c: the guided quickstart
        "settings",
        "doctor",
        "instance",
        "telegram",
        "model",
        "sources",
        "skills",
        "next",
    ]
    assert [s.name for s in world.status(advanced=True)] == [
        "settings",
        "doctor",
        "instance",
        "telegram",
        "model",
        "claude",
        "sources",
        "web",
        "skills",
        "travel",
        "next",
    ]
    assert before["settings"].next_action == "john onboard settings"
    assert not before["next"].done and before["next"].next_action == "john onboard settings"

    assert world.run() == 0
    calls = len(world.fake.calls)
    after = world.status()

    assert all(s.done for s in after if s.required) and after[-1].next_action == "john run"
    assert len(world.fake.calls) == calls  # the query is offline


def test_status_names_the_telegram_piece_that_is_missing(world: World) -> None:
    assert world.run() == 0

    world.secrets.delete(BINDING_KEY)
    telegram = {s.name: s for s in world.status()}["telegram"]

    assert not telegram.done and telegram.detail.startswith("binding")
    assert telegram.next_action == "john onboard telegram"


# --- 13. `john telegram status` -----------------------------------------------------------------


def telegram_status(world: World) -> tuple[int, list[str]]:
    out: list[str] = []
    env = TelegramEnvironment(
        data_dir=world.data_dir,
        mode=RuntimeMode.PERSONAL,
        secrets=world.secrets,
        transport=world.fake.transport(),
        clock=world.clock,
    )
    code = run_telegram_command(
        argparse.Namespace(telegram_command="status", db=world.db), out.append, env
    )
    return code, out


def drop_token(w: World) -> None:
    w.secrets.delete(TOKEN_KEY)


def drop_binding(w: World) -> None:
    w.secrets.delete(BINDING_KEY)


def other_bot(w: World) -> None:
    w.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID + 1).to_json())


def revoke(w: World) -> None:
    w.fake.next["getMe"] = lambda _r: failure(401, "Unauthorized")


def webhook(w: World) -> None:
    w.fake.next["getUpdates"] = lambda _r: failure(409, "Conflict: webhook is active")


def drop_db(w: World) -> None:
    for path in w.db.parent.glob("pa.db*"):
        path.unlink()


STATUS_CASES: list[tuple[str, Callable[[World], None], str, str]] = [
    ("token", drop_token, "token: absent", "john onboard telegram"),
    ("binding", drop_binding, "binding: absent", "john onboard telegram"),
    ("other bot", other_bot, "binding: belongs to another bot", "john onboard telegram"),
    ("revoked", revoke, "bot: @synthetic_pa_bot (Telegram rejected", "john onboard telegram"),
    ("webhook", webhook, "webhook: a webhook is set", "john onboard telegram"),
    ("database", drop_db, "connection: no database yet", "john onboard instance"),
    ("nothing missing", lambda _w: None, "webhook: none set", "john run"),
]


@pytest.mark.parametrize(
    ("label", "break_it", "line", "expected"), STATUS_CASES, ids=[c[0] for c in STATUS_CASES]
)
def test_telegram_status_names_exactly_one_next_action_per_missing_piece(
    world: World, label: str, break_it: Callable[[World], None], line: str, expected: str
) -> None:
    assert world.run() == 0
    break_it(world)

    code, out = telegram_status(world)

    assert code == 0
    text = "\n".join(out)
    assert any(item.startswith(line) for item in out), (label, text)
    assert [item for item in out if item.startswith("next:")] == [f"next: {expected}"]
    assert TOKEN not in text and str(USER_ID) not in text


def test_telegram_status_reports_the_whole_healthy_picture(world: World) -> None:
    assert world.run() == 0
    sends = world.fake.count("sendMessage")

    _, out = telegram_status(world)

    assert "token: present" in out
    assert f"bot: @{USERNAME} (answers)" in out
    assert "webhook: none set" in out
    assert any(line.startswith("binding: user ...") for line in out)
    assert "connection: registered" in out and "setup message: sent" in out
    assert any(line.startswith("last poll:") for line in out)
    assert world.fake.count("sendMessage") == sends  # status sends nothing


def test_telegram_status_connection_not_registered_has_one_action(world: World) -> None:
    from contextlib import closing

    from pa.db.store import open_store

    assert world.run() == 0
    with closing(open_store(world.db)) as store, store.writer.transaction() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "UPDATE connections SET state = 'paused' WHERE connection_id = ?",
            (telegram_connection_id(BOT_ID),),
        )

    _, out = telegram_status(world)

    assert "connection: registered but paused" in out
    assert [line for line in out if line.startswith("next:")] == ["next: john onboard telegram"]


# --- 14. the command line, the console and the hooks ------------------------------------------


def test_the_parser_accepts_the_command_sections_and_flag() -> None:
    parser = build_parser()

    assert parser.parse_args(["onboard"]).section is None
    parsed = parser.parse_args(["onboard", "telegram", "--non-interactive"])
    assert parsed.section == "telegram" and parsed.non_interactive is True
    with pytest.raises(SystemExit):
        parser.parse_args(["onboard", "nonsense"])


def test_the_plain_console_prompts_with_defaults_and_hides_secrets() -> None:
    written: list[str] = []
    asked: list[str] = []
    answers = iter(["", "maybe", "y", "typed"])

    def read(prompt: str) -> str:
        asked.append(prompt)
        return next(answers)

    hidden: list[str] = []
    console = PlainConsole(written.append, read, lambda prompt: hidden.append(prompt) or "s3cret")

    assert console.ask("Mode", default="personal") == "personal"
    assert console.confirm("Go on?", default=False) is True  # "maybe" is asked again, then "y"
    assert console.ask_secret("Bot token") == "s3cret"
    assert asked == ["Mode [personal]: ", "Go on? [y/N]: ", "Go on? [y/N]: "]
    assert hidden == ["Bot token: "] and "Please answer y or n." in written
    console.countdown("Waiting", 75)
    console.step("telegram", StepState.ALREADY, "paired")
    assert written[-2:] == ["    Waiting: 1:15 left", "  - telegram: already done: paired"]
    console.step("model", StepState.TODO, "Ollama is not reachable")
    assert written[-1] == "  ? model: to do: Ollama is not reachable"
    console.say("https://t.me/x", kind="link")  # the kind styles a rich front end; plain ignores it
    assert written[-1] == "https://t.me/x"


@pytest.fixture
def restore_sections() -> Iterator[None]:
    saved = list(onboard._SECTIONS)
    yield
    onboard._SECTIONS[:] = saved


def test_a_registered_section_runs_in_order_before_the_summary(
    world: World, restore_sections: None
) -> None:
    ran: list[str] = []
    register_section(
        Section(
            "extras",
            "Extras",
            lambda _ctx: SectionStatus("extras", False, "not connected", "john onboard extras"),
            lambda _ctx: ran.append("extras") or "connected",
        )
    )

    assert onboard.section_names() == (
        "settings",
        "doctor",
        "instance",
        "telegram",
        "model",
        "claude",
        "google",
        "sources",
        "whatsapp",
        "web",
        "skills",
        "travel",
        "autostart",
        "extras",
        "next",
    )
    assert world.run("extras") == 0 and ran == ["extras"]
    assert [s.name for s in world.status()][-2:] == ["extras", "next"]
    with pytest.raises(ValueError, match="already exists"):
        register_section(onboard._SECTIONS[0])


def test_the_setup_guide_names_the_onboard_command() -> None:
    text = (Path(__file__).resolve().parents[2] / "docs" / "setup.md").read_text(encoding="utf-8")

    assert "john onboard" in text and "--non-interactive" in text
    assert "t.me/" in text  # the deep link is explained


# --- 15. the acceptance bar: one command, three questions -------------------------------------

QUESTIONS = [
    "Owner name",
    "Bot token",
    SOURCES_QUESTION,  # D11.7c: the quickstart offers the accounts; the mode question is advanced
    onboard.WHATSAPP_QUESTION,  # D11.7d: and WhatsApp, which stays a no unless the owner says yes
]


def test_one_command_from_a_fresh_clone_asks_only_four_questions_and_ends_ready(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path, asks=[""], secrets=[TOKEN])  # accept the default name
    assert not world.env_path.exists() and not world.data_dir.exists()

    assert world.run() == 0, world.console.text

    assert world.console.prompts == QUESTIONS  # nothing else is ever asked
    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"PA_MODE=personal\nPA_RUN_OWNER=owner_aliceexample\n"
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING
    assert sent_texts(world.fake) == [SETUP_LINE]
    settings = world.settings(world.env_path)
    assert not not_set_up(settings, need_binding=True, secrets=world.secrets)
    assert all(s.done for s in world.status() if s.required)  # settings, doctor, instance, telegram
    gates = [
        first_run_gate(build_parser().parse_args(argv), settings, [].append, secrets=world.secrets)
        for argv in (["run"], ["telegram", "pair"], ["connect", "telegram"], [])
    ]
    assert gates == [None, None, None, None]  # `john run` is ready to start
    text = world.console.text
    assert "Start John AI: john run" in text
    assert f"Then send /status to @{USERNAME}." in text
    assert "<" not in text and "placeholder" not in text  # real values only
    assert str(world.db) in text and "owner_aliceexample" in text
    assert "[done] Settings" in text and "[done] Instance" in text
    assert "[done] Telegram" in text
    lines = world.console.lines
    banner = next(i for i, line in enumerate(lines) if line.startswith("Mode: PERSONAL"))
    done_settings = next(i for i, line in enumerate(lines) if line.startswith("done settings"))
    assert done_settings < banner  # said right after the file exists, not before


# --- 16. .env that exists but lacks a key: offer, show the diff, append -----------------------


def test_a_dotenv_without_a_mode_gets_it_added_after_the_diff_and_a_yes(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["personal"], confirms=[True])
    flow = "advanced"
    original = b"\xef\xbb\xbfPA_RUN_OWNER=owner_hand\r\nPA_OLLAMA_URL=http://127.0.0.1:11434\r\n"
    world.env_path.write_bytes(original)

    assert world.run("settings", flow=flow) == 0, world.console.text

    assert world.console.prompts == [MODE_QUESTION, "Add this line to .env?"]
    assert "+PA_MODE=personal" in world.console.text and "--- .env" in world.console.text
    assert world.env_path.read_bytes() == original + b"PA_MODE=personal\r\n"  # bytes kept
    assert world.settings(world.env_path).mode is RuntimeMode.PERSONAL


def test_declining_the_added_line_leaves_the_file_untouched(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["personal"], confirms=[False])
    world.env_path.write_bytes(b"PA_RUN_OWNER=owner_hand")  # no trailing newline either

    assert world.run("settings", flow="advanced") == 1

    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"PA_RUN_OWNER=owner_hand"
    assert next_lines(world.console.text) == [
        "Next: add PA_MODE=personal to .env yourself, or run john onboard settings"
    ]


def test_a_missing_newline_is_supplied_before_the_added_line(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["fixture"], confirms=[True])
    world.env_path.write_bytes(b"PA_RUN_OWNER=owner_hand")

    assert world.run("settings", flow="advanced") == 0

    # pragma: allowlist nextline secret
    expected = b"PA_RUN_OWNER=owner_hand\nPA_MODE=fixture\n"
    assert world.env_path.read_bytes() == expected


def test_the_demo_mode_is_answered_as_demo_and_kept_as_the_name_the_code_knows(
    tmp_path: Path,
) -> None:
    """S: the question says "demo", so "demo" is a valid answer; `fixture` still works and the
    file keeps `PA_MODE=fixture`. A wrong answer is told what to type."""
    world = make_world(tmp_path, asks=["owner_x", "nonsense", "Demo"], confirms=[True])
    world.env_path.write_bytes(b"# my settings\n")

    assert world.run("settings", flow="advanced") == 0, world.console.text

    assert "Answer personal or demo." in world.console.text
    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"# my settings\nPA_MODE=fixture\nPA_RUN_OWNER=owner_x\n"


def test_a_dotenv_without_an_owner_gets_one_asked_for_and_appended(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=[""], confirms=[True])
    world.env_path.write_bytes(b"PA_MODE=personal\n")

    assert world.run("settings") == 0, world.console.text

    assert world.console.prompts == [OWNER_QUESTION, "Add this line to .env?"]
    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"PA_MODE=personal\nPA_RUN_OWNER=owner_aliceexample\n"


def test_a_dotenv_with_neither_key_gets_both_after_one_confirmation(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_x", "fixture"], confirms=[True])
    world.env_path.write_bytes(b"# my settings\n")

    assert world.run("settings", flow="advanced") == 0

    assert world.console.prompts == [OWNER_QUESTION, MODE_QUESTION, "Add these lines to .env?"]
    # pragma: allowlist nextline secret
    assert world.env_path.read_bytes() == b"# my settings\nPA_MODE=fixture\nPA_RUN_OWNER=owner_x\n"


@pytest.mark.parametrize(
    ("content", "missing"),
    [(b"PA_MODE=personal\n", "PA_RUN_OWNER"), (b"PA_RUN_OWNER=owner_x\n", "PA_MODE")],
)
def test_non_interactive_never_edits_a_dotenv_and_names_the_gap(
    tmp_path: Path, content: bytes, missing: str
) -> None:
    world = make_world(tmp_path)
    world.env_path.write_bytes(content)

    assert world.run("settings", non_interactive=True) == 1

    assert f"is missing {missing}" in world.console.text
    assert next_lines(world.console.text) == ["Next: john onboard settings"]
    assert world.env_path.read_bytes() == content and world.console.prompts == []


def test_status_flags_a_dotenv_that_never_chose_a_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PA_MODE", raising=False)
    world = make_world(tmp_path)
    world.env_path.write_bytes(b"PA_RUN_OWNER=owner_x\n")

    settings = {s.name: s for s in world.status()}["settings"]

    assert not settings.done and "does not set PA_MODE" in settings.detail
    assert settings.next_action == "john onboard settings"


# --- 17. Ollama: retry in place, never block Telegram ------------------------------------------


def test_a_stopped_ollama_is_retried_in_place_after_the_owner_starts_it(tmp_path: Path) -> None:
    # The asks: owner, mode, the Enter that retries Ollama, and no Google client file (S9: the
    # advanced flow reaches both optional sections).
    world = make_world(tmp_path, asks=["", "", "", ""], secrets=[TOKEN])
    world.ollama = "down"
    world.console.on_ask = lambda prompt: (
        setattr(world, "ollama", "up") if "Ollama" in prompt else None
    )

    assert world.run(flow="advanced") == 0, world.console.text

    prompt = next(p for p in world.console.prompts if "Ollama" in p)
    assert prompt.startswith("Ollama is not running. Start the Ollama app, then press Enter")
    assert "Ollama is not running" not in world.console.text  # only the question says it
    assert world.console.states("model")[-1] is StepState.DONE
    assert "[done] Model" in world.console.text
    steps = [(name, state) for name, state, _ in world.console.steps]
    assert steps.index(("telegram", StepState.DONE)) < steps.index(("model", StepState.START))


def test_skipping_ollama_finishes_with_the_model_as_to_do_and_telegram_ready(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path, asks=["", "", "skip", ""], secrets=[TOKEN])
    world.ollama = "down"

    assert world.run(flow="advanced") == 0, world.console.text

    text = world.console.text
    assert world.console.states("model")[-1] is StepState.TODO
    assert "[todo] Model: Ollama is not reachable" in text
    assert "-> start the Ollama app, then run john onboard model" in text
    assert "Start John AI: john run" in text and f"/status to @{USERNAME}" in text
    assert TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "") == BINDING
    assert sent_texts(world.fake) == [SETUP_LINE]
    statuses = {s.name: s for s in world.status(advanced=True)}
    assert not statuses["model"].done and statuses["next"].done  # the model is not required


def test_non_interactive_with_ollama_down_does_not_wait_and_exits_zero(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", "", "skip", ""], secrets=[TOKEN])
    world.ollama = "down"
    assert world.run(flow="advanced") == 0
    world.new_console()

    assert world.run(non_interactive=True, flow="advanced") == 0, world.console.text

    assert world.console.prompts == []
    assert "[todo] Model" in world.console.text


def test_naming_the_model_section_with_ollama_down_is_a_hard_failure(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", ""], secrets=[TOKEN])
    world.ollama = "down"
    assert world.run("settings") == 0

    assert world.run("model", non_interactive=True) == 1

    assert next_lines(world.console.text) == [
        "Next: start the Ollama app, then run john onboard model"
    ]


def test_a_missing_model_is_reported_without_waiting_for_the_owner(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=[""])
    world.ollama = "no_model"
    assert world.run("settings") == 0

    assert world.run("model") == 1  # interactive, but nothing to wait for

    assert world.console.prompts == [OWNER_QUESTION]
    assert "ollama create pa-qwen3.5-4b:8k -f models/Modelfile" in world.console.text


# --- 18. first-run detection: one line, no stack of errors -------------------------------------


def gate(world: World, *argv: str) -> tuple[int | None, list[str]]:
    lines: list[str] = []
    code = first_run_gate(
        build_parser().parse_args(list(argv)),
        world.settings(world.env_path),
        lines.append,
        secrets=world.secrets,
    )
    return code, lines


FRESH_REFUSALS = [["run"], ["telegram", "pair"], ["telegram", "run"], ["connect", "telegram"]]


@pytest.mark.parametrize("argv", FRESH_REFUSALS, ids=[" ".join(a) for a in FRESH_REFUSALS])
def test_a_fresh_state_gets_one_line_and_no_error_stack(tmp_path: Path, argv: list[str]) -> None:
    world = make_world(tmp_path)

    code, lines = gate(world, *argv)

    assert code == 1 and lines == ["John AI isn't set up yet. Run: john onboard"]
    assert lines == [NOT_SET_UP]


def test_a_bare_pa_in_a_fresh_state_guides_and_exits_zero(tmp_path: Path) -> None:
    world = make_world(tmp_path)

    assert gate(world) == (0, [NOT_SET_UP])


@pytest.mark.parametrize(
    "argv",
    [
        ["telegram", "status"],
        ["telegram", "import-token"],
        ["connect", "whatsapp", "--list"],
        ["setup", "--owner", "owner_x"],
        ["doctor"],
        ["onboard"],
    ],
)
def test_commands_that_start_the_setup_are_never_gated(tmp_path: Path, argv: list[str]) -> None:
    assert gate(make_world(tmp_path), *argv) == (None, [])


def test_a_dotenv_with_an_owner_but_no_instance_is_still_fresh(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.env_path.write_bytes(ENV_BYTES)

    assert gate(world, "run") == (1, [NOT_SET_UP])


def test_a_missing_pairing_only_gates_the_commands_that_need_it(world: World) -> None:
    assert world.run() == 0
    world.secrets.delete(BINDING_KEY)

    assert gate(world, "run") == (None, [])  # john run works without Telegram
    assert gate(world, "telegram", "pair") == (None, [])  # pairing is how it is created
    assert gate(world, "telegram", "run") == (1, [NOT_SET_UP])
    assert gate(world) == (0, [NOT_SET_UP])  # a bare pa points at onboarding


def test_main_prints_the_one_line_for_run_and_a_bare_pa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    for name in ("PA_RUN_OWNER", "PA_MODE"):
        monkeypatch.delenv(name, raising=False)

    assert main(["run"]) == 1
    assert main(["telegram", "pair"]) == 1
    assert main([]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out == [NOT_SET_UP] * 3
    assert not (tmp_path / "data").exists()  # nothing was created by asking


# --- 19. `john telegram status` and `onboarding_status` agree on what comes first ----------------


def status_with_earlier(world: World) -> list[str]:
    out: list[str] = []
    settings = world.settings(world.env_path)
    env = TelegramEnvironment(
        data_dir=world.data_dir,
        mode=RuntimeMode.PERSONAL,
        secrets=world.secrets,
        transport=world.fake.transport(),
        clock=world.clock,
        earlier_next=lambda: earlier_next_action(settings, env_path=world.env_path),
    )
    run_telegram_command(
        argparse.Namespace(telegram_command="status", db=world.db), out.append, env
    )
    return out


def test_telegram_status_points_at_settings_before_telegram_when_there_is_no_dotenv(
    world: World,
) -> None:
    out = status_with_earlier(world)

    assert [line for line in out if line.startswith("next:")] == ["next: john onboard settings"]


def test_telegram_status_points_at_the_instance_before_the_token_when_the_database_is_missing(
    world: World,
) -> None:
    world.env_path.write_bytes(ENV_BYTES)  # settings are done; the database is not; no token yet

    out = status_with_earlier(world)

    assert "token: absent" in out
    assert [line for line in out if line.startswith("next:")] == ["next: john onboard instance"]


def test_telegram_status_keeps_the_telegram_action_once_settings_and_instance_are_done(
    world: World,
) -> None:
    assert world.run() == 0
    world.secrets.delete(BINDING_KEY)

    out = status_with_earlier(world)

    assert [line for line in out if line.startswith("next:")] == ["next: john onboard telegram"]


def test_earlier_next_action_is_none_when_settings_and_instance_are_done(world: World) -> None:
    assert world.run() == 0

    assert earlier_next_action(world.settings(world.env_path), env_path=world.env_path) is None


def test_onboarding_status_can_be_limited_to_named_sections(world: World) -> None:
    names = [
        s.name
        for s in onboarding_status(
            world.settings(world.env_path), env_path=world.env_path, sections=("settings",)
        )
    ]

    assert names == ["settings"]


def test_main_wires_telegram_status_to_the_onboarding_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    for name in ("PA_RUN_OWNER", "PA_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("pa.channel.telegram.open_windows_secret_store", memory_secrets)

    assert main(["telegram", "status"]) == 0

    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith("next:")] == ["next: john onboard settings"]


# --- 20. the summary says where everything lives and how to change it (real values) ------------


def test_the_summary_lists_the_real_files_and_one_change_command_per_section(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path, asks=["", ""], secrets=[TOKEN])
    assert world.run() == 0, world.console.text

    text = world.console.text

    assert f"Settings file: {world.env_path.resolve()}" in text
    assert f"Data folder: {world.data_dir}" in text
    assert f"Database: {world.db}" in text
    for section in ("settings", "doctor", "instance", "telegram", "model"):
        assert f"john onboard {section}" in text
    assert "john telegram status" in text and "john doctor --load" in text
    assert "<" not in text  # no placeholder


# --- 21. what Hermes' setup taught: pasted markers and a missing terminal ---------------------


def test_bracketed_paste_markers_are_stripped_from_a_pasted_token_and_from_answers() -> None:
    plain = PlainConsole(
        write=lambda _t: None,
        read=lambda _p: "\x1b[200~owner_alice\x1b[201~",
        read_secret=lambda _p: f"\x1b[200~{TOKEN}\x1b[201~",
    )

    assert plain.ask_secret("Bot token") == TOKEN
    assert plain.ask("Owner name") == "owner_alice"


class PastingConsole(ScriptedConsole):
    """A scripted console whose hidden prompt goes through the real `PlainConsole` sanitiser, as
    a token pasted into a bracketed-paste terminal would."""

    def ask_secret(self, prompt: str) -> str:
        typed = super().ask_secret(prompt)
        pasted = PlainConsole(read_secret=lambda _p: f"\x1b[200~{typed}\x1b[201~")
        return pasted.ask_secret(prompt)


def test_a_pasted_token_with_markers_is_accepted_by_the_token_step(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.console = PastingConsole(asks=["", ""], secrets=[TOKEN])

    assert world.run() == 0, world.console.text
    assert world.secrets.get(TOKEN_KEY) == TOKEN


def test_without_a_terminal_the_command_prints_the_next_action_instead_of_prompting(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)  # nothing scripted: any prompt would fail the test

    code = onboard.default_run(
        None,
        False,
        console=world.console,
        seams=world.seams(),
        has_terminal=lambda: False,
    )

    assert code == 1 and world.console.prompts == []
    assert world.console.text.count("No terminal, so nothing was asked.") == 1
    assert next_lines(world.console.text) == ["Next: john onboard settings"]
    assert not world.env_path.exists()


def test_with_a_terminal_the_command_asks_as_usual(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", ""], secrets=[TOKEN])

    code = onboard.default_run(
        None, False, console=world.console, seams=world.seams(), has_terminal=lambda: True
    )

    assert code == 0, world.console.text
    assert "No terminal is attached" not in world.console.text


# --- 22. the console contract for a rich front end (D11.2) -------------------------------------


def test_lines_carry_a_kind_so_a_front_end_can_style_them(world: World) -> None:
    assert world.run() == 0, world.console.text

    kinds = world.console.kinds
    link = [text for kind, text in kinds if kind == "link"]
    assert link == [f"    https://t.me/{USERNAME}?start={world.console.code()}"]
    assert any(kind == "command" and "/pair " in text for kind, text in kinds)
    assert ("command", "Start John AI: john run") in kinds
    assert all(kind in {"text", "hint", "link", "command", "warn"} for kind, _ in kinds)


def test_a_rejected_token_is_a_warning_and_a_group_chat_refusal_is_a_hint(world: World) -> None:
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")]
    world.console.secrets[:] = [TOKEN, TOKEN]
    world.deliver = lambda code: [
        update(
            1,
            message(
                10,
                f"/start {code}",
                date=DATE,
                chat_id=GROUP_ID,
                chat_type="supergroup",
                sender=user(USER_ID),
            ),
        )
    ]

    world.run()

    kinds = world.console.kinds
    assert any(kind == "warn" and "revoked or mistyped" in text for kind, text in kinds)
    assert any(kind == "hint" and "group or channel" in text for kind, text in kinds)


def test_next_actions_are_commands(tmp_path: Path) -> None:
    world = make_world(tmp_path)

    assert world.run(non_interactive=True) == 1

    assert ("command", "Next: john onboard settings") in world.console.kinds


def test_the_doctor_checks_are_steps_not_preformatted_lines(world: World) -> None:
    assert world.run("doctor") == 0, world.console.text

    names = [name for name, _, _ in world.console.steps if name.startswith("doctor: ")]
    assert "doctor: python" in names and "doctor: sqlite" in names
    assert all(
        state is StepState.DONE
        for name, state, _ in world.console.steps
        if name.startswith("doctor: ")
    )
    assert not any(line.lstrip().startswith("[ok]") for line in world.console.lines)


def test_a_failing_doctor_check_is_a_failed_step_with_its_fix(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", ""], secrets=[TOKEN])
    world.encrypted = False  # the storage check fails

    assert world.run() == 1

    failed = [(n, d) for n, state, d in world.console.steps if state is StepState.FAILED]
    assert any(name == "doctor: storage" for name, _ in failed)
    assert world.console.states("doctor")[-1] is StepState.FAILED


def test_a_model_left_for_later_is_a_todo_step_and_a_finished_one_is_not(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", "", "skip", ""], secrets=[TOKEN])
    world.ollama = "down"

    assert world.run(flow="advanced") == 0, world.console.text

    model = [(state, detail) for name, state, detail in world.console.steps if name == "model"]
    assert model[-1][0] is StepState.TODO and "Ollama is not reachable" in model[-1][1]
    assert not model[-1][1].startswith("to do")  # the state says it; the text does not repeat it
    assert not any(detail.startswith("already done") for _, _, detail in world.console.steps)


def test_the_quickstart_is_the_guided_flow_and_says_so(world: World) -> None:
    """D11.7c (replaces the S9 "Telegram only" quickstart): the default run covers settings,
    checks, data, Telegram, the model check, the sources offer and the skills list. Only the mode
    question and flight search come with `--flow advanced`."""
    assert world.run() == 0, world.console.text
    assert world.console.text.count("Flow: quickstart.") == 1
    assert "--flow advanced adds the mode question" in world.console.text
    assert world.console.states("model") == [StepState.DONE]  # a live check: done, not already
    assert world.console.states("sources")[-1] is StepState.TODO  # declined: a to-do, not a failure
    assert world.console.states("google") == []  # google runs inside sources, or by name
    advanced = world.new_console(asks=[""])  # no Google client file: that section stays to do
    assert world.run(flow="advanced") == 0, advanced.text
    assert advanced.text.count("Flow: advanced") == 1 and "Flow: quickstart" not in advanced.text
    assert advanced.states("model") != []
    only = world.new_console()
    assert world.run("model") == 0 and only.states("model") != []


def test_step_names_are_a_section_or_a_section_and_a_step(world: World) -> None:
    assert world.run() == 0, world.console.text

    names = {name for name, _, _ in world.console.steps}
    sections = set(onboard.section_names())
    for name in names:
        head, sep, tail = name.partition(": ")
        assert head in sections and (not sep or tail), name


def test_an_existing_dotenv_cannot_be_replaced_even_by_a_late_write(tmp_path: Path) -> None:
    """The create is exclusive, so a file that appears between the check and the write (another
    editor, a second `john onboard`) is kept as it is."""
    path = tmp_path / ".env"
    path.write_bytes(b"PA_RUN_OWNER=owner_hand\n")

    with pytest.raises(onboard.OnboardStop, match="appeared meanwhile"):
        onboard._write_new_env(path, "PA_MODE=personal\n")

    assert path.read_bytes() == b"PA_RUN_OWNER=owner_hand\n"


# --- 23. security review fixes ------------------------------------------------------------------


def test_the_proposed_change_never_shows_a_neighbouring_dotenv_line(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["personal"], confirms=[True])
    # pragma: allowlist nextline secret
    secretish = b"PA_RUN_OWNER=owner_hand\nPA_SECRET_THING=hunter2-not-for-the-screen\n"
    world.env_path.write_bytes(secretish)

    assert world.run("settings") == 0, world.console.text

    assert "hunter2" not in world.console.text and "PA_SECRET_THING=" not in world.console.text
    assert "+PA_MODE=personal" in world.console.text  # only the line to add is shown
    assert "PA_SECRET_THING" in world.console.text  # its name is flagged, never its value


def test_stale_strangers_updates_from_before_the_session_do_not_use_the_attempts(
    world: World,
) -> None:
    stale = DATE - 3600  # Telegram keeps undelivered updates for a day

    def deliver(code: str) -> list[dict[str, Any]]:
        junk = [
            update(
                100 + n, message(n + 1, f"/start junk{n}", date=stale, sender=user(OTHER_USER_ID))
            )
            for n in range(5)
        ]
        owner = update(200, message(10, f"/start {code}", date=DATE))
        return [*junk, owner]

    world.deliver = deliver

    assert world.run() == 0, world.console.text

    binding = TelegramBinding.from_json(world.secrets.get(BINDING_KEY) or "")
    assert binding.user_id == USER_ID


def test_the_exhausted_attempts_message_names_the_onboard_command(world: World) -> None:
    world.deliver = lambda code: [
        update(100 + n, message(n + 1, f"/start WRONG{n:03d}X", date=DATE)) for n in range(5)
    ]

    assert world.run() == 1

    assert "attempts were used" in world.console.text
    assert "run john onboard telegram again" in world.console.text
    assert "john telegram pair again" not in world.console.text


def test_demo_mode_says_the_telegram_step_uses_a_real_bot(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["", "fixture"], secrets=[TOKEN])

    assert world.run(flow="advanced") == 0, world.console.text

    assert (onboard.FIXTURE_TELEGRAM_NOTE, "warn") in [(t, k) for k, t in world.console.kinds]
    assert "real Telegram bot" in world.console.text
    assert "your accounts will not be used" in world.console.text  # the banner is still there


def test_demo_mode_sources_point_to_personal_mode_not_to_the_google_step(tmp_path: Path) -> None:
    """In demo mode `john onboard google` refuses as well, so the sources row and the sources
    stop must name the one action that connects an account: switching to personal mode."""
    world = make_world(tmp_path, asks=["", "fixture"], secrets=[TOKEN])
    assert world.run(flow="advanced") == 0, world.console.text

    row = {s.name: s for s in world.status()}["sources"]
    assert row.next_action is not None
    assert "PA_MODE=personal" in row.next_action, row.next_action

    before = len(world.console.text)
    assert world.run("sources") == 1
    stop = world.console.text[before:]
    assert "PA_MODE=personal" in stop, stop
    assert "john onboard google" not in stop, stop


def test_personal_mode_does_not_print_the_demo_note(world: World) -> None:
    assert world.run() == 0

    assert "real Telegram bot" not in world.console.text


def test_an_export_prefix_and_lower_case_keys_count_as_set(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.env_path.write_bytes(b"export pa_mode=personal\nexport PA_RUN_OWNER=owner_hand\n")

    statuses = {s.name: s for s in world.status()}

    assert statuses["settings"].done, statuses["settings"].detail
    assert world.run("settings") == 0 and world.console.prompts == []
