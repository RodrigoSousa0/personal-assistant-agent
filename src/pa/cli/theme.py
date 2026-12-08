"""The one visual system of the John AI command line: skins, glyphs, and what the terminal can do.

Every colour, glyph, box and width rule lives here, in `art.py` and in `render.py`; screens name a
`Role` or a `Marker`, never a colour or a character (design spec P7,
`docs/delivery/john-cli-design.md`
section 2, and v2 section 1.2). A skin is a table from style role to colour and changes nothing but
colour (P15). `ember` (the default) and `harbor` have exact hex values and explicit 256-colour
values for a dark and a light background; `ansi` keeps the v1 palette (the 16 ANSI names, mapped by
the terminal's own theme) and is what a terminal without 256 colours, the legacy console and an
unknown background get; `mono` has no hue at all and is what `NO_COLOR` gives.

`detect_profile` decides once per run what the output stream can take. Its colour gate follows
Hermes `hermes_cli/colors.py` (NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697,
MIT, see docs/upstream-reuse.md): `NO_COLOR`, `TERM=dumb` and a stream that is not a terminal switch
colour off. This module extends it with `FORCE_COLOR`, a glyph set that the stream's encoding can
carry, and the legacy Windows console, and it is the only place that reads those facts. The paired
dark and light palettes per skin, and the one role table that feeds both the Rich theme and the
prompt_toolkit style classes, follow Hermes `hermes_cli/skin_engine.py` (`SkinConfig`,
`get_prompt_toolkit_style_overrides`, pinned at 40804ce4074c561220c4a766e116e07b4873b1c3); the
polarity ladder (setting, `COLORFGBG`, terminal default) follows `hermes_cli/cli_render.py`
without its OSC 11 query, which writes to the terminal and needs `termios`.
"""

from __future__ import annotations

import re
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, TextIO

from rich import box
from rich.console import Console
from rich.theme import Theme

__all__ = [
    "ASCII",
    "DEFAULT_SKIN",
    "MAX_WIDTH",
    "MIN_WIDTH",
    "RESULT_MARKERS",
    "SKIN_NAMES",
    "UNICODE",
    "Flags",
    "Glyphs",
    "PrefsView",
    "Profile",
    "ResultKind",
    "ResultMarker",
    "Role",
    "ascii_safe",
    "build_console",
    "detect_profile",
    "palette",
    "prompt_style",
    "readline_safe",
    "result_glyph",
    "role_styles",
    "strip_paste_markers",
    "theme_for",
]

MAX_WIDTH = 80  # a wide terminal does not produce wider output
MIN_WIDTH = 40
COMPACT_BELOW = 72  # full layout is designed at 80, compact layout at 60

SKIN_NAMES = ("ember", "harbor", "ansi", "mono")
DEFAULT_SKIN = "ember"  # Rodrigo, 8 Nov 2026
POLARITIES = ("dark", "light")


class Role(StrEnum):
    """Semantic style names. Coloured text is limited to markers, short state words, IDs,
    commands and the screen title, never a sentence of body text (P3)."""

    ACCENT = "john.accent"
    ACCENT2 = "john.accent2"
    BRAND1 = "john.brand1"
    BRAND2 = "john.brand2"
    BRAND3 = "john.brand3"
    BRAND4 = "john.brand4"
    OK = "john.ok"
    WARN = "john.warn"
    ERROR = "john.error"
    MUTED = "john.muted"
    ID = "john.id"
    CMD = "john.cmd"
    LINK = "john.link"
    BOLD = "john.bold"
    BORDER = "john.border"


# --- the v1 palette: the `ansi` skin -------------------------------------------------------------

