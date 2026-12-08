"""Personal-storage gate (AD-16, H-7): personal mode is refused until every check passes.

`StorageGuard.admit` runs six checks and reports each one; `require_personal_admission` raises
`PaError(PERMISSION_DENIED)` naming the failed ones. There is no flag that skips it, and anything
that cannot be verified counts as failed ("not verified"), never as passed.

The two probes that read the real system (volume encryption and the directory's access list)
are fixed commands: the program and its arguments are literals, the only variable input is a
path or a drive letter validated before use, and the drive travels in an environment variable,
not in the command text. Both only read state; nothing is changed.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import run_retention_smoke
from pa.ops.config import Settings
from pa.ops.engine import SqliteProfile, sqlite_profile
from pa.ops.secrets import SecretStore, open_windows_secret_store

COMMAND_TIMEOUT_S = 20.0
BITLOCKER_ENCRYPTED = 1  # the only System.Volume.BitLockerProtection value that counts

Runner = Callable[[Sequence[str], Mapping[str, str]], tuple[int, str]]


def find_repo_root(start: Path | None = None) -> Path | None:
    """Nearest parent holding pyproject.toml, or None when running from an installed wheel."""
    here = (start or Path(__file__)).resolve()
    for parent in (here, *here.parents):
        if (parent / "pyproject.toml").is_file():
            return parent
    return None


class AdmissionCheckName(StrEnum):
    DATA_DIR = "data_dir"
    SQLITE_ENGINE = "sqlite_engine"
    SECRET_STORE = "secret_store"  # noqa: S105  # pragma: allowlist secret  (a check name, not a credential)
    VOLUME_ENCRYPTION = "volume_encryption"
    DIRECTORY_ACCESS = "directory_access"
    RETENTION_SMOKE = "retention_smoke"


@dataclass(frozen=True, slots=True)
class AdmissionCheck:
    name: AdmissionCheckName
    passed: bool
    reason: str


@dataclass(frozen=True, slots=True)
class AdmissionReport:
    checks: tuple[AdmissionCheck, ...]

    @property
    def failed(self) -> tuple[AdmissionCheck, ...]:
        return tuple(c for c in self.checks if not c.passed)

    @property
    def admitted(self) -> bool:
        return bool(self.checks) and not self.failed

    def get(self, name: AdmissionCheckName) -> AdmissionCheck:
        return next(c for c in self.checks if c.name is name)


class EncryptionProbe(Protocol):
    def protection_value(self, directory: Path) -> int:
        """The volume's protection value for `directory`; raise when it cannot be read."""
        ...


class AccessProbe(Protocol):
    def problems_for(self, directory: Path) -> tuple[str, ...]:
        """Reasons the directory is reachable by someone else; empty means private to the user.
        Raise when the access list cannot be read or understood."""
        ...


def nearest_existing(path: Path) -> Path:
    """The closest folder at or above `path` that exists: what a folder created at `path`
    inherits from (its ACL on Windows)."""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(path.anchor)


def _run_command(argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
    # No shell, a literal program path and a timeout; callers never pass free-form text.
    done = subprocess.run(  # noqa: S603  # fixed argv, shell=False, see module docstring
        list(argv),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=COMMAND_TIMEOUT_S,
        env=dict(env),
        check=False,
        stdin=subprocess.DEVNULL,
    )
    return done.returncode, done.stdout


def _system32(program: str) -> str:
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return str(Path(root) / "System32" / program)


def _require_windows(platform: str, what: str) -> None:
    if platform != "win32":
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"{what} is only implemented on Windows")


# --- Volume encryption --------------------------------------------------------------------------

_DRIVE = re.compile(r"^([A-Za-z]):[\\/]")
_BITLOCKER_SCRIPT = (
    "(New-Object -ComObject Shell.Application).NameSpace($env:PA_PROBE_DRIVE)"
    ".Self.ExtendedProperty('System.Volume.BitLockerProtection')"
)


