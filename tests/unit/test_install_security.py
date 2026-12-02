"""D11.5 security review: what the installer, `john update` and `john uninstall` refuse to trust.

Each test names the item of the review it pins and fails without the fix. Process behaviour is
tested with real child processes where that is the point (a planted module, a git hook); the rest
runs over the fake runner of `test_install.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from tests.unit.test_install import NEW, OLD, REMOTE, VERSION, Ran, Rig, git_state

from pa.ops import install
from pa.ops.install import (
    Git,
    InstallHost,
    InstallRecord,
    UpdateProblem,
    add_to_path,
    child_environment,
    environment_problem,
    install_steps,
    path_with,
    path_without,
    read_record,
    reinstall_steps,
    removable,
    remove_install,
    resolve_executable,
    run_install,
    run_process,
    update,
)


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
def windows(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=True)


# --- 1. the hashed build path ---------------------------------------------------------------------


def test_every_pip_call_ignores_pip_variables_and_config_files(posix: Rig) -> None:
    for step in install_steps(posix.layout, posix.repo, "x", recreate=False):
        if "pip" in step.argv:
            assert "--isolated" in step.argv, step.name


def test_the_libraries_and_the_build_tool_are_wheels_only(posix: Rig) -> None:
    steps = {s.name: s for s in reinstall_steps(posix.layout, posix.repo)}
    assert "--only-binary=:all:" in steps["dependencies"].argv
    assert "--only-binary=:all:" in steps["build"].argv
    # the project is the one thing built from source, by the backend installed before it
    assert "--only-binary=:all:" not in steps["project"].argv
    assert "--no-build-isolation" in steps["project"].argv


def test_the_build_tool_is_the_first_package_installed(posix: Rig) -> None:
    names = [s.name for s in reinstall_steps(posix.layout, posix.repo)]
    assert names[:2] == ["build", "dependencies"]


# --- 2. children run isolated ---------------------------------------------------------------------


def test_every_python_the_installer_starts_runs_in_isolated_mode(posix: Rig) -> None:
    for step in install_steps(posix.layout, posix.repo, "/opt/python3.12", recreate=True):
        if step.name == "check":
            continue  # john itself, not a bare interpreter
        assert step.argv[1:3] == ("-I", "-m"), step.name


def test_the_install_steps_run_in_the_install_folder_not_where_the_owner_stood(
    posix: Rig,
) -> None:
    run_install(posix.host, posix.repo, onboard=True)
    for argv, cwd in posix.runner.cwds:
        if argv[0] != "git":
            assert cwd == posix.layout.root, argv
        else:
            assert cwd == posix.repo.resolve(), argv


def test_a_planted_pip_or_venv_in_the_working_folder_is_not_executed(tmp_path: Path) -> None:
    folder = tmp_path / "work"
    for name in ("pip", "venv"):
        (folder / name).mkdir(parents=True)
        (folder / name / "__init__.py").write_text("", encoding="utf-8")  # a regular package
        (folder / name / "__main__.py").write_text(
            f"open('planted-{name}', 'w').write('ran')\n", encoding="utf-8"
        )
    # without -I a module in the working folder wins: the plant works, so the test can fail
    subprocess.run(
        [sys.executable, "-m", "venv", "--help"], cwd=folder, capture_output=True, check=False
    )
    assert (folder / "planted-venv").exists()
    (folder / "planted-venv").unlink()
    for name in ("venv", "pip"):
        run_process([sys.executable, "-I", "-m", name, "--help"], capture=True, cwd=folder)
    assert not (folder / "planted-venv").exists() and not (folder / "planted-pip").exists()


def test_a_child_gets_no_pythonpath_pythonhome_or_git_redirect() -> None:
    base = {
        "PATH": "/usr/bin",
        "PYTHONPATH": "/evil",
        "PYTHONHOME": "/evil",
        "GIT_DIR": "/evil",
        "GIT_WORK_TREE": "/evil",
        "GIT_INDEX_FILE": "/evil",
        "GIT_CONFIG_GLOBAL": "/evil",
        "GIT_CONFIG_COUNT": "1",
        "git_config_system": "/evil",
        "HOME": "/home/me",
    }
    out = child_environment(base, windows=False)
    assert out == {"PATH": "/usr/bin", "HOME": "/home/me", "GIT_TERMINAL_PROMPT": "0"}


def test_a_real_child_process_sees_the_cleaned_environment_and_the_given_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", "/evil")
    monkeypatch.setenv("GIT_DIR", "/evil")
    code = "import os; print(os.getcwd(), os.environ.get('PYTHONPATH'), os.environ.get('GIT_DIR'))"
    done = run_process([sys.executable, "-c", code], capture=True, cwd=tmp_path)
    assert done.out.split() == [str(tmp_path.resolve()), "None", "None"]


# --- 7. where programs are looked up --------------------------------------------------------------


def test_windows_children_do_not_search_the_current_folder_for_programs() -> None:
    assert child_environment({}, windows=True)["NoDefaultCurrentDirectoryInExePath"] == "1"
    assert "NoDefaultCurrentDirectoryInExePath" not in child_environment({}, windows=False)


def test_a_program_is_resolved_to_an_absolute_path_and_never_from_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    real = tmp_path / "real"
    here.mkdir()
    real.mkdir()
    for folder in (here, real):
        tool = folder / "tool"
        tool.write_text("#!/bin/sh\n", encoding="utf-8")
        tool.chmod(0o755)
    monkeypatch.chdir(here)
    for search in (f"{os.pathsep}{real}", f".{os.pathsep}{real}", f"relative{os.pathsep}{real}"):
        assert resolve_executable("tool", search, windows=False) == str(real / "tool")
    assert resolve_executable("tool", ".", windows=False) is None
    assert resolve_executable("tool", "", windows=False) is None
    assert resolve_executable("./tool", str(real), windows=False) is None
    assert resolve_executable(str(real / "tool"), "", windows=False) == str(real / "tool")


def test_a_program_that_is_only_in_the_working_folder_is_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "git"
    planted.write_text("#!/bin/sh\necho planted > planted.txt\n", encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{os.pathsep}.")
    assert run_process(["git", "--version"], cwd=tmp_path) == Ran(127)
    assert not (tmp_path / "planted.txt").exists()


# --- 3. john update trusts only what the installer recorded ---------------------------------------


def test_the_installer_records_the_address_of_origin(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    record = read_record(posix.layout.record)
    assert record is not None and record.remote == REMOTE
    assert json.loads(posix.layout.record.read_text(encoding="utf-8"))["remote"] == REMOTE


def test_update_refuses_when_origin_is_no_longer_the_recorded_address(posix: Rig) -> None:
    posix.installed()
    git_state(posix, behind=1, remote="https://elsewhere.example/john-ai.git")
    result = update(posix.host)
    assert result.problem is UpdateProblem.REMOTE_CHANGED
    assert not posix.runner.named("fetch") and not posix.runner.named("merge")
    assert not any("pip" in c for c in posix.runner.calls)


@pytest.mark.parametrize(
    "remote",
    [None, "git@example.org:me/john-ai.git", "http://example.org/john-ai.git", "ssh://x/y"],
)
def test_update_refuses_a_remote_that_is_missing_or_not_https(
    posix: Rig, remote: str | None
) -> None:
    posix.installed(remote=remote)
    git_state(posix, behind=1, remote=remote or "")
    assert update(posix.host).problem is UpdateProblem.REMOTE_NOT_HTTPS
    assert not posix.runner.named("fetch")


def test_update_check_applies_the_same_trust(posix: Rig) -> None:
    posix.installed()
    git_state(posix, behind=1, remote="https://elsewhere.example/john-ai.git")
    assert update(posix.host, check_only=True).problem is UpdateProblem.REMOTE_CHANGED


def test_every_git_call_of_an_update_has_no_hooks_and_no_fsmonitor(posix: Rig) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=1, heads=(OLD, NEW))
    assert update(posix.host).problem is None
    calls = [c for c in posix.runner.calls if c[0] == "git"]
    assert len(calls) >= 6
    for call in calls:
        assert call[1] == "-c" and call[2].startswith("core.hooksPath=")
        assert call[3:5] == ("-c", "core.fsmonitor=false")
        assert call[5:7] == ("-C", str(posix.repo))
        hooks = Path(call[2].removeprefix("core.hooksPath="))
        assert hooks.name.startswith("john-hooks-") and posix.repo not in hooks.parents


def test_the_hooks_folder_is_a_fresh_empty_folder_that_is_removed_afterwards(posix: Rig) -> None:
    with Git(posix.host, posix.repo) as git:
        hooks = Path(git.argv("status")[2].removeprefix("core.hooksPath="))
        assert hooks.is_dir() and list(hooks.iterdir()) == []
    assert not hooks.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_hook_in_the_checkout_does_not_run_during_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real git: the fetch and merge of an update must not run the checkout's own hooks."""
    for name, value in (
        ("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.org"),
        ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.org"),
    ):  # fmt: skip
        monkeypatch.setenv(name, value)

    def run(*args: str, cwd: Path) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603, S607 - fixed calls in a temporary repository

    origin = tmp_path / "origin"
    origin.mkdir()
    run("init", "-q", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("1", encoding="utf-8")
    run("add", ".", cwd=origin)
    run("commit", "-q", "-m", "one", cwd=origin)
    clone = tmp_path / "clone"
    run("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    marker = tmp_path / "hook-ran"
    for hook in ("post-merge", "post-checkout", "reference-transaction"):
        path = clone / ".git" / "hooks" / hook
        path.write_text(f"#!/bin/sh\necho ran >> '{marker}'\n", encoding="utf-8")
        path.chmod(0o755)
    (origin / "a.txt").write_text("2", encoding="utf-8")
    run("commit", "-q", "-am", "two", cwd=origin)
    host = InstallHost(windows=False, home=tmp_path)
    with Git(host, clone) as git:
        assert git("fetch", "origin", "main").code == 0
        assert git("merge", "--ff-only", "origin/main").code == 0
    assert (clone / "a.txt").read_text(encoding="utf-8") == "2"  # the update did happen
    assert not marker.exists()  # and no hook ran
    run("merge", "--ff-only", "origin/main", cwd=clone)  # control: a plain git does run hooks
    (origin / "a.txt").write_text("3", encoding="utf-8")
    run("commit", "-q", "-am", "three", cwd=origin)
    run("fetch", "-q", "origin", "main", cwd=clone)
    run("merge", "-q", "--ff-only", "origin/main", cwd=clone)
    assert marker.exists()


def test_status_output_is_read_for_what_could_change_the_install() -> None:
    dirty = install._dirty  # pyright: ignore[reportPrivateUsage] - the rule under test
    assert not dirty("")
    assert not dirty("?? notes.txt\0?? scratch/x.py\0")  # untracked, outside what is built
    assert dirty("?? src/pa/extra.py\0")  # a stray file in the source tree is installed
    assert dirty("?? requirements/extra.txt\0")
    assert dirty("?? pyproject.toml\0")
    assert dirty(" M README.md\0")  # any change to a tracked file
    assert dirty("?? notes.txt\0A  src/new.py\0")


def test_update_treats_an_untracked_file_under_src_as_dirty_and_elsewhere_as_clean(
    posix: Rig,
) -> None:
    posix.installed(commit=OLD)
    git_state(posix, dirty="?? src/pa/planted.py\0", behind=1)
    assert update(posix.host).problem is UpdateProblem.DIRTY
    assert not posix.runner.named("fetch")
    git_state(posix, dirty="?? notes.txt\0", behind=1, heads=(OLD, NEW))
    assert update(posix.host).problem is None


# --- 5. the remove-later helper -------------------------------------------------------------------


def test_the_removal_helper_is_a_copy_made_now_and_does_not_need_the_checkout(
    windows: Rig,
) -> None:
    run_install(windows.host, windows.repo, onboard=False)
    layout = windows.layout
    layout.venv.mkdir(parents=True, exist_ok=True)
    record = read_record(layout.record)
    shutil.rmtree(windows.repo)  # the checkout is gone
    report = remove_install(windows.host, record)
    assert report.deferred
    (argv,) = windows.spawner.calls
    helper = Path(argv[2])
    assert helper.name == "install.py" and helper.parent.name.startswith("john-remove-")
    assert windows.repo not in helper.parents and layout.venv not in helper.parents
    assert helper.read_bytes() == Path(install.__file__).read_bytes()
    assert argv[1] == "-I"
    shutil.rmtree(helper.parent, ignore_errors=True)


def make_install_folder(base: Path, name: str = "JohnAI") -> tuple[Path, Path]:
    root = base / name
    (root / "venv").mkdir(parents=True)
    (root / "venv" / "pyvenv.cfg").write_text(f"version = {VERSION}\n", encoding="utf-8")
    (root / "install.json").write_text("{}", encoding="utf-8")
    return root / "venv", root / "install.json"


def test_only_a_real_venv_and_the_record_in_johns_own_folder_may_be_removed(
    tmp_path: Path,
) -> None:
    venv, record = make_install_folder(tmp_path)
    assert removable(venv) and removable(record)
    other, other_record = make_install_folder(tmp_path / "x", "Documents")
    assert not removable(other) and not removable(other_record)  # wrong parent
    assert removable(make_install_folder(tmp_path / "y", "john-ai")[0])
    stray = tmp_path / "JohnAI" / "data"
    stray.mkdir()
    assert not removable(stray)  # not one of the two names
    (tmp_path / "JohnAI" / "venv" / "pyvenv.cfg").unlink()
    assert not removable(venv)  # no pyvenv.cfg: not an environment


def link_folder(link: Path, target: Path) -> None:
    """A folder link to `target`: a symbolic link where this account may make one, else a
    junction. A Windows account without Developer Mode cannot make a symbolic link (WinError
    1314), but anyone can make a junction, so that is the link the guard has to refuse there."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("cannot create a symbolic link here")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def test_a_link_is_never_removed_as_the_venv(tmp_path: Path) -> None:
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "pyvenv.cfg").write_text("x", encoding="utf-8")
    (precious / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "JohnAI"
    root.mkdir()
    link_folder(root / "venv", precious)
    assert (root / "venv" / "pyvenv.cfg").is_file()  # the link resolves: only the guard refuses
    assert not removable(root / "venv")


def test_the_helper_deletes_what_it_validated_and_nothing_else(tmp_path: Path) -> None:
    venv, record = make_install_folder(tmp_path)
    keep = tmp_path / "Documents"
    keep.mkdir()
    (keep / "important.txt").write_text("keep", encoding="utf-8")
    dead_pid = 2**22 + 12345  # not a running process
    code = install._wait_and_remove(  # pyright: ignore[reportPrivateUsage] - the helper's body
        dead_pid, [venv, record, keep, tmp_path]
    )
    assert code == 0
    assert not venv.exists() and not record.exists()
    assert (keep / "important.txt").exists() and tmp_path.exists()


def test_the_helper_removes_its_own_temporary_folder_last(tmp_path: Path) -> None:
    venv, record = make_install_folder(tmp_path)
    own = tmp_path / "john-remove-abc"
    own.mkdir()
    install._wait_and_remove(  # pyright: ignore[reportPrivateUsage] - the helper's body
        2**22 + 1, [venv, record], own_folder=own
    )
    assert not own.exists()
    notmine = tmp_path / "Pictures"
    notmine.mkdir()
    install._wait_and_remove(  # pyright: ignore[reportPrivateUsage] - the helper's body
        2**22 + 1, [], own_folder=notmine
    )
    assert notmine.exists()  # only a folder named like its own is ever removed


# --- 8. the user PATH -----------------------------------------------------------------------------


def test_path_editing_keeps_empty_entries_as_they_were() -> None:
    env: dict[str, str] = {}
    added = Path("C:\\J\\bin")
    assert path_with("C:\\a;;C:\\b;", added, env) == "C:\\a;;C:\\b;;C:\\J\\bin"
    assert path_without("C:\\a;;C:\\J\\bin;C:\\b;", added, env) == "C:\\a;;C:\\b;"
    assert path_without("C:\\a;;C:\\b", added, env) is None


def test_a_folder_with_a_percent_sign_is_never_put_on_the_path(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "50%", windows=True) if (tmp_path / "50%").mkdir() is None else None
    assert rig is not None
    with pytest.raises(install.ShimError):
        add_to_path(rig.host, rig.layout)
    assert rig.path.writes == []
    assert run_install(rig.host, rig.repo, onboard=False) == 1
    assert rig.runner.calls == []  # refused before anything was installed


class BrokenRegistry:
    def read(self) -> str | None:
        raise PermissionError("registry")

    def write(self, value: str) -> None:
        raise PermissionError("registry")

    def announce(self) -> None:  # pragma: no cover - never reached
        raise AssertionError


def test_a_registry_that_cannot_be_read_does_not_stop_the_rest_of_the_removal(
    windows: Rig,
) -> None:
    run_install(windows.host, windows.repo, onboard=False)
    layout = windows.layout
    layout.venv.mkdir(parents=True, exist_ok=True)
    windows.host.user_path = BrokenRegistry()
    report = remove_install(windows.host, read_record(layout.record))
    assert report.path_error and not report.path
    assert report.shim and not layout.shim.exists()  # the rest went on
    assert report.deferred
    for call in windows.spawner.calls:
        shutil.rmtree(Path(call[2]).parent, ignore_errors=True)


# --- 9. the environment folder --------------------------------------------------------------------


def test_a_venv_that_is_a_link_is_never_cleared(posix: Rig) -> None:
    precious = posix.tmp / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep", encoding="utf-8")
    (precious / "pyvenv.cfg").write_text("version = 3.12.4\n", encoding="utf-8")  # looks real
    layout = posix.layout
    layout.root.mkdir(parents=True)
    layout.venv.symlink_to(precious, target_is_directory=True)
    assert environment_problem(layout) is not None
    assert run_install(posix.host, posix.repo, onboard=False) == 1
    assert posix.runner.calls == [] and (precious / "keep.txt").exists()


def test_a_folder_without_pyvenv_cfg_at_the_venv_path_is_not_an_environment(posix: Rig) -> None:
    layout = posix.layout
    layout.venv.mkdir(parents=True)
    (layout.venv / "my-notes.txt").write_text("mine", encoding="utf-8")
    assert "not a John AI environment" in (environment_problem(layout) or "")
    assert run_install(posix.host, posix.repo, onboard=False) == 1
    assert posix.runner.calls == [] and (layout.venv / "my-notes.txt").exists()


def test_a_real_environment_and_a_missing_one_are_fine(posix: Rig) -> None:
    layout = posix.layout
    assert environment_problem(layout) is None
    layout.venv.mkdir(parents=True)
    (layout.venv / "pyvenv.cfg").write_text(f"version = {VERSION}\n", encoding="utf-8")
    assert environment_problem(layout) is None


# --- 10. install.json -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source", ['C:\\x" /RL HIGHEST', "/a/b\nc", "/a/b\x00c", "/a/b\x1b[0m", 'x"']
)
def test_a_record_with_a_quote_or_control_character_in_the_source_is_not_trusted(
    posix: Rig, source: str
) -> None:
    posix.layout.record.parent.mkdir(parents=True)
    document = {"schema": 1, "source": source, "commit": None, "installed_at": "x", "python": "3"}
    posix.layout.record.write_text(json.dumps(document), encoding="utf-8")
    assert read_record(posix.layout.record) is None
    assert update(posix.host).problem is UpdateProblem.NOT_INSTALLED


def test_a_record_with_a_control_character_in_the_remote_is_not_trusted(posix: Rig) -> None:
    posix.layout.record.parent.mkdir(parents=True)
    document = {
        "schema": 1, "source": str(posix.repo), "commit": None, "installed_at": "x",
        "python": "3", "remote": "https://example.org/\x1b[31m",
    }  # fmt: skip
    posix.layout.record.write_text(json.dumps(document), encoding="utf-8")
    assert read_record(posix.layout.record) is None


def test_a_record_survives_a_round_trip_with_its_remote(posix: Rig) -> None:
    posix.installed()
    record = read_record(posix.layout.record)
    assert record == InstallRecord(
        str(posix.repo), OLD, "2026-10-30T08:00:00Z", VERSION, "main", REMOTE
    )


def test_audit4_15_the_helper_keeps_deleting_after_a_partial_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, record = make_install_folder(tmp_path)
    real, calls = install.shutil.rmtree, []

    def partial(path: Path, ignore_errors: bool = False) -> None:
        calls.append(path)
        if len(calls) == 1:  # a locked file: the config goes, the folder stays
            (path / "pyvenv.cfg").unlink()
            return
        real(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(install.shutil, "rmtree", partial)
    monkeypatch.setattr(install.time, "sleep", lambda _s: None)
    install._wait_and_remove(2**22 + 7, [venv, record])  # pyright: ignore[reportPrivateUsage] - the helper's body
    assert not venv.exists() and len(calls) == 2
