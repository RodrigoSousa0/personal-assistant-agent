"""D11.3c: `john doctor` shows whether autostart is installed.

The row is Windows only and read-only (one `schtasks /Query`). "Not installed" is a choice, so it
is shown as a skip, not a warning; only an installed task that cannot work is a warning.
"""

# ruff: noqa: RUF001 - the markers are the design spec's exact glyphs, asserted as drawn
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.cli_support import assert_snapshot, make_ui
from tests.unit.test_doctor import fake_ollama
from tests.unit.test_service import DATA, PROJECT, FakeSchtasks, host

from pa.cli.main import run_doctor
from pa.cli.views import build_doctor_view
from pa.ops import service
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, attach_fixes, check_autostart, checks_to_json, run_checks


def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def installed(tmp_path: Path, **fields: Any) -> tuple[FakeSchtasks, service.ServiceHost]:
    fake = FakeSchtasks()
    where = host(fake, tmp_path, **fields)
    service.install(where, DATA)
    fake.calls.clear()
    return fake, where


def test_off_windows_there_is_no_row_at_all(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    assert check_autostart(host(fake, tmp_path, platform="linux")) is None
    assert fake.calls == []  # not even a query


def test_installed_and_not_installed(tmp_path: Path) -> None:
    assert check_autostart(host(FakeSchtasks(), tmp_path)) == Check(
        "autostart", Status.SKIP, "not installed"
    )
    _, where = installed(tmp_path)
    assert check_autostart(where) == Check("autostart", Status.OK, "installed")


def test_the_check_only_reads(tmp_path: Path) -> None:
    fake, where = installed(tmp_path)

    check_autostart(where)

    assert {call[0] for call in fake.calls} == {"/Query"}


def test_a_turned_off_task_is_a_warning_with_the_fix(tmp_path: Path) -> None:
    fake, where = installed(tmp_path)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        "<Enabled>true</Enabled>\n    <Hidden>", "<Enabled>false</Enabled>\n    <Hidden>"
    )

    found = check_autostart(where)
    assert found is not None
    (check,) = attach_fixes([found], settings(tmp_path))

    assert check.status is Status.WARN and check.detail == "installed, but turned off"
    assert check.fix == "`john service install` sets it up again."


def test_a_moved_program_is_a_warning(tmp_path: Path) -> None:
    fake, _ = installed(tmp_path)
    gone = host(fake, tmp_path, have={PROJECT + r"\.env", DATA})

    check = check_autostart(gone)

    assert check is not None and check.status is Status.WARN
    assert check.detail == "installed, but the program it starts is missing"


@pytest.mark.parametrize("code", [124, 125])
def test_a_scheduler_that_does_not_answer_is_a_skip_not_a_failure(
    tmp_path: Path, code: int
) -> None:
    where = host(FakeSchtasks(other=service.SchtasksResult(code)), tmp_path)

    assert check_autostart(where) == Check("autostart", Status.SKIP, "could not be read")


def test_run_checks_adds_the_row_on_windows_and_leaves_it_out_elsewhere(tmp_path: Path) -> None:
    config = settings(tmp_path)
    _, where = installed(tmp_path)

    windows = run_checks(
        config, repo_root=tmp_path / "repo", transport=fake_ollama(), service=where
    )
    elsewhere = run_checks(
        config,
        repo_root=tmp_path / "repo",
        transport=fake_ollama(),
        service=host(FakeSchtasks(), tmp_path, platform="linux"),
    )
    unseamed = run_checks(config, repo_root=tmp_path / "repo", transport=fake_ollama())

    assert [c for c in windows if c.name == "autostart"] == [
        Check("autostart", Status.OK, "installed")
    ]
    assert not [c for c in elsewhere if c.name == "autostart"]
    assert not [c for c in unseamed if c.name == "autostart"]  # the conftest keeps this off Windows


def test_the_screen_says_installed_or_not_installed(tmp_path: Path) -> None:
    def screen(check: Check) -> str:
        ui, buffer = make_ui()
        checks = attach_fixes([Check("python", Status.OK, "3.12.13"), check], settings(tmp_path))
        run_doctor(ui, checks, load=False, mode="personal", ollama_url="http://127.0.0.1:11434")
        return buffer.getvalue()

    off = screen(Check("autostart", Status.SKIP, "not installed"))
    on = screen(Check("autostart", Status.OK, "installed"))
    warn = screen(Check("autostart", Status.WARN, "installed, but turned off"))

    assert "– Autostart  not installed" in off and "Everything checks out." in off
    assert "✓ Autostart  installed" in on
    assert "! Autostart  installed, but turned off\n      → john service install sets it up" in warn
    assert_snapshot("doctor_autostart_off", off)
    assert_snapshot("doctor_autostart_warn", warn)


def test_a_check_that_does_not_apply_leaves_no_not_checked_row(tmp_path: Path) -> None:
    """Off Windows the doctor has no autostart check; when an earlier check fails the screen lists
    what could not be checked, and autostart is not one of those."""
    checks = [
        Check("python", Status.OK, "3.12.13"),
        Check("ollama host", Status.FAIL, "http://10.0.0.5:11434 is not local"),
    ]

    view = build_doctor_view(attach_fixes(checks, settings(tmp_path)), load=False, mode="personal")

    labels = [row.label for _, rows in view.groups for row in rows]
    assert "Autostart" not in labels


def test_json_carries_the_check_without_an_account_or_a_path(tmp_path: Path) -> None:
    _, where = installed(tmp_path)
    checks = [c for c in [check_autostart(where)] if c is not None]

    document = json.dumps(checks_to_json(checks))

    assert '"name": "autostart"' in document and '"status": "ok"' in document
    for canary in ("Zoë", "LAPTOP", "Müller"):
        assert canary not in document
