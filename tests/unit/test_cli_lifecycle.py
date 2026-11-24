"""D11.5: the `john update` and `john uninstall` screens, offline.

The git and pip commands are `test_install.py`'s concern (a fake runner records them); here the
screens are drawn at the design spec's widths and every claim is read from the plain rendering a
pipe gets. The Scheduled Task is removed through D11.3c's fake `schtasks`.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest
from tests.cli_support import assert_snapshot, make_ui
from tests.unit.test_install import NEW, OLD, Rig, git_state, healthy
from tests.unit.test_owner_text import leaks
from tests.unit.test_service import ACCOUNT, DATA, FakeSchtasks, host

from pa.cli.lifecycle import LifecycleContext, run_uninstall, run_update
from pa.ops import install, service
from pa.ops.install import UpdateProblem, read_record


@pytest.fixture(autouse=True)
def _own_temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hooks folders and removal helpers made during a test go under the test's own folder."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))


@pytest.fixture
def posix(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=False)


@pytest.fixture
def win(tmp_path: Path) -> Rig:
    """The Windows layout, which runs on every host (the POSIX one needs symlinks)."""
    return Rig(tmp_path, windows=True)


def context(
    rig: Rig,
    data: Path,
    *,
    answers: tuple[str, ...] = (),
    running: bool = False,
    tty: bool = True,
    **fields: Any,
) -> tuple[LifecycleContext, list[str]]:
    prompts: list[str] = []
    replies = iter(answers)

    def read(prompt: str) -> str:
        prompts.append(prompt)
        return next(replies)

    ctx = LifecycleContext(
        host=rig.host,
        data_dir=data,
        running=lambda: running,
        read=read,
        tty=tty,
        out=rig.lines.append,
        **fields,
    )
    return ctx, prompts


def flat(text: str) -> str:
    """The screen with its line breaks undone (a long path wraps at the width)."""
    return " ".join(text.split())


def update_screen(
    rig: Rig, tmp_path: Path, *, check: bool = False, **fields: Any
) -> tuple[int, str]:
    ui, buffer = make_ui()
    ctx, _ = context(rig, tmp_path / "data", **fields)
    code = run_update(ui, ctx, check=check)
    return code, buffer.getvalue()


# --- update --------------------------------------------------------------------------------------


def test_update_says_what_changed_and_what_to_check(posix: Rig, tmp_path: Path) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=2, heads=(OLD, NEW))
    code, out = update_screen(posix, tmp_path)
    assert code == 0
    assert out.splitlines()[0] == f"✓ John AI is updated (2 new changes, {OLD[:7]} → {NEW[:7]})."
    assert "john doctor checks that everything works." in out
    assert not leaks(out)
    assert_snapshot("update_done", out)


def test_update_when_nothing_is_new_says_so(posix: Rig, tmp_path: Path) -> None:
    posix.installed(commit=NEW)
    git_state(posix, behind=0)
    code, out = update_screen(posix, tmp_path)
    assert code == 0 and out == f"✓ John AI is up to date. ({NEW[:7]})\n"


def test_update_tells_a_running_john_to_restart_and_never_opens_the_database(
    win: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win.installed(commit=OLD)
    git_state(win, behind=1, heads=(OLD, NEW))

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("john update must not open the database")

    monkeypatch.setattr("pa.db.store.open_store", forbidden)
    monkeypatch.setattr("pa.db.connection.Database", forbidden)
    monkeypatch.setattr("pa.db.store.Database", forbidden)
    _, out = update_screen(win, tmp_path, running=True)
    text = flat(out)
    assert "John AI is running and must be restarted to finish the update." in text
    assert "Your data is backed up and upgraded at the next start." in text
    assert "keeps running the old version" not in text


def test_update_when_john_is_not_running_adds_no_restart_line(win: Rig, tmp_path: Path) -> None:
    win.installed(commit=OLD)
    git_state(win, behind=1, heads=(OLD, NEW))
    _, out = update_screen(win, tmp_path, running=False)
    assert "restarted" not in out and "running" not in out


def test_update_check_reports_without_changing_anything(posix: Rig, tmp_path: Path) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=3, heads=(OLD,))
    code, out = update_screen(posix, tmp_path, check=True)
    assert code == 0 and "A newer version of John AI is available (3 new changes)." in out
    assert "john update" in out
    assert not posix.runner.named("merge") and not any("pip" in c for c in posix.runner.calls)
    git_state(posix, behind=0)
    assert update_screen(posix, tmp_path, check=True)[1].startswith("✓ John AI is up to date.")


REFUSALS = {
    "not_installed": (UpdateProblem.NOT_INSTALLED, "was not set up by the installer"),
    "wrong_branch": (UpdateProblem.WRONG_BRANCH, "not on the branch it follows (main)"),
    "dirty": (UpdateProblem.DIRTY, "has changes of its own"),
    "not_git": (UpdateProblem.NOT_GIT, "not a git checkout"),
    "fetch": (UpdateProblem.FETCH_FAILED, "could not reach"),
    "not_ff": (UpdateProblem.NOT_FAST_FORWARD, "does not follow on"),
    "install": (UpdateProblem.INSTALL_FAILED, "could not be installed"),
    "gone": (UpdateProblem.SOURCE_GONE, "is gone"),
    "remote_changed": (UpdateProblem.REMOTE_CHANGED, "different address"),
    "remote_none": (UpdateProblem.REMOTE_NOT_HTTPS, "only updates from an https address"),
}


def arrange(rig: Rig, case: str) -> None:
    if case == "not_installed":
        return
    rig.installed(commit=OLD)
    if case == "wrong_branch":
        git_state(rig, branch="feature-x", behind=1)
    elif case == "dirty":
        git_state(rig, dirty=" M a\n", behind=1)
    elif case == "remote_changed":
        git_state(rig, behind=1, remote="https://elsewhere.example/x.git")
    elif case == "remote_none":
        rig.installed(commit=OLD, remote=None)
        git_state(rig, behind=1)
    elif case == "not_git":
        (rig.repo / ".git").rmdir()
    elif case == "gone":
        import shutil

        shutil.rmtree(rig.repo)
    else:
        git_state(rig, behind=1, heads=(OLD, NEW))
        if case == "fetch":
            rig.runner.rules.insert(0, (lambda a: "fetch" in a, install.Ran(128)))
        if case == "not_ff":
            rig.runner.rules.insert(0, (lambda a: "merge" in a, install.Ran(1)))
        if case == "install":
            rig.runner.rules.insert(0, (lambda a: "--require-hashes" in a, install.Ran(1)))


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_every_refusal_says_what_happened_and_gives_one_fix(
    posix: Rig, tmp_path: Path, case: str
) -> None:
    problem, words = REFUSALS[case]
    arrange(posix, case)
    code, out = update_screen(posix, tmp_path)
    assert code == 1 and out.startswith("✗ ") and words in out
    assert out.count("→") == 1  # exactly one fix line
    assert not leaks(out)
    assert problem.value not in out  # the category is for --verbose only


def test_the_wrong_branch_fix_is_the_exact_switch_command(posix: Rig, tmp_path: Path) -> None:
    posix.installed()
    git_state(posix, branch="feature-x")
    _, out = update_screen(posix, tmp_path)
    assert f'→ git -C "{posix.repo}" switch main' in flat(out)
    assert_snapshot("update_wrong_branch", out.replace(str(posix.repo), "/home/me/john-ai"))


def test_a_developer_checkout_is_told_so_and_nothing_runs(posix: Rig, tmp_path: Path) -> None:
    code, out = update_screen(posix, tmp_path)
    assert code == 1 and "scripts/install.sh" in out and posix.runner.calls == []


def test_update_json_is_one_document_with_no_paths(posix: Rig, tmp_path: Path) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=1, heads=(OLD, NEW))
    ui, _ = make_ui()
    ctx, _ = context(posix, tmp_path / "data", as_json=True)
    assert run_update(ui, ctx) == 0
    document = json.loads(posix.lines[-1])
    assert document == {
        "schema": 1, "ok": True, "problem": None, "branch": "main", "behind": 1,
        "updated": True, "checked_only": False,
    }  # fmt: skip
    assert str(posix.repo) not in posix.lines[-1]


def test_the_update_verb_exists_and_its_help_is_clean(capsys: pytest.CaptureFixture[str]) -> None:
    from pa.app import build_parser

    with pytest.raises(SystemExit):
        build_parser("john").parse_args(["update", "--help"])
    out = capsys.readouterr().out
    assert "--check" in out and not leaks(out)


# --- uninstall -----------------------------------------------------------------------------------


def installed_rig(tmp_path: Path, *, windows: bool = False) -> tuple[Rig, Path]:
    rig = Rig(tmp_path, windows=windows)
    healthy(rig)
    data = tmp_path / "data"
    data.mkdir()
    (data / "pa.db").write_text("owner data", encoding="utf-8")
    return rig, data


def uninstall_screen(
    rig: Rig, data: Path, *answers: str, **fields: Any
) -> tuple[int, str, list[str]]:
    ui, buffer = make_ui()
    ctx, prompts = context(rig, data, answers=answers, **fields)
    return run_uninstall(ui, ctx), buffer.getvalue(), prompts


def test_uninstall_asks_with_a_default_of_no_and_changes_nothing_on_enter(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, out, prompts = uninstall_screen(rig, data, "")
    assert code == 1 and "Nothing was changed." in out
    assert prompts == ["Remove it? [y/N]: "]
    assert rig.layout.shim.is_symlink() and rig.layout.venv.exists()
    assert read_record(rig.layout.record) is not None


def test_uninstall_removes_the_command_and_keeps_the_data_by_default(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, out, prompts = uninstall_screen(rig, data, "y")
    assert code == 0 and "John AI is removed from this computer." in out
    assert f"Your data is still in {data}." in flat(out)
    assert len(prompts) == 1  # no data question without --delete-data
    assert not rig.layout.shim.is_symlink() and not rig.layout.venv.exists()
    assert not rig.layout.record.exists()
    assert (data / "pa.db").read_text(encoding="utf-8") == "owner data"
    assert not leaks(out)
    assert_snapshot("uninstall_done", out.replace(str(data), "/data/john"))


def test_uninstall_yes_skips_the_first_question_only(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, _, prompts = uninstall_screen(rig, data, yes=True)
    assert code == 0 and prompts == [] and (data / "pa.db").exists()


def test_delete_data_asks_its_own_question_naming_the_folder_and_yes_does_not_answer_it(
    tmp_path: Path,
) -> None:
    rig, data = installed_rig(tmp_path)
    code, out, prompts = uninstall_screen(rig, data, "n", yes=True, delete_data=True)
    assert code == 0 and prompts == ["Delete the data too? [y/N]: "]
    assert f"Delete all of John AI's data in {data}?" in flat(out)
    assert (data / "pa.db").exists() and "The data stays." in out


def test_delete_data_deletes_only_after_its_own_yes(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, out, prompts = uninstall_screen(rig, data, "y", "y", delete_data=True)
    assert code == 0 and len(prompts) == 2
    assert not data.exists() and "The data folder is deleted." in out


def test_delete_data_without_a_terminal_is_refused_even_with_yes(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, _, _ = uninstall_screen(rig, data, tty=False, yes=True, delete_data=True)
    assert code == 1 and (data / "pa.db").exists() and rig.layout.venv.exists()


def test_uninstall_without_a_terminal_and_without_yes_is_refused(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, _, prompts = uninstall_screen(rig, data, tty=False)
    assert code == 1 and prompts == [] and rig.layout.venv.exists()


@pytest.mark.parametrize("where", ["home", "root", "install", "checkout"])
def test_delete_data_refuses_a_folder_that_is_not_a_folder_of_its_own(
    tmp_path: Path, where: str
) -> None:
    rig, _ = installed_rig(tmp_path)
    target = {
        "home": rig.home,
        "root": Path(rig.home.anchor),
        "install": rig.layout.root,
        "checkout": rig.repo.parent,
    }[where]
    code, out, prompts = uninstall_screen(rig, target, "y", yes=True, delete_data=True)
    assert code == 1 and prompts == [] and "will not delete that folder" in out
    assert rig.layout.venv.exists()


def test_uninstall_refuses_while_john_runs(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    code, out, _ = uninstall_screen(rig, data, "y", running=True)
    assert code == 1 and "is running" in out and rig.layout.venv.exists()


def test_uninstall_of_a_developer_checkout_has_nothing_to_remove(tmp_path: Path) -> None:
    rig = Rig(tmp_path, windows=False)
    code, out, _ = uninstall_screen(rig, tmp_path / "data")
    assert code == 0 and "nothing to remove" in out


def test_uninstall_on_windows_removes_the_scheduled_task_through_the_service_runner(
    tmp_path: Path,
) -> None:
    rig, data = installed_rig(tmp_path, windows=True)
    helper = rig.repo / "src" / "pa" / "ops"
    helper.mkdir(parents=True)
    (helper / "install.py").write_text("", encoding="utf-8")
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    assert "John AI" in fake.tasks
    fake.calls.clear()
    code, out, _ = uninstall_screen(rig, data, "y", service=where)
    assert code == 0 and "John AI" not in fake.tasks
    assert fake.only("/Delete") == [service.delete_argv()]
    assert "The autostart task is gone too." in out
    assert "Credential Manager" in out
    assert rig.spawner.calls  # the environment is removed after this process ends
    assert "The last files go a few seconds after this window closes." in out


def test_uninstall_goes_on_when_the_task_belongs_to_someone_else(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path, windows=True)
    fake = FakeSchtasks()
    where = host(fake, tmp_path)
    service.install(where, DATA)
    fake.tasks["John AI"] = fake.tasks["John AI"].replace(
        "John AI: starts", "Somebody else's task: starts"
    )
    code, out, _ = uninstall_screen(rig, data, "y", service=where)
    assert code == 0 and "The autostart task could not be removed." in out
    assert "John AI" in fake.tasks and not fake.only("/Delete")


# --- the autostart finds the installed command ----------------------------------------------------


def test_the_autostart_starts_the_installers_own_john_exe(tmp_path: Path) -> None:
    """The layout the installer writes is the one `john service install` looks for: with no other
    `john` around, the task runs the environment's `john.exe`, not a checkout and not a shim."""
    base = r"C:\Users\Zoë Müller\AppData\Local"
    layout = install.layout_for(windows=True, environ={"LOCALAPPDATA": base}, home=tmp_path)
    known = {PureWindowsPath(str(p)) for p in (layout.record, layout.program, layout.shim, DATA)}
    where = host(
        FakeSchtasks(),
        tmp_path,
        argv0=r"C:\Python312\python.exe",  # whatever started this process is not a john
        exists=lambda path: PureWindowsPath(path) in known,
        environ={**{"USERPROFILE": r"C:\Users\Zoë Müller", "ProgramFiles": r"C:\Program Files"},
                 "LOCALAPPDATA": base},
    )  # fmt: skip
    spec = service.build_spec(where, DATA)
    assert PureWindowsPath(spec.command.strip('"')) == PureWindowsPath(str(layout.program))
    assert spec.arguments == "run" and ACCOUNT in spec.user


