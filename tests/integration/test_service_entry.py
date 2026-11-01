"""D11.3c: `john service` and `pa service` through the real entry (`pa.app.main`), offline.

The Task Scheduler is a fake `schtasks` (tests/unit/test_service.py); nothing here reaches the real
one. The data directory is the D6 synthetic world, so "set up" is real: an owner and a database.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from pa import app
from pa.channel.owner_router import OwnerQuestion
from pa.channel.telegram import OWNER_MENU
from pa.cli import program
from pa.cli.parser import SHELL_ONLY, john_help
from pa.core.models import OwnerCommand
from pa.core.results import PaError
from pa.ops import service
from pa.ops.logging import log_path
from tests.integration.test_command_parity import Rig, build, coverage_problems, router_commands
from tests.integration.test_john_entry import call
from tests.unit.test_owner_router import msg, router
from tests.unit.test_service import FakeSchtasks, host


@pytest.fixture(autouse=True)
def posix_folders_count_as_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """These worlds keep their data folder under pytest's temporary folder, a POSIX path here.
    The local-drive rule has its own tests (tests/unit/test_service.py); here every absolute path
    stands in for a local one."""
    monkeypatch.setattr(service, "_is_local", lambda _path: True)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "home")
    yield made
    made.w.store.close()


def windows(fake: FakeSchtasks, tmp_path: Path) -> service.ServiceHost:
    """A pretend Windows machine over `fake` on which every path that is asked about exists."""
    return replace(host(fake, tmp_path), exists=lambda _path: True)


def verbs(prog: str) -> set[str]:
    parser = app.build_parser(prog)
    (sub,) = (a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(sub.choices)


# --- the verb exists under both names ----------------------------------------------------------


def test_service_is_a_verb_of_john_and_pa_and_listed_in_the_help() -> None:
    assert "service" in verbs("john") and "service" in verbs("pa")
    assert any(row[0] == "service" for row in SHELL_ONLY)
    assert "Windows autostart: install, status, uninstall" in john_help()


def test_install_status_uninstall_work_under_john_and_pa(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()
    where = windows(fake, tmp_path)

    code, out = call(rig, monkeypatch, "service", "install", "--yes", prog="john", service=where)
    assert code == 0 and "Autostart installed." in out and list(fake.tasks) == ["John AI"]

    for prog in ("john", "pa"):
        code, out = call(rig, monkeypatch, "service", "status", prog=prog, service=where)
        assert code == 0 and "Autostart is on." in out
    code, out = call(rig, monkeypatch, "service", "status", "--json", service=where)
    assert code == 0 and json.loads(out)["installed"] is True
    # The global flags work before and after the sub-command.
    code, out = call(rig, monkeypatch, "--json", "service", "status", service=where)
    assert code == 0 and json.loads(out)["task"] == "John AI"

    code, out = call(rig, monkeypatch, "service", "uninstall", "--yes", prog="pa", service=where)
    assert code == 0 and fake.tasks == {} and "Autostart removed." in out


def test_install_registers_john_run_in_the_folder_that_holds_the_dotenv(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The task's action is the verb `run` of this very parser, and `john run` is the command that
    configures the log file `john logs` reads, so what the task starts is what `john logs`
    shows."""
    fake = FakeSchtasks()
    code, _ = call(rig, monkeypatch, "service", "install", "--yes", service=windows(fake, tmp_path))

    assert code == 0
    xml = fake.tasks["John AI"]
    assert "<Arguments>run</Arguments>" in xml
    parsed = app.build_parser("john").parse_args(["run"])
    assert parsed.command == "run"  # "run" is a real verb with no required argument
    assert log_path(rig.db.parent).name == "john.log"  # where `run` writes and `logs` reads


def test_install_before_john_is_set_up_is_refused_and_asks_nothing_of_windows(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    monkeypatch.setenv("PA_DATA_DIR", str(empty))

    code, out = call(
        rig,
        monkeypatch,
        "service",
        "install",
        "--yes",
        service=windows(fake, tmp_path),
        from_dotenv=True,
    )

    assert code == 1 and fake.calls == []
    assert "not set up yet" in out


def test_install_without_a_terminal_and_without_yes_exits_1_and_creates_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()

    code, out = call(
        rig, monkeypatch, "service", "install", tty=False, service=windows(fake, tmp_path)
    )

    assert code == 1 and fake.calls == [] and fake.tasks == {}
    assert "This needs a yes or no from you." in out


def test_install_at_a_terminal_asks_and_enter_creates_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()
    where = windows(fake, tmp_path)

    code, _ = call(rig, monkeypatch, "service", "install", tty=True, lines=("n",), service=where)
    assert code == 1 and fake.tasks == {}
    code, _ = call(rig, monkeypatch, "service", "install", tty=True, lines=("",), service=where)
    assert code == 0 and list(fake.tasks) == ["John AI"]


def test_uninstall_without_a_terminal_and_without_yes_exits_1_through_the_entry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()
    where = windows(fake, tmp_path)
    call(rig, monkeypatch, "service", "install", "--yes", service=where)

    code, out = call(rig, monkeypatch, "service", "uninstall", tty=False, service=where)

    assert code == 1 and list(fake.tasks) == ["John AI"]
    assert "This needs a yes or no from you." in out


def test_uninstall_at_a_terminal_asks_and_only_yes_removes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSchtasks()
    where = windows(fake, tmp_path)
    call(rig, monkeypatch, "service", "install", "--yes", service=where)

    code, _ = call(rig, monkeypatch, "service", "uninstall", tty=True, lines=("",), service=where)
    assert code == 1 and list(fake.tasks) == ["John AI"]
    code, _ = call(rig, monkeypatch, "service", "uninstall", tty=True, lines=("y",), service=where)
    assert code == 0 and fake.tasks == {}


def test_on_linux_the_default_host_refuses_every_verb(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No seam: the real default host, which the conftest guard keeps off the real scheduler."""
    for verb in ("install", "status", "uninstall"):
        code, out = call(rig, monkeypatch, "service", verb)
        assert code == 1 and "only available on Windows" in out.replace("\n", " ")


def test_a_missing_or_unknown_subcommand_is_a_usage_error(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        call(rig, monkeypatch, "service")
    assert caught.value.code == 2
    assert "john service needs install, status or uninstall." in capsys.readouterr().err
    with pytest.raises(SystemExit) as caught:
        call(rig, monkeypatch, "service", "frob")
    assert caught.value.code == 2


# --- an admin verb, not an owner chat command ---------------------------------------------------


def test_service_is_not_a_chat_command_so_the_parity_test_ignores_it() -> None:
    """The parity table maps the router's grammar to verbs, and the check is one-way: it fails for
    a router command without a verb, and for an `OWNER_COMMAND_VERBS` entry the router does not
    know. `service` is in neither, so it stays shell-only."""
    assert "service" not in program.OWNER_COMMAND_VERBS
    assert "service" not in set(program.OWNER_COMMAND_VERBS.values())
    assert "service" not in router_commands()
    assert coverage_problems(router_commands()) == []
    assert "service" not in {entry.name for entry in OWNER_MENU}


@pytest.mark.parametrize("text", ["/service install", "/service uninstall", "/service status"])
def test_the_owner_cannot_change_start_up_from_the_chat(text: str) -> None:
    try:
        routed = router().route(msg(text))
    except PaError:
        return  # refused outright
    assert isinstance(routed, OwnerQuestion)  # or plain words for John, never a command
    assert not isinstance(routed, OwnerCommand)
