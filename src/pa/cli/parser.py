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

__all__ = ["EXIT_CODES_LINE", "HIDDEN_VERBS", "JOHN_HELP_GROUPS", "ProgramParser", "john_help"]

EXIT_USAGE = 2
EXIT_CODES_LINE = (
    "Exit codes: 0 done, 1 something needs attention or failed, 2 wrong usage,\n"
    "130 stopped with Ctrl-C."
)

# Verbs `john --help` leaves out: developer and probe tooling that `pa --help` lists.
HIDDEN_VERBS = frozenset(
    {
        "probe",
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

# (group, ((verb, what it does), ...)). The test compares this with the registered verbs, so a
# new verb cannot be missing from the help by accident.
JOHN_HELP_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Start here",
        (
            ("onboard", "Set up John AI step by step"),
            ("run", "Start John AI and keep it running"),
            ("status", "Is everything working?"),
            ("doctor", "Check this computer"),
        ),
    ),
    (
        "Your tasks",
        (
            ("tasks", "Your open tasks and the ones John AI proposes"),
            ("why", "Why a task exists: evidence and next step"),
            ("accept", "Keep a task John AI proposed"),
            ("dismiss", "Drop a task"),
            ("done", "Mark a task as finished"),
        ),
    ),
    (
        "Approvals",
        (
            ("inbox", "Approvals waiting for you"),
            ("approve", "Approve an action after you have seen it"),
            ("deny", "Refuse an action"),
            ("reissue", "A new approval code, when the old one is lost"),
        ),
    ),
    (
        "Teach and control",
        (
            ("correct", "Tell John AI something it got wrong"),
            ("pause", "Stop reading a source"),
            ("resume", "Read a source again"),
            ("new", "Start a new conversation"),
            ("forget", "Erase the conversation John AI stored"),
        ),
    ),
    (
        "Also",
        (
            ("logs", "Recent activity: what ran and what changed"),
            ("pairing", "Approve the Telegram account that asked"),
            ("help", "The commands John AI understands"),
        ),
    ),
)

_OPTIONS = (
    ("--json", "One JSON document, for scripts"),
    ("--no-color", "No colour (NO_COLOR=1 does the same)"),
    ("--ascii", "Plain ASCII symbols"),
    ("-v, --verbose", "Add internal names"),
    ("--version", "Show the version"),
    ("-h, --help", "Show this help; `john <command> --help` shows one command"),
)


def john_help() -> str:
    """The root help of `john`, grouped by purpose. Plain ASCII so any console prints it."""
    lines = [
        "John AI CLI: your assistant, from the terminal.",
        "",
        "Usage: john <command> [options]",
        "       john                 opens the John AI session",
        "",
    ]
    for group, verbs in JOHN_HELP_GROUPS:
        lines.append(group)
        lines.extend(f"  {verb:<9} {text}" for verb, text in verbs)
        lines.append("")
    lines.append("Options (before or after the command)")
    lines.extend(f"  {flag:<14} {text}" for flag, text in _OPTIONS)
    lines += ["", EXIT_CODES_LINE, "Developer commands are listed by `pa --help`.", ""]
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
    ("correct", "text"): ("what John AI should know", "Write it after the command."),
    ("pause", "source"): ("a source", "gmail, calendar, or a connection ID."),
    ("resume", "source"): ("a source", "gmail, calendar, or a connection ID."),
    ("forget", "what"): ("what to forget", "Say `john forget chat`."),
    ("pairing", "pairing_command"): ("list or approve", "john pairing list shows who asked."),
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
