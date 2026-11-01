"""D11.5 security review, item 11: what `john onboard` does when nobody is at the keyboard.

The installer starts `john onboard` itself, and it can be started from a script or a pipe. With no
terminal it must write nothing the owner did not ask for, store no secret, connect no account and
call no provider. These tests run every section the installer or a script could name, on an empty
machine and on one that is already set up, over the fake Bot API and a keyring that records its
writes.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest

from pa import app
from pa.cli.program import ProgramSeams
from pa.ops.secrets import SecretStore
from tests.integration.test_onboard import TOKEN, TOKEN_KEY, CountingBackend, World, make_world
from tests.integration.test_onboarding import MAILBOX  # noqa: F401  # shared synthetic fixtures

SECTIONS = ("settings", "doctor", "instance", "telegram", "google", "model", "autostart")


def fresh(tmp_path: Path) -> tuple[World, CountingBackend]:
    backend = CountingBackend()
    world = make_world(tmp_path)
    world.secrets = SecretStore(backend)
    return world, backend


def john(world: World, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=lambda _prompt: pytest.fail("a prompt was shown without a terminal"),
        read_secret=lambda _prompt: pytest.fail("a secret was asked for without a terminal"),
        stdin_tty=lambda: False,
        onboard=world.seams(),
        secrets=world.secrets,
        history=False,
    )
    with contextlib.redirect_stdout(out):
        code = app.main(list(argv), prog="john", seams=seams)
    return code, out.getvalue()


def nothing_happened(world: World, backend: CountingBackend) -> None:
    assert backend.writes == [] and backend.values == {}  # no secret stored
    assert world.fake.calls == []  # Telegram was not called
    assert not world.env_path.exists() and not world.data_dir.exists()  # no file, no database


def test_the_bare_command_the_installer_runs_only_lists_what_is_left(tmp_path: Path) -> None:
    world, backend = fresh(tmp_path)
    code, out = john(world, "onboard")
    assert code == 1 and "John AI setup" in out
    nothing_happened(world, backend)


@pytest.mark.parametrize("flow", ["quickstart", "advanced"])
def test_the_listing_in_either_flow_writes_nothing(tmp_path: Path, flow: str) -> None:
    world, backend = fresh(tmp_path)
    john(world, "onboard", "--flow", flow)
    john(world, "onboard", "--non-interactive", "--flow", flow, "--json")
    nothing_happened(world, backend)


@pytest.mark.parametrize("section", SECTIONS)
def test_a_named_section_without_a_terminal_stops_before_writing_or_connecting(
    tmp_path: Path, section: str
) -> None:
    world, backend = fresh(tmp_path)
    code, out = john(world, "onboard", section)
    if section in ("doctor", "model"):
        assert code in (0, 1)  # read-only checks of this computer and the local model
    else:
        assert code == 1, (section, out)
    assert backend.writes == [] and backend.values == {}
    assert world.fake.calls == []
    assert not world.env_path.exists()  # no .env was created


def test_a_machine_that_is_set_up_but_unpaired_is_not_paired_or_given_a_token(
    tmp_path: Path,
) -> None:
    """The settings and the database exist, the keyring is empty: without a terminal the
    Telegram section cannot ask for a token, so it stores none and pairs nobody."""
    world, backend = fresh(tmp_path)
    world.new_console(asks=["owner_alice", "personal"])
    assert world.run("settings") == 0 and world.run("instance") == 0
    backend.writes.clear()
    calls_before = list(world.fake.calls)
    code, out = john(world, "onboard", "telegram")
    assert code == 1 and "hidden prompt" in " ".join(out.split())
    assert backend.writes == [] and (("personal-assistant-agent", TOKEN_KEY) not in backend.values)
    assert world.fake.calls == calls_before


def test_a_stored_token_is_only_checked_never_replaced_without_a_terminal(tmp_path: Path) -> None:
    world, backend = fresh(tmp_path)
    world.new_console(asks=["owner_alice", "personal"])
    assert world.run("settings") == 0 and world.run("instance") == 0
    backend.values[("personal-assistant-agent", TOKEN_KEY)] = TOKEN
    backend.writes.clear()
    john(world, "onboard", "telegram")
    assert backend.writes == []  # nothing rewritten, nothing new stored
    assert backend.values[("personal-assistant-agent", TOKEN_KEY)] == TOKEN


def test_the_instance_section_may_create_the_database_and_its_own_manifest_key_only(
    tmp_path: Path,
) -> None:
    """The one section that writes without a terminal: once the settings exist it creates the
    owner's own database in the data folder, and with it the locally generated key of the erasure
    manifest (a random key made by the program, not something the owner typed or an account
    credential). It stores nothing else and calls no provider."""
    world, backend = fresh(tmp_path)
    world.new_console(asks=["owner_alice", "personal"])
    assert world.run("settings") == 0
    calls_before = list(world.fake.calls)
    code, _ = john(world, "onboard", "instance")
    assert code == 0 and (world.data_dir / "pa.db").is_file()
    assert backend.writes == ["deletion_manifest_key"] and world.fake.calls == calls_before
