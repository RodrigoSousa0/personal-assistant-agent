"""D2.4 acceptance 3, 6 and 7: the personal-storage gate fails closed, one test per check.

Every probe is a fake. The production probes are tested through an injected command runner, so
no test reads the real Credential Manager, volume encryption state or directory ACLs.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.engine import SqliteProfile
from pa.ops.secrets import SecretStore
from pa.ops.storage import (
    AdmissionCheckName,
    BitLockerProbe,
    IcaclsAccessProbe,
    PosixAccessProbe,
    StorageGuard,
    ensure_private_directory,
    parse_icacls,
    posix_access_problems,
    require_personal_admission,
    well_known_account_names,
)

SECRET_MARKER = "never-in-a-report-5521"  # pragma: allowlist secret


class MemoryBackend:
    def __init__(self, *, fail: bool = False) -> None:
        self.items: dict[tuple[str, str], str] = {}
        self.fail = fail

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.fail:
            raise RuntimeError(f"vault refused {SECRET_MARKER} {password}")
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.items[(service, username)]


class FixedEncryption:
    def __init__(self, value: int | Exception) -> None:
        self.value = value
        self.asked: list[Path] = []

    def protection_value(self, directory: Path) -> int:
        self.asked.append(directory)
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class FixedAccess:
    def __init__(self, problems: tuple[str, ...] | Exception = ()) -> None:
        self.problems = problems

    def problems_for(self, directory: Path) -> tuple[str, ...]:
        if isinstance(self.problems, Exception):
            raise self.problems
        return self.problems


GOOD_SQLITE = SqliteProfile(
    version="3.53.1",
    source_id="synthetic",
    fts5=True,
    wal=True,
    foreign_keys=True,
    wal_reset_fix=True,
)
OLD_SQLITE = SqliteProfile(
    version="3.50.6",
    source_id="synthetic",
    fts5=True,
    wal=True,
    foreign_keys=True,
    wal_reset_fix=False,
)


def personal_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
        mode=RuntimeMode.PERSONAL,
        data_dir=tmp_path / "data",
    )


def make_guard(
    tmp_path: Path,
    *,
    backend: MemoryBackend | None = None,
    secret_factory: Callable[[], SecretStore] | None = None,
    encryption: FixedEncryption | None = None,
    access: FixedAccess | None = None,
    smoke: Callable[[], None] | None = None,
    sqlite: SqliteProfile = GOOD_SQLITE,
    repo_root: Path | None = None,
) -> StorageGuard:
    store_backend = backend or MemoryBackend()
    return StorageGuard(
        secret_store_factory=secret_factory or (lambda: SecretStore(store_backend)),
        encryption_probe=encryption or FixedEncryption(1),
        access_probe=access or FixedAccess(),
        retention_smoke=smoke or (lambda: None),
        sqlite_probe=lambda: sqlite,
        repo_root=repo_root or tmp_path / "repo",
    )


def failed(guard: StorageGuard, settings: Settings) -> set[str]:
    return {c.name for c in guard.admit(settings).checks if not c.passed}


# --- 7. Admission only when every check passes --------------------------------------------------


def test_every_check_passing_admits_and_names_all_six_checks(tmp_path: Path) -> None:
    settings = personal_settings(tmp_path)
    guard = make_guard(tmp_path)
    report = guard.admit(settings)
    assert report.admitted
    assert report.failed == ()
    assert {c.name for c in report.checks} == set(AdmissionCheckName)
    assert len(report.checks) == 6
    guard.require_personal_admission(settings)  # does not raise


def test_the_encryption_probe_is_asked_about_the_data_directory(tmp_path: Path) -> None:
    settings = personal_settings(tmp_path)
    encryption = FixedEncryption(1)
    make_guard(tmp_path, encryption=encryption).admit(settings)
    assert encryption.asked == [settings.data_dir.resolve()]


# --- 6. Fail closed, one test per check ---------------------------------------------------------


def test_data_directory_inside_the_repository_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
        mode=RuntimeMode.PERSONAL,
        data_dir=repo / "var" / "data",
    )
    guard = make_guard(tmp_path, repo_root=repo)
    assert failed(guard, settings) == {AdmissionCheckName.DATA_DIR}
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert AdmissionCheckName.DATA_DIR in str(caught.value)


def test_unpatched_sqlite_fails(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, sqlite=OLD_SQLITE)
    settings = personal_settings(tmp_path)
    assert failed(guard, settings) == {AdmissionCheckName.SQLITE_ENGINE}
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert AdmissionCheckName.SQLITE_ENGINE in str(caught.value)


def test_a_sqlite_engine_without_fts5_fails(tmp_path: Path) -> None:
    no_fts = SqliteProfile("3.53.1", "synthetic", False, True, True, True)
    assert failed(make_guard(tmp_path, sqlite=no_fts), personal_settings(tmp_path)) == {
        AdmissionCheckName.SQLITE_ENGINE
    }


def test_failed_secret_round_trip_fails_without_leaking_the_secret(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, backend=MemoryBackend(fail=True))
    settings = personal_settings(tmp_path)
    report = guard.admit(settings)
    assert {c.name for c in report.checks if not c.passed} == {AdmissionCheckName.SECRET_STORE}
    assert SECRET_MARKER not in repr(report)
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert AdmissionCheckName.SECRET_STORE in str(caught.value)
    assert SECRET_MARKER not in str(caught.value)


def test_a_secret_store_that_cannot_be_opened_fails(tmp_path: Path) -> None:
    def refuse() -> SecretStore:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no approved backend")

    guard = make_guard(tmp_path, secret_factory=refuse)
    assert failed(guard, personal_settings(tmp_path)) == {AdmissionCheckName.SECRET_STORE}


@pytest.mark.parametrize("value", [0, 2, 3, -1])
def test_encryption_other_than_one_is_not_verified(tmp_path: Path, value: int) -> None:
    guard = make_guard(tmp_path, encryption=FixedEncryption(value))
    settings = personal_settings(tmp_path)
    assert failed(guard, settings) == {AdmissionCheckName.VOLUME_ENCRYPTION}
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert AdmissionCheckName.VOLUME_ENCRYPTION in str(caught.value)


def test_an_encryption_probe_error_is_not_verified(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, encryption=FixedEncryption(RuntimeError("shell exploded")))
    assert failed(guard, personal_settings(tmp_path)) == {AdmissionCheckName.VOLUME_ENCRYPTION}


def test_a_failed_retention_smoke_fails(tmp_path: Path) -> None:
    def broken() -> None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "retention smoke: body survived erasure")

    guard = make_guard(tmp_path, smoke=broken)
    settings = personal_settings(tmp_path)
    assert failed(guard, settings) == {AdmissionCheckName.RETENTION_SMOKE}
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert AdmissionCheckName.RETENTION_SMOKE in str(caught.value)


def test_a_crashing_retention_smoke_fails_closed(tmp_path: Path) -> None:
    def crash() -> None:
        raise OSError("disk full")

    assert failed(make_guard(tmp_path, smoke=crash), personal_settings(tmp_path)) == {
        AdmissionCheckName.RETENTION_SMOKE
    }


def test_a_directory_readable_by_others_fails(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, access=FixedAccess(("BUILTIN\\Users has read access",)))
    settings = personal_settings(tmp_path)
    assert failed(guard, settings) == {AdmissionCheckName.DIRECTORY_ACCESS}
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(settings)
    assert "BUILTIN\\Users" in str(caught.value)


def test_an_unreadable_directory_acl_is_not_verified(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, access=FixedAccess(RuntimeError("icacls missing")))
    assert failed(guard, personal_settings(tmp_path)) == {AdmissionCheckName.DIRECTORY_ACCESS}


def test_all_checks_are_reported_not_just_the_first_failure(tmp_path: Path) -> None:
    guard = make_guard(
        tmp_path,
        sqlite=OLD_SQLITE,
        encryption=FixedEncryption(0),
        access=FixedAccess(("x",)),
    )
    names = failed(guard, personal_settings(tmp_path))
    assert names == {
        AdmissionCheckName.SQLITE_ENGINE,
        AdmissionCheckName.VOLUME_ENCRYPTION,
        AdmissionCheckName.DIRECTORY_ACCESS,
    }


# --- 3. require_personal_admission --------------------------------------------------------------


def test_an_unresolvable_data_directory_fails_every_check_instead_of_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: Path, strict: bool = False) -> Path:
        raise OSError("synthetic")

    monkeypatch.setattr(Path, "resolve", broken)
    report = make_guard(tmp_path).admit(personal_settings(tmp_path))
    assert not report.admitted
    assert len(report.failed) == len(report.checks) == 6


def test_require_personal_admission_names_every_failed_check(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, sqlite=OLD_SQLITE, encryption=FixedEncryption(0))
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(personal_settings(tmp_path))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    message = str(caught.value)
    assert AdmissionCheckName.SQLITE_ENGINE in message
    assert AdmissionCheckName.VOLUME_ENCRYPTION in message
    assert AdmissionCheckName.SECRET_STORE not in message


def test_the_module_level_helper_uses_the_production_guard_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`require_personal_admission(settings)` is the function later slices call; it has no flag."""
    guard = make_guard(tmp_path, encryption=FixedEncryption(0))
    monkeypatch.setattr(StorageGuard, "production", classmethod(lambda cls, **_: guard))
    with pytest.raises(PaError) as caught:
        require_personal_admission(personal_settings(tmp_path))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_fixture_mode_is_never_admitted_as_personal_and_probes_are_not_called(
    tmp_path: Path,
) -> None:
    def explode() -> SecretStore:
        raise AssertionError("fixture mode must not open the secret store")

    guard = StorageGuard(
        secret_store_factory=explode,
        encryption_probe=FixedEncryption(AssertionError("probe called")),
        access_probe=FixedAccess(AssertionError("probe called")),
        retention_smoke=lambda: (_ for _ in ()).throw(AssertionError("smoke called")),
        sqlite_probe=lambda: (_ for _ in ()).throw(AssertionError("sqlite called")),
        repo_root=tmp_path / "repo",
    )
    fixture = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    with pytest.raises(PaError) as caught:
        guard.require_personal_admission(fixture)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "personal" in str(caught.value)


