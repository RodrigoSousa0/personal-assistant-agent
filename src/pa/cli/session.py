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
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from rich.text import Text

from pa.channel.owner_text import ascii_line, task_handle
from pa.channel.quiet_hours import QuietHours
from pa.cli import activity, screens, voice, words
from pa.cli.appearance import run_skin, run_theme
from pa.cli.harness_client import SLOW, STAGE
from pa.cli.local_channel import LocalOwnerChannel, LocalResult, ReplyKind
from pa.cli.prefs import PrefsLoad
from pa.cli.render import Marker, Ui, mask_id, short_id, shorten, strip_controls, t
from pa.cli.reply import Reply
from pa.cli.theme import ASCII, Glyphs, Role, ascii_safe
from pa.cli.toolbar import ToolbarFacts, toolbar_facts
from pa.cli.uiports import (
    CompletionItem,
    Keyboard,
    MenuPort,
    PromptPort,
    PromptRelay,
    StopPort,
)
from pa.cli.views import (
    MIN_PREFIX,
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
from pa.obligations.trail import build_trail
from pa.ops.tools_catalog import Mark, SkillEntry, SourceEntry, ToolsOverview

__all__ = [
    "AppearanceHook",
    "LineEditing",
    "Session",
    "SessionServices",
    "history_allowed",
    "run_line",
    "run_session",
]

_TASK_ID = re.compile(r"\bobl_[0-9A-Za-z_]+")  # a task ID in a line the menu echoes
PICK_MAX = 9
WORKING_LINE = "Working on it..."  # the screen reader's one line while the model answers
CACHE_S = 2.0
CLIP = 22  # the clipped title in a completion row
CONFIRM_PREFIX = "Confirm? ["  # the code-written last line of `CliConfirmations`' question
_DECIDING = frozenset({"accept", "dismiss", "done", "snooze"})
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
    # The transport language (`cli_language()`): the words code writes beside model text.
    language: str = "en"
    quiet: QuietHours | None = None  # the toolbar's quiet-hours segment; None: quiet hours off
    appearance: AppearanceHook | None = None  # `/skin` and `/theme` inside the session
    # The relay the ask path's y/N goes through (`pa.cli.uiports.PromptRelay`): the session puts a
    # card with No focused in it while its keyboard is live.
    relay: PromptRelay | None = None


@dataclass(slots=True)
class AppearanceHook:
    """What `/skin` and `/theme` need: the data folder that holds `cli.json`, how to read it again,
    the environment (for the notes about `JOHN_SKIN`) and how to build the `Ui` that the new
    choice gives (a new profile and console), so the prompt and the screens change together."""

    data_dir: Path
    load: Callable[[], PrefsLoad]
    env: Mapping[str, str]
    rebuild: Callable[[], Ui]


class _Stopped(Exception):
    """The owner pressed Esc or Ctrl-C while the model answered: stop waiting."""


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


@dataclass(slots=True)
class _ItemCache:
    """The completion menu's rows, one read of the database kept for `CACHE_S`."""

    at: float = -1.0
    values: dict[tuple[str, str], list[CompletionItem]] = field(default_factory=dict)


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
        prompt: PromptPort | None = None,
        menus: MenuPort | None = None,
        stop: StopPort | None = None,
    ) -> None:
        self._s = services
        self._ui = ui
        # The keyboard layer (D11.9c, D11.9d): any of these may be None, and with none of them the
        # session is the `input()` session of before, word for word.
        self._prompt = prompt
        self._menus = menus
        self._stop = stop
        self._set_stage: Callable[[str], None] = lambda _label: None  # the live spinner's label
        self._prefill = ""  # a command line a menu started for the owner to finish
        self._menu_pick = False  # the next command line came from a menu: echo it (P14)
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
        self._items = _ItemCache()

    # --- loop ---------------------------------------------------------------------------------

    def run(self) -> int:
        ui = self._ui
        self._edit.start()
        if self._prompt is not None:
            self._prompt.attach(self)
        relay = self._s.relay
        if relay is not None and self._menus_live():
            relay.card = self._relay_card  # a calendar confirmation becomes a card, No focused
        try:
            self._banner()
            while True:
                ui.flush_blank()
                prompt = t((f"john {ui.glyphs.prompt}", Role.ACCENT), " ")
                try:
                    if self._prompt is not None:
                        ui.rule()
                        prefill, self._prefill = self._prefill, ""
                        line = self._prompt.read(prefill)
                    else:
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
            if relay is not None:
                relay.card = None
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
        screens.draw_banner(
            self._ui,
            build_banner_view(inputs),
            tab_hint=self._edit_available(),
            keys_hint=self._prompt is not None,
        )
        self._ui.blank()

    def _edit_available(self) -> bool:
        return self._edit.available

    # --- dispatch -----------------------------------------------------------------------------

    def _dispatch(self, line: str) -> bool:
        """Run one line; True means leave."""
        ui = self._ui
        self._menu_pick = False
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
            case "due" | "rename" | "remind" | "wait" | "step":
                self._task_edit(name, argument)
            case "plan":
                self._plan(argument)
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
                self._skills(argument)
            case "workflows":
                self._simple(name, f"/workflows {argument}".strip(), argument)
            case "memory":
                self._memory(argument)
            case "sites":
                self._sites(argument)
            case "tools":
                self._tools()
            case "skin" | "theme":
                self._appearance(name, argument)
            case "mcp":
                self._mcp(argument)
            case "sources":
                self._sources(argument)
            case "new":
                self._send("new", "/new", "")
            case "forget":
                self._forget(argument)
            case "stop":
                self._stop_turn()
        return False

    # --- free text ----------------------------------------------------------------------------

    def _free_text(self, text: str) -> None:
        """Plain words go through the owner router like a Telegram message: a greeting gets the
        help text, a question the answer. The answer is model text: controls are stripped."""
        ui = self._ui
        for late in self._s.channel.late_answers():  # an answer the owner stopped waiting for
            ui.reply(late, self._s.clock.now())
        if ui.profile.screen_reader:
            ui.line(WORKING_LINE)  # no animation: one line, then the result (v2 section 5.4)
        try:
            with ui.spinner(
                f"Thinking{ui.glyphs.ellipsis}", hint=words.slow_first_answer(self._s.language)
            ) as self._set_stage:
                result: LocalResult = self._answer(text)
        except (_Stopped, KeyboardInterrupt) as stopped:
            self._s.channel.stop_waiting()  # H2a: the question stays on the server
            if isinstance(stopped, KeyboardInterrupt):
                raise
            ui.note(Marker.SKIPPED, ("Stopped.", Role.BOLD), " John AI did not finish this answer.")
            return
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

    def _answer(self, text: str) -> LocalResult:
        """Ask the chat agent. On a live terminal each tool call prints one catalogued activity
        line (`pa.cli.activity`); the callback is given only the tool's name and result category.
        With a key watcher the answer runs on a helper thread so Esc or Ctrl-C can stop the
        waiting (the model call itself cannot be cancelled; its effects are recorded as usual)."""
        ui = self._ui
        live = ui.profile.live and not ui.profile.screen_reader
        callback = self._on_activity if live else self._on_slow
        channel = self._s.channel

        def run() -> LocalResult:
            if callback is None:
                return channel.run(text)
            return channel.run(text, on_activity=callback)

        if self._stop is None:
            return run()
        box: list[LocalResult] = []
        failure: list[BaseException] = []

        def work() -> None:
            try:
                box.append(run())
            except BaseException as exc:  # handed to the waiting thread, which re-raises it
                failure.append(exc)

        worker = threading.Thread(target=work, name="john-answer", daemon=True)
        with self._stop.watch() as stop:
            worker.start()
            while worker.is_alive() and not stop.is_set():
                worker.join(0.05)
        if failure:
            raise failure[0]
        if box:
            return box[0]
        raise _Stopped

    def _stop_turn(self) -> None:
        """`/stop`: to the supervisor while `john run` is up, else the local channel's own
        answer (nothing runs in this process between prompts)."""
        text = self._s.channel.stop_running()
        if text is None:
            self._send("stop", "/stop", "")
            return
        for piece in text.splitlines():
            if clean := strip_controls(piece).strip():
                self._ui.line(clean)

    def _on_activity(self, tool: str, category: str | None) -> None:
        if tool == STAGE:  # the harness's stage: replace the one spinner line, print nothing
            self._set_stage(category or "")
            return
        if tool == SLOW:
            self._set_stage(words.waiting_for_model_stage(self._s.language))
            return
        line = activity.activity_line(tool, category, self._s.language)
        self._ui.activity(line.family, line.phrase)

    def _on_slow(self, tool: str, _category: str | None) -> None:
        """Without a spinner (a screen reader, a pipe) nothing is drawn per tool call, but a
        question the model has not started on gets one line, so the wait is never silent."""
        if tool == SLOW:
            self._ui.line(words.waiting_for_model(self._s.language))

    def _draw_turn(self, reply: Reply) -> None:
        """A turn on a terminal or for a screen reader (v2 section 2.7): the model's words in the
        gutter under the code-written label, a blank line, then the result lines behind their
        record bars. Model text is never drawn as a system line (P13): the bars are drawn from
        `reply.records` and from the confirmation lines, both written by code."""
        ui = self._ui
        if reply.model.strip():
            ui.reply(reply.model, self._s.clock.now())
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
            self._send("forget_confirm", "/forget chat confirm", "")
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
        self._send("forget_confirm", "/forget chat confirm", "")

    def _memory(self, argument: str) -> None:
        """`/memory ...`. `forget <id>` is two steps, as in the chat: the preview changes nothing,
        then the question, then `/memory forget <id> confirm` (which, typed as that exact line,
        runs at once). Everything else is sent as typed."""
        words = argument.split()
        sources = len(words) == 3 and words[2] == "messages"  # H5b: the note and its messages
        if not (len(words) == 2 or sources) or words[0].lower() != "forget":
            self._simple("memory", f"/memory {argument}".strip(), argument)
            return
        ui = self._ui
        ref = words[1]
        scope = " messages" if sources else ""
        if self._menu_pick:
            self._echo(f"/memory forget {ref}{scope}")
            self._menu_pick = False
        result = self._s.channel.run(f"/memory forget {ref}{scope}")
        reply = voice.reword_reply("memory_forget", result.text, category=result.category)
        screens.draw_reply(ui, reply)
        self._cache.at = -1.0
        if result.refused:
            self.failed = True
            return
        if not (self._assume_yes or self._interactive or self._ui.in_session):
            # A verb run without a terminal is not answered by guessing (spec 5.2).
            self.failed = True
            screens.draw_not_a_terminal(ui)
            return
        question = "Forget it and erase the messages?" if sources else "Forget it?"
        if not self._confirm(question, default=False):
            ui.note(Marker.SKIPPED, "Nothing was erased." if sources else "Nothing was forgotten.")
            return
        self._send("memory", f"/memory forget {ref}{scope} confirm", ref)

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
            self._sources_screen()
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
        menus = self._menus if self._menus_live() else None
        items = [*view.open, *view.proposed]
        if menus is None or not items:
            screens.draw_tasks(self._ui, view)
            return
        # The list opens first; when it closes the v1 table is what the transcript keeps (3.1).
        ids = [i.obligation_id for i in items]
        rows = self._task_menu_rows(items, view.now)
        head = f"Your tasks ({len(view.open)})"
        if view.proposed:
            head += f" {self._ui.glyphs.sep} proposed ({len(view.proposed)})"
        choice = menus.pick_one(head, rows)
        screens.draw_tasks(self._ui, view)
        if choice is not None:
            self._task_actions(items[choice], ids)

    def _task_menu_rows(self, items: Sequence[TaskItem], now: Any) -> list[str]:
        return task_picker_rows(items, now, self._ui, minimal=self._s.minimal)

    def _task_actions(self, item: TaskItem, ids: Sequence[str]) -> None:
        """The action bar of one task. Every word is a typed command: it is echoed and run by the
        one dispatcher, so a menu can do nothing that typing cannot (P14)."""
        menus = self._menus
        if menus is None:
            return
        ui = self._ui
        short = short_id(item.obligation_id, ids)
        proposed = item.state == ObligationState.PROPOSED.value
        state = voice.TASK_STATE_WORDS.get(item.state, item.state)
        ui.line(t((short, Role.ID), "  ", state, "  ", "" if self._s.minimal else item.title))
        bar = (
            ("Accept", "Dismiss", "Why", "Back") if proposed else ("Why", "Done", "Snooze", "Back")
        )
        picked = menus.choose("", bar)
        if picked is None:
            return
        word = bar[picked]
        lines = {
            "Accept": f"/accept {short}",
            "Dismiss": f"/dismiss {short}",
            "Why": f"/why {short}",
            "Done": f"/done {short}",
        }
        if word == "Snooze":
            self._prefill = f"/snooze {short} "  # the owner says when, in their own words
        elif word in lines:
            self._run_from_menu(lines[word])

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
        # The follow-through trail goes under the why screen (H4a); with minimal replies on
        # it shows `hidden` for every quote and step text.
        # An unexpected stored value yields one line; a `PaError` still propagates.
        try:
            trail = build_trail(
                self._s.store, self._s.channel.ctx, full, now, minimal=self._s.minimal
            )
            if trail is not None:
                screens.draw_trail(ui, trail, now)
        except (ValueError, KeyError, LookupError, OverflowError):
            screens.draw_trail_unavailable(ui)

    def _inbox(self) -> None:
        view, _ = build_inbox_view(
            self._s.store, self._s.channel.ctx, self._s.clock.now(), minimal=self._s.minimal
        )
        menus = self._menus if self._menus_live() else None
        if menus is None or not view.items:
            screens.draw_inbox(self._ui, view)
            return
        ids = [i.action_id for i in view.items]
        rows = [self._approval_row(i).plain for i in view.items]
        choice = menus.pick_one(f"Waiting for you ({len(view.items)})", rows)
        screens.draw_inbox(self._ui, view)
        if choice is None:
            return
        short = short_id(view.items[choice].action_id, ids)
        self._ui.line(t((short, Role.ID), "  ", view.items[choice].preview))
        bar = ("Look at it", "Deny", "Back")
        picked = menus.choose("", bar)
        if picked == 0:
            self._run_from_menu(f"/approve {short}")
        elif picked == 1:
            self._run_from_menu(f"/deny {short}")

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

    def _task_edit(self, name: str, argument: str) -> None:
        """`/due`, `/rename`, `/remind`, `/wait`, `/step` and the task form of `/resume`: the task
        by the first characters of its ID, then the owner's own words, which the command service
        reads exactly as the chat does (a time with the D4.10 resolver, a title or a step as
        typed). Only the task is resolved here; nothing the owner typed after it is read."""
        typed, _, rest = argument.partition(" ")
        rest = rest.strip()
        if not typed or (name in {"due", "rename", "remind", "step"} and not rest):
            self.failed = True
            self._ui.note(Marker.FAILED, "Say which task and what.")
            self._ui.fix(self._ui.fix_copy(f"`/help {name}` shows how."), indent=2)
            return
        full = self._resolve("task", typed, self._task_ids(None), "/tasks")
        if full is not None:
            self._simple(name, f"/{name} {full}" + (f" {rest}" if rest else ""), full)

    def _plan(self, argument: str) -> None:
        """`/plan <task>`: the steps with their numbers and states, as the chat words them: the
        first line carries the marker, each step is one line under it."""
        full = self._resolve("task", argument, self._task_ids(None), "/tasks")
        if full is not None:
            self._send("plan", f"/plan {full}", full)

    def _deny(self, argument: str) -> None:
        full = self._resolve(
            "approval", argument, self._approval_ids(), "/inbox", self._approval_picker
        )
        if full is not None and not self._via_app(full, deny=True):
            self._simple("deny", f"/deny {full}", full)

    def _via_app(self, action_id: str, *, deny: bool = False) -> bool:
        """While `john run` and its app are up and a person is at the terminal, approve and deny
        go through the app's routes (the card first, the app code printed and read back); False
        means today's local path (H2a, Q13)."""
        if not self._interactive:
            return False
        line = self._s.channel.approve_by_id(action_id, deny=deny)
        if line is None:
            return False
        for piece in line.splitlines():
            if clean := strip_controls(piece).strip():
                self._ui.line(clean)
        return True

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
        if full is None or self._via_app(full):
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
        if name == "resume" and argument.startswith(("#", "obl_")):
            # The task form of `/resume` (AD-37): a `#` or `obl_` makes it a task, as in the chat.
            self._task_edit("resume", argument)
            return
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
        if self._menu_pick:
            self._echo(text)
            self._menu_pick = False
        result: LocalResult = self._s.channel.run(text)
        reply = voice.reword_reply(
            name, result.text, category=result.category, source_label=source_label, subject=subject
        )
        screens.draw_reply(self._ui, reply)
        self.failed = self.failed or result.refused or result.declined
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
            ui.note(Marker.FAILED, f"Type at least {MIN_PREFIX} characters of the {noun} ID.")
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
        if self._menus_live() and self._menus is not None:
            choice = self._menus.pick_one("Which one?", [row.plain for row in rows])
            if choice is None:
                ui.note(Marker.SKIPPED, "Nothing was changed.")
                return None
            self._menu_pick = True  # the command this leads to is echoed when it is sent
            return choice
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

    def _confirm(self, prompt: str, *, default: bool, body: Sequence[str] = ()) -> bool:
        if self._assume_yes:
            return True
        if self._menus_live():
            return self._confirm_card(prompt, body, default=default)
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

    # --- menus (D11.9d) -----------------------------------------------------------------------

    def _menus_live(self) -> bool:
        """Menus open only in the session and only when the keyboard layer is there; shell verbs
        (`john tasks`) never open one."""
        return self._menus is not None and self._ui.in_session

    def _echo(self, line: str) -> None:
        """The typed command a menu choice stands for, in `muted` (P14). A task shows as its
        handle (D11.10); the dispatcher still gets the full ID."""
        ui = self._ui
        line = _TASK_ID.sub(lambda found: task_handle(found.group()), line)
        ui.line(t((ui.glyphs.fix, Role.MUTED), " ", (line, Role.MUTED)))

    def _run_from_menu(self, line: str) -> None:
        """A menu choice becomes its command line, echoed and run by the one dispatcher, so the
        result is the typed command's result."""
        self._echo(line)
        self._dispatch(line)

    def _confirm_card(self, prompt: str, body: Sequence[str], *, default: bool) -> bool:
        """The confirmation of v2 section 3.6: the question (a card when there is a body), then a
        bar with **No** focused. Only the language's yes letter, or moving to Yes and Enter,
        confirms; Enter, Esc and Ctrl-C decline."""
        from pa.channel.confirmations import yes_answers

        menus = self._menus
        if menus is None:  # defensive: callers check `_menus_live`
            return False
        ui = self._ui
        yes, no = words.button_words(self._s.language)
        letters = [a for a in yes_answers(self._s.language) if len(a) == 1]
        if body:
            ui.panel([self._card_line(line) for line in body], title=prompt)
        else:
            ui.line(t((prompt, Role.BOLD)), indent=2)
        if default:
            return menus.choose("", (yes, no), focus=0) == 0
        return menus.confirm(yes, no, yes_keys=letters)

    def _card_line(self, line: str) -> str:
        """A line of a card's body: controls removed, and the dashes and arrows of a stored preview
        in their ASCII forms on a console that cannot draw them."""
        clean = strip_controls(line)
        return clean if self._ui.profile.unicode else ascii_safe(clean)

    def _relay_card(self, text: str) -> str:
        """A change the chat agent asked the owner to confirm (`CliConfirmations`): the stored
        preview as a card titled by the catalogue, then the bar with No focused. The answer given
        back is the language's yes letter or an empty line, which is what the prompt expects. A
        text that is not shaped `<preview>\nConfirm? [y/N] ` is asked the old way."""
        from pa.channel.confirmations import yes_answers

        head, _, tail = text.rpartition("\n")
        menus = self._menus
        if menus is None or not tail.startswith(CONFIRM_PREFIX):
            return self._input(text)
        yes, no = words.button_words(self._s.language)
        letters = [a for a in yes_answers(self._s.language) if len(a) == 1]
        lines = [self._card_line(line) for line in head.splitlines() if line.strip()]
        self._ui.panel(lines or [""], title=words.card_title(self._s.language))
        confirmed = menus.confirm(yes, no, yes_keys=letters)
        return (letters[0] if letters else "y") if confirmed else ""

    def _pick_entry(self, head: str, rows: Sequence[str], draw: Callable[[], None]) -> int | None:
        """A list, then the static screen the typed command prints (the collapse of 3.1)."""
        menus = self._menus
        choice = None if menus is None else menus.pick_one(head, rows)
        draw()
        return choice

    def _tools(self) -> None:
        screens.draw_tools(self._ui, self._overview())
        menus = self._menus if self._menus_live() else None
        if menus is None:
            return
        pages = (
            ("Sources", "/sources"),
            ("Skills", "/skills"),
            ("MCP servers", "/mcp"),
            ("Web sites", "/sites"),
        )
        picked = menus.choose("Open a page:", [name for name, _ in pages])
        if picked is not None:
            self._run_from_menu(pages[picked][1])

    def _sources_screen(self) -> None:
        ov = self._overview()
        menus = self._menus if self._menus_live() else None
        entries = [e for e in ov.sources]
        if menus is None or not entries:
            screens.draw_sources(self._ui, ov)
            return
        glyphs = self._ui.glyphs
        mark = {
            Mark.OK: glyphs.done,
            Mark.WARN: glyphs.attention,
            Mark.FAIL: glyphs.failed,
            Mark.OFF: glyphs.skipped,
            Mark.NONE: glyphs.todo,
        }
        from pa.channel import tools_text

        label = max(len(tools_text.label_of(e)) for e in entries)
        rows = [
            f"{mark[e.mark]} {tools_text.label_of(e):<{label}}  {tools_text.describe(e)}"
            for e in entries
        ]
        choice = self._pick_entry(
            "Sources " + glyphs.sep + " what John AI can read",
            rows,
            lambda: screens.draw_sources(self._ui, ov),
        )
        if choice is not None:
            self._source_actions(entries[choice])

    def _source_actions(self, entry: SourceEntry) -> None:
        menus = self._menus
        if menus is None:
            return
        key = entry.key
        connected = entry.mark is not Mark.NONE and entry.code not in {
            "not_connected",
            "disconnected",
        }
        if entry.group != "accounts":
            bar = {"Details": f"/sources {key}"}
        elif not connected:
            bar = {"Connect": f"/sources connect {key}"}
        else:
            bar = {
                "Details": f"/sources {key}",
                "Test": f"/sources test {key}",
                ("Resume" if entry.code == "paused" else "Pause"): (
                    f"/{'resume' if entry.code == 'paused' else 'pause'} {key}"
                ),
                "Disconnect": f"/sources disconnect {key}",
            }
        words_ = [*bar, "Back"]
        picked = menus.choose("", words_)
        if picked is not None and words_[picked] != "Back":
            self._run_from_menu(bar[words_[picked]])

    def _skills(self, argument: str) -> None:
        menus = self._menus if self._menus_live() else None
        if argument or menus is None:
            self._simple("skills", f"/skills {argument}".strip(), argument)
            return
        ov = self._overview()
        skills = list(ov.skills)
        if not skills:
            self._simple("skills", "/skills", "")
            return
        glyphs = self._ui.glyphs
        rows = skill_picker_rows(skills, glyphs)
        choice = self._pick_entry(
            f"Skills {glyphs.sep} {sum(1 for s in skills if s.on)} on",
            rows,
            lambda: self._simple("skills", "/skills", ""),
        )
        if choice is not None:
            self._skill_actions(skills[choice])

    def _skill_actions(self, skill: SkillEntry) -> None:
        menus = self._menus
        if menus is None:
            return
        bar: dict[str, str] = {"Details": f"/skills {skill.name}"}
        if skill.on:
            bar["Turn off"] = f"/skills disable {skill.name}"
        elif skill.note == "no_key":
            # A key is what permits web search: no button turns it on (v2 section 3.5).
            self._ui.line(self._ui.copy_line("Turn it on with `john onboard web`."), indent=2)
        elif skill.note == "web_off":
            # PA_WEB_SEARCH=off wins over a stored key; only the owner's .env turns it back on.
            self._ui.line(
                self._ui.copy_line("Turn it on by removing PA_WEB_SEARCH=off from .env."), indent=2
            )
        else:
            bar["Turn on"] = f"/skills enable {skill.name}"
        words_ = [*bar, "Back"]
        picked = menus.choose("", words_)
        if picked is not None and words_[picked] != "Back":
            self._run_from_menu(bar[words_[picked]])

    # --- /skin and /theme ---------------------------------------------------------------------

    def _appearance(self, name: str, argument: str) -> None:
        """`/skin [name]` and `/theme [mode]`: the same code as `john skin` and `john theme`, then
        the prompt, the menus and the screens are rebuilt with the new look."""
        ui = self._ui
        hook = self._s.appearance
        if hook is None:
            self.failed = True
            ui.note(Marker.FAILED, f"/{name} is not available here.")
            return
        loaded = hook.load()
        run = run_skin if name == "skin" else run_theme
        code = run(ui, hook.data_dir, argument or None, loaded=loaded, env=hook.env)
        if code != 0:
            self.failed = True
            return
        if not argument:
            return
        fresh = hook.rebuild()
        ui.console = fresh.console
        ui.profile = fresh.profile
        if self._prompt is not None:
            self._prompt.restyle(ui.profile)
        if self._menus is not None:
            self._menus.restyle(ui.profile)

    # --- the prompt's source (PromptSource) ------------------------------------------------------

    def completion_items(self, buffer: str) -> list[CompletionItem]:
        """The rows of the completion menu for what is typed: the commands of the one registry
        (`voice.COMMANDS`, in `/help` order, each with its one-line summary), or after a command
        that takes an argument the IDs it can use, with their state and due date in words code
        wrote. One read of the database kept 2 s; no network and no Ollama."""
        stripped = buffer.lstrip()
        if not stripped.startswith("/"):
            return []
        if " " not in stripped:
            return [CompletionItem(f"/{s.name}", s.short or s.summary) for s in voice.COMMANDS]
        command = stripped[1:].split(" ", 1)[0].lower()
        spec = voice.spec_for(ALIASES.get(command, command))
        if spec is None or not spec.arg_kind:
            return []
        now = self._monotonic()
        if now - self._items.at > CACHE_S:
            self._items = _ItemCache(now)
        key = (spec.name, spec.arg_kind)
        cached = self._items.values.get(key)
        if cached is None:
            cached = self._items.values[key] = self._load_items(spec.name, spec.arg_kind)
        return cached

    def _load_items(self, command: str, kind: str) -> list[CompletionItem]:
        try:
            if kind == "source":
                return [CompletionItem(alias) for alias in sorted(voice.SOURCE_ALIASES)]
            if kind == "approval":
                view, _ = build_inbox_view(
                    self._s.store,
                    self._s.channel.ctx,
                    self._s.clock.now(),
                    minimal=self._s.minimal,
                )
                ids = [i.action_id for i in view.items]
                return [
                    CompletionItem(short_id(i.action_id, ids), self._clip(i.preview))
                    for i in view.items
                ]
            if kind != "task":
                return []
            view = build_tasks_view(
                self._s.store,
                self._s.channel.ctx,
                self._s.clock.now(),
                minimal=self._s.minimal,
                show_all=True,
            )
            by_id = {i.obligation_id: i for i in (*view.open, *view.proposed)}
            usable = self._decidable_ids(command) if command in _DECIDING else list(by_id)
            ids = [i for i in usable if i in by_id]
            return [
                CompletionItem(
                    short_id(i, ids),
                    self._task_meta(by_id[i], view.now),
                )
                for i in ids
            ]
        except PaError:
            return []

    def _task_meta(self, item: TaskItem, now: Any) -> str:
        """State, due date and (unless minimal replies are on) the clipped title: the owner's own
        terminal shows their own task titles (v1 decision 6)."""
        state = voice.TASK_STATE_WORDS.get(item.state, item.state)
        parts = [state, task_due_text(item, now)]
        if not self._s.minimal and item.title:
            parts.append(self._clip(item.title))
        return "  ".join(parts)

    def _clip(self, text: str) -> str:
        return shorten(text, CLIP, self._ui.glyphs)

    def toolbar_facts(self) -> ToolbarFacts:
        """The toolbar's values: the owner of the trusted channel (never typed text), the run
        status and the source rows, from the same inputs as the banner (no Ollama call)."""
        return toolbar_facts(
            self._s.status_inputs(False),
            owner=self._s.channel.owner,
            quiet=self._s.quiet,
            now=self._s.clock.now(),
        )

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


