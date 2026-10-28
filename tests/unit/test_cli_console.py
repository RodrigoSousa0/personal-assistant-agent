"""`RichConsole`, driven with the exact call sequences of the guided setup (design spec 4b, 5.1,
5.3, 5.4). The real setup runs against it in `tests/integration/test_john_cli.py`.
"""

# ruff: noqa: RUF001 - the en dash is the design spec's "skipped" marker, asserted as drawn
from __future__ import annotations

import pytest
from tests.cli_support import assert_snapshot, make_ui

from pa.cli.console import RichConsole
from pa.cli.render import Ui
from pa.ops.onboard import OnboardStop, StepState

SECTIONS = ("settings", "doctor", "instance", "telegram", "model", "next")


class Terminal:
    """Scripted input; records what each prompt looked like."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.hidden: list[str] = []

    def read(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)

    def read_secret(self, prompt: str) -> str:
        self.hidden.append(prompt)
        return self.answers.pop(0)


def console(profile: str = "plain80", *answers: str, tty: bool = True, sections=SECTIONS):  # type: ignore[no-untyped-def]
    ui, buffer = make_ui(profile)
    terminal = Terminal(*answers)
    rich_console = RichConsole(
        ui,
        sections=sections,
        read=terminal.read,
        read_secret=terminal.read_secret,
        stdin_tty=tty,
    )
    return rich_console, buffer, terminal


def test_a_section_with_one_result_is_one_line_and_a_resumed_one_says_already_done() -> None:
    c, buffer, _ = console()
    c.step("doctor", StepState.START, "Environment checks")
    c.step("doctor: python", StepState.DONE, "3.12.13")
    c.step("doctor: sqlite", StepState.DONE, "3.53.1")
    c.step("doctor", StepState.DONE, "environment and storage checks pass")
    c.step("settings", StepState.ALREADY, "personal mode, owner_demo")
    assert buffer.getvalue().splitlines() == [
        "✓ 2/5 Checks  Python, time zones, SQLite, secrets and storage are fine",
        "✓ 1/5 Settings  already done  personal mode, owner_demo",
    ]


def test_a_failing_check_opens_the_section_and_shows_every_row() -> None:
    c, buffer, _ = console()
    c.step("doctor", StepState.START, "Environment checks")
    c.step("doctor: python", StepState.DONE, "3.12.13")
    c.step("doctor: storage", StepState.FAILED, "not verified")
    c.step("doctor", StepState.FAILED, "storage: not verified")
    out = buffer.getvalue()
    assert out.startswith("2/5 Checks\n")
    assert "  ✓ Python" in out and "  ✗ Disk encryption" in out
    assert "✗ Stopped at Checks. Storage: not verified." in out


def test_a_section_with_a_question_gets_a_heading_and_a_result_row() -> None:
    c, buffer, terminal = console("plain80", "owner_demo", "personal")
    c.step("settings", StepState.START, "Settings file")
    assert c.ask("Owner name", default="owner_demo") == "owner_demo"
    assert (
        c.ask("Use your real accounts (personal) or a safe demo (fixture)?", default="personal")
        == "personal"
    )
    c.step(
        "settings", StepState.DONE, "Wrote .env with PA_MODE=personal and PA_RUN_OWNER=owner_demo"
    )
    assert buffer.getvalue().splitlines() == [
        "1/5 Settings",
        "  ✓ Settings file  Wrote .env with PA_MODE=personal and PA_RUN_OWNER=owner_demo",
    ]
    assert terminal.prompts == [
        "  Owner name [owner_demo]: ",
        "  Use your real accounts (personal) or a safe demo (fixture)? [personal]: ",
    ]


def test_without_a_terminal_the_answer_is_printed_after_the_question() -> None:
    c, buffer, terminal = console("plain80", "owner_demo", tty=False)
    c.step("settings", StepState.START, "x")
    assert c.ask("Owner name", default="owner_demo") == "owner_demo"
    assert "  Owner name [owner_demo]: owner_demo" in buffer.getvalue()
    assert terminal.prompts == [""]  # the prompt was written, `input` got nothing to show


def test_enter_takes_the_default_and_pasted_markers_are_stripped() -> None:
    c, _, _ = console("plain80", "", "\x1b[200~owner_x\x1b[201~")
    assert c.ask("Owner name", default="owner_demo") == "owner_demo"
    assert c.ask("Owner name", default="owner_demo") == "owner_x"


def test_a_secret_is_read_hidden_and_never_printed() -> None:
    c, buffer, terminal = console("plain80", "123456789:SYNTHETICTOKENSYNTHETICTOKENSYNTHETIC")
    c.step("telegram", StepState.START, "x")
    token = c.ask_secret("Bot token")
    assert token.startswith("123456789:")
    assert terminal.hidden == ["  Bot token (hidden): "]
    assert "SYNTHETICTOKEN" not in buffer.getvalue()


def test_a_secret_prompt_refuses_when_stdin_is_not_a_terminal() -> None:
    c, buffer, terminal = console("plain80", "token", tty=False)
    with pytest.raises(OnboardStop) as stop:
        c.ask_secret("Bot token")
    assert "can only be typed at a hidden prompt" in stop.value.message
    assert terminal.hidden == [] and terminal.answers == ["token"]  # getpass was never reached
    assert "token" not in buffer.getvalue()


def test_confirm_defaults_asks_again_on_nonsense_and_names_the_default() -> None:
    c, buffer, terminal = console("plain80", "", "maybe", "no")
    assert c.confirm("Replace it with a new token?") is True
    assert c.confirm("Replace it with a new token?", default=False) is False
    assert "Please answer y or n." in buffer.getvalue()
    assert terminal.prompts[0] == "Replace it with a new token? [Y/n]: "
    assert terminal.prompts[1].endswith("[y/N]: ")


BOT_TOKEN_80 = """\
4/5 Telegram
  In Telegram, message @BotFather.
  ✗ Bot token      Telegram rejected that token. It was revoked or mistyped.
      → Copy it again from @BotFather (/mybots, API Token). Try 2 of 3.
  ✓ Bot token      Saved for @john_example_bot
