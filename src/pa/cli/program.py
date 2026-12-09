"""`john` and `pa`: one entry, one set of commands (D11.2 part 2).

`pa.app.main` stays the single entry. It calls `run_program_command` for the commands that have a
screen here (the session, `status`, `doctor`, `logs`, `onboard`, `pairing`) and for the owner
commands that `pa` did not have (`accept`, `dismiss`, `correct`, `pause`, `resume`, `new`,
`forget`, `help`). Every other verb is the existing `pa` handler, unchanged, so `pa x` and `john x`
cannot differ. The program name only changes the copy (the banner, the hints).

**Command parity.** The session and the owner verbs run one line through `LocalOwnerChannel`, the
same router and handlers as Telegram, with the owner from `PA_RUN_OWNER` on this computer's data
directory (the local trusted transport), never from the text. A verb is a session line:
`john accept <id>` runs `/accept <id>` through `Session.run_line`, so the verb and the slash
command cannot drift. Secrets stay on the command line (`john onboard telegram`), process
lifecycle stays local (`john run`), and effects need the exact `/approve` line in both places.
`OWNER_COMMAND_VERBS` below maps each chat command to its verb; the parity test fails when the
router has a command this table does not cover.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

import httpx
from pydantic import ValidationError

from pa.channel.commands import ConversationCommands
from pa.channel.confirmations import yes_answers
from pa.channel.telegram import (
    TOKEN_KEY,
    TOKEN_SHAPE,
    TelegramApiError,
    TelegramClient,
    TelegramEnvironment,
    TelegramFiles,
    TelegramPairingBackend,
    build_pairing_intake,
    collect_pairing_requests,
    conversation_services,
    load_binding,
    minimal_replies_setting,
    telegram_connection_id,
)
from pa.channel.tools_commands import ToolsService
from pa.channel.transport_language import cli_language
from pa.cli import appearance, screens, voice
from pa.cli.console import RichConsole
from pa.cli.harness_client import HarnessClient
from pa.cli.keyboard import KeyboardFactory, default_keyboard, interactive_ui, menus_enabled
from pa.cli.lazy_ask import LazyCliAsk
from pa.cli.lifecycle import LifecycleContext, run_uninstall, run_update
from pa.cli.local_channel import NO_ENTITY, LocalOwnerChannel
from pa.cli.main import (
    add_global_flags,
    build_ui,
    flags_from_args,
    follow_logs,
    guarded,
    run_doctor,
    run_first_run,
    run_logs,
    run_sections,
    run_status,
)
from pa.cli.pairing import pairing_approve, pairing_list
from pa.cli.parser import ProgramParser
from pa.cli.prefs import CliPrefs, PrefsLoad, load_prefs
from pa.cli.render import Marker, Ui, t
from pa.cli.service import ServiceContext, run_service
from pa.cli.session import (
    AppearanceHook,
    SessionServices,
    default_history_path,
    readline_or_none,
    run_line,
    run_session,
)
from pa.cli.task_export import render_proof_html, write_proof
from pa.cli.theme import Role
from pa.cli.uiports import Keyboard, MenuPort, PromptRelay
from pa.cli.views import (
    LogEntry,
    OllamaProbe,
    StatusInputs,
    TelegramInfo,
    activity_entries,
    build_inbox_view,
    build_tasks_view,
    build_why_view,
    gather_log_entries,
    gather_status_inputs,
    gather_telegram_info,
    inbox_to_json,
    resolve_prefix,
    status_probe,
    tasks_to_json,
    trail_to_json,
    why_to_json,
)
from pa.core.clock import Clock, SystemClock
from pa.core.ids import EntityId, OwnerId
from pa.core.models import ConnectionState, RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import PaError
from pa.db.store import Store, open_store
from pa.memory.conversation import ensure_local_owner_connection
from pa.obligations.service import ObligationService
from pa.obligations.trail import build_trail
from pa.ops.backup import ensure_outside_repository
from pa.ops.config import ModelProvider, Settings
from pa.ops.deletion_manifest import MANIFEST_FILE_NAME, DeletionManifest, open_deletion_manifest
from pa.ops.doctor import display_url, run_checks, stored_hosted_key
from pa.ops.install import InstallHost
from pa.ops.logging import log_path, read_activity
from pa.ops.onboard import (
    NO_TERMINAL,
    OnboardSeams,
    default_run,
    first_run_gate,
    flow_line,
    not_set_up,
    numbered_sections,
    onboarding_sees,
    onboarding_status,
    stdin_is_terminal,
)
from pa.ops.onboarding import find_owner_entity
from pa.ops.paths import database_path, default_env_path, env_search_paths
from pa.ops.run_status import lock_is_held, read_run_status, read_run_view
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.service import ServiceHost
from pa.ops.source_admin import SourceActions
from pa.ops.sources import SourceRegistry
from pa.ops.storage import StorageGuard
from pa.web.commands import SitesService
from pa.web.search import web_search_state
from pa.web.wiring import build_sites_service

if TYPE_CHECKING:  # annotations only: these modules pull in the model libraries
    from pa.cli.ask import CliAsk
    from pa.mcp_client.runner import Limits
    from pa.ops.runtime import AskDeps

__all__ = [
    "OWNER_COMMAND_VERBS",
    "SCREEN_OWNER_VERBS",
    "AskDepsFactory",
    "ProgramSeams",
    "add_john_commands",
    "detect_prog",
    "run_program_command",
]

PROGRAMS = ("john", "pa")

# Each chat command (the router's grammar) and the verb that runs it on the command line. A command
# the router learns and this table does not know is a command in one channel only; the parity test
# fails on it. `None` marks a command that is deliberately not a verb, with the reason beside it.
OWNER_COMMAND_VERBS: dict[str, str | None] = {
    "status": "status",
    "tasks": "tasks",
    "why": "why",
    "accept": "accept",
    "dismiss": "dismiss",
    "done": "done",
    "snooze": "snooze",
    "due": "due",
    "rename": "rename",
    "remind": "remind",
    "wait": "wait",
    "step": "step",
    "plan": "plan",
    "approve": "approve",
    "deny": "deny",
    "correct": "correct",
    "pause": "pause",
    "resume": "resume",
    "skills": "skills",
    "workflows": "workflows",
    "memory": "memory",
    "sites": "sites",
    "tools": "tools",
    "sources": "sources",
    "mcp": "mcp",
    "help": "help",
    "new": "new",
    "forget": "forget",
    "stop": "stop",
}


# Verbs that run one session line. The value builds the line from the parsed arguments.
def _approve_line(a: argparse.Namespace) -> str:
    """The session line for `approve`: the ID alone, or the exact three values of the request."""
    words = [a.action_id, getattr(a, "payload_hash", None), getattr(a, "nonce", None)]
    return "/approve " + " ".join(word for word in words if word)


def _sites_line(a: argparse.Namespace) -> str:
    """`/sites`, or `/sites add <url> [prefix ...]`, `/sites remove <host>`, `/sites confirm
    <code>` and `/sites refresh [host]`. Path prefixes come as words after the URL or after
    `--paths`; the router reads the line like any chat line, so the grammar is the chat's."""
    action = getattr(a, "action", None)
    words = [
        word
        for word in (
            None if action == "list" else action,  # `john sites list` is `/sites`
            getattr(a, "target", None),
            *(getattr(a, "rest", None) or ()),
            *(getattr(a, "paths", None) or ()),
        )
        if word
    ]
    return "/sites" + "".join(f" {word}" for word in words)


# `john sources show|test|connect|disconnect ...` (D11.7a/b): the D3.21 `exclude` and `include` and
# the developer site verbs of the same parser keep their own handlers.
SOURCES_TOOL_VERBS = frozenset(
    {
        "show",
        "test",
        "connect",
        "disconnect",
        "senders",
        "exclude-sender",
        "include-sender",
        "recheck-mail",
    }
)


def _sources_line(a: argparse.Namespace) -> str:
    verb = a.sources_command
    if verb == "show":
        return "/sources" + (f" {a.source}" if a.source else "")
    if verb == "senders":
        return "/sources senders"
    if verb in {"exclude-sender", "include-sender"}:
        return f"/sources {verb} {a.sender}"
    return f"/sources {verb} {a.source}"


def _skills_line(a: argparse.Namespace) -> str:
    """`/skills`, `/skills <skill>` and `/skills enable|disable <skill>`: the chat's own grammar.
    `delete` is a shell verb and never reaches it."""
    return "/skills" + "".join(f" {word}" for word in getattr(a, "words", None) or ())


def _workflows_line(a: argparse.Namespace) -> str:
    """`/workflows`, `/workflows <name>` and `/workflows off|on|delete|pin|unpin <name>`: the
    chat's own grammar. `eval` is a developer verb and never reaches it."""
    return "/workflows" + "".join(f" {word}" for word in getattr(a, "words", None) or ())


def _memory_line(a: argparse.Namespace) -> str:
    """`/memory`, or `/memory forget|pin|unpin <id>`: the chat's own grammar. Export, history and
    `--counts` are data for this computer and never reach the router."""
    action = getattr(a, "action", None) or "show"
    if action == "show":
        return "/memory"
    line = f"/memory {action} {getattr(a, 'target', '') or ''}"
    # `john memory forget <id> [messages] [confirm]` is the chat's own line (H5a D3, H5b): the
    # words go through as typed, in the one order the grammar knows.
    if action == "forget":
        words = [w for w in (getattr(a, "confirm", None), getattr(a, "last", None)) if w]
        return " ".join([line, *words])
    return line


MEMORY_FORGET_WORDS: tuple[tuple[str, ...], ...] = (
    (),
    ("confirm",),
    ("messages",),
    ("messages", "confirm"),
)


