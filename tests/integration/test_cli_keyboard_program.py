"""D11.9c and D11.9d: `john` chooses the keyboard layer, and falls back to typing, end to end.

`pa.app.main` runs over the D6 synthetic world exactly as the entry tests do; the terminal is a
stream that says it is one, and the keyboard layer is a scripted factory that records what it was
asked for. What is proven: when the factory is asked at all (a terminal, not a pipe, not
`TERM=dumb`, not a screen reader), whether menus are on (`cli.json`, `--no-menus`, `JOHN_MENUS`),
that the session reads its lines from the prompt, that `/skin` writes `cli.json`, and that without
the layer the session is the `input()` session of before.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from pa import app
from pa.cli.program import ProgramSeams
from pa.cli.session import SessionServices
from pa.cli.theme import Profile
from pa.cli.uiports import Keyboard, PromptRelay
from tests.integration.d6_support import OWNER
from tests.integration.test_command_parity import Rig, build
from tests.keyboard_support import FakeMenus, FakePrompt, FakeStop

TERMINAL_ENV = {"WT_SESSION": "x", "COLUMNS": "100"}


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "home")
    yield made
    made.w.store.close()


class Tty(io.StringIO):
    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


class Factory:
    """A keyboard factory that records what it was asked for and hands out scripted parts."""

    def __init__(self, lines: list[str], *, menus: bool = True) -> None:
        self.calls: list[tuple[Profile, bool, Path | None]] = []
        self.prompt = FakePrompt(list(lines))
        self.menus = FakeMenus([])
        self._menus_on = menus

    def __call__(self, profile: Profile, menus_on: bool, history: Path | None) -> Keyboard:
        self.calls.append((profile, menus_on, history))
        return Keyboard(self.prompt, self.menus if menus_on else None, FakeStop())


def run_john(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    *argv: str,
    env: dict[str, str] | None = None,
    stdin_tty: bool = True,
    stdout_tty: bool = True,
    typed: tuple[str, ...] = (),
    factory: Factory | None = None,
    history: bool = False,
) -> tuple[int, str]:
    monkeypatch.chdir(rig.db.parent)
    monkeypatch.setenv("PA_DATA_DIR", str(rig.db.parent))
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out: io.StringIO = Tty() if stdout_tty else io.StringIO()
    script = list(typed)

    def read(prompt: str) -> str:
        if not script:
            raise EOFError
        return script.pop(0)

    seams = ProgramSeams(
        stdout=out,
        env={**TERMINAL_ENV, **(env or {})},
        read=read,
        stdin_tty=lambda: stdin_tty,
        secrets=cast(Any, rig.secrets),  # a fake keyring, typed `object` in the rig
        history=history,
        clock=rig.w.clock,
        keyboard=factory,
    )
    with contextlib.redirect_stdout(out):
        code = app.main(list(argv), prog="john", seams=seams)
    return code, out.getvalue()


# --- the session reads from the prompt -------------------------------------------------------


def test_on_a_terminal_the_session_runs_on_the_prompt_and_the_menus_are_on(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Factory(["/status", "/quit"])
    code, out = run_john(rig, monkeypatch, factory=factory)
    assert code == 0 and "Runtime" in out
    assert len(factory.calls) == 1
    profile, menus_on, _ = factory.calls[0]
    assert menus_on and profile.decor
    assert factory.prompt.lines == [] and factory.prompt.attached is not None
    assert "Tab" in out and "completes" in out  # the hint names the keys


def test_the_history_file_is_the_data_dir_cli_history_when_history_is_on(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Factory(["/quit"])
    run_john(rig, monkeypatch, factory=factory, history=True)
    assert factory.calls[0][2] == rig.db.parent / "cli_history"


# --- menus: three switches -------------------------------------------------------------------


def test_no_menus_flag_keeps_the_prompt_and_drops_the_menus(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Factory(["/quit"])
    run_john(rig, monkeypatch, "--no-menus", factory=factory)
    assert [c[1] for c in factory.calls] == [False]


def test_john_menus_off_drops_the_menus(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    factory = Factory(["/quit"])
    run_john(rig, monkeypatch, env={"JOHN_MENUS": "off"}, factory=factory)
    assert [c[1] for c in factory.calls] == [False]


def test_cli_json_menus_false_drops_the_menus(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    (rig.db.parent / "cli.json").write_text(
        json.dumps(
            {"schema": 1, "skin": None, "theme": "auto", "screen_reader": False, "menus": False}
        ),
        encoding="utf-8",
    )
    factory = Factory(["/quit"])
    run_john(rig, monkeypatch, factory=factory)
    assert [c[1] for c in factory.calls] == [False]


# --- fallbacks: the typed session --------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "argv", "env", "stdin_tty", "stdout_tty"),
    [
        ("no terminal on stdin", (), {}, False, True),
        ("no terminal on stdout", (), {}, True, False),
        ("TERM=dumb", (), {"TERM": "dumb"}, True, True),
        ("screen reader by flag", ("--screen-reader",), {}, True, True),
        ("screen reader by environment", (), {"JOHN_SCREEN_READER": "1"}, True, True),
    ],
)
def test_fallbacks_never_ask_for_the_keyboard_layer_and_type_instead(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    argv: tuple[str, ...],
    env: dict[str, str],
    stdin_tty: bool,
    stdout_tty: bool,
) -> None:
    factory = Factory(["/should-not-be-read"])
    code, out = run_john(
        rig,
        monkeypatch,
        *argv,
        env=env,
        stdin_tty=stdin_tty,
        stdout_tty=stdout_tty,
        typed=("/status", "/quit"),
        factory=factory,
    )
    assert code == 0 and "Runtime" in out, label
    assert factory.calls == [] and factory.prompt.lines == ["/should-not-be-read"]


def test_no_color_is_a_terminal_without_colour_not_a_fallback(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Factory(["/quit"])
    run_john(rig, monkeypatch, env={"NO_COLOR": "1"}, factory=factory)
    assert len(factory.calls) == 1 and not factory.calls[0][0].color


def test_when_the_import_fails_the_session_runs_on_input_and_says_nothing(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("pa.cli.prompt", "pa.cli.picker"):
        monkeypatch.setitem(sys.modules, name, None)  # `import` of a None entry raises ImportError
    code, out = run_john(rig, monkeypatch, typed=("/status", "/quit"))
    assert code == 0 and "Runtime" in out
    assert "prompt_toolkit" not in out and "Traceback" not in out
    plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
    assert "Type /help for commands, /quit to leave." in plain  # the v1 hint, not the keys one


# --- /skin and /theme inside the session -------------------------------------------------------


def test_skin_in_the_session_writes_cli_json_and_restyles_the_prompt(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Factory(["/skin harbor", "/theme dark", "/quit"])
    code, out = run_john(rig, monkeypatch, factory=factory)
    assert code == 0
    saved = json.loads((rig.db.parent / "cli.json").read_text(encoding="utf-8"))
    assert saved["skin"] == "harbor" and saved["theme"] == "dark"
    assert len(factory.prompt.restyled) == 2 and len(factory.menus.restyled) == 2
    assert factory.prompt.restyled[-1].skin == "harbor"
    assert "Skin set to" in out


def test_the_relay_is_installed_so_a_calendar_confirmation_can_become_a_card(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ask path is built with the relay, and the session installs its card while it runs."""
    from pa.cli import program

    seen: list[PromptRelay | None] = []
    original = program.run_session

    def spy(services: SessionServices, *args: Any, **kwargs: Any) -> int:
        seen.append(services.relay)
        return original(services, *args, **kwargs)

    monkeypatch.setattr(program, "run_session", spy)
    run_john(rig, monkeypatch, factory=Factory(["/quit"]))
    # the session removes its card when it ends
    assert len(seen) == 1 and seen[0] is not None and seen[0].card is None