# --- Production probes, through injected command runners ----------------------------------------

Runner = Callable[[Sequence[str], Mapping[str, str]], tuple[int, str]]


def runner_returning(
    code: int, out: str, seen: list[tuple[Sequence[str], Mapping[str, str]]]
) -> Runner:
    def run(argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        seen.append((argv, env))
        return code, out

    return run


@pytest.mark.parametrize(("output", "expected"), [("1\r\n", 1), ("0\n", 0), ("2", 2)])
def test_bitlocker_probe_parses_the_property_value(
    tmp_path: Path, output: str, expected: int
) -> None:
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []
    probe = BitLockerProbe(runner=runner_returning(0, output, seen), platform="win32")
    assert probe.protection_value(Path("C:\\Users\\someone\\data")) == expected
    argv, env = seen[0]
    # The command text is fixed; the drive travels in the environment, never in the command.
    assert "C:" not in argv[-1]
    assert env["PA_PROBE_DRIVE"] == "C:\\"
    assert "System.Volume.BitLockerProtection" in " ".join(argv)


@pytest.mark.parametrize(
    "output", ["", "True", "yes", "1 2", chr(0x661)]
)  # chr(0x661): Arabic-Indic one
def test_bitlocker_probe_rejects_unparseable_output(output: str) -> None:
    probe = BitLockerProbe(runner=runner_returning(0, output, []), platform="win32")
    with pytest.raises(PaError):
        probe.protection_value(Path("C:\\data"))


def test_bitlocker_probe_rejects_a_failed_command() -> None:
    probe = BitLockerProbe(runner=runner_returning(1, "1", []), platform="win32")
    with pytest.raises(PaError):
        probe.protection_value(Path("C:\\data"))


@pytest.mark.parametrize("path", ["\\\\server\\share\\data", "relative\\data", "/mnt/data"])
def test_bitlocker_probe_refuses_paths_without_a_drive_letter(path: str) -> None:
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []
    probe = BitLockerProbe(runner=runner_returning(0, "1", seen), platform="win32")
    with pytest.raises(PaError):
        probe.protection_value(Path(path))
    assert seen == []


def test_bitlocker_probe_is_unavailable_off_windows() -> None:
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []
    probe = BitLockerProbe(runner=runner_returning(0, "1", seen), platform="linux")
    with pytest.raises(PaError):
        probe.protection_value(Path("/data"))
    assert seen == []


DIRECTORY = "C:\\Users\\someone\\data"
ME = "WORKSTATION\\someone"
GOOD_ICACLS = (
    f"{DIRECTORY} NT AUTHORITY\\SYSTEM:(OI)(CI)(F)\n"
    "                      BUILTIN\\Administrators:(OI)(CI)(F)\n"
    f"                      {ME}:(OI)(CI)(F)\n"
    "\n"
    "Successfully processed 1 files; Failed processing 0 files\n"
)


def test_icacls_listing_with_only_the_owner_system_and_administrators_is_private() -> None:
    assert parse_icacls(GOOD_ICACLS, DIRECTORY, current_user=ME) == ()


def test_icacls_listing_is_case_insensitive_about_principals() -> None:
    listing = GOOD_ICACLS.replace("BUILTIN\\Administrators", "builtin\\administrators")
    assert parse_icacls(listing, DIRECTORY, current_user=ME) == ()


@pytest.mark.parametrize(
    "principal",
    ["BUILTIN\\Users", "Everyone", "NT AUTHORITY\\Authenticated Users", "WORKSTATION\\other"],
)
def test_icacls_listing_granting_another_account_is_reported(principal: str) -> None:
    listing = GOOD_ICACLS.replace(
        "\n\nSuccessfully", f"\n                      {principal}:(I)(OI)(CI)(RX)\n\nSuccessfully"
    )
    problems = parse_icacls(listing, DIRECTORY, current_user=ME)
    assert len(problems) == 1
    assert principal in problems[0]


def test_icacls_deny_entries_do_not_count_as_grants() -> None:
    listing = GOOD_ICACLS.replace(
        "\n\nSuccessfully", "\n                      Everyone:(DENY)(RX)\n\nSuccessfully"
    )
    assert parse_icacls(listing, DIRECTORY, current_user=ME) == ()


@pytest.mark.parametrize(
    "garbage",
    ["", "Access is denied.\n", "something unexpected\n\nSuccessfully processed 1 files\n"],
)
def test_icacls_parse_failure_is_not_verified(garbage: str) -> None:
    with pytest.raises(PaError):
        parse_icacls(garbage, DIRECTORY, current_user=ME)


def test_icacls_listing_for_a_different_path_is_not_trusted() -> None:
    with pytest.raises(PaError):
        parse_icacls(GOOD_ICACLS, "C:\\elsewhere", current_user=ME)


def test_icacls_probe_runs_a_fixed_command_with_the_directory_as_one_argument() -> None:
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []
    probe = IcaclsAccessProbe(
        runner=runner_returning(0, GOOD_ICACLS, seen), platform="win32", current_user=ME
    )
    assert probe.problems_for(Path(DIRECTORY)) == ()
    argv, _ = seen[0]
    assert Path(argv[0]).name.lower() == "icacls.exe"
    assert argv[1:] == [str(Path(DIRECTORY))]


def test_icacls_probe_failure_or_missing_user_is_not_verified() -> None:
    failing = IcaclsAccessProbe(
        runner=runner_returning(5, "Access is denied.", []), platform="win32", current_user=ME
    )
    with pytest.raises(PaError):
        failing.problems_for(Path(DIRECTORY))
    no_user = IcaclsAccessProbe(
        runner=runner_returning(0, GOOD_ICACLS, []), platform="win32", current_user=None
    )
    with pytest.raises(PaError):
        no_user.problems_for(Path(DIRECTORY))


@pytest.mark.parametrize(
    ("mode", "owner", "me", "clean"),
    [
        (0o040700, 1000, 1000, True),
        (0o040750, 1000, 1000, False),
        (0o040705, 1000, 1000, False),
        (0o040777, 1000, 1000, False),
        (0o040700, 0, 1000, False),
    ],
)
def test_posix_access_requires_mode_0700_owned_by_the_current_user(
    mode: int, owner: int, me: int, clean: bool
) -> None:
    assert (posix_access_problems(mode, owner, me) == ()) is clean


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_ensure_private_directory_creates_mode_0700(tmp_path: Path) -> None:
    target = ensure_private_directory(tmp_path / "a" / "data")
    assert target.stat().st_mode & 0o777 == 0o700
    assert PosixAccessProbe(platform="linux").problems_for(target) == ()
    target.chmod(0o755)
    assert PosixAccessProbe(platform="linux").problems_for(target) != ()
    assert ensure_private_directory(target).stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(sys.platform != "win32", reason="Windows creates the directory with its ACL")
def test_ensure_private_directory_creates_the_directory_on_windows(tmp_path: Path) -> None:
    target = ensure_private_directory(tmp_path / "a" / "data")
    assert target.is_dir()
    assert os.fspath(target) == os.fspath(tmp_path / "a" / "data")


def test_localised_system_and_administrators_names_are_accepted_when_given() -> None:
    listing = (
        f"{DIRECTORY} AUTORIDADE NT\\SISTEMA:(OI)(CI)(F)\n"
        "                      BUILTIN\\Administradores:(OI)(CI)(F)\n"
        f"                      {ME}:(OI)(CI)(F)\n"
        "\n"
        "Successfully processed 1 files; Failed processing 0 files\n"
    )
    names = ("autoridade nt\\sistema", "builtin\\administradores")
    assert parse_icacls(listing, DIRECTORY, current_user=ME, always_allowed=names) == ()
    # Without the injected names the English-only default still flags them.
    assert len(parse_icacls(listing, DIRECTORY, current_user=ME)) == 2


def test_the_probe_passes_the_looked_up_names_to_the_parser() -> None:
    listing = GOOD_ICACLS.replace("NT AUTHORITY\\SYSTEM", "AUTORIDADE NT\\SISTEMA")
    probe = IcaclsAccessProbe(
        runner=lambda _cmd, _env: (0, listing),
        platform="win32",
        current_user=ME,
        well_known=lambda: ("autoridade nt\\sistema",),
    )
    assert probe.problems_for(Path(DIRECTORY)) == ()


@pytest.mark.skipif(sys.platform != "win32", reason="SID lookup is Windows only")
def test_the_real_sid_lookup_names_system_and_administrators() -> None:
    names = well_known_account_names()
    assert len(names) > 2  # English fallback plus the two looked-up names
    assert all(n == n.casefold() and "\\" in n for n in names)


# --- A fresh install checks before setup creates the data folder --------------------------------


class NewFolderAccess(FixedAccess):
    def __init__(self, problems: tuple[str, ...] = ()) -> None:
        super().__init__(Exception("problems_for must not run on a missing folder"))
        self.new_problems = problems
        self.asked: list[Path] = []

    def problems_for_new(self, directory: Path) -> tuple[str, ...]:
        self.asked.append(directory)
        return self.new_problems


def test_a_missing_data_folder_is_judged_by_the_probes_rule_for_a_new_folder(
    tmp_path: Path,
) -> None:
    settings = personal_settings(tmp_path)
    access = NewFolderAccess()
    report = make_guard(tmp_path, access=access).admit(settings)

    assert report.admitted
    assert access.asked == [settings.data_dir.resolve()]
    assert "not created yet" in report.get(AdmissionCheckName.DIRECTORY_ACCESS).reason
    assert not settings.data_dir.exists()  # a check creates nothing


def test_a_new_folder_that_would_not_be_private_is_refused(tmp_path: Path) -> None:
    access = NewFolderAccess(("BUILTIN\\Users can read (inherited from C:\\)",))
    assert failed(make_guard(tmp_path, access=access), personal_settings(tmp_path)) == {
        AdmissionCheckName.DIRECTORY_ACCESS
    }


def test_a_probe_without_a_new_folder_rule_fails_closed_on_a_missing_folder(
    tmp_path: Path,
) -> None:
    access = FixedAccess(FileNotFoundError())
    assert failed(make_guard(tmp_path, access=access), personal_settings(tmp_path)) == {
        AdmissionCheckName.DIRECTORY_ACCESS
    }


def test_an_existing_folder_still_gets_the_full_check(tmp_path: Path) -> None:
    settings = personal_settings(tmp_path)
    settings.data_dir.mkdir()
    access = FixedAccess(("mode is 755, expected 700",))
    assert failed(make_guard(tmp_path, access=access), settings) == {
        AdmissionCheckName.DIRECTORY_ACCESS
    }


def test_icacls_reads_the_nearest_existing_parent_of_a_new_folder(tmp_path: Path) -> None:
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []

    def runner(argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        seen.append((argv, env))
        target = argv[1]
        return 0, (
            f"{target} NT AUTHORITY\\SYSTEM:(OI)(CI)(F)\n"
            f"                      {ME}:(OI)(CI)(F)\n"
            "                      BUILTIN\\Users:(OI)(CI)(RX)\n"
            "\nSuccessfully processed 1 files; Failed processing 0 files\n"
        )

    probe = IcaclsAccessProbe(runner=runner, platform="win32", current_user=ME)
    problems = probe.problems_for_new(tmp_path / "not" / "yet")

    assert seen[0][0][1] == str(tmp_path)
    assert len(problems) == 1
    assert "BUILTIN\\Users" in problems[0] and f"inherited from {tmp_path}" in problems[0]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_posix_new_folder_needs_only_a_parent_this_user_can_create_in(tmp_path: Path) -> None:
    probe = PosixAccessProbe()
    assert probe.problems_for_new(tmp_path / "data") == ()
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        if os.access(locked, os.W_OK):  # root ignores the mode bits
            pytest.skip("running as a user that can write anywhere")
        assert probe.problems_for_new(locked / "data")
    finally:
        locked.chmod(0o700)