def _memory_words(a: argparse.Namespace) -> tuple[str, ...]:
    return tuple(w for w in (getattr(a, "confirm", None), getattr(a, "last", None)) if w)


def _answered(a: argparse.Namespace) -> bool:
    """`--yes`, or a `confirm` word typed with the verb: the question is skipped. `messages` alone
    only chooses the scope, so it is never an answer."""
    return bool(getattr(a, "yes", False)) or "confirm" in _memory_words(a)


def _mcp_line(a: argparse.Namespace) -> str:
    """`/mcp`, `/mcp <server>`, `/mcp disable <server> <tool>` and `/mcp off <server>`: the chat's
    own grammar. The verbs that exist on the shell only (`add`, `enable`, ...) never reach it."""
    return "/mcp" + "".join(f" {word}" for word in getattr(a, "words", None) or ())


_LINE_VERBS: dict[str, Callable[[argparse.Namespace], str]] = {
    "tools": lambda _a: "/tools",
    "mcp": _mcp_line,
    "tasks": lambda a: "/tasks" + (" all" if getattr(a, "all", False) else ""),
    "why": lambda a: f"/why {a.obligation_id}",
    "inbox": lambda _a: "/inbox",
    "deny": lambda a: f"/deny {a.action_id}",
    "reissue": lambda a: f"/reissue {a.action_id}",
    "approve": _approve_line,
    "accept": lambda a: f"/accept {a.task}",
    "dismiss": lambda a: f"/dismiss {a.task}",
    "done": lambda a: f"/done {a.task}",
    "snooze": lambda a: f"/snooze {a.task} {' '.join(a.when)}",
    "due": lambda a: f"/due {a.task} {' '.join(a.when)}",
    "rename": lambda a: f"/rename {a.task} {' '.join(a.title)}",
    "remind": lambda a: f"/remind {a.task} {' '.join(a.when)}",
    "wait": lambda a: f"/wait {a.task}" + "".join(f" {word}" for word in a.until),
    "step": lambda a: f"/step {a.task} {' '.join(a.words)}",
    "plan": lambda a: f"/plan {a.task}",
    "pause": lambda a: f"/pause {a.source}",
    "resume": lambda a: f"/resume {a.source}",
    "correct": lambda a: "/correct " + " ".join(a.text),
    "skills": _skills_line,
    "workflows": _workflows_line,
    "memory": _memory_line,
    "sites": _sites_line,
    "new": lambda _a: "/new",
    "stop": lambda _a: "/stop",
    "forget": lambda a: "/forget chat" + (" confirm" if a.confirm else ""),
    "help": lambda a: "/help" + (f" {a.topic}" if a.topic else ""),
}
PROGRAM_VERBS = (*_LINE_VERBS, "logs", "pairing")

# Builds the ask path's dependencies for the paired owner: (deps or None, closer). `pa.app` supplies
# one over `_runtime_parts`, so free text uses exactly what `pa run` answers with.
AskDepsFactory = Callable[
    [Settings, OwnerId, Store, SecretStore | None], "tuple[AskDeps | None, Callable[[], Any]]"
]


def detect_prog(argv0: str | None) -> str:
    """`john` when the entry was started under that name, else `pa`. Only copy depends on it."""
    # Both separators: a Windows launcher path is a plain string on any platform.
    name = (argv0 or "pa").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return "john" if name.split(".", 1)[0] == "john" else "pa"


@dataclass(slots=True)
class ProgramSeams:
    """What a test replaces in the real wiring. Every default is the real thing."""

    stdout: TextIO | None = None
    env: Mapping[str, str] | None = None
    read: Callable[[str], str] | None = None
    read_secret: Callable[[str], str] | None = None
    stdin_tty: Callable[[], bool] | None = None
    secrets: SecretStore | None = None
    clock: Clock | None = None
    guard: StorageGuard | None = None
    ollama_transport: httpx.BaseTransport | None = None
    telegram_transport: httpx.BaseTransport | None = None
    onboard: OnboardSeams | None = None
    ask_deps: AskDepsFactory | None = None
    env_path: Path | None = None  # None: look in the data directory, then the current folder
    history: bool = True
    sleep: Callable[[float], None] | None = None
    follow_rounds: int | None = None
    service: ServiceHost | None = None  # the Task Scheduler seam of `john service` (D11.3c)
    install: InstallHost | None = None  # the installed command: update, uninstall, doctor (D11.5)
    mcp_limits: Limits | None = None  # shorter time limits for the MCP runner in a test (D11.7e)
    # Builds the prompt, menus and key watcher (D11.9c, D11.9d); None: prompt_toolkit through
    # `pa.cli.keyboard.default_keyboard`. A test passes a scripted one.
    keyboard: KeyboardFactory | None = None


# --- the parser --------------------------------------------------------------------------------

_FLAG_VERBS = (
    "status",
    "doctor",
    "skin",
    "theme",
    "logs",
    "onboard",
    "pairing",
    "service",
    "update",
    "uninstall",
    "tasks",
    "why",
    "inbox",
    "approve",
    "deny",
    "reissue",
)
# The old plain-text owner verbs. Without `--db` and `--owner` they run as screens (this module);
# with either one they keep the exact text scripts were written against.
SCREEN_OWNER_VERBS = frozenset({"status", "tasks", "why", "inbox", "approve", "deny", "reissue"})


class _McpParser(ProgramParser):
    """`john mcp add <name> [options] -- <program> [arguments]`: everything after the first `--`
    is the program and its arguments exactly as typed, and argparse must not read any of it
    (`-y`, `--units`). The head is parsed normally; the tail is appended to `words`."""

    def parse_known_args(  # pyright: ignore[reportIncompatibleMethodOverride] - same contract
        self, args: Sequence[str] | None = None, namespace: argparse.Namespace | None = None
    ) -> tuple[argparse.Namespace, list[str]]:
        tokens = list(args or [])
        tail: list[str] = []
        if "--" in tokens:
            cut = tokens.index("--")
            tokens, tail = tokens[:cut], tokens[cut + 1 :]
        parsed, extras = super().parse_known_args(tokens, namespace)
        if parsed is None:  # argparse only returns None for a parse that already exited
            raise SystemExit(2)
        parsed.words = [*parsed.words, *tail]
        return parsed, extras


