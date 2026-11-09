"""D11.9c and D11.9d: when the session may use the keyboard layer (v2 section 5.1), and the
fallbacks.

The matrix: a terminal gets the prompt and menus; a pipe, `TERM=dumb`, a screen reader and a failed
import get today's `input()` session. `NO_COLOR` is a terminal without colour, not a fallback.
"""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

from pa.cli.keyboard import default_keyboard, interactive_ui, menus_enabled
from pa.cli.main import build_ui
from pa.cli.theme import Flags, Profile, detect_profile
from pa.cli.uiports import Keyboard


class Tty(io.StringIO):
    """A text stream that says it is a terminal (and can carry Unicode)."""

    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


def profile(env: dict[str, str], *, tty: bool = True, flags: Flags | None = None) -> Profile:
    stream = Tty() if tty else io.StringIO()
    return build_ui(stream, env, flags).profile


TERMINAL = {"WT_SESSION": "x", "COLUMNS": "100"}


def test_a_terminal_can_run_the_prompt() -> None:
    assert interactive_ui(profile(TERMINAL), stdin_tty=True, env=TERMINAL)


def test_no_terminal_on_stdin_is_the_typed_session() -> None:
    assert not interactive_ui(profile(TERMINAL), stdin_tty=False, env=TERMINAL)


def test_no_terminal_on_stdout_is_the_typed_session() -> None:
    assert not interactive_ui(profile(TERMINAL, tty=False), stdin_tty=True, env=TERMINAL)


def test_term_dumb_is_the_typed_session() -> None:
    env = {**TERMINAL, "TERM": "dumb"}
    assert not interactive_ui(profile(env), stdin_tty=True, env=env)


def test_a_screen_reader_is_the_typed_session_by_flag_and_by_environment() -> None:
    assert not interactive_ui(
        profile(TERMINAL, flags=Flags(screen_reader=True)), stdin_tty=True, env=TERMINAL
    )
    env = {**TERMINAL, "JOHN_SCREEN_READER": "1"}
    assert not interactive_ui(profile(env), stdin_tty=True, env=env)


def test_json_output_is_never_interactive() -> None:
    assert not interactive_ui(
        profile(TERMINAL, flags=Flags(json=True)), stdin_tty=True, env=TERMINAL
    )


def test_no_color_is_still_a_prompt_just_without_colour() -> None:
    env = {**TERMINAL, "NO_COLOR": "1"}
    prof = profile(env)
    assert interactive_ui(prof, stdin_tty=True, env=env)
    assert prof.skin == "mono" and not prof.color


def test_the_classic_console_still_gets_the_prompt() -> None:
    """prompt_toolkit speaks the Win32 console API (v2 section 5.1): `legacy` is not a fallback."""
    prof = detect_profile(Tty(), {"COLUMNS": "80"}, platform="win32")
    assert prof.legacy and not prof.unicode
    assert interactive_ui(prof, stdin_tty=True, env={})


# --- menus: three switches -----------------------------------------------------------------


def test_menus_are_on_by_default() -> None:
    assert menus_enabled(pref=True, flag=False, env={})


@pytest.mark.parametrize("value", ["off", "OFF", " off ", "0", "no", "false"])
def test_john_menus_off_turns_them_off(value: str) -> None:
    assert not menus_enabled(pref=True, flag=False, env={"JOHN_MENUS": value})


@pytest.mark.parametrize("value", ["on", "", "1", "yes"])
def test_other_values_of_john_menus_leave_them_on(value: str) -> None:
    assert menus_enabled(pref=True, flag=False, env={"JOHN_MENUS": value})


def test_the_flag_and_the_saved_preference_turn_them_off() -> None:
    assert not menus_enabled(pref=True, flag=True, env={})
    assert not menus_enabled(pref=False, flag=False, env={})


# --- the real factory ----------------------------------------------------------------------


def test_the_default_factory_builds_the_prompt_and_a_key_watcher(tmp_path: Path) -> None:
    keyboard = default_keyboard(profile(TERMINAL), False, tmp_path / "cli_history")
    assert isinstance(keyboard, Keyboard)
    assert keyboard.prompt is not None and keyboard.stop is not None


def test_with_menus_off_the_prompt_stays_and_the_menus_go(tmp_path: Path) -> None:
    keyboard = default_keyboard(profile(TERMINAL), False, None)
    assert keyboard is not None and keyboard.prompt is not None and keyboard.menus is None


def test_when_only_the_menus_cannot_be_imported_the_prompt_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pa.cli.picker", None)
    keyboard = default_keyboard(profile(TERMINAL), True, None)
    assert keyboard is not None and keyboard.prompt is not None and keyboard.menus is None


def test_when_prompt_toolkit_cannot_be_imported_the_factory_gives_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("pa.cli.prompt", "pa.cli.picker"):
        monkeypatch.setitem(sys.modules, name, None)  # `import` of a None entry raises ImportError
    assert default_keyboard(profile(TERMINAL), True, None) is None


def test_prompt_toolkit_is_not_imported_by_a_status_or_a_json_run() -> None:
    """Containment (v2 section 8.1): only an interactive session loads prompt_toolkit."""
    code = (
        "import io, sys\n"
        "from pa.cli.main import build_ui\n"
        "from pa.cli import keyboard, session, program, screens, render, theme, views\n"
        "build_ui(io.StringIO(), {'NO_COLOR': '1'})\n"
        "loaded = list(sys.modules)\n"
        "bad = [m for m in loaded if m == 'prompt_toolkit' or m.startswith('prompt_toolkit.')]\n"
        "assert not bad, bad[:3]\n"
        "assert 'pa.cli.prompt' not in sys.modules and 'pa.cli.picker' not in sys.modules\n"
        "print('clean')\n"
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0 and "clean" in done.stdout, done.stderr
