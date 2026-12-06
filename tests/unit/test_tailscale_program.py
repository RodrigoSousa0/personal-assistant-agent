"""Which `tailscale` program the app runs (never one a PATH entry planted in a user folder)."""

from __future__ import annotations

from pathlib import Path

import pytest

import pa.ops.tailscale as ts


def _fake(folder: Path, name: str = "tailscale.exe") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / name
    program.write_text("", encoding="utf-8")
    return program


@pytest.fixture(autouse=True)
def _roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "pf"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "pf86"))
    monkeypatch.setattr(ts, "_POSIX_ROOTS", (tmp_path / "usr-bin",))


def test_the_program_files_install_is_preferred_over_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    installed = _fake(tmp_path / "pf" / "Tailscale")
    planted = _fake(tmp_path / "home" / "bin")
    monkeypatch.setattr(ts.shutil, "which", lambda _name: str(planted))
    assert ts.find_program() == str(installed)


def test_a_path_hit_in_a_user_folder_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    planted = _fake(tmp_path / "home" / "bin")
    monkeypatch.setattr(ts.shutil, "which", lambda _name: str(planted))
    assert ts.find_program() is None
    assert ts.system_runner(("status", "--json")) == ts.Ran(127, "")


@pytest.mark.parametrize("root", ["pf", "pf86", "usr-bin"])
def test_a_path_hit_under_a_system_folder_is_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: str
) -> None:
    found = _fake(tmp_path / root / "Tailscale")
    monkeypatch.setattr(ts.shutil, "which", lambda _name: str(found))
    assert ts.find_program() == str(found)


def test_nothing_found_is_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts.shutil, "which", lambda _name: None)
    assert ts.find_program() is None
