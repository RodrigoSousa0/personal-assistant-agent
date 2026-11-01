"""Autostart on Windows: one per-user Scheduled Task that runs `john run` when you sign in (D11.3c).

`john service install|status|uninstall` manages a single task named `John AI`. The model is
deliberately narrower than a service:

- it triggers at the sign-in of the user who installed it (the trigger names that user, so another
  account signing in starts nothing);
- it runs as that user with an interactive token and the lowest run level, so it exists only while
  that user is signed in, never stores a password, never runs elevated and never as SYSTEM (which
  is also why the Windows Credential Manager entries `john run` needs stay readable);
- a failure restarts it a bounded number of times, not forever.

The task is created from Task Scheduler XML that this module renders from a closed set of values
(the installed `john` command, the folder `.env` is read from, the current user's name), written
to a throw-away file and handed to `schtasks.exe` as a list of arguments, never a shell string.
The task starts `john run` and nothing else: no interpreter, no `python -m`, no `uv run`, and a
`john` that only runs from a project checkout is refused. No model, source or config text reaches
either. Windows output is only ever read for an exit code, a number and two flags; nothing it says
is shown.

The `schtasks.exe` wrapper (a hard timeout, the localized "access is denied" words, decoding of the
console code page rather than assuming UTF-8) and the XML shape (logon trigger, interactive token,
least-privilege run level, restart on failure) follow Hermes `hermes_cli/gateway_windows.py`
(NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697, MIT, see
docs/upstream-reuse.md). Not taken: the Startup-folder fallback, the hidden `wscript` launcher, the
elevated install helper, the `/RU ... /NP` variants and the 999 restarts. Elevation is refused here,
not offered.
"""

from __future__ import annotations

import codecs
import csv
import ctypes
import io
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from xml.sax.saxutils import escape, unescape

__all__ = [
    "JOHN_INSTALL_HINT",
    "LAST_RESULT_NOT_RUN",
    "LAST_RESULT_RUNNING",
    "LAST_RESULT_STOPPED",
    "LOGON_DELAY",
    "PROBLEM_SUMMARY",
    "RESTART_COUNT",
    "RESTART_INTERVAL",
    "TASK_NAME",
    "InstallResult",
    "SchtasksResult",
    "SchtasksRunner",
    "ServiceError",
    "ServiceHost",
    "ServiceProblem",
    "TaskSpec",
    "TaskStatus",
    "build_spec",
    "build_task_xml",
    "create_argv",
    "current_platform",
    "decode_output",
    "delete_argv",
    "install",
    "is_installed",
    "query_argv",
    "read_status",
    "run_schtasks",
    "uninstall",
]

TASK_NAME = "John AI"
SCHTASKS_TIMEOUT_S = 15.0
LOGON_DELAY = "PT30S"  # let the network and the Credential Manager settle after sign-in
RESTART_INTERVAL = "PT2M"
RESTART_COUNT = 5  # bounded: a crash loop stops after five restarts and waits for the next sign-in
# What installs `john` as a command on this computer (the installer of slice D11.5). The one place
# this text lives; the refusal for a `john` that is not installed (cli/service.py) reads it.
JOHN_INSTALL_HINT = r"scripts\install.ps1"
# Where that installer puts John AI: a private venv with `john.exe`, a `john.cmd` shim on PATH and
# a record of the install, all under %LOCALAPPDATA%\JohnAI.
INSTALL_DIR = "JohnAI"
INSTALL_RECORD = "install.json"
DESCRIPTION = "John AI: starts `john run` when you sign in. `john service uninstall` removes it."

# Exit codes the wrapper invents for a call that never produced one of its own. `schtasks.exe`
# itself exits 0 or 1.
CODE_TIMED_OUT = 124
CODE_NOT_RUN = 125

# Task Scheduler's own "last result" numbers (HRESULTs shown in decimal by `schtasks /V`).
LAST_RESULT_RUNNING = 0x41301  # SCHED_S_TASK_RUNNING
LAST_RESULT_NOT_RUN = 0x41303  # SCHED_S_TASK_HAS_NOT_RUN
LAST_RESULT_STOPPED = 0x41306  # SCHED_S_TASK_TERMINATED

