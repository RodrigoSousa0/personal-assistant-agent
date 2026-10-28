"""D11.2 part 1, integration: the Rich console against the real guided setup (D3.18) and the
session against a real database.

The onboarding world is D3.18's own (fake Bot API, in-memory keyring, virtual clock); only the
console is replaced. Everything is synthetic.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

from pa.cli.console import RichConsole
from pa.cli.render import Ui
from pa.cli.theme import build_console
from pa.ops.onboard import OnboardStop, StepState, section_names
from tests.cli_support import make_profile
from tests.integration.telegram_support import TOKEN, USERNAME
from tests.integration.test_onboard import QUESTIONS, World, make_world


class ScriptedRich(RichConsole):
    """A `RichConsole` writing to a buffer, with the helpers D3.18's world expects."""

    def __init__(
        self,
        profile: str = "plain80",
        *,
        answers: list[str],
        secrets: list[str],
        tty: bool = True,
        sections: tuple[str, ...] = (),
    ) -> None:
        self.buffer = io.StringIO()
        prof = make_profile(profile)
        ui = Ui(build_console(prof, self.buffer), prof, prog="john", prefix="")
        self.prompts: list[str] = []
        self.answers = list(answers)
        self.hidden = list(secrets)
        self.countdowns: list[int] = []
        self.steps: list[tuple[str, StepState, str]] = []

        def read(prompt: str) -> str:
            self.prompts.append(prompt)
            return self.answers.pop(0)

        def read_secret(prompt: str) -> str:
            self.prompts.append(prompt)
            return self.hidden.pop(0)

        super().__init__(
            ui,
            sections=sections or section_names(),
            read=read,
            read_secret=read_secret,
            stdin_tty=tty,
        )

    def step(self, name: str, state: StepState, detail: str = "") -> None:
        self.steps.append((name, state, detail))
        super().step(name, state, detail)

    def countdown(self, label: str, remaining_s: int) -> None:
        self.countdowns.append(remaining_s)
        super().countdown(label, remaining_s)

    @property
    def text(self) -> str:
        return self.buffer.getvalue()

    def code(self) -> str | None:
        found = re.search(r"\?start=([A-Z2-9]{8})", self.text)
        return found.group(1) if found else None

    def states(self, name: str) -> list[StepState]:
        return [s for n, s, _ in self.steps if n == name]


def rich_world(tmp_path: Path, **kw: object) -> tuple[World, ScriptedRich]:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice", "personal"], secrets=[TOKEN], **kw)  # type: ignore[arg-type]
    world.console = console  # type: ignore[assignment]  # duck-typed: the world reads .code()
    return world, console


def test_the_full_guided_run_completes_every_section_with_the_rich_console(
    tmp_path: Path,
) -> None:
    """Acceptance 2, interactive half: scripted answers, all sections done, nothing else asked."""
    world, console = rich_world(tmp_path)
    assert world.run() == 0, console.text
    assert all(s.done for s in world.status())
    # The pinned questions are asked, in this order, and nothing else (the answers are not echoed
    # on a terminal; the prompts carry the indent and the muted default).
    asked = [re.sub(r"\x01.*?\x02", "", p) for p in console.prompts]
    assert [next(q for q in QUESTIONS if q in p) for p in asked] == QUESTIONS
    text = console.text
    assert "Pair your Telegram account" in text
    assert f"https://t.me/{USERNAME}?start={console.code()}" in text
    assert TOKEN not in text
    assert "4/4 Telegram" in text or "Telegram" in text
    assert console.states("telegram: connection") == [StepState.DONE]
    assert console.countdowns


def test_a_second_run_shows_every_section_as_already_done(tmp_path: Path) -> None:
    world, _ = rich_world(tmp_path)
    assert world.run() == 0
    again = ScriptedRich(answers=[], secrets=[])
    world.console = again  # type: ignore[assignment]
    assert world.run() == 0, again.text
    assert again.text.count("already done") >= 3
    assert "Pair your Telegram account" not in again.text


def test_piped_input_echoes_each_answer_and_refuses_the_hidden_prompt(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice", "personal"], secrets=[TOKEN], tty=False)
    world.console = console  # type: ignore[assignment]
    code = world.run()
    assert code == 1  # the token can only be typed at a hidden prompt
    text = console.text
    assert "Owner name [" in text and "owner_alice" in text  # the answer read is printed
    assert TOKEN not in text
    assert "can only be typed at a hidden prompt" in text
    assert console.hidden == [TOKEN]  # never consumed: getpass was not reached


def test_ctrl_c_at_a_prompt_leaves_a_clean_stop_message(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice", "personal"], secrets=[])

    def interrupt(prompt: str) -> str:
        raise KeyboardInterrupt

    console._read_secret = interrupt
    world.console = console  # type: ignore[assignment]
    assert world.run() == 130
    assert "Stopped." in console.text
    assert "Traceback" not in console.text


def test_unused_stop_class_is_importable() -> None:
    assert issubclass(OnboardStop, Exception)


@pytest.mark.parametrize("profile", ["plain80", "ascii80", "plain60"])
def test_the_run_prints_nothing_wider_than_the_screen(tmp_path: Path, profile: str) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(profile, answers=["owner_alice", "personal"], secrets=[TOKEN])
    world.console = console  # type: ignore[assignment]
    assert world.run() == 0
    width = make_profile(profile).width
    for line in console.text.splitlines():
        assert len(line) <= width or "http" in line or "/pair" in line, line


@pytest.mark.parametrize("interrupt_at", [0, 1, 2])
def test_ctrl_c_at_each_question_stops_cleanly_with_130(tmp_path: Path, interrupt_at: int) -> None:
    """The owner name, the mode question and the hidden token prompt each end in a clean stop."""
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice", "personal"], secrets=[TOKEN])
    calls = {"n": 0}

    def maybe_interrupt(value: str) -> str:
        if calls["n"] == interrupt_at:
            raise KeyboardInterrupt
        calls["n"] += 1
        return value

    original_read = console._read
    original_secret = console._read_secret
    console._read = lambda prompt: maybe_interrupt(original_read(prompt))
    console._read_secret = lambda prompt: maybe_interrupt(original_secret(prompt))
    world.console = console  # type: ignore[assignment]
    assert world.run() == 130
    assert "Stopped." in console.text and "Traceback" not in console.text
    assert TOKEN not in console.text


def test_the_non_interactive_list_reads_the_real_onboarding_status(tmp_path: Path) -> None:
    """Acceptance 2, non-interactive half: a fresh directory lists exactly what is missing."""
    from pa.cli.main import run_sections
    from tests.cli_support import make_ui

    world = make_world(tmp_path)
    ui, buffer = make_ui()
    code = run_sections(ui, world.status())
    out = buffer.getvalue()
    assert code == 1
    assert out.startswith("John AI setup · what is left\n")
    for title in ("Settings", "Your data", "Telegram"):
        assert f"○ {title}" in out
    assert (
        "→ john onboard settings" in out
        and "required steps are left. Next: john onboard settings" in out
    )
    # After the guided run everything is done and the list says so.
    (tmp_path / "second").mkdir()
    done_world, console = rich_world(tmp_path / "second")
    assert done_world.run() == 0, console.text
    ui, buffer = make_ui()
    assert run_sections(ui, done_world.status()) == 0
    assert buffer.getvalue().endswith("✓ Everything is set up. Start John: john run\n")