"""


def test_a_rejected_token_is_the_spec_failure_row_with_its_fix() -> None:
    c, buffer, _ = console(
        "plain80", sections=("settings", "doctor", "instance", "telegram", "model")
    )
    c.step("telegram", StepState.START, "Telegram control channel")
    c.step("telegram: token", StepState.START)
    c.say("In Telegram, message @BotFather.", kind="hint")
    c.say(
        "Telegram rejected that token: it was revoked or mistyped. Copy it again from "
        "@BotFather. Try 2 of 3.",
        kind="warn",
    )
    c.step("telegram: token", StepState.DONE, "stored for @john_example_bot")
    out = buffer.getvalue()
    assert out.endswith(BOT_TOKEN_80.split("\n", 1)[1])
    assert "  ✓ Bot token      Saved for @john_example_bot" in out


def test_the_pairing_link_becomes_the_card_and_the_duplicate_command_line_is_dropped() -> None:
    c, buffer, _ = console()
    c.step("telegram", StepState.START, "x")
    c.step("telegram: pairing", StepState.START)
    c.say("Open this link on the phone or computer where you use Telegram, then press Start:")
    c.say("    https://t.me/john_example_bot?start=K7Q2M9XD", kind="link")
    c.say(
        "Or, in a private chat with @john_example_bot, send exactly: /pair K7Q2M9XD  (valid 5 "
        "minutes, 5 attempts)",
        kind="command",
    )
    out = buffer.getvalue()
    assert "╭─ Pair your Telegram account ─" in out
    assert "│ https://t.me/john_example_bot?start=K7Q2M9XD" in out
    assert "│ No link? Send /pair K7Q2M9XD to @john_example_bot" in out
    assert "│ The code works once and expires in 5 minutes." in out
    assert out.count("/pair K7Q2M9XD") == 1  # the plain command line was not printed again
    assert_snapshot("onboard_pair_card", out)
    ui, ascii_buffer = make_ui("ascii80")
    ascii_console = RichConsole(ui, sections=SECTIONS, read=Terminal().read)
    ascii_console.step("telegram", StepState.START, "x")
    ascii_console.say("    https://t.me/john_example_bot?start=K7Q2M9XD", kind="link")
    assert "+- Pair your Telegram account -" in ascii_buffer.getvalue()
    assert ascii_buffer.getvalue().isascii()


def test_pipe_countdown_prints_the_first_call_and_each_new_minute_only() -> None:
    c, buffer, _ = console()
    for left in (300, 299, 250, 241, 240, 239, 181, 180):
        c.countdown("Waiting for you in Telegram", left)
    assert buffer.getvalue().splitlines() == [
        "  Waiting for you in Telegram: 5:00 left",
        "  Waiting for you in Telegram: 4:00 left",
        "  Waiting for you in Telegram: 3:00 left",
    ]


class RecordingLive:
    def __init__(self) -> None:
        self.shown: list[str] = []
        self.cleared = 0

    def show(self, line) -> None:  # type: ignore[no-untyped-def]
        self.shown.append(line.plain)

    def clear(self) -> None:
        self.cleared += 1


def test_live_countdown_redraws_at_most_four_times_a_second_and_is_erased_by_the_next_output() -> (
    None
):
    from dataclasses import replace

    plain, buffer = make_ui()
    live = RecordingLive()

    class LiveUi(Ui):
        def live_line(self):  # type: ignore[no-untyped-def]
            return live

    ui = LiveUi(plain.console, replace(plain.profile, live=True), prog="john", prefix="")
    clock = [0.0]
    c = RichConsole(ui, sections=SECTIONS, read=Terminal().read, monotonic=lambda: clock[0])
    for step, left in enumerate((292, 291, 290, 289, 288)):
        clock[0] = step * 0.1  # five calls inside half a second
        c.countdown("Waiting for you in Telegram", left)
    assert len(live.shown) == 2  # at 0.0 and at 0.3 only
    assert live.shown[0].endswith("Waiting for you in Telegram  4:52 left  Ctrl-C to stop")
    c.say("done")
    assert live.cleared == 1 and buffer.getvalue() == "done\n"


def test_a_failed_section_names_what_is_kept_and_the_one_next_action() -> None:
    c, buffer, _ = console()
    c.step("settings", StepState.ALREADY, "personal mode, owner_demo")
    c.step("telegram", StepState.START, "Telegram control channel")
    c.step("telegram", StepState.FAILED, "3 tokens in a row did not work")
    c.say("Next: uv run pa onboard telegram", kind="command")
    out = buffer.getvalue()
    assert "✗ Stopped at Telegram. 3 tokens in a row did not work." in out
    assert "Settings are done and kept." in out
    assert out.rstrip().endswith("→ uv run pa onboard telegram")


def test_the_interrupt_message_lists_what_is_done() -> None:
    c, buffer, _ = console()
    c.step("settings", StepState.ALREADY, "x")
    c.step("telegram", StepState.START, "x")
    c.step("telegram: token", StepState.DONE, "stored for @john_example_bot")
    c.say("")
    c.say("Stopped. Nothing is half-written; run uv run pa onboard again to continue.", kind="hint")
    out = buffer.getvalue()
    assert "– Stopped. Nothing is half-done." in out
    assert "Done so far: Settings, Bot token." in out
    assert "→ john onboard continues where you stopped." in out


def test_a_long_path_in_a_step_detail_is_cut_in_the_middle() -> None:
    c, buffer, _ = console("plain60")
    c.step("instance", StepState.START, "x")
    c.step(
        "instance",
        StepState.DONE,
        "Database created at /home/someone/.local/share/personal-assistant-agent/data/pa.db",
    )
    assert all(len(line) <= 60 for line in buffer.getvalue().splitlines())
    assert "pa.db" in buffer.getvalue()


def test_a_slow_step_shows_the_spinner_and_the_result_removes_it() -> None:
    from dataclasses import replace

    plain, buffer = make_ui()
    log: list[str] = []
    fired: list[object] = []

    class Status:
        def __init__(self, label: str) -> None:
            log.append(f"start {label}")

        def update(self, label: str) -> None:
            log.append(f"update {label}")

        def stop(self) -> None:
            log.append("stop")

    class Handle:
        def cancel(self) -> None:
            log.append("cancel")

    def scheduler(delay, call):  # type: ignore[no-untyped-def]
        fired.append(call)
        return Handle()

    ui = Ui(
        plain.console,
        replace(plain.profile, live=True),
        prog="john",
        prefix="",
        scheduler=scheduler,
        status_factory=Status,
    )
    c = RichConsole(ui, sections=SECTIONS, read=Terminal().read)
    c.step("instance", StepState.START, "Your data")
    fired[0]()  # type: ignore[operator]  # the 300 ms timer fires
    c.step("instance", StepState.DONE, "Database created")
    assert log[0] == "start Creating your database" and log[-1] == "stop"
    assert buffer.getvalue() == "✓ 3/5 Your data  Database created\n"
    c.close()