_ANSI_STYLES: dict[Role, str] = {
    Role.ACCENT: "bold cyan",
    Role.ACCENT2: "bold cyan",
    Role.BRAND1: "cyan",
    Role.BRAND2: "cyan",
    Role.BRAND3: "cyan",
    Role.BRAND4: "cyan",
    Role.OK: "green",
    Role.WARN: "yellow",
    Role.ERROR: "bold red",
    Role.MUTED: "dim",
    Role.ID: "cyan",
    Role.CMD: "bold",
    Role.LINK: "underline cyan",
    Role.BOLD: "bold",
    Role.BORDER: "dim",
}
# No hue at all: bold, underline and reverse only. Muted is plain, not dim: a person who asked for
# no styling must still be able to read every line, which some terminals make faint (P5).
_MONO: dict[Role, str] = {
    Role.ACCENT: "bold",
    Role.ACCENT2: "bold",
    Role.BRAND1: "none",
    Role.BRAND2: "none",
    Role.BRAND3: "none",
    Role.BRAND4: "none",
    Role.OK: "none",
    Role.WARN: "none",
    Role.ERROR: "bold",
    Role.MUTED: "none",
    Role.ID: "none",
    Role.CMD: "bold",
    Role.LINK: "underline",
    Role.BOLD: "bold",
    Role.BORDER: "none",
}
# The legacy Windows console has no `dim`; `muted` and `border` fall back to the default style and
# the hierarchy holds through position, markers and words.
_ANSI_LEGACY: dict[Role, str] = {
    role: ("none" if role in {Role.MUTED, Role.BORDER} else style)
    for role, style in _ANSI_STYLES.items()
}

# --- the named skins: exact hex and 256-colour values (v2 section 1.2) ---------------------------

# (skin, polarity) -> role -> (true-colour hex, 256-colour index). The 256 value is an explicit
# choice per role, not the nearest match, so contrast holds in both.
_PALETTES: dict[tuple[str, str], dict[str, tuple[str, int]]] = {
    ("harbor", "dark"): {
        "brand1": ("#7FF0E0", 122),
        "brand2": ("#3FD9C8", 80),
        "brand3": ("#22B8CF", 38),
        "brand4": ("#4C9AFF", 69),
        "accent": ("#3FD9C8", 80),
        "accent2": ("#FF9E7A", 216),
        "ok": ("#5BD98A", 78),
        "warn": ("#F7C04A", 221),
        "error": ("#FF6B6B", 203),
        "muted": ("#8D99A6", 247),
        "id": ("#8CCBFF", 117),
        "link": ("#8CCBFF", 117),
        "border": ("#3E5563", 239),
        "toolbar_bg": ("#0F2E33", 235),
        "toolbar_fg": ("#C9E8E4", 253),
        "toolbar_key": ("#7FF0E0", 122),
        "menu_bg": ("#132A30", 235),
        "menu_fg": ("#D8E6E8", 254),
        "menu_sel_bg": ("#1F5A63", 23),
        "menu_sel_fg": ("#FFFFFF", 231),
        "menu_meta": ("#8D99A6", 247),
    },
    ("harbor", "light"): {
        "brand1": ("#0D9488", 30),
        "brand2": ("#0F766E", 23),
        "brand3": ("#0E7490", 24),
        "brand4": ("#1D4ED8", 25),
        "accent": ("#0F766E", 23),
        "accent2": ("#C2410C", 130),
        "ok": ("#15803D", 22),
        "warn": ("#A15C07", 94),
        "error": ("#B91C1C", 124),
        "muted": ("#5B6670", 241),
        "id": ("#0B5FA5", 25),
        "link": ("#0B5FA5", 25),
        "border": ("#A7B6C0", 249),
        "toolbar_bg": ("#DDF2EF", 255),
        "toolbar_fg": ("#0B3B38", 235),
        "toolbar_key": ("#0F766E", 23),
        "menu_bg": ("#EEF6F5", 255),
        "menu_fg": ("#1F2A2E", 235),
        "menu_sel_bg": ("#C6EAE5", 152),
        "menu_sel_fg": ("#0B3B38", 235),
        "menu_meta": ("#5B6670", 241),
    },
    ("ember", "dark"): {
        "brand1": ("#FFE29A", 222),
        "brand2": ("#F9C74F", 221),
        "brand3": ("#F8961E", 208),
        "brand4": ("#F3722C", 202),
        "accent": ("#F9C74F", 221),
        "accent2": ("#FF8FA3", 211),
        "ok": ("#7EE2A8", 115),
        "warn": ("#FF9F5A", 215),
        "error": ("#FF6B6B", 203),
        "muted": ("#A39E93", 247),
        "id": ("#9CCBFF", 153),
        "link": ("#9CCBFF", 153),
        "border": ("#5A4A3A", 239),
        "toolbar_bg": ("#2B2118", 235),
        "toolbar_fg": ("#F2E6D3", 230),
        "toolbar_key": ("#F9C74F", 221),
        "menu_bg": ("#2A221B", 235),
        "menu_fg": ("#F2E6D3", 230),
        "menu_sel_bg": ("#5C4321", 94),
        "menu_sel_fg": ("#FFFFFF", 231),
        "menu_meta": ("#A39E93", 247),
    },
    ("ember", "light"): {
        "brand1": ("#B7791F", 136),
        "brand2": ("#975A16", 94),
        "brand3": ("#B45309", 130),
        "brand4": ("#C2410C", 166),
        "accent": ("#8A5A00", 94),
        "accent2": ("#BE185D", 125),
        "ok": ("#1A7F37", 22),
        "warn": ("#B4400A", 130),
        "error": ("#B42318", 124),
        "muted": ("#6B6459", 241),
        "id": ("#0B5FA5", 25),
        "link": ("#0B5FA5", 25),
        "border": ("#C9B79C", 181),
        "toolbar_bg": ("#F6EBD9", 230),
        "toolbar_fg": ("#3A2A12", 235),
        "toolbar_key": ("#8A5A00", 94),
        "menu_bg": ("#FBF4E8", 255),
        "menu_fg": ("#2B2118", 235),
        "menu_sel_bg": ("#EBD7B0", 223),
        "menu_sel_fg": ("#3A2A12", 235),
        "menu_meta": ("#6B6459", 241),
    },
}
# Surfaces and the prompt_toolkit classes have no Rich role: the toolbar, the menu rows.
_TEXT_ROLES: dict[Role, str] = {
    Role.BRAND1: "brand1",
    Role.BRAND2: "brand2",
    Role.BRAND3: "brand3",
    Role.BRAND4: "brand4",
    Role.ACCENT: "accent",
    Role.ACCENT2: "accent2",
    Role.OK: "ok",
    Role.WARN: "warn",
    Role.ERROR: "error",
    Role.MUTED: "muted",
    Role.ID: "id",
    Role.LINK: "link",
    Role.BORDER: "border",
}
_BOLD_ROLES = frozenset({Role.ACCENT, Role.ERROR})


