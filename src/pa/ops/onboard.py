"""`pa onboard`: one guided, idempotent, resumable path from a fresh clone to a paired Telegram bot
(D3.18).

The command is a list of independently runnable **sections**, each with a done-check that reads
real state (the `.env` file, the database, the keyring) and never a progress file:

- `settings`: writes `.env` (UTF-8, no BOM, `PA_MODE` and `PA_RUN_OWNER` only), never over one
- `doctor`: `pa doctor`'s environment and storage checks; stops at the first failure with its fix
- `instance`: `pa setup` for the owner
- `telegram`: token (hidden input, checked with `getMe`), webhook, pairing, connection and one
  setup message
- `next`: the summary and the next commands

`pa onboard` runs every section in order and skips those already done; `pa onboard telegram` runs
one. `--non-interactive` never prompts: it stops with the one next action instead. A later
section for Google, WhatsApp or the model registers itself with `register_section`; the command
line picks it up. `onboarding_status` answers "what is done and what next" without prompting and
without calling Telegram (the model check asks the loopback Ollama), for a dashboard.

All prompting and printing goes through `Console`. `PlainConsole` is `print`, `input` and
`getpass`; a richer front end implements the same protocol. Nothing here imports a terminal
library.

Secrets: the bot token is read with `Console.ask_secret` (hidden input) and written to the keyring
only. It is never printed, logged, put in an error, `.env` or any file. Owner binding comes from
the transport: the numeric user ID of whoever sends the one-time code in a private chat (as
`/pair <code>` or through the deep link `t.me/<bot>?start=<code>`), never a username and never a
value typed here. The pairing checks are `PairingSession`'s, unchanged.

Adapted from Hermes (MIT, Copyright (c) 2025 Nous Research;
NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697), ideas rewritten against this
module's rules and nothing vendored (see docs/upstream-reuse.md and THIRD_PARTY_NOTICES.md):

- `hermes_cli/setup.py`: `_sanitize_pasted_input` (terminal bracketed-paste markers are stripped
  from what is typed), `is_interactive_stdin` and `print_noninteractive_setup_guidance` (without a
  terminal the guide prints the next action instead of prompting), the section runner
  (`_run_setup_section`: one named section on its own).
- `hermes_cli/setup_quick.py`: the "quick setup, missing items only" pass, which is each section's
  done-check here (a section already done is skipped and said so).
- `hermes_cli/setup_summary.py`: the completion summary (where the files live, the command to
  start, one command to change each part later: `_EDIT_WIZARD_ROWS`, `_READY_ROWS`).
- `hermes_cli/setup_platforms.py`: the hidden bot-token prompt that re-asks on a wrong shape
  (`_prompt_telegram_bot_token`).
Hermes writes the token to `.env`, allowlists user IDs by hand and can create the bot through a
hosted service; none of that is taken. The token and the binding stay in the keyring.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import getpass
import os
import re
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

import httpx
from pydantic import ValidationError

from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.agents.shipped_skills import shipped_skills
from pa.channel.notifications import notify_owner_payload
from pa.channel.telegram import (
    BINDING_KEY,
    ONBOARD_INSTANCE,
    ONBOARD_TELEGRAM,
    SETUP_TEMPLATE,
    SETUP_TEXT,
    TOKEN_KEY,
    TOKEN_SHAPE,
    BotIdentity,
    PairingSession,
    PairOutcome,
    TelegramApiError,
    TelegramBinding,
    TelegramClient,
    TelegramEnvironment,
    TelegramFiles,
    TelegramOwnerChannel,
    connection_state,
    load_binding,
    pair_owner,
    setup_intent_key,
    setup_message_state,
    telegram_connection_id,
    telegram_db_path,
    telegram_pieces,
)
from pa.connectors.google_auth import (
    CLIENT_ID_KEY,
    REFRESH_TOKEN_KEY,
    SignInExpired,
    _stored_google_connections,
    check_stored_sign_in,
    clear_expired_sign_in,
    import_client,
    run_google_command,
)
from pa.connectors.neonize_bridge import BridgeLog, log_path, read_own_identity, whatsapp_dir
from pa.connectors.whatsapp import BridgeError, ChatExclusions, ChatNames
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import (
    ActionState,
    DispatchOutcome,
    EntityKind,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import (
    HOSTED_KEY_NAME,
    HOSTED_MODEL_HOST,
    ModelProvider,
    Settings,
)
from pa.ops.doctor import (
    ADMITTED_MODELS,
    Check,
    Status,
    check_admission,
    check_calendar_changes,
    check_data_dir,
    check_ollama,
    check_ollama_host,
    check_python,
    check_sqlite,
    check_timezone,
    display_url,
    format_usd_nano,
    hosted_model_problem,
    scrub_url,
    storage_remedy_for,
    stored_hosted_key,
)
from pa.ops.install import install_command, owner_command
from pa.ops.onboarding import (
    OWNER_ENTITY_NAME,
    OnboardingSeams,
    PrincipalSource,
    connect_provider,
    mode_banner,
    run_onboarding_command,
    run_setup,
)
from pa.ops.paths import RUN_ACTIVE_MESSAGE, InstanceBusy, database_path
from pa.ops.run_status import lock_is_held
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.service import PROBLEM_SUMMARY, ServiceError, ServiceHost, install, read_status
from pa.ops.setup_steps import command_for_source
from pa.ops.sources import ChatRow, SourceRegistry, chat_label, chat_rows, set_chat_excluded
from pa.ops.storage import StorageGuard, find_repo_root
from pa.web.search import KEY_NAME, WebSearchState, read_key, web_search_state

if TYPE_CHECKING:  # annotations only: the runtime pulls in the model libraries
    from pa.ops.runtime import RuntimeParts
    from pa.web.fetch import Fetcher

# Links WhatsApp: (data folder, emit, draw the QR, settings) -> exit code. The default is the same
# Neonize pairing as `john whatsapp pair`, with the QR drawn by the console (D11.7d).
WhatsAppPair = Callable[[Path, Callable[[str], None], Callable[[bytes], None], Settings], int]
# Reconnect an already linked session to learn the identity and chat names: no QR, no log row.
WhatsAppReconnect = Callable[[Path, Callable[[str], None], Settings], int]

__all__ = [
    "FIXTURE_TELEGRAM_NOTE",
    "NOT_SET_UP",
    "Console",
    "OnboardSeams",
    "OnboardStop",
    "PlainConsole",
    "SayKind",
    "Section",
    "SectionStatus",
    "StepState",
    "add_onboard_subcommand",
    "default_run",
    "earlier_next_action",
    "first_run_gate",
    "not_set_up",
    "onboarding_sees",
    "onboarding_status",
    "register_section",
    "run_onboard",
    "section_names",
]

OWNER_RULE = re.compile(r"[a-z][a-z0-9_]{2,39}")  # lower-case, starts with a letter, 3 to 40
MAX_TRIES = 3
ONBOARD = owner_command("onboard")
RUN_COMMAND = owner_command("run")
_SECRET_LOOKING = re.compile(r"TOKEN|SECRET|PASSWORD|KEY", re.IGNORECASE)

# --- the console seam -------------------------------------------------------------------------


class StepState(StrEnum):
    """What a step reports. `ALREADY` (nothing to do, it was done before) and `TODO` (left for
    later, the run goes on) say what used to be an "already done: " or "to do: " prefix inside
    `SKIPPED`; a front end styles them itself. `SKIPPED` stays for a step that does not apply."""

    START = "start"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    ALREADY = "already"
    TODO = "todo"
    WARNED = "warned"  # a `!` row: something to look at that does not stop the run


# What a line is, so a front end can style it: plain text, a hint (why, or what to try), a link to
# open, a command to type, or a warning. A plain console ignores it.
SayKind = Literal["text", "hint", "link", "command", "warn"]


class Console(Protocol):
    """Everything the guided setup says or asks. A front end implements this; tests script it.
    `ask_secret` is the only way a secret is read and must not echo."""

    def say(self, text: str, *, kind: SayKind = "text") -> None: ...

    def ask(self, prompt: str, *, default: str | None = None) -> str: ...

    def ask_secret(self, prompt: str) -> str: ...

    def confirm(self, prompt: str, *, default: bool = True) -> bool: ...

    def step(self, name: str, state: StepState, detail: str = "") -> None: ...

    def countdown(self, label: str, remaining_s: int) -> None: ...


# Terminals in bracketed-paste mode wrap pasted text in these markers; a token pasted from
# @BotFather would otherwise fail its shape check for a reason the owner cannot see (Hermes
# `_sanitize_pasted_input`).
_BRACKETED_PASTE = re.compile(r"\x1b\[\s*20[01]~")


def _sanitize_pasted(value: str) -> str:
    return _BRACKETED_PASTE.sub("", value)


class PlainConsole:
    """`print`, `input` and `getpass`."""

    def __init__(
        self,
        write: Callable[[str], None] = print,
        read: Callable[[str], str] = input,
        read_secret: Callable[[str], str] = getpass.getpass,
    ) -> None:
        self._write = write
        self._read = read
        self._read_secret = read_secret

    def say(self, text: str, *, kind: SayKind = "text") -> None:
        self._write(text)  # no styling here: the kind is for a richer front end

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        suffix = f" [{default}]" if default else ""
        return _sanitize_pasted(self._read(f"{prompt}{suffix}: ")).strip() or (default or "")

    def ask_secret(self, prompt: str) -> str:
        return _sanitize_pasted(self._read_secret(f"{prompt}: "))

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            answer = self._read(f"{prompt} {hint}: ").strip().lower()
            if not answer:
                return default
            if answer in {"y", "yes"}:
                return True
            if answer in {"n", "no"}:
                return False
            self._write("Please answer y or n.")

    def step(self, name: str, state: StepState, detail: str = "") -> None:
        label = {
            StepState.START: "==>",
            StepState.DONE: " ok",
            StepState.SKIPPED: "  -",
            StepState.FAILED: "!!!",
            StepState.ALREADY: "  -",
            StepState.TODO: "  ?",
            StepState.WARNED: "  !",
        }[state]
        if state is StepState.ALREADY:
            detail = f"already done: {detail}" if detail else "already done"
        elif state is StepState.TODO:
            detail = f"to do: {detail}" if detail else "to do"
        self._write(f"{label} {name}" + (f": {detail}" if detail else ""))

    def countdown(self, label: str, remaining_s: int) -> None:
        minutes, seconds = divmod(max(0, remaining_s), 60)
        self._write(f"    {label}: {minutes}:{seconds:02d} left")


@dataclass(frozen=True, slots=True)
class Opening:
    """What a run starts with: the mode and owner when `.env` already exists (else None), and how
    many of the numbered steps are done (a resumed run says so)."""

    mode: str | None
    owner: str | None
    done: int  # how many of the numbered steps are done (0 for a fresh or single-section run)
    total: int
    full: bool  # every section is selected; a single-section run has no introduction
    hosted: bool = False  # the Claude API is the provider: the welcome line says where prompts go


@dataclass(frozen=True, slots=True)
class SummaryRow:
    name: str
    title: str
    done: bool
    required: bool
    detail: str
    next_action: str | None


@dataclass(frozen=True, slots=True)
class SetupSummary:
    """The end of a run as data, so a front end can draw a checklist. A plain console prints it
    with `plain_summary`."""

    mode: str
    owner: str
    env_path: str
    data_dir: str
    db_path: str
    rows: tuple[SummaryRow, ...]
    bot: str
    model_pending: bool
    later: tuple[tuple[str, str], ...]  # (command, what it does)
    provider: ModelProvider = ModelProvider.OLLAMA  # names the model step in the closing lines
    # P9: (what John AI cannot see, the command that connects it) for each account not connected
    cannot_see: tuple[tuple[str, str], ...] = ()


def mask_account(user_id: int) -> str:
    """The owner's Telegram account as the screens show it: five stars and at most the last four
    digits (never more than 40 percent of them). A front end draws the stars in its own glyph."""
    digits = str(user_id)
    keep = min(4, (len(digits) * 4) // 10)
    return "*" * 5 + (digits[-keep:] if keep else "")


def plain_opening(say: Callable[..., None], opening: Opening) -> None:
    if opening.mode is not None:
        say(mode_banner(RuntimeMode(opening.mode)))


def plain_mode(say: Callable[..., None], mode: str) -> None:
    say(mode_banner(RuntimeMode(mode)))


def plain_summary(say: Callable[..., None], summary: SetupSummary) -> None:
    """The summary as lines: the checklist, then the two things to do."""
    say("Summary")
    say(f"    {mode_banner(RuntimeMode(summary.mode))}")
    say(f"    Owner: {summary.owner or '-'}")
    say(f"    Settings file: {summary.env_path}")
    say(f"    Data folder: {summary.data_dir}")
    say(f"    Database: {summary.db_path}")
    for row in summary.rows:
        label = _LABELS.get(row.name, row.name.capitalize())
        line = f"    [{'done' if row.done else 'todo'}] {label}: {row.detail}"
        if not row.done and row.next_action:
            line += f"  -> {row.next_action}"
        say(line)
    if summary.cannot_see:
        say("John AI cannot see everything yet:", kind="warn")
        for what, command in summary.cannot_see:
            say(f"    {what}  -> {command}")
    say(f"Start John AI: {RUN_COMMAND}", kind="command")
    say(f"Then send /status to {summary.bot}.")
    if summary.model_pending:
        model = (
            "The Claude API is" if summary.provider is ModelProvider.ANTHROPIC else "The model is"
        )
        say(
            f"{model} still to do: Telegram works without it, but John AI cannot read "
            "your sources until it answers.",
            kind="warn",
        )
    say("To change or check something later (each one is safe to run again):")
    width = max((len(command) for command, _ in summary.later), default=0)
    for command, what in summary.later:
        say(f"    {command:<{width}}  {what}", kind="command")
    say(
        "Later: Gmail and Calendar (docs/setup.md, section 5.1) and WhatsApp "
        f"({owner_command('whatsapp', 'pair')}).",
        kind="hint",
    )


def _hook(console: object, name: str) -> Callable[..., object] | None:
    """A front end may offer `opening`, `mode_set` or `summary` to draw those moments itself; a
    console without them gets the plain lines."""
    found = getattr(console, name, None)
    return found if callable(found) else None


class _SilentConsole:
    """For status queries: nothing is said, nothing may be asked."""

    def say(self, text: str, *, kind: SayKind = "text") -> None:
        pass

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        raise OnboardStop("a status query cannot prompt", None)

    def ask_secret(self, prompt: str) -> str:
        raise OnboardStop("a status query cannot prompt", None)

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        raise OnboardStop("a status query cannot prompt", None)

    def step(self, name: str, state: StepState, detail: str = "") -> None:
        pass

    def countdown(self, label: str, remaining_s: int) -> None:
        pass


class OnboardStop(Exception):  # control flow, not an error condition
    """A section cannot go on. `message` says why in plain words (never a secret, a URL or
    message text); `next_action` is the one thing the owner should do."""

    def __init__(self, message: str, next_action: str | None) -> None:
        super().__init__(message)
        self.message = message
        self.next_action = next_action


# --- context and sections ---------------------------------------------------------------------


@dataclass(slots=True)
class OnboardSeams:
    """What a test replaces. Every default is the real thing."""

    secrets: SecretStore | None = None
    guard: StorageGuard | None = None
    clock: Clock | None = None
    transport: httpx.BaseTransport | None = None
    env_path: Path = Path(".env")
    settings_factory: Callable[[Path], Settings] | None = None
    os_user: Callable[[], str] = getpass.getuser
    ollama_transport: httpx.BaseTransport | None = None
    # The Google section (D11.2): the HTTP transport, the browser opener and the account source
    # a test replaces; `synthetic` says a fake account stands in, which fixture mode refuses
    # otherwise (it skips the storage checks).
    google_transport: httpx.AsyncBaseTransport | None = None
    google_opener: Callable[[str], object] | None = None
    google_principals: PrincipalSource | None = None
    synthetic: bool = False
    # The autostart section (D11.3c): the Task Scheduler seam. A test passes a host with a fake
    # `schtasks`; the default is the real machine, which only a Windows computer answers for.
    service: ServiceHost | None = None
    # The WhatsApp, web and skills steps (D11.7d): the pairing, the web fetcher (and its sleep, so a
    # test crawls instantly) and the three skill groups. Tests pass fakes; Neonize never runs in
    # one.
    whatsapp_pair: WhatsAppPair | None = None
    whatsapp_reconnect: WhatsAppReconnect | None = None
    web_fetcher: Fetcher | None = None
    web_sleep: Callable[[float], Awaitable[None]] | None = None
    skill_groups: Callable[[OnboardContext], SkillGroups] | None = None


@dataclass(frozen=True, slots=True)
class SectionStatus:
    name: str
    done: bool
    detail: str
    next_action: str | None = None
    required: bool = True


@dataclass(slots=True)
class OnboardContext:
    console: Console
    seams: OnboardSeams
    interactive: bool
    advanced: bool = False  # the run was asked for `--flow advanced`: the summary lists Google
    settings: Settings = field(init=False)
    _secrets: SecretStore | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._secrets = self.seams.secrets
        self.reload_settings()

    @property
    def clock(self) -> Clock:
        if self.seams.clock is None:
            self.seams.clock = SystemClock()
        return self.seams.clock

    @property
    def db(self) -> Path:
        return database_path(self.settings)

    @property
    def owner(self) -> OwnerId:
        if not self.settings.run_owner:
            raise OnboardStop("no owner is set yet", f"{ONBOARD} settings")
        return OwnerId(self.settings.run_owner)

    def service_host(self) -> ServiceHost:
        return self.seams.service or ServiceHost()

    def reload_settings(self) -> None:
        factory = self.seams.settings_factory or _read_settings
        try:
            self.settings = factory(self.seams.env_path)
        except ValidationError as exc:
            fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
            raise OnboardStop(
                f"the settings in {self.seams.env_path.name} are not valid ({', '.join(fields)})",
                f"fix {self.seams.env_path.name} (see .env.example), then run {ONBOARD}",
            ) from None
        except UnicodeError:
            # Windows PowerShell's `>` writes UTF-16, which no loader can read as UTF-8.
            raise OnboardStop(
                f"{self.seams.env_path.name} is not UTF-8 text (Windows PowerShell's `>` writes "
                "UTF-16)",
                f"rename it to {self.seams.env_path.name}.old, then run {ONBOARD} settings",
            ) from None

    def secret_store(self) -> SecretStore:
        if self._secrets is None:
            try:
                self._secrets = open_windows_secret_store()
            except PaError as exc:
                raise OnboardStop(
                    f"the secret store is unavailable: {exc.failure.message}",
                    f"{ONBOARD} doctor",
                ) from None
        return self._secrets

    def telegram_env(self) -> TelegramEnvironment:
        return TelegramEnvironment(
            data_dir=self.settings.data_dir,
            mode=self.settings.mode,
            secrets=self.secret_store(),
            transport=self.seams.transport,
            clock=self.clock,
        )

    def parts(self) -> RuntimeParts:
        from pa.ops.runtime import RuntimeParts  # the runtime pulls in the model libraries

        return RuntimeParts(
            registry=SourceRegistry(self.settings),
            secrets=self.secret_store(),
            guard=self.seams.guard,
            clock=self.clock,
        )


def _read_settings(env_path: Path) -> Settings:
    # `_env_file` is a runtime-only pydantic-settings argument that pyright's synthesized
    # signature omits.
    return Settings(_env_file=env_path)  # pyright: ignore[reportCallIssue] - runtime-only argument


@dataclass(frozen=True, slots=True)
class Section:
    """One independently runnable part of the setup. `check` reads real state without prompting
    or calling Telegram; `run` does the work and is idempotent on its own. `always` sections
    (the summary) run even when `check` says done."""

    name: str
    title: str
    check: Callable[[OnboardContext], SectionStatus]
    run: Callable[[OnboardContext], str]
    always: bool = False
    # A section that is not required may fail without ending a full run: Telegram does not
    # depend on Ollama, so the model is reported as to do and the run goes on.
    required: bool = True
    # A section whose check is the work itself (it asks the machine, not a stored file): a run
    # that finds it fine says it was checked now, not that it was "already done".
    live: bool = False
    # A section that applies only on some computers (autostart: Windows) says where; elsewhere a
    # full run and the status list leave it out. Naming it still runs it, and it explains why not.
    available: Callable[[OnboardContext], bool] | None = None
    # A section that runs only when named (`john onboard web`): a full run and the status list
    # leave it out, because it needs a secret the owner may not have (a Tavily key) and no part
    # of the assistant depends on it. The summary still lists it under "later".
    named_only: bool = False


# --- settings ---------------------------------------------------------------------------------


def _env_keys(env_path: Path) -> dict[str, str]:
    try:
        text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key = key.strip().upper()  # settings names are case-insensitive; `export` is allowed
        if sep and key and not key.startswith("#"):
            found[key] = value.strip()
    return found


def _mode_is_set(env_path: Path) -> bool:
    """Was PA_MODE chosen (in the file or the environment), rather than defaulted to fixture?"""
    return "PA_MODE" in _env_keys(env_path) or "PA_MODE" in os.environ


def _settings_check(ctx: OnboardContext) -> SectionStatus:
    env_path = ctx.seams.env_path
    if not env_path.is_file():
        return SectionStatus("settings", False, f"no {env_path.name} yet", f"{ONBOARD} settings")
    if not ctx.settings.run_owner:
        return SectionStatus(
            "settings",
            False,
            f"{env_path.name} has no PA_RUN_OWNER",
            f"{ONBOARD} settings",
        )
    if not _mode_is_set(env_path):
        return SectionStatus(
            "settings",
            False,
            f"{env_path.name} does not set PA_MODE, so this runs in demo mode",
            f"{ONBOARD} settings",
        )
    return SectionStatus(
        "settings", True, f"{_mode_word(ctx.settings.mode.value)}, {ctx.settings.run_owner}"
    )


def _default_owner(os_user: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "", os_user.lower())[:24]
    candidate = f"owner_{cleaned}" if cleaned else "owner_me"
    return candidate if OWNER_RULE.fullmatch(candidate) else "owner_me"


def _ask_valid(
    ctx: OnboardContext,
    prompt: str,
    default: str,
    valid: Callable[[str], bool],
    rule: str,
    next_action: str,
) -> str:
    for _ in range(MAX_TRIES):
        answer = ctx.console.ask(prompt, default=default).strip()
        if valid(answer):
            return answer
        ctx.console.say(rule, kind="hint")
    raise OnboardStop(f"{prompt}: {MAX_TRIES} answers in a row were not valid", next_action)


OWNER_QUESTION = "Owner name"
MODE_QUESTION = "Use your real accounts (personal) or a safe demo (demo)?"
# What a person types for the demo mode; the settings file keeps the name the code knows.
MODE_ANSWERS = {"personal": "personal", "demo": "fixture", "fixture": "fixture"}


def _settings_run(ctx: OnboardContext) -> str:
    """Make `.env` hold PA_MODE and PA_RUN_OWNER. A new file is written whole (exclusive create,
    UTF-8, no BOM). An existing one is never rewritten: only a missing key is appended, after
    the diff is shown and the owner agrees."""
    env_path = ctx.seams.env_path
    console = ctx.console
    exists = env_path.is_file()
    keys = _env_keys(env_path) if exists else {}
    if exists:
        shown = [f"{k}={keys[k]}" for k in ("PA_MODE", "PA_RUN_OWNER") if k in keys]
        others = sorted(k for k in keys if k not in {"PA_MODE", "PA_RUN_OWNER"})
        console.say(
            f"{env_path.name} exists and is never overwritten. "
            + (", ".join(shown) if shown else "It sets neither PA_MODE nor PA_RUN_OWNER")
            + (f". Other keys (names only): {', '.join(others)}" if others else "")
        )
        if any(_SECRET_LOOKING.search(k) for k in keys):
            console.say(
                "A key here looks like a secret. Secrets belong in the keyring, not in "
                f"{env_path.name}; remove it.",
                kind="warn",
            )
    need_owner = not ctx.settings.run_owner
    need_mode = not (exists and _mode_is_set(env_path))
    if not need_owner and not need_mode:
        return _settings_check(ctx).detail
    if not ctx.interactive:
        raise OnboardStop(
            f"{env_path.name} is missing "
            + " and ".join(
                name
                for name, needed in (("PA_RUN_OWNER", need_owner), ("PA_MODE", need_mode))
                if needed
            ),
            f"{ONBOARD} settings",
        )
    owner = ctx.settings.run_owner or ""
    if not exists:
        console.say(
            f"There is no {env_path.name} file yet. It will hold only your owner name and mode."
        )
    if need_owner:
        owner = _ask_valid(
            ctx,
            OWNER_QUESTION,
            _default_owner(ctx.seams.os_user()),
            lambda text: OWNER_RULE.fullmatch(text) is not None,
            "Use 3 to 40 characters: lower-case letters, digits and underscores, starting with "
            "a letter.",
            f"{ONBOARD} settings",
        )
    mode = ctx.settings.mode.value
    if need_mode and not ctx.advanced:
        # R2: the quickstart asks the owner's name and nothing else. Real accounts are the point
        # of the program, so the mode is personal; the demo is a choice of the advanced flow.
        mode = RuntimeMode.PERSONAL.value
    elif need_mode:
        mode = _ask_valid(
            ctx,
            MODE_QUESTION,
            "personal",
            lambda text: text.lower() in MODE_ANSWERS,
            "Answer personal or demo.",
            f"{ONBOARD} settings",
        )
        mode = MODE_ANSWERS[mode.lower()]
    added = [
        *([f"PA_MODE={mode}"] if need_mode else []),
        *([f"PA_RUN_OWNER={owner}"] if need_owner else []),
    ]
    if not exists:
        _write_new_env(env_path, "".join(f"{line}\n" for line in added))
        ctx.reload_settings()
        return f"wrote {env_path.name}: {_mode_word(mode)}, owner {owner}"
    _append_to_env(ctx, added)
    ctx.reload_settings()
    return f"added {' and '.join(added)} to {env_path.name}"


def _mode_word(mode: str) -> str:
    return "demo mode" if mode == "fixture" else f"{mode} mode"


def _write_new_env(env_path: Path, text: str) -> None:
    try:
        with env_path.open("xb") as handle:  # exclusive: never replaces a file
            handle.write(text.encode())  # UTF-8, no BOM, LF
    except FileExistsError:
        raise OnboardStop(
            f"{env_path.name} appeared meanwhile and was kept", f"{ONBOARD} settings"
        ) from None
    except OSError:
        raise OnboardStop(f"{env_path.name} could not be written", f"{ONBOARD} settings") from None


def _append_to_env(ctx: OnboardContext, added: Sequence[str]) -> None:
    """Append `added` lines to an existing file after showing the diff and asking. The existing
    bytes (a BOM, CRLF line ends, comments) are kept as they are."""
    env_path, console = ctx.seams.env_path, ctx.console
    try:
        old = env_path.read_bytes()
    except OSError:
        raise OnboardStop(f"{env_path.name} could not be read", f"{ONBOARD} settings") from None
    newline = b"\r\n" if b"\r\n" in old else b"\n"
    glue = b"" if not old or old.endswith(b"\n") else newline
    addition = newline.join(line.encode() for line in added) + newline
    before = old.decode("utf-8-sig").splitlines()
    after = [*before, *added]
    console.say("This is the change to make to the file:")
    # No context lines (n=0): a neighbouring line may be a secret that must not reach the screen.
    for line in difflib.unified_diff(
        before, after, env_path.name, f"{env_path.name} (proposed)", lineterm="", n=0
    ):
        console.say(f"    {line}")
    if not console.confirm(
        f"Add {'these lines' if len(added) > 1 else 'this line'} to {env_path.name}?"
    ):
        raise OnboardStop(
            f"{env_path.name} was left unchanged",
            f"add {' and '.join(added)} to {env_path.name} yourself, or run {ONBOARD} settings",
        )
    try:
        with env_path.open("ab") as handle:
            handle.write(glue + addition)
    except OSError:
        raise OnboardStop(f"{env_path.name} could not be written", f"{ONBOARD} settings") from None


# --- doctor -----------------------------------------------------------------------------------

_INSTALLER = install_command(windows=sys.platform == "win32")
_FIXES = {
    "python": f"John AI needs Python 3.12: run {_INSTALLER} again, it finds or installs it",
    "time zone": f"run {_INSTALLER} again to reinstall the time-zone data",
    "sqlite": f"install a newer Python 3.12 (its SQLite is too old), then run {_INSTALLER} again",
    "data dir": "set PA_DATA_DIR in .env to a folder outside the repository",
    "secret store": "the Windows Credential Manager must store and read back a secret; sign in "
    "as a normal Windows user and try again",
}


def _doctor_checks(ctx: OnboardContext) -> list[Check]:
    guard = ctx.seams.guard or StorageGuard.production(repo_root=find_repo_root())
    return [
        check_python(),
        check_timezone(),
        check_sqlite(),
        check_data_dir(ctx.settings, find_repo_root()),
        *check_admission(ctx.settings, guard),
    ]


def _fix_for(failed: Check) -> str:
    """The storage row's fix names the storage checks that failed."""
    if failed.name == "storage":
        return storage_remedy_for(failed.detail)
    return _FIXES.get(failed.name, "fix it")


