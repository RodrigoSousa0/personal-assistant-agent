"""The installed `john` command: where it lives, how it is put there, updated and removed (D11.5).

John AI is one command for the owner: `john`. This module holds everything the installer scripts
(`scripts/install.ps1`, `scripts/install.sh`), `john update`, `john uninstall` and `john doctor`
share, so they cannot drift:

- the layout under the owner's own profile (`%LOCALAPPDATA%\\JohnAI` on Windows,
  `~/.local/share/john-ai` elsewhere): a private virtual environment, a shim on the user PATH and
  `install.json`, the record of what was installed from where;
- the exact commands that build it, as argument lists (Python's `venv`, then `pip install
  --require-hashes` from `requirements/john.lock.txt`, then the project itself). No uv, no shell
  string, no downloaded script, no administrator rights, and only the *user* PATH is written;
- `update`: a fast-forward of the recorded checkout on the recorded branch, then the same install;
- `remove_install`: the inverse of the install.

It is also run as a plain file by the installer scripts, before any John AI code is installed
(`python -I src/pa/ops/install.py install ...`), so it imports the standard library only. The `-I`
flag keeps this folder (which has modules named `logging` and `secrets`) off `sys.path`.

`owner_command` is the one place the program name is spelled. Owner-facing text calls it instead
of writing a command by hand; `tests/unit/test_owner_text.py` fails on a `uv run`, `uv sync` or
`pa <verb>` in any string under `src/pa`.

The layout (venv, shim and record) follows what the Windows autostart (`pa.ops.service`) expects.
The shape of the flow follows the pattern of the Hermes and OpenClaw installers (everything private
under one per-user folder, no administrator rights, onboarding started by the installer, one
command afterwards); no code was copied from either, and no uv binary is bundled.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "DEFAULT_CHANNEL",
    "LOCK_FILE",
    "PROGRAM",
    "InstallHealth",
    "InstallHost",
    "InstallIssue",
    "InstallRecord",
    "Layout",
    "Ran",
    "RemoveReport",
    "Runner",
    "Step",
    "UpdateProblem",
    "UpdateResult",
    "UserPath",
    "add_to_path",
    "inspect_install",
    "install_command",
    "install_steps",
    "layout_for",
    "main",
    "owner_command",
    "path_with",
    "path_without",
    "read_record",
    "reinstall_steps",
    "remove_install",
    "run_install",
    "run_process",
    "update",
    "valid_branch",
]

PROGRAM = "john"
DEFAULT_CHANNEL = "main"
LOCK_FILE = Path("requirements") / "john.lock.txt"
RECORD_SCHEMA = 1
WINDOWS_DIR = "JohnAI"
POSIX_DIR = "john-ai"
GIT_TIMEOUT_S = 120.0
SUPPORTED_PYTHON = (3, 12)
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


def owner_command(*words: str) -> str:
    """The command the owner types: `owner_command("onboard", "telegram")` is `john onboard
    telegram`. The only place the program name is written."""
    return " ".join((PROGRAM, *words))


def install_command(*, windows: bool) -> str:
    """The installer the owner runs from the cloned repository."""
    return "scripts\\install.ps1" if windows else "scripts/install.sh"


def valid_branch(name: str) -> bool:
    """A branch name safe to hand to git as one argument: no option look-alike, no `..`, no
    space or control character."""
    return bool(_BRANCH.fullmatch(name)) and ".." not in name and not name.endswith(("/", ".lock"))


# --- layout ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Layout:
    """Where the install lives. `shim` is what goes on the PATH: `john.cmd` in a private `bin`
    folder on Windows (added to the user PATH), a symlink in `~/.local/bin` elsewhere."""

    windows: bool
    root: Path
    venv: Path
    python: Path  # the venv's interpreter
    program: Path  # the `john` console script pip wrote into the venv
    bin_dir: Path
    shim: Path
    record: Path


def _variable(environ: Mapping[str, str], name: str) -> str:
    wanted = name.casefold()
    for key, value in environ.items():
        if key.casefold() == wanted:
            return value.strip()
    return ""


def layout_for(*, windows: bool, environ: Mapping[str, str], home: Path) -> Layout:
    if windows:
        base = _variable(environ, "LOCALAPPDATA")
        root = (Path(base) if base else home / "AppData" / "Local") / WINDOWS_DIR
        venv = root / "venv"
        bin_dir = root / "bin"
        return Layout(
            True,
            root,
            venv,
            venv / "Scripts" / "python.exe",
            venv / "Scripts" / "john.exe",
            bin_dir,
            bin_dir / "john.cmd",
            root / "install.json",
        )
    share = _variable(environ, "XDG_DATA_HOME")
    root = (Path(share) if share else home / ".local" / "share") / POSIX_DIR
    venv = root / "venv"
    bin_dir = home / ".local" / "bin"
    return Layout(
        False,
        root,
        venv,
        venv / "bin" / "python",
        venv / "bin" / PROGRAM,
        bin_dir,
        bin_dir / PROGRAM,
        root / "install.json",
    )


# --- the record -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InstallRecord:
    """`install.json`: what was installed, from which checkout, following which branch. The branch
    (`channel`) is written once by the installer; `john update` follows it and never whatever
    branch the checkout happens to be on later."""

    source: str
    commit: str | None
    installed_at: str
    python: str
    channel: str = DEFAULT_CHANNEL

    def to_json(self) -> str:
        return (
            json.dumps(
                {
                    "schema": RECORD_SCHEMA,
                    "source": self.source,
                    "commit": self.commit,
                    "installed_at": self.installed_at,
                    "python": self.python,
                    "channel": self.channel,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )


def read_record(path: Path) -> InstallRecord | None:
    """The record, or None when there is none or it is not one this program wrote. A damaged
    file is treated like a missing one: the fix is the same (run the installer again)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != RECORD_SCHEMA:
        return None
    source, installed_at, python = data.get("source"), data.get("installed_at"), data.get("python")
    commit, channel = data.get("commit"), data.get("channel", DEFAULT_CHANNEL)
    if not (isinstance(source, str) and source and isinstance(installed_at, str)):
        return None
    if not isinstance(python, str) or not isinstance(channel, str):
        return None
    if commit is not None and not (isinstance(commit, str) and _COMMIT.fullmatch(commit)):
        return None
    return InstallRecord(source, commit, installed_at, python, channel)


