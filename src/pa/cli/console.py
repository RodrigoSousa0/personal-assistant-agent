"""`RichConsole`: the guided setup's `Console` protocol (D3.18, `pa.ops.onboard`) drawn as the
screens of design spec section 4b.

It only presents. The sections, their order and every question text are D3.18's; a test pins the
question list. The console turns `step(name, state, detail)` into headings, one-line results and
indented rows, `say(kind=...)` into styled lines, and `countdown` into a redrawn line on a terminal
or one line a minute in a pipe. A section that produces one result and nothing else is one line;
a section with questions, notes or several results gets a heading and rows (the heading is drawn
lazily, when the second thing arrives).

Three optional hooks of the protocol are drawn here instead of printed as plain lines: `opening`
(the title), `mode_set` (the demo-mode notice) and `summary` (the checklist and the next steps).
The masked account arrives as five stars and is drawn in the glyph set's mask character.
"""

from __future__ import annotations

import getpass
import importlib
import re
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import IO

from rich.cells import cell_len
from rich.spinner import Spinner
from rich.text import Text

from pa.cli import voice
from pa.cli.art import BannerFacts
from pa.cli.render import Fix, LiveLine, Marker, Ui, fmt_clock, shorten_path, t
from pa.cli.screens import (
    draw_demo_block,
    draw_stopped,
    mode_fact,
    mode_label,
    styled_detail,
)
from pa.cli.theme import Role, readline_safe, strip_paste_markers
from pa.cli.uiports import MenuPort
from pa.cli.views import DOCTOR_NAMES
from pa.ops.onboard import (
    CHECKS_FINE,
    OnboardStop,
    Opening,
    SayKind,
    SetupSummary,
    StepState,
)

__all__ = ["RichConsole"]

MAX_RETRIES = 3
REDRAW_GAP_S = 0.25  # at most four redraws a second
_PAIR_LINK = re.compile(r"https://t\.me/(?P<bot>\w+)\?start=(?P<code>\w+)")
_PATH = re.compile(r"(?:[A-Za-z]:\\|/)\S{16,}")
_AT_PATH = re.compile(r"^(?P<what>.+?) at (?P<path>(?:[A-Za-z]:\\|/).+)$")
_STARS = re.compile(r"\*{5}(\d*)")
_JOHN = re.compile(r"(?<![\w`/.-])john(?: (?!-)[a-z][\w-]*)+")
_SLASH = re.compile(r"(?<![\w/.\\])/[a-z]{3,}(?![\w/.\\])")
_CHECKS_SHORT = "Python, time zones, SQLite, secrets, storage"
SUB_LABEL_WIDTH = 14  # "Test message" plus two spaces: the rows of a section line up
_RESULT_LABEL = {"settings": "Settings file"}
_TOKEN_REJECTED = re.compile(
    r"Telegram rejected that token: it was revoked or mistyped\. Copy it again from "
    r"@BotFather\. Try (?P<n>\d+) of (?P<m>\d+)\."
)


@dataclass(slots=True)
class _Section:
    name: str
    title: str
    number: str  # "Step 2 of 4:" or ""
    heading_open: bool = False
    rows: int = 0
    held: list[tuple[str, StepState, str]] = field(default_factory=list)  # doctor sub-steps