def _doctor_check(ctx: OnboardContext) -> SectionStatus:
    try:
        checks = _doctor_checks(ctx)
    except PaError as exc:
        return SectionStatus("doctor", False, exc.failure.message, f"{ONBOARD} doctor")
    failed = next((c for c in checks if c.status is Status.FAIL), None)
    if failed is None:
        return SectionStatus("doctor", True, CHECKS_FINE)
    fix = _fix_for(failed)
    return SectionStatus(
        "doctor", False, f"{failed.name}: {failed.detail}", f"{fix}, then run {ONBOARD} doctor"
    )


CHECKS_FINE = "Python, time zones, SQLite, secrets and storage are fine"

_DOCTOR_STATE = {
    Status.OK: StepState.DONE,
    Status.WARN: StepState.DONE,
    Status.FAIL: StepState.FAILED,
    Status.SKIP: StepState.SKIPPED,
}


def _doctor_run(ctx: OnboardContext) -> str:
    checks = _doctor_checks(ctx)
    for check in checks:
        state, detail = _DOCTOR_STATE[check.status], check.detail
        if check.status is Status.WARN:
            detail = f"warning: {detail}"
        ctx.console.step(f"doctor: {check.name}", state, detail)
    failed = next((c for c in checks if c.status is Status.FAIL), None)
    if failed is not None:
        fix = _fix_for(failed)
        raise OnboardStop(f"{failed.name}: {failed.detail}", f"{fix}, then run {ONBOARD} doctor")
    if _hosted(ctx):
        ctx.console.say(
            f"The Claude API setup is checked separately: {owner_command('doctor')}, "
            f"before {RUN_COMMAND}. It sends nothing to {HOSTED_MODEL_HOST}.",
            kind="hint",
        )
        return CHECKS_FINE
    ctx.console.say(
        f"The local model is checked separately: {owner_command('doctor', '--load')}, "
        f"before {RUN_COMMAND}.",
        kind="hint",
    )
    return CHECKS_FINE