def _write_record(layout: Layout, record: InstallRecord) -> None:
    layout.record.parent.mkdir(parents=True, exist_ok=True)
    layout.record.write_text(record.to_json(), encoding="utf-8", newline="\n")


# --- the commands ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Step:
    """One command of the install: a label for the owner and the argument list that runs it."""

    name: str
    label: str
    argv: tuple[str, ...]


_PIP = ("-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--quiet")


def reinstall_steps(layout: Layout, repo: Path) -> tuple[Step, ...]:
    """The locked dependencies, then the project. `--require-hashes` makes pip refuse any file
    whose hash is not in the lock; `--no-deps` stops it resolving anything on its own. The project
    is installed as a copy (not editable) so a moved or edited checkout cannot break the installed
    program, and forced so the same version number is still replaced."""
    python = str(layout.python)
    return (
        Step(
            "dependencies",
            "Installing the libraries John AI needs (checked against their hashes)",
            (python, *_PIP, "--require-hashes", "--no-deps", "-r", str(repo / LOCK_FILE)),
        ),
        Step(
            "project",
            "Installing John AI",
            (python, *_PIP, "--no-deps", "--force-reinstall", str(repo)),
        ),
    )


def install_steps(layout: Layout, repo: Path, python: str, *, recreate: bool) -> tuple[Step, ...]:
    """Everything the installer runs, in order. `python` is the Python 3.12 that runs the
    installer. `recreate` empties an existing environment that was built by another Python."""
    venv = ("--clear",) if recreate else ()
    return (
        Step(
            "environment",
            "Creating John AI's private environment",
            (python, "-m", "venv", *venv, str(layout.venv)),
        ),
        *reinstall_steps(layout, repo),
        Step("check", "Checking the new command", (str(layout.program), "--version")),
    )


# --- processes and the registry, behind seams -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ran:
    code: int
    out: str = ""


class Runner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, capture: bool = False, timeout: float | None = None
    ) -> Ran: ...