# --- delete-data safety (security review, item 4) -------------------------------------------------


def test_delete_data_refuses_a_folder_above_the_home_folder_and_one_with_no_john_ai_files(
    tmp_path: Path,
) -> None:
    rig, _ = installed_rig(tmp_path)
    bystander = tmp_path / "Documents"
    bystander.mkdir()
    (bystander / "thesis.docx").write_text("mine", encoding="utf-8")
    for target in (rig.home.parent, bystander):
        code, out, prompts = uninstall_screen(rig, target, "y", yes=True, delete_data=True)
        assert code == 1 and prompts == [] and "will not delete that folder" in out
    assert (bystander / "thesis.docx").exists() and rig.layout.venv.exists()


def test_delete_data_accepts_the_default_data_folder_even_before_it_holds_a_database(
    tmp_path: Path,
) -> None:
    rig, _ = installed_rig(tmp_path)
    default = tmp_path / "default-data"
    default.mkdir()
    (default / "settings-note.txt").write_text("x", encoding="utf-8")
    code, _, prompts = uninstall_screen(
        rig, default, "y", yes=True, delete_data=True, default_data=default
    )
    assert code == 0 and len(prompts) == 1 and not default.exists()


def test_delete_data_removes_the_resolved_folder_not_a_link_to_it(tmp_path: Path) -> None:
    rig, data = installed_rig(tmp_path)
    link = tmp_path / "shortcut"
    link.symlink_to(data, target_is_directory=True)
    code, out, _ = uninstall_screen(rig, link, "y", yes=True, delete_data=True)
    assert code == 0 and not data.exists()
    assert str(data) in " ".join(out.split())  # the question named the real folder


def test_delete_data_with_a_marker_file_is_accepted_without_being_the_default(
    tmp_path: Path,
) -> None:
    rig, _ = installed_rig(tmp_path)
    other = tmp_path / "moved-data"
    (other / "logs").mkdir(parents=True)
    (other / "logs" / "john.log").write_text("area=run", encoding="utf-8")
    code, _, _ = uninstall_screen(rig, other, "y", yes=True, delete_data=True)
    assert code == 0 and not other.exists()


def test_uninstall_says_when_the_user_path_could_not_be_changed(tmp_path: Path) -> None:
    from tests.unit.test_install_security import BrokenRegistry

    rig, data = installed_rig(tmp_path, windows=True)
    rig.host.user_path = BrokenRegistry()
    fake = FakeSchtasks()
    code, out, _ = uninstall_screen(rig, data, "y", service=host(fake, tmp_path))
    assert code == 0 and "could not change your user PATH" in out
    assert "JohnAI\\bin" in out
    for call in rig.spawner.calls:
        import shutil

        shutil.rmtree(Path(call[2]).parent, ignore_errors=True)