# --- instance ---------------------------------------------------------------------------------


def _owner_entity_exists(db: Path, owner: str) -> bool:
    if not db.is_file():
        return False
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM entities WHERE owner_id = ? AND kind = ? AND display_name = ?",
            (owner, EntityKind.PERSON.value, OWNER_ENTITY_NAME),
        ).fetchone()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return row is not None


def _instance_check(ctx: OnboardContext) -> SectionStatus:
    owner = ctx.settings.run_owner
    if not owner:
        return SectionStatus("instance", False, "no owner yet", f"{ONBOARD} settings")
    if _owner_entity_exists(ctx.db, owner):
        return SectionStatus("instance", True, f"{ctx.db.name} for {owner}")
    return SectionStatus("instance", False, "no database for this owner yet", ONBOARD_INSTANCE)


def _instance_run(ctx: OnboardContext) -> str:
    report = run_setup(ctx.settings, ctx.parts(), ctx.owner)
    return (
        f"{'created' if report.database_created else 'kept'} the database for {ctx.owner} "
        f"at {report.db_path}"
    )


# --- telegram ---------------------------------------------------------------------------------

_PAIR_HINTS = {
    PairOutcome.WRONG_CODE: (
        "That code does not match. Copy it exactly as shown, capitals and digits."
    ),
    PairOutcome.REFUSED_NOT_PRIVATE: (
        "That came from a group or channel. Pairing works only in a private chat with the bot. "
        "The code is used up; "
        "a new one is made next time."
    ),
    PairOutcome.REFUSED_BOT: "That message came from a bot, not from you, so it was refused.",
    PairOutcome.REFUSED_FORWARDED: (
        "A forwarded message cannot pair. Send the code as a new message."
    ),
    PairOutcome.REFUSED_EDITED: "An edited message cannot pair. Send the code as a new message.",
    PairOutcome.REFUSED_MALFORMED: "That message could not be read as a private message.",
    PairOutcome.EXPIRED: "The code expired after 5 minutes and nothing was paired.",
    PairOutcome.LOCKED: "The attempts are used up. Run the pairing again for a new code.",
    PairOutcome.START_WITHOUT_CODE: (
        "You opened the bot without the code. Use the link above, or send /pair and the code."
    ),
    PairOutcome.IGNORED: (
        "That message is not the pairing code. Use the link above, or send /pair and the code."
    ),
}


def _verify_token(ctx: OnboardContext, token: str) -> BotIdentity | None:
    """The bot behind `token`, or None when Telegram rejects it. Anything else (no network, a
    rate limit) stops the setup without calling the token bad."""
    if not TOKEN_SHAPE.fullmatch(token):
        return None
    client = TelegramClient(token, transport=ctx.seams.transport)
    try:
        return client.get_me()
    except TelegramApiError as exc:
        if exc.category is ErrorCategory.PERMISSION_DENIED:
            return None
        raise OnboardStop(
            f"could not reach Telegram ({exc.category.value}); the token was not judged",
            ONBOARD_TELEGRAM,
        ) from None
    finally:
        client.close()


def _step_token(ctx: OnboardContext, files: TelegramFiles) -> tuple[str, BotIdentity]:
    console, secrets = ctx.console, ctx.secret_store()
    stored = secrets.get(TOKEN_KEY)
    if stored:
        bot = _verify_token(ctx, stored)
        if bot is not None:
            files.write_bot_username(bot.username)
            console.step("telegram: token", StepState.ALREADY, f"@{bot.username} answers")
            return stored, bot
        console.say(
            "The stored token was rejected by Telegram: it was revoked or replaced.", kind="warn"
        )
        if not ctx.interactive or not console.confirm("Replace it with a new token?"):
            raise OnboardStop("the stored token no longer works", ONBOARD_TELEGRAM)
    elif not ctx.interactive:
        raise OnboardStop(
            "a bot token is needed and can only be typed at a hidden prompt", ONBOARD_TELEGRAM
        )
    console.step("telegram: token", StepState.START)
    console.say(
        "Create a bot in Telegram: message @BotFather, send /newbot and follow the steps. Then "
        "paste the token it gives you. Typing is hidden and the token is stored only in the "
        "Windows Credential Manager."
    )
    for attempt in range(1, MAX_TRIES + 1):
        token = console.ask_secret("Bot token").strip()
        if not TOKEN_SHAPE.fullmatch(token):
            console.say(
                f"That does not look like a bot token (digits, a colon, then letters). "
                f"Copy all of it from @BotFather. Try {attempt} of {MAX_TRIES}.",
                kind="warn",
            )
            continue
        bot = _verify_token(ctx, token)
        if bot is None:
            console.say(
                "Telegram rejected that token: it was revoked or mistyped. Copy it again from "
                f"@BotFather. Try {attempt} of {MAX_TRIES}.",
                kind="warn",
            )
            continue
        secrets.set(TOKEN_KEY, token)
        files.write_bot_username(bot.username)
        console.step("telegram: token", StepState.DONE, f"saved for @{bot.username}")
        return token, bot
    raise OnboardStop(
        "Three tokens in a row were rejected",
        f"get a fresh token from @BotFather, then run {ONBOARD_TELEGRAM}",
    )


def _step_webhook(ctx: OnboardContext, client: TelegramClient) -> None:
    """A set webhook makes `getUpdates` fail with a conflict. The probe asks without confirming
    any update; `deleteWebhook` is idempotent and keeps pending updates."""
    console = ctx.console

    def blocked() -> bool:
        try:
            client.get_updates(None, 0)
        except TelegramApiError as exc:
            if exc.conflict:
                return True
            raise OnboardStop(
                f"could not reach Telegram ({exc.category.value})", ONBOARD_TELEGRAM
            ) from None
        return False

    was_set = blocked()
    try:
        client.delete_webhook()
    except TelegramApiError as exc:
        raise OnboardStop(
            f"Telegram refused to clear the webhook ({exc.category.value})", ONBOARD_TELEGRAM
        ) from None
    if blocked():
        raise OnboardStop(
            "another program is polling this bot; stop it (another john run, a script or a "
            "second computer), then try again",
            ONBOARD_TELEGRAM,
        )
    console.step(
        "telegram: webhook",
        StepState.DONE,
        "removed. A webhook would have blocked John AI from reading your messages."
        if was_set
        else "none set",
    )


def _step_pairing(
    ctx: OnboardContext, env: TelegramEnvironment, client: TelegramClient, bot: BotIdentity
) -> TelegramBinding:
    console, secrets = ctx.console, ctx.secret_store()
    try:
        existing = load_binding(secrets)
    except PaError:
        existing = None
        console.say("The stored pairing is unreadable; pairing again.", kind="warn")
    if existing is not None and existing.bot_id == bot.bot_id:
        console.step(
            "telegram: pairing", StepState.ALREADY, f"paired with {mask_account(existing.user_id)}"
        )
        return existing
    if existing is not None:
        console.say(
            "The stored pairing belongs to another bot than this token; pairing again.", kind="warn"
        )
    if not ctx.interactive:
        raise OnboardStop(
            "pairing needs you to open a link in Telegram while this waits", ONBOARD_TELEGRAM
        )
    session = PairingSession(env.clock)
    console.step("telegram: pairing", StepState.START)
    console.say("Open this link in Telegram, then press Start:")
    console.say(f"    https://t.me/{bot.username}?start={session.code}", kind="link")
    console.say(
        f"Or, in a private chat with @{bot.username}, send exactly: /pair {session.code}  "
        "(valid 5 minutes, 5 attempts)",
        kind="command",
    )
    files = TelegramFiles(env.data_dir, bot.bot_id)

    def hint(outcome: PairOutcome) -> None:
        text = _PAIR_HINTS.get(outcome)
        if text is not None:
            console.say(f"    {text}", kind="hint")

    try:
        user_id, chat_id = pair_owner(
            client,
            session,
            files,
            clock=env.clock,
            on_wait=lambda left: console.countdown("Waiting for you in Telegram", left),
            on_outcome=hint,
            retry_command=ONBOARD_TELEGRAM,
        )
    except TelegramApiError as exc:
        raise OnboardStop(
            f"could not reach Telegram while waiting ({exc.category.value})", ONBOARD_TELEGRAM
        ) from None
    except PaError as exc:
        if exc.category is ErrorCategory.APPROVAL_EXPIRED:
            raise OnboardStop(
                "the code expired after 5 minutes and nothing was paired. If nothing arrived, "
                f"check that you opened @{bot.username} (not a different bot) in a private "
                "chat; a new code is made next time",
                ONBOARD_TELEGRAM,
            ) from None
        raise OnboardStop(
            f"{exc.failure.message}. Open the link from a private chat with @{bot.username}",
            ONBOARD_TELEGRAM,
        ) from None
    binding = TelegramBinding(user_id=user_id, chat_id=chat_id, bot_id=bot.bot_id)
    secrets.set(BINDING_KEY, binding.to_json())
    files.write_bot_username(bot.username)
    console.step(
        "telegram: pairing",
        StepState.DONE,
        f"paired with {mask_account(binding.user_id)}. Only this account can control John AI.",
    )
    return binding


def _step_connect(ctx: OnboardContext, binding: TelegramBinding) -> None:
    console = ctx.console
    connection_id = telegram_connection_id(binding.bot_id)
    if connection_state(ctx.db, connection_id) == "active":
        console.step("telegram: connection", StepState.ALREADY, "Telegram is connected")
        return
    from pa.ops.runtime import open_runtime_store  # the runtime pulls in the model libraries

    with ExitStack() as stack:
        store, _, _ = open_runtime_store(ctx.settings, ctx.parts(), ctx.db, stack, ctx.clock.now())
        asyncio.run(
            connect_provider(
                "telegram",
                store=store,
                clock=ctx.clock,
                owner=ctx.owner,
                mode=ctx.settings.mode,
                data_dir=ctx.settings.data_dir,
                secrets=ctx.secret_store(),
            )
        )
    console.step("telegram: connection", StepState.DONE, "Telegram connected")


def _step_setup_message(
    ctx: OnboardContext, binding: TelegramBinding, token: str, env: TelegramEnvironment
) -> None:
    """One content-free message through the ordinary notice path: proposed, claimed, sent once,
    receipted. The intent key is per paired chat, so running this again never sends another."""
    console = ctx.console
    state = setup_message_state(ctx.db, binding)
    if state in {"confirmed", "unknown"}:
        detail = "already sent" if state == "confirmed" else "sent before; delivery unknown"
        console.step("telegram: setup message", StepState.ALREADY, detail)
        return
    ctx_trusted = issue_trusted_context(ctx.owner, TrustedChannel.CLI, ctx.settings.mode)
    connection_id = telegram_connection_id(binding.bot_id)
    client = TelegramClient(token, transport=env.transport, owner_chat_id=binding.chat_id)
    try:
        adapter = TelegramOwnerChannel(client, binding, connection_id, ctx.clock)
        payload = notify_owner_payload(
            ctx.owner, target=adapter.chat_id, text=SETUP_TEXT, template=SETUP_TEMPLATE
        )
        with ExitStack() as stack:
            from pa.ops.runtime import open_runtime_store

            store, _, _ = open_runtime_store(
                ctx.settings, ctx.parts(), ctx.db, stack, ctx.clock.now()
            )
            now = ctx.clock.now()
            proposed = ActionService(store).propose(
                ctx_trusted,
                payload,
                intent_key=setup_intent_key(binding),
                now=now,
                target_connection_id=connection_id,
            )
            action_id = proposed.proposal.action_id
            if proposed.state is ActionState.READY:
                result = Outbox(store).dispatch(ctx_trusted, action_id, adapter, now)
            elif proposed.state is ActionState.KNOWN_NOT_SENT:
                result = Outbox(store).retry_known_not_sent(ctx_trusted, action_id, adapter, now)
            else:
                console.step("telegram: setup message", StepState.ALREADY, "handled before")
                return
    finally:
        client.close()
    if result.outcome is DispatchOutcome.CONFIRMED:
        console.step("telegram: setup message", StepState.DONE, "sent to your Telegram chat")
    elif result.outcome is DispatchOutcome.UNKNOWN:
        console.step(
            "telegram: setup message",
            StepState.DONE,
            "sent, but Telegram's answer was lost; it will not be sent again",
        )
    else:
        raise OnboardStop(
            "Telegram did not accept the setup message (nothing was sent)", ONBOARD_TELEGRAM
        )


def _telegram_check(ctx: OnboardContext) -> SectionStatus:
    try:
        env = ctx.telegram_env()
    except OnboardStop as stop:
        return SectionStatus("telegram", False, stop.message, stop.next_action)
    pieces = telegram_pieces(env, telegram_db_path(env), probe=False)
    missing = next((p for p in pieces if not p.ok), None)
    if missing is None:
        return SectionStatus("telegram", True, _telegram_detail(ctx))
    return SectionStatus(
        "telegram", False, f"{missing.name}: {missing.detail}", missing.next_action
    )


FIXTURE_TELEGRAM_NOTE = (
    "Demo mode keeps your Google and WhatsApp accounts out, but this step uses a real "
    "Telegram bot: the token and the pairing are stored in your Windows keyring, which demo and "
    "personal mode share."
)


