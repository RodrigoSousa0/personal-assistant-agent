"""D11.5: the installer's shared logic, offline, over a fake process runner and a fake user PATH.

Nothing here starts git, pip or a Python: the runner records every argument list, so the tests
assert the exact commands, their order, and that nothing outside the owner's own profile (the
machine PATH, a shell string, uv) is ever involved. The layout is built on real files under
`tmp_path` for both operating systems; only the names differ.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath

import pytest

from pa.ops import install
from pa.ops.install import (
    InstallHost,
    InstallIssue,
    InstallRecord,
    Ran,
    UpdateProblem,
    inspect_install,
    install_steps,
    layout_for,
    owner_command,
    path_with,
    path_without,
    read_record,
    remove_install,
    run_install,
    update,
)

REMOTE = "https://example.org/john-ai.git"
OLD = "a" * 40
NEW = "b" * 40
LOCK_TEXT = "# synthetic lock\nexample==1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"
BUILD_TEXT = "# synthetic build lock\nuv-build==0.13.6 \\\n    --hash=sha256:" + "1" * 64 + "\n"
VERSION = "3.12.4"


@pytest.fixture(autouse=True)
def _own_temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hooks folders and removal helpers made during a test go under the test's own folder."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))


class FakeRunner:
    """Records argument lists; answers from the first rule whose predicate matches."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.rules: list[tuple[Callable[[tuple[str, ...]], bool], Ran]] = []
        self.path_firsts: list[tuple[tuple[str, ...], str | None]] = []
        self.cwds: list[tuple[tuple[str, ...], Path | None]] = []
        self.heads: list[str] = []  # successive answers to `rev-parse HEAD`; the last repeats

    def when(self, *fragment: str, ran: Ran) -> None:
        """Answer `ran` to a call whose arguments contain `fragment` in order."""

        def matches(argv: tuple[str, ...]) -> bool:
            it = iter(argv)
            return all(word in it for word in fragment)

        self.rules.append((matches, ran))

    def __call__(
        self,
        argv: Sequence[str],
        *,
        capture: bool = False,
        timeout: float | None = None,
        path_first: str | None = None,
        cwd: Path | None = None,
    ) -> Ran:
        self.path_firsts.append((tuple(argv), path_first))
        self.cwds.append((tuple(argv), cwd))
        call = tuple(argv)
        self.calls.append(call)
        if self.heads and "rev-parse" in call and "HEAD" in call:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            return Ran(0, head + "\n")
        for matches, ran in self.rules:
            if matches(call):
                return ran
        return Ran(0, "")

    def named(self, *fragment: str) -> list[tuple[str, ...]]:
        return [c for c in self.calls if all(word in c for word in fragment)]


class FakeUserPath:
    def __init__(self, value: str | None = None) -> None:
        self.value = value
        self.writes: list[str] = []
        self.announced = 0

    def read(self) -> str | None:
        return self.value

    def write(self, value: str) -> None:
        self.value = value
        self.writes.append(value)

    def announce(self) -> None:
        self.announced += 1


class Spawner:
    def __init__(self, ok: bool = True) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.ok = ok

    def __call__(self, argv: Sequence[str]) -> bool:
        self.calls.append(tuple(argv))
        return self.ok


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "checkout"
    (repo / "requirements").mkdir(parents=True)
    (repo / "requirements" / "john.lock.txt").write_text(LOCK_TEXT, encoding="utf-8")
    (repo / "requirements" / "john-build.lock.txt").write_text(BUILD_TEXT, encoding="utf-8")
    (repo / ".git").mkdir()
    return repo