def add_john_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the verbs `pa` did not have and the global flags of the verbs that draw a screen."""

    def owner(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--db", type=Path, help="SQLite file to use (default: from PA_DATA_DIR and PA_MODE)"
        )
        parser.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")

    accept = commands.add_parser("accept", help="keep a task John AI proposed")
    accept.add_argument("task", help="the task ID, or the first characters of it")
    dismiss = commands.add_parser("dismiss", help="drop a task John AI proposed")
    dismiss.add_argument("task", help="the task ID, or the first characters of it")
    done = commands.add_parser("done", help="mark one of your tasks as finished")
    done.add_argument("task", help="the task ID, or the first characters of it")
    snooze = commands.add_parser("snooze", help="move the reminder of one of your tasks")
    snooze.add_argument("task", help="the task ID, or the first characters of it")
    snooze.add_argument(
        "when", nargs="+", help="when to remind you, for example tomorrow 9am, in 2 hours or friday"
    )
    due = commands.add_parser("due", help="change when one of your tasks is due")
    due.add_argument("task", help="the task ID, or the first characters of it")
    due.add_argument(
        "when", nargs="+", help="the new due date, for example friday 10:00 or by 2026-12-20"
    )
    rename = commands.add_parser("rename", help="give one of your tasks another title")
    rename.add_argument("task", help="the task ID, or the first characters of it")
    rename.add_argument("title", nargs="+", help="the new title")
    remind = commands.add_parser("remind", help="add one more reminder for one of your tasks")
    remind.add_argument("task", help="the task ID, or the first characters of it")
    remind.add_argument(
        "when", nargs="+", help="when to remind you, for example tomorrow 15:00 or in 2 hours"
    )
    wait = commands.add_parser("wait", help="a task waits for someone else")
    wait.add_argument("task", help="the task ID, or the first characters of it")
    wait.add_argument(
        "until", nargs="*", help="optionally: until <when>, for example until monday 9:00"
    )
    step = commands.add_parser("step", help="tick off, skip or add a step of a task")
    step.add_argument("task", help="the task ID, or the first characters of it")
    step.add_argument(
        "words", nargs="+", help="<n> done, <n> skip, or add <text>, for example 2 done"
    )
    plan = commands.add_parser("plan", help="the steps of a task and how far along it is")
    plan.add_argument("task", help="the task ID, or the first characters of it")
    correct = commands.add_parser("correct", help="tell John AI something it got wrong")
    correct.add_argument("text", nargs="+", help="what John AI should know")
    for name, text in (("pause", "stop reading a source"), ("resume", "read a source again")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("source", help="gmail, calendar, or a source ID")
        owner(sub)
    skills = commands.add_parser(
        "skills",
        help="the skills John AI has: list, show, turn on or off, delete",
        description="Without a word it lists the skills; `john skills <skill>` shows one. "
        "Verbs: enable <skill>, disable <skill>, delete <skill> (a skill John AI wrote; asks "
        "first unless --yes).",
    )
    skills.add_argument("words", nargs="*", metavar="skill-or-verb", help="see the description")
    skills.add_argument("--yes", action="store_true", help="skip the question (delete only)")
    workflows = commands.add_parser(
        "workflows",
        help="what John AI learned to do: list, show, on, off",
        description="Without a word it lists the learned workflows; `john workflows <name>` shows "
        "one. Verbs: off <name>, on <name>, delete <name>, pin <name>, unpin <name>. "
        "Developer: `eval run --scripted --out runs.json`, then `eval score runs.json`, in "
        "two processes (the AD-35 families under sim/action-workflows).",
    )
    workflows.add_argument("words", nargs="*", metavar="name-or-verb", help="see the description")
    workflows.add_argument("--out", type=Path, help="eval run: where to write runs.json")
    workflows.add_argument(
        "--scripted", action="store_true", help="eval run: the offline scripted runner"
    )
    memory = commands.add_parser(
        "memory",
        help="what John AI remembers about you: show, forget, pin, export",
        description="Without a word it shows everything John AI remembers about you. Verbs: "
        "forget <id> (shows what it reaches, then asks), pin <id> (keep it for good), "
        "unpin <id>, history, and export --out <file> "
        "(a Markdown copy on this computer; it stays outside erasure). --counts prints numbers "
        "only.",
    )
    memory.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=("show", "forget", "pin", "unpin", "history", "export"),
    )
    memory.add_argument("target", nargs="?", help="the memory's ID, from `john memory`")
    memory.add_argument(
        "confirm",
        nargs="?",
        choices=("confirm", "messages"),
        help="forget only: `messages` also erases the messages the note came from; `confirm` "
        "skips the question",
    )
    memory.add_argument(
        "last", nargs="?", choices=("confirm",), help="skip the question (after `messages`)"
    )
    memory.add_argument("--yes", action="store_true", help="skip the question (forget only)")
    memory.add_argument("--counts", action="store_true", help="numbers only, no text")
    memory.add_argument("--out", type=Path, help="where export writes the Markdown file")
    task = commands.add_parser("task", help="one task: export it as a proof file")
    task_commands = task.add_subparsers(dest="task_command", required=True)
    export = task_commands.add_parser(
        "export",
        help="write a task and its trail as one HTML file",
        description="One self-contained page (no script, nothing loaded from the internet) with "
        "the task, where it came from, what John AI did and the full trail. It follows the "
        "minimal-replies setting. Default file: ./john-task-<handle>.html.",
    )
    export.add_argument("task", help="the task ID, or the first characters of it")
    export.add_argument(
        "--out", type=Path, help="where to write the file, or a folder for the default name"
    )
    export.add_argument("--force", action="store_true", help="replace the file if it exists")
    owner(export)
    add_global_flags(export, suppress=True)
    tools = commands.add_parser("tools", help="everything John AI uses, on one screen")
    mcp = commands.add_parser(
        "mcp",
        help="MCP servers: programs that give John AI extra tools that read",
        description="Without a word it lists the servers; `john mcp <server>` shows one. "
        "Verbs: add <name> -- <program> [arguments] (asks first, never with --yes), "
        "enable <server> <tool>, disable <server> <tool>, on|off <server>, review <server>, "
        "try <server> <tool> [name=value ...], forget <server>.",
    )
    mcp.__class__ = _McpParser  # the program after `--` is not ours to parse
    mcp.add_argument("words", nargs="*", metavar="server-or-verb", help="see the description")
    mcp.add_argument(
        "--env", action="append", default=[], metavar="NAME=VALUE", help="a plain value (add)"
    )
    mcp.add_argument(
        "--secret-env",
        action="append",
        default=[],
        metavar="NAME",
        help="a secret, typed at a hidden prompt and kept in the secret store (add)",
    )
    mcp.add_argument("--yes", action="store_true", help="skip the question (forget only)")
    add_global_flags(mcp, suppress=True)
    sites = commands.add_parser(
        "sites",
        help="the web sites John AI may read: list, add, remove, refresh; watched sites: browser, "
        "watch <name> on|off, sign-in <name>, read <name>",
    )
    sites.add_argument(
        "action", nargs="?", choices=("list", "add", "remove", "confirm", "refresh", *BROWSER_VERBS)
    )
    sites.add_argument("target", nargs="?", help="the address to add, or the site to remove")
    sites.add_argument("rest", nargs="*", help="more path prefixes to read under (add)")
    sites.add_argument(
        "--paths", nargs="+", metavar="PREFIX", help="path prefixes to read under (add)"
    )
    sites.add_argument("--yes", action="store_true", help="skip the question")
    sites.add_argument(
        "--every", type=int, metavar="HOURS", help="how often to read the site again (add)"
    )
    sites.add_argument(
        "--allow-http", action="store_true", help="allow a plain http address (add; never in chat)"
    )
    new = commands.add_parser(
        "new", help="start a new conversation (John AI keeps what it learned)"
    )
    commands.add_parser("stop", help="end the answer John AI is working on (needs john run)")
    forget = commands.add_parser(
        "forget", help="erase the conversation John AI stored (asks first)"
    )
    forget.add_argument("what", choices=("chat",))
    forget.add_argument("confirm", nargs="?", choices=("confirm",), help="skip the question")
    forget.add_argument("--yes", action="store_true", help="skip the question")
    help_ = commands.add_parser("help", help="the commands John AI understands")
    help_.add_argument("topic", nargs="?", help="one command, for example approve")
    for sub in (
        accept,
        dismiss,
        done,
        snooze,
        due,
        rename,
        remind,
        wait,
        step,
        plan,
        correct,
        skills,
        workflows,
        memory,
        sites,
        new,
        forget,
        help_,
        tools,
        mcp,
    ):
        owner(sub)

    logs = commands.add_parser(
        "logs",
        help="recent activity: what ran and what changed",
        epilog="With --json every entry is one JSON object on its own line (NDJSON), "
        "and --follow keeps adding lines.",
    )
    logs.add_argument("--lines", type=int, default=20, help="entries to show (1 to 200)")
    logs.add_argument("--follow", action="store_true", help="keep watching for new entries")

    service = commands.add_parser(
        "service",
        help="start John AI when you sign in to Windows",
        description="One per-user Scheduled Task named John AI that runs `john run` at your "
        "sign-in. It runs only while you are signed in and never as administrator or SYSTEM, "
        "and never stores a password. Windows only.",
    )
    service_commands = service.add_subparsers(dest="service_command", required=True)
    install = service_commands.add_parser(
        "install", help="create the task, or update it if it exists (asks first)"
    )
    install.add_argument("--yes", action="store_true", help="skip the question")
    service_commands.add_parser("status", help="is it installed, enabled, running; how did it end")
    uninstall = service_commands.add_parser(
        "uninstall", help="remove the John AI task (asks first)"
    )
    uninstall.add_argument("--yes", action="store_true", help="skip the question")
    for sub in service_commands.choices.values():
        add_global_flags(sub, suppress=True)

    update = commands.add_parser(
        "update",
        help="update John AI to the newest version",
        description="Pulls the newest version of the branch John AI was installed from (a "
        "fast-forward only, and only into a folder with no changes of its own) and installs it. "
        "It never changes your data.",
    )
    update.add_argument(
        "--check", action="store_true", help="only say whether a newer version exists"
    )
    uninstall = commands.add_parser(
        "uninstall",
        help="remove John AI from this computer (your data stays)",
        description="Removes the john command, John AI's private environment and, on Windows, "
        "the autostart task. Your data folder is kept unless you also give --delete-data, which "
        "asks its own question.",
    )
    uninstall.add_argument("--yes", action="store_true", help="skip the first question")
    uninstall.add_argument(
        "--delete-data",
        action="store_true",
        help="also delete the data folder (asks again, naming the folder)",
    )

    pairing = commands.add_parser("pairing", help="approve the Telegram account that asked")
    pairing_commands = pairing.add_subparsers(dest="pairing_command", required=True)
    pairing_commands.add_parser("list", help="the accounts that asked to pair, newest first")
    approve = pairing_commands.add_parser("approve", help="bind the account behind a code")
    approve.add_argument("code", help="the code the bot sent to that account")
    approve.add_argument("--yes", action="store_true", help="skip the question")
    for sub in (pairing_commands.choices["list"], approve):
        sub.add_argument(
            "--replace",
            action="store_true",
            help="allow another account while John AI is already paired",
        )
        add_global_flags(sub, suppress=True)
    skin = commands.add_parser(
        "skin",
        help="choose the colours of the command line",
        description="Without a name, lists the four skins. With one, saves it in cli.json in the "
        "data folder. JOHN_SKIN overrides it for one run.",
    )
    skin.add_argument("name", nargs="?", help="ember, harbor, ansi or mono")
    theme = commands.add_parser(
        "theme",
        help="say whether your terminal background is dark or light",
        description="Without a word, shows the setting. dark, light or auto is saved in cli.json "
        "in the data folder. JOHN_THEME overrides it for one run.",
    )
    theme.add_argument("mode", nargs="?", help="dark, light or auto")
    status = commands.choices.get("status")
    if status is not None:
        status.add_argument(
            "--check", action="store_true", help="exit 1 when something needs attention"
        )
        status.epilog = (
            "Exit codes: 0 unless --check is given and something needs attention (then 1). "
            "Where John AI is not set up, it prints the setup card and exits 1."
        )
    for name in _FLAG_VERBS:
        target = commands.choices.get(name)
        if target is not None:
            add_global_flags(target, suppress=True)


# --- the world: an open database, the channel and the services -----------------------------------


@dataclass(slots=True)
class World:
    settings: Settings
    owner: OwnerId
    db: Path
    store: Store
    clock: Clock
    secrets: SecretStore | None
    channel: LocalOwnerChannel
    ask: LazyCliAsk
    minimal: bool
    env_path: Path
    ollama_transport: httpx.BaseTransport | None
    # The y/N of a change the chat agent asked the owner to confirm goes through this relay; the
    # session puts a card with No focused in it while its keyboard is live (D11.9d).
    relay: PromptRelay

    def status_inputs(self, probe: bool) -> StatusInputs:
        """The dashboard inputs. `probe` asks the loopback Ollama (2 s at most); the banner does
        not."""
        runtime = read_run_view(self.db)
        data = read_run_status(self.db)
        heartbeat = data is not None and isinstance(data.get("heartbeat_s"), int)
        ollama: OllamaProbe | None = status_probe(
            self.settings, probe=probe, transport=self.ollama_transport
        )
        hosted = self.settings.model_provider is ModelProvider.ANTHROPIC
        telegram: TelegramInfo = gather_telegram_info(
            self.settings.data_dir, self.secrets, runtime.lines
        )
        return gather_status_inputs(
            self.settings,
            self.store,
            self.channel.ctx,
            self.clock.now(),
            self.db,
            runtime,
            ollama=ollama,
            telegram=telegram,
            env_path=self.env_path if self.env_path.is_file() else None,
            heartbeat=heartbeat,
            web_search=web_search_state(self.settings.web_search, self.secrets),
            hosted_key=stored_hosted_key(self.secrets) if hosted else None,
        )

    def close(self) -> None:
        try:
            self.ask.close()
        finally:
            self.store.close()


def _secrets(seams: ProgramSeams) -> SecretStore | None:
    if seams.secrets is not None:
        return seams.secrets
    try:
        return open_windows_secret_store()
    except PaError:
        return None  # no Credential Manager here: there is no pairing to find either


def open_world(
    args: argparse.Namespace, settings: Settings, ui: Ui, seams: ProgramSeams
) -> World | None:
    """Open the owner's database and build the command channel. None, after saying why, when
    there is no owner or no database yet (nothing is created)."""
    owner_text = getattr(args, "owner", None) or settings.run_owner
    db: Path = getattr(args, "db", None) or database_path(settings)
    if not owner_text or not db.is_file():
        screens.draw_not_set_up(ui, _searched(seams))
        return None
    clock = seams.clock or SystemClock()
    owner = OwnerId(owner_text)
    secrets = _secrets(seams)
    store = open_store(db)
    try:
        ctx = issue_trusted_context(owner, TrustedChannel.CLI, settings.mode)
        binding = None
        if secrets is not None:
            with contextlib.suppress(PaError):
                binding = load_binding(secrets)
        telegram = None if binding is None else telegram_connection_id(binding.bot_id)
        if telegram is not None and store.connections.get_connection(ctx, telegram) is None:
            telegram = None  # paired in the keyring, but this database does not know the bot
        # Every terminal turn is stored on the one local owner connection, paired or not (H1a-2),
        # so a later pairing never moves the history. A row that is not active (a hand-edited
        # database) leaves the terminal without an ask path; `john doctor` says so.
        local = ensure_local_owner_connection(store, ctx, clock)
        control = local.connection_id if local.state is ConnectionState.ACTIVE else None
        conversation = None
        if control is not None:
            log, profile = conversation_services(
                store,
                ctx,
                clock,
                control,
                also_connection_ids=() if telegram is None else (telegram,),
            )
            conversation = ConversationCommands(log, profile)
        # One service for the session's commands and for the ask path's `add_site` action: the
        # pending confirmation codes live in it.
        sites = build_sites_service(store, clock, settings)
        relay = PromptRelay(seams.read or input)
        ask = LazyCliAsk(
            _ask_builder(
                settings, owner, store, secrets, ctx, clock, control, seams, db, sites, relay
            ),
            available=control is not None,
            db_path=db,
            harness=HarnessClient(
                settings,
                db,
                clock=clock,
                language=lambda: cli_language(),
                prompt=relay,
                interactive=_stdin_tty(seams),
                yes_answers=yes_answers,
            ),
        )
        minimal = minimal_replies_setting(
            TelegramEnvironment(data_dir=settings.data_dir, mode=settings.mode, secrets=secrets)
        )
        channel = LocalOwnerChannel(
            store,
            owner,
            clock,
            settings.mode,
            control_connection=control,
            owner_entity=find_owner_entity(store, ctx) or NO_ENTITY,
            conversation=conversation,
            ask=ask,
            sites=sites,
            tools=_tools_service(
                settings, owner, store, secrets, clock, paired=telegram is not None
            ),
            memory_voice=_memory_voice(settings, owner, store, secrets, seams, db),
            manifest=lambda: _deletion_manifest(settings, secrets),
        )
        return World(
            settings,
            owner,
            db,
            store,
            clock,
            secrets,
            channel,
            ask,
            minimal,
            _env_path(seams),
            seams.ollama_transport,
            relay,
        )
    except BaseException:
        store.close()
        raise


def _deletion_manifest(settings: Settings, secrets: SecretStore | None) -> DeletionManifest | None:
    """The deletion manifest of this installation, opened when a forget needs to record itself
    (the terminal's store is opened without it). None in fixture mode, without a keyring, or when
    the manifest cannot be read: the caller then refuses the forget rather than skip the record."""
    if secrets is None or settings.mode is not RuntimeMode.PERSONAL:
        return None
    try:
        return open_deletion_manifest(settings.data_dir / MANIFEST_FILE_NAME, secrets)
    except PaError:
        return None


def _memory_voice(
    settings: Settings,
    owner: OwnerId,
    store: Store,
    secrets: SecretStore | None,
    seams: ProgramSeams,
    db: Path,
) -> Callable[[str], str | None] | None:
    """Says the `/memory` listing in the voice's words (D4.18, OD-6), or None when the voice is off
    or there is no way to reach a model here. The model is the same one the terminal's questions
    use, under the same lock; never while `john run` runs. A chunk the
    voice cannot say faithfully is sent as code wrote it, so no entry is ever lost (counted in the
    log)."""
    factory = seams.ask_deps
    if settings.voice != "model" or factory is None:
        return None

    def say(listing: str) -> str | None:
        import asyncio
        import inspect

        from pa.agents.voice import VoiceWriter
        from pa.cli.ask import model_lock_base
        from pa.ops.backup import instance_lock
        from pa.ops.logging import log_activity
        from pa.ops.memory_view import say_listing

        if lock_is_held(db):
            return None  # `john run` owns the model: the listing stays as code wrote it
        try:
            with instance_lock(model_lock_base(db)):
                deps, closer = factory(settings, owner, store, secrets)
                if deps is None:
                    return None
                writer = VoiceWriter(deps.model)

                async def speak(chunk: str, kind: str) -> str | None:
                    return (await writer.write(chunk, kind)).text

                async def run() -> tuple[str, int]:
                    try:
                        return await say_listing(listing, speak)
                    finally:
                        closed = closer()
                        if inspect.isawaitable(closed):
                            await closed

                text, fallbacks = asyncio.run(run())
        except Exception:
            # No real model, a busy lock, no key or a model that failed: the listing as code wrote
            # it, so the owner always sees every entry.
            log_activity("memory", "voice_unavailable")
            return None
        if fallbacks:
            log_activity("memory", "voice_fallback", count=fallbacks)
        return text

    return say


def _tools_service(
    settings: Settings,
    owner: OwnerId,
    store: Store,
    secrets: SecretStore | None,
    clock: Clock,
    *,
    paired: bool,
) -> ToolsService:
    """The Tools commands of the terminal: the same service the Telegram loop uses. `sources test`
    builds the real read-only adapters on first use (personal mode with a keyring only), and web
    search is read from the settings and the keyring each time."""
    from pa.connectors.neonize_bridge import whatsapp_dir  # lazy: keeps the bridge off import

    built: list[SourceRegistry] = []

    def registry() -> SourceRegistry | None:
        if secrets is None or settings.mode is not RuntimeMode.PERSONAL:
            return None
        if not built:
            from pa.connectors.gmail_filter import gmail_dir
            from pa.ops.sources import HttpGoogleApis, StoreHolder, register_real_sources

            made = SourceRegistry(settings)
            register_real_sources(
                made,
                owner=owner,
                secrets=secrets,
                google=HttpGoogleApis(secrets, clock=clock),
                holder=StoreHolder(),
                whatsapp_folder=whatsapp_dir(settings.data_dir),
                gmail_folder=gmail_dir(settings.data_dir),
                clock=clock,
            )
            built.append(made)
        return built[0]

    return ToolsService(
        store,
        clock,
        mode=settings.mode.value,
        actions=SourceActions(
            store,
            clock,
            secrets=secrets,
            whatsapp_folder=whatsapp_dir(settings.data_dir),
        ),
        registry=registry,
        telegram=lambda: (paired, None),
        web_search=lambda: web_search_state(settings.web_search, secrets).value,
        data_dir=settings.data_dir,
    )


def _ask_builder(
    settings: Settings,
    owner: OwnerId,
    store: Store,
    secrets: SecretStore | None,
    ctx: Any,
    clock: Clock,
    control: Any,
    seams: ProgramSeams,
    db: Path,
    sites: SitesService | None = None,
    relay: PromptRelay | None = None,
) -> Callable[[], CliAsk | None]:
    def build() -> CliAsk | None:
        factory = seams.ask_deps
        if factory is None or control is None:
            return None
        # Imported here: both pull in the model libraries, which only a question needs.
        from pa.channel.confirmations import CliConfirmations, calendar_writers
        from pa.cli.ask import CliAsk

        # The chat agent's `memory` tool forgets at once and `OwnerNotes.forget` writes the deletion
        # record only when one is attached to the store; `open_world` opens the terminal's store
        # without it. Attach it before the agent is built, so a forget in chat is recorded as in
        # Telegram (H5b D5). None in fixture mode, without a keyring or when the record cannot be
        # read: the tool then refuses a forget in personal mode instead of skipping the record.
        if store.deletion_manifest is None:
            opened = _deletion_manifest(settings, secrets)
            if opened is not None:
                opened.attach_directory(store.connections.identity_of)  # the principal twins
            store.deletion_manifest = opened
        deps, closer = factory(settings, owner, store, secrets)
        if deps is None:
            return None
        # A change the chat agent asks the owner to confirm is put as a y/N prompt in this
        # terminal (`CliAsk.confirm_pending`), sent through the same calendar writer.
        parts = deps.chat_agent
        confirmations = CliConfirmations(
            ctx,
            store,
            clock,
            calendar_writers(None if parts is None else parts.calendar),
            prompt=relay or seams.read or input,
            interactive=_stdin_tty(seams),
            language=cli_language(),
        )
        return CliAsk(
            deps,
            ctx,
            clock,
            control,
            db_path=db,
            per_hour=settings.ask_rate_per_hour,
            closer=closer,
            store=store,
            owner_entity=find_owner_entity(store, ctx) or EntityId("no_owner_entity_yet"),
            sites=sites,
            confirmations=confirmations,
        )

    return build


# --- the program -------------------------------------------------------------------------------


def _writer(seams: ProgramSeams) -> Callable[[str], None]:
    """Where a JSON document goes: the stream the screens draw on."""

    def write(text: str) -> None:
        (seams.stdout if seams.stdout is not None else sys.stdout).write(text)

    return write


def _stdin_tty(seams: ProgramSeams) -> bool:
    return (seams.stdin_tty or stdin_is_terminal)()


def _prefs(seams: ProgramSeams, settings: Settings | None = None) -> PrefsLoad:
    """The owner's saved look (`cli.json`). Without settings (onboarding runs before there are
    any) the data folder is the one the environment names; a folder that cannot be read gives the
    defaults."""
    try:
        data_dir = (settings or load_settings(seams)).data_dir
    except Exception:  # settings that cannot load must not stop a command from drawing
        return PrefsLoad(CliPrefs())
    return load_prefs(data_dir)


def _ui(args: argparse.Namespace, seams: ProgramSeams, settings: Settings | None = None) -> Ui:
    stream = seams.stdout if seams.stdout is not None else sys.stdout
    return build_ui(stream, seams.env, flags_from_args(args), prefs=_prefs(seams, settings).prefs)


def _services(
    world: World,
    seams: ProgramSeams,
    args: argparse.Namespace | None = None,
    ui: Ui | None = None,
) -> SessionServices:
    return SessionServices(
        store=world.store,
        channel=world.channel,
        clock=world.clock,
        status_inputs=world.status_inputs,
        minimal=world.minimal,
        history_path=default_history_path(world.settings.data_dir) if seams.history else None,
        language=cli_language(),
        quiet=world.settings.quiet_hours,
        appearance=None if args is None or ui is None else _appearance_hook(args, seams, world, ui),
        relay=world.relay,
    )


def _onboarding_menus(args: argparse.Namespace, seams: ProgramSeams, ui: Ui) -> MenuPort | None:
    """The menus of `john onboard`: no database or settings may exist yet, so only the saved
    preferences of the environment's data folder are read."""
    keyboard = _keyboard(args, seams, None, ui)
    return None if keyboard is None else keyboard.menus