def _telegram_run(ctx: OnboardContext) -> str:
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", ONBOARD_INSTANCE)
    if ctx.settings.mode is RuntimeMode.FIXTURE:
        ctx.console.say(FIXTURE_TELEGRAM_NOTE, kind="warn")
    env = ctx.telegram_env()
    files = TelegramFiles(ctx.settings.data_dir)
    token, bot = _step_token(ctx, files)
    client = TelegramClient(token, transport=ctx.seams.transport)
    try:
        _step_webhook(ctx, client)
        binding = _step_pairing(ctx, env, client, bot)
    finally:
        client.close()
    _step_connect(ctx, binding)
    _step_setup_message(ctx, binding, token, env)
    return f"@{bot.username} is paired, connected and has said hello"


# --- model (Ollama) ---------------------------------------------------------------------------

MAX_MODEL_RETRIES = 20  # a bounded loop: every Enter is one retry


def _model_state(ctx: OnboardContext) -> tuple[SectionStatus, bool]:
    """Is the local model usable? Also whether the server itself is unreachable (the one case
    where waiting for the owner to start it helps). Loopback only, never a model load."""
    settings = ctx.settings
    if _hosted(ctx):
        return _hosted_model_state(ctx), False  # never asks Ollama, never prompts about it
    host = check_ollama_host(settings)
    if host.status is Status.FAIL:
        return (
            SectionStatus(
                "model",
                False,
                host.detail,
                f"set PA_OLLAMA_URL in .env to a loopback address, then run {ONBOARD} model",
            ),
            False,
        )
    with httpx.Client(
        base_url=settings.ollama_url,
        timeout=2.0,
        transport=ctx.seams.ollama_transport,
        trust_env=False,
    ) as client:
        checks = check_ollama(settings, client, load=False)
    failed = next((c for c in checks if c.status is Status.FAIL), None)
    if failed is None:
        return SectionStatus("model", True, f"{settings.agent_model} is ready"), False
    if failed.name == "ollama server":
        return (
            SectionStatus(
                "model",
                False,
                f"Ollama is not reachable at {display_url(settings.ollama_url)}",
                f"start the Ollama app, then run {ONBOARD} model",
            ),
            True,
        )
    missing = failed.name == "agent model"
    return (
        SectionStatus(
            "model",
            False,
            f"{settings.agent_model} is not installed"
            if missing
            else f"{failed.name}: {scrub_url(failed.detail, settings.ollama_url)}",
            f"run: ollama pull qwen3.5:4b ; ollama create {settings.agent_model} -f "
            f"models/Modelfile ; then {ONBOARD} model",
        ),
        False,
    )


def _model_check(ctx: OnboardContext) -> SectionStatus:
    return _model_state(ctx)[0]


def _model_run(ctx: OnboardContext) -> str:
    """Telegram does not depend on Ollama. When the server is down, say so in one line and wait
    in place for the owner to start it; they can also skip it (the summary then lists the model
    as to do)."""
    console = ctx.console
    for _ in range(MAX_MODEL_RETRIES):
        status, unreachable = _model_state(ctx)
        if status.done:
            return status.detail
        if not (unreachable and ctx.interactive):
            raise OnboardStop(status.detail, status.next_action)
        answer = console.ask(
            "Ollama is not running. Start the Ollama app, then press Enter to retry (type skip to "
            "continue without it)",
            default="",
        )
        if answer.strip().lower() == "skip":
            raise OnboardStop(status.detail, status.next_action)
    raise OnboardStop(
        "Ollama still does not answer", f"start the Ollama app, then run {ONBOARD} model"
    )


# --- google (Gmail and Google Calendar) -------------------------------------------------------

GOOGLE_PROVIDER_NAMES = ("gmail", "google_calendar")
GOOGLE_CLIENT_QUESTION = "Path to the downloaded Google client file"
GOOGLE_NOT_CONNECTED = "Gmail and Google Calendar not connected"


def _google_states(ctx: OnboardContext) -> dict[str, str]:
    """The state of the owner's Gmail and Calendar connections."""
    return _provider_states(ctx, GOOGLE_PROVIDER_NAMES)


