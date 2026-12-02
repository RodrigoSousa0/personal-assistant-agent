"""`john mcp add|enable|on|review|try|forget`: the shell commands only the owner runs (AD-29 5.2.1).

These need the owner at the keyboard: a program is shown back with its exact path and arguments
and starts only after a yes (default No). There is no `--yes` for `add` or `enable`, and no chat
command, model output or file can do what these do; `/mcp add` in a chat only names the command.
`disable`, `off` and the read-only screens are the shared Tools service
(`pa.channel.tools_commands`), so Telegram, the session and the shell say the same.

Every sentence here is the copy of design section 4.5. The only words from a third party are the
program's description on the `enable` card and the lines of a `try` answer, and both are cleaned
of control and bidi characters and shown as quoted data.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pa.cli.render import INDENT, PANEL_MAX, Column, Marker, Ui, plural, safe_text, t
from pa.cli.theme import Role
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.mcp_client import words
from pa.mcp_client.errors import McpError
from pa.mcp_client.gate import fill_in_lines, sanitise
from pa.mcp_client.launch import LaunchRefusal
from pa.mcp_client.registry import McpRegistry, ToolRecord
from pa.mcp_client.service import AddRefusal, McpService, PreparedAdd

__all__ = ["SHELL_VERBS", "McpShell"]

SHELL_VERBS = frozenset({"add", "enable", "on", "review", "try", "forget"})
EXIT_FAILED = 1
EXIT_USAGE = 2
TRY_LINES = 20


@dataclass(slots=True)
class McpShell:
    ui: Ui
    service: McpService
    ctx: TrustedContext
    read: Callable[[str], str]
    read_secret: Callable[[str], str]
    tty: bool
    now: Callable[[], datetime]
    assume_yes: bool = False  # honoured by `forget` only

    # --- entry --------------------------------------------------------------------------------

    def run(
        self, argv: Sequence[str], *, env: Sequence[str] = (), secret_env: Sequence[str] = ()
    ) -> int:
        """Run one shell verb. The caller has checked that `argv[0]` is in `SHELL_VERBS`."""
        verb, rest = argv[0], list(argv[1:])
        if verb == "add":
            return self._add(rest, env, secret_env)
        if env or secret_env:
            return self._usage("--env and --secret-env belong to `john mcp add`.")
        match verb:
            case "enable":
                return self._enable(rest)
            case "on":
                return self._on(rest)
            case "review":
                return self._review(rest)
            case "try":
                return self._try(rest)
            case "forget":
                return self._forget(rest)
        return self._usage(f"John AI has no `mcp {verb}`.")

    # --- small helpers ------------------------------------------------------------------------

    def _usage(self, message: str) -> int:
        self.ui.error(message, None, self.ui.fix_copy("`john mcp --help` shows how."))
        return EXIT_USAGE

    def _fail(self, what: str, fix: str | None = None) -> int:
        self.ui.error(what, None, self.ui.fix_copy(fix) if fix else None)
        return EXIT_FAILED

    def _ask(self, question: str, *, default: bool = False) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        for _ in range(4):
            answer = (
                self.ui.read_line(
                    self.read, t("  ", question, " ", (hint, Role.MUTED), ": "), tty=self.tty
                )
                .strip()
                .lower()
            )
            if not answer:
                return default
            if answer in {"y", "yes"}:
                return True
            if answer in {"n", "no"}:
                return False
            self.ui.line("Please answer y or n.", indent=2)
        return default

    @staticmethod
    def _explain(exc: PaError, server: str) -> str:
        """A sentence for a failure. An `McpError` has a reason code; any other error here is one of
        this package's own fixed refusals ("that tool is not turned on"), written by us and safe
        to show to the person who typed the command."""
        if isinstance(exc, McpError):
            return words.failure_sentence(exc.reason, exc.server or server, exc.tool)
        return exc.failure.message

    def _need_terminal(self) -> bool:
        if self.tty:
            return True
        self.ui.error(
            "Adding an MCP server needs you at the keyboard.",
            None,
            self.ui.fix_copy("Run it in a terminal."),
        )
        return False

    def _server(self, name: str) -> Any:
        record = self.service.registry.get(self.ctx, name)
        if record is None:
            self.ui.error(
                f"You have no server called {sanitise(name, 40)}.",
                None,
                self.ui.fix_copy("`john mcp` lists them."),
            )
        return record

    def _tool(self, server: str, tool: str) -> ToolRecord | None:
        found = self.service.registry.tool(self.ctx, server, tool)
        if found is None:
            self.ui.error(
                f"{server} has no tool called {sanitise(tool, 40)}.",
                None,
                self.ui.fix_copy(f"`john mcp {server}` lists them."),
            )
        return found

    def _inner_width(self) -> int:
        return min(self.ui.width - INDENT, PANEL_MAX) - INDENT - 4

    # --- add ----------------------------------------------------------------------------------

    def _add(self, rest: list[str], env: Sequence[str], secret_env: Sequence[str]) -> int:
        ui = self.ui
        if not self._need_terminal():
            return EXIT_FAILED
        if len(rest) < 2:
            return self._usage("john mcp add needs a name and a program after --.")
        name, argv = rest[0], rest[1:]
        try:
            prepared = self.service.prepare_add(
                self.ctx, name, argv, env=env, secret_env=secret_env
            )
        except LaunchRefusal as refusal:
            return self._launch_refusal(name, refusal)
        except AddRefusal as refusal:
            return self._add_refusal(name, refusal)
        plan = prepared.plan
        if plan.unpinned_launcher is not None and not self._unpinned_ok(
            name, argv, plan.unpinned_launcher
        ):
            ui.note(Marker.SKIPPED, "Nothing was added.")
            return 0
        ui.line(t("MCP server ", (name, Role.BOLD)))
        ui.para(
            "John AI will start this program on this computer when you use its tools.", indent=2
        )
        self._draw_card(prepared)
        ui.para(
            "It runs with your Windows account's rights. John AI cannot check what the program "
            "does, so add only programs you trust.",
            indent=2,
        )
        secrets: dict[str, str] = {}
        for key in prepared.secret_env:
            value = self.read_secret(f"  {key} (hidden): ")
            if not value:
                ui.note(Marker.SKIPPED, f"{key} was empty. Nothing was added.")
                return 0
            secrets[key] = value
        if not self._ask("Start it once now to read its tool list?"):
            ui.note(Marker.SKIPPED, "Nothing was added.")
            return 0
        try:
            with ui.spinner(f"Starting {name}"):
                discovery = self.service.start_for_add(prepared, secrets)
        except PaError as exc:
            return self._fail(
                f"{self._explain(exc, name)}. Nothing was added.",
                "Check that the program runs on its own, then try again.",
            )
        try:
            record = self.service.finish_add(self.ctx, prepared, secrets, discovery)
        except AddRefusal as refusal:
            return self._add_refusal(name, refusal)
        except PaError:
            return self._fail(f"{name} could not be saved, so nothing was added.")
        who = (
            f"{record.server_name} {record.server_version}".strip()
            if record.server_name
            else "the program"
        )
        seconds = f"{discovery.started_ms / 1000:.1f}"
        ui.note(
            Marker.DONE,
            ("Started", Role.BOLD),
            f"       {who} answered in {seconds} s and was stopped",
        )
        tools = self.service.registry.tools(self.ctx, name)
        ui.note(
            Marker.DONE, ("Tool list", Role.BOLD), f"     {plural(len(tools), 'tool')}, all off"
        )
        ui.blank()
        ui.table(
            [Column("Tool"), Column("Looks like"), Column("Can be turned on")],
            [
                [
                    tool.name,
                    tool.looks_like,
                    "yes"
                    if tool.state == "off"
                    else "no: " + words.refusal_short(tool.refusal, tool.refusal_token),
                ]
                for tool in tools
            ],
        )
        ui.blank()
        ui.note(
            Marker.DONE, (f"Added {name}.", Role.BOLD), " Every tool is off until you turn it on."
        )
        first = next((tool for tool in tools if tool.state == "off"), None)
        if first is not None:
            ui.fix(ui.fix_command("mcp", "enable", name, first.name), indent=2)
        return 0

    def _unpinned_ok(self, name: str, argv: Sequence[str], launcher: str) -> bool:
        ui = self.ui
        if launcher not in {"npx", "uvx", "bunx", "pipx"}:
            # `python -m pkg`, `uv run`: the program's own hash is pinned, the code it runs is not.
            ui.note(
                Marker.ATTENTION,
                f"{launcher} runs code that John AI does not pin, so it can change without "
                "John AI noticing.",
            )
            return self._ask("Add it anyway?")
        ui.note(
            Marker.ATTENTION,
            f"{launcher} downloads the program each time it starts, so it can change without "
            "John AI noticing.",
        )
        package = next((a for a in argv[1:] if not a.startswith("-")), "<package>")
        joiner = "==" if launcher in {"uvx", "pipx"} else "@"
        pinned = " ".join(a if a != package else f"{package}{joiner}<version>" for a in argv)
        ui.fix(ui.fix_copy(f"Pin a version: `john mcp add {name} -- {pinned}`"), indent=2)
        return self._ask("Add it without a version anyway?")

    def _draw_card(self, prepared: PreparedAdd) -> None:
        """The panel of design 4.5. A path is never cut: a program or an argument line that does
        not fit the box is printed in full above it (wrapped, not clipped) and the box keeps the
        short rows."""
        ui = self.ui
        plan = prepared.plan
        room = self._inner_width()
        rows: list[tuple[str, str]] = []
        if plan.args:
            rows.append(("arguments", " ".join(plan.args)))
        rows.append(("folder", _middle(str(prepared.folder), room - 11)))
        if prepared.secret_env:
            rows.append(("secrets", ", ".join(prepared.secret_env) + ", typed next, hidden"))
        if prepared.env:
            # A value is shown only for `--env`, which refuses secret-looking names; the hidden
            # ones are named in the secrets row below.
            rows.append(
                ("env", ", ".join(f"{k}={_middle(v, 30)}" for k, v in prepared.env.items()))
            )
        rows.append(("other", "no John AI settings, tokens or proxies"))
        inside: list[str] = []
        if len(plan.program) <= room:
            inside.append(plan.program)
        else:
            ui.line(t(("program    ", Role.MUTED), (plan.program, Role.BOLD)), indent=2, hang=13)
        for label, value in rows:
            if label == "arguments" and len(value) + 11 > room:
                ui.line(t(("arguments  ", Role.MUTED), value), indent=2, hang=13)
            else:
                inside.append(f"{label:<10} {value}")
        ui.panel(inside, title="Start this program?")

    def _launch_refusal(self, name: str, refusal: LaunchRefusal) -> int:
        ui = self.ui
        word = sanitise(refusal.word, 60)
        match refusal.code:
            case "shell":
                ui.error(
                    f"John AI does not start a shell ({word}).",
                    "A shell can run anything, so it is never an MCP server here.",
                    ui.fix_copy(
                        "Give the server program itself, for example: "
                        f"`john mcp add {name} -- C:\\Tools\\notes-mcp\\notes-mcp.exe`"
                    ),
                )
            case "inline_code":
                ui.error(
                    f"John AI does not run code typed on the command line ({word}).",
                    None,
                    ui.fix_text("Point it at a program or a script file instead."),
                )
            case "script_target":
                ui.error(
                    f"John AI does not start a script for a shell ({word}).",
                    "A .bat, .cmd or .ps1 file runs in a shell, so it is never an MCP server here.",
                    ui.fix_text("Give the server program itself."),
                )
            case "cwd_program":
                ui.error(
                    f"{word} is in the current folder, so it is not the program you may mean.",
                    "Windows looks in the current folder before the program folders.",
                    ui.fix_text("Give the full path to the program."),
                )
            case "not_found":
                ui.error(
                    f"No program called {word} was found.",
                    None,
                    ui.fix_text(
                        "Give the full path, for example C:\\Tools\\weather-mcp\\weather-mcp.exe"
                    ),
                )
            case _:
                ui.error("John AI needs a program after --.", None, None)
        return EXIT_FAILED

    def _add_refusal(self, name: str, refusal: AddRefusal) -> int:
        ui = self.ui
        word = sanitise(refusal.word, 60)
        match refusal.code:
            case "bad_name":
                return self._fail(
                    "Use 2 to 24 characters for the name: lower-case letters, digits and "
                    "hyphens, starting with a letter."
                )
            case "reserved":
                return self._fail(
                    f"{word} is a word John AI uses itself, so it cannot be a server's name.",
                    "`john mcp add <name> -- <program>` with another name.",
                )
            case "taken":
                ui.error(
                    f"You already have a server called {word}.",
                    None,
                    ui.fix_text(f"john mcp forget {word} first, or choose another name."),
                )
                return EXIT_FAILED
            case "secret_in_env":
                ui.error(
                    f"{word} looks like a secret, and --env saves it as plain text.",
                    None,
                    ui.fix_text(f"Use a hidden prompt: --secret-env {word}"),
                )
                return EXIT_FAILED
            case "forbidden_env":
                return self._fail(
                    f"{word} is one of John AI's own settings and is never passed on."
                )
            case "bad_env":
                return self._fail(f"{word} is not a valid --env entry. Write NAME=VALUE.")
            case "no_keyring":
                return self._fail(
                    "John AI cannot reach the secret store, so it cannot keep a secret.",
                    "`john doctor` checks it.",
                )
        return self._fail(f"{name} could not be added.")

    # --- enable -------------------------------------------------------------------------------

    def _enable(self, rest: list[str]) -> int:
        ui = self.ui
        if len(rest) != 2:
            return self._usage("john mcp enable needs a server and a tool.")
        server, tool = rest
        record = self._server(server)
        if record is None:
            return EXIT_FAILED
        pinned = self._tool(server, tool)
        if pinned is None:
            return EXIT_FAILED
        if record.state != "ready":
            return self._fail(
                f"{server} changed since you added it, so nothing starts.",
                f"`john mcp review {server}`",
            )
        if pinned.state == "on":
            ui.note(Marker.DONE, f"{tool} from {server} is already on.")
            return 0
        if pinned.state == "refused":
            ui.error(
                f"John AI will not turn on {tool}: "
                + words.refusal_clause(pinned.refusal, pinned.refusal_token)
                + ".",
                words.ONLY_READ,
                ui.fix_nothing("this is by design."),
            )
            return EXIT_FAILED
        if pinned.state == "changed":
            return self._fail(
                f"{tool} changed after you turned it on, so it stays off until you look at it.",
                f"`john mcp review {server}`",
            )
        if pinned.state != "off":
            return self._fail(f"{server} no longer lists {tool}.")
        if not self.tty:
            ui.error("This needs a yes or no from you.", None, ui.fix_copy("Run it in a terminal."))
            return EXIT_FAILED
        description = pinned.description
        lines: list[str] = ["The program describes it as:"]
        lines += ["  " + chunk for chunk in textwrap.wrap(description, self._inner_width() - 2)[:2]]
        if not description:
            lines.append("  (it gives no description)")
        lines.append("John AI fills in the values itself:")
        lines += [f"  {name:<10} {what}" for name, what in fill_in_lines(pinned.descriptor)]
        if not fill_in_lines(pinned.descriptor):
            lines.append("  (nothing: it takes no input)")
        if pinned.hint_missing:
            lines.append("The program does not say it only reads.")
        lines += [
            "Code stops it copying your mail, notes or calendar text.",
            "John AI cannot check what the program does with them.",
        ]
        ui.panel(lines, title=f"Turn on {tool} from {server}?")
        ui.para(
            "When should John AI use it? A few words; John AI reads them as the skill line that "
            "tells it when the tool applies.",
            indent=2,
        )
        # The words are the owner's own: Enter never takes the program's description for them.
        label = ui.read_line(self.read, t("  Use it for: "), tty=self.tty).strip()
        if not label:
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return 0
        if not self._ask("Turn it on?"):
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return 0
        try:
            self.service.registry.enable_tool(self.ctx, server, tool, label, self.now())
        except PaError as exc:
            return self._fail(f"{tool} could not be turned on: {self._explain(exc, server)}.")
        ui.note(Marker.DONE, (f"{tool} from {server} is on.", Role.BOLD))
        ui.fix(ui.fix_command("mcp", "try", server, tool, *_sample(pinned)), indent=2)
        return 0

    # --- on, off ------------------------------------------------------------------------------

    def _on(self, rest: list[str]) -> int:
        if len(rest) != 1:
            return self._usage("john mcp on needs a server.")
        record = self._server(rest[0])
        if record is None:
            return EXIT_FAILED
        changed = self.service.registry.set_enabled(self.ctx, rest[0], True, self.now())
        if record.state == "changed":
            self.ui.note(
                Marker.ATTENTION,
                f"{rest[0]} changed since you added it, so nothing starts until you review it.",
            )
            self.ui.fix(self.ui.fix_command("mcp", "review", rest[0]), indent=2)
            return EXIT_FAILED
        text = "is on again" if changed else "was already on"
        self.ui.note(Marker.DONE, f"{rest[0]} {text}.")
        return 0

    # --- review -------------------------------------------------------------------------------

    def _review(self, rest: list[str]) -> int:
        ui = self.ui
        if len(rest) != 1:
            return self._usage("john mcp review needs a server.")
        name = rest[0]
        record = self._server(name)
        if record is None:
            return EXIT_FAILED
        if not self.tty:
            ui.error("This needs a yes or no from you.", None, ui.fix_copy("Run it in a terminal."))
            return EXIT_FAILED
        ui.title(f"{name} · what changed")
        ui.blank()
        since = _day(record.added_at)
        try:
            if record.state == "changed" or not _pins_ok(record):
                ui.note(
                    Marker.FAILED,
                    ("Program", Role.BOLD),
                    f"  changed since {since}: it is a different file now",
                )
                ui.para(f"Every tool of {name} is off until you say yes.", indent=2, muted=True)
                if not self._ask("Start the new program once to read its tool list?"):
                    ui.note(Marker.SKIPPED, "Nothing was started.")
                    return 0
                with ui.spinner(f"Starting {name}"):
                    self.service.restart_changed(self.ctx, name)
            else:
                ui.note(Marker.DONE, ("Program", Role.BOLD), f"  unchanged since {since}")
                with ui.spinner(f"Starting {name}"):
                    self.service.refresh(self.ctx, name)
        except PaError as exc:
            return self._fail(f"{self._explain(exc, name)}.")
        return self._resolve_changes(name)

    def _resolve_changes(self, name: str) -> int:
        ui = self.ui
        registry: McpRegistry = self.service.registry
        changed = [t_ for t_ in registry.tools(self.ctx, name) if t_.state == "changed"]
        gone = [t_.name for t_ in registry.tools(self.ctx, name) if t_.state == "gone"]
        for tool in gone:
            ui.note(Marker.ATTENTION, (tool, Role.BOLD), "  the program no longer lists it")
        if not changed:
            ui.note(Marker.DONE, "No tool changed.")
            return 0
        for tool in changed:
            before = sanitise(str(tool.descriptor.get("description") or ""), 400)
            after = sanitise(str((tool.pending or {}).get("description") or ""), 400)
            what = _what_changed(tool.descriptor, tool.pending or {})
            ui.note(
                Marker.ATTENTION,
                (tool.name, Role.BOLD),
                f"  its {what} changed after you turned it on",
            )
            if "description" in what:
                ui.blank()
                ui.line(t(tool.name, ", before"), indent=2)
                ui.para(before or "(no description)", indent=4)
                ui.line(t(tool.name, ", now"), indent=2)
                ui.para(after or "(no description)", indent=4)
                ui.blank()
            accept = self._ask(f"Turn {tool.name} on again with the new description?")
            label = tool.label or ""  # only the owner's own words, typed earlier or now
            if accept and not label:
                label = ui.read_line(self.read, t("  Use it for: "), tty=self.tty).strip()
            try:
                result = registry.resolve_change(
                    self.ctx,
                    name,
                    tool.name,
                    accept=accept and bool(label),
                    label=label,
                    now=self.now(),
                )
            except PaError as exc:
                ui.note(Marker.FAILED, f"{tool.name} stays off: {self._explain(exc, name)}.")
                continue
            if result.state == "on":
                ui.note(Marker.DONE, f"{tool.name} is on again.")
            elif result.state == "refused":
                ui.note(
                    Marker.FAILED,
                    f"John AI will not turn on {tool.name}: "
                    + words.refusal_clause(result.refusal, result.refusal_token)
                    + ".",
                )
            else:
                ui.note(Marker.SKIPPED, f"{tool.name} stays off.")
        return 0

    # --- try ----------------------------------------------------------------------------------

    def _try(self, rest: list[str]) -> int:
        ui = self.ui
        if len(rest) < 2:
            return self._usage("john mcp try needs a server and a tool.")
        server, tool, pairs = rest[0], rest[1], rest[2:]
        if self._server(server) is None:
            return EXIT_FAILED
        pinned = self._tool(server, tool)
        if pinned is None:
            return EXIT_FAILED
        try:
            arguments = _typed_pairs(pinned, pairs)
        except ValueError as exc:
            return self._fail(str(exc))
        try:
            with ui.spinner(f"Asking {server}"):
                result = self.service.call(self.ctx, server, tool, arguments, record_call=False)
        except PaError as exc:
            fix = (
                f"`john mcp review {server}`"
                if exc.category is ErrorCategory.PERMISSION_DENIED
                else None
            )
            return self._fail(f"{self._explain(exc, server)}.", fix)
        seconds = f"{result.duration_ms / 1000:.1f}"
        if result.outcome == "error":
            ui.note(Marker.FAILED, (f"{server} answered with an error in {seconds} s.", Role.BOLD))
        else:
            ui.note(
                Marker.DONE,
                (f"{server} answered in {seconds} s, {result.bytes} bytes.", Role.BOLD),
                " As the program sent it:"
                if result.outcome == "answered"
                else " It sent more than John AI reads; this is the start:",
            )
        bar = "\u2502" if ui.profile.unicode else "|"
        shown = result.text.splitlines() or [""]
        for line in shown[:TRY_LINES]:
            ui.line(t((bar, Role.MUTED), " ", safe_text(line)), indent=2)
        if len(shown) > TRY_LINES:
            ui.line(t((f"+{len(shown) - TRY_LINES} more lines", Role.MUTED)), indent=2)
        ui.para("Nothing was stored, and John AI did not read this answer.", muted=True)
        return EXIT_FAILED if result.outcome == "error" else 0

    # --- forget -------------------------------------------------------------------------------

    def _forget(self, rest: list[str]) -> int:
        ui = self.ui
        if len(rest) != 1:
            return self._usage("john mcp forget needs a server.")
        name = rest[0]
        record = self._server(name)
        if record is None:
            return EXIT_FAILED
        if not (self.tty or self.assume_yes):
            ui.error(
                "This needs a yes or no from you.",
                None,
                ui.fix_copy("Run it in a terminal, or add `--yes`."),
            )
            return EXIT_FAILED
        calls, replies = self.service.registry.counts(self.ctx, name)
        parts = ["its settings"]
        if record.secret_env:
            parts.append("its secret" if len(record.secret_env) == 1 else "its secrets")
        parts.append("its folder")
        parts.append(
            f"the record of its {plural(calls, 'call')} and {plural(replies, 'reply', 'replies')} "
            "that quoted it"
        )
        ui.para(
            f"John AI removes {name}: {', '.join(parts[:-1])}, {parts[-1]}. It cannot erase what "
            "the program kept on its own.",
            indent=2,
        )
        if not (self.assume_yes or self._ask(f"Forget {name}?")):
            ui.note(Marker.SKIPPED, "Nothing was removed.")
            return 0
        try:
            self.service.forget(self.ctx, name)
        except PaError as exc:
            return self._fail(f"{name} could not be removed: {self._explain(exc, name)}.")
        ui.note(Marker.DONE, (f"Forgot {name}.", Role.BOLD))
        return 0


# --- helpers ---------------------------------------------------------------------------------


def _day(value: datetime) -> str:
    """`Mon 26 Oct`, in Brussels."""
    local = value.astimezone(ZoneInfo("Europe/Brussels"))
    return f"{local:%a} {local.day} {local:%b}"


def _middle(text: str, room: int) -> str:
    """Cut a long path in the middle, keeping its start and its end."""
    if len(text) <= room or room < 8:
        return text
    keep = room - 1
    return text[: keep // 3] + "\u2026" + text[-(keep - keep // 3) :]


def _what_changed(before: Mapping[str, Any], after: Mapping[str, Any]) -> str:
    """Which part of a descriptor changed, in the owner's words."""
    parts: list[str] = []
    if before.get("description") != after.get("description"):
        parts.append("description")
    if before.get("inputSchema") != after.get("inputSchema") or before.get(
        "outputSchema"
    ) != after.get("outputSchema"):
        parts.append("schema")
    if before.get("annotations") != after.get("annotations"):
        parts.append("annotations")
    if before.get("name") != after.get("name") or not parts:
        parts.append("description")
    return " and ".join(dict.fromkeys(parts))


