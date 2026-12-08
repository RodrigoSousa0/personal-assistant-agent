"""`john skin`, `john theme` and the "This terminal" group of `john doctor` (D11.9a).

The owner picks a skin and says whether the background is dark or light; both are saved in
`cli.json` (`pa.cli.prefs`). The group in the doctor tells them which skin and which symbol tier
they got and how to change it. It is informational: its rows are done or attention, never
failed, so it never changes the exit code, and every attention row names the command that fixes
it (P1).

Words here are English screen copy (D11.7); nothing is read from the owner's text to decide a
look, only the four skin names and three theme words, compared exactly.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pa.cli.prefs import THEMES, CliPrefs, PrefsLoad, save_prefs
from pa.cli.render import Marker, Ui, safe_text, t
from pa.cli.theme import DEFAULT_SKIN, SKIN_NAMES, Profile, Role

__all__ = [
    "TerminalRow",
    "build_terminal_rows",
    "draw_terminal_group",
    "prompt_toolkit_version",
    "run_skin",
    "run_theme",
]

_SKIN_WORDS = {
    "ember": "gold and amber with a rose highlight",
    "harbor": "teal and sea tones with a coral highlight",
    "ansi": "your terminal's own 16 colours",
    "mono": "no colour: bold and underline only",
}
_THEME_WORDS = {
    "dark": "a dark background",
    "light": "a light background",
    "auto": "John AI works it out from the terminal",
}


@dataclass(frozen=True, slots=True)
class TerminalRow:
    marker: Marker
    label: str
    detail: str
    fix: tuple[str, ...] = ()


def prompt_toolkit_version() -> str | None:
    """The installed prompt_toolkit, or None, from the package metadata: nothing is imported."""
    try:
        return importlib.metadata.version("prompt_toolkit")
    except importlib.metadata.PackageNotFoundError:
        return None


def _colours(profile: Profile) -> str:
    if not profile.color:
        return "no colour: the mono skin"
    if profile.legacy:
        return "classic console: the ansi skin, 16 colours"
    if profile.skin in {"ember", "harbor"}:
        system = "true colour" if profile.color_system == "truecolor" else "256 colours"
        return f"{system}, {profile.skin} skin"
    if profile.skin == "mono":
        return "the mono skin, as you chose"
    if profile.color_system == "standard":
        return "16 colours: the ansi skin follows your terminal's theme"
    return "the ansi skin"


def _background(profile: Profile) -> TerminalRow | None:
    """Only a terminal that could show a named skin has a background worth asking about."""
    if not profile.color or profile.legacy or profile.screen_reader:
        return None
    if profile.color_system == "standard" and profile.polarity is None:
        return None
    label, polarity = "Background", profile.polarity
    if polarity is None:
        return TerminalRow(
            Marker.ATTENTION,
            label,
            "not known, so the ansi skin is used",
            ("Tell John AI: `john theme dark` or `john theme light`",),
        )
    source = {"setting": "set by you", "terminal": "from COLORFGBG"}.get(profile.polarity_source)
    if source is not None:
        return TerminalRow(Marker.DONE, label, f"{polarity} ({source})")
    return TerminalRow(
        Marker.ATTENTION,
        label,
        f"assumed {polarity} (Windows Terminal)",
        (
            f"If your background is {'light' if polarity == 'dark' else 'dark'}: "
            f"`john theme {'light' if polarity == 'dark' else 'dark'}`",
        ),
    )


def build_terminal_rows(
    profile: Profile, *, prefs_problem: str | None = None, keyboard: str | None = None
) -> tuple[TerminalRow, ...]:
    """The rows of "This terminal": what the screens drew with, and how to change it."""
    rows = [TerminalRow(Marker.DONE, "Colours", _colours(profile))]
    background = _background(profile)
    if background is not None:
        rows.append(background)
    if profile.emoji:
        symbols = "Unicode and emoji"
    elif profile.unicode:
        symbols = "Unicode"
    elif profile.legacy:
        symbols = "ASCII only (classic console): Windows Terminal draws more"
    else:
        symbols = "ASCII only"
    rows.append(TerminalRow(Marker.DONE, "Symbols", symbols))
    version = prompt_toolkit_version() if keyboard is None else None
    if keyboard is None:
        keyboard = (
            f"menus, completion and history (prompt_toolkit {version})"
            if version
            else "typed commands only (no prompt_toolkit)"
        )
    rows.append(TerminalRow(Marker.DONE, "Keyboard", keyboard))
    if profile.screen_reader:
        rows.append(
            TerminalRow(Marker.DONE, "Screen reader", "on: no art, no animation, numbered menus")
        )
    if prefs_problem is not None:
        rows.append(
            TerminalRow(
                Marker.ATTENTION,
                "Preferences",
                "cli.json could not be used: the defaults are in use",
                ("`john skin ember` writes a new one",),
            )
        )
    return tuple(rows)


def draw_terminal_group(
    ui: Ui, rows: Sequence[TerminalRow], *, label_width: int | None = None
) -> None:
    """The rows of "This terminal". `label_width` lines them up with the screen they end."""
    ui.heading("This terminal")
    width = max(max((len(row.label) for row in rows), default=0) + 1, label_width or 0)
    for row in rows:
        ui.row(
            row.marker,
            row.label,
            row.detail,
            fix=[ui.fix_copy(line) for line in row.fix],
            label_width=width,
        )


# --- john skin, john theme --------------------------------------------------------------------


def _saved(ui: Ui, data_dir: Path, prefs: CliPrefs, what: str, value: str, *, label: str) -> bool:
    try:
        save_prefs(data_dir, prefs)
    except OSError:
        ui.error(
            f"The {what} was not saved.",
            "John AI could not write its data folder.",
            ui.fix_copy("Run `john doctor` to check the data folder."),
        )
        return False
    ui.note(Marker.DONE, f"{label} set to ", (value, Role.ID), ".")
    return True


def _skin_caveat(ui: Ui, name: str, env: Mapping[str, str]) -> None:
    """Say why the terminal still shows another skin, with the command that changes it."""
    profile = ui.profile
    if env.get("JOHN_SKIN"):
        ui.note(Marker.ATTENTION, "JOHN_SKIN is set in this terminal and overrides the saved skin.")
        ui.fix(ui.fix_copy("Unset JOHN_SKIN to use the saved skin"), indent=2)
    elif not profile.color:
        # NO_COLOR or --no-color: every skin falls back to mono, whatever the terminal can show.
        ui.note(Marker.ATTENTION, "Colour is turned off here (NO_COLOR or --no-color).")
        ui.fix(ui.fix_copy("Unset NO_COLOR to see the chosen skin"), indent=2)
    elif name in {"ember", "harbor"} and (profile.legacy or profile.color_system == "standard"):
        ui.note(Marker.ATTENTION, "This terminal has 16 colours, so it shows the ansi skin.")
        ui.fix(
            ui.fix_copy("A terminal with 256 colours, such as Windows Terminal, shows it"), indent=2
        )
    elif name in {"ember", "harbor"} and profile.polarity is None and profile.color:
        ui.note(
            Marker.ATTENTION, "The background is not known, so this terminal shows the ansi skin."
        )
        ui.fix(ui.fix_copy("Say which it is: `john theme dark` or `john theme light`"), indent=2)


def run_skin(
    ui: Ui, data_dir: Path, name: str | None, *, loaded: PrefsLoad, env: Mapping[str, str]
) -> int:
    """`john skin [name]`: list the skins, or save one. 0 when it worked, 1 when the name is
    unknown or the file could not be written."""
    if name is None:
        chosen = loaded.prefs.skin or DEFAULT_SKIN
        ui.heading("Skins")
        for skin in SKIN_NAMES:
            on = skin == chosen
            ui.row(
                Marker.DONE if on else Marker.TODO_OPTIONAL,
                t((skin, Role.ID)),
                _SKIN_WORDS[skin] + (", chosen" if on else ""),
                label_width=8,
            )
        if ui.profile.skin != chosen:
            ui.note(Marker.ATTENTION, "This terminal shows ", (ui.profile.skin, Role.ID), ".")
            _skin_caveat(ui, chosen, env)
        ui.fix(ui.fix_copy("`john skin <name>` changes it, `john theme` sets the background"))
        return 0
    wanted = safe_text(name).lower()
    if wanted not in SKIN_NAMES:
        ui.error(
            f"There is no skin called {safe_text(name)[:20]}.",
            None,
            ui.fix_copy("`john skin` lists the four skins"),
        )
        return 1
    if not _saved(ui, data_dir, replace(loaded.prefs, skin=wanted), "skin", wanted, label="Skin"):
        return 1
    _skin_caveat(ui, wanted, env)
    return 0


def run_theme(
    ui: Ui, data_dir: Path, mode: str | None, *, loaded: PrefsLoad, env: Mapping[str, str]
) -> int:
    """`john theme [dark|light|auto]`: show the setting, or save it."""
    if mode is None:
        setting = loaded.prefs.theme
        ui.heading("Background")
        shown = ui.profile.polarity or "not known"
        ui.row(
            Marker.DONE,
            t((setting, Role.ID)),
            f"{_THEME_WORDS[setting]}; in use: {shown}",
            label_width=6,
        )
        ui.fix(ui.fix_copy("`john theme dark`, `john theme light` or `john theme auto` changes it"))
        return 0
    wanted = safe_text(mode).lower()
    if wanted not in THEMES:
        ui.error(
            f"The background can be dark, light or auto, not {safe_text(mode)[:20]}.",
            None,
            ui.fix_copy("`john theme dark`, `john theme light` or `john theme auto`"),
        )
        return 1
    if not _saved(
        ui, data_dir, replace(loaded.prefs, theme=wanted), "background", wanted, label="Background"
    ):
        return 1
    if env.get("JOHN_THEME"):
        ui.note(Marker.ATTENTION, "JOHN_THEME is set in this terminal and overrides the saved one.")
        ui.fix(ui.fix_copy("Unset JOHN_THEME to use the saved background"), indent=2)
    return 0