class Rig:
    def __init__(self, tmp_path: Path, *, windows: bool, version: str = VERSION) -> None:
        if not windows and sys.platform == "win32":
            pytest.skip("the POSIX layout needs symlinks, which are not guaranteed here")
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir(exist_ok=True)
        self.local = tmp_path / "AppData" / "Local"
        self.runner = FakeRunner()
        self.path = FakeUserPath("C:\\Windows;C:\\Tools")
        self.spawner = Spawner()
        self.lines: list[str] = []
        self.repo = make_repo(tmp_path)
        self.runner.when("rev-parse", "HEAD", ran=Ran(0, NEW + "\n"))
        self.runner.when("remote", "get-url", ran=Ran(0, REMOTE + "\n"))
        self.runner.when("--version", ran=Ran(0, "John AI 0.1.0 (Python 3.12.4)\n"))
        environ = {"LOCALAPPDATA": str(self.local), "PATH": ""} if windows else {"PATH": ""}
        self.host = InstallHost(
            windows=windows,
            environ=environ,
            home=self.home,
            run=self.runner,
            user_path=self.path,
            spawn=self.spawner,
            which=lambda _name: None,
            now=lambda: datetime(2026, 11, 1, 9, 30, tzinfo=UTC),
            say=self.lines.append,
            ask=lambda _prompt: "",
            python_executable="/opt/python3.12",
            python_version=version,
            pid=4242,
        )

    @property
    def layout(self) -> install.Layout:
        return self.host.layout()

    def installed(
        self, *, commit: str | None = OLD, channel: str = "main", remote: str | None = REMOTE
    ) -> None:
        layout = self.layout
        layout.record.parent.mkdir(parents=True, exist_ok=True)
        layout.record.write_text(
            InstallRecord(
                str(self.repo), commit, "2026-10-30T08:00:00Z", VERSION, channel, remote
            ).to_json(),
            encoding="utf-8",
        )

    def said(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def posix(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=False)


@pytest.fixture
def windows(tmp_path: Path) -> Rig:
    return Rig(tmp_path, windows=True)


# --- the name -------------------------------------------------------------------------------------


def test_the_owner_command_is_john_and_nothing_else() -> None:
    assert owner_command() == "john"
    assert owner_command("onboard", "telegram") == "john onboard telegram"
    assert install.install_command(windows=True) == "scripts\\install.ps1"
    assert install.install_command(windows=False) == "scripts/install.sh"


# --- the layout the autostart already expects -----------------------------------------------------


def test_the_windows_layout_is_the_one_the_autostart_looks_for(tmp_path: Path) -> None:
    from pa.ops.service import INSTALL_DIR, INSTALL_RECORD, ServiceHost, _recorded_install  # pyright: ignore[reportPrivateUsage] - the contract under test

    base = "C:\\Users\\demo\\AppData\\Local"
    layout = layout_for(windows=True, environ={"LOCALAPPDATA": base}, home=tmp_path)
    host = ServiceHost(exists=lambda path: path.endswith(INSTALL_RECORD))
    wanted = _recorded_install(host, {"LOCALAPPDATA": base})
    assert [PureWindowsPath(str(layout.program)), PureWindowsPath(str(layout.shim))] == [
        PureWindowsPath(p) for p in wanted
    ]
    assert layout.root.name == INSTALL_DIR and layout.record.name == INSTALL_RECORD


def test_the_posix_layout_is_private_under_the_users_share_folder(tmp_path: Path) -> None:
    layout = layout_for(windows=False, environ={}, home=tmp_path)
    assert layout.root == tmp_path / ".local" / "share" / "john-ai"
    assert layout.python == layout.root / "venv" / "bin" / "python"
    assert layout.shim == tmp_path / ".local" / "bin" / "john"


# --- the exact commands ---------------------------------------------------------------------------


def test_the_steps_are_venv_build_tool_libraries_project_cleanup_and_a_check(posix: Rig) -> None:
    layout = posix.layout
    steps = install_steps(layout, posix.repo, "/opt/python3.12", recreate=False)
    py = str(layout.python)
    options = ("--isolated", "--disable-pip-version-check", "--no-input", "--quiet")
    pip = ("-I", "-m", "pip", "install", *options)
    hashed = (py, *pip, "--require-hashes", "--only-binary=:all:", "--no-deps", "-r")
    assert [s.argv for s in steps] == [
        ("/opt/python3.12", "-I", "-m", "venv", str(layout.venv)),
        (*hashed, str(posix.repo / "requirements/john-build.lock.txt")),
        (*hashed, str(posix.repo / "requirements/john.lock.txt")),
        (py, *pip, "--no-deps", "--no-build-isolation", "--force-reinstall", str(posix.repo)),
        (py, "-I", "-m", "pip", "uninstall", "--isolated", "--yes", "--quiet", "uv-build"),
        (str(layout.program), "--version"),
    ]
    assert [s.name for s in steps] == [
        "environment", "build", "dependencies", "project", "cleanup", "check",
    ]  # fmt: skip
    project = steps[3]
    assert "-e" not in project.argv and "--editable" not in project.argv


def test_the_build_tool_is_installed_before_the_project_and_the_project_never_isolates(
    posix: Rig,
) -> None:
    """With `--no-build-isolation` pip fetches no build requirement of its own, so the backend
    must already be in the environment (from the hashed file) when the project is built."""
    steps = {s.name: s for s in install_steps(posix.layout, posix.repo, "x", recreate=False)}
    names = [s.name for s in install_steps(posix.layout, posix.repo, "x", recreate=False)]
    assert names.index("build") < names.index("project")
    assert "--no-build-isolation" in steps["project"].argv
    assert steps["build"].argv[-1].endswith("john-build.lock.txt")


def test_the_project_is_built_with_the_environments_scripts_folder_first_on_path(
    posix: Rig,
) -> None:
    """The backend finds its program on PATH; pip's isolated build environment used to arrange
    that and `--no-build-isolation` does not, so exactly that one step gets the folder."""
    run_install(posix.host, posix.repo, onboard=False)
    isolated = [first for argv, first in posix.runner.path_firsts if "--no-build-isolation" in argv]
    others = [
        first for argv, first in posix.runner.path_firsts if "--no-build-isolation" not in argv
    ]
    assert isolated == [str(posix.layout.python.parent)]
    assert all(first is None for first in others)


def test_no_pip_step_installs_anything_without_a_hash_check(posix: Rig) -> None:
    """Every `pip install` either demands hashes for what it fetches, or fetches nothing: the
    project step has no dependencies (`--no-deps`), no isolated build environment, and installs a
    local folder."""
    steps = install_steps(posix.layout, posix.repo, "x", recreate=False)
    for step in steps:
        argv = step.argv
        if "pip" not in argv or "install" not in argv:
            continue
        hashed = "--require-hashes" in argv
        local_only = "--no-deps" in argv and "--no-build-isolation" in argv
        assert hashed or local_only, step.name
        assert "--no-deps" in argv, step.name  # pip never resolves anything itself
        assert "--index-url" not in argv and "--extra-index-url" not in argv
        assert not any(a.startswith(("http://", "https://", "git+")) for a in argv)
        if hashed:
            assert argv[-2] == "-r" and argv[-1].endswith(".lock.txt"), step.name


def test_recreating_an_environment_clears_it_first(posix: Rig) -> None:
    steps = install_steps(posix.layout, posix.repo, "/opt/python3.12", recreate=True)
    assert steps[0].argv[-2:] == ("--clear", str(posix.layout.venv))


@pytest.mark.parametrize("windows", [False, True])
def test_no_command_the_installer_runs_mentions_uv(tmp_path: Path, windows: bool) -> None:
    rig = Rig(tmp_path, windows=windows)
    assert run_install(rig.host, rig.repo) == 0
    words = {w.lower() for call in rig.runner.calls for w in call} | {
        part.lower() for call in rig.runner.calls for w in call for part in Path(w).parts
    }
    assert not {w for w in words if w in {"uv", "uv.exe", "uvx"}}
    # the build backend is the one package with uv in its name: fetched with hashes, then removed
    named = [call for call in rig.runner.calls if "uv-build" in call]
    assert [call[call.index("pip") + 1] for call in named] == ["uninstall"]
    assert "uv" not in rig.said().lower().split()
    assert all(
        call[0] != "sh" and call[0] != "cmd" for call in rig.runner.calls
    )  # no shell strings


# --- install, POSIX -------------------------------------------------------------------------------


def test_install_runs_the_steps_in_order_and_ends_in_onboarding(posix: Rig) -> None:
    assert run_install(posix.host, posix.repo) == 0
    layout = posix.layout
    kinds = [call for call in posix.runner.calls if call[0] != "git"]
    assert kinds[0][:4] == ("/opt/python3.12", "-I", "-m", "venv")
    assert "--require-hashes" in kinds[1] and kinds[1][-1].endswith("john-build.lock.txt")
    assert "--require-hashes" in kinds[2] and kinds[2][-1].endswith("john.lock.txt")
    assert kinds[3][-1] == str(posix.repo) and "--no-build-isolation" in kinds[3]
    assert kinds[4][-1] == "uv-build" and "uninstall" in kinds[4]
    assert kinds[5] == (str(layout.program), "--version")
    assert kinds[6] == (str(layout.program), "onboard")
    assert len(kinds) == 7
    assert posix.lines[-1] == "Installed. From now on, type john."


def test_install_links_john_into_the_users_bin_folder(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    layout = posix.layout
    assert layout.shim.is_symlink() and layout.shim.readlink() == layout.program
    assert any("export PATH" in line for line in posix.lines)  # ~/.local/bin is not on PATH here


def test_install_records_where_it_came_from_and_which_branch_update_follows(posix: Rig) -> None:
    run_install(posix.host, posix.repo, branch="release", onboard=False)
    record = read_record(posix.layout.record)
    assert record == InstallRecord(
        str(posix.repo.resolve()), NEW, "2026-11-01T09:30:00Z", VERSION, "release", REMOTE
    )
    assert json.loads(posix.layout.record.read_text(encoding="utf-8"))["channel"] == "release"


def test_the_default_branch_to_follow_is_main(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    record = read_record(posix.layout.record)
    assert record is not None and record.channel == "main"


def test_no_onboard_skips_onboarding(posix: Rig) -> None:
    assert run_install(posix.host, posix.repo, onboard=False) == 0
    assert not posix.runner.named("onboard")
    assert posix.lines[-1] == "Installed. From now on, type john."


def test_an_unfinished_onboarding_does_not_undo_the_install(posix: Rig) -> None:
    posix.runner.when("onboard", ran=Ran(1))
    assert run_install(posix.host, posix.repo) == 0
    assert "Setup is not finished. Continue with: john onboard" in posix.lines
    assert read_record(posix.layout.record) is not None


def test_a_second_run_changes_nothing_that_matters(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    first = posix.layout.record.read_text(encoding="utf-8")
    posix.runner.calls.clear()
    assert run_install(posix.host, posix.repo, onboard=False) == 0
    assert posix.layout.record.read_text(encoding="utf-8") == first
    assert posix.layout.shim.is_symlink()
    assert not any("--clear" in call for call in posix.runner.calls)


def test_an_environment_built_by_another_python_is_rebuilt(posix: Rig) -> None:
    layout = posix.layout
    layout.python.parent.mkdir(parents=True)
    layout.python.write_text("", encoding="utf-8")
    (layout.venv / "pyvenv.cfg").write_text("version = 3.12.1\n", encoding="utf-8")
    run_install(posix.host, posix.repo, onboard=False)
    assert "--clear" in posix.runner.calls[0]


def test_an_environment_built_by_the_same_python_is_reused(posix: Rig) -> None:
    layout = posix.layout
    layout.python.parent.mkdir(parents=True)
    layout.python.write_text("", encoding="utf-8")
    (layout.venv / "pyvenv.cfg").write_text(f"version = {VERSION}\n", encoding="utf-8")
    run_install(posix.host, posix.repo, onboard=False)
    assert "--clear" not in posix.runner.calls[0]


def test_a_failing_step_stops_the_install_and_leaves_no_half_install(posix: Rig) -> None:
    posix.runner.when("--require-hashes", ran=Ran(1))
    assert run_install(posix.host, posix.repo) == 1
    assert not posix.layout.shim.exists() and not posix.layout.shim.is_symlink()
    assert not posix.layout.record.exists()
    assert not posix.runner.named("onboard")
    assert "scripts/install.sh" in posix.said()


def test_a_file_that_is_not_johns_at_the_shim_path_is_left_alone(posix: Rig) -> None:
    layout = posix.layout
    layout.bin_dir.mkdir(parents=True)
    layout.shim.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    assert run_install(posix.host, posix.repo, onboard=False) == 1
    assert layout.shim.read_text(encoding="utf-8").startswith("#!/bin/sh")
    assert not layout.record.exists()


def test_a_python_that_is_not_3_12_is_refused_before_anything_runs(tmp_path: Path) -> None:
    rig = Rig(tmp_path, windows=False, version="3.13.1")
    assert run_install(rig.host, rig.repo) == 1
    assert rig.runner.calls == []
    assert "Python 3.12" in rig.said()


def test_a_folder_that_is_not_a_checkout_is_refused(posix: Rig, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run_install(posix.host, empty) == 1
    assert posix.runner.calls == []


@pytest.mark.parametrize("branch", ["--upload-pack=x", "a b", "../x", "", "x\n", "-f", "a..b"])
def test_a_branch_that_git_could_read_as_an_option_is_refused(posix: Rig, branch: str) -> None:
    assert run_install(posix.host, posix.repo, branch=branch) == 2
    assert posix.runner.calls == []


def test_dry_run_prints_the_commands_and_changes_nothing(posix: Rig) -> None:
    assert run_install(posix.host, posix.repo, dry_run=True) == 0
    assert posix.runner.calls == []
    assert not posix.layout.root.exists() and not posix.layout.shim.is_symlink()
    assert any(line.startswith("would run dependencies: [") for line in posix.lines)
    assert any("--require-hashes" in line for line in posix.lines)


def test_nothing_is_downloaded_or_run_from_the_network_by_the_installer(posix: Rig) -> None:
    run_install(posix.host, posix.repo)
    for call in posix.runner.calls:
        assert call[0] in {
            "git",
            "/opt/python3.12",
            str(posix.layout.python),
            str(posix.layout.program),
        }
        assert not any(arg.startswith(("http://", "https://")) for arg in call)


# --- install, Windows -----------------------------------------------------------------------------


def test_windows_install_writes_a_cmd_shim_and_only_the_user_path(windows: Rig) -> None:
    assert run_install(windows.host, windows.repo, onboard=False) == 0
    layout = windows.layout
    assert layout.shim.name == "john.cmd" and layout.program.name == "john.exe"
    assert layout.shim.read_bytes() == (b'@echo off\r\n"%~dp0..\\venv\\Scripts\\john.exe" %*\r\n')
    assert windows.path.writes == [f"C:\\Windows;C:\\Tools;{layout.bin_dir}"]
    assert windows.path.announced == 1
    assert any("new terminal" in line for line in windows.lines)


def test_windows_install_twice_adds_the_path_entry_once(windows: Rig) -> None:
    run_install(windows.host, windows.repo, onboard=False)
    windows.lines.clear()
    run_install(windows.host, windows.repo, onboard=False)
    assert len(windows.path.writes) == 1
    assert not any("new terminal" in line for line in windows.lines)


def test_windows_install_creates_a_path_value_when_the_user_has_none(windows: Rig) -> None:
    windows.path.value = None
    run_install(windows.host, windows.repo, onboard=False)
    assert windows.path.writes == [str(windows.layout.bin_dir)]


def test_windows_environment_python_is_the_scripts_folder(windows: Rig) -> None:
    run_install(windows.host, windows.repo, onboard=False)
    python = str(windows.layout.python)
    assert python.endswith("Scripts/python.exe") or python.endswith("Scripts\\python.exe")
    assert any(call[0] == python for call in windows.runner.calls)


# --- the PATH text --------------------------------------------------------------------------------


def test_path_edits_ignore_case_trailing_separators_and_variables() -> None:
    env = {"LOCALAPPDATA": "C:\\Users\\demo\\AppData\\Local"}
    added = Path("C:\\Users\\demo\\AppData\\Local\\JohnAI\\bin")
    assert path_with("C:\\a;c:\\users\\demo\\appdata\\local\\johnai\\bin\\", added, env) is None
    assert path_with("C:\\a;%LOCALAPPDATA%\\JohnAI\\bin", added, env) is None
    assert path_with("C:\\a", added, env) == f"C:\\a;{added}"
    assert path_with(None, added, env) == str(added)
    assert path_without(f"C:\\a;{added};C:\\b", added, env) == "C:\\a;C:\\b"
    assert path_without("C:\\a;C:\\b", added, env) is None


# --- update ---------------------------------------------------------------------------------------


def git_state(
    rig: Rig,
    *,
    branch: str = "main",
    dirty: str = "",
    behind: int = 0,
    heads: Sequence[str] = (NEW,),
    remote: str = REMOTE,
) -> None:
    """The checkout as it reports itself. `heads` answer successive `rev-parse HEAD` calls (before
    and after the merge); the last one repeats."""
    rig.runner.rules.clear()
    rig.runner.heads = list(heads)
    rig.runner.when("remote", "get-url", ran=Ran(0, remote + "\n"))
    rig.runner.when("symbolic-ref", ran=Ran(0, branch + "\n"))
    rig.runner.when("status", "--porcelain", ran=Ran(0, dirty))
    rig.runner.when("rev-list", ran=Ran(0, f"{behind}\n"))
    rig.runner.when("--version", ran=Ran(0, "John AI 0.1.0\n"))


def sequence(rig: Rig) -> list[str]:
    """One word per call: git's verb, or pip, or the check."""
    out: list[str] = []
    for call in rig.runner.calls:
        if call[0] == "git":
            out.append(call[call.index("-C") + 2])
        elif "pip" in call:
            if "uninstall" in call:
                out.append("pip-uninstall")
            elif "--require-hashes" in call:
                out.append("pip-hashes")
            else:
                out.append("pip-project")
        else:
            out.append(call[-1])
    return out


def test_update_on_a_clean_tree_fetches_merges_and_reinstalls(posix: Rig) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=2, heads=(OLD, NEW))
    result = update(posix.host)
    assert result.problem is None and result.reinstalled and result.behind == 2
    assert (result.before, result.after) == (OLD, NEW)
    assert sequence(posix) == [
        "rev-parse", "remote", "symbolic-ref", "status", "fetch", "rev-list", "merge", "rev-parse",
        "pip-hashes", "pip-hashes", "pip-project", "pip-uninstall", "--version",
    ]  # fmt: skip
    record = read_record(posix.layout.record)
    assert record is not None and record.commit == NEW and record.channel == "main"
    assert record.installed_at == "2026-11-01T09:30:00Z"


def test_update_names_the_recorded_branch_not_head(posix: Rig) -> None:
    posix.installed(channel="release")
    git_state(posix, branch="release", behind=1)
    result = update(posix.host)
    assert result.problem is None

    def tail(call: tuple[str, ...]) -> tuple[str, ...]:
        return call[call.index("-C") + 2 :]  # what follows `-C <source>`

    git_calls = [tail(c) for c in posix.runner.calls if c[0] == "git"]
    assert ("fetch", "origin", "release") in git_calls
    assert ("merge", "--ff-only", "origin/release") in git_calls
    for call in posix.runner.named("fetch") + posix.runner.named("merge"):
        assert "HEAD" not in call


def test_update_on_another_branch_is_refused_and_nothing_is_fetched_merged_or_installed(
    posix: Rig,
) -> None:
    posix.installed()
    written = posix.layout.record.read_text(encoding="utf-8")
    git_state(posix, branch="feature-x", behind=1)
    result = update(posix.host)
    assert result.problem is UpdateProblem.WRONG_BRANCH and result.branch == "main"
    assert not posix.runner.named("fetch") and not posix.runner.named("merge")
    assert not any("pip" in call for call in posix.runner.calls)
    assert posix.layout.record.read_text(encoding="utf-8") == written


def test_update_on_a_detached_head_is_a_wrong_branch(posix: Rig) -> None:
    posix.installed()
    git_state(posix, branch="")
    assert update(posix.host).problem is UpdateProblem.WRONG_BRANCH


def test_update_with_local_changes_is_refused_and_nothing_runs(posix: Rig) -> None:
    posix.installed()
    git_state(posix, dirty=" M src/pa/app.py\n", behind=1)
    result = update(posix.host)
    assert result.problem is UpdateProblem.DIRTY
    assert not posix.runner.named("fetch") and not posix.runner.named("merge")
    assert not any("pip" in call for call in posix.runner.calls)


def test_update_of_a_source_that_is_not_a_git_checkout_runs_no_process(posix: Rig) -> None:
    posix.installed()
    (posix.repo / ".git").rmdir()
    assert update(posix.host).problem is UpdateProblem.NOT_GIT
    assert posix.runner.calls == []


def test_update_with_no_install_record_runs_no_process(posix: Rig) -> None:
    assert update(posix.host).problem is UpdateProblem.NOT_INSTALLED
    assert posix.runner.calls == []


def test_update_with_a_damaged_record_is_the_same_as_none(posix: Rig) -> None:
    posix.layout.record.parent.mkdir(parents=True)
    posix.layout.record.write_text("{not json", encoding="utf-8")
    assert update(posix.host).problem is UpdateProblem.NOT_INSTALLED


def test_update_with_a_branch_git_could_read_as_an_option_runs_nothing(posix: Rig) -> None:
    posix.layout.record.parent.mkdir(parents=True)
    posix.layout.record.write_text(
        json.dumps(
            {"schema": 1, "source": str(posix.repo), "commit": OLD, "installed_at": "x",
             "python": VERSION, "channel": "--upload-pack=evil"}
        ),
        encoding="utf-8",
    )  # fmt: skip
    assert update(posix.host).problem is UpdateProblem.BAD_CHANNEL
    assert posix.runner.calls == []


def test_update_that_is_not_a_fast_forward_changes_nothing(posix: Rig) -> None:
    posix.installed()
    git_state(posix, behind=3)
    posix.runner.rules.insert(0, (lambda a: "merge" in a, Ran(1)))
    result = update(posix.host)
    assert result.problem is UpdateProblem.NOT_FAST_FORWARD
    assert not any("pip" in call for call in posix.runner.calls)
    record = read_record(posix.layout.record)
    assert record is not None and record.commit == OLD


def test_update_when_the_fetch_fails_says_so_and_stops(posix: Rig) -> None:
    posix.installed()
    git_state(posix, behind=1)
    posix.runner.rules.insert(0, (lambda a: "fetch" in a, Ran(128)))
    assert update(posix.host).problem is UpdateProblem.FETCH_FAILED
    assert not posix.runner.named("merge")


def test_update_when_git_is_missing_says_so(posix: Rig) -> None:
    posix.installed()
    posix.runner.rules.clear()
    posix.runner.when("rev-parse", ran=Ran(127))
    assert update(posix.host).problem is UpdateProblem.GIT_MISSING


def test_update_when_the_install_fails_keeps_the_old_record(posix: Rig) -> None:
    posix.installed(commit=OLD)
    git_state(posix, behind=1)
    posix.runner.rules.insert(0, (lambda a: "--require-hashes" in a, Ran(1)))
    result = update(posix.host)
    assert result.problem is UpdateProblem.INSTALL_FAILED
    record = read_record(posix.layout.record)
    assert record is not None and record.commit == OLD  # doctor will say it is behind


def test_update_with_nothing_new_does_not_reinstall(posix: Rig) -> None:
    posix.installed(commit=NEW)
    git_state(posix, behind=0)
    result = update(posix.host)
    assert result.problem is None and not result.reinstalled and result.behind == 0
    assert not posix.runner.named("merge")
    assert not any("pip" in call for call in posix.runner.calls)


def test_update_reinstalls_when_the_checkout_moved_on_without_it(posix: Rig) -> None:
    """The owner pulled by hand: nothing is behind, but the installed copy is not this commit."""
    posix.installed(commit=OLD)
    git_state(posix, behind=0)  # HEAD is NEW
    result = update(posix.host)
    assert result.problem is None and result.reinstalled
    assert not posix.runner.named("merge")


def test_update_check_only_fetches_and_reports_without_touching_anything(posix: Rig) -> None:
    posix.installed()
    git_state(posix, branch="feature-x", dirty=" M a\n", behind=4)  # refusals do not apply
    result = update(posix.host, check_only=True)
    assert result.problem is None and result.checked_only and result.behind == 4
    assert not posix.runner.named("merge")
    assert not any("pip" in call for call in posix.runner.calls)
    assert posix.runner.named("fetch")


# --- remove ---------------------------------------------------------------------------------------


def test_remove_on_posix_deletes_the_shim_the_environment_and_the_record_only(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    layout = posix.layout
    layout.venv.mkdir(parents=True, exist_ok=True)
    (layout.venv / "x").write_text("x", encoding="utf-8")
    data = posix.tmp / "data"
    data.mkdir()
    (data / "pa.db").write_text("owner data", encoding="utf-8")
    report = remove_install(posix.host, read_record(layout.record))
    assert report.shim and report.venv and report.record
    assert not layout.shim.is_symlink() and not layout.venv.exists()
    assert not layout.record.exists() and not layout.root.exists()
    assert (data / "pa.db").read_text(encoding="utf-8") == "owner data"


def test_remove_leaves_a_link_that_is_not_johns(posix: Rig) -> None:
    run_install(posix.host, posix.repo, onboard=False)
    layout = posix.layout
    layout.shim.unlink()
    other = posix.tmp / "elsewhere"
    other.write_text("", encoding="utf-8")
    layout.shim.symlink_to(other)
    report = remove_install(posix.host, read_record(layout.record))
    assert not report.shim and layout.shim.is_symlink()


def test_remove_on_windows_takes_the_entry_off_the_user_path_and_defers_the_environment(
    windows: Rig,
) -> None:
    run_install(windows.host, windows.repo, onboard=False)
    layout = windows.layout
    layout.venv.mkdir(parents=True, exist_ok=True)
    windows.path.writes.clear()
    report = remove_install(windows.host, read_record(layout.record))
    assert windows.path.writes == ["C:\\Windows;C:\\Tools"]
    assert report.shim and report.path and report.deferred
    assert not layout.shim.exists()
    assert layout.venv.exists()  # a running john holds its files: removed after it ends
    (argv,) = windows.spawner.calls
    assert argv[1] == "-I" and argv[3] == "remove-later"
    assert argv[4:6] == ("--pid", "4242") and str(layout.venv) in argv
    assert "uv" not in " ".join(argv).split()
    shutil.rmtree(Path(argv[2]).parent, ignore_errors=True)


# --- inspect: what `john doctor` reports ----------------------------------------------------------


def healthy(rig: Rig, *, commit: str = NEW, head: str = NEW) -> None:
    """An installed John AI whose checkout is at `head`, with `john` on the PATH."""
    rig.installed(commit=commit)
    layout = rig.layout
    layout.bin_dir.mkdir(parents=True, exist_ok=True)
    layout.venv.mkdir(parents=True, exist_ok=True)
    (layout.venv / "pyvenv.cfg").write_text(f"version = {VERSION}\n", encoding="utf-8")
    layout.program.parent.mkdir(parents=True, exist_ok=True)
    layout.program.write_text("", encoding="utf-8")
    if layout.windows:
        layout.shim.write_text("@echo off\r\n", encoding="ascii")
    else:
        layout.shim.symlink_to(layout.program)
    rig.runner.rules.clear()
    rig.runner.heads = [head]
    rig.host.which = lambda _name: str(layout.shim)


def test_inspect_says_not_installed_when_there_is_no_record(posix: Rig) -> None:
    assert inspect_install(posix.host).issue is InstallIssue.NOT_INSTALLED
    assert posix.runner.calls == []


@pytest.mark.parametrize("windows_style", [False, True])
def test_inspect_is_healthy_when_everything_matches(tmp_path: Path, windows_style: bool) -> None:
    rig = Rig(tmp_path, windows=windows_style)
    healthy(rig)
    result = inspect_install(rig.host)
    assert result.issue is None and result.installed == NEW and result.source == NEW
    assert result.python == VERSION


def test_inspect_notices_a_missing_shim(posix: Rig) -> None:
    healthy(posix)
    posix.layout.shim.unlink()
    assert inspect_install(posix.host).issue is InstallIssue.SHIM_MISSING


def test_inspect_notices_john_is_not_on_the_path_yet(posix: Rig) -> None:
    healthy(posix)
    posix.host.which = lambda _name: None
    assert inspect_install(posix.host).issue is InstallIssue.NOT_ON_PATH


def test_inspect_notices_another_john_on_the_path(posix: Rig) -> None:
    healthy(posix)
    other = posix.tmp / "other-john"
    other.write_text("", encoding="utf-8")
    posix.host.which = lambda _name: str(other)
    assert inspect_install(posix.host).issue is InstallIssue.OTHER_JOHN


def test_inspect_accepts_the_environments_own_script_on_the_path(posix: Rig) -> None:
    healthy(posix)
    posix.host.which = lambda _name: str(posix.layout.program)
    assert inspect_install(posix.host).issue is None


def test_inspect_notices_an_environment_that_is_not_python_3_12(posix: Rig) -> None:
    healthy(posix)
    (posix.layout.venv / "pyvenv.cfg").write_text("version = 3.11.9\n", encoding="utf-8")
    result = inspect_install(posix.host)
    assert result.issue is InstallIssue.WRONG_PYTHON and result.python == "3.11.9"


def test_inspect_notices_a_checkout_that_moved_on(posix: Rig) -> None:
    healthy(posix, commit=OLD, head=NEW)
    result = inspect_install(posix.host)
    assert result.issue is InstallIssue.BEHIND_SOURCE
    assert (result.installed, result.source) == (OLD, NEW)


def test_inspect_notices_a_checkout_that_is_gone(posix: Rig) -> None:
    healthy(posix)
    shutil.rmtree(posix.repo)
    assert inspect_install(posix.host).issue is InstallIssue.SOURCE_GONE
