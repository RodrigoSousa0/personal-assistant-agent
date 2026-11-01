"""S0a security review S4: `john doctor` shows what the token estimator learned and can forget it.

A calibration that went too high (one a hostile message pushed, a probe run on a bad day) costs
capacity until someone resets it, so the owner needs to see it and to undo it in one command.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_doctor import fake_ollama

from pa.agents.tokens import Calibration, Script, calibration_file
from pa.app import build_parser
from pa.ops.config import Settings
from pa.ops.doctor import Status, check_token_calibration, run_checks


def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def store(config: Settings, factors: dict[str, float]) -> Path:
    path = calibration_file(config.data_dir)
    cal = Calibration()
    cal.bind(path)
    cal.adopt(factors)
    return path


def test_the_starting_weights_are_ok(tmp_path: Path) -> None:
    check = check_token_calibration(settings(tmp_path))
    assert check.name == "token calibration" and check.status is Status.OK
    assert "starting weights" in check.detail


def test_a_raised_factor_is_shown_with_the_way_back(tmp_path: Path) -> None:
    config = settings(tmp_path)
    store(config, {"other": 1.4, "latin": 1.0})
    check = check_token_calibration(config)
    assert check.status is Status.WARN
    assert "other 1.40" in check.detail and "latin" not in check.detail
    assert check.fix is not None and "--reset-calibration" in check.fix


def test_the_reset_deletes_the_file_and_reports_it(tmp_path: Path) -> None:
    config = settings(tmp_path)
    path = store(config, {"wide": 1.8})
    assert path.exists()
    check = check_token_calibration(config, reset=True)
    assert check.status is Status.OK and "reset" in check.detail
    assert not path.exists()
    again = check_token_calibration(config, reset=True)
    assert "already" in again.detail
    fresh = Calibration()
    fresh.bind(path)
    assert fresh.factor(Script.WIDE) == 1.0


def test_a_damaged_file_does_not_break_the_doctor(tmp_path: Path) -> None:
    config = settings(tmp_path)
    path = calibration_file(config.data_dir)
    path.parent.mkdir(parents=True)
    path.write_text("[" * 3000, encoding="utf-8")
    assert check_token_calibration(config).status is Status.OK  # read as the defaults
    assert check_token_calibration(config, reset=True).status is Status.OK


def test_the_check_reads_the_file_not_this_process(tmp_path: Path) -> None:
    """The global calibration may hold in-memory raises; the doctor reports what is stored."""
    from pa.agents import tokens

    config = settings(tmp_path)
    estimate = tokens.estimate_wire({"messages": [{"role": "user", "content": "the and " * 80}]})
    tokens.calibration.observe(estimate, estimate.total * 2)
    assert tokens.calibration.factor(Script.LATIN) > 1.0
    assert check_token_calibration(config).status is Status.OK


def test_run_checks_lists_the_row_and_resets_on_request(tmp_path: Path) -> None:
    config = settings(tmp_path)
    path = store(config, {"other": 1.5})
    shown = run_checks(config, repo_root=tmp_path / "repo", transport=fake_ollama())
    assert [c.status for c in shown if c.name == "token calibration"] == [Status.WARN]
    reset = run_checks(
        config, repo_root=tmp_path / "repo", transport=fake_ollama(), reset_calibration=True
    )
    assert [c.status for c in reset if c.name == "token calibration"] == [Status.OK]
    assert not path.exists()


def test_the_flag_is_on_the_doctor_command() -> None:
    parser = build_parser()
    assert parser.parse_args(["doctor", "--reset-calibration"]).reset_calibration is True
    assert parser.parse_args(["doctor"]).reset_calibration is False


def test_john_doctor_passes_the_flag_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`john doctor` is `cli.program._doctor`, which builds the checks itself."""
    import argparse

    from tests.cli_support import make_ui

    from pa.cli import program

    seen: dict[str, object] = {}

    def fake_run_checks(config: Settings, **kwargs: object) -> list[object]:
        seen.update(kwargs)
        return []

    monkeypatch.setattr(program, "run_checks", fake_run_checks)
    monkeypatch.setattr(program, "run_doctor", lambda *a, **k: 0)
    args = argparse.Namespace(load=False, fix=False, reset_calibration=True, json=False)
    ui, _buffer = make_ui()
    program._doctor(args, settings(tmp_path), ui, program.ProgramSeams())  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert seen["reset_calibration"] is True
