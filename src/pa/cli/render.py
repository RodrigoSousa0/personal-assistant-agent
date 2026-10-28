"""Drawing helpers for the John AI command line: one `Ui` and the value formatters.

Screens are built from rows, tables, panels and fix lines (design spec section 2.4); they never
name a colour or a glyph, only a `Role` or a `Marker`. Every string that came from a source, a
model or a user goes into a Rich `Text` after `strip_controls`, never into markup (rendering
safety, comparison item 12): the console is built with `markup=False`, and escape and bidi
characters are removed here so a task titled `[/bold]` or `ESC[31m` prints literally and cannot
move the cursor or change what the owner reads.

The heading, aligned `marker label detail` row and indented fix line follow the helpers of Hermes
`hermes_cli/status.py` and `doctor_report.py` (NousResearch/hermes-agent at commit
5938f04aacee521c07e6e896f68b9e33f33a3697, MIT, see docs/upstream-reuse.md); the rest is this
project's own.

Layout is computed here, in terminal cells (`rich.cells.cell_len`), after the glyph set was chosen,
so a row aligns on a Unicode and on an ASCII console. Rich only emits the styled text.
"""

from __future__ import annotations

import re
import shutil
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.status import Status
from rich.text import Text

from pa.cli.theme import Glyphs, Profile, Role, readline_safe
from pa.core.clock import OWNER_TIMEZONE

__all__ = [
    "Column",
    "Fix",
    "LiveLine",
    "Marker",
    "Row",
    "SpinnerHandle",
    "Ui",
    "command_prefix",
    "copy",
    "fmt_ago",
    "fmt_clock",
    "fmt_clock_time",
    "fmt_in",
    "fmt_when",
    "mask_id",
    "plural",
    "safe_text",
    "short_id",
    "shorten",
    "shorten_path",
    "strip_controls",
    "t",
    "wrap_text",
]

INDENT = 2
FIX_INDENT = 6
FIX_CONTINUATION = 8
MAX_LABEL_WIDTH = 18
PANEL_MAX = 64
SPINNER_DELAY_S = 0.3
SPINNER_ELAPSED_AFTER_S = 10.0
LIVE_REFRESH_PER_S = 4
_BRUSSELS = ZoneInfo(OWNER_TIMEZONE)
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SANE_YEARS = range(1900, 2201)  # untrusted dates are range-checked before any arithmetic
_WORD = re.compile(r"\S+")


# --- safe text --------------------------------------------------------------------------------


def strip_controls(text: str) -> str:
    """Text that cannot move the cursor, start an escape sequence or reorder what is read:
    line breaks and other control characters become spaces or vanish, and so do bidi overrides
    and zero-width characters. Spacing is kept, so aligned copy survives."""
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif category[0] != "C":
            kept.append(char)
    return "".join(kept)


def safe_text(text: str) -> str:
    """One clean line of data (a task title): controls removed, runs of spaces collapsed.
    Reuses the rule of `pa.channel.commands.clean_line` without its clipping."""
    return " ".join(strip_controls(text).split())


Part = str | tuple[str, Role] | Text


def t(*parts: Part) -> Text:
    """Build a `Text` from strings and `(string, Role)` pairs. Every string is stripped of control
    characters; nothing is ever read as markup."""
    out = Text(no_wrap=True, overflow="ignore")
    for part in parts:
        if isinstance(part, Text):
            out.append_text(part)
        elif isinstance(part, tuple):
            out.append(strip_controls(part[0]), style=part[1].value)
        else:
            out.append(strip_controls(part))
    return out


def copy(text: str) -> Text:
    """Literal copy in which `backticks` mark a command to type. Only fixed text of this project
    goes through here, never data: a backtick in data would only change a style, but the rule
    keeps the two apart."""
    out: list[Part] = []
    for index, piece in enumerate(text.split("`")):
        if piece:
            out.append((piece, Role.CMD) if index % 2 else piece)
    return t(*out)


def _w(text: Text | str) -> int:
    return cell_len(text.plain if isinstance(text, Text) else text)