class BitLockerProbe:
    """Reads the shell property `System.Volume.BitLockerProtection` of the data drive.

    No administrator rights are needed. The drive letter is validated against `X:\\` and passed
    through the environment; the PowerShell text is a constant.
    """

    def __init__(self, runner: Runner = _run_command, platform: str | None = None) -> None:
        self._runner = runner
        self._platform = sys.platform if platform is None else platform

    def protection_value(self, directory: Path) -> int:
        _require_windows(self._platform, "volume encryption check")
        match = _DRIVE.match(os.fspath(directory))
        if match is None:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "data directory is not on a lettered local drive; encryption not verified",
            )
        argv = [
            _system32("WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _BITLOCKER_SCRIPT,
        ]
        env = {**os.environ, "PA_PROBE_DRIVE": f"{match.group(1).upper()}:\\"}
        code, output = self._run(argv, env)
        text = output.strip()
        if code != 0 or not re.fullmatch(r"-?[0-9]+", text):
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "volume encryption state could not be read"
            )
        return int(text)

    def _run(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        try:
            return self._runner(argv, env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"volume encryption command failed ({type(exc).__name__})",
            ) from None


def default_encryption_probe() -> EncryptionProbe:
    return BitLockerProbe()


# --- Directory access ---------------------------------------------------------------------------

_ACE = re.compile(r"^(?P<who>.+?):(?P<perms>\(.*\))$")
_ALWAYS_ALLOWED = ("nt authority\\system", "builtin\\administrators")


def well_known_account_names() -> tuple[str, ...]:
    """SYSTEM and Administrators as this Windows spells them (a Portuguese one prints
    `AUTORIDADE NT` for the domain), case-folded `domain\\name`; the English names when the lookup
    fails or off Windows."""
    names: list[str] = list(_ALWAYS_ALLOWED)
    if sys.platform != "win32":
        return tuple(names)
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi32.LookupAccountSidW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.LookupAccountSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    for sid_text in ("S-1-5-18", "S-1-5-32-544"):
        sid = ctypes.c_void_p()
        if not advapi32.ConvertStringSidToSidW(sid_text, ctypes.byref(sid)):
            continue
        try:
            name_len, domain_len, use = wintypes.DWORD(256), wintypes.DWORD(256), wintypes.DWORD()
            name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            if advapi32.LookupAccountSidW(
                None,
                sid,
                name,
                ctypes.byref(name_len),
                domain,
                ctypes.byref(domain_len),
                ctypes.byref(use),
            ):
                names.append(f"{domain.value}\\{name.value}".casefold())
        finally:
            kernel32.LocalFree(sid)
    return tuple(names)


def parse_icacls(
    output: str,
    directory: str,
    *,
    current_user: str,
    always_allowed: Sequence[str] = _ALWAYS_ALLOWED,
) -> tuple[str, ...]:
    """Accounts other than the current user, SYSTEM and Administrators that `icacls` lists.
    `always_allowed` holds those two accounts' names as this system spells them.

    Deny entries are not grants and are skipped. Output that does not start with the directory
    that was asked about, or lists no entries at all, raises: it is "not verified", not "clean".
    """
    lines = output.splitlines()
    if not lines or not lines[0].lower().startswith(directory.lower()):
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "icacls output not recognised")
    allowed = {*(n.casefold() for n in always_allowed), current_user.casefold()}
    entries: list[str] = [lines[0][len(directory) :].strip()]
    for line in lines[1:]:
        if not line.strip():
            break
        entries.append(line.strip())
    problems: list[str] = []
    parsed = 0
    for entry in entries:
        match = _ACE.match(entry)
        if match is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "icacls entry not recognised")
        parsed += 1
        if "(DENY)" in match["perms"].upper():
            continue
        if match["who"].casefold() not in allowed:
            problems.append(f"{match['who']} has access")
    if parsed == 0:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "icacls listed no entries")
    return tuple(problems)


class IcaclsAccessProbe:
    """Windows: the directory's ACL may grant only the current user, SYSTEM and Administrators.

    `chmod` is not an access control on Windows, so the ACL is read with `icacls <dir>`.
    """

    def __init__(
        self,
        *,
        runner: Runner = _run_command,
        platform: str | None = None,
        current_user: str | None,
        well_known: Callable[[], Sequence[str]] = well_known_account_names,
    ) -> None:
        self._well_known = well_known
        self._runner = runner
        self._platform = sys.platform if platform is None else platform
        self._current_user = current_user

    def problems_for(self, directory: Path) -> tuple[str, ...]:
        _require_windows(self._platform, "directory access check")
        if not self._current_user:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "current Windows user is unknown")
        target = str(directory)
        try:
            code, output = self._runner([_system32("icacls.exe"), target], dict(os.environ))
        except (OSError, subprocess.SubprocessError) as exc:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"icacls failed to run ({type(exc).__name__})",
            ) from None
        if code != 0:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "icacls could not read the directory")
        return parse_icacls(
            output,
            target,
            current_user=self._current_user,
            always_allowed=(*_ALWAYS_ALLOWED, *self._well_known()),
        )

    def problems_for_new(self, directory: Path) -> tuple[str, ...]:
        """A data folder setup has not created yet inherits the ACL of its nearest existing
        parent (`ensure_private_directory` changes nothing on Windows), so that ACL is read. It
        is stricter than the folder will be: a parent entry that does not inherit still counts."""
        parent = nearest_existing(directory)
        return tuple(f"{p} (inherited from {parent})" for p in self.problems_for(parent))