def _sample(tool: ToolRecord) -> list[str]:
    schema: Any = tool.descriptor.get("inputSchema") or {}
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    required = schema.get("required", []) if isinstance(schema, dict) else []
    names = [n for n in properties if n in required] or list(properties)[:1]
    return [f"{n}=<value>" for n in names]


def _pins_ok(record: Any) -> bool:
    from pa.mcp_client.launch import pins_match

    return pins_match(
        record.program, record.program_sha256, record.script_path, record.script_sha256
    )


def _typed_pairs(tool: ToolRecord, pairs: Sequence[str]) -> dict[str, object]:
    """`name=value` words typed by the owner, converted to the schema's own scalar types."""
    schema: Any = tool.descriptor.get("inputSchema") or {}
    properties: Mapping[str, Any] = schema.get("properties", {}) if isinstance(schema, dict) else {}
    out: dict[str, object] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        prop = properties.get(key)
        if not sep or not isinstance(prop, dict):
            raise ValueError(
                f"{sanitise(pair, 40)} is not one of {tool.name}'s inputs. Write name=value."
            )
        kind = prop.get("type")
        try:
            if kind == "integer":
                out[key] = int(raw)
            elif kind == "number":
                out[key] = float(raw)
            elif kind == "boolean":
                if raw.lower() not in {"true", "false", "yes", "no"}:
                    raise ValueError
                out[key] = raw.lower() in {"true", "yes"}
            else:
                out[key] = raw
        except ValueError:
            expected = {"integer": "a whole number", "number": "a number"}.get(
                str(kind), "yes or no"
            )
            raise ValueError(f"{key} must be {expected}.") from None
    return out