def shorten(text: str, width: int, glyphs: Glyphs) -> str:
    """Cut at the end with the glyph set's ellipsis so the result is at most `width` cells."""
    if cell_len(text) <= width:
        return text
    room = max(width - cell_len(glyphs.ellipsis), 0)
    kept = ""
    for char in text:
        if cell_len(kept + char) > room:
            break
        kept += char
    return (kept.rstrip() + glyphs.ellipsis) if room else glyphs.ellipsis[:width]


def shorten_path(path: str, width: int, glyphs: Glyphs) -> str:
    """Shorten a path in the middle (`C:\\Users\\demo\\...\\pa.db`): the root and the last part
    are what the owner recognises. The full path is printed by `--verbose`."""
    if cell_len(path) <= width:
        return path
    separator = "\\" if "\\" in path else "/"
    parts = path.split(separator)
    if len(parts) < 3:
        return shorten(path, width, glyphs)
    tail = parts[-1]
    head: list[str] = [parts[0]]
    ell = glyphs.ellipsis
    candidate = separator.join([*head, ell, tail])
    if cell_len(candidate) > width:
        # Not even the root plus the last part fits: keep the end of the file name.
        room = width - cell_len(ell)
        return ell + tail[-room:] if room > 0 else ell[:width]
    for part in parts[1:-1]:
        trial = separator.join([*head, part, ell, tail])
        if cell_len(trial) > width:
            break
        head.append(part)
        candidate = trial
    return candidate


def wrap_text(text: Text, first: int, rest: int | None = None) -> list[Text]:
    """Break `text` at spaces into lines of at most `first` (then `rest`) cells, keeping its
    styles. A word longer than the line (a URL, a command) is never cut: it keeps its own line."""
    rest = first if rest is None else rest
    plain = text.plain
    words = [(m.start(), m.end()) for m in _WORD.finditer(plain)]
    if not words:
        return [Text()]
    lines: list[Text] = []
    line_start, line_end = words[0]
    limit = first
    for start, end in words[1:]:
        if cell_len(plain[line_start:end]) <= limit:
            line_end = end
            continue
        lines.append(text[line_start:line_end])
        line_start, line_end = start, end
        limit = rest
    lines.append(text[line_start:line_end])
    return lines


