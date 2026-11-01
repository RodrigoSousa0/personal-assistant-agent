"""D11.5: `john doctor` checks the installed command, offline.

Installed or not installed, each with the right single fix line. The installer's layout is built on
real files under `tmp_path`; git is the fake runner of `test_install.py`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.unit.test_doctor import fake_ollama
from tests.unit.test_install import NEW, OLD, Rig, healthy

from pa.ops.config import Settings
from pa.ops.doctor import Status, attach_fixes, check_installed, run_checks


@pytest.fixture
def posix(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=False)


@pytest.fixture
def windows(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=True)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def test_not_installed_warns_and_points_at_the_installer_for_linux(posix: Rig) -> None:
    check = check_installed(posix.host)
    assert check.name == "installed command" and check.status is Status.WARN
    assert check.fix == "Run `scripts/install.sh` from the folder you cloned."
    assert "cannot update" in check.detail


def test_not_installed_points_at_the_powershell_installer_on_windows(windows: Rig) -> None:
    check = check_installed(windows.host)
    assert check.status is Status.WARN
    assert check.fix == "Run `scripts\\install.ps1` from the folder you cloned."


@pytest.mark.parametrize("windows_style", [False, True])
def test_installed_and_current_is_ok(tmp_path: Path, windows_style: bool) -> None:
    rig = Rig(tmp_path, windows=windows_style)
    healthy(rig)
    check = check_installed(rig.host)
    assert check.status is Status.OK and check.fix is None
    assert check.detail == f"installed from {NEW[:7]}"


def test_a_checkout_that_moved_on_is_fixed_by_update_not_the_installer(posix: Rig) -> None:
    healthy(posix, commit=OLD, head=NEW)
    check = check_installed(posix.host)
    assert check.status is Status.WARN
    assert check.detail == f"installed from {OLD[:7]}, but the folder is at {NEW[:7]}"
    assert check.fix == "Run `john update` to install the version you have."


def test_john_not_on_the_path_yet_says_to_open_a_new_terminal(posix: Rig) -> None:
    healthy(posix)
    posix.host.which = lambda _name: None
    check = check_installed(posix.host)
    assert check.status is Status.WARN and "not on your PATH" in check.detail
    assert check.fix is not None and check.fix.splitlines()[0].startswith("Open a new terminal")
    assert "`scripts/install.sh`" in check.fix


def test_another_john_on_the_path_is_fixed_by_the_installer(posix: Rig) -> None:
    healthy(posix)
    other = posix.tmp / "other-john"
    other.write_text("", encoding="utf-8")
    posix.host.which = lambda _name: str(other)
    check = check_installed(posix.host)
    assert check.status is Status.WARN and "not the installed one" in check.detail
    assert check.fix == "Run `scripts/install.sh` from the folder you cloned."


def test_an_environment_that_is_not_python_3_12_is_named(posix: Rig) -> None:
    healthy(posix)
    (posix.layout.venv / "pyvenv.cfg").write_text("version = 3.11.9\n", encoding="utf-8")
    check = check_installed(posix.host)
    assert check.status is Status.WARN and "Python 3.11.9, not 3.12" in check.detail


def test_a_missing_shim_and_a_gone_checkout_each_have_one_fix(posix: Rig) -> None:
    healthy(posix)
    posix.layout.shim.unlink()
    assert check_installed(posix.host).detail == "the john command file is missing"
    healthy(posix)
    shutil.rmtree(posix.repo)
    gone = check_installed(posix.host)
    assert "is gone" in gone.detail and gone.fix is not None and "Clone John AI again" in gone.fix


def test_no_installed_command_problem_is_ever_a_failure(posix: Rig) -> None:
    """A checkout run with a developer's tools is a legitimate way to run John AI."""
    assert check_installed(posix.host).status is not Status.FAIL
    healthy(posix, commit=OLD, head=NEW)
    assert check_installed(posix.host).status is not Status.FAIL


def test_run_checks_includes_the_row_next_to_the_other_checks_of_this_computer(
    tmp_path: Path, posix: Rig, settings: Settings
) -> None:
    checks = run_checks(
        settings, repo_root=tmp_path / "repo", transport=fake_ollama(), install=posix.host
    )
    names = [c.name for c in checks]
    assert "installed command" in names
    assert names.index("sqlite") < names.index("installed command") < names.index("ollama host")
    posix.installed()
    healthy(posix)
    again = {
        c.name: c
        for c in run_checks(
            settings, repo_root=tmp_path / "repo", transport=fake_ollama(), install=posix.host
        )
    }
    assert again["installed command"].status is Status.OK


def test_the_failing_python_checks_never_tell_the_owner_to_use_uv(settings: Settings) -> None:
    from pa.ops.doctor import Check, check_python

    failing = [
        Check("python", Status.FAIL, "3.11"),
        Check("time zone", Status.FAIL, "x"),
        Check("sqlite", Status.FAIL, "x"),
    ]
    for check in attach_fixes(failing, settings):
        assert check.fix is not None and "uv" not in check.fix.lower().split()
        assert "scripts/install.sh" in check.fix or "scripts\\install.ps1" in check.fix
    assert check_python().name == "python"