def posix_access_problems(mode: int, owner_uid: int, current_uid: int) -> tuple[str, ...]:
    problems: list[str] = []
    if owner_uid != current_uid:
        problems.append("directory is owned by another user")
    if mode & 0o077:
        problems.append(f"mode is {mode & 0o777:03o}, expected 700")
    return tuple(problems)


class PosixAccessProbe:
    def __init__(self, platform: str | None = None) -> None:
        self._platform = sys.platform if platform is None else platform

    def problems_for(self, directory: Path) -> tuple[str, ...]:
        if self._platform == "win32":
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "POSIX modes do not apply on Windows")
        info = directory.stat()
        return posix_access_problems(info.st_mode, info.st_uid, os.getuid())  # pyright: ignore[reportAttributeAccessIssue]  # POSIX only; Windows returns above

    def problems_for_new(self, directory: Path) -> tuple[str, ...]:
        """`ensure_private_directory` creates the folder as this user with mode 700, so a folder
        setup has not created yet has nothing to report; setup must be able to create it."""
        if self._platform == "win32":
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "POSIX modes do not apply on Windows")
        parent = nearest_existing(directory)
        if not os.access(parent, os.W_OK | os.X_OK):
            return (f"{parent} does not let this user create the data folder",)
        return ()


def default_access_probe() -> AccessProbe:
    if sys.platform == "win32":
        from pa.ops.service import current_account  # process token, not spoofable env vars

        return IcaclsAccessProbe(current_user=current_account())
    return PosixAccessProbe()