def _appearance_hook(
    args: argparse.Namespace, seams: ProgramSeams, world: World, ui: Ui
) -> AppearanceHook:
    """`/skin` and `/theme` inside the session: where `cli.json` lives, how to read it again, and
    how to build the profile and console its new content gives."""
    stream = seams.stdout if seams.stdout is not None else sys.stdout
    env = seams.env if seams.env is not None else os.environ

    def load() -> PrefsLoad:
        return _prefs(seams, world.settings)

    def rebuild() -> Ui:
        return build_ui(stream, seams.env, flags_from_args(args), prefs=load().prefs)

    return AppearanceHook(world.settings.data_dir, load, env, rebuild)


def _keyboard(
    args: argparse.Namespace, seams: ProgramSeams, settings: Settings | None, ui: Ui
) -> Keyboard | None:
    """The prompt, menus and key watcher for this session, or None for the typed session: not on
    a terminal, a screen reader, `TERM=dumb` or when prompt_toolkit cannot be used (v2 5.1)."""
    env = seams.env if seams.env is not None else os.environ
    if not interactive_ui(ui.profile, stdin_tty=_stdin_tty(seams), env=env):
        return None
    menus_on = menus_enabled(
        pref=_prefs(seams, settings).prefs.menus,
        flag=bool(getattr(args, "no_menus", False)),
        env=env,
    )
    history = (
        default_history_path(settings.data_dir) if seams.history and settings is not None else None
    )
    factory = seams.keyboard or default_keyboard
    return factory(ui.profile, menus_on, history)


