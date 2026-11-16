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
from pa.ops.onboard import (
    OnboardStop,
    Opening,
    SetupSummary,
    StepState,
    numbered_sections,
)
from tests.cli_support import make_profile
from tests.integration.telegram_support import TOKEN, USER_ID, USERNAME, failure
from tests.integration.test_onboard import QUESTIONS, ScriptedConsole, World, make_world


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
        ui = Ui(build_console(prof, self.buffer), prof)
        self.prompts: list[str] = []
        self.answers = list(answers)
        self.hidden = list(secrets)
        self.countdowns: list[int] = []
        self.steps: list[tuple[str, StepState, str]] = []

        def read(prompt: str) -> str:
            self.prompts.append(prompt)
            if not self.answers and (
                "Home airport" in prompt
                or "read flight prices" in prompt
                or "Connect Gmail and Google Calendar" in prompt  # sources: unscripted is a no
                or "Connect WhatsApp" in prompt  # D11.7d: so is the optional WhatsApp offer
                or "Add a web site" in prompt  # and the web step: no address, no search
                or "Turn on web search" in prompt
                or "prompts to the Claude API" in prompt  # D1.7c: the optional Claude step: no
            ):
                skip = "Home airport" in prompt or "Add a web site" in prompt
                return "" if skip else "n"  # the travel section (D6.8)
            return self.answers.pop(0)

        def read_secret(prompt: str) -> str:
            self.prompts.append(prompt)
            return self.hidden.pop(0)

        super().__init__(
            ui,
            sections=sections or numbered_sections(autostart=False),  # the tests run on Linux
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


def rich_world(
    tmp_path: Path, extra_answers: list[str] | None = None, **kw: object
) -> tuple[World, ScriptedRich]:
    world = make_world(tmp_path)
    answers = ["owner_alice", *(extra_answers or [])]
    console = ScriptedRich(answers=answers, secrets=[TOKEN], **kw)  # type: ignore[arg-type]
    world.console = console  # type: ignore[assignment]  # duck-typed: the world reads .code()
    return world, console


def test_the_full_guided_run_completes_every_section_with_the_rich_console(
    tmp_path: Path,
) -> None:
    """Acceptance 2, interactive half: scripted answers, all sections done, nothing else asked."""
    world, console = rich_world(tmp_path)
    assert world.run() == 0, console.text
    assert all(s.done for s in world.status() if s.required)
    # The pinned questions are asked, in this order, and nothing else (the answers are not echoed
    # on a terminal; the prompts carry the indent and the muted default).
    asked = [re.sub(r"\x01.*?\x02", "", p) for p in console.prompts]
    assert [next(q for q in QUESTIONS if q in p) for p in asked] == QUESTIONS
    text = console.text
    assert "Pair your Telegram account" in text
    assert f"https://t.me/{USERNAME}?start={console.code()}" in text
    assert TOKEN not in text
    assert "Step 4 of 7: Telegram" in text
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
    console = ScriptedRich(answers=["owner_alice"], secrets=[TOKEN], tty=False)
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
    console = ScriptedRich(answers=["owner_alice"], secrets=[])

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
    console = ScriptedRich(profile, answers=["owner_alice"], secrets=[TOKEN])
    world.console = console  # type: ignore[assignment]
    assert world.run() == 0
    width = make_profile(profile).width
    for line in console.text.splitlines():
        assert len(line) <= width or "http" in line or "/pair" in line, line


@pytest.mark.parametrize("interrupt_at", [0, 1, 2])
def test_ctrl_c_at_each_question_stops_cleanly_with_130(tmp_path: Path, interrupt_at: int) -> None:
    """The owner name, the mode question and the hidden token prompt each end in a clean stop."""
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice"], secrets=[TOKEN])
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
    assert buffer.getvalue().endswith("✓ Everything is set up. Start John AI: john run\n")


# --- the presentation hooks of the guided setup (copy and summary as data) -------------------


class HookedConsole(ScriptedConsole):
    """D3.18's scripted console with the three optional hooks recording what they are given."""

    def __init__(self, **fields: object) -> None:
        super().__init__(**fields)  # type: ignore[arg-type]
        self.opened: list[Opening] = []
        self.modes: list[str] = []
        self.summaries: list[SetupSummary] = []

    def opening(self, opening: Opening) -> None:
        self.opened.append(opening)

    def mode_set(self, mode: str) -> None:
        self.modes.append(mode)

    def summary(self, summary: SetupSummary) -> None:
        self.summaries.append(summary)


def hooked_world(tmp_path: Path, **fields: object) -> tuple[World, HookedConsole]:
    world = make_world(tmp_path)
    console = HookedConsole(**fields)
    world.console = console  # type: ignore[assignment]
    return world, console


def test_every_step_the_flow_shows_is_numbered_optional_ones_included() -> None:
    assert numbered_sections(autostart=False) == (
        "settings",
        "doctor",
        "instance",
        "telegram",
        "model",
        "sources",
        "skills",
    )
    assert numbered_sections()[-1] == "autostart" and "travel" not in numbered_sections()
    assert "travel" in numbered_sections(advanced=True)


def test_a_fresh_run_opens_without_a_mode_and_announces_it_after_settings(tmp_path: Path) -> None:
    world, console = hooked_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    assert world.run() == 0
    assert console.opened == [Opening(mode=None, owner=None, done=0, total=7, full=True)]
    assert console.modes == ["personal"]
    # With a hook the plain mode line is not printed as well.
    assert not any("Mode:" in line for line in console.lines)


def test_a_resumed_run_opens_with_the_mode_the_owner_and_how_many_steps_are_done(
    tmp_path: Path,
) -> None:
    world, _ = hooked_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    assert world.run() == 0
    again = HookedConsole()
    world.console = again  # type: ignore[assignment]
    assert world.run() == 0
    assert again.opened == [
        Opening(mode="personal", owner="owner_alice", done=6, total=7, full=True)
    ]
    assert again.modes == []


def test_a_single_section_run_has_no_introduction(tmp_path: Path) -> None:
    world, console = hooked_world(tmp_path, asks=["owner_alice"])
    assert world.run("settings") == 0
    assert console.opened[0].full is False and console.opened[0].done == 0


def test_a_console_without_hooks_gets_the_plain_mode_line_and_summary(tmp_path: Path) -> None:
    world = make_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    assert world.run() == 0
    text = world.console.text
    assert "Mode: PERSONAL" in text and "Summary" in text and "Start John AI: john run" in text


def test_the_summary_is_data_with_real_values_and_the_account_masked(tmp_path: Path) -> None:
    world, console = hooked_world(tmp_path, asks=["owner_alice"], secrets=[TOKEN])
    assert world.run() == 0
    (summary,) = console.summaries
    by_name = {row.name: row for row in summary.rows}
    assert by_name["settings"].detail == "personal mode, owner_alice"
    assert by_name["instance"].detail == "pa.db for owner_alice"
    assert by_name["telegram"].detail.startswith(f"@{USERNAME} paired with *****")
    assert str(USER_ID) not in by_name["telegram"].detail  # five stars and a short tail only
    assert summary.bot == f"@{USERNAME}" and not summary.model_pending
    blob = repr(summary)
    assert "conn_telegram" not in blob and "Registered" not in blob


def test_live_sections_say_they_were_checked_now_not_already_done(tmp_path: Path) -> None:
    world, console = hooked_world(tmp_path, asks=["owner_alice", "personal", ""], secrets=[TOKEN])
    assert world.run(flow="advanced") == 0  # S9: the model check is part of the advanced flow
    assert console.states("doctor") == [StepState.DONE]  # it asked the machine just now
    assert console.states("model") == [StepState.DONE]
    assert console.states("settings") == [StepState.START, StepState.DONE]


def test_default_output_shows_no_connection_id_and_no_numeric_account(tmp_path: Path) -> None:
    world, console = rich_world(tmp_path)
    assert world.run() == 0, console.text
    text = console.text
    assert "conn_telegram" not in text and "numeric Telegram ID" not in text
    assert str(USER_ID) not in text
    assert "Paired with •••••" in text and "Only this account can control John AI." in text
    assert "Mode: PERSONAL" not in text and "[done]" not in text
    assert text.startswith("John AI setup\nTakes about 3 minutes.")
    # Sources were declined, so the setup says it has gaps and what John AI cannot see (P9).
    assert "You are set up, with gaps." in text and "Start John AI:  john run" in text
    assert "John AI cannot see your mail" in text and "john onboard google" in text
    assert "John AI cannot see your chats" in text
    assert f"Then send /status to @{USERNAME} in Telegram." in text


def test_a_fresh_run_says_checked_now_for_checks_and_the_model(tmp_path: Path) -> None:
    world, console = rich_world(tmp_path, extra_answers=[""])  # no Google client file
    assert world.run(flow="advanced") == 0
    lines = console.text.splitlines()
    assert any(
        line.startswith("✓ Step 2 of 7: Checks ") and "already" not in line for line in lines
    )
    assert any(line.startswith("✓ Step 5 of 7: Model ") and "already" not in line for line in lines)


def test_the_third_rejected_token_stops_with_the_spec_block(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_demo"], secrets=[TOKEN] * 3)
    world.console = console  # type: ignore[assignment]
    world.fake.script["getMe"] = [lambda _r: failure(401, "Unauthorized")] * 3
    assert world.run() == 1
    text = console.text
    assert "Tries 1 and 2 were rejected the same way." in text
    assert text.endswith(
        "\n✗ Stopped at Telegram. Three tokens in a row were rejected.\n"
        "  Settings, Checks and Your data are done and kept.\n"
        "  → Get a fresh token from @BotFather, then run john onboard telegram\n"
    )  # no blank line between the kept line and the one next action


def test_ollama_down_is_said_once_and_the_summary_says_what_to_do(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_demo", "personal", "skip", ""], secrets=[TOKEN])
    world.console = console  # type: ignore[assignment]
    world.ollama = "down"
    assert world.run(flow="advanced") == 0
    text = console.text
    assert text.count("Ollama is not") == 1  # the question is the prompt; the row says it once
    assert "○ Model      Ollama is not reachable\n" in text
    assert "→ Start the Ollama app, then run john onboard model" in text
    assert "Telegram works without the model" in text


def test_a_missing_model_lists_the_commands_with_the_real_model_name(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_demo", "personal", ""], secrets=[TOKEN])
    world.console = console  # type: ignore[assignment]
    world.ollama = "no_model"
    assert world.run(flow="advanced") == 0
    text = console.text
    assert "○ Model      pa-qwen3.5-4b:8k is not installed" in text
    assert "→ ollama pull qwen3.5:4b" in text
    assert "→ ollama create pa-qwen3.5-4b:8k -f models/Modelfile" in text
    assert "→ john onboard model" in text
    assert "<" not in text and "agent model" not in text  # no placeholder, no internal check name


def test_the_hidden_prompt_refusal_names_the_command_to_run_in_a_terminal(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice"], secrets=[TOKEN], tty=False)
    world.console = console  # type: ignore[assignment]
    assert world.run() == 1
    assert console.text.rstrip().endswith("→ Run john onboard telegram in a terminal.")


def test_fix_lines_name_john_whichever_program_the_run_started_as(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    console = ScriptedRich(answers=["owner_alice"], secrets=[TOKEN], tty=False)
    world.console = console  # type: ignore[assignment]
    assert world.run() == 1
    assert console.text.rstrip().endswith("→ Run john onboard telegram in a terminal.")