def palette(skin: str, polarity: str) -> Mapping[str, tuple[str, int]]:
    """The role table of a named skin on a dark or light background (`ember` or `harbor`)."""
    return _PALETTES[(skin, polarity)]


def _skin_styles(skin: str, polarity: str, color_system: str) -> dict[Role, str]:
    table = _PALETTES[(skin, polarity)]

    def colour(name: str) -> str:
        hex_value, index = table[name]
        return hex_value if color_system == "truecolor" else f"color({index})"

    styles: dict[Role, str] = {Role.CMD: "bold", Role.BOLD: "bold"}
    for role, name in _TEXT_ROLES.items():
        styles[role] = (f"bold {colour(name)}") if role in _BOLD_ROLES else colour(name)
    styles[Role.LINK] = f"underline {colour('link')}"
    return styles


def role_styles(profile: Profile) -> dict[Role, str]:
    """The Rich style of every role for this profile: the one table behind every screen."""
    if profile.skin == "mono" or not profile.color:
        return dict(_MONO)
    if profile.legacy:
        return dict(_ANSI_LEGACY)
    if profile.skin in {"ember", "harbor"} and profile.polarity in POLARITIES:
        return _skin_styles(profile.skin, profile.polarity, profile.color_system)
    return dict(_ANSI_STYLES)