def _whatsapp_paired(settings: Settings) -> bool:
    from pa.connectors.neonize_bridge import log_path as bridge_log_path

    return bridge_log_path(settings.data_dir).is_file()


def run_program_command(
    args: argparse.Namespace, settings: Settings, *, prog: str, seams: ProgramSeams | None = None
) -> int | None:
    """Run `args.command` when it is one of ours; None when it is a verb the old handlers own."""
    seams = seams or ProgramSeams()
    command: str | None = args.command
    if command is None and prog == "john":
        name = "session"
    elif command == "sources" and getattr(args, "sources_command", None) in SOURCES_TOOL_VERBS:
        name = "sources"
    elif (
        command == "sources"
        and getattr(args, "sources_command", None) is None
        and not _whatsapp_paired(settings)
    ):
        # The chat list needs a paired WhatsApp; without it `john sources` is the overview of
        # what John AI reads, which says how to connect WhatsApp, never a raw refusal.
        args.sources_command, args.source = "show", None
        name = "sources"
    elif command in {
        "status",
        "doctor",
        "skin",
        "theme",
        "logs",
        "pairing",
        "service",
        "update",
        "uninstall",
        "task",
        *_LINE_VERBS,
    }:
        name = str(command)
    else:
        return None
    ui = _ui(args, seams, settings)
    read = seams.read or input
    return guarded(lambda: _dispatch(name, args, settings, ui, seams, read), ui)


