"""`RichConsole`, driven with the exact call sequences of the guided setup (design spec 4b, 5.1,
5.3, 5.4). The real setup runs against it in `tests/integration/test_john_cli.py`.
"""

# ruff: noqa: RUF001 - the en dash is the design spec's "skipped" marker, asserted as drawn
from __future__ import annotations

import pytest
from tests.cli_support import assert_snapshot, make_ui

from pa.cli.console import RichConsole
from pa.cli.render import Ui
from pa.ops.onboard import OnboardStop, Opening, SetupSummary, StepState, SummaryRow

SECTIONS = ("settings", "doctor", "instance", "telegram")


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
        "✓ Step 2 of 4: Checks     Python, time zones, SQLite, secrets and storage are",
        "                          fine",
        "✓ Step 1 of 4: Settings   already done  personal mode, owner_demo",
    ]


def test_a_failing_check_opens_the_section_and_shows_every_row() -> None:
    c, buffer, _ = console()
    c.step("doctor", StepState.START, "Environment checks")
    c.step("doctor: python", StepState.DONE, "3.12.13")
    c.step("doctor: storage", StepState.FAILED, "not verified")
    c.step("doctor", StepState.FAILED, "storage: not verified")
    out = buffer.getvalue()
    assert out.startswith("Step 2 of 4: Checks\n")
    assert "  ✓ Python" in out and "  ✗ Disk encryption" in out
    assert "✗ Stopped at Checks. Storage: not verified." in out


