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
(the installed `john` command, the data folder, the current account's name), written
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

from pa.ops.install import install_command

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
    "current_account",
    "current_platform",
    "current_sid",
    "decode_output",
    "delete_argv",
    "env_left_behind",
    "install",
    "is_installed",
    "list_argv",
    "query_argv",
    "read_status",
    "run_schtasks",
    "system_directory",
    "uninstall",
    "work_root",
]

TASK_NAME = "John AI"
SCHTASKS_TIMEOUT_S = 15.0
LOGON_DELAY = "PT30S"  # let the network and the Credential Manager settle after sign-in
RESTART_INTERVAL = "PT2M"
RESTART_COUNT = 5  # bounded: a crash loop stops after five restarts and waits for the next sign-in
# What installs `john` as a command on this computer (scripts/install.ps1, slice D11.5). The one
# place this text lives; the refusal for a `john` that is not installed (cli/service.py) reads it.
JOHN_INSTALL_HINT = install_command(windows=True)
# Where that installer puts John AI: a private venv with `john.exe`, a `john.cmd` shim on PATH and
# a record of the install, all under %LOCALAPPDATA%\JohnAI (`pa.ops.install.layout_for`; a test
# pins that the two agree).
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

# Hermes' localized "access is denied" vocabulary (en/es/cs/zh/ja/ko) plus the Dutch, French,
# Portuguese and German wording this owner's Windows is likely to use. It only decides which
# message an error gets; no decision about whether a task exists ever reads a word.
_ACCESS_DENIED = re.compile(
    r"access is denied|acceso denegado|přístup byl odepřen|拒绝访问|拒絕存取|"
    r"アクセスが拒否されました|액세스가 거부되었습니다|toegang geweigerd|accès refusé|"
    r"acesso negado|zugriff verweigert",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LOCAL_DRIVE = re.compile(r"[A-Za-z]:")
_CMD_METACHARACTERS = re.compile(r"[&^%!()|<>]")
# Folders a program may start from: the user's own profile, or Program Files. Anything else (the
# root of a drive, a shared or temporary folder) may be writable by other accounts.
_SAFE_ROOTS = ("USERPROFILE", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")


class ServiceProblem(StrEnum):
    """Why an autostart call failed. Each has fixed owner-facing copy in `pa.cli.service`."""

    NOT_WINDOWS = "not_windows"
    NO_USER = "no_user"
    NOT_INSTALLED = "not_installed"
    UNSAFE_LAUNCHER = "unsafe_launcher"
    NOT_OURS = "not_ours"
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
    ServiceProblem.UNSAFE_LAUNCHER: "the john command is in a folder other accounts may write to",
    ServiceProblem.NOT_OURS: "a task named John AI exists that John AI did not create",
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


def current_account() -> str | None:
    """`DOMAIN\\user` of the account this process runs as, from its token (`GetUserNameExW` with
    `NameSamCompatible`), not from `USERNAME` or `USERDOMAIN`, which any parent process can set."""
    secur32 = getattr(getattr(ctypes, "windll", None), "secur32", None)
    if secur32 is None:
        return None
    try:
        size = ctypes.c_ulong(0)
        secur32.GetUserNameExW(2, None, ctypes.byref(size))  # fails and says how much room
        if size.value == 0:
            return None
        buffer = ctypes.create_unicode_buffer(size.value)
        if not secur32.GetUserNameExW(2, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    except (OSError, AttributeError, ValueError):
        return None


def current_sid() -> str | None:
    """The string SID of this process' user (Task Scheduler may store a SID where the task was
    given a name), or None when it cannot be read."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    from ctypes import wintypes

    try:
        kernel32, advapi32 = windll.kernel32, windll.advapi32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return None
        try:
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
                return None
            sid = ctypes.c_void_p.from_buffer(buffer)  # TOKEN_USER starts with the SID pointer
            text = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                return None
            value = text.value
            kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
            return value
        finally:
            kernel32.CloseHandle(token)
    except (OSError, AttributeError, ValueError, TypeError):
        return None


def system_directory() -> str | None:
    """Windows' own system folder (`GetSystemDirectoryW`), not the `SYSTEMROOT` variable."""
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(260)
        length = kernel32.GetSystemDirectoryW(buffer, 260)
    except (OSError, AttributeError, ValueError):
        return None
    return buffer.value if 0 < length < 260 else None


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
    temp_dir: Path | None = None  # where the throw-away XML folder goes; default under JohnAI
    account: Callable[[], str | None] | None = None  # `DOMAIN\\user` from the token
    sid: Callable[[], str | None] | None = None
    system_dir: Callable[[], str | None] | None = None

    @property
    def supported(self) -> bool:
        return (self.platform or current_platform()) == "win32"

    def require_windows(self) -> None:
        if not self.supported:
            raise ServiceError(ServiceProblem.NOT_WINDOWS)

    def run(self, args: Sequence[str]) -> SchtasksResult:
        if self.runner is not None:
            return self.runner(list(args))
        return run_schtasks(args, system_dir=(self.system_dir or system_directory)())

    def has(self, path: str) -> bool:
        return (self.exists or _real_exists)(path)

    def variables(self) -> Mapping[str, str]:
        return self.environ if self.environ is not None else os.environ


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


def run_schtasks(args: Sequence[str], *, system_dir: str | None = None) -> SchtasksResult:
    """Run the system's own `schtasks.exe` (from `system_dir`, the folder Windows reports, never a
    PATH search a planted file could win) with a list of arguments (no shell), a hard timeout and
    no console window. A call that never finished or never started comes back with an invented
    exit code, not an exception."""
    if not system_dir or not _is_local(system_dir):
        return SchtasksResult(CODE_NOT_RUN)
    try:
        done = subprocess.run(  # noqa: S603 - fixed system path, code-built argv, no shell
            [str(PureWindowsPath(system_dir) / "schtasks.exe"), *args],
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


def list_argv() -> list[str]:
    """Every task, as CSV without a header: the first column is the full task name in every
    language, so whether `John AI` exists is decided by an exact match, never by a message."""
    return ["/Query", "/FO", "CSV", "/NH"]


def delete_argv() -> list[str]:
    """The one task by its exact name; no wildcard, no folder."""
    return ["/Delete", "/TN", TASK_NAME, "/F"]


# --- what the task runs -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskSpec:
    user: str
    command: str  # an absolute local program path in double quotes
    arguments: str
    working_dir: str


def _clean(value: str, what: ServiceProblem) -> str:
    if not value.strip() or _CONTROL.search(value) or '"' in value:
        raise ServiceError(what)
    return value


def _is_local(path: str) -> bool:
    """An absolute path on a local drive letter. A UNC path (`\\\\server\\share`) and a device path
    (`\\\\?\\C:`) are not: they name a machine this one does not control, and probing them is a
    network call."""
    pure = PureWindowsPath(path)
    return bool(_LOCAL_DRIVE.fullmatch(pure.drive)) and bool(pure.root)


def _variable(environ: Mapping[str, str], name: str) -> str:
    wanted = name.casefold()
    for key, value in environ.items():
        if key.casefold() == wanted:
            return value.strip()
    return ""


def _task_user(host: ServiceHost) -> str:
    account = (host.account or current_account)()
    if account is None or not account.strip() or _CONTROL.search(account):
        raise ServiceError(ServiceProblem.NO_USER)
    return account.strip()


def _in_a_safe_folder(path: PureWindowsPath, environ: Mapping[str, str]) -> bool:
    for name in _SAFE_ROOTS:
        root = _variable(environ, name)
        if root and _is_local(root) and PureWindowsPath(root) in path.parents:
            return True
    return False


def _judge(path: str, host: ServiceHost) -> str:
    """`ok`, `unsafe` (a `john` that must not be started) or `skip` (not a `john` at all)."""
    pure = PureWindowsPath(path)
    if pure.stem.lower() != "john" or pure.suffix.lower() not in {".exe", ".cmd"}:
        return "skip"
    if not pure.is_absolute():
        return "skip"
    if ".venv" in {part.lower() for part in pure.parts}:
        return "skip"  # `uv run john` from a clone: not the installed command
    if not _is_local(path):
        return "unsafe"  # a UNC or device path: refused without being touched
    if not host.has(path):
        return "skip"
    if _CONTROL.search(path) or '"' in path:
        return "unsafe"
    if pure.suffix.lower() == ".cmd" and _CMD_METACHARACTERS.search(path):
        return "unsafe"  # cmd.exe would read these as operators
    if not _in_a_safe_folder(pure, host.variables()):
        return "unsafe"
    return "ok"


def _recorded_install(host: ServiceHost, environ: Mapping[str, str]) -> list[str]:
    """The launchers the installer recorded, the venv's `john.exe` before the `john.cmd` shim.
    Empty when there is no `install.json`: a computer that never ran the installer."""
    base = _variable(environ, "LOCALAPPDATA")
    if not base or not _is_local(base):
        return []
    root = PureWindowsPath(base) / INSTALL_DIR
    if not host.has(str(root / INSTALL_RECORD)):
        return []
    return [str(root / "venv" / "Scripts" / "john.exe"), str(root / "bin" / "john.cmd")]


def _launcher(host: ServiceHost) -> tuple[str, str]:
    """The program and its arguments: the installed `john` that is running now (`sys.argv[0]`),
    else the one `which john` finds, else the one the installer recorded, started with `run`.
    A `.exe` is preferred to a `.cmd` shim, also the one that sits beside it. Nothing else is ever
    started: no interpreter, no `python -m`, no `uv`, no `pa`. A `john` that is not installed as
    a command (started from a checkout, or no installer ever ran) is refused; so is one that is
    on a network path, in a folder other accounts may write to, or a `.cmd` whose path holds
    characters `cmd.exe` would read as operators."""
    argv0 = host.argv0 if host.argv0 is not None else (sys.argv[0] if sys.argv else "")
    if argv0 and not PureWindowsPath(argv0).suffix:
        argv0 += ".exe"  # a launcher started by name has no extension in argv[0]
    found = (host.which or shutil.which)("john")
    candidates = (argv0, found or "", *_recorded_install(host, host.variables()))
    good: list[str] = []
    unsafe = False
    for candidate in candidates:
        if not candidate:
            continue
        verdict = _judge(candidate, host)
        unsafe = unsafe or verdict == "unsafe"
        if verdict == "ok" and PureWindowsPath(candidate).suffix.lower() == ".cmd":
            sibling = str(PureWindowsPath(candidate).with_suffix(".exe"))
            if _judge(sibling, host) == "ok":
                candidate = sibling
        if candidate not in good and (verdict == "ok"):
            good.append(candidate)
    if good:
        chosen = next((c for c in good if c.lower().endswith(".exe")), good[0])
        return _clean(chosen, ServiceProblem.UNSAFE_LAUNCHER), "run"
    raise ServiceError(ServiceProblem.UNSAFE_LAUNCHER if unsafe else ServiceProblem.NOT_INSTALLED)


def _working_dir(host: ServiceHost, data_dir: str) -> str:
    """Always the data directory. `Settings` reads `.env` from the data directory and from the
    current folder (`pa.ops.paths.env_search_paths`), so with this as the working directory the
    task reads one `.env`, the one in the data folder, whatever folder the installer ran from.
    Task Scheduler would otherwise start in `System32`."""
    if not _is_local(data_dir) or not host.has(data_dir):
        raise ServiceError(ServiceProblem.NO_FOLDER)
    return _clean(data_dir, ServiceProblem.NO_FOLDER)


def env_left_behind(host: ServiceHost, data_dir: str) -> bool:
    """Is there a `.env` in the folder the command ran in that the task will not read? True when
    that folder is not the data folder (a `.env` there is read by `john` typed in that folder,
    never by the task)."""
    here = host.cwd if host.cwd is not None else str(Path.cwd())
    if not _is_local(here) or PureWindowsPath(here) == PureWindowsPath(data_dir):
        return False
    return host.has(str(PureWindowsPath(here) / ".env"))


def build_spec(host: ServiceHost, data_dir: str) -> TaskSpec:
    program, arguments = _launcher(host)
    return TaskSpec(
        user=_task_user(host),
        command=f'"{program}"',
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


def _lists_the_task(listing: str) -> bool:
    try:
        return any(row and row[0] == "\\" + TASK_NAME for row in csv.reader(io.StringIO(listing)))
    except csv.Error:
        raise ServiceError(ServiceProblem.FAILED) from None


def is_installed(host: ServiceHost) -> bool:
    """Is there a task named `John AI` in the root folder? The tasks are listed and the name is
    matched exactly, so the answer does not depend on the Windows language. A call that did not
    succeed, for any reason, is an error and never "not installed"."""
    host.require_windows()
    listing = host.run(list_argv())
    if listing.code != 0:
        raise _failure(listing)
    return _lists_the_task(listing.stdout)


def _definition(host: ServiceHost) -> str:
    found = host.run(query_argv("/XML"))
    if found.code != 0:
        raise _failure(found)
    return found.stdout


def _is_ours(definition: str, host: ServiceHost) -> bool:
    """Did John AI create this task? All three have to hold: the description is ours, the program
    is a `john` command, and every user named is the current account (or its SID: Task Scheduler
    may store either). Otherwise the task is someone else's and is never replaced or deleted."""
    description = _first(r"<Description>(.*?)</Description>", definition)
    if description is None or unescape(description).strip() != DESCRIPTION:
        return False
    command = _first(r"<Command>(.*?)</Command>", definition)
    if command is None:
        return False
    program = PureWindowsPath(unescape(command).strip().strip('"'))
    if program.stem.lower() != "john" or program.suffix.lower() not in {".exe", ".cmd"}:
        return False
    users = [
        unescape(u).strip().casefold()
        for u in re.findall(r"<UserId>(.*?)</UserId>", definition, re.DOTALL)
    ]
    if not users:
        return False
    sid = (host.sid or current_sid)()
    allowed = {_task_user(host).casefold()} | ({sid.casefold()} if sid else set())
    return all(user in allowed for user in users)


@dataclass(frozen=True, slots=True)
class InstallResult:
    updated: bool  # a task of that name existed and was replaced
    command: str
    working_dir: str
    env_left_behind: bool = False  # a `.env` in the folder the command ran in is not used


def install(host: ServiceHost, data_dir: str) -> InstallResult:
    """Create the task, or replace it when it is ours. Nothing is created when the program or the
    folder cannot be found, and a task of that name that John AI did not create is never touched."""
    host.require_windows()
    spec = build_spec(host, data_dir)
    existed = is_installed(host)
    if existed and not _is_ours(_definition(host), host):
        raise ServiceError(ServiceProblem.NOT_OURS)
    leftover = env_left_behind(host, data_dir)
    try:
        root = host.temp_dir if host.temp_dir is not None else Path(work_root(host.variables()))
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="john-ai-", dir=root) as work:
            xml_path = Path(work) / "task.xml"
            # UTF-16 with a byte-order mark: the XML declares it, and it carries any accent.
            xml_path.write_text(build_task_xml(spec), encoding="utf-16", newline="")
            created = host.run(create_argv(str(xml_path)))
    except (OSError, UnicodeError):
        raise ServiceError(ServiceProblem.FAILED) from None  # no path, no traceback
    if created.code != 0:
        raise _failure(created)
    return InstallResult(existed, spec.command, spec.working_dir, leftover)


def work_root(environ: Mapping[str, str]) -> str:
    """Where the throw-away XML folder goes: `%LOCALAPPDATA%\\JohnAI`, the user's own folder, not
    `%TEMP%`, which other programs write to."""
    base = _variable(environ, "LOCALAPPDATA")
    if not base or not _is_local(base):
        raise ServiceError(ServiceProblem.NO_FOLDER)
    return str(PureWindowsPath(base) / INSTALL_DIR)


def uninstall(host: ServiceHost) -> bool:
    """Remove only the `John AI` task, and only if John AI created it. True when it was removed,
    False when there was none."""
    if not is_installed(host):
        return False
    if not _is_ours(_definition(host), host):
        raise ServiceError(ServiceProblem.NOT_OURS)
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
    ours: bool | None = None  # John AI created this definition (None: it was not read)

    @property
    def running(self) -> bool:
        return self.last_result == LAST_RESULT_RUNNING


def _first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
    return match.group(1) if match else None


def _is_enabled(definition: str) -> bool | None:
    settings_block = _first(r"<Settings\b[^>]*>(.*?)</Settings>", definition)
    if settings_block is None:
        return None
    settings = _first(r"<Enabled>\s*(true|false)\s*</Enabled>", settings_block)
    if settings is None:
        return None
    trigger_block = _first(r"<LogonTrigger\b[^>]*>(.*?)</LogonTrigger>", definition)
    trigger = (
        None
        if trigger_block is None
        else _first(r"<Enabled>\s*(true|false)\s*</Enabled>", trigger_block)
    )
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
    """What the Task Scheduler says about the task, with two read-only queries. A definition John
    AI did not create is reported as such (`ours` False), never as a working autostart. Only a
    local drive path is checked for existence; a network path is not touched."""
    host.require_windows()
    if not is_installed(host):
        return TaskStatus(installed=False)
    definition = _definition(host)
    ours = _is_ours(definition, host)
    command = _first(r"<Command>(.*?)</Command>", definition)
    target_exists = None
    if command is not None:
        program = unescape(command).strip().strip('"')
        target_exists = _is_local(program) and host.has(program)
    listing = host.run(query_argv("/V", "/FO", "CSV", "/NH"))
    last = _last_result(listing.stdout) if listing.code == 0 else None
    return TaskStatus(True, _is_enabled(definition), last, target_exists, ours)
