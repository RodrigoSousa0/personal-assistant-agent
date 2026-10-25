"""Probe logic against a fake Ollama that truncates like a real server would.

These tests check the arithmetic and reporting, not the model: the real numbers come from
`pa probe ... --out docs/probes` on a machine with the agent model.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from pa.ops.config import Settings
from pa.ops.probes import context_probe, runtime_probe, thinking_probe, write_report

CTX = 8192


def tokens(text: str) -> int:
    return 12 + len(text) // 4


def fake_ollama() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat":
            body = json.loads(request.content)
            content = body["messages"][-1]["content"]
            count = tokens(content)
            truncated = count > CTX - 16
            if body.get("format"):
                thinking = "Let me think." if body["think"] else ""
                answer = json.dumps(
                    {
                        "is_obligation": True,
                        "kind": "travel",
                        "tentative": True,
                        "time_window": "Christmas",
                        "airport": None,
                    }
                )
                message = {"content": answer, "thinking": thinking}
                return httpx.Response(200, json={"message": message, "eval_count": 40})
            code = content.split("probe code: ")[1][:6]
            return httpx.Response(
                200,
                json={
                    "message": {"content": "000000" if truncated else code},
                    "prompt_eval_count": CTX - 16 if truncated else count,
                    "eval_count": 3,
                    "done_reason": "stop",
                    "prompt_eval_duration": 1_000_000_000,
                    "eval_duration": 100_000_000,
                },
            )
        if path == "/v1/chat/completions":
            content = json.loads(request.content)["messages"][-1]["content"]
            return httpx.Response(200, json={"usage": {"prompt_tokens": tokens(content) + 2}})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.6"})
        if path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "pa-qwen3.5-4b:8k", "digest": "abc"}]}
            )
        if path == "/api/show":
            return httpx.Response(
                200, json={"parameters": "num_ctx 8192", "capabilities": ["tools"], "details": {}}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def client() -> httpx.Client:
    return httpx.Client(base_url="http://127.0.0.1:11434", transport=fake_ollama())


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def test_context_probe_detects_front_truncation(client: httpx.Client, settings: Settings) -> None:
    report = context_probe(client, settings)
    cases = report["cases"]
    assert cases["input_budget"]["recalled"]
    assert not cases["input_budget"]["truncated"]
    assert abs(cases["input_budget"]["prompt_eval_count"] - 6144) < 120
    assert cases["oversize"]["truncated"]
    assert not cases["oversize"]["recalled"]
    assert report["openai_route"]["difference"] == 2


def test_thinking_probe_summarises_both_settings(client: httpx.Client, settings: Settings) -> None:
    report = thinking_probe(client, settings, runs=2)
    assert report["summary"]["off"]["valid"] == 2
    assert report["summary"]["on"]["kind_travel"] == 2
    assert report["runs"]["on"][0]["thinking_chars"] > 0
    assert report["runs"]["off"][0]["thinking_chars"] == 0


def test_runtime_probe_records_versions_without_host_data(
    client: httpx.Client, settings: Settings, tmp_path: Path
) -> None:
    report = runtime_probe(client, settings)
    assert report["ollama"]["num_ctx"] == 8192
    assert report["ollama"]["model_id"] == "abc"
    assert report["packages"]["pydantic-ai-slim"]
    assert "sqlite" in report
    path = write_report(report, tmp_path)
    assert path.name.startswith("runtime-")
    assert json.loads(path.read_text(encoding="utf-8"))["inputs"] == "synthetic"