# --- values -----------------------------------------------------------------------------------


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def mask_id(value: str | int, glyphs: Glyphs) -> str:
    """Five mask characters and at most the last four digits, fewer for a short ID (never more
    than 40 percent of them), so the account is recognisable but not recoverable."""
    digits = "".join(ch for ch in str(value) if ch.isalnum())
    keep = min(4, (len(digits) * 4) // 10)
    return glyphs.mask * 5 + (digits[-keep:] if keep else "")


def short_id(full: str, taken: Collection[str] = ()) -> str:
    """`obl_3f2a9c`: the prefix and the first six characters of the rest. Grows by one character
    at a time while another shown ID would look the same."""
    prefix, separator, rest = full.partition("_")
    if not separator:
        prefix, rest = "", full
    elif not rest:
        return full
    length = 6
    others = [item for item in taken if item != full]
    while length < len(rest):
        shown = _shown(prefix, rest, length)
        if not any(_shown(*_split(other), length) == shown for other in others):
            return shown
        length += 1
    return full


def _split(identifier: str) -> tuple[str, str]:
    prefix, separator, rest = identifier.partition("_")
    return (prefix, rest) if separator else ("", identifier)


def _shown(prefix: str, rest: str, length: int) -> str:
    return f"{prefix}_{rest[:length]}" if prefix else rest[:length]


def _local(value: datetime) -> datetime | None:
    """Brussels wall time of an aware instant, or None when the value is naive or absurd."""
    if value.tzinfo is None or value.year not in _SANE_YEARS:
        return None
    try:
        local = value.astimezone(_BRUSSELS)
    except (OverflowError, ValueError):
        return None
    return local if local.year in _SANE_YEARS else None


def _ambiguous(local: datetime) -> bool:
    """Is this wall time one of the two that occur when the clocks go back?"""
    return local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset()


def fmt_when(value: datetime | date | None, now: datetime, *, uncertain: bool = False) -> str:
    """A due date or time as the owner reads it, in Europe/Brussels: `today 14:41`,
    `tomorrow 09:00`, `Thu 24 Dec`, `Fri 6 Nov 09:00`. The year shows only when it is not the
    current one. A date-only value stays date-only. The zone is named only inside the repeated hour
    of a clock change."""
    if value is None:
        return "no date"
    local_now = _local(now)
    if local_now is None:
        return "date unclear"
    clock = ""
    if isinstance(value, datetime):
        local = _local(value)
        if local is None:
            return "date unclear"
        day = local.date()
        clock = f" {local:%H:%M}" + (f" {local:%Z}" if _ambiguous(local) else "")
    elif value.year in _SANE_YEARS:
        day = value
    else:
        return "date unclear"
    ahead = (day - local_now.date()).days
    if ahead == 0:
        label = "today"
    elif ahead == 1:
        label = "tomorrow"
    else:
        label = f"{_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]}"
        if day.year != local_now.year:
            label += f" {day.year}"
    return label + clock + (" (uncertain)" if uncertain else "")


def fmt_clock_time(value: datetime) -> str:
    """`14:13:02` local, for the activity log."""
    local = _local(value)
    return "--:--:--" if local is None else f"{local:%H:%M:%S}"


def _span(seconds: int) -> tuple[int, str]:
    if seconds < 60:
        return seconds, "s"
    if seconds < 3600:
        return seconds // 60, "min"
    if seconds < 86400:
        return seconds // 3600, "h"
    return seconds // 86400, "d"


def fmt_ago(value: datetime, now: datetime) -> str:
    """`just now`, `12 s ago`, `6 min ago`, `3 h ago`, `2 d ago`; an absolute date after 14 days."""
    seconds = int((now - value).total_seconds())
    if seconds < 2:
        return "just now"
    if seconds >= 14 * 86400:
        local = _local(value)
        return fmt_when(local.date() if local else None, now)
    amount, unit = _span(seconds)
    return f"{amount} {unit} ago"


def fmt_in(value: datetime, now: datetime) -> str:
    """`in 9 min`, `in 56 min`, `in 2 h`: how long until `value`."""
    seconds = int((value - now).total_seconds())
    if seconds <= 0:
        return "now"
    amount, unit = _span(seconds)
    return f"in {amount} {unit}"


def fmt_clock(seconds: int) -> str:
    """A countdown: `4:52`."""
    minutes, rest = divmod(max(0, seconds), 60)
    return f"{minutes}:{rest:02d}"


def fmt_utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# The commands that exist both as a session line and as a shell verb. Copy may be written either
# way; `Ui.program` names the one that fits where it is read.
_OWNER_VERBS = (
    "status|tasks|why|inbox|accept|dismiss|done|approve|deny|reissue|pause|resume|correct|new"
    "|forget|help"
)
_SLASH_COMMAND = re.compile(rf"`/({_OWNER_VERBS})((?: [^`]*)?)`")
_SHELL_COMMAND = re.compile(rf"`john ({_OWNER_VERBS})((?: [^`]*)?)`")


def command_prefix(
    program: str, env: dict[str, str] | None = None, argv0: str | None = None
) -> str:
    """`uv run ` in front of a command hint only when the program was not started as an installed
    script and is not on the PATH, so the hint can be pasted as it is. `JOHN_CMD_PREFIX` (even
    empty) overrides, for tests and wrappers. `argv0` is how this process was started (the
    default is `sys.argv[0]`): `bin/john` or `john.exe` is the installed script, whereas
    `python -m pa` or `uv run` reaches it through a module."""
    import os
    import sys

    source = os.environ if env is None else env
    if "JOHN_CMD_PREFIX" in source:
        return source["JOHN_CMD_PREFIX"]
    started = (sys.argv[0] if argv0 is None else argv0).replace("\\", "/").rsplit("/", 1)[-1]
    if started.lower().split(".", 1)[0] == program and started != "__main__.py":
        return ""  # the owner typed `john` themselves, so it is on their PATH
    return "" if shutil.which(program) else "uv run "


# --- building blocks --------------------------------------------------------------------------


class Marker(StrEnum):
    DONE = "done"
    FAILED = "failed"
    ATTENTION = "attention"
    TODO_REQUIRED = "todo_required"
    TODO_OPTIONAL = "todo_optional"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class Fix:
    """What to do about a problem: one command, one sentence, or "nothing to do"."""

    text: Text
    command: bool = False
    nothing: bool = False  # the problem heals itself: it is not counted as one

    @property
    def plain(self) -> str:
        return self.text.plain


@dataclass(frozen=True, slots=True)
class Row:
    marker: Marker
    label: str | Text
    detail: str | Text = ""
    fix: tuple[Fix, ...] = ()
    verbose: str = ""


@dataclass(frozen=True, slots=True)
class Column:
    header: str
    align: Literal["left", "right"] = "left"
    flex: bool = False  # the column that is cut with an ellipsis; the last one when none is set


class SpinnerHandle(Protocol):
    def update(self, label: str) -> None: ...

    def stop(self) -> None: ...


class LiveLine:
    """One line redrawn in place on a terminal and erased when the next output arrives. The
    redraw rate is capped, so a loop that calls `show` every 100 ms does not flood the terminal."""

    def __init__(self, console: Console, live: bool) -> None:
        self._console = console
        self._live = live
        self._handle: Live | None = None

    def show(self, line: Text) -> None:
        if not self._live:
            return
        if self._handle is None:
            self._handle = Live(
                line,
                console=self._console,
                transient=True,
                auto_refresh=False,
                redirect_stdout=False,
                redirect_stderr=False,
            )
            self._handle.start()
        self._handle.update(line, refresh=True)

    def clear(self) -> None:
        if self._handle is not None:
            self._handle.stop()
            self._handle = None


Scheduler = Callable[[float, Callable[[], None]], "_Cancellable"]


class _Cancellable(Protocol):
    def cancel(self) -> None: ...


def _thread_scheduler(delay: float, call: Callable[[], None]) -> _Cancellable:
    timer = threading.Timer(delay, call)
    timer.daemon = True
    timer.start()
    return timer


# --- the Ui ------------------------------------------------------------------------------------


@dataclass(slots=True)
class Ui:
    """Everything a screen draws goes through this object."""

    console: Console
    profile: Profile
    prog: str = "john"
    prefix: str = ""
    in_session: bool = False
    verbose: bool = False
    markers: bool | None = None  # readline prompt markers; None: when readline is loaded
    # Seams for the 300 ms spinner rule: a test passes a recording scheduler and status factory.
    scheduler: Scheduler = _thread_scheduler
    status_factory: Callable[[str], SpinnerHandle] | None = None
    clock: Callable[[], float] = field(default=time.monotonic)
    _blank_pending: bool = field(default=False, init=False)
    _printed: bool = field(default=False, init=False)

    # --- low level ----------------------------------------------------------------------------

    @property
    def width(self) -> int:
        return self.profile.width

    @property
    def glyphs(self) -> Glyphs:
        return self.profile.glyphs

    def _emit(self, line: Text) -> None:
        if self._blank_pending and self._printed:
            self.console.print(Text(), soft_wrap=True)
        self._blank_pending = False
        self._printed = True
        line = line.copy()
        line.rstrip()
        self.console.print(line, soft_wrap=True, crop=False, overflow="ignore", no_wrap=True)

    def blank(self) -> None:
        """At most one blank line in a row, never at the start of the output."""
        self._blank_pending = True

    def flush_blank(self) -> None:
        """Print the pending blank line now (before a prompt, which is not drawn by `_emit`)."""
        if self._blank_pending and self._printed:
            self.console.print(Text(), soft_wrap=True)
        self._blank_pending = False

    def read_line(self, read: Callable[[str], str], prompt: Text, *, tty: bool) -> str:
        """Print `prompt` and read one line. On a terminal the prompt is handed to `read` (with
        the markers `readline` needs); without one the answer is echoed on the same line, so a
        transcript of a scripted run reads like a real one."""
        if tty:
            with self.console.capture() as captured:
                self.console.print(prompt, end="", soft_wrap=True, no_wrap=True, overflow="ignore")
            rendered = captured.get()
            return read(readline_safe(rendered) if self._readline_loaded() else rendered)
        self.console.print(prompt, end="", soft_wrap=True, no_wrap=True, overflow="ignore")
        answer = read("")
        self.console.print(t(answer), soft_wrap=True)
        return answer

    def _readline_loaded(self) -> bool:
        """The `\\x01...\\x02` markers are for GNU readline's column counting; without readline
        they would be printed as two stray characters."""
        return "readline" in sys.modules if self.markers is None else self.markers

    def reset_spacing(self) -> None:
        """Forget what was printed, so the next screen neither starts with a blank line nor adds
        one before its first line (the session prints one blank between a result and the next
        prompt itself)."""
        self._blank_pending = False
        self._printed = False

    def line(self, *parts: Part, indent: int = 0, hang: int | None = None) -> None:
        """One logical line, wrapped at the width with a hanging indent when it is too long."""
        body = t(*parts)
        hang = indent if hang is None else hang
        room = self.width - indent
        if _w(body) <= room:
            self._emit(t(" " * indent, body))
            return
        wrapped = wrap_text(body, room, self.width - hang)
        for index, piece in enumerate(wrapped):
            self._emit(t(" " * (indent if index == 0 else hang), piece))

    @property
    def lead(self) -> str:
        """What goes before a program name in a hint: nothing inside the session, where the
        owner is already in `john`; else the `uv run ` prefix when one is needed."""
        return "" if self.in_session else self.prefix

    def cmd(self, *words: str) -> Text:
        """A command the owner can paste: `john onboard telegram`, `uv run ` first when needed."""
        return t((self.lead + " ".join((self.prog, *words)), Role.CMD))

    def slash(self, *words: str) -> Text:
        """A session command: `/tasks`."""
        return t((" ".join(words), Role.CMD))

    def fix_command(self, *words: str, note: str | None = None) -> Fix:
        text = self.cmd(*words)
        if note:
            text = t(text, "  ", (note, Role.MUTED))
        return Fix(text, command=True)

    def fix_slash(self, *words: str) -> Fix:
        return Fix(self.slash(*words), command=True)

    @staticmethod
    def fix_text(*parts: Part) -> Fix:
        return Fix(t(*parts))

    def program(self, text: str) -> str:
        """Name the program in copy: a backticked `john ...` becomes the program this run was
        started as, with `uv run ` in front when it is not on the PATH."""
        if self.in_session:
            # In the session the read-only screens are slash commands: `/tasks`, not `john tasks`.
            text = text.replace("`john tasks --all`", "`/tasks all`")
            text = _SHELL_COMMAND.sub(lambda m: f"`/{m.group(1)}{m.group(2)}`", text)
        else:
            # A verb run on its own has no slash commands: copy is written with them once and
            # names the shell form here, so `/tasks lists yours` never reaches a shell prompt.
            text = text.replace("`/tasks all`", "`john tasks --all`")
            text = _SLASH_COMMAND.sub(lambda m: f"`john {m.group(1)}{m.group(2)}`", text)
        return re.sub(
            r"`john( [^`]*)?`", lambda m: f"`{self.lead}{self.prog}{m.group(1) or ''}`", text
        )

    def copy_line(self, text: str) -> Text:
        return copy(self.program(text))

    def fix_copy(self, text: str) -> Fix:
        """A fix written as copy: text between backticks is the command to type, a trailing
        two-space `(note)` is muted, and "Nothing to do" marks a problem that heals itself."""
        text = self.program(text)
        note = re.search(r"\s{2}\((?P<note>[^()]*)\)$", text)
        if note:
            text = text[: note.start()]
        if text.startswith("Nothing to do"):
            return Fix(t((text, Role.MUTED)), nothing=True)
        body = copy(text)
        if note:
            body = t(body, "  ", (f"({note['note']})", Role.MUTED))
        return Fix(body, command="`" in text)

    @staticmethod
    def fix_nothing(reason: str) -> Fix:
        return Fix(t(("Nothing to do: " + reason, Role.MUTED)), nothing=True)

    # --- structure ----------------------------------------------------------------------------

    def title(self, name: str, *facts: str | tuple[str, Role]) -> None:
        """The product name and facts after a middle dot, muted unless a fact carries its own
        role (`demo mode` is a warning). A long owner name is cut so the line never passes the
        width."""
        sep = f" {self.glyphs.sep} "
        head: list[tuple[str, Role]] = [
            (fact, Role.MUTED) if isinstance(fact, str) else fact for fact in facts
        ]

        def length() -> int:
            return cell_len(name) + sum(cell_len(sep + text) for text, _ in head)

        while head and length() > self.width:
            room = self.width - (length() - cell_len(head[-1][0]))
            if room >= 8:
                head[-1] = (shorten(head[-1][0], room, self.glyphs), head[-1][1])
                break
            head.pop()
        out = t((name, Role.ACCENT))
        for text, role in head:
            out = t(out, (sep, Role.MUTED), (text, role))
        self._emit(out)

    def heading(self, text: str, count: int | None = None, *, indent: int = 0) -> None:
        extra = "" if count is None else f" ({count})"
        self._emit(t(" " * indent, (text, Role.ACCENT), extra))

    def verdict(self, marker: Marker, bold: str, rest: str | Text = "") -> None:
        head = t(self.marker(marker), " ", (bold, Role.BOLD))
        if not rest:
            self._emit(head)
        elif _w(head) + 1 + _w(rest) > self.width:
            self._emit(head)
            self.line(rest, indent=INDENT)
        else:
            self._emit(t(head, " ", rest))

    def note(self, marker: Marker, *parts: Part) -> None:
        """A single result line: a marker and a sentence, wrapped under the marker."""
        self.line(self.marker(marker), " ", *parts, hang=2)

    def para(self, text: str | Text, *, indent: int = 0, muted: bool = False) -> None:
        body = t(text) if isinstance(text, str) else text
        if muted:
            body = t((body.plain, Role.MUTED))
        for piece in wrap_text(body, self.width - indent):
            self._emit(t(" " * indent, piece))

    def marker(self, marker: Marker) -> Text:
        glyphs = self.glyphs
        table = {
            Marker.DONE: (glyphs.done, Role.OK),
            Marker.FAILED: (glyphs.failed, Role.ERROR),
            Marker.ATTENTION: (glyphs.attention, Role.WARN),
            Marker.TODO_REQUIRED: (glyphs.todo, Role.WARN),
            Marker.TODO_OPTIONAL: (glyphs.todo, Role.MUTED),
            Marker.SKIPPED: (glyphs.skipped, Role.MUTED),
        }
        glyph, role = table[marker]
        return t((glyph, role))

    def label_width(self, rows: Sequence[Row]) -> int:
        """The label column: the longest label of the screen plus one space, at most 18."""
        longest = max((_w(row.label) for row in rows), default=0)
        return min(longest + 1, MAX_LABEL_WIDTH)

    def row(
        self,
        marker: Marker,
        label: str | Text,
        detail: str | Text = "",
        *,
        fix: Sequence[Fix] = (),
        label_width: int | None = None,
        indent: int = INDENT,
        verbose: str = "",
    ) -> None:
        width = label_width if label_width is not None else min(_w(label) + 1, MAX_LABEL_WIDTH)
        label_text = t(label) if isinstance(label, str) else label
        label_text = self._fit_label(label_text, width - 1)
        detail_text = t(detail) if isinstance(detail, str) else detail
        if self.verbose and verbose:
            detail_text = t(detail_text, " ", (f"({verbose})", Role.MUTED))
        lead = t(" " * indent, self.marker(marker), " ")
        if not detail_text.plain:
            self._emit(t(lead, label_text))
        else:
            pad = " " * max(width - _w(label_text), 0)
            first = t(lead, label_text, pad, " ", detail_text)
            if _w(first) <= self.width:
                self._emit(first)
            else:
                self._emit(t(lead, label_text))
                for piece in wrap_text(detail_text, self.width - FIX_INDENT):
                    self._emit(t(" " * FIX_INDENT, piece))
        self.fix(*fix)

    def _fit_label(self, label: Text, room: int) -> Text:
        if _w(label) <= room:
            return label
        return t(shorten(label.plain, room, self.glyphs))

    def fix(self, *items: Fix, indent: int = FIX_INDENT) -> None:
        arrow = t((self.glyphs.fix, Role.MUTED), " ")
        continuation = max(FIX_CONTINUATION - FIX_INDENT + indent, indent + 2)
        for item in items:
            room = self.width - indent - _w(arrow)
            pieces = wrap_text(item.text, room, self.width - continuation)
            for index, piece in enumerate(pieces):
                if index == 0:
                    self._emit(t(" " * indent, arrow, piece))
                else:
                    self._emit(t(" " * continuation, piece))

    def block(self, heading: str, rows: Sequence[Row], *, label_width: int | None = None) -> None:
        self.heading(heading)
        width = label_width if label_width is not None else self.label_width(rows)
        for row in rows:
            self.row(
                row.marker,
                row.label,
                row.detail,
                fix=row.fix,
                label_width=width,
                verbose=row.verbose,
            )

    def table(self, columns: Sequence[Column], rows: Sequence[Sequence[str | Text]]) -> None:
        """No borders or rules: muted headers, two spaces between columns, indent 2. One column
        is flexible (the last, unless a column says `flex`) and is cut with an ellipsis; IDs and
        times never are."""
        cells = [[t(c) if isinstance(c, str) else c for c in row] for row in rows]
        widths = [
            max([cell_len(col.header), *(_w(row[i]) for row in cells)])
            for i, col in enumerate(columns)
        ]
        last = len(columns) - 1
        flex = next((i for i, col in enumerate(columns) if col.flex), last)
        others = sum(w for i, w in enumerate(widths) if i != flex)
        room = max(self.width - INDENT - others - 2 * last, 8)
        widths[flex] = min(widths[flex], room)
        header = Text()
        for i, col in enumerate(columns):
            header.append_text(
                self._cell(t((col.header, Role.MUTED)), widths[i], col.align, i == last)
            )
            if i != last:
                header.append("  ")
        self._emit(t(" " * INDENT, header))
        for row in cells:
            line = Text()
            for i, cell in enumerate(row):
                if i == flex:
                    cell = self.clip(cell, widths[i])
                line.append_text(self._cell(cell, widths[i], columns[i].align, i == last))
                if i != last:
                    line.append("  ")
            self._emit(t(" " * INDENT, line))

    def clip(self, cell: Text, width: int) -> Text:
        """Cut a styled cell at the end with the glyph set's ellipsis."""
        if _w(cell) <= width:
            return cell
        room = max(width - cell_len(self.glyphs.ellipsis), 0)
        kept = cell[: len(shorten(cell.plain, width, self.glyphs)) - len(self.glyphs.ellipsis)]
        return t(kept, self.glyphs.ellipsis) if room else t(self.glyphs.ellipsis[:width])

    @staticmethod
    def _cell(cell: Text, width: int, align: str, last: bool) -> Text:
        gap = " " * max(width - _w(cell), 0)
        if align == "right":
            return t(gap, cell)
        return cell if last else t(cell, gap)

    def stacked(self, head: Text, body: str | Text) -> None:
        """Compact form of a table row: the facts on one line (wrapped if they must), the title
        under it."""
        self.line(head, indent=INDENT, hang=2 * INDENT)
        text = t(body) if isinstance(body, str) else body
        room = self.width - 2 * INDENT
        self._emit(t(" " * (2 * INDENT), t(shorten(text.plain, room, self.glyphs))))

    def panel(self, lines: Sequence[Text | str], *, title: str | None = None) -> None:
        """The single panel style: a rounded box, muted border, bold title, indented by 2. The
        box is `min(width - 2, 64)` cells wide counting the indent. A line holding a URL is
        never cut, so the box grows to hold it."""
        box = self.glyphs.box
        body = [t(line) if isinstance(line, str) else line for line in lines]
        inner = min(self.width - INDENT, PANEL_MAX) - INDENT - 4
        wrapped: list[Text] = []
        for line in body:
            wrapped.extend(wrap_text(line, inner) if _w(line) > inner else [line])
        # Only a link may widen the box; any other word that is too long is cut with an ellipsis.
        wrapped = [
            line if _w(line) <= inner or "://" in line.plain else self.clip(line, inner)
            for line in wrapped
        ]
        inner = max([inner, *(_w(line) for line in wrapped)])
        border = Role.MUTED
        if title:
            head = t((box.top_left + box.top + " ", border), (title, Role.BOLD), (" ", border))
            fill = inner + 4 - _w(head) - 1
            top = t(head, (box.top * max(fill, 1) + box.top_right, border))
        else:
            top = t((box.top_left + box.top * (inner + 2) + box.top_right, border))
        self._emit(t(" " * INDENT, top))
        for line in wrapped:
            self._emit(
                t(
                    " " * INDENT,
                    (box.head_vertical, border),
                    " ",
                    line,
                    " " * (inner - _w(line)),
                    " ",
                    (box.head_vertical, border),
                )
            )
        bottom = box.bottom_left + box.bottom * (inner + 2) + box.bottom_right
        self._emit(t(" " * INDENT, (bottom, border)))

    def error(
        self,
        what: str | Text,
        why: str | Text | None = None,
        do: Fix | Sequence[Fix] | None = None,
        *,
        category: str | None = None,
    ) -> None:
        """What happened, why if known, and the exact next step (spec section 3.3)."""
        self.line(self.marker(Marker.FAILED), " ", what, hang=2)
        if why:
            self.para(why, indent=INDENT, muted=True)
        if self.verbose and category:
            self.para(f"(category: {category})", indent=INDENT, muted=True)
        steps = (do,) if isinstance(do, Fix) else tuple(do or ())
        self.fix(*steps, indent=INDENT)

    # --- feedback -----------------------------------------------------------------------------

    @contextmanager
    def spinner(self, label: str) -> Iterator[None]:
        """A spinner that appears only if the operation takes longer than 300 ms and is gone
        when it ends; the caller prints the result line. Without a live terminal nothing
        animates (a pipe, `TERM=dumb` and the legacy console get the result line only). After
        10 seconds the line adds how long it has been running (a model load takes 17 s)."""
        if not self.profile.live:
            yield
            return
        factory = self.status_factory or self._rich_status
        lock = threading.Lock()
        shown: list[SpinnerHandle] = []
        pending: list[_Cancellable] = []
        closed = False
        started = self.clock()

        def tick() -> None:
            with lock:
                if closed or not shown:
                    return
                seconds = int(self.clock() - started)
                if seconds >= SPINNER_ELAPSED_AFTER_S:
                    shown[0].update(f"{label} {self.glyphs.sep} {seconds} s")
                pending.append(self.scheduler(1.0, tick))

        def show() -> None:
            with lock:
                if closed:
                    return
                shown.append(factory(label))
                pending.append(self.scheduler(1.0, tick))

        pending.append(self.scheduler(SPINNER_DELAY_S, show))
        try:
            yield
        finally:
            with lock:
                closed = True
                for item in pending:
                    item.cancel()
                if shown:
                    shown[0].stop()

    def _rich_status(self, label: str) -> SpinnerHandle:
        status = Status(
            t((label, Role.ACCENT)),
            console=self.console,
            spinner=self.glyphs.spinner,
            spinner_style=Role.ACCENT.value,
        )
        status.start()
        return _RichStatus(status)

    def live_line(self) -> LiveLine:
        return LiveLine(self.console, self.profile.live)


class _RichStatus:
    def __init__(self, status: Status) -> None:
        self._status = status

    def update(self, label: str) -> None:
        self._status.update(t((label, Role.ACCENT)))

    def stop(self) -> None:
        self._status.stop()