def prompt_style(
    skin: str, polarity: str | None, color_system: str = "truecolor"
) -> dict[str, str]:
    """The prompt_toolkit style classes (toolbar, completion menu, selected row, ghost text, the
    input rule) of a skin, built from the same role table as the Rich theme so the prompt and the
    screens cannot drift apart. Returned as a plain mapping for `Style.from_dict`: this module
    never imports prompt_toolkit. `ansi` and `mono` use the terminal's own colours and mark the
    selection with reverse video, so it is visible without colour."""
    if skin not in {"ember", "harbor"} or polarity not in POLARITIES:
        return {
            "bottom-toolbar": "reverse",
            "completion-menu": "",
            "completion-menu.completion.current": "reverse",
            "completion-menu.meta.completion": "",
            "completion-menu.meta.completion.current": "reverse",
            "prompt": "bold" if skin == "mono" else "bold ansicyan",
            "auto-suggestion": "" if skin == "mono" else "ansibrightblack",
            "placeholder": "" if skin == "mono" else "ansibrightblack",
            "rule": "",
            "picker": "",
            "picker.sel": "reverse",
            "picker.header": "bold",
            "picker.hint": "",
            "picker.number": "",
        }
    table = _PALETTES[(skin, polarity)]

    def colour(name: str) -> str:
        # prompt_toolkit has no name for a 256-colour index: it takes the hex value and itself
        # picks the nearest colour when the terminal has 256 or 16 (its colour depth).
        return table[name][0]

    def fg(name: str) -> str:
        return f"fg:{colour(name)}"

    def bg(name: str) -> str:
        return f"bg:{colour(name)}"

    return {
        "bottom-toolbar": f"{bg('toolbar_bg')} {fg('toolbar_fg')}",
        "bottom-toolbar.key": f"{bg('toolbar_bg')} {fg('toolbar_key')} bold",
        "completion-menu": f"{bg('menu_bg')} {fg('menu_fg')}",
        "completion-menu.completion.current": f"{bg('menu_sel_bg')} {fg('menu_sel_fg')}",
        "completion-menu.meta.completion": f"{bg('menu_bg')} {fg('menu_meta')}",
        "completion-menu.meta.completion.current": f"{bg('menu_sel_bg')} {fg('menu_sel_fg')}",
        "bottom-toolbar.ok": f"{bg('toolbar_bg')} {fg('ok')}",
        "bottom-toolbar.warn": f"{bg('toolbar_bg')} {fg('warn')}",
        "bottom-toolbar.error": f"{bg('toolbar_bg')} {fg('error')}",
        "bottom-toolbar.muted": f"{bg('toolbar_bg')} {fg('muted')}",
        "bottom-toolbar.accent": f"{bg('toolbar_bg')} {fg('accent')} bold",
        "prompt": f"{fg('accent')} bold",
        "auto-suggestion": fg("muted"),
        "placeholder": fg("muted"),
        "rule": fg("border"),
        "picker": f"{bg('menu_bg')} {fg('menu_fg')}",
        "picker.sel": f"{bg('menu_sel_bg')} {fg('menu_sel_fg')}",
        "picker.header": f"{fg('accent')} bold",
        "picker.hint": fg("muted"),
        "picker.number": fg("muted"),
    }


# --- glyphs --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Glyphs:
    """One glyph set. Every marker is exactly one cell wide so rows align either way."""

    done: str
    failed: str
    attention: str
    todo: str
    skipped: str
    fix: str
    prompt: str
    mask: str
    sep: str
    ellipsis: str
    spinner: str  # a Rich spinner name
    box: box.Box
    brand: str  # in the title strip, before "John AI"
    rule: str  # under the title strip
    step_rule: str  # around a step header in `onboard`
    bar_fill: str  # the setup progress bar
    bar_rest: str
    gutter: str  # left of every line of the model's text
    record_bar: str  # left of every code-written result line
    pointer: str  # the focused row of a menu
    activity: str  # left of an activity line ("looked at your calendar")
    bar_sep: str  # between the segments of the toolbar
    dot: str  # the toolbar's "running" marker
    updown: str  # key hints
    leftright: str
    more_down: str  # "N more" under a list that scrolls


UNICODE = Glyphs(
    done="✓",
    failed="✗",
    attention="!",
    todo="○",
    skipped="–",  # noqa: RUF001 - the exact glyph of the design spec
    fix="→",
    prompt="›",  # noqa: RUF001 - the exact glyph of the design spec
    mask="•",
    sep="·",
    ellipsis="…",
    spinner="dots",
    box=box.ROUNDED,
    brand="◆",
    rule="─",
    step_rule="━",
    bar_fill="━",
    bar_rest="╌",
    gutter="│",
    record_bar="▌",
    pointer="❯",  # noqa: RUF001 - the exact glyph of the design spec
    activity="┊",
    bar_sep="│",
    dot="●",
    updown="↑↓",
    leftright="← →",
    more_down="↓",
)
ASCII = Glyphs(
    done="+",
    failed="x",
    attention="!",
    todo="o",
    skipped="-",
    fix="->",
    prompt=">",
    mask="*",
    sep="|",
    ellipsis="...",
    spinner="line",
    box=box.ASCII,
    brand="*",
    rule="-",
    step_rule="=",
    bar_fill="#",
    bar_rest=".",
    gutter="|",
    record_bar="#",
    pointer=">",
    activity=":",
    bar_sep="|",
    dot="*",
    updown="up/down",
    leftright="left/right",
    more_down="v",
)


