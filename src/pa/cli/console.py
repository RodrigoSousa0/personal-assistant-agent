"""`RichConsole`: the guided setup's `Console` protocol (D3.18, `pa.ops.onboard`) drawn as the
screens of design spec section 4b.

It only presents. The sections, their order and every question text are D3.18's; a test pins the
question list. The console turns `step(name, state, detail)` into headings, one-line results and
indented rows, `say(kind=...)` into styled lines, and `countdown` into a redrawn line on a terminal
or one line a minute in a pipe. A section that produces one result and nothing else is one line;
a section with questions, notes or several results gets a heading and rows (the heading is drawn
lazily, when the second thing arrives).

What it cannot do yet without a wording change in `onboard.py` (part 2): the pairing code and the
masked account arrive inside D3.18's detail strings, so those two rows read as D3.18 wrote them.
"""

from __future__ import annotations

import getpass
import re
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field

from rich.spinner import Spinner
from rich.text import Text

from pa.cli import voice
from pa.cli.render import LiveLine, Marker, Ui, fmt_clock, shorten_path, t
from pa.cli.screens import draw_stopped
from pa.cli.theme import Role, readline_safe, strip_paste_markers
from pa.cli.views import DOCTOR_NAMES
from pa.ops.onboard import OnboardStop, SayKind, StepState

__all__ = ["RichConsole"]

MAX_RETRIES = 3
REDRAW_GAP_S = 0.25  # at most four redraws a second
_PAIR_LINK = re.compile(r"https://t\.me/(?P<bot>\w+)\?start=(?P<code>\w+)")
_PATH = re.compile(r"(?:[A-Za-z]:\\|/)\S{16,}")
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
    number: str  # "2/4" or ""
    heading_open: bool = False
    rows: int = 0
    held: list[tuple[str, StepState, str]] = field(default_factory=list)  # doctor sub-steps


class RichConsole:
    """Implements `pa.ops.onboard.Console`. `read` and `read_secret` are the terminal inputs
    (tests script them); `stdin_tty` says whether a person is typing."""

    def __init__(
        self,
        ui: Ui,
        *,
        sections: Sequence[str] = (),
        read: Callable[[str], str] = input,
        read_secret: Callable[[str], str] = getpass.getpass,
        stdin_tty: bool = True,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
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
        self._spinner: AbstractContextManager[None] | None = None
        self._swallow_pair_command = False
        self._tries: dict[str, int] = {}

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
        clean = self._shorten_paths(text.strip(), indent)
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
                ui.blank()
                ui.fix(ui.fix_copy(f"`{clean.removeprefix('Next:').strip()}`"), indent=2)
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
            ui.para(clean, indent=indent)

    def _shorten_paths(self, text: str, indent: int) -> str:
        """A path too long for the line is cut in the middle; `--verbose` and the fix lines that
        need it print the whole path elsewhere."""
        room = self._ui.width - indent - 4
        return _PATH.sub(lambda m: shorten_path(m.group(), room, self._ui.glyphs), text)

    def _known_warning(self, text: str) -> bool:
        """Two warnings of the token step are drawn as the spec's failure row and its fix. The
        match is on D3.18's current wording; any other text is drawn as a plain warning."""
        ui = self._ui
        label = voice.STEP_LABELS["telegram: token"]
        rejected = _TOKEN_REJECTED.fullmatch(text)
        if rejected:
            ui.row(
                Marker.FAILED,
                label,
                "Telegram rejected that token. It was revoked or mistyped.",
                fix=[
                    ui.fix_copy(
                        "Copy it again from `@BotFather` (`/mybots`, API Token). "
                        f"Try {rejected['n']} of {rejected['m']}."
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
        detail = self._shorten_paths(detail, 6)
        if not sub:
            self._section_step(section, state, detail)
        else:
            self._sub_step(section, sub, name, state, detail)

    def _number(self, section: str) -> str:
        if section in self._sections:
            return f"{self._sections.index(section) + 1}/{len(self._sections)}"
        return ""

    def _title(self, section: str) -> str:
        title = voice.STEP_TITLES.get(section, section.capitalize())
        number = self._number(section)
        return f"{number} {title}" if number else title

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
        if state is StepState.ALREADY:
            self._done.append(title)
            ui.line(
                t(
                    ui.marker(Marker.DONE),
                    " ",
                    (label, Role.BOLD),
                    "  ",
                    ("already done", Role.MUTED),
                    "  " + self._already_detail(section, detail) if detail else "",
                )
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
                        self._done_detail(section, detail),
                        label_width=len(_RESULT_LABEL.get(section, title)) + 1,
                    )
            else:
                held = current.held if current else []
                if any(s is StepState.FAILED for _, s, _ in held):
                    self._flush_held(current)
                else:
                    ui.line(
                        t(
                            ui.marker(Marker.DONE),
                            " ",
                            (label, Role.BOLD),
                            "  ",
                            self._done_detail(section, detail),
                        ),
                        hang=2,
                    )
            self._current = None
            return
        if state is StepState.TODO:
            ui.line(
                t(ui.marker(Marker.TODO_OPTIONAL), " ", (label, Role.BOLD), "  ", detail),
                hang=2,
            )
            self._current = None
            return
        if state is StepState.FAILED:
            if current is not None:
                self._flush_held(current)
            ui.blank()
            ui.note(
                Marker.FAILED,
                (f"Stopped at {title}.", Role.BOLD),
                " ",
                _sentence(detail),
            )
            if self._done:
                ui.para(f"{', '.join(self._done)} are done and kept.", indent=2, muted=True)
            self._current = None
            return
        ui.line(t(ui.marker(Marker.SKIPPED), " ", (label, Role.BOLD), "  ", detail), hang=2)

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
                ui.row(Marker.DONE, label, self._sub_detail(name, detail), label_width=width)
            case StepState.ALREADY:
                self._done.append(label)
                ui.row(
                    Marker.DONE,
                    label,
                    t(("already done", Role.MUTED), "  ", self._sub_detail(name, detail, True)),
                    label_width=width,
                )
            case StepState.FAILED:
                ui.row(Marker.FAILED, label, detail, label_width=width)
            case StepState.TODO:
                ui.row(Marker.TODO_OPTIONAL, label, detail, label_width=width)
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
        self._ui.line(t((label, Role.BOLD)))

    # --- wording that belongs to the console --------------------------------------------------

    @staticmethod
    def _already_detail(section: str, detail: str) -> str:
        return detail

    @staticmethod
    def _done_detail(section: str, detail: str) -> str:
        if section == "doctor":
            return "Python, time zones, SQLite, secrets and storage are fine"
        return detail[:1].upper() + detail[1:] if detail else ""

    @staticmethod
    def _sub_detail(name: str, detail: str, already: bool = False) -> str:
        lowered = detail
        if name == "telegram: token":
            lowered = re.sub(r"^stored for ", "Saved for ", detail)
            lowered = re.sub(r"^stored; (@\S+) answers", r"\1 answers", lowered)
        return (
            lowered[:1].upper() + lowered[1:]
            if lowered and not lowered.startswith("@")
            else lowered
        )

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
                f"{self._ui.prefix}{self._ui.prog} onboard telegram in a terminal",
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

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self._clear_live()
        self._stop_spinner()
        self._open_heading()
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
        text = voice.SPINNER_TEXT.get(name)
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


def _sentence(text: str) -> str:
    """A reason as a sentence: first letter up, a full stop at the end."""
    text = text.strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith(".") else text + "."