def test_a_section_with_a_question_gets_a_heading_and_a_result_row() -> None:
    c, buffer, terminal = console("plain80", "owner_demo", "personal")
    c.step("settings", StepState.START, "Settings file")
    assert c.ask("Owner name", default="owner_demo") == "owner_demo"
    assert (
        c.ask("Use your real accounts (personal) or a safe demo (demo)?", default="personal")
        == "personal"
    )
    c.step(
        "settings", StepState.DONE, "Wrote .env with PA_MODE=personal and PA_RUN_OWNER=owner_demo"
    )
    assert buffer.getvalue().splitlines() == [
        "Step 1 of 4: Settings",
        "  ✓ Settings file  Wrote .env with PA_MODE=personal and PA_RUN_OWNER=owner_demo",
    ]
    assert terminal.prompts == [
        "  Owner name [owner_demo]: ",
        "  Use your real accounts (personal) or a safe demo (demo)? [personal]: ",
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
Step 4 of 4: Telegram
  In Telegram, message @BotFather.
  ✗ Bot token      Telegram rejected that token. It was revoked or mistyped.
      → Copy it again from @BotFather (/mybots, API Token). Try 2 of 3.
  ✓ Bot token      Saved for @john_example_bot
"""


def test_a_rejected_token_is_the_spec_failure_row_with_its_fix() -> None:
    c, buffer, _ = console("plain80")
    c.step("telegram", StepState.START, "Telegram control channel")
    c.step("telegram: token", StepState.START)
    c.say("In Telegram, message @BotFather.", kind="hint")
    c.say(
        "Telegram rejected that token: it was revoked or mistyped. Copy it again from "
        "@BotFather. Try 2 of 3.",
        kind="warn",
    )
    c.step("telegram: token", StepState.DONE, "saved for @john_example_bot")
    out = buffer.getvalue()
    assert out.endswith(BOT_TOKEN_80.split("\n", 1)[1])
    assert "  ✓ Bot token      Saved for @john_example_bot" in out


def test_the_pairing_link_becomes_the_card_and_the_duplicate_command_line_is_dropped() -> None:
    c, buffer, _ = console()
    c.step("telegram", StepState.START, "x")
    c.step("telegram: pairing", StepState.START)
    c.say("Open this link in Telegram, then press Start:")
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
    c.step("telegram", StepState.FAILED, "Three tokens in a row were rejected")
    c.say(
        "Next: get a fresh token from @BotFather, then run uv run pa onboard telegram",
        kind="command",
    )
    out = buffer.getvalue()
    assert out.endswith(
        "\n✗ Stopped at Telegram. Three tokens in a row were rejected.\n"
        "  Settings is done and kept.\n"
        "  → Get a fresh token from @BotFather, then run john onboard telegram\n"
    )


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
    assert buffer.getvalue() == "✓ Step 3 of 4: Your data  Database created\n"
    c.close()


# --- the title, the demo notice and the summary (the hooks of the guided setup) -------------------


def summary_of(*, model_done: bool = True) -> SetupSummary:
    rows = (
        SummaryRow("settings", "Settings", True, True, "personal mode, owner_demo", None),
        SummaryRow("doctor", "Checks", True, True, "Python, time zones ... are fine", None),
        SummaryRow("instance", "Your data", True, True, "pa.db for owner_demo", None),
        SummaryRow(
            "telegram", "Telegram", True, True, "@john_example_bot paired with *****4821", None
        ),
        SummaryRow(
            "model",
            "Model",
            model_done,
            False,
            "pa-qwen3.5-4b:8k is ready" if model_done else "Ollama is not reachable at http://x:1",
            None if model_done else "start the Ollama app, then run uv run pa onboard model",
        ),
    )
    return SetupSummary(
        mode="personal",
        owner="owner_demo",
        env_path="/x/.env",
        data_dir="/x/data",
        db_path="/x/data/pa.db",
        rows=rows,
        bot="@john_example_bot",
        model_pending=not model_done,
        later=(),
    )


def test_a_fresh_run_opens_with_the_title_the_time_and_how_to_stop() -> None:
    c, buffer, _ = console()
    c.opening(Opening(mode=None, owner=None, done=0, total=4, full=True))
    assert buffer.getvalue().splitlines() == [
        "John AI setup",
        "Takes about 3 minutes. Nothing leaves this computer except calls to Telegram.",
        "Stop any time with Ctrl-C. Run john onboard again to continue where you stopped.",
    ]


def test_a_resumed_run_names_the_mode_the_owner_and_the_steps_that_are_done() -> None:
    c, buffer, _ = console()
    c.opening(Opening(mode="personal", owner="owner_demo", done=3, total=4, full=True))
    assert buffer.getvalue().splitlines() == [
        "John AI setup · personal mode · owner_demo",
        "Picking up where you left off: 3 of 4 steps are done.",
    ]


def test_one_section_alone_has_no_introduction_and_demo_mode_is_not_hidden() -> None:
    c, buffer, _ = console()
    c.opening(Opening(mode="fixture", owner="owner_demo", done=0, total=4, full=False))
    lines = buffer.getvalue().splitlines()
    assert lines[0] == "John AI setup · demo mode · owner_demo"
    assert "! Demo mode. John AI uses synthetic data and none of your accounts." in lines
    assert not any("Takes about" in line for line in lines)
    c2, buffer2, _ = console()
    c2.mode_set("personal")
    assert buffer2.getvalue() == ""  # the Settings result row already names the mode
    c2.mode_set("fixture")
    assert "Demo mode." in buffer2.getvalue()


def test_the_summary_is_a_checklist_then_the_two_things_to_do() -> None:
    c, buffer, _ = console()
    c.summary(summary_of())
    out = buffer.getvalue()
    assert_snapshot("onboard_summary", out)
    assert "Telegram   @john_example_bot paired with •••••4821" in out
    assert "[done]" not in out and "conn_" not in out
    assert out.rstrip().endswith("2  Then send /status to @john_example_bot in Telegram.")
    assert "1  Start John AI:  john run" in out


@pytest.mark.parametrize("profile", ["plain60", "ascii80"])
def test_the_summary_fits_a_narrow_screen_and_an_ascii_terminal(profile: str) -> None:
    c, buffer, _ = console(profile)
    c.summary(summary_of(model_done=False))
    out = buffer.getvalue()
    assert_snapshot("onboard_summary_model_todo", out, profile)
    assert all(len(line) <= make_ui(profile)[0].width for line in out.splitlines())
    if profile == "ascii80":
        assert out.isascii() and "paired with *****4821" in out
    assert "→ Start the Ollama app, then run john onboard model" in out.replace("->", "→")
    assert "Telegram works without the model" in out
    assert "http" not in out  # a loopback address says nothing to the owner


def test_the_masked_account_uses_the_glyph_set_and_the_program_follows_the_invocation() -> None:
    c, buffer, _ = console()
    c.step("telegram", StepState.START, "x")
    c.step("telegram: pairing", StepState.DONE, "paired with *****4821. Only this account.")
    assert "Paired with •••••4821. Only this account." in buffer.getvalue()
    ui, ascii_buffer = make_ui("plain80")
    ui.prefix, ui.prog = "uv run ", "pa"
    other = RichConsole(ui, sections=SECTIONS, read=Terminal().read)
    other.say("Next: uv run pa onboard telegram", kind="command")
    assert ascii_buffer.getvalue().strip().endswith("→ uv run pa onboard telegram")


def test_bot_names_and_slash_commands_are_styled_in_a_paragraph_on_a_colour_terminal() -> None:
    ui, buffer = make_ui("color80")
    c = RichConsole(ui, sections=SECTIONS, read=Terminal().read)
    c.step("telegram", StepState.START, "x")
    c.say("Create a bot: message @BotFather, send /newbot and follow the steps.")
    out = buffer.getvalue()
    assert "\x1b[36m@BotFather\x1b[0m" in out  # the id role
    assert "\x1b[1m/newbot\x1b[0m" in out  # the command role


def test_a_third_rejected_token_says_the_first_two_failed_the_same_way() -> None:
    c, buffer, _ = console()
    c.step("telegram", StepState.START, "x")
    for n in (1, 2, 3):
        c.say(
            "Telegram rejected that token: it was revoked or mistyped. Copy it again from "
            f"@BotFather. Try {n} of 3.",
            kind="warn",
        )
    out = buffer.getvalue()
    assert out.count("Tries 1 and 2 were rejected the same way.") == 1
    assert out.index("Tries 1 and 2") < out.rindex("Try 3 of 3.")


def test_a_one_line_section_wraps_under_its_result_not_under_the_marker() -> None:
    c, buffer, _ = console("plain60")
    c.step("doctor", StepState.DONE, "x")
    lines = buffer.getvalue().splitlines()
    assert lines[0].startswith("✓ Step 2 of 4: Checks     Python, time zones, SQLite,")
    assert lines[1] == "                          secrets and storage are fine"