def _provider_states(ctx: OnboardContext, providers: Sequence[str]) -> dict[str, str]:
    """The state of the owner's connections to `providers`, read from the database without
    opening it for writing. Empty before there is a database or an owner."""
    owner = ctx.settings.run_owner
    db = ctx.db
    if not owner or not db.is_file():
        return {}
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return {}
    try:
        marks = ", ".join("?" for _ in providers)  # placeholders only; the values are bound
        rows = conn.execute(
            "SELECT provider, state FROM connections WHERE owner_id = ? AND provider IN "  # noqa: S608
            f"({marks}) AND state <> 'forgotten'",
            (owner, *providers),
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return {str(provider): str(state) for provider, state in rows}


def _google_check(ctx: OnboardContext) -> SectionStatus:
    states = _google_states(ctx)
    if all(states.get(name) == "active" for name in GOOGLE_PROVIDER_NAMES):
        return SectionStatus("google", True, "Gmail and Google Calendar connected", required=False)
    return SectionStatus("google", False, GOOGLE_NOT_CONNECTED, f"{ONBOARD} google", required=False)


def _has_forgotten_google(ctx: OnboardContext) -> bool:
    owner = ctx.settings.run_owner
    if not owner or not ctx.db.is_file():
        return False
    try:
        return bool(_stored_google_connections(ctx.db, owner)[1])
    except PaError:
        return False


def _google_check_stored_sign_in(ctx: OnboardContext, secrets: SecretStore) -> None:
    """A stored refresh token is not proof of a sign-in: Google's Testing mode expires it after
    seven days. One refresh attempt decides. Accepted: carry on. `invalid_grant`: show why, offer
    to clear only that sign-in (default No) so the consent below replaces it. Anything else
    (network, 5xx, unknown) proves nothing about the token, so stop with the reason."""
    fix = owner_command("google", "consent")
    try:
        asyncio.run(check_stored_sign_in(secrets, ctx.seams.google_transport))
    except SignInExpired as dead:
        reason = dead.failure.message
        ctx.console.say(reason, kind="hint")
        # Forgotten Google connections with no account on record: the next consent would accept
        # any account, so the clear is not offered here (same reasoning as `john google consent`).
        if _has_forgotten_google(ctx):
            raise OnboardStop(reason, fix) from None
        if not ctx.console.confirm(
            "Clear the expired Google sign-in and sign in again?", default=False
        ):
            raise OnboardStop(reason, fix) from None
        try:
            clear_expired_sign_in(secrets, dead.refresh_token)
        except PaError as changed:
            raise OnboardStop(changed.failure.message, fix) from None
        ctx.console.say("Cleared the expired sign-in; your Google client is kept.", kind="hint")
    except PaError as exc:
        raise OnboardStop(exc.failure.message, f"{ONBOARD} google") from None


def _google_run(ctx: OnboardContext) -> str:
    """Import the owner's desktop OAuth client, consent in the browser, connect both sources.
    Every step is the existing command (`pa google import-client`, `pa google consent`,
    `pa connect`) and is skipped when its result is already there, so the section resumes. The
    client file's path is typed here; its contents and the tokens go to the keyring only."""
    console, seams = ctx.console, ctx.seams
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", ONBOARD_INSTANCE)
    if not ctx.interactive:  # a client file path and a browser sign-in need the owner
        raise OnboardStop("Google needs you at the keyboard", f"{ONBOARD} google")
    if ctx.settings.mode is RuntimeMode.FIXTURE and not seams.synthetic:
        raise OnboardStop(
            "demo mode never connects a real Google account: it skips the storage checks",
            f"set PA_MODE=personal in {seams.env_path.name}, then run {ONBOARD} google",
        )
    secrets = ctx.secret_store()
    if secrets.get(CLIENT_ID_KEY) is None:
        console.say(
            "Create a Desktop app OAuth client in your own Google Cloud project, download its "
            "JSON file and give its path here (docs/setup.md, section 5.1).",
            kind="hint",
        )
        path = console.ask(GOOGLE_CLIENT_QUESTION, default="").strip().strip('"')
        if not path:
            raise OnboardStop("no client file was given", f"{ONBOARD} google")
        try:
            tail = import_client(Path(path), secrets)
        except PaError as exc:
            raise OnboardStop(exc.failure.message, f"{ONBOARD} google") from None
        console.step("google: client", StepState.DONE, f"Imported the client ending ...{tail}")
        console.say("Delete the downloaded client file now; it is no longer needed.", kind="hint")
    if secrets.get(REFRESH_TOKEN_KEY) is not None:
        _google_check_stored_sign_in(ctx, secrets)
    if secrets.get(REFRESH_TOKEN_KEY) is None:
        console.step("google: consent", StepState.START, "Waiting for Google in your browser")
        consent = argparse.Namespace(
            google_command="consent", db=ctx.db, owner=ctx.owner, replace_recorded_account=False
        )
        code = run_google_command(
            consent,
            lambda line: console.say(line),
            secret_store=secrets,
            transport=seams.google_transport,
            opener=seams.google_opener,
        )
        if code != 0:
            raise OnboardStop("Google did not finish the sign-in", f"{ONBOARD} google")
        console.step("google: consent", StepState.DONE, "Signed in with Google")
    onboarding = OnboardingSeams(
        secrets=secrets,
        principals=seams.google_principals,
        guard=seams.guard,
        clock=ctx.clock,
        synthetic=seams.synthetic,
        transport=seams.google_transport,
    )
    for provider in GOOGLE_PROVIDER_NAMES:
        if _google_states(ctx).get(provider) == "active":
            continue
        connect = argparse.Namespace(
            command="connect",
            provider=provider,
            owner=None,
            db=None,
            list_chats=False,
            chat=[],
            remove=[],
        )
        lines: list[str] = []
        code = run_onboarding_command(connect, ctx.settings, lines.append, onboarding)
        if code != 0:
            said = lines[-1][:240] if lines else "see the log"  # a typed reason, never a secret
            raise OnboardStop(
                f"{provider.replace('_', ' ')} could not be connected: {said}", f"{ONBOARD} google"
            )
        console.step(f"google: {provider}", StepState.DONE, "Connected")
    return "Gmail and Google Calendar connected"


# --- sources (the umbrella over google, D11.7c) -----------------------------------------------

SOURCES_QUESTION = "Connect Gmail and Google Calendar now?"
# What John AI cannot see without each account (P9): (provider, name, what it would read).
CANNOT_SEE: tuple[tuple[str, str, str], ...] = (
    ("gmail", "Gmail", "your mail"),
    ("google_calendar", "Google Calendar", "your calendar"),
    ("whatsapp", "WhatsApp", "your chats"),
)
_SOURCE_KIND = {"gmail": "email", "google_calendar": "calendar", "whatsapp": "whatsapp"}


WHATSAPP_QUESTION = "Connect WhatsApp now?"
EXCLUDE_QUESTION = "Chats to leave out, for example 1 3"
WHATSAPP_COMMAND = command_for_source("whatsapp")  # john whatsapp pair
WHATSAPP_ONBOARD = f"{ONBOARD} whatsapp"
PICKER_SHOWN = 4
PAIR_TIMEOUT_S = 240.0
PAIR_LINGER_S = 60.0
TEST_DAYS = 30


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _whatsapp_connected(ctx: OnboardContext) -> bool:
    return _provider_states(ctx, ("whatsapp",)).get("whatsapp") == "active"


def _sources_check(ctx: OnboardContext) -> SectionStatus:
    google, whatsapp = _google_check(ctx).done, _whatsapp_connected(ctx)
    if google and whatsapp:
        return SectionStatus(
            "sources", True, "Gmail, Google Calendar and WhatsApp connected", required=False
        )
    if google:
        return SectionStatus(
            "sources",
            False,
            "Gmail and Google Calendar connected; WhatsApp not connected: John AI cannot see "
            "your chats",
            WHATSAPP_ONBOARD,
            required=False,
        )
    return SectionStatus(
        "sources",
        False,
        "not connected: John AI cannot see your mail or your calendar",
        _demo_sources_fix(ctx) or command_for_source("email"),
        required=False,
    )


def _demo_sources_fix(ctx: OnboardContext) -> str | None:
    """In demo mode `john onboard google` refuses too, so pointing there is a dead end: the one
    action that connects a real account is switching to personal mode. None outside demo mode."""
    if ctx.settings.mode is RuntimeMode.FIXTURE and not ctx.seams.synthetic:
        return f"set PA_MODE=personal in {ctx.seams.env_path.name}, then run {ONBOARD} sources"
    return None


def _sources_run(ctx: OnboardContext) -> str:
    """Offer the Google accounts, then WhatsApp. A no ends the step as a to-do row (never a failed
    run): the summary then says what John AI cannot see and which command connects it. The two
    offers are independent: declining Google still offers WhatsApp."""
    status = _sources_check(ctx)
    if status.done:
        return status.detail
    demo_fix = _demo_sources_fix(ctx)
    if demo_fix is not None:
        raise OnboardStop("demo mode uses demo sources, never your accounts", demo_fix)
    fix = command_for_source("email")
    if not ctx.interactive:
        raise OnboardStop(status.detail, fix)
    stopped: OnboardStop | None = None
    if not _google_check(ctx).done:
        ctx.console.say(
            "Without them John AI cannot see your mail or your calendar. It only reads there; "
            "the sign-in stays on this computer.",
            kind="hint",
        )
        if ctx.console.confirm(SOURCES_QUESTION, default=False):
            try:
                _google_run(ctx)
            except OnboardStop as stop:
                stopped = stop
        else:
            stopped = OnboardStop(status.detail, fix)
    if not _whatsapp_connected(ctx):
        try:
            _whatsapp_run(ctx)
        except OnboardStop as stop:
            stopped = stopped or stop
    if stopped is not None:
        raise stopped
    return _sources_check(ctx).detail


# --- WhatsApp (D11.7d, AD-31) -----------------------------------------------------------------


def _whatsapp_check(ctx: OnboardContext) -> SectionStatus:
    if _whatsapp_connected(ctx):
        return SectionStatus("whatsapp", True, "WhatsApp connected", required=False)
    return SectionStatus(
        "whatsapp",
        False,
        "WhatsApp not connected: John AI cannot see your chats",
        WHATSAPP_ONBOARD,
        required=False,
    )


def _whatsapp_copy(days: int) -> str:
    kept = (
        f"drops the message text {days} days after it has been read"
        if days
        else "drops the message text as soon as it has been read"
    )
    return (
        "John AI reads every chat on your account, groups included, and never sends a WhatsApp "
        "message. It keeps what each chat tells it (tasks, plans, people, preferences) and "
        f"{kept}. It links like WhatsApp Web, through an unofficial bridge: WhatsApp may "
        "restrict accounts that use one."
    )


def _pair_whatsapp(
    data_dir: Path,
    emit: Callable[[str], None],
    render_qr: Callable[[bytes], None],
    settings: Settings,
) -> int:
    """`john whatsapp pair` with the QR drawn by the console: the same command, the same storage
    gate, only the drawing callback is the console's."""
    from pa.connectors.neonize_bridge import run_whatsapp_pair_command

    return run_whatsapp_pair_command(
        data_dir,
        emit,
        timeout_s=PAIR_TIMEOUT_S,
        linger_s=PAIR_LINGER_S,
        settings=settings,
        render_qr=render_qr,
    )


RECONNECT_LINGER_S = 30.0


def _reconnect_whatsapp(data_dir: Path, emit: Callable[[str], None], settings: Settings) -> int:
    """Reconnect the linked session without a QR code and without writing a log row, only to
    record which account is the owner's and the chat names."""
    from pa.connectors.neonize_bridge import run_whatsapp_pair_command

    return run_whatsapp_pair_command(
        data_dir,
        emit,
        timeout_s=PAIR_TIMEOUT_S,
        linger_s=RECONNECT_LINGER_S,
        settings=settings,
        identity_only=True,
    )


def _scrub_bridge_text(data_dir: Path) -> None:
    """Blank every logged message text. Run when the step is abandoned between linking and the
    registration: the history WhatsApp sent on linking must not stay readable in `bridge.db` for
    chats the owner may have meant to leave out. The rows stay as metadata; chats are read from
    now on."""
    if not log_path(data_dir).is_file():
        return
    log = BridgeLog(log_path(data_dir))
    try:
        log.scrub_through(log.last_allocated_seq())
    finally:
        log.close()


def _whatsapp_linked(data_dir: Path) -> bool:
    """A bridge log with chats in it: the phone linked this computer before (a run that stopped at
    the picker resumes there instead of drawing a second QR code)."""
    if not log_path(data_dir).is_file():
        return False
    try:
        return bool(chat_rows(data_dir))
    except (PaError, OSError, sqlite3.Error):
        return False


def _parse_choice(answer: str, count: int) -> tuple[int, ...] | None:
    """The numbers typed at the picker (`1 3`, `1,3`), each in 1..count; None when any is not."""
    picked: list[int] = []
    for token in answer.replace(",", " ").split():
        if not token.isdecimal() or not 1 <= int(token) <= count:
            return None
        if int(token) not in picked:
            picked.append(int(token))
    return tuple(picked)


def _chat_line(number: int, row: ChatRow) -> str:
    kind = "group" if row.is_group else "chat"
    return (
        f"{number:>3}  {kind:<5} {row.short}  {chat_label(row)}  "
        f"{_plural(row.events, 'message', 'messages')}"
    )


CHECKLIST_TITLE = "Is there a chat John AI should never read?"
PICKER_REF_HINT = (
    "Names come from WhatsApp and can imitate each other; the short reference (chat_...) is the "
    "one that identifies a chat."
)


def _checklist_row(row: ChatRow) -> str:
    kind = "group" if row.is_group else "chat"
    return f"{kind:<5} {row.short}  {chat_label(row)}  {_plural(row.events, 'message', 'messages')}"


def _pick_exclusions(ctx: OnboardContext, rows: Sequence[ChatRow]) -> tuple[ChatRow, ...]:
    """Show the chats, busiest first, and ask which to leave out. Enter or 0 leaves none out; `m`
    shows the rest. Every chat is read unless it is named here (AD-31): nothing is picked to opt
    in."""
    console = ctx.console
    ordered = sorted(rows, key=lambda row: (-row.events, row.short))
    console.say(PICKER_REF_HINT, kind="hint")
    # A console with keyboard menus (D11.9d) offers a checklist of every chat instead of the typed
    # numbers; it gives back the same rows the typed `1 3` would. None: ask the typed question.
    checklist: Callable[[str, Sequence[str]], tuple[int, ...] | None] | None = getattr(
        console, "check_many", None
    )
    if callable(checklist):
        marked = checklist(CHECKLIST_TITLE, [_checklist_row(row) for row in ordered])
        if marked is not None:
            return tuple(ordered[index] for index in marked)
    shown = min(PICKER_SHOWN, len(ordered))
    console.say("Is there a chat John AI should never read? Busiest first:", kind="hint")
    for number, row in enumerate(ordered[:shown], start=1):
        console.say(_chat_line(number, row))
    more = len(ordered) - shown
    if more:
        console.say(f"+{more} more: type m to see them", kind="hint")
    console.say("Press Enter for none.", kind="hint")
    for attempt in range(1, MAX_TRIES + 1):
        answer = console.ask(EXCLUDE_QUESTION).strip().lower()
        if answer in {"", "0"}:
            return ()
        if answer == "m":
            for number, row in enumerate(ordered, start=1):
                console.say(_chat_line(number, row))
            continue
        chosen = _parse_choice(answer, len(ordered))
        if chosen is not None:
            return tuple(ordered[number - 1] for number in chosen)
        console.say(
            f"Type the numbers of the chats, for example 1 3, or press Enter. "
            f"Try {attempt} of {MAX_TRIES}.",
            kind="warn",
        )
    raise OnboardStop("The chats to leave out were not understood", WHATSAPP_ONBOARD)


def _count_whatsapp(ctx: OnboardContext, days: int = TEST_DAYS) -> int:
    """Messages of the last `days` days in the bridge log, without the chats the owner left out.
    Counts only: no text is read into the answer."""
    data_dir = ctx.settings.data_dir
    left_out = ChatExclusions(whatsapp_dir(data_dir)).chats
    since = ctx.clock.now() - timedelta(days=days)
    log = BridgeLog(log_path(data_dir))
    try:
        total = 0
        after: int | None = None
        while True:
            page = log.read(after, 500)
            if not page.events:
                return total
            total += sum(
                1
                for event in page.events
                if event.kind.value == "message"
                and event.chat_id not in left_out
                and event.sent_at is not None
                and event.sent_at >= since
            )
            after = page.events[-1].seq
    finally:
        log.close()


def _whatsapp_run(ctx: OnboardContext) -> str:
    """Link WhatsApp as a linked device, read every chat, leave out the chats the owner names and
    register the connection. The exclusions are written before the connection exists, so no chat
    the owner left out is ever read (AD-31). Optional: the default answer is no."""
    console, seams = ctx.console, ctx.seams
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", ONBOARD_INSTANCE)
    status = _whatsapp_check(ctx)
    if status.done:
        return status.detail
    if not ctx.interactive:  # scanning a code and picking chats need the owner
        raise OnboardStop("WhatsApp needs you at the keyboard", WHATSAPP_ONBOARD)
    if ctx.settings.mode is RuntimeMode.FIXTURE and not seams.synthetic:
        raise OnboardStop(
            "demo mode never connects a real WhatsApp account: it skips the storage checks",
            f"set PA_MODE=personal in {seams.env_path.name}, then run {WHATSAPP_ONBOARD}",
        )
    data_dir = ctx.settings.data_dir
    console.say(_whatsapp_copy(ctx.settings.chat_body_days), kind="hint")
    if not console.confirm(WHATSAPP_QUESTION, default=False):
        raise OnboardStop(status.detail, WHATSAPP_ONBOARD)
    ChatNames(whatsapp_dir(data_dir)).clear_erased()  # connecting again starts the names afresh
    if _whatsapp_linked(data_dir) and read_own_identity(data_dir):
        console.step("whatsapp: linked", StepState.ALREADY, "this computer is already linked")
    elif _whatsapp_linked(data_dir):
        # Linked before this version: reconnect once so the bridge records which account is
        # yours and the names of your chats, which the log does not hold.
        if lock_is_held(ctx.db):
            raise OnboardStop(
                RUN_ACTIVE_MESSAGE,
                f"stop john run (Ctrl-C in its window), then run {WHATSAPP_ONBOARD}",
            )
        console.say(
            "Reconnecting to the linked WhatsApp to learn which account is yours and the names of "
            "your chats. It shows no QR code (if the link was lost, it stops and tells you to "
            "run john whatsapp pair), reads no messages into John AI and takes about half a "
            "minute. John run must not be running.",
            kind="hint",
        )
        reconnect = seams.whatsapp_reconnect or _reconnect_whatsapp
        redo: list[str] = []
        if reconnect(data_dir, redo.append, ctx.settings) != 0:
            raise OnboardStop(
                f"WhatsApp did not reconnect: {redo[-1] if redo else 'no answer from the bridge'}",
                WHATSAPP_COMMAND,
            )
        console.step("whatsapp: linked", StepState.DONE, "reconnected to the linked WhatsApp")
    else:
        can_draw, draw = _hook(console, "can_draw_qr"), _hook(console, "draw_qr")
        if can_draw is None or draw is None or not can_draw():
            console.say(
                "This terminal cannot draw the QR code. Run john whatsapp pair in Windows "
                "Terminal.",
                kind="warn",
            )
            raise OnboardStop("WhatsApp is not linked", WHATSAPP_COMMAND)
        console.say(
            "On your phone, open WhatsApp, then Settings, Linked devices, Link a device, and "
            "scan this code:",
            kind="hint",
        )
        lines: list[str] = []
        pair = seams.whatsapp_pair or _pair_whatsapp

        def show(payload: bytes) -> None:
            draw(payload)

        try:
            code = pair(data_dir, lines.append, show, ctx.settings)
        except KeyboardInterrupt:
            _scrub_bridge_text(data_dir)  # history may already be logged: fail closed
            raise
        if code != 0:
            _scrub_bridge_text(data_dir)
            raise OnboardStop(
                f"WhatsApp did not link: {lines[-1] if lines else 'no answer from the bridge'}",
                WHATSAPP_COMMAND,
            )
        console.step("whatsapp: linked", StepState.DONE, "this computer is now a linked device")
    try:
        rows = chat_rows(data_dir)
        console.step(
            "whatsapp: chats",
            StepState.DONE,
            f"John AI saw {_plural(len(rows), 'chat', 'chats')} and will read all of them",
        )
        if rows:
            left_out = _pick_exclusions(ctx, rows)
            for row in left_out:
                set_chat_excluded(data_dir, row.ref, True)
            if left_out:
                console.step(
                    "whatsapp: left out",
                    StepState.DONE,
                    f"{_plural(len(left_out), 'chat', 'chats')}. John AI never reads "
                    f"{'it' if len(left_out) == 1 else 'them'}.",
                )
    except (OnboardStop, KeyboardInterrupt, PaError, OSError, sqlite3.Error):
        # Fail closed: abandoned here, the history WhatsApp sent on linking would stay in the
        # bridge log as text for chats the owner may have meant to leave out.
        _scrub_bridge_text(data_dir)
        console.say(
            "The history from linking was cleared. Run john onboard whatsapp again: John AI "
            "reads your chats from now on.",
            kind="hint",
        )
        raise
    onboarding = OnboardingSeams(
        secrets=ctx.secret_store(),
        principals=seams.google_principals,
        guard=seams.guard,
        clock=ctx.clock,
        synthetic=seams.synthetic,
    )
    connect = argparse.Namespace(
        command="connect",
        provider="whatsapp",
        owner=None,
        db=None,
        list_chats=False,
        chat=[],
        remove=[],
    )
    said: list[str] = []
    if run_onboarding_command(connect, ctx.settings, said.append, onboarding) != 0:
        raise OnboardStop(
            f"WhatsApp could not be connected: {said[-1] if said else 'see the log'}",
            WHATSAPP_ONBOARD,
        )
    try:
        count = _count_whatsapp(ctx)
    except (BridgeError, PaError, OSError, sqlite3.Error):
        console.step("whatsapp: test", StepState.WARNED, "John AI could not count the messages")
    else:
        what = "no messages" if count == 0 else _plural(count, "message", "messages")
        console.step(
            "whatsapp: test",
            StepState.DONE,
            f"{what} from the last {TEST_DAYS} days {'is' if count == 1 else 'are'} ready for "
            "John AI when it runs",
        )
    return "WhatsApp connected"


# --- skills (the three groups, no question, D11.7d) -------------------------------------------


@dataclass(frozen=True, slots=True)
class SkillGroups:
    """The skills in the three groups of the step: built in, written by John AI, installed by
    the owner. Names only; a skill never adds a tool."""

    built_in: tuple[str, ...]
    by_john: tuple[str, ...] = ()
    by_you: tuple[str, ...] = ()


def _skill_groups(ctx: OnboardContext) -> SkillGroups:
    if ctx.seams.skill_groups is not None:
        return ctx.seams.skill_groups(ctx)
    built_in = tuple(skill.name for skill in shipped_skills())
    owner, db = ctx.settings.run_owner, ctx.db
    if not owner or not db.is_file():
        return SkillGroups(built_in)
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return SkillGroups(built_in)
    try:
        rows = conn.execute(
            "SELECT name, disabled_at FROM chat_skills WHERE owner_id = ? ORDER BY name", (owner,)
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    # A skill the owner turned off is still listed, marked, so the list matches `/skills`.
    return SkillGroups(
        built_in, tuple(f"{row[0]} (off)" if row[1] is not None else str(row[0]) for row in rows)
    )


def _skills_check(ctx: OnboardContext) -> SectionStatus:
    return SectionStatus("skills", True, f"{len(shipped_skills())} built in", required=False)


def _skills_run(ctx: OnboardContext) -> str:
    """List the skills in their three groups and ask nothing: a skill adds no tool, and the chat
    agent writes its own text skills when asked (AD-30), so there is no choice to make here."""
    console = ctx.console
    console.say(
        "Skills are short notes that tell John AI which tool to use and when, for example for "
        '"what do I have this week?".',
        kind="hint",
    )
    console.say(
        "A skill never gives John AI a new tool: it can only reveal tools John AI already has. "
        "John AI may write text-only skills of its own; you can read, turn off and delete them.",
        kind="hint",
    )
    groups = _skill_groups(ctx)
    state = _web_state(ctx)
    why = "turned off in .env" if state is WebSearchState.OFF else "not set up"
    built = ", ".join(
        f"{name} ({why})" if name == "web-search" and state is not WebSearchState.ON else name
        for name in groups.built_in
    )
    console.step("skills: built in", StepState.DONE, built)
    if groups.by_john:
        console.step("skills: by john", StepState.DONE, ", ".join(groups.by_john))
    else:
        console.step(
            "skills: by john",
            StepState.SKIPPED,
            "none yet: it writes one when you teach it a routine",
        )
    if groups.by_you:
        console.step("skills: by you", StepState.DONE, ", ".join(groups.by_you))
    else:
        console.step("skills: by you", StepState.SKIPPED, "none installed")
    console.say(
        "Calendar: when you ask, John AI adds, moves or deletes events in your main Google "
        "Calendar, with no separate approval. It asks with one button first when it read a "
        "message or page in that turn, or when the event has guests. Nobody is invited or "
        "emailed.",
        kind="hint",
    )
    if _google_states(ctx).get("google_calendar") != "active":
        console.step("skills: calendar", StepState.SKIPPED, "off: it needs Google Calendar first")
    elif _calendar_changes_enabled(ctx):
        console.step(
            "skills: calendar", StepState.DONE, "John AI can change your calendar when you ask"
        )
    else:
        console.step(
            "skills: calendar", StepState.WARNED, "Google does not allow changes to events yet"
        )
        console.say(owner_command("google", "consent"), kind="command")
    return f"{len(groups.built_in)} built in"


def _cannot_see(ctx: OnboardContext) -> tuple[tuple[str, str], ...]:
    """(what John AI cannot see, the command that connects it) for every account that is not
    connected, read from the database and the setup table (P9)."""
    states = _provider_states(ctx, tuple(provider for provider, _, _ in CANNOT_SEE))
    return tuple(
        (f"{name}: John AI cannot see {what}", command_for_source(_SOURCE_KIND[provider]))
        for provider, name, what in CANNOT_SEE
        if states.get(provider) != "active"
    )


def _calendar_changes_enabled(ctx: OnboardContext) -> bool:
    try:
        return check_calendar_changes(ctx.secret_store()).status is Status.OK
    except OnboardStop:
        return False  # no secret store here: the consent hint is the useful thing to say


# --- travel -----------------------------------------------------------------------------------

TRAVEL_COMMAND = f"{ONBOARD} travel"


def _departure_set(ctx: OnboardContext) -> str | None:
    """The departure airport the owner stated, read from the database without opening it for
    writing, or None before there is a database, an owner or a value."""
    owner = ctx.settings.run_owner
    db = ctx.db
    if not owner or not db.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT json_extract(payload_json, '$.value') FROM fact_changes c"
            " WHERE owner_id = ? AND predicate = ? AND erased = 0 AND operation = 'assert'"
            " AND json_extract(payload_json, '$.authority') = 'owner'"
            " AND NOT EXISTS (SELECT 1 FROM fact_supersessions s WHERE s.owner_id = c.owner_id"
            " AND s.target_fact_id = c.fact_id) ORDER BY revision DESC LIMIT 1",
            (owner, "preference.travel.departure_airport"),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return None if row is None or row[0] is None else str(row[0])


def _travel_check(ctx: OnboardContext) -> SectionStatus:
    code = _departure_set(ctx)
    if code is None:
        return SectionStatus("travel", False, "no home airport yet", TRAVEL_COMMAND, required=False)
    return SectionStatus("travel", True, f"home airport {code}", required=False)


def _travel_run(ctx: OnboardContext) -> str:
    """Ask for the home airport (checked against the airports the research can start from), write
    it as the owner's own preference, then ask for the standing consent to read a travel site and,
    on a yes, for approval of the workflow that ships with John AI. Each is a question for the
    owner; a run with no terminal asks nothing."""
    from pa.channel.telegram import load_binding, telegram_connection_id
    from pa.core.models import TrustedChannel, issue_trusted_context
    from pa.db.store import open_store
    from pa.memory.places import airport_for, supported_departure, supported_departure_codes
    from pa.memory.travel_preferences import TravelPreferences
    from pa.workflows.approval import WorkflowApprovals
    from pa.workflows.bundled import is_bundled, seed_bundled_flights
    from pa.workflows.memory import WorkflowMemory
    from pa.workflows.store import WorkflowStore

    console = ctx.console
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", ONBOARD_INSTANCE)
    if not ctx.interactive:
        raise OnboardStop("travel needs you at the keyboard", TRAVEL_COMMAND)
    binding = load_binding(ctx.secret_store())
    if binding is None:
        raise OnboardStop("Telegram is not paired yet", ONBOARD_TELEGRAM)
    owner_ctx = issue_trusted_context(ctx.owner, TrustedChannel.CLI, ctx.settings.mode)
    supported = ", ".join(supported_departure_codes())
    current = _departure_set(ctx)
    if current is None:
        code = _ask_valid(
            ctx,
            "Home airport",
            ctx.settings.home_airport or supported_departure_codes()[0],
            lambda text: (
                airport_for(text) is not None and supported_departure(airport_for(text) or "")
            ),
            f"John AI can search from these airports: {supported}. Type one of them.",
            TRAVEL_COMMAND,
        )
        with open_store(ctx.db, mode=ctx.settings.mode) as store:
            TravelPreferences(
                store,
                ctx.clock,
                control_connection_id=telegram_connection_id(binding.bot_id),
                control_chat_id=str(binding.chat_id),
            ).set_departure_airport(owner_ctx, code)
        current = airport_for(code)
        console.step("travel: home airport", StepState.DONE, current or "")
    if ctx.settings.research_enabled:
        return f"home airport {current}; flight search is on"
    console.say(
        "John AI can look up one-way flight prices for a trip it noticed. It reads only a travel "
        "site that ships with it (a synthetic one, nothing real is contacted), searches with "
        "typed fields only, never logs in, books or pays, and shows you the options.",
        kind="hint",
    )
    if not console.confirm("Let John AI read flight prices when a trip needs it?", default=False):
        console.say("Flight search stays off. Run john onboard travel to turn it on.", kind="hint")
        return f"home airport {current}; flight search off"
    _append_to_env(ctx, ["PA_RESEARCH_ENABLED=true"])
    console.step("travel: flight search", StepState.DONE, "On")
    clock = ctx.clock
    with open_store(ctx.db, mode=ctx.settings.mode) as store:
        workflows = WorkflowStore(store, clock)
        stored = seed_bundled_flights(workflows, owner_ctx)
        if stored.state.value == "candidate" and not is_bundled(stored):
            console.say(
                "A different flights_a is already stored, so the one that ships was not "
                "approved. Review it with john workflow show flights_a 1.",
                kind="hint",
            )
        elif stored.state.value == "candidate" and console.confirm(
            "Approve the flight workflow that ships with John AI (it reads a synthetic site "
            "and nothing else)?"
        ):
            WorkflowApprovals(workflows, WorkflowMemory(store, workflows, clock)).approve(
                owner_ctx, stored.workflow.workflow_id, stored.workflow.version, stored.payload_hash
            )
            console.step("travel: flight workflow", StepState.DONE, "Approved")
        elif stored.state.value == "candidate":
            console.say(
                "Not approved: john workflow seed flights --approve does it later.", kind="hint"
            )
    return f"home airport {current}; flight search on"


# --- web search -------------------------------------------------------------------------------

WEB_COMMAND = f"{ONBOARD} web"
MIN_KEY_CHARS = 8
MAX_KEY_CHARS = 200


def _plausible_key(text: str) -> bool:
    """Shape only: visible ASCII with no space, of a plausible length. Whether Tavily accepts it
    is learned on the first search (a check here would spend a call of the owner's plan)."""
    return (
        MIN_KEY_CHARS <= len(text) <= MAX_KEY_CHARS
        and text.isascii()
        and text.isprintable()
        and not any(c.isspace() for c in text)
    )


def _web_state(ctx: OnboardContext) -> WebSearchState:
    try:
        store: SecretStore | None = ctx.secret_store()
    except OnboardStop:
        store = None
    return web_search_state(ctx.settings.web_search, store)


def _web_check(ctx: OnboardContext) -> SectionStatus:
    state = _web_state(ctx)
    if state is WebSearchState.ON:
        return SectionStatus(
            "web", True, "web search is on (a Tavily key is stored)", required=False
        )
    if state is WebSearchState.OFF:
        return SectionStatus("web", True, "turned off by PA_WEB_SEARCH=off", required=False)
    return SectionStatus("web", False, "not set up (optional)", WEB_COMMAND, required=False)


SITE_QUESTION = "Add a web site John AI may read? Paste its address, or press Enter to skip"
SITE_AGAIN_QUESTION = "Add another web site? Paste its address, or press Enter to skip"
SITE_CONFIRM_QUESTION = "Let John AI read pages under {address}?"
SEARCH_QUESTION = "Turn on web search? It needs a Tavily API key."
FIRST_READ_PAGES = 20
FIRST_READ_SECONDS = 60.0


def _add_site(ctx: OnboardContext, address: str) -> tuple[str, int | None] | None:
    """Register one trusted site through `SitesService`, the code behind `/sites add`: the
    proposal (which refuses `http://`), the owner's yes, the confirmation, then a bounded first
    read. Returns (host, pages read or None when the read did not finish), or None on a no."""
    import anyio

    from pa.core.models import TrustedChannel, issue_trusted_context
    from pa.db.store import open_store
    from pa.memory.chunk_index import ChunkIndex
    from pa.web.commands import SitesCaller
    from pa.web.crawl import CrawlLimits, SiteCrawler
    from pa.web.fetch import HttpxFetcher
    from pa.web.reference import ReferenceIndex
    from pa.web.registry import SiteRegistry
    from pa.web.wiring import build_sites_service, reference_limits

    store = open_store(ctx.db, mode=ctx.settings.mode)
    try:
        trusted = issue_trusted_context(ctx.owner, TrustedChannel.CLI, ctx.settings.mode)
        caller = SitesCaller(trusted, "onboard")
        sites = build_sites_service(store, ctx.clock, ctx.settings)
        proposal = sites.add(caller, address)
        if not ctx.console.confirm(SITE_CONFIRM_QUESTION.format(address=address), default=True):
            return None
        sites.confirm(caller, proposal.code)
        owned = ctx.seams.web_fetcher is None
        fetcher = HttpxFetcher.create() if ctx.seams.web_fetcher is None else ctx.seams.web_fetcher
        crawler = SiteCrawler(
            fetcher,
            limits=CrawlLimits(pages=FIRST_READ_PAGES, total_timeout_s=FIRST_READ_SECONDS),
            clock=ctx.clock,
            sleep=ctx.seams.web_sleep or anyio.sleep,
        )
        reference = ReferenceIndex(
            SiteRegistry(store),
            ChunkIndex(store),
            crawler,
            clock=ctx.clock,
            limits=reference_limits(ctx.settings),
        )

        async def read() -> int | None:
            try:
                report = await asyncio.wait_for(
                    reference.refresh_site(trusted, proposal.host),
                    timeout=FIRST_READ_SECONDS + 5,
                )
            except (PaError, TimeoutError, OSError):
                return None
            finally:
                if owned and isinstance(fetcher, HttpxFetcher):
                    await fetcher.aclose()  # on the loop that used it
            return report.fetched

        return proposal.host, asyncio.run(read())
    finally:
        store.close()


def _web_run(ctx: OnboardContext) -> str:
    """The step: trusted web sites first (the same `SitesService` as `/sites add`), then web
    search. Both are optional and the default answer to the second is no."""
    if not ctx.interactive:
        raise OnboardStop("web sites and the key can only be set at a prompt", WEB_COMMAND)
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", ONBOARD_INSTANCE)
    ctx.console.say(
        "John AI can answer from web sites you trust, such as your school's or your bank's help "
        "pages, and search the web when a question needs it.",
        kind="hint",
    )
    sites = _web_sites_part(ctx)
    search = _web_search_part(ctx)
    if sites:
        return f"{_plural(sites, 'web site', 'web sites')}; {search}"
    return search


def _web_sites_part(ctx: OnboardContext) -> int:
    """Ask for trusted web sites until the owner presses Enter. A refused address (plain http,
    a bad shape, a duplicate) is explained and asked again, three times at most."""
    console = ctx.console
    added, refused = 0, 0
    while refused < MAX_TRIES:
        address = console.ask(SITE_QUESTION if added == 0 else SITE_AGAIN_QUESTION).strip()
        if not address:
            break
        try:
            found = _add_site(ctx, address)
        except PaError as exc:
            refused += 1
            console.say(exc.failure.message, kind="warn")
            continue
        if found is None:
            continue
        host, pages = found
        added += 1
        if not pages:  # None (did not finish) or 0 (nothing could be read)
            console.step(
                "web: site", StepState.WARNED, f"{host}: John AI could not read it just now"
            )
        else:
            console.step(
                "web: site", StepState.DONE, f"{host}: read {_plural(pages, 'page', 'pages')}"
            )
        console.say("John AI reads the rest when it runs.", kind="hint")
    return added


def _web_search_part(ctx: OnboardContext) -> str:
    """Store the owner's Tavily API key in the keyring, typed at a hidden prompt. The key is never
    echoed, never written to `.env` and never checked against Tavily here."""
    console = ctx.console
    secrets = ctx.secret_store()
    if read_key(secrets) is not None:
        if not console.confirm("A Tavily key is already stored. Replace it?", default=False):
            return "web search is on"
    else:
        # "Nothing else leaves your computer" is true only for the local model: with the Claude
        # API every prompt goes to api.anthropic.com (AD-34 section 6.2).
        others = (
            f"and nothing else leaves your computer through web search. John AI's prompts to "
            f"the model go to {HOSTED_MODEL_HOST}, as {CLAUDE_COMMAND} says"
            if _hosted(ctx)
            else "and nothing else leaves your computer"
        )
        console.say(
            "John AI can look something up on the web when you ask. It sends the search words "
            "(with e-mail addresses, IBANs and long numbers removed) and your key to one "
            f"service, api.tavily.com, {others}. John AI shows you "
            "which words it searched. Get a key at tavily.com. Typing is hidden and the key is "
            "stored only in the Windows Credential Manager.",
            kind="hint",
        )
        if not console.confirm(SEARCH_QUESTION, default=False):
            console.step(
                "web: search",
                StepState.SKIPPED,
                "not turned on: john onboard web turns it on later",
            )
            return "web search is off"
    for attempt in range(1, MAX_TRIES + 1):
        key = console.ask_secret("Tavily API key").strip()
        if _plausible_key(key):
            secrets.set(KEY_NAME, key)
            console.step(
                "web: search", StepState.DONE, "on: the key is in Windows Credential Manager"
            )
            break
        console.say(
            f"That does not look like an API key (one word of {MIN_KEY_CHARS} to {MAX_KEY_CHARS} "
            f"characters). Copy all of it. Try {attempt} of {MAX_TRIES}.",
            kind="warn",
        )
    else:
        raise OnboardStop("Three keys in a row did not look right", WEB_COMMAND)
    if not ctx.settings.web_search:
        console.say("PA_WEB_SEARCH=off in your settings keeps web search off.", kind="warn")
        return "key stored; web search is off by setting"
    return "web search is on; the key is checked on the first search"


# --- claude (the hosted model, AD-34) ---------------------------------------------------------

CLAUDE_COMMAND = f"{ONBOARD} claude"
PROVIDER_LINE = f"PA_MODEL_PROVIDER={ModelProvider.ANTHROPIC.value}"
CLAUDE_QUESTION = "Send John AI's prompts to the Claude API? It needs an Anthropic API key."
CLAUDE_KEY_PROMPT = "Anthropic API key"
CLAUDE_REPLACE_QUESTION = "A Claude API key is already stored. Replace it?"
CLAUDE_REMOVE_QUESTION = "Remove the stored Claude API key?"


def _hosted(ctx: OnboardContext) -> bool:
    return ctx.settings.model_provider is ModelProvider.ANTHROPIC


def _hosted_key(ctx: OnboardContext) -> bool | None:
    """Is a Claude API key stored? None when the secret store cannot be read."""
    try:
        store = ctx.secret_store()
    except OnboardStop:
        return None
    return stored_hosted_key(store)


def _hosted_model_state(ctx: OnboardContext) -> SectionStatus:
    """The `model` section with the Claude API as the provider: done once a key is stored and the
    model is one the harness can run. Reads the keyring and the installed model profile; sends
    nothing to the provider."""
    model = ctx.settings.claude_model
    key = _hosted_key(ctx)
    if key is None:
        return SectionStatus(
            "model", False, "the stored Claude API key could not be read", f"{ONBOARD} doctor"
        )
    if not key:
        return SectionStatus("model", False, "the Claude API has no key stored", CLAUDE_COMMAND)
    reason = hosted_model_problem(model)
    if reason is not None:
        return SectionStatus(
            "model",
            False,
            f"{model} cannot be used: {reason}",
            f"set PA_CLAUDE_MODEL in .env to an admitted model, then run {ONBOARD} model "
            f"({ADMITTED_MODELS})",
        )
    return SectionStatus("model", True, f"{model} on the Claude API (a key is stored)")


def _claude_check(ctx: OnboardContext) -> SectionStatus:
    """Four states: not set up; a key stored while the provider is still local; on; and the
    provider set to anthropic with no key, which cannot work."""
    key = _hosted_key(ctx)
    model = ctx.settings.claude_model
    if _hosted(ctx):
        if key is None:
            return SectionStatus(
                "claude",
                False,
                "the stored Claude API key could not be read",
                f"{ONBOARD} doctor",
                required=False,
            )
        if not key:
            return SectionStatus(
                "claude",
                False,
                f"{PROVIDER_LINE} is set but no key is stored, so no model call can be made",
                CLAUDE_COMMAND,
                required=False,
            )
        reason = hosted_model_problem(model)
        if reason is not None:
            return SectionStatus(
                "claude",
                False,
                f"on, but {model} cannot be used: {reason}",
                f"set PA_CLAUDE_MODEL in .env to an admitted model, then run {CLAUDE_COMMAND}",
                required=False,
            )
        return SectionStatus("claude", True, f"on: {model} at {HOSTED_MODEL_HOST}", required=False)
    if key:
        return SectionStatus(
            "claude",
            True,
            f"a key is stored; the provider is still the local model ({PROVIDER_LINE} turns the "
            "Claude API on)",
            required=False,
        )
    return SectionStatus("claude", False, "not set up (optional)", CLAUDE_COMMAND, required=False)


def _claude_disclosure(ctx: OnboardContext) -> tuple[str, ...]:
    """What leaves this computer, said before anything is asked (AD-34 section 6). Code-rendered:
    the same words every time."""
    settings = ctx.settings
    budget = format_usd_nano(settings.claude_monthly_budget_usd_cents * 10_000_000)
    return (
        "The Claude API can run John AI's model instead of the one on this computer. Every "
        f"prompt John AI builds is then sent to {HOSTED_MODEL_HOST}. A prompt holds text from "
        "your chats, mail, calendar entries and notes, including text other people wrote.",
        f"{owner_command('forget')} removes what John AI keeps on this computer. It does not "
        "reach what Anthropic retains: that follows Anthropic's own terms.",
        f"The model is {settings.claude_model}; PA_CLAUDE_MODEL changes it. {ADMITTED_MODELS}",
        f"John AI makes at most {settings.claude_calls_per_day} calls a day "
        f"(PA_CLAUDE_CALLS_PER_DAY) and stops at an estimated {budget} a month "
        "(PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS, in US cents). Both are guards in John AI. The "
        "spend limit you set in the Anthropic Console is the limit that holds, so set one "
        "there.",
        "When the budget, the daily cap or a rate limit stops the calls, incoming messages wait "
        "and are processed when calls resume. A wait is not a loss.",
        "Typing is hidden. The key is stored only in the Windows Credential Manager, never in "
        f"{ctx.seams.env_path.name}. Search stays on this computer, and without Ollama it "
        "matches your words only.",
    )


def _claude_run(ctx: OnboardContext) -> str:
    """Say what leaves the machine, ask yes or no (the default is no) and only after a yes read
    the key at a hidden prompt into the keyring. The key is never echoed, logged, written to a
    file or checked against the provider (a check would be a billable call). The provider is
    switched by one line in `.env`, which the owner adds."""
    console = ctx.console
    if not ctx.interactive:
        raise OnboardStop("the Claude API can only be set up at a prompt", CLAUDE_COMMAND)
    secrets = ctx.secret_store()
    for paragraph in _claude_disclosure(ctx):
        console.say(paragraph, kind="hint")
    if stored_hosted_key(secrets):
        if console.confirm(CLAUDE_REMOVE_QUESTION, default=False):
            secrets.delete(HOSTED_KEY_NAME)
            console.step("claude: key", StepState.DONE, "removed from Windows Credential Manager")
            _say_switch_back(ctx)
            return "the stored key was removed"
        if not console.confirm(CLAUDE_REPLACE_QUESTION, default=False):
            _say_provider_line(ctx)
            return _claude_check(ctx).detail
    if not console.confirm(CLAUDE_QUESTION, default=False):
        console.step("claude: key", StepState.SKIPPED, "nothing was stored")
        return "not used; nothing was stored"
    for attempt in range(1, MAX_TRIES + 1):
        key = console.ask_secret(CLAUDE_KEY_PROMPT).strip()
        if not key:
            console.step("claude: key", StepState.SKIPPED, "no key was entered; nothing was stored")
            return "no key entered; nothing was stored"
        if _plausible_key(key):
            secrets.set(HOSTED_KEY_NAME, key)
            console.step(
                "claude: key",
                StepState.DONE,
                "stored in Windows Credential Manager (not tested: that would be a billable call)",
            )
            break
        console.say(
            f"That does not look like an API key (one word of {MIN_KEY_CHARS} to "
            f"{MAX_KEY_CHARS} characters). Copy all of it. Try {attempt} of {MAX_TRIES}.",
            kind="warn",
        )
    else:
        raise OnboardStop("Three keys in a row did not look right", CLAUDE_COMMAND)
    reason = hosted_model_problem(ctx.settings.claude_model)
    if reason is not None:
        console.say(
            f"{ctx.settings.claude_model} cannot be used: {reason}. Set PA_CLAUDE_MODEL to an "
            f"admitted model. {ADMITTED_MODELS}",
            kind="warn",
        )
    _say_provider_line(ctx)
    return _claude_check(ctx).detail


def _say_provider_line(ctx: OnboardContext) -> None:
    """The one line that turns the Claude API on, and the way back."""
    name = ctx.seams.env_path.name
    if _hosted(ctx):
        ctx.console.say(f"{PROVIDER_LINE} is already in your settings.", kind="hint")
        return
    ctx.console.say(f"To use the Claude API, add this line to {name}:", kind="hint")
    ctx.console.say(PROVIDER_LINE, kind="command")
    _say_switch_back(ctx)


def _say_switch_back(ctx: OnboardContext) -> None:
    ctx.console.say(
        f"To go back to the local model, remove that line from {ctx.seams.env_path.name} (or "
        f"set PA_MODEL_PROVIDER={ModelProvider.OLLAMA.value}). Nothing falls back by itself.",
        kind="hint",
    )


# --- autostart --------------------------------------------------------------------------------

AUTOSTART_QUESTION = "Start John AI when you sign in to Windows?"
AUTOSTART_SKIP = "Start with Windows: only on Windows. Start John AI with john run."
AUTOSTART_COMMAND = "john onboard autostart"  # the owner types `john`, never `uv run pa`


def _autostart_available(ctx: OnboardContext) -> bool:
    return ctx.service_host().supported


def _autostart_check(ctx: OnboardContext) -> SectionStatus:
    host, action = ctx.service_host(), AUTOSTART_COMMAND
    if not host.supported:
        return SectionStatus("autostart", False, "Windows only", None, required=False)
    try:
        found = read_status(host)
    except ServiceError:
        return SectionStatus(
            "autostart", False, "the Task Scheduler could not be read", action, required=False
        )
    if found.installed and found.ours is not True:  # never counted as done, never replaced
        return SectionStatus(
            "autostart",
            False,
            "a task named John AI is there, but John AI did not create it",
            None,
            required=False,
        )
    if found.installed:
        return SectionStatus("autostart", True, "John AI starts when you sign in", required=False)
    return SectionStatus("autostart", False, "not installed (optional)", action, required=False)


def _autostart_run(ctx: OnboardContext) -> str:
    """Offer the per-user Scheduled Task. A yes installs the same task as `john service install`;
    a no leaves everything as it was. Never elevated and never a password."""
    console, host = ctx.console, ctx.service_host()
    if not host.supported:
        raise OnboardStop("autostart is only available on Windows", None)
    if not _instance_check(ctx).done:
        raise OnboardStop("the instance is not set up yet", "john onboard instance")
    existing = _autostart_check(ctx)
    if existing.done:  # add only what is missing: a task that is there is left as it is
        console.step("autostart: task", StepState.ALREADY, existing.detail)
        return existing.detail
    if not ctx.interactive:  # changing what starts at sign-in is the owner's decision
        raise OnboardStop("autostart needs you at the keyboard", AUTOSTART_COMMAND)
    console.say(
        "John AI would start about 30 seconds after you sign in, as you: never as administrator, "
        "and without storing a password.",
        kind="hint",
    )
    if not console.confirm(AUTOSTART_QUESTION, default=False):
        console.say("Autostart left off. john service install adds it later.", kind="hint")
        return "not installed"
    try:
        install(host, str(ctx.settings.data_dir))
    except ServiceError as exc:
        raise OnboardStop(
            f"autostart could not be set up: {PROBLEM_SUMMARY[exc.problem]}",
            AUTOSTART_COMMAND,
        ) from None
    return "John AI starts when you sign in"


# --- next -------------------------------------------------------------------------------------

_LABELS = {
    "settings": "Settings",
    "instance": "Instance",
    "telegram": "Telegram",
    "model": "Model",
    "google": "Google",
    "sources": "Sources",
    "whatsapp": "WhatsApp",
    "skills": "Skills",
    "travel": "Travel",
    "web": "Web",
    "claude": "Claude",
    "autostart": "Autostart",
}
_TITLES = {
    "settings": "Settings",
    "doctor": "Checks",
    "instance": "Your data",
    "telegram": "Telegram",
    "model": "Model",
    "google": "Google",
    "sources": "Sources",
    "whatsapp": "WhatsApp",
    "skills": "Skills",
    "travel": "Flights",
    "web": "Web",
    "claude": "Claude",
    "autostart": "Autostart",
}


def _next_check(ctx: OnboardContext) -> SectionStatus:
    return _next_check_from(_status_of(ctx))


def _bot_name(ctx: OnboardContext) -> str:
    username = TelegramFiles(ctx.settings.data_dir).read_bot_username()
    return f"@{username}" if username else "your bot"


def _telegram_detail(ctx: OnboardContext) -> str:
    """The bot and the masked account ("@bot paired with *****4821"); plain words if the pairing
    cannot be read."""
    try:
        binding = load_binding(ctx.secret_store())
    except PaError:
        binding = None
    if binding is None:
        return "token, pairing, connection and setup message ok"
    return f"{_bot_name(ctx)} paired with {mask_account(binding.user_id)}"


def _next_run(ctx: OnboardContext) -> str:
    """The checklist, then the two things to do. Real values only: the mode, the database, the
    owner and the bot's name, never a placeholder."""
    console = ctx.console
    statuses = _status_of(ctx)
    required_pending = next((s for s in statuses if s.required and not s.done), None)
    if required_pending is not None:
        raise OnboardStop(f"{required_pending.name} is not done", required_pending.next_action)
    later = [
        (f"{ONBOARD} {section.name}", section.title)
        for section in _SECTIONS
        if section.name != "next" and (section.available is None or section.available(ctx))
    ]
    later.append((owner_command("telegram", "status"), "Check the bot and the pairing"))
    if _hosted(ctx):
        later.append((owner_command("doctor"), "Check the Claude API setup (sends nothing)"))
    else:
        later.append((owner_command("doctor", "--load"), "Check the local model"))
    summary = SetupSummary(
        mode=ctx.settings.mode.value,
        owner=ctx.settings.run_owner or "",
        env_path=str(ctx.seams.env_path.resolve()),
        data_dir=str(ctx.settings.data_dir),
        db_path=str(ctx.db),
        rows=tuple(
            SummaryRow(
                s.name,
                _TITLES.get(s.name, s.name.capitalize()),
                s.done,
                s.required,
                s.detail,
                s.next_action,
            )
            for s in statuses
        ),
        bot=_bot_name(ctx),
        model_pending=any(not s.done for s in statuses if s.name == "model"),
        later=tuple(later),
        provider=ctx.settings.model_provider,
        cannot_see=_cannot_see(ctx),
    )
    draw = _hook(console, "summary")
    if draw is not None:
        draw(summary)
    else:
        plain_summary(console.say, summary)
    return f"set up; start it with: {RUN_COMMAND}"


# --- the section list -------------------------------------------------------------------------

_SECTIONS: list[Section] = [
    Section("settings", "Settings file", _settings_check, _settings_run),
    Section("doctor", "Environment checks", _doctor_check, _doctor_run, live=True),
    Section("instance", "Database and owner", _instance_check, _instance_run),
    Section("telegram", "Telegram control channel", _telegram_check, _telegram_run),
    Section("model", "Local model", _model_check, _model_run, required=False, live=True),
    Section(
        "claude",
        "Claude API instead of the local model",
        _claude_check,
        _claude_run,
        required=False,
    ),
    Section(
        "google",
        "Gmail and Google Calendar",
        _google_check,
        _google_run,
        required=False,
        named_only=True,
    ),
    Section(
        "sources",
        "Sources: Gmail and Google Calendar",
        _sources_check,
        _sources_run,
        required=False,
    ),
    Section(
        "whatsapp",
        "WhatsApp",
        _whatsapp_check,
        _whatsapp_run,
        required=False,
        named_only=True,
    ),
    Section("web", "Web sites and web search", _web_check, _web_run, required=False),
    Section("skills", "Skills", _skills_check, _skills_run, required=False, always=True),
    Section("travel", "Home airport and flight search", _travel_check, _travel_run, required=False),
    Section(
        "autostart",
        "Start John AI when you sign in",
        _autostart_check,
        _autostart_run,
        required=False,
        available=_autostart_available,
    ),
    Section("next", "Summary and next steps", _next_check, _next_run, always=True),
]
# Sections a full run leaves out unless `--flow advanced` asks for them: Telegram does not depend
# on the local model check, and Google needs the owner's own Google Cloud client. Naming one
# (`john onboard model`) always runs it.
ADVANCED_ONLY = frozenset({"travel", "web", "claude"})
FLOWS = ("quickstart", "advanced")
NO_TERMINAL = "No terminal, so nothing was asked."


def flow_line(flow: str | None) -> str:
    """Which sections a full run covers, said once at the start (the default is quickstart)."""
    if flow == "advanced":
        return "Flow: advanced (quickstart steps, the mode question and flight search)."
    return "Flow: quickstart. --flow advanced adds the mode question and flight search."


def section_names() -> tuple[str, ...]:
    return tuple(section.name for section in _SECTIONS)


def numbered_sections(*, advanced: bool = False, autostart: bool = True) -> tuple[str, ...]:
    """The sections a front end counts as steps ("Step 5 of 8"): every step the flow shows,
    optional ones included. `autostart` says whether this computer can offer it (Windows)."""
    return tuple(
        s.name
        for s in _SECTIONS
        if s.name != "next"
        and not s.named_only
        and (advanced or s.name not in ADVANCED_ONLY)
        and (autostart or s.name != "autostart")
    )


def register_section(section: Section) -> None:
    """Add a section (Google, WhatsApp or the model) before the summary. The command line and
    `onboarding_status` pick it up; a name already present is refused."""
    if section.name in section_names():
        raise ValueError(f"onboard section {section.name!r} already exists")
    _SECTIONS.insert(len(_SECTIONS) - 1, section)


def _effective_required(ctx: OnboardContext, section: Section) -> bool:
    """A section's own flag, except that with the Claude API chosen and no key stored the model
    and the Claude section are required: nothing can answer until a key is stored."""
    if section.required:
        return True
    return section.name in {"model", "claude"} and _hosted(ctx) and _hosted_key(ctx) is not True


def _title_of(ctx: OnboardContext, section: Section) -> str:
    """The step's title: the model step names the Claude API when that is the provider."""
    if section.name == "model" and _hosted(ctx):
        return "Model (Claude API)"
    return section.title


def _status_of(
    ctx: OnboardContext, only: Collection[str] | None = None, *, advanced: bool = False
) -> list[SectionStatus]:
    statuses: list[SectionStatus] = []
    for section in _SECTIONS:
        if section.name == "next" or (only is not None and section.name not in only):
            continue
        if only is None and section.named_only:
            continue  # asked for by name only (`john onboard web`)
        if only is None and section.name in ADVANCED_ONLY and not (advanced or ctx.advanced):
            continue  # the Google row appears only where the advanced flow asked for it
        if only is None and section.available is not None and not section.available(ctx):
            continue  # autostart is Windows only: no row on another computer
        statuses.append(replace(section.check(ctx), required=_effective_required(ctx, section)))
    return statuses


def onboarding_status(
    settings: Settings,
    *,
    env_path: Path = Path(".env"),
    secrets: SecretStore | None = None,
    guard: StorageGuard | None = None,
    clock: Clock | None = None,
    ollama_transport: httpx.BaseTransport | None = None,
    sections: Collection[str] | None = None,
    advanced: bool = False,
) -> list[SectionStatus]:
    """Every section's name, done or missing, a detail and the one next action. Never prompts and
    never calls Telegram (the model check asks the loopback Ollama). `settings` is what to
    report on (a front end builds it the way `pa onboard` does). `sections` limits the answer to
    those names, without the closing "next" entry and without running the other checks.
    `advanced` adds the optional Google row, which the default answer leaves out."""
    seams = OnboardSeams(
        secrets=secrets,
        guard=guard,
        clock=clock,
        env_path=env_path,
        settings_factory=lambda _path: settings,
        ollama_transport=ollama_transport,
    )
    ctx = OnboardContext(_SilentConsole(), seams, interactive=False)
    statuses = _status_of(ctx, sections, advanced=advanced)
    if sections is not None:
        return statuses
    return [*statuses, _next_check_from(statuses)]


def onboarding_sees(settings: Settings) -> dict[str, bool | int]:
    """What John AI can see, for `john onboard --non-interactive --json`: the three accounts and
    the number of trusted web sites. Read-only; nothing is asked and nothing is opened for writing.
    """
    seams = OnboardSeams(settings_factory=lambda _path: settings)
    ctx = OnboardContext(_SilentConsole(), seams, interactive=False)
    states = _provider_states(ctx, tuple(provider for provider, _, _ in CANNOT_SEE))
    sites = 0
    db, owner = ctx.db, settings.run_owner
    if owner and db.is_file():
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        except sqlite3.Error:
            conn = None
        if conn is not None:
            try:
                sites = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM web_sites WHERE owner_id = ?", (owner,)
                    ).fetchone()[0]
                )
            except sqlite3.Error:
                sites = 0
            finally:
                conn.close()
    return {
        "gmail": states.get("gmail") == "active",
        "google_calendar": states.get("google_calendar") == "active",
        "whatsapp": states.get("whatsapp") == "active",
        "web_sites": sites,
    }