def ensure_private_directory(path: Path) -> Path:
    """Create the data directory readable by the current user only.

    POSIX: mode 0o700, enforced even when the directory already existed. Windows: the directory
    inherits its parent's ACL, which `IcaclsAccessProbe` then verifies; nothing is changed.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        path.chmod(0o700)
    return path


# --- The gate -----------------------------------------------------------------------------------


def _described(exc: Exception) -> str:
    """Failure text without exception messages, which could carry paths or secrets."""
    if isinstance(exc, PaError):
        return exc.failure.message
    return type(exc).__name__


class StorageGuard:
    def __init__(
        self,
        *,
        secret_store_factory: Callable[[], SecretStore],
        encryption_probe: EncryptionProbe,
        access_probe: AccessProbe,
        retention_smoke: Callable[[], None] = run_retention_smoke,
        sqlite_probe: Callable[[], SqliteProfile] = sqlite_profile,
        repo_root: Path | None = None,
    ) -> None:
        self._secret_store_factory = secret_store_factory
        self._encryption = encryption_probe
        self._access = access_probe
        self._retention_smoke = retention_smoke
        self._sqlite_probe = sqlite_probe
        self._repo_root = repo_root

    @classmethod
    def production(cls, *, repo_root: Path | None = None) -> StorageGuard:
        """The real guard. Building it reads nothing; probes run only inside `admit`."""
        return cls(
            secret_store_factory=open_windows_secret_store,
            encryption_probe=default_encryption_probe(),
            access_probe=default_access_probe(),
            repo_root=repo_root,
        )

    def admit(self, settings: Settings) -> AdmissionReport:
        """Run every check (no early exit) so the owner sees all reasons at once."""
        try:
            data_dir = settings.data_dir.expanduser().resolve()
        except OSError as exc:
            reason = f"data directory cannot be resolved ({type(exc).__name__})"
            return AdmissionReport(
                tuple(AdmissionCheck(name, False, reason) for name in AdmissionCheckName)
            )
        return AdmissionReport(
            (
                self._check_data_dir(data_dir),
                self._check_sqlite(),
                self._check_secret_store(),
                self._check_encryption(data_dir),
                self._check_access(data_dir),
                self._check_retention(),
            )
        )

    def require_personal_admission(self, settings: Settings) -> AdmissionReport:
        if settings.mode is not RuntimeMode.PERSONAL:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "personal admission was requested while the mode is not personal",
            )
        report = self.admit(settings)
        if not report.admitted:
            detail = "; ".join(f"{c.name}: {c.reason}" for c in report.failed)
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                f"personal mode refused, failed checks: {detail}",
            )
        return report

    # Each check converts any exception into a failed check: a probe that cannot run must
    # never read as a pass, so the broad `except Exception` is deliberate (fail closed).

    def _check_data_dir(self, data_dir: Path) -> AdmissionCheck:
        name = AdmissionCheckName.DATA_DIR
        root = self._repo_root if self._repo_root is not None else find_repo_root()
        # No repository root means an installed package with no checkout to leak into.
        if root is not None:
            resolved = root.resolve()
            if data_dir == resolved or resolved in data_dir.parents:
                return AdmissionCheck(name, False, f"{data_dir} is inside the repository")
        return AdmissionCheck(name, True, "outside the repository")

    def _check_sqlite(self) -> AdmissionCheck:
        name = AdmissionCheckName.SQLITE_ENGINE
        try:
            profile = self._sqlite_probe()
        except Exception as exc:
            return AdmissionCheck(name, False, f"not verified ({_described(exc)})")
        missing = [
            label
            for label, present in (
                ("FTS5", profile.fts5),
                ("WAL", profile.wal),
                ("foreign keys", profile.foreign_keys),
                ("WAL-reset fix", profile.wal_reset_fix),
            )
            if not present
        ]
        if missing:
            return AdmissionCheck(
                name, False, f"SQLite {profile.version} lacks {', '.join(missing)}"
            )
        return AdmissionCheck(name, True, f"SQLite {profile.version}")

    def _check_secret_store(self) -> AdmissionCheck:
        name = AdmissionCheckName.SECRET_STORE
        try:
            self._secret_store_factory().round_trip_check()
        except Exception as exc:
            return AdmissionCheck(name, False, f"not verified ({_described(exc)})")
        return AdmissionCheck(name, True, "write, read and delete round trip succeeded")

    def _check_encryption(self, data_dir: Path) -> AdmissionCheck:
        name = AdmissionCheckName.VOLUME_ENCRYPTION
        try:
            value = self._encryption.protection_value(data_dir)
        except Exception as exc:
            return AdmissionCheck(name, False, f"not verified ({_described(exc)})")
        if value != BITLOCKER_ENCRYPTED:
            return AdmissionCheck(
                name,
                False,
                f"not verified: BitLockerProtection is {value}, only {BITLOCKER_ENCRYPTED} counts",
            )
        return AdmissionCheck(name, True, "volume reports encryption on")

    def _check_access(self, data_dir: Path) -> AdmissionCheck:
        name = AdmissionCheckName.DIRECTORY_ACCESS
        # A fresh install checks before setup creates the folder: judge the folder setup will
        # make, through the probe's own rule for it. A probe without that rule fails closed.
        rule: Callable[[Path], tuple[str, ...]] | None = getattr(
            self._access, "problems_for_new", None
        )
        new = rule is not None and not data_dir.exists()
        try:
            problems = (
                rule(data_dir) if rule is not None and new else self._access.problems_for(data_dir)
            )
        except Exception as exc:
            return AdmissionCheck(name, False, f"not verified ({_described(exc)})")
        if problems:
            return AdmissionCheck(name, False, "; ".join(problems))
        if new:
            return AdmissionCheck(
                name, True, "not created yet; setup creates it readable by the current user only"
            )
        return AdmissionCheck(name, True, "readable by the current user only")

    def _check_retention(self) -> AdmissionCheck:
        name = AdmissionCheckName.RETENTION_SMOKE
        try:
            self._retention_smoke()
        except Exception as exc:
            return AdmissionCheck(name, False, f"smoke failed ({_described(exc)})")
        return AdmissionCheck(name, True, "erased the body and kept the tombstone")


def require_personal_admission(settings: Settings) -> AdmissionReport:
    """The call every later slice makes before opening a personal store. It has no bypass."""
    return StorageGuard.production().require_personal_admission(settings)
