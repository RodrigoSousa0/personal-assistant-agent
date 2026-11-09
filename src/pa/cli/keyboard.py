"""When the session may use the keyboard layer, and how it is built (v2 section 5.1).

`interactive_ui` is the profile property of the design: prompt_toolkit can run when stdin and
stdout are terminals, the terminal is not `TERM=dumb`, no screen reader is in use and the library
imports. Menus are a second switch: `cli.json` (`menus`), `--no-menus` and `JOHN_MENUS=off` turn
them off for an owner who prefers typing, while the prompt, completion and history stay.

This module never imports prompt_toolkit at the top: `default_keyboard` imports `pa.cli.prompt` and
`pa.cli.picker` only when everything above allows it, and returns None when the import fails, so
the session falls back to `input()` and says nothing (v2 section 8.1). `john status`, pipes,
`--json` and every screen test never reach prompt_toolkit.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from pa.cli.theme import Profile
from pa.cli.uiports import Keyboard

__all__ = [
    "KeyboardFactory",
    "default_keyboard",
    "interactive_ui",
    "menus_enabled",
]

# (profile, menus_on, history_path) -> the keyboard layer, or None for today's input() session
KeyboardFactory = Callable[[Profile, bool, Path | None], Keyboard | None]
_OFF = frozenset({"off", "0", "no", "false"})


def interactive_ui(profile: Profile, *, stdin_tty: bool, env: Mapping[str, str]) -> bool:
    """Can a prompt and menus be drawn here? `Profile.decor` already means "stdout is a terminal,
    not `TERM=dumb`, not the screen-reader profile, not `--json`"; stdin must be one too."""
    return stdin_tty and profile.decor and not profile.screen_reader and env.get("TERM") != "dumb"


def menus_enabled(*, pref: bool, flag: bool, env: Mapping[str, str]) -> bool:
    """Menus are on unless `cli.json` says no, `--no-menus` is given or `JOHN_MENUS` is `off`."""
    if flag or not pref:
        return False
    return env.get("JOHN_MENUS", "").strip().lower() not in _OFF


def default_keyboard(
    profile: Profile, menus_on: bool, history_path: Path | None
) -> Keyboard | None:
    """The real prompt, key watcher and (when on) menus, or None when the prompt cannot be built
    here. The menus are a separate import: if only they fail, the prompt stays and the session
    uses numbered picks."""
    try:
        from pa.cli.prompt import KeyWatcher, PtPrompt, style_table

        prompt = PtPrompt(profile, history_path=history_path)
        stop = KeyWatcher()
        table = style_table(profile)
    except Exception:  # an import or a terminal fault: the typed session is the fallback
        return None
    menus = None
    if menus_on:
        try:
            from pa.cli.picker import PtMenus

            menus = PtMenus(profile.glyphs, table)
        except Exception:  # the prompt still works; lists become numbered picks
            menus = None
    return Keyboard(prompt, menus, stop)