def task_picker_rows(items: Sequence[TaskItem], now: Any, ui: Ui, *, minimal: bool) -> list[str]:
    """One row per task: the handle the list prints, the state in
    words, the due date and (unless minimal replies are on) the title, in aligned columns. The
    due date is worded by the list's own function, so a late task reads `overdue 1d` in both."""
    ids = [i.obligation_id for i in items]
    cells = [
        (
            short_id(i.obligation_id, ids),
            voice.TASK_STATE_WORDS.get(i.state, i.state),
            screens.task_due_label(ui, i, now),
            "" if minimal else i.title,
        )
        for i in items
    ]
    widths = [max(len(row[col]) for row in cells) for col in range(3)]
    return [
        "  ".join(row[col].ljust(widths[col]) for col in range(3)) + f"  {row[3]}".rstrip()
        for row in cells
    ]


_SKILL_NOTE = {"no_key": "  needs a key", "web_off": "  turned off in .env"}
_SKILL_ORIGIN = {"built_in": "built in", "by_john": "by John AI", "installed": "installed"}


def skill_picker_rows(skills: Sequence[SkillEntry], glyphs: Glyphs) -> list[str]:
    """The rows of the skills picker: a one-cell state marker (so `on` and `off` rows keep the
    origin in the same column), the name padded to the longest, then the origin in words."""
    name_width = max((len(s.name) for s in skills), default=0)
    return [
        f"{glyphs.dot if s.on else glyphs.todo} {s.name:<{name_width}}  "
        f"{_SKILL_ORIGIN.get(s.origin, s.origin)}" + _SKILL_NOTE.get(s.note, "")
        for s in skills
    ]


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
    keyboard: Keyboard | None = None,
) -> int:
    """Open the John AI session. Returns the exit code: 0 on `/quit`, Ctrl-D or a second Ctrl-C.
    `keyboard` is the prompt, menus and key watcher of an interactive terminal; without it the
    session is the `input()` session."""
    parts = keyboard or Keyboard()
    return Session(
        services,
        ui,
        input_fn,
        interactive=interactive,
        readline_module=readline_module,
        prompt=parts.prompt,
        menus=parts.menus,
        stop=parts.stop,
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