# Hermes' localized "access is denied" vocabulary (en/es/cs/zh/ja/ko) plus the Dutch and French
# wording this owner's Windows is likely to use.
_ACCESS_DENIED = re.compile(
    r"access is denied|acceso denegado|přístup byl odepřen|拒绝访问|拒絕存取|"
    r"アクセスが拒否されました|액세스가 거부되었습니다|toegang geweigerd|accès refusé",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ServiceProblem(StrEnum):
    """Why an autostart call failed. Each has fixed owner-facing copy in `pa.cli.service`."""

    NOT_WINDOWS = "not_windows"
    NO_USER = "no_user"
    NOT_INSTALLED = "not_installed"
    NO_FOLDER = "no_folder"
    ACCESS_DENIED = "access_denied"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


# One short lower-case phrase per problem, for a line that sits inside a longer sentence (the
# onboarding step). The full copy, with the fix, is `pa.cli.service.PROBLEM_COPY`.
PROBLEM_SUMMARY: dict[ServiceProblem, str] = {
    ServiceProblem.NOT_WINDOWS: "autostart is only available on Windows",
    ServiceProblem.NO_USER: "Windows did not say which account this is",
    ServiceProblem.NOT_INSTALLED: "John AI is not installed as the john command",
    ServiceProblem.NO_FOLDER: "no settings folder was found",
    ServiceProblem.ACCESS_DENIED: "Windows refused the request",
    ServiceProblem.TIMED_OUT: "the Task Scheduler did not answer in time",
    ServiceProblem.UNAVAILABLE: "schtasks.exe could not be started",
    ServiceProblem.FAILED: "Windows could not create the task",
}


class ServiceError(Exception):
    """An autostart call that did not work. Carries a category and, for `--verbose`, the exit code;
    never Windows' own words, which may be localized and could name paths."""

    def __init__(self, problem: ServiceProblem, code: int | None = None) -> None:
        super().__init__(problem.value)
        self.problem = problem
        self.code = code


@dataclass(frozen=True, slots=True)
class SchtasksResult:
    code: int
    stdout: str = ""
    stderr: str = ""


SchtasksRunner = Callable[[Sequence[str]], SchtasksResult]


def current_platform() -> str:
    """`sys.platform`, in one place so the test suite can keep every unseamed call away from the
    real Task Scheduler (tests/conftest.py)."""
    return sys.platform


def _real_exists(path: str) -> bool:
    return Path(path).exists()


@dataclass(frozen=True, slots=True)
class ServiceHost:
    """What an autostart call reads from the machine. Every default is the real thing; a test
    replaces what it needs (the runner above all: no test ever reaches `schtasks.exe`)."""

    platform: str | None = None
    runner: SchtasksRunner | None = None
    argv0: str | None = None  # how this process was started; default `sys.argv[0]`
    which: Callable[[str], str | None] | None = None  # PATH lookup; default `shutil.which`
    cwd: str | None = None  # the folder the command was run in
    environ: Mapping[str, str] | None = None
    exists: Callable[[str], bool] | None = None
    temp_dir: Path | None = None

    @property
    def supported(self) -> bool:
        return (self.platform or current_platform()) == "win32"

    def require_windows(self) -> None:
        if not self.supported:
            raise ServiceError(ServiceProblem.NOT_WINDOWS)

    def run(self, args: Sequence[str]) -> SchtasksResult:
        return (self.runner or run_schtasks)(list(args))

    def has(self, path: str) -> bool:
        return (self.exists or _real_exists)(path)


# --- the schtasks.exe wrapper -----------------------------------------------------------------


def _console_code_pages() -> list[str]:
    """The code pages a console tool writes to a pipe, most likely first: the console output page,
    the OEM page, then the ANSI page, read from kernel32 so Python's UTF-8 mode cannot hide them."""
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    pages: list[str] = []
    if kernel32 is not None:
        for getter in ("GetConsoleOutputCP", "GetOEMCP", "GetACP"):
            try:
                page = int(getattr(kernel32, getter)())
            except (AttributeError, OSError, ValueError):
                continue
            if page > 0 and f"cp{page}" not in pages:
                pages.append(f"cp{page}")
    return pages or [locale.getpreferredencoding(False) or "utf-8"]


def decode_output(data: bytes, code_pages: Sequence[str] | None = None) -> str:
    """Text from captured `schtasks.exe` bytes. A localized Windows writes the OEM or ANSI code
    page even when Python runs in UTF-8 mode, so UTF-8 alone mangles an account or folder name
    with an accent and a strict decode would raise inside subprocess' reader. Order: UTF-16 with
    a byte-order mark, strict UTF-8, the console code pages, then a lossy decode that cannot
    raise."""
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    pages = _console_code_pages() if code_pages is None else code_pages
    for encoding in ("utf-8", *pages):
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _schtasks_path() -> str:
    """The system's own `schtasks.exe` by absolute path, never a PATH search a planted file in the
    current folder could win."""
    root = os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return str(PureWindowsPath(root) / "System32" / "schtasks.exe")


def run_schtasks(args: Sequence[str]) -> SchtasksResult:
    """Run `schtasks.exe` with a list of arguments (no shell), a hard timeout and no console
    window. A call that never finished or never started comes back with an invented exit code,
    not an exception."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed system path, code-built argv, no shell
            [_schtasks_path(), *args],
            capture_output=True,
            timeout=SCHTASKS_TIMEOUT_S,
            check=False,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return SchtasksResult(CODE_TIMED_OUT)
    except OSError:
        return SchtasksResult(CODE_NOT_RUN)
    return SchtasksResult(
        done.returncode, decode_output(done.stdout or b""), decode_output(done.stderr or b"")
    )


# --- the argument lists (code-owned, asserted exactly by the tests) ------------------------------


def create_argv(xml_path: str) -> list[str]:
    """`/F` replaces a task of the same name, so installing twice updates the one task. No `/RU`,
    `/RP` or `/RL`: the XML names the user, the interactive token and the lowest run level."""
    return ["/Create", "/F", "/TN", TASK_NAME, "/XML", xml_path]


def query_argv(*extra: str) -> list[str]:
    return ["/Query", "/TN", TASK_NAME, *extra]


def delete_argv() -> list[str]:
    """The one task by its exact name; no wildcard, no folder."""
    return ["/Delete", "/TN", TASK_NAME, "/F"]


# --- what the task runs -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskSpec:
    user: str
    command: str  # an absolute program path, quoted when it holds a space
    arguments: str
    working_dir: str


def _clean(value: str, what: ServiceProblem) -> str:
    if not value.strip() or _CONTROL.search(value) or '"' in value:
        raise ServiceError(what)
    return value


def _task_user(environ: Mapping[str, str]) -> str:
    name = environ.get("USERNAME", "").strip()
    if not name:
        raise ServiceError(ServiceProblem.NO_USER)
    domain = environ.get("USERDOMAIN", "").strip()
    user = f"{domain}\\{name}" if domain and "\\" not in name else name
    if _CONTROL.search(user):
        raise ServiceError(ServiceProblem.NO_USER)
    return user


def _is_installed_john(path: str, host: ServiceHost) -> bool:
    """An absolute path to a `john` command that exists and does not live in a project checkout's
    environment. `uv run john` from a clone runs the copy in the clone's `.venv`; a task that
    pointed there would break when the clone moves or its environment is rebuilt, and is not the
    installed command."""
    pure = PureWindowsPath(path)
    return (
        pure.is_absolute()
        and pure.stem.lower() == "john"
        and pure.suffix.lower() in {"", ".exe", ".cmd"}
        and ".venv" not in {part.lower() for part in pure.parts}
        and host.has(path)
    )


def _recorded_install(host: ServiceHost, environ: Mapping[str, str]) -> list[str]:
    """The launchers the installer recorded, the venv's `john.exe` before the `john.cmd` shim.
    Empty when there is no `install.json`: a computer that never ran the installer."""
    base = environ.get("LOCALAPPDATA", "").strip()
    if not base or not PureWindowsPath(base).is_absolute():
        return []
    root = PureWindowsPath(base) / INSTALL_DIR
    if not host.has(str(root / INSTALL_RECORD)):
        return []
    return [str(root / "venv" / "Scripts" / "john.exe"), str(root / "bin" / "john.cmd")]


def _launcher(host: ServiceHost) -> tuple[str, str]:
    """The program and its arguments: the installed `john` that is running now (`sys.argv[0]`),
    else the one `which john` finds, else the one the installer recorded, started with `run`.
    The venv's `john.exe` is preferred; the `john.cmd` shim is used when that is what resolves.
    Nothing else is ever started: no interpreter, no `python -m`, no `uv`, no `pa`. A `john` that
    is not installed as a command (started from a checkout, or no installer ever ran) is
    refused."""
    argv0 = host.argv0 if host.argv0 is not None else (sys.argv[0] if sys.argv else "")
    found = (host.which or shutil.which)("john")
    environ = host.environ if host.environ is not None else os.environ
    for candidate in (argv0, found or "", *_recorded_install(host, environ)):
        if candidate and _is_installed_john(candidate, host):
            return _clean(candidate, ServiceProblem.NOT_INSTALLED), "run"
    raise ServiceError(ServiceProblem.NOT_INSTALLED)


def _working_dir(host: ServiceHost, data_dir: str) -> str:
    """The folder `john run` should start in. It reads `.env` from the current folder and then the
    data directory, the current folder winning, so the folder this command ran in is kept when it
    holds a `.env`; otherwise the data directory. Task Scheduler would otherwise start in
    `System32` and read neither."""
    here = host.cwd if host.cwd is not None else str(Path.cwd())
    if PureWindowsPath(here).is_absolute() and host.has(str(PureWindowsPath(here) / ".env")):
        return _clean(here, ServiceProblem.NO_FOLDER)
    if PureWindowsPath(data_dir).is_absolute() and host.has(data_dir):
        return _clean(data_dir, ServiceProblem.NO_FOLDER)
    raise ServiceError(ServiceProblem.NO_FOLDER)


def build_spec(host: ServiceHost, data_dir: str) -> TaskSpec:
    program, arguments = _launcher(host)
    environ = host.environ if host.environ is not None else os.environ
    quoted = f'"{program}"' if re.search(r"\s", program) else program
    return TaskSpec(
        user=_task_user(environ),
        command=quoted,
        arguments=arguments,
        working_dir=_working_dir(host, data_dir),
    )


def build_task_xml(spec: TaskSpec) -> str:
    """Task Scheduler XML for the one task. Every value is escaped; the structure is fixed."""
    user = escape(spec.user)
    lines = [
        '<?xml version="1.0" encoding="UTF-16"?>',
        '<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">',
        "  <RegistrationInfo>",
        f"    <Description>{escape(DESCRIPTION)}</Description>",
        "  </RegistrationInfo>",
        "  <Triggers>",
        "    <LogonTrigger>",
        "      <Enabled>true</Enabled>",
        f"      <UserId>{user}</UserId>",
        f"      <Delay>{LOGON_DELAY}</Delay>",
        "    </LogonTrigger>",
        "  </Triggers>",
        "  <Principals>",
        '    <Principal id="Author">',
        f"      <UserId>{user}</UserId>",
        "      <LogonType>InteractiveToken</LogonType>",
        "      <RunLevel>LeastPrivilege</RunLevel>",
        "    </Principal>",
        "  </Principals>",
        "  <Settings>",
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
        "    <AllowHardTerminate>true</AllowHardTerminate>",
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>",
        "    <AllowStartOnDemand>true</AllowStartOnDemand>",
        "    <Enabled>true</Enabled>",
        "    <Hidden>false</Hidden>",
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>",
        "    <WakeToRun>false</WakeToRun>",
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
        "    <Priority>7</Priority>",
        "    <RestartOnFailure>",
        f"      <Interval>{RESTART_INTERVAL}</Interval>",
        f"      <Count>{RESTART_COUNT}</Count>",
        "    </RestartOnFailure>",
        "  </Settings>",
        '  <Actions Context="Author">',
        "    <Exec>",
        f"      <Command>{escape(spec.command)}</Command>",
        f"      <Arguments>{escape(spec.arguments)}</Arguments>",
        f"      <WorkingDirectory>{escape(spec.working_dir)}</WorkingDirectory>",
        "    </Exec>",
        "  </Actions>",
        "</Task>",
    ]
    return "\r\n".join(lines) + "\r\n"


# --- the three calls --------------------------------------------------------------------------


def _failure(result: SchtasksResult) -> ServiceError:
    if result.code == CODE_TIMED_OUT:
        return ServiceError(ServiceProblem.TIMED_OUT, result.code)
    if result.code == CODE_NOT_RUN:
        return ServiceError(ServiceProblem.UNAVAILABLE, result.code)
    if _ACCESS_DENIED.search(f"{result.stderr}\n{result.stdout}"):
        return ServiceError(ServiceProblem.ACCESS_DENIED, result.code)
    return ServiceError(ServiceProblem.FAILED, result.code)


def is_installed(host: ServiceHost) -> bool:
    """Is there a task named `John AI`? A call that could not be made is an error, not an
    answer; any other non-zero exit is "no such task" (the words are localized, so they are not
    read)."""
    host.require_windows()
    found = host.run(query_argv())
    if found.code in {CODE_TIMED_OUT, CODE_NOT_RUN} or (
        found.code != 0 and _ACCESS_DENIED.search(f"{found.stderr}\n{found.stdout}")
    ):
        raise _failure(found)
    return found.code == 0


@dataclass(frozen=True, slots=True)
class InstallResult:
    updated: bool  # a task of that name existed and was replaced
    command: str
    working_dir: str


def install(host: ServiceHost, data_dir: str) -> InstallResult:
    """Create the task, or replace it when it exists. Nothing is created when the program or the
    folder cannot be found."""
    host.require_windows()
    spec = build_spec(host, data_dir)
    existed = is_installed(host)
    root = host.temp_dir if host.temp_dir is not None else Path(tempfile.gettempdir())
    with tempfile.TemporaryDirectory(prefix="john-ai-", dir=root) as work:
        xml_path = Path(work) / "task.xml"
        # UTF-16 with a byte-order mark: the XML declares it, and it carries any accented name.
        xml_path.write_text(build_task_xml(spec), encoding="utf-16", newline="")
        created = host.run(create_argv(str(xml_path)))
    if created.code != 0:
        raise _failure(created)
    return InstallResult(existed, spec.command, spec.working_dir)


def uninstall(host: ServiceHost) -> bool:
    """Remove only the `John AI` task. True when it was removed, False when there was none."""
    if not is_installed(host):
        return False
    deleted = host.run(delete_argv())
    if deleted.code != 0:
        raise _failure(deleted)
    return True


@dataclass(frozen=True, slots=True)
class TaskStatus:
    installed: bool
    enabled: bool | None = None  # None: the definition could not be read
    last_result: int | None = None  # Task Scheduler's number; None: not readable
    target_exists: bool | None = None  # the program the task starts is still there

    @property
    def running(self) -> bool:
        return self.last_result == LAST_RESULT_RUNNING


def _first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
    return match.group(1) if match else None


def _is_enabled(definition: str) -> bool | None:
    settings = _first(r"<Settings>.*?<Enabled>\s*(true|false)\s*</Enabled>", definition)
    if settings is None:
        return None
    trigger = _first(r"<LogonTrigger>.*?<Enabled>\s*(true|false)\s*</Enabled>", definition)
    return settings.lower() == "true" and (trigger or "true").lower() == "true"


def _last_result(listing: str) -> int | None:
    """The "Last Result" column of `schtasks /Query /V /FO CSV /NH`. The columns keep their order
    in every language (only the header words are localized, and `/NH` drops the header)."""
    try:
        row = next(csv.reader(io.StringIO(listing.strip())))
        return int(row[6].strip(), 0)
    except (StopIteration, IndexError, ValueError, csv.Error):
        return None


def read_status(host: ServiceHost) -> TaskStatus:
    host.require_windows()
    if not is_installed(host):
        return TaskStatus(installed=False)
    definition = host.run(query_argv("/XML"))
    enabled = target_exists = None
    if definition.code == 0:
        enabled = _is_enabled(definition.stdout)
        command = _first(r"<Command>(.*?)</Command>", definition.stdout)
        if command is not None:
            target_exists = host.has(unescape(command).strip().strip('"'))
    listing = host.run(query_argv("/V", "/FO", "CSV", "/NH"))
    last = _last_result(listing.stdout) if listing.code == 0 else None
    return TaskStatus(True, enabled, last, target_exists)