class RichConsole:
    """Implements `pa.ops.onboard.Console`. `read` and `read_secret` are the terminal inputs
    (tests script them); `stdin_tty` says whether a person is typing. `sections` are the numbered
    steps (`pa.ops.onboard.numbered_sections()`)."""

    def __init__(
        self,
        ui: Ui,
        *,
        sections: Sequence[str] = (),
        read: Callable[[str], str] = input,
        read_secret: Callable[[str], str] = getpass.getpass,
        stdin_tty: bool = True,
        monotonic: Callable[[], float] = time.monotonic,
        qr_writer: Callable[[bytes, IO[str]], None] | None = None,
        menus: MenuPort | None = None,
    ) -> None:
        # Keyboard menus for the answers (v2 section 3.7): only another way to answer. The pinned
        # question text stays the header, and without menus, or without a terminal, every question
        # is the typed one it always was.
        self._menus = menus
        self._qr_writer = qr_writer or _segno_writer
        self._ui = ui
        self._sections = tuple(s for s in sections if s != "next")
        self._read = read
        self._read_secret = read_secret
        self._tty = stdin_tty
        self._monotonic = monotonic
        self._current: _Section | None = None
        self._done: list[str] = []
        self._live: LiveLine | None = None
        self._last_draw = -1.0
        self._last_minute: int | None = None
        self._spinner: AbstractContextManager[object] | None = None
        self._swallow_pair_command = False
        self._hosted = False  # set by `opening`: the Claude API is the provider
        self._stop_open = False  # the "Stopped at ..." block was just drawn
        # One-line sections line up: the label column is as wide as the longest label.
        labels = [self._title(name) for name in self._sections] + ["Model"]
        self._label_w = max(cell_len(label) for label in labels)

    # --- hooks the protocol leaves optional ---------------------------------------------------

    def opening(self, opening: Opening) -> None:
        """The first lines of a run: the title (with the mode and owner when `.env` exists), how
        long it takes and how to stop, or where a resumed run picks up."""
        ui = self._ui
        self._hosted = opening.hosted
        facts: list[str | tuple[str, Role]] = []
        if opening.mode is not None:
            demo = opening.mode == "fixture"
            facts.append(
                (mode_label(opening.mode), Role.WARN) if demo else mode_label(opening.mode)
            )
            if opening.owner:
                facts.append(opening.owner)
        fresh = opening.full and opening.done == 0
        welcome = BannerFacts(
            t(("John AI setup", Role.BOLD)),
            t((f"{len(self._sections)} steps, about 3 minutes", Role.MUTED)),
            (mode_fact(ui, opening.mode, opening.owner),) if opening.mode is not None else (),
        )
        # The wide banner welcomes a fresh full run on a terminal; every other run, and a pipe,
        # opens with the title (a strip on a terminal).
        if fresh and ui.banner(welcome):
            ui.blank()
        else:
            ui.title("John AI setup", *facts)
        if opening.mode == "fixture":
            draw_demo_block(ui, None)
        done = opening.done
        if opening.full and done > 0:
            if done >= opening.total:
                ui.line(f"All {opening.total} steps are done already.")
            else:
                ui.line(f"Picking up where you left off: {done} of {opening.total} steps are done.")
                if ui.profile.decor:
                    ui.progress(done, opening.total)
        else:
            if opening.full:
                # True only for the local model: with the Claude API the prompts leave.
                ui.line(
                    "Takes about 3 minutes. Model prompts go to api.anthropic.com and bot "
                    "calls to Telegram."
                    if opening.hosted
                    else "Takes about 3 minutes. Nothing leaves this computer except calls to "
                    "Telegram."
                )
            ui.line(
                ui.copy_line(
                    "Stop any time with Ctrl-C. Run `john onboard` again to continue where you "
                    "stopped."
                )
            )
        ui.blank()

    def mode_set(self, mode: str) -> None:
        """The settings step wrote `.env`; its result row already names the mode, so only demo
        mode needs a notice of its own."""
        if mode == "fixture":
            draw_demo_block(self._ui, None)

    def summary(self, summary: SetupSummary) -> None:
        """The end of the run: what is done, then the two things to do."""
        ui = self._ui
        self._clear_live()
        self._stop_spinner()
        self._current = None
        ui.blank()
        if summary.cannot_see:
            # P9: a setup that leaves an account out is not "all set": say what is missing.
            ui.note(Marker.ATTENTION, ("You are set up, with gaps.", Role.BOLD))
        else:
            ui.note(Marker.DONE, ("You are set up.", Role.BOLD))
        ui.blank()
        width = max((cell_len(row.title) for row in summary.rows), default=0) + 1
        for row in summary.rows:
            detail = _CHECKS_SHORT if row.name == "doctor" and row.done else row.detail
            detail_text = self._body(self._clean(_without_url(detail) if not row.done else detail))
            fixes: list[Fix] = []
            if not row.done:
                fixes = self._next_fixes(row.next_action or "")
            marker = (
                Marker.DONE
                if row.done
                else (Marker.TODO_REQUIRED if row.required else Marker.TODO_OPTIONAL)
            )
            ui.row(marker, row.title, detail_text, fix=fixes, label_width=width)
        for what, command in summary.cannot_see:
            ui.row(
                Marker.TODO_OPTIONAL,
                what.partition(":")[0],
                what.partition(": ")[2],
                fix=self._next_fixes(command),
                label_width=width,
            )
        if summary.model_pending:
            ui.para(
                "Telegram works without the model, but John AI cannot read your sources until "
                "it answers.",
                indent=2,
                muted=True,
            )
        ui.blank()
        ui.heading("Next")
        ui.line(t("1  Start John AI:  ", ui.cmd("run")), indent=2, hang=5)
        ui.line(
            t(
                "2  Then send ",
                ui.slash("/status"),
                " to ",
                (summary.bot, Role.ID) if summary.bot.startswith("@") else summary.bot,
                " in Telegram.",
            ),
            indent=2,
            hang=5,
        )

    # --- the QR code (WhatsApp, D11.7d) -------------------------------------------------------

    def can_draw_qr(self) -> bool:
        """Only a live terminal that shows Unicode: half-block characters drawn on anything else
        come out as a pattern no phone can scan."""
        profile = self._ui.profile
        return profile.live and profile.unicode and not profile.legacy

    def draw_qr(self, payload: bytes) -> None:
        """Draw the pairing code in the terminal (segno's compact half-blocks) and keep it on the
        screen above the wait line."""
        self._clear_live()
        self._stop_spinner()
        self._ui.blank()
        self._qr_writer(payload, self._ui.console.file)
        self._ui.blank()

    # --- say ----------------------------------------------------------------------------------

    def say(self, text: str, *, kind: SayKind = "text") -> None:
        self._clear_live()
        self._stop_spinner()
        ui = self._ui
        if not text.strip():
            ui.blank()
            return
        if text.startswith("Stopped."):
            self._finish_section_quietly()
            ui.blank()
            draw_stopped(ui, self._done, "`john onboard` continues where you stopped.")
            return
        indent = 2 if self._current is not None else 0
        clean = self._shorten_paths(self._clean(text.strip()), indent)
        if kind == "link":
            match = _PAIR_LINK.fullmatch(clean)
            if match:
                self._pairing_card(match["bot"], match["code"], match.group(0))
                return
            ui.line(t((clean, Role.LINK)), indent=indent)
        elif kind == "command":
            if self._swallow_pair_command and "/pair " in clean:
                self._swallow_pair_command = False
                return
            if clean.startswith("Next:"):
                if not self._stop_open:
                    ui.blank()
                self._stop_open = False
                ui.fix(*self._next_fixes(text.strip().removeprefix("Next:").strip()), indent=2)
                return
            ui.line(t((clean, Role.CMD)), indent=indent)
        elif kind == "warn":
            self._open_heading()
            if not self._known_warning(clean):
                ui.note(Marker.ATTENTION, clean)
        elif kind == "hint":
            self._open_heading()
            ui.para(clean, indent=indent, muted=True)
        else:
            self._open_heading()
            ui.para(self._body(clean, slash=True), indent=indent)

    def _shorten_paths(self, text: str, indent: int) -> str:
        """A path too long for the line is cut in the middle; `--verbose` and the fix lines that
        need it print the whole path elsewhere."""
        room = self._ui.width - indent - 4
        return _PATH.sub(lambda m: shorten_path(m.group(), room, self._ui.glyphs), text)

    def _clean(self, text: str) -> str:
        """D3.18 writes the account as five stars; the screens draw the glyph set's mask."""
        ui = self._ui
        return _STARS.sub(lambda m: ui.glyphs.mask * 5 + m.group(1), text)

    @staticmethod
    def _body(text: str, *, slash: bool = False) -> Text:
        """Text with bot names and masked accounts in the `id` style (and, in a paragraph, the
        slash commands it tells the owner to send)."""
        out = styled_detail(text)
        if slash:
            out.highlight_regex(_SLASH, Role.CMD.value)
        return out

    def _actions(self, text: str) -> list[str]:
        """A next action as copy lines: `;` separates commands, `john ...` is the program."""
        text = text.strip()
        if not text:
            return []
        if "`" not in text:
            text = _JOHN.sub(lambda m: "`" + m.group() + "`", text)
        if " ; " not in text:
            return [text[:1].upper() + text[1:]]
        parts = [part.strip() for part in text.removeprefix("run: ").split(" ; ")]
        parts = [part.removeprefix("then ") for part in parts]
        return [part if "`" in part else f"`{part}`" for part in parts]

    def _fix(self, copy_text: str) -> Fix:
        fix = self._ui.fix_copy(copy_text)
        fix.text.highlight_regex(r"@\w{3,}", Role.ID.value)
        return fix

    def _next_fixes(self, action: str) -> list[Fix]:
        return [self._fix(line) for line in self._actions(action)]

    def _known_warning(self, text: str) -> bool:
        """Two warnings of the token step are drawn as the spec's failure row and its fix. The
        match is on D3.18's current wording; any other text is drawn as a plain warning."""
        ui = self._ui
        label = voice.STEP_LABELS["telegram: token"]
        rejected = _TOKEN_REJECTED.fullmatch(text)
        if rejected:
            tried, of = int(rejected["n"]), int(rejected["m"])
            if tried == of and of > 2:
                earlier = "Tries 1 and 2" if of == 3 else f"Tries 1 to {of - 1}"
                ui.para(f"{earlier} were rejected the same way.", indent=2, muted=True)
            ui.row(
                Marker.FAILED,
                label,
                "Telegram rejected that token. It was revoked or mistyped.",
                fix=[
                    self._fix(
                        "Copy it again from @BotFather (`/mybots`, API Token). "
                        f"Try {tried} of {of}."
                    )
                ],
                label_width=SUB_LABEL_WIDTH,
            )
            return True
        if text.startswith("The stored token was rejected by Telegram"):
            ui.note(
                Marker.FAILED,
                "Telegram no longer accepts the saved bot token. It was revoked or replaced.",
            )
            return True
        return False

    def _pairing_card(self, bot: str, code: str, link: str) -> None:
        self._open_heading()
        ui = self._ui
        ui.panel(
            [
                t((link, Role.LINK)),
                t("No link? Send ", (f"/pair {code}", Role.CMD), " to ", (f"@{bot}", Role.ID)),
                t(("The code works once and expires in 5 minutes.", Role.MUTED)),
            ],
            title="Pair your Telegram account",
        )
        self._swallow_pair_command = True

    # --- steps --------------------------------------------------------------------------------

    def step(self, name: str, state: StepState, detail: str = "") -> None:
        self._clear_live()
        self._stop_spinner()
        section, _, sub = name.partition(": ")
        detail = self._clean(detail)
        if not sub:
            self._section_step(section, state, detail)
        else:
            self._sub_step(section, sub, name, state, self._shorten_paths(detail, 6))

    def _number(self, section: str) -> str:
        if section in self._sections:
            return f"Step {self._sections.index(section) + 1} of {len(self._sections)}:"
        return ""

    def _title(self, section: str) -> str:
        title = voice.STEP_TITLES.get(section, section.capitalize())
        number = self._number(section)
        return f"{number} {title}" if number else title

    def _section_line(self, marker: Marker, label: str, *content: Text | str) -> None:
        """One line per section, marker first: labels padded to one column, a long result wrapped
        under the result column instead of under the marker."""
        ui = self._ui
        pad = " " * max(self._label_w - cell_len(label), 0)
        ui.line(ui.marker(marker), " ", (label, Role.BOLD), pad, "  ", *content, hang=self._hang)

    @property
    def _hang(self) -> int:
        return 2 + self._label_w + 2

    def _section_step(self, section: str, state: StepState, detail: str) -> None:
        ui = self._ui
        if section == "next":
            return
        title = voice.STEP_TITLES.get(section, section.capitalize())
        if state is StepState.START:
            self._current = _Section(section, title, self._number(section))
            self._start_spinner(section)
            return
        current = self._current if self._current and self._current.name == section else None
        label = self._title(section)
        short = self._shorten_paths(detail, self._hang)
        if state is StepState.ALREADY:
            self._done.append(title)
            known = t(("already done", Role.MUTED))
            self._section_line(
                Marker.DONE, label, t(known, "  ", self._body(short)) if short else known
            )
            self._current = None
            return
        if state is StepState.DONE:
            self._done.append(title)
            if current is not None and current.heading_open:
                if current.rows == 0:
                    ui.row(
                        Marker.DONE,
                        _RESULT_LABEL.get(section, title),
                        self._done_detail(section, short),
                        label_width=len(_RESULT_LABEL.get(section, title)) + 1,
                    )
            else:
                held = current.held if current else []
                if any(s is StepState.FAILED for _, s, _ in held):
                    self._flush_held(current)
                else:
                    what, path = self._split_path(detail)
                    self._section_line(Marker.DONE, label, self._done_detail(section, what))
                    if path:
                        room = ui.width - self._hang
                        ui.line(
                            t((shorten_path(path, room, ui.glyphs), Role.MUTED)),
                            indent=self._hang,
                        )
            self._current = None
            return
        if state is StepState.TODO:
            # An optional step left for later is drawn once, in the summary, with what to do. The
            # model says why in the summary row itself; a section the owner started (Google) says
            # why it stopped here, because the summary row only says it is not connected.
            if section != "model" and short:
                if current is not None:
                    self._flush_held(current)
                ui.note(Marker.ATTENTION, _sentence(short))
            self._current = None
            return
        if state is StepState.FAILED:
            if current is not None:
                self._flush_held(current)
            ui.blank()
            if ui.profile.decor:
                ui.error_card(f"Stopped at {title}.", _sentence(short))
            else:
                ui.note(
                    Marker.FAILED,
                    (f"Stopped at {title}.", Role.BOLD),
                    " ",
                    _sentence(short),
                )
            if self._done:
                ui.para(_kept(self._done), indent=2, muted=True)
            self._stop_open = True
            self._current = None
            return
        self._section_line(Marker.SKIPPED, label, short)

    @staticmethod
    def _split_path(detail: str) -> tuple[str, str | None]:
        """ "created the database for x at /p/pa.db": the path goes on its own muted line."""
        match = _AT_PATH.match(detail)
        return (match["what"], match["path"]) if match else (detail, None)

    def _sub_step(self, section: str, sub: str, name: str, state: StepState, detail: str) -> None:
        current = self._current
        if current is None or current.name != section:
            current = self._current = _Section(
                section, voice.STEP_TITLES.get(section, section), self._number(section)
            )
        if section == "doctor" and state in {StepState.DONE, StepState.SKIPPED}:
            current.held.append((name, state, detail))  # a healthy check is not worth a row
            return
        if state is StepState.START:
            self._start_spinner(name)
            return
        self._open_heading()
        self._flush_held(current)
        label = (
            DOCTOR_NAMES.get(sub, sub.capitalize())
            if section == "doctor"
            else voice.STEP_LABELS.get(name, sub.capitalize())
        )
        width = SUB_LABEL_WIDTH + (4 if section == "doctor" else 0)
        ui = self._ui
        match state:
            case StepState.DONE:
                self._done.append(label)
                ui.row(Marker.DONE, label, self._sub_detail(detail), label_width=width)
            case StepState.ALREADY:
                self._done.append(label)
                text = self._sub_detail(detail)
                if name == "telegram: token":
                    text = t(("already saved", Role.MUTED), "  ", text)
                ui.row(Marker.DONE, label, text, label_width=width)
            case StepState.FAILED:
                ui.row(Marker.FAILED, label, detail, label_width=width)
            case StepState.TODO:
                ui.row(Marker.TODO_OPTIONAL, label, detail, label_width=width)
            case StepState.WARNED:
                ui.row(Marker.ATTENTION, label, detail, label_width=width)
            case _:
                ui.row(Marker.SKIPPED, label, detail, label_width=width)
        current.rows += 1

    def _flush_held(self, current: _Section | None) -> None:
        if current is None or not current.held:
            return
        held, current.held = current.held, []
        self._open_heading()
        ui = self._ui
        width = SUB_LABEL_WIDTH + 4
        for name, state, detail in held:
            label = DOCTOR_NAMES.get(name.partition(": ")[2], name.partition(": ")[2])
            marker = Marker.FAILED if state is StepState.FAILED else Marker.DONE
            ui.row(marker, label, detail, label_width=width)
            current.rows += 1

    def _open_heading(self) -> None:
        current = self._current
        if current is None or current.heading_open:
            return
        current.heading_open = True
        label = f"{current.number} {current.title}".strip()
        if self._ui.profile.decor:
            numbered = current.name in self._sections
            # a numbered step: the rule is the progress bar; how to redo it follows
            self._ui.step_rule(
                label,
                self._sections.index(current.name) + 1 if numbered else None,
                len(self._sections) if numbered else None,
            )
            if numbered:
                self._ui.line(
                    t(
                        ("You can change this later with ", Role.MUTED),
                        self._ui.cmd("onboard", current.name),
                    )
                )
        else:
            self._ui.line(t((label, Role.BOLD)))

    # --- wording that belongs to the console --------------------------------------------------

    def _done_detail(self, section: str, detail: str) -> Text:
        if section == "doctor":
            detail = CHECKS_FINE
        return self._body(_capital(detail))

    def _sub_detail(self, detail: str) -> Text:
        return self._body(_capital(detail))

    # --- prompts ------------------------------------------------------------------------------

    def _prompt_line(self, prompt: str, suffix: str = "") -> Text:
        indent = " " * (2 if self._current is not None else 0)
        return t(indent, prompt, suffix, ": ")

    def _read_line(self, line: Text) -> str:
        return self._ui.read_line(self._read, line, tty=self._tty)

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        self._clear_live()
        self._stop_spinner()
        self._open_heading()
        suffix = None if not default else t(" ", (f"[{default}]", Role.MUTED))
        line = t(" " * (2 if self._current is not None else 0), prompt, suffix or "", ": ")
        answer = strip_paste_markers(self._read_line(line)).strip()
        return answer or (default or "")

    def ask_secret(self, prompt: str) -> str:
        self._clear_live()
        self._stop_spinner()
        self._open_heading()
        if not self._tty:
            # getpass would fall back to echoing on a stream that is not a terminal.
            raise OnboardStop(
                f"The {prompt.lower()} can only be typed at a hidden prompt.",
                "Run `john onboard telegram` in a terminal.",
            )
        line = t(
            " " * (2 if self._current is not None else 0),
            prompt,
            " ",
            ("(hidden)", Role.MUTED),
            ": ",
        )
        with self._ui.console.capture() as captured:
            self._ui.console.print(line, end="", soft_wrap=True)
        return strip_paste_markers(self._read_secret(readline_safe(captured.get())))

    def check_many(self, title: str, rows: Sequence[str]) -> tuple[int, ...] | None:
        """The checklist of the WhatsApp chats to leave out (v2 section 3.7): the indexes the
        owner marked, `()` for none (Esc or Enter with nothing marked). None when there are no
        menus, so the caller asks the typed question."""
        if self._menus is None or not self._tty:
            return None
        self._clear_live()
        self._stop_spinner()
        self._open_heading()
        return self._menus.check_many(title, rows)

    def _menu_confirm(self, menus: MenuPort, prompt: str, *, default: bool) -> bool:
        """A yes/no as a bar: Yes focused for a question that defaults to yes, a confirmation with
        **No** focused otherwise. The question stays in the transcript with the answer after it.
        Esc and Ctrl-C answer no."""
        indent = " " * (2 if self._current is not None else 0)
        if default:
            picked = menus.choose(prompt, ("Yes", "No"), focus=0)
            answer = picked == 0
        else:
            self._ui.line(t(indent, prompt))
            answer = menus.confirm("Yes", "No", yes_keys=("y",))
        self._ui.line(t(indent, prompt, " ", ("Yes" if answer else "No", Role.MUTED)))
        return answer

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self._clear_live()
        self._stop_spinner()
        self._open_heading()
        if self._menus is not None and self._tty:
            return self._menu_confirm(self._menus, prompt, default=default)
        hint = "[Y/n]" if default else "[y/N]"
        indent = " " * (2 if self._current is not None else 0)
        for _ in range(MAX_RETRIES * 4):
            answer = (
                self._read_line(t(indent, prompt, " ", (hint, Role.MUTED), ": ")).strip().lower()
            )
            if not answer:
                return default
            if answer in {"y", "yes"}:
                return True
            if answer in {"n", "no"}:
                return False
            self._ui.line("Please answer y or n.", indent=len(indent))
        return default

    # --- the wait line --------------------------------------------------------------------------

    def countdown(self, label: str, remaining_s: int) -> None:
        ui = self._ui
        minutes_left = -(-max(remaining_s, 0) // 60)
        if not ui.profile.live:
            if self._last_minute is None or minutes_left != self._last_minute:
                self._last_minute = minutes_left
                ui.line(f"{label}: {fmt_clock(remaining_s)} left", indent=2)
            return
        now = self._monotonic()
        if now - self._last_draw < REDRAW_GAP_S:
            return
        self._last_draw = now
        frames = Spinner(ui.glyphs.spinner).frames
        frame = frames[remaining_s % len(frames)]
        line = t(
            "  ",
            (frame, Role.ACCENT),
            f" {label}  ",
            (fmt_clock(remaining_s), Role.BOLD),
            " left  ",
            ("Ctrl-C to stop", Role.MUTED),
        )
        if self._live is None:
            self._live = ui.live_line()
        self._live.show(line)

    def _clear_live(self) -> None:
        if self._live is not None:
            self._live.clear()
            self._live = None

    # --- spinner -------------------------------------------------------------------------------

    def _start_spinner(self, name: str) -> None:
        text = (voice.SPINNER_TEXT_HOSTED if self._hosted else voice.SPINNER_TEXT).get(name)
        if text is None or name == "telegram: pairing":
            return
        context = self._ui.spinner(text)
        context.__enter__()
        self._spinner = context

    def _stop_spinner(self) -> None:
        if self._spinner is not None:
            context, self._spinner = self._spinner, None
            context.__exit__(None, None, None)

    def _finish_section_quietly(self) -> None:
        self._current = None

    def close(self) -> None:
        """Leave the terminal clean: no live line, no spinner."""
        self._clear_live()
        self._stop_spinner()


def _segno_writer(payload: bytes, out: IO[str]) -> None:
    """segno ships with Neonize; it is imported only when a code is drawn."""
    segno = importlib.import_module("segno")
    segno.make_qr(payload).terminal(out=out, compact=True)


def _capital(text: str) -> str:
    """A result starts with a capital letter unless it starts with an identifier (a model name, a
    bot name): "Saved for ...", but "pa-qwen3.5-4b:8k is ready"."""
    first = text.split(" ", 1)[0]
    return text[:1].upper() + text[1:] if re.fullmatch(r"[a-z]+[,.;:]?", first) else text


def _without_url(text: str) -> str:
    """A loopback address says nothing to the owner; "Ollama is not reachable" does."""
    return re.sub(r" at https?://\S+", "", text)


def _kept(done: Sequence[str]) -> str:
    """ "Settings, Checks and Your data are done and kept." """
    names = list(dict.fromkeys(done))
    if len(names) == 1:
        return f"{names[0]} is done and kept."
    return f"{', '.join(names[:-1])} and {names[-1]} are done and kept."


def _sentence(text: str) -> str:
    """A reason as a sentence: first letter up, a full stop at the end."""
    text = text.strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith(".") else text + "."
