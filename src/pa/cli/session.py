"""The John AI session: a local owner channel in the terminal (design spec section 4a).

Slash commands go to the same router and `OwnerCommandHandler` as Telegram, through
`LocalOwnerChannel`, whose owner comes from the local trusted configuration and never from what is
typed. Reads (`/status`, `/tasks`, `/why`, `/inbox`) draw views built from the same services.
Free text goes to the same ask path as Telegram's (D4.11) through `LocalOwnerChannel`: a greeting
gets the help text, a question gets the answer, with a spinner while it is prepared. It is never run
as a command. `/new` and `/forget chat [confirm]` are the conversation commands; `/forget chat`
asks yes or no first (the chat asks for the exact `confirm` line instead).

Completion and history use the standard library's `readline` where it exists (Linux, macOS); on
Windows the replacements are the unique-prefix run of read-only commands, the numbered pick and
short IDs. History never keeps `/approve`, `/correct`, `/reissue`, free text or a line with a code.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from rich.text import Text

from pa.channel.owner_text import ascii_line
from pa.cli import screens, voice
from pa.cli.local_channel import LocalOwnerChannel, LocalResult, ReplyKind
from pa.cli.render import Marker, Ui, mask_id, short_id, strip_controls, t
from pa.cli.reply import Reply
from pa.cli.theme import ASCII, Role
from pa.cli.views import (
    InboxEntry,
    Resolved,
    StatusInputs,
    TaskItem,
    build_banner_view,
    build_inbox_view,
    build_status_view,
    build_tasks_view,
    build_why_view,
    resolve_prefix,
    task_due_text,
)
from pa.core.clock import Clock
from pa.core.models import ObligationState
from pa.core.results import PaError
from pa.db.store import Store
from pa.obligations.service import ObligationService, is_open
from pa.ops.tools_catalog import ToolsOverview

__all__ = [
    "LineEditing",
    "Session",
    "SessionServices",
    "history_allowed",
    "run_line",
    "run_session",
]

PICK_MAX = 9
WORKING_LINE = "Working on it..."  # the screen reader's one line while the model answers
CACHE_S = 2.0
_READ_ONLY = frozenset(spec.name for spec in voice.COMMANDS if not spec.mutating)
_NO_HISTORY = frozenset({"approve", "correct", "reissue"})
ALIASES = {"start": "help"}  # Telegram's first message to a bot is `/start`: it means help
_CODE = re.compile(r"\b[A-Z2-9]{6,10}\b")  # a pairing code (the project's code alphabet)


@dataclass(slots=True)
class SessionServices:
    """What the session needs, all injectable: part 2 builds the real ones."""

    store: Store
    channel: LocalOwnerChannel
    clock: Clock
    # Builds the dashboard inputs; the flag says whether to ask Ollama (the banner never does).
    status_inputs: Callable[[bool], StatusInputs]
    minimal: bool = False  # PA_TELEGRAM_MINIMAL_REPLIES: hide titles and previews
    history_path: Path | None = None


def history_allowed(line: str) -> bool:
    """Lines that may be saved to the history file: slash commands that carry no secret."""
    stripped = line.strip()
    if not stripped.startswith("/"):
        return False
    word = stripped[1:].split(" ", 1)[0].lower()
    # Only commands John AI knows: a mistyped line may be anything, a pasted code included.
    return (
        voice.spec_for(ALIASES.get(word, word)) is not None
        and word not in _NO_HISTORY
        and _CODE.search(stripped) is None
        # A confirmation code is shown as ABCD-EFGH, which the pairing-code pattern misses.
        and not (word in {"sites", "sources"} and " confirm" in stripped.lower())
    )


# --- completion and history (standard library only) ----------------------------------------------


class LineEditing:
    """`readline` tab completion and history. Absent `readline` (Windows) it does nothing, and a
    history file that cannot be read is ignored."""

    def __init__(
        self,
        module: Any,
        history_path: Path | None,
        candidates: Callable[[str], list[str]],
    ) -> None:
        self._rl = module
        self._path = history_path
        self._candidates = candidates
        self._matches: list[str] = []

    @property
    def available(self) -> bool:
        return self._rl is not None

    def start(self) -> None:
        rl = self._rl
        if rl is None:
            return
        rl.set_completer_delims(" ")
        rl.set_completer(self._complete)
        libedit = "libedit" in (getattr(rl, "__doc__", "") or "")
        rl.parse_and_bind("bind ^I rl_complete" if libedit else "tab: complete")
        rl.set_history_length(200)
        if self._path is not None:
            with contextlib.suppress(OSError, ValueError):
                rl.read_history_file(str(self._path))

    def _complete(self, text: str, state: int) -> str | None:
        if state == 0:
            buffer = self._rl.get_line_buffer()
            self._matches = [m for m in self._candidates(buffer) if m.startswith(text)]
        return self._matches[state] if state < len(self._matches) else None

    def after_line(self, line: str) -> None:
        """`readline` already added the line; take it back out when it must not be kept."""
        rl = self._rl
        if rl is None or history_allowed(line):
            return
        length = rl.get_current_history_length()
        if length > 0:
            rl.remove_history_item(length - 1)

    def stop(self) -> None:
        rl = self._rl
        if rl is None or self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Owner-only from the first byte: create the file with the mode, then let readline
            # write into it (a chmod after the write would leave a window).
            os.close(os.open(self._path, os.O_WRONLY | os.O_CREAT, 0o600))
            self._path.chmod(0o600)  # an older file; a no-op on Windows
            rl.write_history_file(str(self._path))
        except (OSError, ValueError):
            pass


@dataclass(slots=True)
class _Cache:
    at: float = -1.0
    values: dict[str, list[str]] = field(default_factory=dict)


# --- the session ---------------------------------------------------------------------------------


class Session:
    def __init__(
        self,
        services: SessionServices,
        ui: Ui,
        input_fn: Callable[[str], str],
        *,
        interactive: bool = True,
        readline_module: Any = None,
        monotonic: Callable[[], float] = time.monotonic,
        in_session: bool = True,
        assume_yes: bool = False,
        remove_google_signin: bool = False,
    ) -> None:
        self._s = services
        self._ui = ui
        # Hints name slash commands (`/tasks`) inside the session and shell verbs (`john tasks`)
        # when one verb runs through here (`run_line`).
        ui.in_session = in_session
        self._assume_yes = assume_yes
        self._remove_google_signin = remove_google_signin
        self.failed = False  # the last line ended in a refusal or a "no such thing"
        self._input = input_fn
        self._interactive = interactive
        self._monotonic = monotonic
        self._cache = _Cache()
        self._lines: dict[
            str, str
        ] = {}  # action ID -> a reissued approve line, kept in memory only
        self._edit = LineEditing(readline_module, services.history_path, self._candidates)
        self._warned = False

    # --- loop ---------------------------------------------------------------------------------

    def run(self) -> int:
        ui = self._ui
        self._edit.start()
        try:
            self._banner()
            while True:
                ui.flush_blank()
                prompt = t((f"john {ui.glyphs.prompt}", Role.ACCENT), " ")
                try:
                    line = ui.read_line(self._input, prompt, tty=self._interactive)
                except EOFError:
                    ui.line("")
                    return 0
                except KeyboardInterrupt:
                    ui.line("")
                    if self._warned:
                        return 0
                    self._warned = True
                    ui.line(t(("Press Ctrl-C again or type /quit to leave.", Role.MUTED)))
                    ui.blank()
                    continue
                self._warned = False
                ui.reset_spacing()
                line = line.strip()
                if not line:
                    continue
                self._edit.after_line(line)
                if self._dispatch(line):
                    return 0
                ui.blank()
        finally:
            self._edit.stop()

    def run_line(self, line: str) -> int:
        """Run one line as `john <verb>` does: no banner, no loop. The same dispatcher as the
        session, so a verb and its slash command cannot differ. 0 when it worked, 1 when the
        line ended in a refusal or named something that does not exist."""
        self.failed = False
        self._dispatch(line.strip())
        return 1 if self.failed else 0

    def _banner(self) -> None:
        inputs = self._s.status_inputs(False)
        screens.draw_banner(self._ui, build_banner_view(inputs), tab_hint=self._edit_available())
        self._ui.blank()

    def _edit_available(self) -> bool:
        return self._edit.available

    # --- dispatch -----------------------------------------------------------------------------

    def _dispatch(self, line: str) -> bool:
        """Run one line; True means leave."""
        ui = self._ui
        name, argument = "ask", ""
        if line.startswith("/"):
            word, _, argument = line[1:].partition(" ")
            word, argument = word.lower(), argument.strip()
            found = self._command_name(ALIASES.get(word, word))
            if found is None:
                return False
            name = found
        try:
            if name == "ask":
                self._free_text(line)
                return False
            return self._run_command(name, argument)
        except KeyboardInterrupt:
            ui.line("")
            ui.note(Marker.SKIPPED, ("Stopped.", Role.BOLD))
        except PaError as exc:
            reply = voice.reword_reply(name, str(exc), category=exc.category.value)
            screens.draw_reply(ui, reply)
            self.failed = True
        except Exception as exc:  # nothing may leave the prompt as a traceback
            screens.draw_unexpected(ui, exc)
            self.failed = True
        return False

    def _command_name(self, word: str) -> str | None:
        ui = self._ui
        if voice.spec_for(word) is not None:
            return word
        # A unique prefix of a read-only command runs it; a mutating one needs its full name.
        prefixed = [n for n in voice.COMMAND_NAMES if n.startswith(word)] if word else []
        read_only = [n for n in prefixed if n in _READ_ONLY]
        if len(read_only) == 1 and len(prefixed) == 1:
            return read_only[0]
        if len(prefixed) > 1:
            screens.draw_ambiguous_command(ui, word, prefixed)
            self.failed = True
            return None
        suggestion = prefixed[0] if prefixed else voice.did_you_mean(word)
        screens.draw_unknown_command(ui, word, suggestion)
        self.failed = True
        return None

    def _run_command(self, name: str, argument: str) -> bool:
        match name:
            case "quit":
                return True
            case "clear":
                if self._ui.profile.live:
                    self._ui.console.clear()
            case "help":
                screens.draw_help(self._ui, argument or None)
            case "status":
                self._status()
            case "tasks":
                self._tasks(show_all=argument.lower() == "all")
            case "why":
                self._why(argument)
            case "inbox":
                self._inbox()
            case "accept" | "dismiss" | "done":
                self._decide(name, argument)
            case "snooze":
                self._snooze(argument)
            case "approve":
                self._approve(argument)
            case "deny":
                self._deny(argument)
            case "reissue":
                self._reissue(argument)
            case "correct":
                self._simple(name, f"/correct {argument}" if argument else "", argument)
            case "pause" | "resume":
                self._pause_resume(name, argument)
            case "skills":
                self._simple("skills", f"/skills {argument}".strip(), argument)
            case "sites":
                self._sites(argument)
            case "tools":
                screens.draw_tools(self._ui, self._overview())
            case "mcp":
                self._mcp(argument)
            case "sources":
                self._sources(argument)
            case "new":
                self._send("new", "/new", "")
            case "forget":
                self._forget(argument)
        return False

    # --- free text ----------------------------------------------------------------------------

    def _free_text(self, text: str) -> None:
        """Plain words go through the owner router like a Telegram message: a greeting gets the
        help text, a question the answer. The answer is model text: controls are stripped."""
        ui = self._ui
        if ui.profile.screen_reader:
            ui.line(WORKING_LINE)  # no animation: one line, then the result (v2 section 5.4)
        with ui.spinner(f"Thinking{ui.glyphs.ellipsis}"):
            result: LocalResult = self._s.channel.run(text)
        if result.refused:
            screens.draw_reply(ui, voice.reword_reply("ask", result.text, category=result.category))
            self.failed = True
            return
        if result.kind is ReplyKind.QUESTION and not self._s.channel.can_ask:
            screens.draw_free_text(ui)
            return
        reply = result.reply
        if reply is not None and (ui.profile.decor or ui.profile.screen_reader):
            self._draw_turn(reply)
            self._cache.at = -1.0
            return
        plain = ui.glyphs is ASCII  # the marker emoji of a result line have ASCII twins
        for piece in result.text.splitlines():
            clean = strip_controls(piece).strip()
            if clean:
                ui.line(ascii_line(clean) if plain else clean)
        if result.kind is ReplyKind.QUESTION:
            # A change the answer asked the owner to confirm is put now, after the answer, as a
            # y/N prompt; what became of it is a code-written line.
            for line in self._s.channel.confirm_pending():
                clean = strip_controls(line).strip()
                if clean:
                    ui.line(ascii_line(clean) if plain else clean)
        self._cache.at = -1.0  # a recorded session may have changed what completes

    def _draw_turn(self, reply: Reply) -> None:
        """A turn on a terminal or for a screen reader (v2 section 2.7): the model's words in the
        gutter under the code-written label, a blank line, then the result lines behind their
        record bars. Model text is never drawn as a system line (P13): the bars are drawn from
        `reply.records` and from the confirmation lines, both written by code."""
        ui = self._ui
        if reply.model.strip():
            ui.reply(reply.model)
        if reply.records:
            if reply.model.strip():
                ui.blank()
            ui.records(reply.records)
        for line in reply.private.splitlines():
            clean = strip_controls(line).strip()
            if clean:
                ui.blank()
                ui.line(clean)
        confirmed = [
            clean
            for line in self._s.channel.confirm_pending()
            if (clean := strip_controls(line).strip())
        ]
        if confirmed:
            if reply.model.strip() or reply.records:
                ui.blank()
            ui.records(confirmed)

    def _forget(self, argument: str) -> None:
        """`/forget chat` explains, then asks; `/forget chat confirm` is the exact line that
        erases at once, as in the chat."""
        ui = self._ui
        words = argument.lower().split()
        if words == ["chat", "confirm"]:
            self._send("forget", "/forget chat confirm", "")
            return
        if words != ["chat"]:
            self.failed = True
            ui.note(Marker.FAILED, "Say what to forget: ", ("/forget chat", Role.CMD), ".")
            return
        result = self._s.channel.run("/forget chat")
        reply = voice.reword_reply("forget", result.text, category=result.category)
        screens.draw_reply(ui, reply)
        if result.refused:
            self.failed = True
            return
        if result.nothing_to_do:  # nothing is stored, so there is nothing to ask about
            return
        if not (self._assume_yes or self._interactive or self._ui.in_session):
            # A verb run without a terminal is not answered by guessing (spec 5.2).
            self.failed = True
            screens.draw_not_a_terminal(ui)
            return
        if not self._confirm("Erase it?", default=False):
            ui.note(Marker.SKIPPED, "Nothing was erased.")
            return
        self._send("forget", "/forget chat confirm", "")

    def _sites(self, argument: str) -> None:
        """`/sites ...`. Listing, confirming and refreshing are sent as typed. `add` and `remove`
        show the proposal, then ask yes or no and send the confirmation themselves (the chat shows
        the code instead); the code never has to be typed here, so it never reaches the history."""
        ui = self._ui
        words = argument.lower().split()
        line = f"/sites {argument}".strip()
        result = self._s.channel.run(line)
        self._draw_sites(result)
        self._cache.at = -1.0
        if result.refused:
            self.failed = True
            return
        if not words or words[0] not in {"add", "remove"}:
            return
        if result.confirm_code is None:  # the line was incomplete: the guidance was the answer
            return
        if not (self._assume_yes or self._interactive or self._ui.in_session):
            # A verb run without a terminal is not answered by guessing (spec 5.2).
            self.failed = True
            screens.draw_not_a_terminal(ui)
            return
        question = "Add this site?" if words[0] == "add" else "Remove it and erase its pages?"
        if not self._confirm(question, default=False):
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return
        confirmed = self._s.channel.run(f"/sites confirm {result.confirm_code}")
        self._draw_sites(confirmed)
        self.failed = self.failed or confirmed.refused
        self._cache.at = -1.0

    # --- the Tools area (D11.7) ---------------------------------------------------------------

    def _overview(self) -> ToolsOverview:
        channel = self._s.channel
        return channel.tools.overview(channel.ctx)

    def _mcp(self, argument: str) -> None:
        """`/mcp`, `/mcp <server>`, `/mcp disable <server> <tool>`, `/mcp off <server>`. The verbs
        that exist on the owner's computer only get the chat's fixed reply naming the command."""
        now = self._s.clock.now()
        if not argument:
            screens.draw_mcp(self._ui, self._overview(), now)
            return
        reply = self._s.channel.run(f"/mcp {argument}")  # also checks a server's pins once
        key = {"pa-context-v1": "context"}.get(argument.strip().lower(), argument.strip().lower())
        single = len(argument.split()) == 1 and not reply.refused
        if single and screens.draw_mcp_server(self._ui, self._overview(), key, now):
            return
        self._tools_reply(reply)

    def _tools_reply(self, result: LocalResult) -> None:
        """A one-line verdict, then the rest of the reply under it. Fixed words from the shared
        catalogue; nothing a source or a model wrote can be in it."""
        ui = self._ui
        head, *rest = result.text.split("\n")
        ui.note(Marker.FAILED if result.refused else Marker.DONE, head)
        for line in rest:
            ui.line(line, indent=2)
        self.failed = self.failed or result.refused

    def _sources(self, argument: str) -> None:
        """`/sources`, `/sources <source>`, `test`, `connect` and `disconnect`. A disconnect shows
        what it does, asks yes or no (the chat shows buttons instead), then sends the one-use code
        itself, so the code never has to be typed and never reaches the history."""
        ui = self._ui
        words = argument.split()
        if not words:
            screens.draw_sources(ui, self._overview())
            return
        result = self._s.channel.run(f"/sources {argument}")
        self._tools_reply(result)
        self._cache.at = -1.0
        if words[0] != "disconnect" or result.refused or result.confirm_code is None:
            return
        if not (self._assume_yes or self._interactive or ui.in_session):
            self.failed = True
            screens.draw_not_a_terminal(ui)
            return
        if not self._confirm(f"Disconnect {words[1] if len(words) > 1 else 'it'}?", default=False):
            ui.note(Marker.SKIPPED, "Nothing was changed.")
            return
        done = self._s.channel.run(f"/sources confirm {result.confirm_code}")
        self._tools_reply(done)
        if not done.refused:
            self._offer_google_signin_removal()

    def _offer_google_signin_removal(self) -> None:
        """When both Google sources are now disconnected, ask whether to remove the sign-in too."""
        channel = self._s.channel
        actions = channel.tools.actions
        if not actions.google_signin_removable(channel.ctx):
            return
        # `--yes` answers the disconnect question only. Removing the sign-in is a second, separate
        # decision: it needs the explicit flag or a real answer at a terminal, never a default.
        if not self._remove_google_signin and not self._ask_terminal(
            "Remove the Google sign-in from this computer as well?"
        ):
            return
        actions.remove_google_signin(channel.ctx)
        self._ui.note(
            Marker.DONE, "Removed the Google sign-in. john onboard google signs in again."
        )

    def _draw_sites(self, result: LocalResult) -> None:
        """A `/sites` reply: the first line as the verdict, the others (the proposal's details,
        the list's rows) one per line under it, so a list does not run into one paragraph."""
        reply = voice.reword_reply("sites", result.text, category=result.category)
        head, *rest = reply.text.split("\n")
        screens.draw_reply(self._ui, replace(reply, text=head, fix=None if rest else reply.fix))
        for line in rest:
            self._ui.line(line, indent=2)
        if rest and reply.fix:
            self._ui.fix(self._ui.fix_copy(reply.fix), indent=2)

    # --- reads --------------------------------------------------------------------------------

    def _status(self) -> None:
        ui = self._ui
        view = build_status_view(
            self._s.status_inputs(True),
            compact=ui.profile.compact,
            mask=lambda uid: mask_id(uid, ui.glyphs),
        )
        screens.draw_status(ui, view)

    def _tasks(self, *, show_all: bool = False) -> None:
        view = build_tasks_view(
            self._s.store,
            self._s.channel.ctx,
            self._s.clock.now(),
            minimal=self._s.minimal,
            show_all=show_all,
        )
        screens.draw_tasks(self._ui, view)

    def _why(self, argument: str) -> None:
        ui = self._ui
        full = self._resolve("task", argument, self._task_ids(None), "/tasks")
        if full is None:
            return
        now = self._s.clock.now()
        view = build_why_view(
            self._s.store, self._s.channel.ctx, full, now, minimal=self._s.minimal
        )
        if view is None:
            self._not_found("task", "/tasks")
            return
        screens.draw_why(ui, view, now)

    def _inbox(self) -> None:
        view, _ = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=self._s.minimal
        )
        screens.draw_inbox(self._ui, view)

    # --- decisions ----------------------------------------------------------------------------

    def _decide(self, name: str, argument: str) -> None:
        """`/accept` decides a proposed task, `/done` finishes an open one, `/dismiss` takes
        either off the list (the service refuses what is not allowed)."""
        ids = self._decidable_ids(name)
        full = self._resolve("task", argument, ids, "/tasks", pick=lambda: self._task_picker(name))
        if full is not None:
            self._simple(name, f"/{name} {full}", full)

    def _snooze(self, argument: str) -> None:
        """`/snooze <task> <when>`: the task by the first characters of its ID, then the owner's
        own words about when, which the command service reads (D4.10) and never guesses."""
        typed, _, when = argument.partition(" ")
        if not typed or not when.strip():
            self.failed = True
            self._ui.note(Marker.FAILED, "Say which task and when.")
            self._ui.fix(self._ui.fix_copy("`/help snooze` shows how."), indent=2)
            return
        full = self._resolve("task", typed, self._decidable_ids("snooze"), "/tasks")
        if full is not None:
            self._simple("snooze", f"/snooze {full} {when.strip()}", full)

    def _deny(self, argument: str) -> None:
        full = self._resolve(
            "approval", argument, self._approval_ids(), "/inbox", self._approval_picker
        )
        if full is not None:
            self._simple("deny", f"/deny {full}", full)

    def _approve(self, argument: str) -> None:
        ui = self._ui
        parts = argument.split()
        if len(parts) == 3:
            # The three-value form is what a script pipes in; it asks only at a terminal.
            self._approve_line(
                parts[0], f"/approve {argument}", confirm="yes" if self._interactive else "none"
            )
            return
        if not self._interactive:
            # A piped "y" must never approve. Approving by ID needs a person at the terminal;
            # a script pastes the exact line (three values), which is its own confirmation.
            self.failed = True
            ui.note(Marker.FAILED, "Approving by ID needs a terminal.")
            ui.fix(ui.fix_copy("Paste the whole approve line John AI sent to Telegram."), indent=2)
            return
        full = self._resolve(
            "approval", argument, self._approval_ids(), "/inbox", self._approval_picker
        )
        if full is None:
            return
        _, inbox = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=self._s.minimal
        )
        line = self._lines.get(full) or next(
            (i.approve_line for i in inbox.items if i.action_id == full and i.approve_line), None
        )
        if line is None:
            shown = short_id(full)
            ui.note(
                Marker.ATTENTION,
                "The approval code for ",
                (shown, Role.ID),
                " is not stored on this computer.",
            )
            ui.fix(
                ui.fix_copy(
                    "Use the request John AI sent to Telegram, "
                    f"or get a new code: `/reissue {shown}`"
                ),
                indent=2,
            )
            return
        self._approve_line(full, line, confirm="code")

    def _approve_line(self, action_id: str, line: str, *, confirm: str) -> None:
        """Show the action, ask, then send the exact approve line. `confirm` is `none` (a script
        pasted the exact line), `yes` (the owner typed the whole line: y or n, No by default) or
        `code` (the owner picked it by ID: they type the last 4 characters of its one-use code,
        which they read in the request John AI sent to Telegram, so a habitual "y" cannot
        approve)."""
        ui = self._ui
        view, _ = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=self._s.minimal
        )
        entry = next((i for i in view.items if i.action_id == action_id), None)
        if entry is not None:
            screens.draw_approve_card(
                ui, entry.action_id, entry.expires_at, view.now, entry.preview or None
            )
        if confirm == "yes" and not self._confirm("Approve it?", default=False):
            ui.note(Marker.SKIPPED, "Nothing was approved.")
            return
        if confirm == "code" and not self._confirm_code(line):
            ui.note(Marker.SKIPPED, "Nothing was approved.")
            return
        self._send("approve", line, action_id)

    def _confirm_code(self, line: str) -> bool:
        """The owner types the last 4 characters of the code, from the request they received."""
        nonce = line.split()[-1]
        answer = self._ui.read_line(
            self._input,
            t(
                "  Type the last 4 characters of the code to approve ",
                ("(Enter to cancel)", Role.MUTED),
                ": ",
            ),
            tty=self._interactive,
        ).strip()
        if not answer:
            return False
        if answer != nonce[-4:]:
            self._ui.line("That does not match the code.", indent=2)
            return False
        return True

    def _reissue(self, argument: str) -> None:
        ui = self._ui
        full = self._resolve(
            "approval", argument, self._approval_ids(), "/inbox", self._approval_picker
        )
        if full is None:
            return
        try:
            issued = self._s.channel.reissue(full)
        except PaError as exc:
            screens.draw_reply(
                ui, voice.reword_reply("reissue", str(exc), category=exc.category.value)
            )
            return
        line = f"/approve {issued.action_id} {issued.payload_hash} {issued.nonce}"
        self._lines[full] = line  # kept in memory for `/approve`, not printed in the session
        shown = short_id(full)
        ui.note(
            Marker.DONE, "New code made for ", (shown, Role.ID), ". The old one no longer works."
        )
        if ui.in_session:
            ui.fix(
                ui.fix_copy(
                    f"`/approve {shown}` to look at it. The new code ends in {issued.nonce[-4:]}."
                ),
                indent=2,
            )
        elif self._interactive:
            # One command has no memory for the next one, so decide now, with the card in view.
            ui.line(f"The new code ends in {issued.nonce[-4:]}.", indent=2)
            self._approve_line(full, line, confirm="yes")
        else:
            # A script has nowhere to keep the code: it gets the exact line, once, to paste.
            ui.line(t(("Approve: ", Role.MUTED), (line, Role.CMD)), indent=2)

    def _pause_resume(self, name: str, argument: str) -> None:
        sources = [(s.connection_id, s.provider) for s in self._s.status_inputs(False).sources]
        candidates = self._source_candidates(argument, sources)
        if not candidates:
            self.failed = True
            self._ui.note(Marker.FAILED, "John AI does not know that source.")
            self._ui.fix(self._ui.fix_copy("`/status` lists your sources."), indent=2)
            return
        if len(candidates) > 1:
            rows = [t(voice.source_name(p), "  ", (c, Role.ID)) for c, p in candidates]
            choice = self._pick(rows)
            if choice is None:
                return
            candidates = [candidates[choice]]
        connection, provider = candidates[0]
        self._simple(
            name, f"/{name} {connection}", connection, source_label=voice.source_name(provider)
        )

    # --- running a command ----------------------------------------------------------------------

    def _simple(
        self, name: str, text: str, subject: str, *, source_label: str | None = None
    ) -> None:
        if not text:
            self.failed = True
            self._ui.note(Marker.FAILED, f"/{name} needs something after it.")
            self._ui.fix(self._ui.fix_copy(f"`/help {name}` shows how."), indent=2)
            return
        self._send(name, text, subject, source_label=source_label)

    def _send(self, name: str, text: str, subject: str, *, source_label: str | None = None) -> None:
        result: LocalResult = self._s.channel.run(text)
        reply = voice.reword_reply(
            name, result.text, category=result.category, source_label=source_label, subject=subject
        )
        screens.draw_reply(self._ui, reply)
        self.failed = self.failed or result.refused
        self._cache.at = -1.0  # the lists changed

    # --- resolving what was typed -----------------------------------------------------------------

    def _decidable_ids(self, command: str) -> list[str]:
        found = ObligationService(self._s.store).list_obligations(self._s.channel.ctx)
        proposed = ObligationState.PROPOSED
        return [
            o.obligation_id
            for o in found
            if is_open(o.state)
            and (
                o.state is proposed
                if command == "accept"
                else o.state is not proposed or command == "dismiss"
            )
        ]

    def _task_ids(self, state: ObligationState | None) -> list[str]:
        found = ObligationService(self._s.store).list_obligations(self._s.channel.ctx, state)
        return [o.obligation_id for o in found]

    def _approval_ids(self) -> list[str]:
        view, _ = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=True
        )
        return [i.action_id for i in view.items]

    def _resolve(
        self,
        noun: str,
        typed: str,
        ids: Sequence[str],
        listing: str,
        pick: Callable[[], str | None] | None = None,
    ) -> str | None:
        ui = self._ui
        if not typed:
            if pick is None:
                ui.note(Marker.FAILED, f"Say which {noun}.")
                ui.fix(ui.fix_copy(f"`{listing}` lists them."), indent=2)
                self.failed = True
                return None
            return pick()
        result: Resolved = resolve_prefix(typed.split()[0], ids)
        if result.full is not None:
            return result.full
        shown = strip_controls(typed.split()[0])[:24]
        self.failed = True
        if result.reason == "ambiguous":
            ui.note(Marker.FAILED, f"More than one {noun} starts with ", (shown, Role.ID), ".")
            ui.fix(ui.fix_copy(f"`{listing}` shows them; type more characters."), indent=2)
        elif result.reason == "too_short":
            ui.note(Marker.FAILED, f"Type at least 4 characters of the {noun} ID.")
            ui.fix(ui.fix_copy(f"`{listing}` shows the IDs."), indent=2)
        else:
            self._not_found(noun, listing)
        return None

    def _not_found(self, noun: str, listing: str) -> None:
        self.failed = True
        self._ui.note(Marker.FAILED, f"No {noun} with that ID.")
        self._ui.fix(self._ui.fix_copy(f"`{listing}` lists yours."), indent=2)

    @staticmethod
    def _source_candidates(typed: str, sources: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
        word = typed.strip().lower()
        if not word:
            return list(sources)
        provider = voice.SOURCE_ALIASES.get(word)
        if provider is not None:
            return [(c, p) for c, p in sources if p == provider]
        return [(c, p) for c, p in sources if c == typed.strip()]

    # --- picking and asking -----------------------------------------------------------------------

    def _pick(self, rows: Sequence[Text]) -> int | None:
        ui = self._ui
        shown = rows[:PICK_MAX]
        for number, row in enumerate(shown, start=1):
            ui.line(t((str(number), Role.CMD), "  ", row), indent=2)
        span = "1" if len(shown) == 1 else f"1-{len(shown)}"
        try:
            answer = ui.read_line(
                self._input, t(f"  Which one? [{span}, Enter to cancel]: "), tty=self._interactive
            ).strip()
        except EOFError:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(shown):
            return int(answer) - 1
        ui.note(Marker.SKIPPED, "Nothing was changed.")
        return None

    def _task_picker(self, command: str = "accept") -> str | None:
        view = build_tasks_view(
            self._s.store,
            self._s.channel.ctx,
            self._s.clock.now(),
            minimal=self._s.minimal,
            show_all=True,
        )
        if command == "accept":
            items = list(view.proposed)
        elif command == "done":
            items = list(view.open)
        else:
            items = [*view.proposed, *view.open]
        if not items:
            self._ui.note(
                Marker.SKIPPED,
                "No tasks are waiting for a decision." if command == "accept" else "No open tasks.",
            )
            return None
        rows = [self._task_row(item, view.now, items) for item in items]
        choice = self._pick(rows)
        return None if choice is None else items[choice].obligation_id

    def _task_row(self, item: TaskItem, now: Any, items: Sequence[TaskItem]) -> Text:
        ids = [i.obligation_id for i in items]
        title = "" if self._s.minimal else item.title
        return t(
            (short_id(item.obligation_id, ids), Role.ID),
            "  ",
            task_due_text(item, now),
            "  ",
            title,
        )

    def _approval_picker(self) -> str | None:
        view, _ = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=self._s.minimal
        )
        items = list(view.items)
        if not items:
            self._ui.note(Marker.SKIPPED, "No approvals are waiting for you.")
            return None
        rows = [self._approval_row(i) for i in items]
        choice = self._pick(rows)
        return None if choice is None else items[choice].action_id

    @staticmethod
    def _approval_row(entry: InboxEntry) -> Text:
        return t((short_id(entry.action_id), Role.ID), "  ", entry.preview)

    def _ask_terminal(self, prompt: str) -> bool:
        """A yes/no that `--yes` never answers: false without a terminal or session to ask in."""
        if not (self._interactive or self._ui.in_session):
            return False
        assume, self._assume_yes = self._assume_yes, False
        try:
            return self._confirm(prompt, default=False)
        finally:
            self._assume_yes = assume

    def _confirm(self, prompt: str, *, default: bool) -> bool:
        if self._assume_yes:
            return True
        hint = "[Y/n]" if default else "[y/N]"
        for _ in range(4):
            answer = (
                self._ui.read_line(
                    self._input,
                    t("  ", prompt, " ", (hint, Role.MUTED), ": "),
                    tty=self._interactive,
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
            self._ui.line("Please answer y or n.", indent=2)
        return default

    # --- completion -------------------------------------------------------------------------------

    def _candidates(self, buffer: str) -> list[str]:
        """Completion candidates for what is typed so far; one read of the database, kept 2 s."""
        stripped = buffer.lstrip()
        if not stripped.startswith("/") or " " not in stripped:
            return [f"/{n}" for n in voice.COMMAND_NAMES]
        command = stripped[1:].split(" ", 1)[0]
        spec = voice.spec_for(command)
        if spec is None or not spec.arg_kind:
            return []
        now = self._monotonic()
        if now - self._cache.at > CACHE_S:
            self._cache = _Cache(now)
        cached = self._cache.values.get(spec.arg_kind)
        if cached is None:
            cached = self._cache.values[spec.arg_kind] = self._load(command, spec.arg_kind)
        return cached

    def _load(self, command: str, kind: str) -> list[str]:
        try:
            if kind == "task":
                ids = (
                    self._decidable_ids(command)
                    if command in {"accept", "dismiss", "done", "snooze"}
                    else self._task_ids(None)
                )
            elif kind == "approval":
                ids = self._approval_ids()
            elif kind == "source":
                return sorted(voice.SOURCE_ALIASES)
            else:
                return []
        except PaError:
            return []
        return [short_id(i, ids) for i in ids]


def run_line(
    services: SessionServices,
    ui: Ui,
    line: str,
    input_fn: Callable[[str], str],
    *,
    interactive: bool = True,
    assume_yes: bool = False,
    remove_google_signin: bool = False,
) -> int:
    """Run one line as a `john <verb>` command (see `Session.run_line`)."""
    session = Session(
        services,
        ui,
        input_fn,
        interactive=interactive,
        in_session=False,
        assume_yes=assume_yes,
        remove_google_signin=remove_google_signin,
    )
    return session.run_line(line)


def run_session(
    services: SessionServices,
    ui: Ui,
    input_fn: Callable[[str], str],
    *,
    interactive: bool = True,
    readline_module: Any = None,
) -> int:
    """Open the John AI session. Returns the exit code: 0 on `/quit`, Ctrl-D or a second Ctrl-C."""
    return Session(
        services, ui, input_fn, interactive=interactive, readline_module=readline_module
    ).run()


def default_history_path(data_dir: Path) -> Path:
    return data_dir / "cli_history"


def readline_or_none() -> Any:
    """The standard library's `readline` where it exists, else None (Windows)."""
    try:
        import readline
    except ImportError:
        return None
    return readline
