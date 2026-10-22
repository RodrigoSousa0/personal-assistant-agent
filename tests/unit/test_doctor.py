from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.ops.config import Settings
from pa.ops.doctor import (
    Check,
    Status,
    format_report,
    has_failures,
    parse_num_ctx,
    run_checks,
)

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
    return Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue]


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
    remote = Settings(_env_file=None, ollama_url="http://192.168.1.20:11434")  # pyright: ignore[reportCallIssue]
    checks = by_name(run_checks(remote, repo_root=tmp_path, transport=fake_ollama()))
    assert checks["ollama host"].status is Status.FAIL
    assert "ollama server" not in checks


def test_data_dir_inside_repo_fails(tmp_path: Path) -> None:
    inside = Settings(_env_file=None, data_dir=tmp_path / "data")  # pyright: ignore[reportCallIssue]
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
