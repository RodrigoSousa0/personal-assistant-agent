from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops import doctor
from pa.ops import secrets as secrets_module
from pa.ops.config import Settings
from pa.ops.doctor import (
    Check,
    Status,
    format_report,
    has_failures,
    parse_num_ctx,
    run_checks,
)
from pa.ops.engine import SqliteProfile
from pa.ops.secrets import SecretStore
from pa.ops.storage import StorageGuard

MODEL = "pa-qwen3.5-4b:8k"
SHOW = {
    "parameters": "num_ctx                        8192\ntemperature                    1",
    "capabilities": ["completion", "vision", "tools", "thinking"],
}
PS_ENTRY = {
    "name": MODEL,
    "size": 3_364_911_840,
    "size_vram": 3_364_911_840,
    "context_length": 8192,
}


def fake_ollama(
    *,
    show: dict[str, Any] | None = SHOW,
    running: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    loaded = [PS_ENTRY] if running is None else running

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.6"})
        if path == "/api/show":
            assert json.loads(request.content)["model"] == MODEL
            return (
                httpx.Response(404, json={"error": "not found"})
                if show is None
                else (httpx.Response(200, json=show))
            )
        if path == "/api/generate":
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": loaded})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_healthy_environment_passes_with_load(settings: Settings, tmp_path: Path) -> None:
    checks = run_checks(settings, load=True, repo_root=tmp_path / "repo", transport=fake_ollama())
    assert not has_failures([c for c in checks if c.name != "python"])
    result = by_name(checks)
    assert result["loaded context"].status is Status.OK
    assert result["gpu placement"].status is Status.OK
    assert result["resident models"].status is Status.OK


def test_without_load_the_running_model_is_skipped(settings: Settings, tmp_path: Path) -> None:
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", transport=fake_ollama()))
    assert checks["loaded context"].status is Status.SKIP


def test_wrong_modelfile_context_fails(settings: Settings, tmp_path: Path) -> None:
    show = {**SHOW, "parameters": "num_ctx 4096"}
    checks = by_name(run_checks(settings, repo_root=tmp_path, transport=fake_ollama(show=show)))
    assert checks["model num_ctx"].status is Status.FAIL


def test_missing_model_fails_with_build_hint(settings: Settings, tmp_path: Path) -> None:
    checks = by_name(run_checks(settings, repo_root=tmp_path, transport=fake_ollama(show=None)))
    assert checks["agent model"].status is Status.FAIL
    assert "ollama create" in checks["agent model"].detail


def test_silent_4k_fallback_and_cpu_offload_fail(settings: Settings, tmp_path: Path) -> None:
    degraded = {**PS_ENTRY, "context_length": 4096, "size_vram": 1_000_000_000}
    transport = fake_ollama(running=[degraded])
    checks = by_name(run_checks(settings, load=True, repo_root=tmp_path, transport=transport))
    assert checks["loaded context"].status is Status.FAIL
    assert checks["gpu placement"].status is Status.FAIL


def test_other_resident_models_warn(settings: Settings, tmp_path: Path) -> None:
    transport = fake_ollama(running=[PS_ENTRY, {"name": "granite4:3b", "size": 1, "size_vram": 1}])
    checks = by_name(run_checks(settings, load=True, repo_root=tmp_path, transport=transport))
    assert checks["resident models"].status is Status.WARN


def test_unreachable_server_fails(settings: Settings, tmp_path: Path) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    checks = run_checks(settings, repo_root=tmp_path, transport=httpx.MockTransport(refuse))
    assert by_name(checks)["ollama server"].status is Status.FAIL


def test_remote_ollama_host_is_refused(tmp_path: Path) -> None:
    remote = Settings(_env_file=None, ollama_url="http://192.168.1.20:11434")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    checks = by_name(run_checks(remote, repo_root=tmp_path, transport=fake_ollama()))
    assert checks["ollama host"].status is Status.FAIL
    assert "ollama server" not in checks


def test_data_dir_inside_repo_fails(tmp_path: Path) -> None:
    inside = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    checks = by_name(run_checks(inside, repo_root=tmp_path, transport=fake_ollama()))
    assert checks["data dir"].status is Status.FAIL


@pytest.mark.parametrize(
    ("parameters", "expected"),
    [("num_ctx 8192", 8192), ("temperature 1\nnum_ctx    4096", 4096), ("temperature 1", None)],
)
def test_parse_num_ctx(parameters: str, expected: int | None) -> None:
    assert parse_num_ctx(parameters) == expected


def test_report_summarises_failures() -> None:
    report = format_report([Check("a", Status.OK, "x"), Check("bb", Status.FAIL, "y")])
    assert "[fail] bb" in report
    assert report.endswith("1 failing check(s)")


# --- D2.4 acceptance 2 and 9: mode, secret store and storage checks -----------------------------


class _Backend:
    def __init__(self, *, fail: bool = False) -> None:
        self.items: dict[tuple[str, str], str] = {}
        self.fail = fail

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.fail:
            raise RuntimeError("vault refused")
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.items[(service, username)]


class _Encryption:
    def __init__(self, value: int | Exception = 1) -> None:
        self.value = value

    def protection_value(self, directory: Path) -> int:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class _Access:
    def problems_for(self, directory: Path) -> tuple[str, ...]:
        return ()


def _explode_secret_store() -> SecretStore:
    raise AssertionError("fixture mode must not open the secret store")


class _ExplodingEncryption:
    def protection_value(self, directory: Path) -> int:
        raise AssertionError("fixture mode must not probe encryption")


class _ExplodingAccess:
    def problems_for(self, directory: Path) -> tuple[str, ...]:
        raise AssertionError("fixture mode must not probe directory access")


def _forbidden_guard(tmp_path: Path) -> StorageGuard:
    def no_smoke() -> None:
        raise AssertionError("fixture mode must not run the retention smoke")

    return StorageGuard(
        secret_store_factory=_explode_secret_store,
        encryption_probe=_ExplodingEncryption(),
        access_probe=_ExplodingAccess(),
        retention_smoke=no_smoke,
        repo_root=tmp_path / "repo",
    )


def _personal_guard(
    tmp_path: Path, *, backend: _Backend | None = None, encryption: int | Exception = 1
) -> StorageGuard:
    store_backend = backend or _Backend()
    return StorageGuard(
        secret_store_factory=lambda: SecretStore(store_backend),
        encryption_probe=_Encryption(encryption),
        access_probe=_Access(),
        retention_smoke=lambda: None,
        # A fixed patched engine: hosted runners ship SQLite builds without the WAL-reset fix
        # (3.45.1 on Ubuntu, 3.49.1 on Windows), which would fail these tests for the host's sake.
        sqlite_probe=lambda: _PATCHED_SQLITE,
        repo_root=tmp_path / "repo",
    )


_PATCHED_SQLITE = SqliteProfile(
    version="3.53.1",
    source_id="synthetic",
    fts5=True,
    wal=True,
    foreign_keys=True,
    wal_reset_fix=True,
)


def _personal(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
        mode=RuntimeMode.PERSONAL,
        data_dir=tmp_path / "data",
    )


def test_fixture_mode_passes_the_new_checks_without_touching_secrets_or_probes(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "secret_store_platform", lambda: True)
    checks = run_checks(
        settings,
        repo_root=tmp_path / "repo",
        transport=fake_ollama(),
        guard=_forbidden_guard(tmp_path),
    )
    result = by_name(checks)
    assert result["mode"].status is Status.OK
    assert "fixture" in result["mode"].detail
    for name in ("secret store", "storage"):
        assert result[name].status is Status.OK
        assert result[name].detail == "not needed in fixture mode"


def test_fixture_mode_off_windows_says_an_instance_still_needs_the_secret_store(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`john onboard instance` keeps the erasure key in the Credential Manager even in fixture
    mode, so the doctor must not promise that no secret store is needed where there is none."""
    monkeypatch.setattr(doctor, "secret_store_platform", lambda: False)
    checks = run_checks(
        settings,
        repo_root=tmp_path / "repo",
        transport=fake_ollama(),
        guard=_forbidden_guard(tmp_path),
    )
    result = by_name(checks)
    assert result["secret store"].status is Status.OK
    assert "Windows Credential Manager" in result["secret store"].detail
    assert result["storage"].detail == "not needed in fixture mode"


def test_the_default_guard_in_fixture_mode_never_reaches_keyring(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> None:
        raise AssertionError("fixture mode must not touch the Credential Manager")

    monkeypatch.setattr(secrets_module, "_new_winvault_backend", forbidden)
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", transport=fake_ollama()))
    assert checks["secret store"].status is Status.OK
    assert checks["storage"].status is Status.OK


def test_personal_mode_with_every_check_passing_is_ok(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            _personal(tmp_path),
            repo_root=tmp_path / "repo",
            transport=fake_ollama(),
            guard=_personal_guard(tmp_path),
        )
    )
    assert checks["mode"].status is Status.OK
    assert "personal" in checks["mode"].detail
    assert checks["secret store"].status is Status.OK
    assert checks["storage"].status is Status.OK


def test_personal_mode_fails_the_storage_check_with_the_reason(tmp_path: Path) -> None:
    checks = run_checks(
        _personal(tmp_path),
        repo_root=tmp_path / "repo",
        transport=fake_ollama(),
        guard=_personal_guard(tmp_path, encryption=0),
    )
    result = by_name(checks)
    assert result["storage"].status is Status.FAIL
    assert "volume_encryption" in result["storage"].detail
    assert "BitLockerProtection is 0" in result["storage"].detail
    assert result["secret store"].status is Status.OK
    assert has_failures(checks)


def test_personal_mode_fails_the_secret_check_without_leaking_anything(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            _personal(tmp_path),
            repo_root=tmp_path / "repo",
            transport=fake_ollama(),
            guard=_personal_guard(tmp_path, backend=_Backend(fail=True)),
        )
    )
    assert checks["secret store"].status is Status.FAIL
    assert "secret store" in checks["secret store"].detail.lower()
    assert checks["storage"].status is Status.OK


def test_personal_mode_with_a_non_viable_secret_store_fails_the_secret_check(
    tmp_path: Path,
) -> None:
    def refuse() -> SecretStore:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "no approved backend")

    guard = StorageGuard(
        secret_store_factory=refuse,
        encryption_probe=_Encryption(1),
        access_probe=_Access(),
        retention_smoke=lambda: None,
        repo_root=tmp_path / "repo",
    )
    checks = by_name(
        run_checks(
            _personal(tmp_path),
            repo_root=tmp_path / "repo",
            transport=fake_ollama(),
            guard=guard,
        )
    )
    assert checks["secret store"].status is Status.FAIL
    assert "no approved backend" in checks["secret store"].detail


def test_a_data_directory_that_failed_admission_is_not_opened_for_the_index_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the database must not be opened on an unadmitted volume")

    monkeypatch.setattr("pa.db.connection.connect", forbidden)
    settings = _personal(tmp_path)
    database = settings.data_dir / "pa.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"")
    checks = by_name(
        run_checks(
            settings,
            repo_root=tmp_path / "repo",
            transport=fake_ollama(),
            guard=_personal_guard(tmp_path, encryption=0),
            fix=True,
        )
    )
    assert checks["storage"].status is Status.FAIL
    assert checks["search indexes"].status is Status.SKIP


def test_backups_row_is_ok_for_a_usable_folder(settings: Settings, tmp_path: Path) -> None:
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", transport=fake_ollama()))
    assert checks["backups"].status is Status.OK
    assert list((settings.data_dir / "backups").iterdir()) == []  # the write probe is removed


def test_backups_row_fails_when_the_folder_is_not_a_folder(
    settings: Settings, tmp_path: Path
) -> None:
    settings.data_dir.mkdir(parents=True)
    (settings.data_dir / "backups").write_text("a file where the folder should be")
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", transport=fake_ollama()))
    assert checks["backups"].status is Status.FAIL


def test_backups_row_fails_for_an_unreadable_newest_sidecar(
    settings: Settings, tmp_path: Path
) -> None:
    folder = settings.data_dir / "backups"
    folder.mkdir(parents=True)
    (folder / "20261201T030000000000Z.db").write_bytes(b"x")
    (folder / "20261201T030000000000Z.manifest.json").write_text("{}")
    checks = by_name(run_checks(settings, repo_root=tmp_path / "repo", transport=fake_ollama()))
    assert checks["backups"].status is Status.FAIL
    assert "unreadable" in checks["backups"].detail or "manifest" in checks["backups"].detail


def test_the_storage_fix_names_the_storage_checks_that_failed() -> None:
    from pa.ops.doctor import storage_remedy_for

    sqlite_only = storage_remedy_for("sqlite_engine: SQLite 3.45.1 lacks WAL-reset fix")
    assert "SQLite" in sqlite_only and "BitLocker" not in sqlite_only
    both = storage_remedy_for(
        "volume_encryption: not verified; directory_access: mode is 755, expected 700"
    )
    assert "BitLocker" in both and "readable by your account only" in both
    assert "BitLocker" in storage_remedy_for("bitlocker")  # an unknown detail keeps the old fix