def run_process(argv: Sequence[str], *, capture: bool = False, timeout: float | None = None) -> Ran:
    """Run an argument list (never a shell string). A program that is missing is exit code 127 and
    one that ran out of time 124, so the callers need no exception handling of their own."""
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # a fetch never waits for a password
    try:
        done = subprocess.run(  # noqa: S603 - code-built argument list, no shell
            list(argv),
            check=False,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=environment,
        )
    except FileNotFoundError:
        return Ran(127)
    except subprocess.TimeoutExpired:
        return Ran(124)
    except OSError:
        return Ran(126)
    return Ran(done.returncode, (done.stdout or "") if capture else "")


class UserPath(Protocol):
    """The user's own `Path` variable (HKCU\\Environment on Windows). The machine PATH has no
    seam at all: nothing here can write it."""

    def read(self) -> str | None: ...

    def write(self, value: str) -> None: ...

    def announce(self) -> None: ...


class RegistryUserPath:
    """HKCU\\Environment\\Path through `winreg`; `announce` broadcasts WM_SETTINGCHANGE so programs
    started afterwards (Explorer, a new terminal) see it."""

    def __init__(self) -> None:
        self._kind = 2  # REG_EXPAND_SZ, until a value says otherwise

    def read(self) -> str | None:
        winreg: Any = importlib.import_module("winreg")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return None
        self._kind = kind
        return str(value)

    def write(self, value: str) -> None:
        winreg: Any = importlib.import_module("winreg")
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, "Path", 0, self._kind, value)

    def announce(self) -> None:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return
        result = ctypes.c_ulong()
        # HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG, five seconds at most
        with contextlib.suppress(OSError, AttributeError):
            windll.user32.SendMessageTimeoutW(
                0xFFFF, 0x1A, 0, "Environment", 2, 5000, ctypes.byref(result)
            )