def earlier_next_action(
    settings: Settings,
    *,
    env_path: Path = Path(".env"),
    secrets: SecretStore | None = None,
    guard: StorageGuard | None = None,
    clock: Clock | None = None,
) -> str | None:
    """The next action of the first of `settings` and `instance` that is not done, else None.
    `pa telegram status` puts it before its own pieces: a bot cannot be paired into a database
    that does not exist, so the owner is sent to the earlier step first."""
    for status in onboarding_status(
        settings,
        env_path=env_path,
        secrets=secrets,
        guard=guard,
        clock=clock,
        sections=("settings", "instance"),
    ):
        if not status.done:
            return status.next_action
    return None


def _next_check_from(statuses: Sequence[SectionStatus]) -> SectionStatus:
    pending = next((s for s in statuses if s.required and not s.done), None)
    if pending is None:
        return SectionStatus("next", True, "everything is set up", RUN_COMMAND)
    return SectionStatus("next", False, f"{pending.name} is not done", pending.next_action)


def _quiet_context(settings: Settings, env_path: Path) -> OnboardContext:
    seams = OnboardSeams(env_path=env_path, settings_factory=lambda _path: settings)
    return OnboardContext(_SilentConsole(), seams, interactive=False)


def claude_disclosure(settings: Settings, env_path: Path = Path(".env")) -> tuple[str, ...]:
    """What leaves this computer with the Claude API (AD-34 section 6), for a front end that shows
    it without a console: the app's setup asks the same question with these words (AD-40)."""
    return _claude_disclosure(_quiet_context(settings, env_path))