class ResultKind(StrEnum):
    """Why a code-written result line exists (the D11.8 markers of Telegram)."""

    DONE = "done"
    NOT_DONE = "not_done"
    UNKNOWN = "unknown"
    WAITING = "waiting"
    IN_PROGRESS = "in_progress"
    REMINDER = "reminder"
    NEW_TASK = "new_task"


@dataclass(frozen=True, slots=True)
class ResultMarker:
    emoji: str
    unicode: str
    ascii: str
    role: Role  # the record bar's role


# Three tiers (v2 section 1.3): emoji where the terminal draws them, one-cell glyphs where it draws
# Unicode only, ASCII otherwise. Emoji sit only as the first symbol of a result line, never in a
# column that other rows align to, so their width cannot break a layout.
RESULT_MARKERS: dict[ResultKind, ResultMarker] = {
    ResultKind.DONE: ResultMarker("✅", "✓", "+", Role.OK),
    ResultKind.NOT_DONE: ResultMarker("❌", "✗", "x", Role.ERROR),
    ResultKind.UNKNOWN: ResultMarker("⚠️", "!", "!", Role.WARN),
    ResultKind.WAITING: ResultMarker("\U0001f449", "○", "o", Role.ACCENT),
    ResultKind.IN_PROGRESS: ResultMarker("⏳", "…", "...", Role.MUTED),
    ResultKind.REMINDER: ResultMarker("⏰", "!", "!", Role.ACCENT),
    ResultKind.NEW_TASK: ResultMarker("\U0001f195", "○", "*", Role.ACCENT),
}


# The look-alike characters are what the table translates (hence the noqa).
_ASCII_FOR = str.maketrans(
    {"·": "-", "–": "-", "—": "-", "…": "...", "→": "->", "✓": "+", "✗": "x", "•": "*"}  # noqa: RUF001
)


def ascii_safe(text: str) -> str:
    """The separators and dashes of code-written result lines in their ASCII forms, for a console
    whose code page lacks them (the classic console). Characters only; no word is read."""
    return text.translate(_ASCII_FOR)


def result_glyph(profile: Profile, kind: ResultKind) -> str:
    marker = RESULT_MARKERS[kind]
    if profile.emoji:
        return marker.emoji
    return marker.unicode if profile.unicode else marker.ascii


@dataclass(frozen=True, slots=True)
class Flags:
    """The global command-line flags that change how output looks."""

    no_color: bool = False
    ascii: bool = False
    verbose: bool = False
    json: bool = False
    screen_reader: bool = False