def _spawn_detached(argv: Sequence[str]) -> bool:
    """Start a process that outlives this one (Windows: no console, own process group)."""
    flags = 0
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    try:
        subprocess.Popen(  # noqa: S603 - code-built argument list, no shell
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    except OSError:
        return False
    return True


def _ask(prompt: str) -> str:
    return input(prompt)


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class InstallHost:
    """What the install reads from the machine. Every default is the real thing; a test replaces
    the process runner above all, so it never starts git or pip."""

    windows: bool = field(default_factory=lambda: sys.platform == "win32")
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    home: Path = field(default_factory=Path.home)
    run: Runner = run_process
    user_path: UserPath | None = None  # Windows only; default is the registry
    spawn: Callable[[Sequence[str]], bool] = _spawn_detached
    which: Callable[[str], str | None] = shutil.which
    now: Callable[[], datetime] = _now
    say: Callable[[str], None] = _say
    ask: Callable[[str], str] = _ask
    python_executable: str = field(default_factory=lambda: sys.executable)
    python_version: str = field(default_factory=platform.python_version)
    pid: int = field(default_factory=os.getpid)

    def layout(self) -> Layout:
        return layout_for(windows=self.windows, environ=self.environ, home=self.home)

    def path_editor(self) -> UserPath:
        return self.user_path if self.user_path is not None else RegistryUserPath()


# --- the Windows user PATH ------------------------------------------------------------------------


def _normal(entry: str, environ: Mapping[str, str]) -> str:
    """An entry as comparable text: variables expanded, one separator style, no trailing
    separator, case folded (Windows paths are case-insensitive)."""

    def expand(match: re.Match[str]) -> str:
        return _variable(environ, match.group(1)) or match.group(0)

    text = re.sub(r"%([^%]+)%", expand, entry.strip().strip('"'))
    return text.replace("/", "\\").rstrip("\\").casefold()


def path_with(current: str | None, directory: Path, environ: Mapping[str, str]) -> str | None:
    """`current` with `directory` added at the end, or None when it is already there (so a second
    run writes nothing)."""
    entries = [e for e in (current or "").split(";") if e.strip()]
    wanted = _normal(str(directory), environ)
    if any(_normal(e, environ) == wanted for e in entries):
        return None
    return ";".join([*entries, str(directory)])


def path_without(current: str | None, directory: Path, environ: Mapping[str, str]) -> str | None:
    """`current` without `directory`, or None when it was not there."""
    entries = [e for e in (current or "").split(";") if e.strip()]
    wanted = _normal(str(directory), environ)
    kept = [e for e in entries if _normal(e, environ) != wanted]
    return None if len(kept) == len(entries) else ";".join(kept)


def add_to_path(host: InstallHost, layout: Layout) -> bool:
    """Put the shim's folder on the user PATH. True when that changed anything (the owner must
    open a new terminal), False when it was there already."""
    editor = host.path_editor()
    updated = path_with(editor.read(), layout.bin_dir, host.environ)
    if updated is None:
        return False
    editor.write(updated)
    editor.announce()
    return True


# --- the shim -------------------------------------------------------------------------------------

SHIM_TEXT = '@echo off\r\n"%~dp0..\\venv\\Scripts\\john.exe" %*\r\n'


class ShimError(Exception):
    """The shim could not be put in place; the message is one owner-facing sentence."""


def write_shim(layout: Layout) -> None:
    """Windows: `bin\\john.cmd`, which starts the venv's `john.exe` found relative to itself, so
    moving nothing can break it. Elsewhere: a symlink, which is replaced only when it already
    points into this install; anything else at that path is somebody else's and is left alone."""
    layout.bin_dir.mkdir(parents=True, exist_ok=True)
    if layout.windows:
        layout.shim.write_text(SHIM_TEXT, encoding="ascii", newline="")
        return
    if layout.shim.is_symlink():
        if _points_into(layout.shim, layout.root):
            layout.shim.unlink()
        else:
            raise ShimError(f"{layout.shim} already exists and is not John AI's")
    elif layout.shim.exists():
        raise ShimError(f"{layout.shim} already exists and is not John AI's")
    layout.shim.symlink_to(layout.program)


def _points_into(link: Path, root: Path) -> bool:
    try:
        target = link.resolve(strict=False)
        return root.resolve(strict=False) in (target, *target.parents)
    except (OSError, RuntimeError):
        return False


# --- the venv -------------------------------------------------------------------------------------


def _venv_version(layout: Layout) -> str | None:
    """The Python version the existing environment was built with (`pyvenv.cfg`, read as text)."""
    try:
        text = (layout.venv / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^version\s*=\s*(\S+)", text, re.MULTILINE)
    return match.group(1) if match else None


def venv_needs_recreating(layout: Layout, version: str) -> bool:
    """An environment that exists but was built by another Python (or is missing its interpreter)
    is emptied and rebuilt; one that matches is reused."""
    if not layout.venv.exists():
        return False
    return not layout.python.exists() or _venv_version(layout) != version


def _commit_of(host: InstallHost, repo: Path) -> str | None:
    done = host.run(
        ("git", "-C", str(repo), "rev-parse", "HEAD"), capture=True, timeout=GIT_TIMEOUT_S
    )
    commit = done.out.strip()
    return commit if done.code == 0 and _COMMIT.fullmatch(commit) else None


# --- is it installed, and is it the installer's john ----------------------------------------------


class InstallIssue(StrEnum):
    NOT_INSTALLED = "not_installed"  # no install.json: a checkout, or the installer never ran
    SHIM_MISSING = "shim_missing"
    NOT_ON_PATH = "not_on_path"
    OTHER_JOHN = "other_john"  # `john` on the PATH is not the installer's
    WRONG_PYTHON = "wrong_python"
    SOURCE_GONE = "source_gone"
    BEHIND_SOURCE = "behind_source"  # the checkout moved on; the installed copy did not


@dataclass(frozen=True, slots=True)
class InstallHealth:
    """What `john doctor` knows about the installed command. `issue` None means healthy."""

    issue: InstallIssue | None
    installed: str | None = None  # the commit that was installed
    source: str | None = None  # the commit the checkout is at now
    python: str | None = None


def _same_file(a: str | Path, b: Path) -> bool:
    try:
        return os.path.normcase(Path(a).resolve()) == os.path.normcase(b.resolve())
    except (OSError, RuntimeError):
        return False


def inspect_install(host: InstallHost) -> InstallHealth:
    """The installed command, checked against the record: `john` on the PATH is the installer's
    shim (or the environment's own script), the environment runs Python 3.12, `install.json`
    exists, and the installed copy is the commit the checkout is at. Reads files and runs one
    `git rev-parse`; changes nothing."""
    layout = host.layout()
    record = read_record(layout.record)
    if record is None:
        return InstallHealth(InstallIssue.NOT_INSTALLED)
    python = _venv_version(layout)

    def health(issue: InstallIssue | None, source: str | None = None) -> InstallHealth:
        return InstallHealth(issue, record.commit, source, python)

    if not (layout.shim.exists() or layout.shim.is_symlink()):
        return health(InstallIssue.SHIM_MISSING)
    found = host.which(PROGRAM)
    if found is None:
        return health(InstallIssue.NOT_ON_PATH)
    if not (_same_file(found, layout.shim) or _same_file(found, layout.program)):
        return health(InstallIssue.OTHER_JOHN)
    if python is None or tuple(int(p) for p in python.split(".")[:2] if p.isdigit()) != (
        SUPPORTED_PYTHON
    ):
        return health(InstallIssue.WRONG_PYTHON)
    source = Path(record.source)
    if not (source / ".git").exists():
        return health(InstallIssue.SOURCE_GONE if not source.is_dir() else None)
    head = _commit_of(host, source)
    if head is not None and head != record.commit:
        return health(InstallIssue.BEHIND_SOURCE, head)
    return health(None, head)


# --- install --------------------------------------------------------------------------------------


def run_install(
    host: InstallHost,
    repo: Path,
    *,
    branch: str = DEFAULT_CHANNEL,
    onboard: bool = True,
    dry_run: bool = False,
) -> int:
    """Everything after "find Python 3.12": the environment, the libraries, the shim and the user
    PATH, the record, a check, and then `john onboard`. Safe to run again. 0 when installed."""
    say = host.say
    windows = host.windows
    if not valid_branch(branch):
        say("That branch name is not one John AI can follow.")
        return 2
    repo = repo.resolve()
    if not (repo / LOCK_FILE).is_file():
        say("This folder is not a John AI checkout: requirements/john.lock.txt is missing.")
        say(f"Run {install_command(windows=windows)} from the folder you cloned.")
        return 1
    version = host.python_version
    if tuple(int(p) for p in version.split(".")[:2]) != SUPPORTED_PYTHON:
        say(f"John AI needs Python 3.12 and this is {version}.")
        say(f"Run {install_command(windows=windows)} again: it looks for Python 3.12 itself.")
        return 1
    layout = host.layout()
    recreate = venv_needs_recreating(layout, version)
    steps = install_steps(layout, repo, host.python_executable, recreate=recreate)
    if dry_run:
        for step in steps:
            say(f"would run {step.name}: {json.dumps(list(step.argv))}")
        say(f"would put {layout.shim} on the {'user PATH' if windows else 'PATH'}")
        say(f"would write {layout.record}")
        if onboard:
            say(f"would run {json.dumps([str(layout.program), 'onboard'])}")
        return 0

    say(f"Installing John AI for your user account only, in {layout.root}.")
    version_line = ""
    for step in steps:
        say(step.label + "...")
        done = host.run(step.argv, capture=step.name == "check")
        if done.code != 0:
            say(f"That step did not work ({step.name}, exit code {done.code}).")
            say(f"Run {install_command(windows=windows)} again once that is fixed.")
            return 1
        if step.name == "check":
            version_line = done.out.strip().splitlines()[0] if done.out.strip() else ""
    path_changed = False
    try:
        write_shim(layout)
        if windows:
            path_changed = add_to_path(host, layout)
        elif not _on_path(host, layout.bin_dir):
            say(f'Add this to your shell profile: export PATH="{layout.bin_dir}:$PATH"')
    except ShimError as exc:
        say(f"Could not put john on your PATH: {exc}.")
        return 1
    except OSError:
        say("Could not put john on your PATH (the folder is not writable).")
        return 1
    record = InstallRecord(
        source=str(repo),
        commit=_commit_of(host, repo),
        installed_at=host.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        python=version,
        channel=branch,
    )
    _write_record(layout, record)
    if version_line:
        say(f"Installed: {version_line}.")
    if path_changed:
        say("Open a new terminal window before you type john: the PATH only changes there.")
    if onboard:
        say(
            "Starting setup. You can stop with Ctrl-C and continue later with: "
            + owner_command("onboard")
        )
        finished = host.run((str(layout.program), "onboard")).code == 0
        if not finished:
            say(f"Setup is not finished. Continue with: {owner_command('onboard')}")
    say(f"Installed. From now on, type {PROGRAM}.")
    return 0


def _on_path(host: InstallHost, directory: Path) -> bool:
    entries = _variable(host.environ, "PATH").split(os.pathsep)
    return any(e and Path(e) == directory for e in entries)


# --- update ---------------------------------------------------------------------------------------


class UpdateProblem(StrEnum):
    NOT_INSTALLED = "not_installed"  # no install.json: a developer checkout, or never installed
    BAD_CHANNEL = "bad_channel"
    SOURCE_GONE = "source_gone"
    NOT_GIT = "not_git"
    GIT_MISSING = "git_missing"
    WRONG_BRANCH = "wrong_branch"
    DIRTY = "dirty"
    FETCH_FAILED = "fetch_failed"
    NOT_FAST_FORWARD = "not_fast_forward"
    INSTALL_FAILED = "install_failed"


@dataclass(frozen=True, slots=True)
class UpdateResult:
    """What `update` did or why it did not. `before` and `after` are commit IDs."""

    problem: UpdateProblem | None = None
    branch: str = DEFAULT_CHANNEL
    source: str = ""
    before: str | None = None
    after: str | None = None
    behind: int = 0  # commits the remote has that the checkout did not
    reinstalled: bool = False
    checked_only: bool = False


def update(host: InstallHost, *, check_only: bool = False) -> UpdateResult:
    """Follow the recorded branch: refuse a checkout that is dirty, not git, or on another branch
    (before anything is fetched, merged or installed); otherwise `git fetch origin <branch>`, a
    fast-forward-only merge of `origin/<branch>`, and the install steps again. With `check_only`
    only the fetch runs. Every command is an argument list that names the recorded branch,
    never `HEAD`."""
    layout = host.layout()
    record = read_record(layout.record)
    if record is None:
        return UpdateResult(UpdateProblem.NOT_INSTALLED)
    branch = record.channel
    if not valid_branch(branch):
        return UpdateResult(UpdateProblem.BAD_CHANNEL, branch, record.source)
    source = Path(record.source)

    def failed(problem: UpdateProblem, **fields: Any) -> UpdateResult:
        return UpdateResult(problem, branch, record.source, **fields)

    if not source.is_dir():
        return failed(UpdateProblem.SOURCE_GONE)
    if not (source / ".git").exists():
        return failed(UpdateProblem.NOT_GIT)

    def git(*args: str) -> Ran:
        return host.run(("git", "-C", str(source), *args), capture=True, timeout=GIT_TIMEOUT_S)

    here = git("rev-parse", "HEAD")
    if here.code == 127:
        return failed(UpdateProblem.GIT_MISSING)
    if here.code != 0:
        return failed(UpdateProblem.NOT_GIT)
    before = here.out.strip()
    if not check_only:
        on = git("symbolic-ref", "--short", "-q", "HEAD").out.strip()
        if on != branch:
            return failed(UpdateProblem.WRONG_BRANCH, before=before)
        status = git("status", "--porcelain", "--untracked-files=no")
        if status.code != 0 or status.out.strip():
            return failed(UpdateProblem.DIRTY, before=before)
    if git("fetch", "origin", branch).code != 0:
        return failed(UpdateProblem.FETCH_FAILED, before=before)
    counted = git("rev-list", "--count", f"HEAD..origin/{branch}")
    behind = int(counted.out.strip()) if counted.code == 0 and counted.out.strip().isdigit() else 0
    if check_only:
        return UpdateResult(None, branch, record.source, before, before, behind, False, True)
    if behind and git("merge", "--ff-only", f"origin/{branch}").code != 0:
        return failed(UpdateProblem.NOT_FAST_FORWARD, before=before, behind=behind)
    after = git("rev-parse", "HEAD").out.strip() or before
    reinstalled = False
    if behind or record.commit != after:
        for step in reinstall_steps(layout, source):
            if host.run(step.argv).code != 0:
                return failed(UpdateProblem.INSTALL_FAILED, before=before, after=after)
        if host.run((str(layout.program), "--version"), capture=True).code != 0:
            return failed(UpdateProblem.INSTALL_FAILED, before=before, after=after)
        _write_record(
            layout,
            InstallRecord(
                record.source,
                after if _COMMIT.fullmatch(after) else None,
                host.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                host.python_version,
                branch,
            ),
        )
        reinstalled = True
    return UpdateResult(None, branch, record.source, before, after, behind, reinstalled)


# --- remove ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RemoveReport:
    """What `remove_install` did. `leftover` is a folder that could not be removed yet (Windows
    keeps a running program's files): it is removed once this process has ended, or the owner
    deletes it."""

    shim: bool = False
    path: bool = False
    venv: bool = False
    record: bool = False
    leftover: Path | None = None
    deferred: bool = False


def remove_install(host: InstallHost, record: InstallRecord | None) -> RemoveReport:
    """The inverse of the install: the shim, the user PATH entry, the environment and the record.
    Never the data folder, which belongs to the owner. On Windows the environment holds the files
    of the running `john`, so it is removed by a detached process after this one ends."""
    layout = host.layout()
    shim = path = venv = recorded = deferred = False
    leftover: Path | None = None
    with contextlib.suppress(OSError):
        ours = layout.windows or _points_into(layout.shim, layout.root)
        if (layout.shim.is_symlink() or layout.shim.exists()) and ours:
            layout.shim.unlink()
            shim = True
    if layout.windows:
        editor = host.path_editor()
        stripped = path_without(editor.read(), layout.bin_dir, host.environ)
        if stripped is not None:
            editor.write(stripped)
            editor.announce()
            path = True
        with contextlib.suppress(OSError):
            layout.bin_dir.rmdir()  # only when empty
    if layout.venv.exists():
        if layout.windows:
            leftover = layout.venv
            helper = None if record is None else Path(record.source) / _SELF
            python = _base_python(host)
            if helper is not None and helper.is_file() and python is not None:
                deferred = host.spawn(
                    (python, "-I", str(helper), "remove-later", "--pid", str(host.pid),
                     str(layout.venv), str(layout.record))
                )  # fmt: skip
        else:
            shutil.rmtree(layout.venv, ignore_errors=True)
            venv = not layout.venv.exists()
            leftover = None if venv else layout.venv
    if not (layout.windows and layout.venv.exists()):
        with contextlib.suppress(OSError):
            layout.record.unlink()
            recorded = True
        with contextlib.suppress(OSError):
            layout.root.rmdir()  # only when empty
    return RemoveReport(shim, path, venv, recorded, leftover, deferred)


_SELF = Path("src") / "pa" / "ops" / "install.py"


def _base_python(host: InstallHost) -> str | None:
    """The interpreter the environment was made from, which is not inside the folder that is about
    to be removed."""
    base = getattr(sys, "_base_executable", None) or sys.executable
    return base if Path(base).is_file() else shutil.which("python") or host.which("python")


def _wait_and_remove(pid: int, paths: Sequence[Path]) -> int:
    """`remove-later`: wait (at most a minute) for the `john` that started this to end, then
    delete the folders and files it could not delete while running."""
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.5)
    for path in paths:
        for _ in range(20):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                with contextlib.suppress(OSError):
                    path.unlink()
            if not path.exists():
                break
            time.sleep(0.5)
    parent = paths[0].parent if paths else None
    if parent is not None:
        for name in ("bin",):
            with contextlib.suppress(OSError):
                (parent / name).rmdir()
        with contextlib.suppress(OSError):
            parent.rmdir()
    return 0


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        handle = windll.kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return bool(windll.kernel32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# --- the file's own command line (the installer scripts call this) --------------------------------


def main(argv: Sequence[str] | None = None, host: InstallHost | None = None) -> int:
    parser = argparse.ArgumentParser(prog="install.py", description="John AI installer helper")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="install John AI from this checkout")
    install.add_argument("--repo", type=Path, required=True)
    install.add_argument("--branch", default=DEFAULT_CHANNEL)
    install.add_argument("--no-onboard", action="store_true")
    install.add_argument("--dry-run", action="store_true")
    later = commands.add_parser("remove-later", help="remove files after a process has ended")
    later.add_argument("--pid", type=int, required=True)
    later.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args(argv)
    if args.command == "remove-later":
        return _wait_and_remove(args.pid, args.paths)
    return run_install(
        host or InstallHost(),
        args.repo,
        branch=args.branch,
        onboard=not args.no_onboard,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