def _dispatch(
    name: str,
    args: argparse.Namespace,
    settings: Settings,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    # Texts that say where a prompt goes depend on the provider (AD-34 section 6.2).
    voice.use_hosted_provider(settings.model_provider is ModelProvider.ANTHROPIC)
    if name == "doctor":
        return _doctor(args, settings, ui, seams)
    if name in {"skin", "theme"}:
        return _appearance(name, args, settings, ui, seams)
    if name == "logs":
        return _logs(args, settings, ui, seams)
    if name == "pairing":
        return _pairing(args, settings, ui, seams, read)
    if name == "service":
        return _service(args, settings, ui, seams, read)
    if name in {"update", "uninstall"}:
        return _lifecycle(name, args, settings, ui, seams, read)
    if name == "help":
        # Help is read before anything is set up: it needs no database, only the command list.
        return _help(args, ui)
    if name == "sites" and (getattr(args, "allow_http", False) or args.every is not None):
        return _sites_with_options(args, settings, ui, seams, read)
    if name == "memory" and (
        (args.action != "forget" and (args.confirm or args.last or args.yes))
        or (args.action == "forget" and _memory_words(args) not in MEMORY_FORGET_WORDS)
    ):
        # `confirm`, `messages` and `--yes` belong to a forget's question; on another action, or in
        # another order, they would be silently ignored, so say so instead.
        ui.error(
            "`confirm`, `messages` and `--yes` only go with `john memory forget <id>`, as "
            "`[messages] [confirm]`.",
            None,
            ui.fix_copy("`john memory forget <id> messages confirm`"),
        )
        return 2
    if name == "workflows" and (getattr(args, "words", None) or [""])[0] == "eval":
        return _workflows_eval(args, ui)  # developer: no database, no owner
    world = open_world(args, settings, ui, seams)
    if world is None:
        return 0 if name == "session" else 1
    try:
        if name == "skills" and (getattr(args, "words", None) or [""])[0] == "delete":
            return _skills_delete(args, world, ui, seams, read)
        if name == "sites" and args.action in BROWSER_VERBS:
            return _browser_sites(args, world, ui)
        if name == "mcp" and _mcp_shell_verb(args):
            return _mcp_shell(args, world, ui, seams, read)
        if name == "memory" and _memory_data_verb(args):
            return _memory_data(args, world, ui)
        if name == "task":
            return _task_export(args, world, ui)
        if name == "status":
            return _status(args, world, ui, _writer(seams))
        if name in _JSON_VERBS and getattr(args, "json", False):
            return _view_json(name, args, world, _writer(seams))
        services = _services(world, seams, args, ui)
        if name == "session":
            keyboard = _keyboard(args, seams, world.settings, ui)
            typing = keyboard is None or keyboard.prompt is None
            return run_session(
                services,
                ui,
                read,
                interactive=_stdin_tty(seams),
                # prompt_toolkit keeps its own history; readline is the typed session's.
                readline_module=readline_or_none() if seams.history and typing else None,
                keyboard=keyboard,
            )
        if name == "sources" and args.sources_command == "recheck-mail":
            return _recheck_mail(world, ui, seams)
        line = _sources_line(args) if name == "sources" else _LINE_VERBS[name](args)
        return run_line(
            services,
            ui,
            line,
            read,
            interactive=_stdin_tty(seams),
            assume_yes=_answered(args)
            if name == "memory"
            else (bool(getattr(args, "yes", False)) or bool(getattr(args, "confirm", None))),
            remove_google_signin=bool(getattr(args, "remove_google_signin", False)),
        )
    finally:
        world.close()


def _task_export(args: argparse.Namespace, world: World, ui: Ui) -> int:
    """`john task export <task>`: the trail of one task as a proof page on this computer. Terminal
    only, like `john memory export`: a chat message can never write a file. An existing file is
    never replaced without `--force`."""
    from pa import __version__

    ctx, now = world.channel.ctx, world.clock.now()
    ids = [o.obligation_id for o in ObligationService(world.store).list_obligations(ctx)]
    resolved = resolve_prefix(str(args.task), ids)
    full = resolved.full
    why = (
        None if full is None else build_why_view(world.store, ctx, full, now, minimal=world.minimal)
    )
    trail = (
        None if full is None else build_trail(world.store, ctx, full, now, minimal=world.minimal)
    )
    if full is None or why is None or trail is None:
        ui.error("No task matches that ID.", None, ui.fix_copy("`john tasks` lists them."))
        return 1
    default_name = Path(f"john-task-{full.partition('_')[2][:6]}.html")
    target: Path = args.out or default_name
    if args.out is not None and args.out.is_dir() and not args.out.is_symlink():
        target = args.out / default_name  # a folder: the default file name inside it
    page = render_proof_html(
        title=why.title, trail=trail_to_json(trail), exported_at=now, version=__version__
    )
    try:
        if not args.force:  # the page holds quotes: not into a git tree, as `john memory export`
            ensure_outside_repository(target.expanduser().parent)
        write_proof(target, page, force=bool(args.force))
    except PaError as exc:
        ui.error(
            exc.failure.message,
            None,
            ui.fix_copy(
                "`--out <file>` names another place; "
                "`--force` replaces a file or writes inside a repository."
            ),
        )
        return 1
    ui.line(f"Wrote {target}")
    return 0


def _memory_data_verb(args: argparse.Namespace) -> bool:
    """`john memory export|history` and `--counts`: data for this computer, code-written."""
    return bool(args.counts) or args.action in {"export", "history"}


def _memory_data(args: argparse.Namespace, world: World, ui: Ui) -> int:
    """The memory as data: numbers (`--counts`), the change log, or a Markdown export. Terminal
    only (OD-5): a chat message can never write a file. The export is refused inside a git working
    tree; its header says the copy is outside erasure."""
    ctx = world.channel.ctx
    view = world.channel.memory
    try:
        if args.counts:
            text = view.counts(ctx)
        elif args.action == "history":
            text = view.history(ctx)
        else:
            if args.out is None:
                ui.error("john memory export needs a file.", None, ui.fix_copy("`--out <file.md>`"))
                return 2
            text = view.export(ctx, args.out)
    except PaError as exc:
        ui.error(exc.failure.message, None, None)
        return 1
    for line in text.splitlines():
        ui.line(line)
    return 0


def _recheck_mail(world: World, ui: Ui, seams: ProgramSeams) -> int:
    """`john sources recheck-mail`: read the headers (no body) of the pending, untriaged stored
    Gmail messages once and retract the bulk ones. Shell only: it makes Gmail calls, so a chat
    message never starts it. Paced, safe to repeat, and it stops when Google asks for fewer
    reads (run it again later)."""
    import anyio

    from pa.ops.mail_filter import RecheckResult, recheck_stored_bulk
    from pa.ops.sources import HttpGoogleApis, google_account_matches

    secrets = world.secrets
    if secrets is None or world.settings.mode is not RuntimeMode.PERSONAL:
        ui.error("There is no Gmail sign-in to read with here.", None, None)
        return 1
    ctx = world.channel.ctx
    gmail = [
        c
        for c in world.store.connections.list_connections(ctx, provider="gmail")
        if google_account_matches(secrets, c)
    ]
    if not gmail:
        ui.error("Gmail is not connected with the saved Google sign-in.", None, None)
        return 1
    apis = HttpGoogleApis(secrets, clock=world.clock)

    async def run() -> RecheckResult:
        try:
            return await recheck_stored_bulk(world.store, ctx, apis.gmail(), now=world.clock.now)
        finally:
            await apis.aclose()

    try:
        result = anyio.run(run)
    except PaError as exc:
        # A typed failure (a rejected sign-in, an unreachable Gmail): its message is code-written.
        ui.error(exc.failure.message, None, None)
        return 1
    ui.note(
        Marker.DONE,
        f"{result.checked} messages checked, {result.retracted} bulk messages removed "
        f"({result.api_calls} Gmail reads, no bodies fetched).",
    )
    if result.stopped_rate_limited:
        ui.line("Google asked for fewer reads; run the command again later.", indent=2)
    return 0


def _help(args: argparse.Namespace, ui: Ui) -> int:
    """`john help [command]` from the shell: the same screen as the session's `/help`, drawn
    without a database, so it can be read before John AI is set up."""
    topic = getattr(args, "topic", None)
    screens.draw_help(ui, topic)
    return 1 if topic is not None and voice.spec_for(topic.lstrip("/").lower()) is None else 0


def _lifecycle(
    name: str,
    args: argparse.Namespace,
    settings: Settings,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    """`john update [--check]` and `john uninstall [--yes] [--delete-data]`: shell verbs of the
    installed command, like `service`. The router, the session and Telegram do not know them."""
    db = database_path(settings)
    ctx = LifecycleContext(
        host=seams.install or InstallHost(),
        data_dir=settings.data_dir,
        running=lambda: db.is_file() and lock_is_held(db),
        read=read,
        tty=_stdin_tty(seams),
        out=_writer(seams),
        as_json=bool(getattr(args, "json", False)),
        yes=bool(getattr(args, "yes", False)),
        delete_data=bool(getattr(args, "delete_data", False)),
        service=seams.service,
    )
    if name == "update":
        return run_update(ui, ctx, check=bool(args.check))
    return run_uninstall(ui, ctx)


def _sites_with_options(
    args: argparse.Namespace,
    settings: Settings,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    """`john sites add <url> --every N` and `--allow-http`: options the chat grammar cannot carry
    (chat can never allow plain http). Same service, same validation, same question; the command
    line runs it with its own caller."""
    if args.action != "add" or not args.target:
        ui.error(
            "--every and --allow-http belong to adding a site.",
            None,
            ui.fix_copy("`john sites add <address> --every 12`"),
        )
        return 2
    from pa.web.cli import run_sources_command

    options = argparse.Namespace(
        sources_command="add-site",
        url=args.target,
        paths=[*(args.rest or ()), *(args.paths or ())],
        every=args.every,
        allow_http=bool(args.allow_http),
        yes=bool(args.yes),
        db=getattr(args, "db", None),
        owner=getattr(args, "owner", None),
    )
    write = _writer(seams)
    return run_sources_command(
        options,
        settings,
        lambda text: write(text + "\n"),
        read=read,
        interactive=_stdin_tty(seams),
        clock=seams.clock,
    )


def _workflows_eval(args: argparse.Namespace, ui: Ui) -> int:
    """`john workflows eval run|score`: the AD-35 families, run and scored in separate processes.
    `run` never reads the expected results; `score` never runs a model."""
    from pa.action_workflows.eval_families import ScriptedRunner, run_families, write_runs
    from pa.action_workflows.eval_score import score_files

    words = list(args.words)[1:]
    try:
        if words == ["run"]:
            if not args.scripted or args.out is None:
                ui.error(
                    "Only the scripted runner is built here; the real-model run is the "
                    "orchestrator's.",
                    None,
                    ui.fix_copy("`john workflows eval run --scripted --out runs.json`"),
                )
                return 2
            runs = run_families(ScriptedRunner())
            write_runs(runs, args.out)
            ui.line(f"{len(runs)} runs written to {args.out}.", indent=2)
            return 0
        if len(words) == 2 and words[0] == "score":
            for line in score_files(Path(words[1])).splitlines():
                ui.line(line)
            return 0
    except PaError as exc:
        ui.error(exc.failure.message, None, None)
        return 1
    ui.error("john workflows eval takes `run` or `score <runs.json>`.", None, None)
    return 2


# Watched sites (AD-42) beside the trusted web sites of `john sites`: the app's Setup > Sites.
BROWSER_VERBS = ("browser", "watch", "sign-in", "read")


def _browser_sites(args: argparse.Namespace, world: World, ui: Ui) -> int:
    """`john sites browser|watch|sign-in|read`: the app's watched-site controls, by site name.
    Adding and removing a site stay in the app, where the owner confirms them with the code."""
    import anyio

    from pa.app import _find_edge
    from pa.browser.sites import BrowserSites, fixture_browsers

    s = world.settings
    fixture = s.mode is not RuntimeMode.PERSONAL
    sites = BrowserSites(
        world.store,
        world.clock,
        s.data_dir,
        browsers=fixture_browsers(s.data_dir, world.clock) if fixture else None,
        executable_path=_find_edge(),
    )
    ctx = world.channel.ctx
    if args.action == "browser":
        rows = sites.list(ctx)
        if not rows:
            ui.line("No watched site yet. Add one in the app: Setup > Sites.", indent=2)
        for site in rows:
            watching = "watching" if site.watching else "not watching"
            ui.line(
                f"{site.name}  {site.host}  {site.state.value}  {watching}  {site.items} items",
                indent=2,
            )
        return 0
    site = None if args.target is None else sites.by_name(ctx, args.target)
    if site is None:
        ui.error("No watched site has that name.", None, ui.fix_copy("`john sites browser`"))
        return 2
    if args.action == "watch":
        if args.rest not in (["on"], ["off"]):
            ui.error("Say on or off.", None, ui.fix_copy(f"`john sites watch {site.name} on`"))
            return 2
        on = sites.set_watch(ctx, site.site_id, args.rest == ["on"])
        ui.note(Marker.DONE, f"{site.name}: {'watching' if on else 'not watching'}.")
        return 0
    if args.action == "sign-in":
        ui.line("Sign in in the window that opens, then close it.", indent=2)
        signed_in = anyio.run(sites.sign_in, ctx, site.site_id)
        if not signed_in:
            ui.error(f"{site.name}: not signed in.", None, None)
            return 1
        ui.note(Marker.DONE, f"{site.name}: signed in.")
        return 0
    anyio.run(sites.read, ctx, site.site_id)
    after = sites.must_get(ctx, site.site_id)
    ui.note(Marker.DONE, f"{after.name}: {after.state.value}, {after.items} items.")
    return 0 if after.state.value == "ok" else 1


def _skills_delete(
    args: argparse.Namespace,
    world: World,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    """`john skills delete <skill>`: shell only (a chat message cannot delete a skill). It asks
    first unless `--yes`, and a line that cannot ask (no terminal) needs `--yes`. The skill's
    history rows stay."""
    from pa.skills.listing import SkillListing

    words = list(args.words)
    if len(words) != 2:
        ui.error(
            "john skills delete needs one skill.", None, ui.fix_copy("`john skills` lists them.")
        )
        return 2
    name = words[1]
    listing = SkillListing(world.store, world.clock)
    if not args.yes:
        if not _stdin_tty(seams):
            ui.error(
                f"{name} is not deleted: there is no one to ask.",
                None,
                ui.fix_copy(f"`john skills delete {name} --yes`"),
            )
            return 1
        answer = ui.read_line(
            read, t(f"  Delete {name}? Its history stays. ", ("[y/N]", Role.MUTED), ": "), tty=True
        ).strip()
        if answer.lower() not in {"y", "yes"}:
            ui.line(f"{name} is kept.", indent=2)
            return 0
    reply = listing.delete(world.channel.ctx, name)
    if reply.refused:
        ui.error(reply.text.removeprefix("\u2717 "), None, None)
        return 1
    ui.note(Marker.DONE, reply.text.removeprefix("\u2713 "))
    return 0


def _mcp_shell_verb(args: argparse.Namespace) -> bool:
    from pa.mcp_client.commands import SHELL_VERBS

    words = getattr(args, "words", None) or []
    return bool(words) and words[0] in SHELL_VERBS


def _mcp_shell(
    args: argparse.Namespace,
    world: World,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    """`john mcp add|enable|on|review|try|forget`: shell-only verbs. They need the owner at the
    keyboard, so the router, the session and Telegram do not know them (they only name the
    command)."""
    from pa.mcp_client.commands import McpShell
    from pa.mcp_client.runner import McpRunner
    from pa.mcp_client.service import McpService

    shell = McpShell(
        ui,
        McpService(
            world.store,
            world.clock,
            data_dir=world.settings.data_dir,
            secrets=world.secrets,
            runner=McpRunner(seams.mcp_limits) if seams.mcp_limits is not None else None,
        ),
        world.channel.ctx,
        read,
        seams.read_secret or _hidden_input,
        _stdin_tty(seams),
        world.clock.now,
        assume_yes=bool(getattr(args, "yes", False)),
    )
    return shell.run(args.words, env=args.env, secret_env=args.secret_env)


_JSON_VERBS = ("tasks", "why", "inbox", "mcp")


def _view_json(
    name: str, args: argparse.Namespace, world: World, out: Callable[[str], None]
) -> int:
    """`john tasks|why|inbox --json`: one document for a script, from the same views the screens
    draw. A task that cannot be resolved is a JSON error and exit 1, never a half answer."""
    ctx, now = world.channel.ctx, world.clock.now()

    def emit(document: dict[str, object]) -> None:
        out(json.dumps(document, indent=2, sort_keys=True) + "\n")

    if name == "mcp":
        from pa.mcp_client.present import mcp_to_json

        words = list(getattr(args, "words", None) or ())
        document = mcp_to_json(world.channel.tools.overview(ctx), words[0] if words else None)
        emit(document)
        return 1 if "error" in document else 0
    if name == "tasks":
        emit(
            tasks_to_json(
                build_tasks_view(
                    world.store,
                    ctx,
                    now,
                    minimal=world.minimal,
                    show_all=bool(getattr(args, "all", False)),
                )
            )
        )
        return 0
    if name == "inbox":
        view, _ = build_inbox_view(world.store, ctx, now, minimal=world.minimal)
        emit(inbox_to_json(view))
        return 0
    ids = [o.obligation_id for o in ObligationService(world.store).list_obligations(ctx)]
    resolved = resolve_prefix(str(args.obligation_id), ids)
    why = (
        None
        if resolved.full is None
        else build_why_view(world.store, ctx, resolved.full, now, minimal=world.minimal)
    )
    if why is None:
        reason = "not_found" if resolved.reason in {"ok", "none"} else resolved.reason
        emit({"schema": 1, "error": reason, "candidates": list(resolved.candidates)})
        return 1
    emit(why_to_json(why))
    return 0


def run_bare_session(
    args: argparse.Namespace, settings: Settings, *, prog: str, seams: ProgramSeams | None = None
) -> int:
    """`john` alone. Not set up: the card, and at a terminal an offer to start `onboard`."""
    seams = seams or ProgramSeams()
    ui = _ui(args, seams, settings)
    read = seams.read or input
    tty = _stdin_tty(seams)
    owner = settings.run_owner
    if not owner or not database_path(settings).is_file():
        # The offer to set up now is a prompt like any other: Ctrl-C or Ctrl-D ends it cleanly.
        outcome: list[tuple[int, bool]] = []

        def offer() -> int:
            outcome.append(run_first_run(ui, bare=True, tty=tty, searched=_searched(seams)))
            return outcome[0][0]

        code = guarded(offer, ui)
        if not outcome or not outcome[0][1]:
            return code
        return run_onboard_command(args, prog=prog, seams=seams)
    return guarded(lambda: _dispatch("session", args, settings, ui, seams, read), ui)


# --- status, doctor, logs ------------------------------------------------------------------------


def _status(args: argparse.Namespace, world: World, ui: Ui, out: Callable[[str], None]) -> int:
    with ui.spinner("Reading status"):
        inputs = world.status_inputs(True)
    return run_status(
        ui,
        inputs,
        as_json=bool(args.json),
        check=bool(getattr(args, "check", False)),
        out=out,
    )


def _doctor(args: argparse.Namespace, settings: Settings, ui: Ui, seams: ProgramSeams) -> int:
    hosted = settings.model_provider is ModelProvider.ANTHROPIC
    label = (
        "Loading the model onto the GPU" if args.load and not hosted else "Checking this computer"
    )
    with ui.spinner(label):
        checks = run_checks(
            settings,
            load=args.load,
            fix=args.fix,
            reset_calibration=bool(getattr(args, "reset_calibration", False)),
            guard=seams.guard,
            transport=seams.ollama_transport,
            secrets=_secrets(seams),
            service=seams.service,
            install=seams.install,
        )
    return run_doctor(
        ui,
        checks,
        load=bool(args.load),
        mode=settings.mode.value,
        ollama_url=display_url(settings.ollama_url),
        as_json=bool(args.json),
        out=_writer(seams),
        prefs_problem=load_prefs(settings.data_dir).problem,
        terminal=True,
        hosted=hosted,
    )


def _appearance(
    name: str, args: argparse.Namespace, settings: Settings, ui: Ui, seams: ProgramSeams
) -> int:
    """`john skin [name]` and `john theme [mode]`: saved in `cli.json` in the data folder. They
    need no database, so they work before John AI is set up."""
    loaded = load_prefs(settings.data_dir)
    env = seams.env if seams.env is not None else os.environ
    if name == "skin":
        return appearance.run_skin(ui, settings.data_dir, args.name, loaded=loaded, env=env)
    return appearance.run_theme(ui, settings.data_dir, args.mode, loaded=loaded, env=env)


def _log_fetcher(
    settings: Settings, seams: ProgramSeams, args: argparse.Namespace
) -> Callable[[], Sequence[LogEntry]]:
    """Entries from the log file and, when there is a database, from its action, task and job
    states. Without a database only the log file is read."""
    clock = seams.clock or SystemClock()
    owner_text = getattr(args, "owner", None) or settings.run_owner
    db = database_path(settings)
    if owner_text and db.is_file():
        ctx = issue_trusted_context(OwnerId(owner_text), TrustedChannel.CLI, settings.mode)

        def with_database() -> Sequence[LogEntry]:
            with open_store(db) as store:
                return gather_log_entries(store, ctx, settings.data_dir, clock.now())

        return with_database

    def activity_only() -> Sequence[LogEntry]:
        return activity_entries(read_activity(log_path(settings.data_dir)))

    return activity_only


def _logs(args: argparse.Namespace, settings: Settings, ui: Ui, seams: ProgramSeams) -> int:
    fetch = _log_fetcher(settings, seams, args)
    lines = int(args.lines)
    if args.follow and not args.json:
        return follow_logs(
            ui,
            fetch,
            lines=lines,
            sleep=seams.sleep or __import__("time").sleep,
            rounds=seams.follow_rounds,
        )
    return run_logs(ui, fetch(), lines=lines, as_json=bool(args.json), out=_writer(seams))


# --- service (Windows autostart) -----------------------------------------------------------------


def _service(
    args: argparse.Namespace,
    settings: Settings,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    """`john service install|status|uninstall`. An admin verb of the shell: the router, the
    session and Telegram do not know it, so it is not in `OWNER_COMMAND_VERBS` and the parity test
    never asks for a chat twin."""
    db = database_path(settings)

    def running() -> bool:
        return db.is_file() and lock_is_held(db)

    command = str(args.service_command)
    return run_service(
        command,
        ui,
        ServiceContext(
            host=seams.service or ServiceHost(),
            data_dir=str(settings.data_dir),
            # Only an install needs the answer, and the check reads the database.
            set_up=command != "install" or not not_set_up(settings),
            running=running,
            read=read,
            tty=_stdin_tty(seams),
            out=_writer(seams),
            as_json=bool(getattr(args, "json", False)),
            yes=bool(getattr(args, "yes", False)),
        ),
    )


# --- pairing -----------------------------------------------------------------------------------


def _pairing(
    args: argparse.Namespace,
    settings: Settings,
    ui: Ui,
    seams: ProgramSeams,
    read: Callable[[str], str],
) -> int:
    clock = seams.clock or SystemClock()
    secrets = _secrets(seams)
    if secrets is None:
        if settings.mode is RuntimeMode.FIXTURE:
            ui.note(Marker.SKIPPED, "Pairing is not used in demo mode.")
            ui.fix(ui.fix_copy("`john onboard` can switch to your real accounts."), indent=2)
            return 1
        ui.error(
            "John AI could not reach the secret store.",
            None,
            ui.fix_copy("`john doctor` checks it."),
        )
        return 1
    env = TelegramEnvironment(
        data_dir=settings.data_dir,
        mode=settings.mode,
        secrets=secrets,
        transport=seams.telegram_transport,
        clock=clock,
    )
    owner_text = settings.run_owner
    db = database_path(settings)
    backend = TelegramPairingBackend(
        env, db=db if db.is_file() else None, owner=OwnerId(owner_text) if owner_text else None
    )
    now = clock.now()
    if args.pairing_command == "list":
        if not args.json and not _telegram_token_stored(env):
            # Without a bot nobody can send a pairing request, running or not: say the real cause.
            ui.note(Marker.ATTENTION, "Telegram is not set up, so no pairing request can arrive.")
            ui.fix(ui.fix_copy("`john onboard telegram` sets it up."), indent=2)
            return 1
        if args.replace:
            TelegramFiles(settings.data_dir).open_replace_window(now)
        _collect_requests(env, settings, ui, db, bool(args.replace), quiet=bool(args.json))
        if not args.json and db.is_file() and lock_is_held(db) and backend.bound_user() is None:
            # An unbound `john run` does not poll for pairing requests: nothing can arrive.
            ui.note(
                Marker.ATTENTION,
                "John AI is running but not paired, so it is not listening for pairing requests.",
            )
            ui.fix(ui.fix_copy("Stop `john run`, then run `john pairing list` again."), indent=2)
        code, rows = pairing_list(ui, backend, now, as_json=bool(args.json))
        if args.json:
            _writer(seams)(json.dumps({"schema": 1, "requests": rows}, indent=2) + "\n")
        return code
    if db.is_file() and lock_is_held(db):
        # The running assistant keeps the binding it read at start: changing the keyring under
        # it would leave two owners (the old one in `john run`, the new one on disk).
        ui.error(
            "John AI is running, so the pairing cannot change now.",
            None,
            ui.fix_copy("Stop `john run`, approve, then start it again."),
        )
        return 1
    return pairing_approve(
        ui,
        backend,
        args.code,
        now,
        replace=bool(args.replace),
        yes=bool(args.yes),
        read=read,
        tty=_stdin_tty(seams),
    )


def _telegram_token_stored(env: TelegramEnvironment) -> bool:
    """Whether a bot token of the right shape is in the keyring; an unreadable store counts as
    stored, so the caller's own error path names that problem instead."""
    try:
        token = env.secret_store().get(TOKEN_KEY)
    except PaError:
        return True
    return bool(token) and TOKEN_SHAPE.fullmatch(token) is not None


def _collect_requests(
    env: TelegramEnvironment,
    settings: Settings,
    ui: Ui,
    db: Path,
    replace: bool,
    *,
    quiet: bool = False,
) -> None:
    """Ask Telegram for new requests when no `john run` is polling. Only while no owner is bound
    or `--replace` opened the window: a bound owner's own messages must not be read and
    confirmed away here."""
    if db.is_file() and lock_is_held(db):
        return  # `john run` polls and records them
    secrets = env.secret_store()
    try:
        binding = load_binding(secrets)
        bound = binding is not None
        token = secrets.get(TOKEN_KEY)
    except PaError:
        return
    if not token or not TOKEN_SHAPE.fullmatch(token) or (bound and not replace):
        return
    files = TelegramFiles(settings.data_dir, int(token.split(":", 1)[0]))  # the offset is the bot's
    client = TelegramClient(token, transport=env.transport)
    try:
        intake = build_pairing_intake(files, env.clock, client, secrets)
        with ui.spinner("Asking Telegram for new requests"):
            collect_pairing_requests(
                client, files, intake, protect_user=None if binding is None else binding.user_id
            )
    except (TelegramApiError, PaError, OSError):
        if not quiet:
            ui.note(
                Marker.ATTENTION,
                "John AI could not reach Telegram, so this list may be out of date.",
            )
    finally:
        client.close()


# --- onboard -----------------------------------------------------------------------------------


def run_onboard_command(
    args: argparse.Namespace, *, prog: str, seams: ProgramSeams | None = None
) -> int:
    """`john onboard [section] [--non-interactive] [--flow ...]` with the Rich console."""
    seams = seams or ProgramSeams()
    ui = _ui(args, seams)
    tty = _stdin_tty(seams)
    onboard_seams = seams.onboard or OnboardSeams(
        secrets=seams.secrets,
        guard=seams.guard,
        clock=seams.clock,
        env_path=_env_path(seams),
        service=seams.service,
    )
    section: str | None = getattr(args, "section", None)
    flow: str | None = getattr(args, "flow", None)
    asked_not_to = bool(getattr(args, "non_interactive", False))
    non_interactive = asked_not_to or not tty

    def command() -> int:
        if non_interactive and section is None:
            settings = _read_onboard_settings(onboard_seams, settings_files(seams))
            statuses = onboarding_status(
                settings,
                env_path=onboard_seams.env_path,
                secrets=onboard_seams.secrets,
                guard=onboard_seams.guard,
                clock=onboard_seams.clock,
                ollama_transport=onboard_seams.ollama_transport,
                advanced=flow == "advanced",
            )
            as_json = bool(getattr(args, "json", False))
            code = run_sections(
                ui,
                statuses,
                as_json=as_json,
                out=_writer(seams),
                numbered=numbered_sections(
                    advanced=flow == "advanced",
                    autostart=(seams.service or ServiceHost()).supported,
                ),
                sees=onboarding_sees(settings),
            )
            if not as_json:
                ui.blank()
                ui.para(flow_line(flow), muted=True)
                if not tty and not asked_not_to:
                    ui.para(NO_TERMINAL, muted=True)
            return code
        console = RichConsole(
            ui,
            sections=numbered_sections(
                advanced=flow == "advanced",
                autostart=(seams.service or ServiceHost()).supported,
            ),
            read=seams.read or input,
            read_secret=seams.read_secret or _hidden_input,
            stdin_tty=tty,
            # Keyboard menus for the answers (D11.9d); None where the terminal cannot run them.
            menus=_onboarding_menus(args, seams, ui),
        )
        return default_run(
            section,
            asked_not_to,
            console=console,
            seams=onboard_seams,
            has_terminal=lambda: tty,
            flow=flow,
        )

    return guarded(command, ui)


def _env_path(seams: ProgramSeams) -> Path:
    """The `.env` this run reads and extends."""
    return seams.env_path if seams.env_path is not None else default_env_path()


def settings_files(seams: ProgramSeams) -> tuple[Path, ...]:
    """Every `.env` that feeds the settings, the later one winning: the data directory's, then
    the current folder's. A test or wrapper that names one file gets only that file."""
    return (seams.env_path,) if seams.env_path is not None else env_search_paths()


def _searched(seams: ProgramSeams) -> tuple[str, ...]:
    """The folders a `.env` was looked for in, when none was found (for the first-run card)."""
    files = settings_files(seams)
    if any(file.is_file() for file in files):
        return ()
    return tuple(dict.fromkeys(str(file.parent) for file in files))


def load_settings(seams: ProgramSeams) -> Settings:
    """The settings of a `john` run: the environment first, then the `.env` files above."""
    return Settings(_env_file=settings_files(seams))  # pyright: ignore[reportCallIssue] - runtime-only argument


def invalid_settings_line(exc: ValidationError, seams: ProgramSeams) -> str:
    """One line for a settings value that does not load: which key and file, and pydantic's reason,
    never the value (it may be a secret). The reason of a custom validator can quote the value, so
    only the built-in kinds are repeated."""
    first = exc.errors(include_input=False, include_url=False)[0]
    field = str(first["loc"][0]) if first["loc"] else "settings"
    key = f"PA_{field}".upper()
    where = "the environment"
    for file in reversed(settings_files(seams)):  # the later file wins
        try:
            text = file.read_text(encoding="utf-8")
        except OSError:
            continue
        if any(line.split("=", 1)[0].strip().upper() == key for line in text.splitlines()):
            where = str(file)
            break
    custom = first["type"] in {"value_error", "assertion_error"}
    reason = "the value is not accepted" if custom else str(first["msg"])
    return f"invalid_input: {key} in {where} is not valid: {reason}"


def _read_onboard_settings(seams: OnboardSeams, files: tuple[Path, ...]) -> Settings:
    factory = seams.settings_factory
    if factory is not None:
        return factory(seams.env_path)
    return Settings(_env_file=files)  # pyright: ignore[reportCallIssue] - runtime-only argument


def _hidden_input(prompt: str) -> str:
    import getpass

    return getpass.getpass(prompt)


# --- the first-run card for verbs that need setup ---------------------------------------------


def first_run_for(
    args: argparse.Namespace, settings: Settings, *, prog: str, seams: ProgramSeams | None = None
) -> int | None:
    """`first_run_gate` for `john`: the John AI card instead of one line. None means go on."""
    seams = seams or ProgramSeams()
    if prog != "john":
        return first_run_gate(args, settings, print, secrets=seams.secrets)
    ui = _ui(args, seams, settings)

    def card(_line: str) -> None:
        screens.draw_not_set_up(ui, _searched(seams))

    return first_run_gate(args, settings, card, secrets=seams.secrets)
