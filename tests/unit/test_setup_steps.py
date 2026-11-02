"""D4.17f item 6: one table of setup commands, shared by `john status`, `john doctor` and the chat
pack. The model used to give `john onboard --flow advanced` and an invented `john telegram pair`
while status said `john onboard google`; now every command comes from one code table, and a test
reads the real command-line parser to prove each of them exists."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from pa.agents.ask_sources import CONNECT_COMMANDS, SourceKind
from pa.app import build_parser
from pa.cli import views
from pa.ops import doctor
from pa.ops.setup_steps import SETUP_STEPS, SetupStep, command_for_source, fix_copy

PA = Path(__file__).resolve().parents[2] / "src" / "pa"
# Where the commands used to be typed out: status, the voice replies, doctor and the chat modules.
SHARING = (
    "cli/views.py",
    "cli/voice.py",
    "ops/doctor.py",
    "agents/ask_sources.py",
    "agents/chat_context.py",
    "agents/chat_tools.py",
)


def parses(command: str) -> bool:
    """True when the real parser of `john` accepts the command (an unknown section exits 2)."""
    program, *argv = shlex.split(command)
    assert program == "john"
    try:
        build_parser("john").parse_args(argv)
    except SystemExit:
        return False
    return True


@pytest.mark.parametrize("step", SETUP_STEPS.values(), ids=lambda s: s.name)
def test_every_command_in_the_table_exists_in_the_cli_parser(step: SetupStep) -> None:
    assert parses(step.command), step.command


def test_the_checker_rejects_a_command_the_parser_does_not_know() -> None:
    assert not parses("john onboard --flow advanced-plus-not-real")
    assert not parses("john onboard nonsense")
    assert not parses("john telegram teleport")


def test_each_connectable_source_names_the_command_status_uses() -> None:
    assert command_for_source("calendar") == "john onboard google"
    assert command_for_source("email") == "john onboard google"
    assert command_for_source("whatsapp") == "john whatsapp pair"
    assert command_for_source("telegram") == "john onboard telegram"
    assert views._source_fix("gmail") == fix_copy("google")
    assert views._source_fix("google_calendar") == fix_copy("google")
    assert views._source_fix("whatsapp") == fix_copy("whatsapp")


def test_the_pack_commands_are_the_table_commands_and_all_parse() -> None:
    for kind in SourceKind:
        command = CONNECT_COMMANDS[kind.value]
        for part in command.replace(" or ", "|").replace(" (Gmail)", "").split("|"):
            clean = part.replace(" (WhatsApp)", "").strip()
            assert clean in {s.command for s in SETUP_STEPS.values()}, clean
            assert parses(clean)


def test_no_connect_step_can_be_done_from_chat() -> None:
    """Connecting a source needs a terminal on the laptop (a browser sign-in, a QR code, a token
    that is never typed into a chat). The pack says so from this flag."""
    assert all(not step.from_chat for step in SETUP_STEPS.values())


def test_doctor_names_the_travel_step_from_the_table() -> None:
    assert SETUP_STEPS["travel"].command in doctor._FIXES["home airport"]


@pytest.mark.parametrize("module", SHARING)
def test_no_module_types_a_table_command_out_by_hand(module: str) -> None:
    """The three users of the table do not keep their own copy of a command, which is how
    status, doctor and the model drifted apart."""
    text = (PA / module).read_text(encoding="utf-8")
    for step in SETUP_STEPS.values():
        assert step.command not in text, f"{module} spells out `{step.command}`"
    assert "john onboard --flow advanced" not in text