def home_airport(settings: Settings) -> str | None:
    """The departure airport the owner stated, or None (a read-only look at the database)."""
    return _departure_set(_quiet_context(settings, Path(".env")))


def section_titles() -> dict[str, str]:
    """The short title of each section, as a front end shows it."""
    return dict(_TITLES)


def plausible_key(text: str) -> bool:
    """Does `text` look like an API key (the shape check of the Claude and Tavily prompts)?"""
    return _plausible_key(text)


# --- first-run detection ----------------------------------------------------------------------

NOT_SET_UP = f"John AI isn't set up yet. Run: {ONBOARD}"


def not_set_up(
    settings: Settings,
    *,
    owner: str | None = None,
    db: Path | None = None,
    need_binding: bool = False,
    secrets: SecretStore | None = None,
) -> bool:
    """True in a fresh state: no owner (no `.env`), no instance (no database with the owner's
    entity) or, when asked, no Telegram pairing. Reads files and the keyring only."""
    owner = owner or settings.run_owner
    if not owner:
        return True
    if not _owner_entity_exists(db or database_path(settings), owner):
        return True
    if not need_binding:
        return False
    try:
        return load_binding(secrets if secrets is not None else open_windows_secret_store()) is None
    except PaError:
        return False  # cannot tell: never claim a fresh state that was not proven


