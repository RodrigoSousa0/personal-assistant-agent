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
import re
from typing import NoReturn

__all__ = [
    "DEVELOPER",
    "EXIT_CODES_LINE",
    "HIDDEN_VERBS",
    "SHELL_ONLY",
    "ProgramParser",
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
    ("doctor", "", "Check this computer"),
    ("logs", "", "Recent activity: what ran and what changed"),
    ("pairing", "list | approve", "Approve the Telegram account that asked"),
    ("sources", "[<action>]", "Which WhatsApp chats are read; show, test, disconnect"),
    ("mcp", "add <name> -- <cmd>", "Add an MCP server (shell only)"),
    ("service", "<action>", "Windows autostart: install, status, uninstall"),
    ("update", "[--check]", "Update John AI to the newest version"),
    ("uninstall", "", "Remove John AI from this computer (your data stays)"),
)
# Session-only lines: they have no shell verb.
SESSION_ONLY = frozenset({"clear", "quit"})
SET_UP_GROUP = "Set up, run and help"
DEVELOPER_GROUP = "Developer"
# Measuring the local model and running the evaluation harness: for whoever builds John AI. A
# summary may continue on a second line (after a newline).
DEVELOPER: tuple[tuple[str, str, str], ...] = (
    (
        "probe",
        "<name>",
        "Measure the local model and runtime\ntokens, tools, runtime, context, thinking",
    ),
    ("eval", "<command>", "Run the evaluation harness\nvalidate, dev-report, run, freeze-sut ..."),
)

_OPTIONS = (
    ("--json", "One JSON document, for scripts"),
    ("--no-color", "No colour (NO_COLOR=1 does the same)"),
    ("--ascii", "Plain ASCII symbols"),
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
    groups.append((DEVELOPER_GROUP, list(DEVELOPER)))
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
            lines.extend(f"  {'':<{column}}{line}" for line in more)
    lines += ["", "Options (before or after the command)"]
    lines.extend(f"  {flag:<14} {text}" for flag, text in _OPTIONS)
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


class ProgramParser(argparse.ArgumentParser):
    """`argparse.ArgumentParser` with the program's words for a usage error and, for `john`, a
    curated root help. Parsing is argparse's own."""

    def format_help(self) -> str:
        if " " not in self.prog and self.prog == "john":
            return john_help()
        return super().format_help()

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
