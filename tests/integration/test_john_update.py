"""D11.5: `john update` and `john uninstall` through the real entry point, offline.

`pa.app.main` is called the way the installed script calls it, with the install seam replaced by
the fake process runner of the unit tests, so no git or pip starts. Neither verb needs John AI to
be set up: they act on the installed program, not on the owner's data.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from pa import app
from pa.cli.program import ProgramSeams
from tests.unit.test_install import NEW, OLD, Rig, git_state, healthy


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PA_RUN_OWNER", raising=False)
    return Rig(tmp_path, windows=False)


def call(
    rig: Rig, *argv: str, prog: str = "john", answers: tuple[str, ...] = (), tty: bool = False
) -> tuple[int, str]:
    out = io.StringIO()
    replies = iter(answers)
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        stdin_tty=lambda: tty,
        read=lambda _prompt: next(replies),
        install=rig.host,
        history=False,
    )
    return app.main(list(argv), prog=prog, seams=seams), out.getvalue()


def test_update_runs_before_john_is_set_up(rig: Rig) -> None:
    rig.installed(commit=OLD)
    git_state(rig, behind=1, heads=(OLD, NEW))
    code, out = call(rig, "update")
    assert code == 0 and "John AI is updated (1 new change" in out
    assert not (rig.tmp / "data").exists()  # updating created nothing of the owner's


def test_update_check_does_not_change_anything(rig: Rig) -> None:
    rig.installed(commit=OLD)
    git_state(rig, behind=2, heads=(OLD,))
    code, out = call(rig, "update", "--check")
    assert code == 0 and "A newer version of John AI is available (2 new changes)." in out
    assert not rig.runner.named("merge")


def test_update_json_goes_through_the_global_flag(rig: Rig) -> None:
    rig.installed(commit=OLD)
    git_state(rig, behind=1, heads=(OLD, NEW))
    code, out = call(rig, "update", "--json")
    assert code == 0 and json.loads(out)["updated"] is True
    code, out = call(rig, "--json", "update", "--check")
    assert json.loads(out)["checked_only"] is True


def test_update_with_local_changes_exits_1_and_runs_nothing_else(rig: Rig) -> None:
    rig.installed(commit=OLD)
    git_state(rig, dirty=" M README.md\n", behind=1)
    code, out = call(rig, "update")
    assert code == 1 and "has changes of its own" in out
    assert not rig.runner.named("fetch") and not rig.runner.named("merge")


def test_update_of_a_checkout_that_was_not_installed_says_so(rig: Rig) -> None:
    code, out = call(rig, "update")
    assert code == 1 and "was not set up by the installer" in out and rig.runner.calls == []


def test_the_hidden_pa_alias_runs_the_same_verb_and_still_says_john(rig: Rig) -> None:
    rig.installed(commit=NEW)
    git_state(rig, behind=0)
    code, out = call(rig, "update", prog="pa")
    assert code == 0 and "John AI is up to date." in out
    rig.layout.record.unlink()  # a refusal names the fix, which must say john too
    code, out = call(rig, "update", prog="pa")
    assert code == 1 and "scripts/install.sh" in out and "pa update" not in out


def test_uninstall_through_the_entry_point_keeps_the_data(rig: Rig) -> None:
    healthy(rig)
    data = rig.tmp / "data"
    data.mkdir()
    (data / "pa.db").write_text("owner data", encoding="utf-8")
    code, out = call(rig, "uninstall", answers=("y",), tty=True)
    assert code == 0 and "John AI is removed from this computer." in out
    assert not rig.layout.venv.exists() and (data / "pa.db").exists()


def test_uninstall_yes_needs_no_terminal(rig: Rig) -> None:
    healthy(rig)
    code, _ = call(rig, "uninstall", "--yes")
    assert code == 0 and not rig.layout.shim.is_symlink()


def test_delete_data_through_the_entry_point_needs_its_own_yes(rig: Rig) -> None:
    healthy(rig)
    data = rig.tmp / "data"
    data.mkdir()
    (data / "pa.db").write_text("owner data", encoding="utf-8")
    code, out = call(rig, "uninstall", "--yes", "--delete-data", answers=("n",), tty=True)
    assert code == 0 and (data / "pa.db").exists() and "The data stays." in out


def test_the_root_help_lists_update_and_uninstall_and_nothing_about_pa_or_uv(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        app.build_parser("john").parse_args(["--help"])
    help_text = capsys.readouterr().out
    assert "update" in help_text and "uninstall" in help_text
    assert " pa " not in help_text and "`pa" not in help_text and "uv " not in help_text
