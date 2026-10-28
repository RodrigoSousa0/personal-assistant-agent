"""`pa doctor` gains a fix per check, numbered issues and JSON (comparison item 10)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, checks_to_json, numbered_issues, run_checks

MODEL = "pa-qwen3.5-4b:8k"


def settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data", **kw)  # type: ignore[arg-type]  # pyright: ignore[reportCallIssue] - runtime-only argument


def transport(*, up: bool = True, model: bool = True) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if not up:
            raise httpx.ConnectError("refused")
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.6"})
        if request.url.path == "/api/show":
            if not model:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(
                200, json={"parameters": "num_ctx 4096", "capabilities": ["completion"]}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def run(tmp_path: Path, **kw: object) -> list[Check]:
    return run_checks(settings(tmp_path), repo_root=tmp_path / "repo", **kw)  # type: ignore[arg-type]


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_a_missing_model_has_the_two_commands_with_the_real_model_name(tmp_path: Path) -> None:
    found = by_name(run(tmp_path, transport=transport(model=False)))
    fix = found["agent model"].fix
    assert fix == f"`ollama pull qwen3.5:4b`\n`ollama create {MODEL} -f models/Modelfile`"


def test_a_stopped_ollama_says_to_start_the_app(tmp_path: Path) -> None:
    found = by_name(run(tmp_path, transport=transport(up=False)))
    assert found["ollama server"].status is Status.FAIL
    assert found["ollama server"].fix == "Start the Ollama app."


def test_a_wrong_context_and_missing_tools_are_fixed_by_rebuilding(tmp_path: Path) -> None:
    found = by_name(run(tmp_path, transport=transport()))
    assert "ollama create" in (found["model num_ctx"].fix or "")
    assert "ollama create" in (found["model capabilities"].fix or "")


def test_a_passing_check_has_no_fix_and_every_failure_has_one(tmp_path: Path) -> None:
    checks = run(tmp_path, transport=transport(model=False))
    for check in checks:
        if check.status is Status.OK:
            assert check.fix is None
        if check.status is Status.FAIL:
            assert check.fix, check.name


def test_the_numbered_issues_and_the_json_agree(tmp_path: Path) -> None:
    checks = run(tmp_path, transport=transport(model=False))
    issues = numbered_issues(checks)
    assert [n for n, _ in issues] == list(range(1, len(issues) + 1))
    document = checks_to_json(checks)
    assert document["schema"] == 1 and document["problems"] == len(issues)
    entries = document["checks"]
    assert isinstance(entries, list)
    assert [e["number"] for e in entries if e["number"] is not None] == [n for n, _ in issues]
    text = json.dumps(document)
    assert "`" not in text  # commands are plain in JSON


def test_a_check_built_the_old_way_still_works() -> None:
    check = Check("python", Status.OK, "3.12.13")
    assert check.fix is None
