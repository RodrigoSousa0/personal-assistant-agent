"""The one visual system of the John AI command line: palette, glyphs, and what the terminal can do.

Every colour, glyph, box and width rule lives here and in `render.py`; screens name a `Role` or a
`Marker`, never a colour or a character (design spec P7, `docs/delivery/john-cli-design.md`
section 2). Only the 16 ANSI colour names are used, so a terminal theme maps them to colours it
already made legible on its own background.

`detect_profile` decides once per run what the output stream can take. Its colour gate follows
Hermes `hermes_cli/colors.py` (NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697,
MIT, see docs/upstream-reuse.md): `NO_COLOR`, `TERM=dumb` and a stream that is not a terminal switch
colour off. This module extends it with `FORCE_COLOR`, a glyph set that the stream's encoding can
carry, and the legacy Windows console, and it is the only place that reads those facts.
"""

from __future__ import annotations

import re
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TextIO

from rich import box
from rich.console import Console
from rich.theme import Theme

__all__ = [
    "ASCII",
    "MAX_WIDTH",
    "MIN_WIDTH",
    "UNICODE",
    "Flags",
    "Glyphs",
    "Profile",
    "Role",
    "build_console",
    "detect_profile",
    "readline_safe",
    "strip_paste_markers",
    "theme_for",
]

MAX_WIDTH = 80  # a wide terminal does not produce wider output
MIN_WIDTH = 40
COMPACT_BELOW = 72  # full layout is designed at 80, compact layout at 60


class Role(StrEnum):
    """Semantic style names. Coloured text is limited to markers, short state words, IDs,
    commands and the screen title, never a sentence of body text (P3)."""

    ACCENT = "john.accent"
    OK = "john.ok"
    WARN = "john.warn"
    ERROR = "john.error"
    MUTED = "john.muted"
    ID = "john.id"
    CMD = "john.cmd"
    LINK = "john.link"
    BOLD = "john.bold"


_STYLES: dict[Role, str] = {
    Role.ACCENT: "bold cyan",
    Role.OK: "green",
    Role.WARN: "yellow",
    Role.ERROR: "bold red",
    Role.MUTED: "dim",
    Role.ID: "cyan",
    Role.CMD: "bold",
    Role.LINK: "underline cyan",
    Role.BOLD: "bold",
}
THEME = Theme({role.value: style for role, style in _STYLES.items()})
# The legacy Windows console has no `dim`; `muted` falls back to the default style and the
# hierarchy holds through position, markers and words.
THEME_LEGACY = Theme(
    {role.value: ("none" if role is Role.MUTED else style) for role, style in _STYLES.items()}
)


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
)


@dataclass(frozen=True, slots=True)
class Flags:
    """The global command-line flags that change how output looks."""

    no_color: bool = False
    ascii: bool = False
    verbose: bool = False
    json: bool = False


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


def detect_profile(
    stream: TextIO,
    env: Mapping[str, str],
    flags: Flags | None = None,
    *,
    platform: str = sys.platform,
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
    )


def theme_for(profile: Profile) -> Theme:
    """Muted text is `dim` only where colour is on. Under `NO_COLOR` or a console without colour
    it is plain: dim is decoration, and a person who asked for no styling must still be able to
    read every line, which some terminals make faint to the point of unreadable."""
    return THEME_LEGACY if profile.legacy or not profile.color else THEME


def _force_terminal(profile: Profile, emits_ansi: bool) -> bool | None:
    if profile.legacy:
        return None  # let Rich use the Win32 console API
    return emits_ansi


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
        color_system="standard" if emits_ansi else None,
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
