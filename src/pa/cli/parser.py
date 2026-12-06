"""The command-line grammar's voice: the root help of `john` and the words of a usage error.

argparse's own output names Python internals (`argument command: invalid choice: 'tsks' (choose
from 'doctor', 'probe', ...)`) and lists every developer verb. This module keeps argparse for the
parsing and replaces only what a person reads: a grouped help for `john`, and one sentence for a
mistyped command or a missing argument, both with exit code 2. It imports nothing heavy, so
`john --version` and `john --help` stay fast.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
import textwrap
from typing import TYPE_CHECKING, NoReturn, TextIO, cast

if TYPE_CHECKING:  # annotation only
    from _typeshed import SupportsWrite

__all__ = [
    "EXIT_CODES_LINE",
    "HIDDEN_VERBS",
    "SHELL_ONLY",
    "ProgramParser",
    "developer_rows",
    "help_rows",
    "john_help",
]

EXIT_USAGE = 2
EXIT_CODES_LINE = (
    "Exit codes: 0 done, 1 something needs attention or failed, 2 wrong usage,\n"
    "130 stopped with Ctrl-C."
)

# Verbs `john --help` leaves out: setup and plumbing that `pa --help` lists. `probe` and `eval` are
# not here: they have their own "Developer" group (D4.17c).
HIDDEN_VERBS = frozenset(
    {
        "google",
        "whatsapp",
        "recovery",
        "backup",
        "sync",
        "telegram",
        "setup",
        "connect",
        "workflow",
        "fixture",
    }
)

# Commands that exist in the shell only: starting, checking and watching John AI.
SHELL_ONLY: tuple[tuple[str, str, str], ...] = (
    ("onboard", "[section]", "Set up John AI step by step"),
    ("run", "", "Start John AI and keep it running"),
    ("app", "[--no-open]", "Open the John AI app (needs john run)"),
    ("doctor", "", "Check this computer"),
    ("skin", "[name]", "Choose the colours: ember, harbor, ansi or mono"),
    ("theme", "[dark|light|auto]", "Say whether your terminal background is dark or light"),
    ("logs", "", "Recent activity: what ran and what changed"),
    ("task", "export <task>", "Save one task's proof page: asked, approved, sent"),
    ("pairing", "list | approve", "Approve the Telegram account that asked"),
    ("sources", "[<action>]", "Which WhatsApp chats are read; show, test, disconnect"),
    ("mcp", "add <name> -- <cmd>", "Add an MCP server (shell only)"),
    ("service", "<action>", "Windows autostart: install, status, uninstall"),
    ("update", "[--check]", "Update John AI to the newest version"),
    ("uninstall", "", "Remove John AI from this computer (your data stays)"),
)
# Session-only lines: they have no shell verb.
# `skin` and `theme` have shell verbs of their own (SHELL_ONLY); the slash forms are the
# session's.
SESSION_ONLY = frozenset({"clear", "quit", "skin", "theme"})
SET_UP_GROUP = "Set up, run and help"
DEVELOPER_GROUP = "Developer"
# Measuring the local model, checking the Claude API and the owner's accounts, and running the
# evaluation harness: for whoever builds John AI. A summary may continue on further lines (after a
# newline). The probe names come from `pa.app`, so the help cannot drift from what exists.
MAX_HELP_WIDTH = 80
_FIRST_PROBES = ("tokens", "tools", "runtime", "context", "thinking")  # the order people know


def developer_rows() -> list[tuple[str, str, str]]:
    from pa import app

    model = [p for p in _FIRST_PROBES if p in app.PROBES]
    model += [p for p in app.PROBES if p not in model]
    accounts = [*app.LIVE_PROBES, app.WHATSAPP_PROBE]
    lines = textwrap.wrap(", ".join(model), 52)
    lines.append(f"{app.CLAUDE_PROBE}: checks the Claude API; it costs money and asks first")
    lines.append(f"{', '.join(accounts)}: read your own accounts once")
    return [
        ("probe", "<name>", "\n".join(["Measure the local model and runtime", *lines])),
        (
            "eval",
            "<command>",
            "Run the evaluation harness\nvalidate, dev-report, run, freeze-sut ...",
        ),
    ]


_OPTIONS = (
    ("--json", "One JSON document, for scripts"),
    ("--no-color", "No colour (NO_COLOR=1 does the same)"),
    ("--ascii", "Plain ASCII symbols"),
    ("--screen-reader", "No art or animation, numbered menus"),
    ("--no-menus", "Type commands instead of using arrow-key menus"),
    ("-v, --verbose", "Add internal names"),
    ("--version", "Show the version"),
    ("-h, --help", "Show this help; `john <command> --help` shows one command"),
)


def help_rows() -> list[tuple[str, list[tuple[str, str, str]]]]:
    """(group, [(verb, argument, summary)]): the session's own `/help` groups and wording, run
    in the shell, then the commands that only exist there. One source, so the two cannot drift."""
    from pa.cli import voice

    groups: list[tuple[str, list[tuple[str, str, str]]]] = []
    session_rows: list[tuple[str, str, str]] = []
    for group in voice.GROUPS:
        rows = [
            (spec.name, spec.arg, spec.summary)
            for spec in voice.COMMANDS
            if spec.group == group and spec.name not in SESSION_ONLY
        ]
        if group == voice.GROUPS[-1]:  # "This session": only `help` has a shell verb
            session_rows = rows
        elif rows:
            groups.append((group, rows))
    groups.append((SET_UP_GROUP, [*SHELL_ONLY, *session_rows]))
    groups.append((DEVELOPER_GROUP, developer_rows()))
    return groups


def john_help() -> str:
    """The root help of `john`: the session's grouped `/help`, as shell commands. Plain ASCII so
    any console prints it."""
    lines = [
        "John AI CLI: your assistant, from the terminal.",
        "",
        "Usage: john <command> [options]",
        "       john                 opens the John AI session",
        "",
    ]
    rows = help_rows()
    column = max(len(f"{verb} {arg}".strip()) for _, group in rows for verb, arg, _ in group) + 2
    for name, group in rows:
        lines.append(name)
        for verb, arg, summary in group:
            first, *more = summary.split("\n")
            lines.append(f"  {f'{verb} {arg}'.strip():<{column}}{first}")
            for line in more:  # a continuation wraps under the summary, never past 80 columns
                room = max(MAX_HELP_WIDTH - 2 - column, 20)
                for piece in textwrap.wrap(line, room, subsequent_indent="  ") or [""]:
                    lines.append(f"  {'':<{column}}{piece}")
    lines += ["", "Options (before or after the command)"]
    flag_column = max(len(flag) for flag, _ in _OPTIONS) + 2
    lines.extend(f"  {flag:<{flag_column}}{text}" for flag, text in _OPTIONS)
    lines += ["", EXIT_CODES_LINE, ""]
    return "\n".join(lines)


# What a missing argument is called, per command: (verb, argparse's name) -> (what, where to look).
_MISSING: dict[tuple[str, str], tuple[str, str]] = {
    ("approve", "approval"): ("an approval ID", "john inbox lists them."),
    ("deny", "approval"): ("an approval ID", "john inbox lists them."),
    ("reissue", "approval"): ("an approval ID", "john inbox lists them."),
    ("why", "task"): ("a task ID", "john tasks lists them."),
    ("accept", "task"): ("a task ID", "john tasks lists them."),
    ("dismiss", "task"): ("a task ID", "john tasks lists them."),
    ("done", "task"): ("a task ID", "john tasks lists them."),
    ("snooze", "task"): ("a task ID", "john tasks lists them."),
    ("snooze", "when"): ("a time", "For example: john snooze <task> tomorrow 9am."),
    ("due", "task"): ("a task ID", "john tasks lists them."),
    ("due", "when"): ("a date", "For example: john due <task> friday 10:00."),
    ("rename", "task"): ("a task ID", "john tasks lists them."),
    ("rename", "title"): ("the new title", "Write it after the task."),
    ("remind", "task"): ("a task ID", "john tasks lists them."),
    ("remind", "when"): ("a time", "For example: john remind <task> tomorrow 15:00."),
    ("wait", "task"): ("a task ID", "john tasks lists them."),
    ("step", "task"): ("a task ID", "john tasks lists them."),
    ("step", "words"): ("a step", "For example: john step <task> 2 done."),
    ("plan", "task"): ("a task ID", "john tasks lists them."),
    ("correct", "text"): ("what John AI should know", "Write it after the command."),
    ("pause", "source"): ("a source", "gmail, calendar, or a connection ID."),
    ("resume", "source"): ("a source", "gmail, calendar, or a connection ID."),
    ("forget", "what"): ("what to forget", "Say `john forget chat`."),
    ("pairing", "pairing_command"): ("list or approve", "john pairing list shows who asked."),
    ("service", "service_command"): (
        "install, status or uninstall",
        "john service status shows where it stands.",
    ),
}
_INVALID_CHOICE = re.compile(r"invalid choice: '([^']*)'")
_REQUIRED = re.compile(r"the following arguments are required: (.+)")


def _is_terminal(stream: object) -> bool:
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty()) if callable(isatty) else False
    except (ValueError, OSError):
        return False


class ProgramParser(argparse.ArgumentParser):
    """`argparse.ArgumentParser` with the program's words for a usage error and, for `john`, a
    curated root help. Parsing is argparse's own."""

    def format_help(self) -> str:
        if " " not in self.prog and self.prog == "john":
            return john_help()
        return super().format_help()

    def print_help(self, file: SupportsWrite[str] | None = None) -> None:
        """On a terminal the root help of `john` is drawn with the small banner and colour; the
        words are `john_help()`'s, byte for byte once the decoration is removed (P12). Anywhere
        else, and for every other command, it is the plain text."""
        stream = file if file is not None else sys.stdout
        if self.prog == "john" and _is_terminal(stream):
            from pa.cli import screens
            from pa.cli.main import build_ui

            ui = build_ui(cast(TextIO, stream), os.environ)
            if ui.profile.decor:
                # No provider is passed: the help is drawn before any settings file is read,
                # so it cannot tell where inference runs and does not say.
                screens.draw_john_help(ui, john_help(), [name for name, _ in help_rows()])
                return
        super().print_help(file)

    def error(self, message: str) -> NoReturn:
        friendly = self._friendly(message)
        if friendly is None:
            super().error(message)
        self.exit(EXIT_USAGE, friendly + "\n")

    def _friendly(self, message: str) -> str | None:
        prog, _, verb = self.prog.partition(" ")
        bad = _INVALID_CHOICE.search(message)
        if bad is not None:
            word = bad.group(1)[:40]
            names = self._choices()
            near = difflib.get_close_matches(word.lower(), names, n=1, cutoff=0.6)
            guess = f' Did you mean "{near[0]}"?' if near else ""
            where = (
                f"{prog} help lists the commands."
                if not verb and prog == "john"
                else f"{self.prog} --help lists them."
            )
            return f'John AI does not know "{word}".{guess} {where}'
        missing = _REQUIRED.search(message)
        if missing is not None:
            name = missing.group(1).split(",")[0].strip()
            what, where = _MISSING.get(
                (verb, name), (f"<{name}>", f"{self.prog} --help shows how.")
            )
            return f"{self.prog} needs {what}. {where}"
        return None

    def _choices(self) -> list[str]:
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage] - the only way to list the verbs
                shown = not self._is_john()
                return [n for n in action.choices if shown or n not in HIDDEN_VERBS]
        return []

    def _is_john(self) -> bool:
        return self.prog.split(" ")[0] == "john"