def first_run_gate(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    *,
    secrets: SecretStore | None = None,
) -> int | None:
    """One line instead of a stack of errors: `pa run`, `pa telegram pair|run`, `pa connect` and
    a bare `pa` in a fresh state say how to start. None means "go on"; 1 is a refusal; a bare
    `pa` that is not set up exits 0 (it only guides)."""
    command = args.command
    if command is None:
        needs, binding, code = True, True, 0
    elif command == "run" or (command == "connect" and not args.list_chats):
        needs, binding, code = True, False, 1
    elif command == "telegram" and args.telegram_command in {"pair", "run"}:
        needs, binding, code = True, args.telegram_command == "run", 1
    else:
        return None
    if needs and not_set_up(
        settings,
        owner=getattr(args, "owner", None),
        db=getattr(args, "db", None),
        need_binding=binding,
        secrets=secrets,
    ):
        emit(NOT_SET_UP)
        return code
    return None


# --- command line -----------------------------------------------------------------------------


def add_onboard_subcommand(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register `pa onboard [section] [--non-interactive]`. The section choices are read when
    the parser is built, so a registered section appears."""
    parser = commands.add_parser(
        "onboard",
        help="guided setup: settings, checks, database, Telegram (resumable)",
        description="Runs every section in order and skips the ones already done. Name one "
        "section to run only that. Never overwrites .env; the bot token is typed at a hidden "
        "prompt and stored in the Windows Credential Manager only.",
    )
    parser.add_argument("section", nargs="?", choices=section_names(), help="run only this one")
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="never prompt: stop with the one next action instead",
    )
    parser.add_argument(
        "--flow",
        choices=FLOWS,
        default=None,
        help="quickstart (the default): Telegram only; advanced: also the model check and "
        "Gmail and Google Calendar",
    )


def _open(ctx: OnboardContext, selected: Sequence[Section], *, full: bool, announced: bool) -> None:
    """The first lines of a run. A console with an `opening` hook draws its own title; any other
    gets the mode line, which is what the run must state first."""
    numbered = numbered_sections(advanced=ctx.advanced, autostart=ctx.service_host().supported)
    done = 0
    if full and announced:
        done = sum(1 for s in selected if s.name in numbered and s.check(ctx).done)
    opening = Opening(
        mode=ctx.settings.mode.value if announced else None,
        owner=ctx.settings.run_owner if announced else None,
        done=done,
        total=len(numbered),
        full=full,
        hosted=_hosted(ctx),
    )
    draw = _hook(ctx.console, "opening")
    if draw is not None:
        draw(opening)
    else:
        plain_opening(ctx.console.say, opening)


def run_onboard(
    section: str | None,
    *,
    non_interactive: bool,
    console: Console,
    seams: OnboardSeams,
    flow: str | None = None,
) -> int:
    """Run the sections. Returns 0 when every selected section is done, 1 at the first one that
    cannot go on (after saying the one next action), 130 when interrupted. A full run (no
    `section`) leaves out the `ADVANCED_ONLY` sections unless `flow` is "advanced"."""
    current = "onboard"
    try:
        ctx = OnboardContext(
            console, seams, interactive=not non_interactive, advanced=flow == "advanced"
        )
        selected = [
            s
            for s in _SECTIONS
            if (
                section is None
                and not s.named_only
                and (flow == "advanced" or s.name not in ADVANCED_ONLY)
                and (s.available is None or s.available(ctx))
            )
            or s.name == section
        ]
        if not selected:
            raise OnboardStop(f"there is no section {section!r}", f"{ONBOARD} --help")
        if any(s.name in {"instance", "telegram", "google"} for s in selected) and lock_is_held(
            ctx.db
        ):
            raise OnboardStop(
                RUN_ACTIVE_MESSAGE, f"stop john run (Ctrl-C in its window), then run {ONBOARD}"
            )
        # With no .env the mode is the fixture default, which the owner may not realise; say so
        # now, unless the settings section is about to create the file (then say it after).
        announced = ctx.seams.env_path.is_file() or all(s.name != "settings" for s in selected)
        _open(ctx, selected, full=section is None, announced=announced)
        if section is None:
            console.say(flow_line(flow), kind="hint")
        for item in selected:
            current = item.name
            if item.name == "next" and section is None and not ctx.service_host().supported:
                console.say(AUTOSTART_SKIP, kind="hint")  # one line where autostart does not apply
            if section is None and not item.always:
                status = item.check(ctx)
                if status.done:
                    # A live check just ran: it was checked now, not "already done".
                    state = StepState.DONE if item.live else StepState.ALREADY
                    console.step(item.name, state, status.detail)
                    continue
            console.step(item.name, StepState.START, _title_of(ctx, item))
            try:
                detail = item.run(ctx)
            except OnboardStop as stop:
                if section is not None or _effective_required(ctx, item):
                    raise
                console.step(item.name, StepState.TODO, stop.message)
                continue
            console.step(item.name, StepState.DONE, detail)
            if not announced and item.name == "settings":
                announced = True  # the file exists now, so the mode is the one just chosen
                mode_set = _hook(console, "mode_set")
                if mode_set is not None:
                    mode_set(ctx.settings.mode.value)
                else:
                    plain_mode(console.say, ctx.settings.mode.value)
    except OnboardStop as stop:
        console.step(current, StepState.FAILED, stop.message)
        if stop.next_action:
            console.say(f"Next: {stop.next_action}", kind="command")
        return 1
    except InstanceBusy:
        console.step(current, StepState.FAILED, RUN_ACTIVE_MESSAGE)
        console.say(
            f"Next: stop john run (Ctrl-C in its window), then run {ONBOARD}", kind="command"
        )
        return 1
    except PaError as exc:
        console.step(current, StepState.FAILED, f"{exc.category.value}: {exc.failure.message}")
        console.say(f"Next: {ONBOARD} {current}", kind="command")
        return 1
    except (OSError, sqlite3.Error) as exc:
        console.step(current, StepState.FAILED, f"a file operation failed ({type(exc).__name__})")
        console.say(f"Next: {ONBOARD} {current}", kind="command")
        return 1
    except (KeyboardInterrupt, EOFError):
        console.say("")
        console.say(
            f"Stopped. Nothing is half-written; run {ONBOARD} again to continue.", kind="hint"
        )
        return 130
    return 0


def stdin_is_terminal() -> bool:
    """Is a person at the keyboard? Piped or closed input cannot answer a prompt (Hermes
    `is_interactive_stdin`)."""
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def default_run(
    section: str | None,
    non_interactive: bool,
    *,
    console: Console | None = None,
    seams: OnboardSeams | None = None,
    has_terminal: Callable[[], bool] = stdin_is_terminal,
    flow: str | None = None,
) -> int:
    """What `pa onboard` runs with the real console and the real keyring. With no terminal on
    stdin it behaves as `--non-interactive` and says so, instead of dying at the first prompt."""
    console = console or PlainConsole()
    if not non_interactive and not has_terminal():
        console.say(NO_TERMINAL, kind="hint")
        non_interactive = True
    return run_onboard(
        section,
        non_interactive=non_interactive,
        console=console,
        seams=seams or OnboardSeams(),
        flow=flow,
    )