class PrefsView(Protocol):
    """What `detect_profile` reads of the owner's saved preferences (`pa.cli.prefs.CliPrefs`
    satisfies it): a protocol, so this module imports nothing from the CLI."""

    @property
    def skin(self) -> str | None: ...

    @property
    def theme(self) -> str: ...

    @property
    def screen_reader(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Profile:
    color: bool  # palette colours
    styles: bool  # bold, dim, underline
    unicode: bool
    live: bool  # spinner and in-place lines
    legacy: bool  # Windows console without VT
    width: int
    compact: bool
    glyphs: Glyphs
    force: bool = False  # FORCE_COLOR on a stream that is not a terminal
    color_system: str = "standard"  # standard (16), 256 or truecolor
    polarity: str | None = None  # dark, light or None when unknown
    polarity_source: str = "unknown"  # setting, terminal, assumed or unknown
    skin: str = "ansi"  # the skin in use after the rules of v2 section 1.2
    emoji: bool = False  # the terminal draws the marker emoji
    screen_reader: bool = False
    decor: bool = False  # art, title strip, rules, gutter: a terminal, not a pipe or a reader


def _isatty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _encodes(stream: TextIO, glyphs: Glyphs) -> bool:
    """Can the stream's encoding carry every Unicode glyph? A cp437 or cp1252 console cannot."""
    encoding = getattr(stream, "encoding", None) or "ascii"
    sample = "".join(
        (
            glyphs.done,
            glyphs.failed,
            glyphs.todo,
            glyphs.skipped,
            glyphs.fix,
            glyphs.prompt,
            glyphs.mask,
            glyphs.sep,
            glyphs.ellipsis,
            glyphs.box.top_left,
            glyphs.box.top,
            glyphs.brand,
            glyphs.step_rule,
            glyphs.bar_rest,
            glyphs.record_bar,
            glyphs.pointer,
            glyphs.activity,
            glyphs.dot,
            glyphs.updown,
            glyphs.leftright,
        )
    )
    try:
        sample.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _columns(env: Mapping[str, str]) -> int:
    raw = env.get("COLUMNS", "")
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return shutil.get_terminal_size(fallback=(MAX_WIDTH, 24)).columns


_TRUECOLOR_TERMINALS = frozenset({"vscode", "iTerm.app", "WezTerm"})
_EMOJI_TERMINALS = frozenset({"vscode", "iTerm.app", "WezTerm"})


def _color_system(env: Mapping[str, str]) -> str:
    """The first match wins (v2 section 1.2)."""
    if (
        env.get("COLORTERM", "").lower() in {"truecolor", "24bit"}
        or env.get("WT_SESSION")
        or env.get("TERM_PROGRAM") in _TRUECOLOR_TERMINALS
    ):
        return "truecolor"
    if env.get("TERM", "").endswith("256color"):
        return "256"
    return "standard"


def _polarity(env: Mapping[str, str], prefs: PrefsView | None) -> tuple[str | None, str]:
    """Is the background dark or light? A setting, then `COLORFGBG`, then Windows Terminal's dark
    default. No escape sequence is sent to ask the terminal: the reply can leak into the input of
    a slow terminal (v2 section 1.2)."""
    setting = (env.get("JOHN_THEME") or (prefs.theme if prefs else "auto")).lower()
    if setting in POLARITIES:
        return setting, "setting"
    last = env.get("COLORFGBG", "").rsplit(";", 1)[-1]
    if last.isdigit():
        value = int(last)
        if value in {7, 15}:
            return "light", "terminal"
        if value <= 6 or value == 8:
            return "dark", "terminal"
    if env.get("WT_SESSION"):
        return "dark", "assumed"
    return None, "unknown"


def _draws_emoji(env: Mapping[str, str], platform: str) -> bool:
    """Windows Terminal, VS Code, iTerm2, WezTerm, or a non-Windows terminal in a UTF-8 locale."""
    if env.get("WT_SESSION") or env.get("TERM_PROGRAM") in _EMOJI_TERMINALS:
        return True
    if platform == "win32":
        return False
    locale = next((env[k] for k in ("LC_ALL", "LC_CTYPE", "LANG") if env.get(k)), "")
    return "utf-8" in locale.lower() or "utf8" in locale.lower()


def _skin(
    env: Mapping[str, str],
    prefs: PrefsView | None,
    *,
    color: bool,
    legacy: bool,
    screen_reader: bool,
    color_system: str,
    polarity: str | None,
) -> str:
    """The skin in use (v2 section 1.2): `mono` when there is no colour or a screen reader reads,
    `ansi` on the legacy console, on 16 colours and when the background is unknown, else the
    chosen one."""
    if not color or screen_reader:
        return "mono"
    chosen = (env.get("JOHN_SKIN") or (prefs.skin if prefs else None) or DEFAULT_SKIN).lower()
    if chosen not in SKIN_NAMES:
        chosen = DEFAULT_SKIN
    if chosen in {"mono", "ansi"}:
        return chosen
    if legacy or color_system == "standard" or polarity is None:
        return "ansi"
    return chosen


def _truthy(value: str | None) -> bool:
    return bool(value) and value != "0"


def detect_profile(
    stream: TextIO,
    env: Mapping[str, str],
    flags: Flags | None = None,
    *,
    platform: str = sys.platform,
    prefs: PrefsView | None = None,
) -> Profile:
    """What `stream` can take, decided once per run (spec section 6.1; the first match wins).

    Hyperlinks are off everywhere (no OSC 8): URLs are printed as text and never truncated.
    """
    flags = flags or Flags()
    tty = _isatty(stream)
    dumb = env.get("TERM") == "dumb"
    vt_hint = any(env.get(name) for name in ("WT_SESSION", "TERM_PROGRAM", "ConEmuANSI", "ANSICON"))
    legacy = platform == "win32" and not vt_hint and not env.get("TERM")
    force = bool(env.get("FORCE_COLOR"))

    color = not (flags.no_color or bool(env.get("NO_COLOR")) or dumb or (not tty and not force))
    styles = (tty or force) and not dumb and not legacy

    if flags.ascii or env.get("JOHN_ASCII"):
        unicode_ok = False
    elif env.get("JOHN_UNICODE"):
        unicode_ok = True
    else:
        unicode_ok = (
            tty
            and not dumb
            and not legacy
            and _encodes(stream, UNICODE)
            and (platform != "win32" or vt_hint)
        )
    live = tty and not dumb and not legacy

    width = min(_columns(env), MAX_WIDTH)
    if legacy:
        width -= 1  # writing the last column of the legacy console inserts a blank line
    width = max(width, MIN_WIDTH)

    screen_reader = (
        flags.screen_reader
        or _truthy(env.get("JOHN_SCREEN_READER"))
        or bool(prefs is not None and prefs.screen_reader)
    )
    color_system = _color_system(env)
    polarity, polarity_source = _polarity(env, prefs)
    skin = _skin(
        env,
        prefs,
        color=color,
        legacy=legacy,
        screen_reader=screen_reader,
        color_system=color_system,
        polarity=polarity,
    )
    return Profile(
        color=color,
        styles=styles,
        unicode=unicode_ok,
        live=live,
        legacy=legacy,
        width=width,
        compact=width < COMPACT_BELOW,
        glyphs=UNICODE if unicode_ok else ASCII,
        force=force and not tty,
        color_system=color_system,
        polarity=polarity,
        polarity_source=polarity_source,
        skin=skin,
        emoji=live and unicode_ok and not screen_reader and _draws_emoji(env, platform),
        screen_reader=screen_reader,
        decor=tty and not dumb and not screen_reader and not flags.json,
    )


def theme_for(profile: Profile) -> Theme:
    """Muted text is `dim` only where colour is on. Under `NO_COLOR` or a console without colour
    it is plain: dim is decoration, and a person who asked for no styling must still be able to
    read every line, which some terminals make faint to the point of unreadable."""
    return Theme({role.value: style for role, style in role_styles(profile).items()})


def _force_terminal(profile: Profile, emits_ansi: bool) -> bool | None:
    if profile.legacy:
        return None  # let Rich use the Win32 console API
    return emits_ansi


def _console_color_system(profile: Profile) -> Literal["standard", "256", "truecolor"]:
    if profile.color and not profile.legacy and profile.skin in {"ember", "harbor"}:
        return "truecolor" if profile.color_system == "truecolor" else "256"
    return "standard"


def build_console(profile: Profile, file: TextIO | None = None) -> Console:
    """A Rich console that treats every string as plain text (no markup, no highlighting, no
    emoji) and never wraps: the layout code in `render.py` fits lines to the width itself."""
    emits_ansi = profile.styles or profile.color
    return Console(
        file=file,
        theme=theme_for(profile),
        markup=False,
        highlight=False,
        emoji=False,
        soft_wrap=True,
        width=profile.width,
        legacy_windows=profile.legacy,
        # `no_color` strips the hues and keeps bold; muted text is plain then (`theme_for`).
        color_system=_console_color_system(profile) if emits_ansi else None,
        no_color=not profile.color,
        force_terminal=True
        if emits_ansi and not profile.legacy
        else (None if profile.live else False),
        # Spinners and in-place lines need an interactive console; only a live profile has one.
        force_interactive=profile.live,
    )


_PASTE = re.compile(r"\x1b\[\s*20[01]~")
_ANSI = re.compile(r"(\x1b\[[0-9;]*m)")


def readline_safe(prompt: str) -> str:
    """Wrap the escape sequences of a prompt in the markers `readline` needs (`\\001` and `\\002`)
    so line editing and history redraw keep the cursor in the right column."""
    return _ANSI.sub("\x01\\1\x02", prompt)


def strip_paste_markers(text: str) -> str:
    """Terminals in bracketed-paste mode wrap pasted text in markers; a token pasted from
    @BotFather would otherwise fail its shape check for a reason the owner cannot see."""
    return _PASTE.sub("", text)
