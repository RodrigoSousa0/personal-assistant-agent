"""Probe logic against a fake Ollama that truncates like a real server would.

These tests check the arithmetic and reporting, not the model: the real numbers come from
`pa probe ... --out docs/probes` on a machine with the agent model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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


def test_workload_probe_counts_valid_invalid_errors_and_gpu_samples(settings: Settings) -> None:
    from pa.ops.probes import INPUT_BUDGET, workload_probe

    answer = {
        "kind": "travel",
        "commitment": "tentative",
        "owner_must_act": True,
        "when_quote": "Natal",
        "destination_quote": None,
        "origin_airport_quote": None,
        "title": "Christmas travel",
    }
    replies = [json.dumps(answer), "not json", None]
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": settings.agent_model,
                            "size": 100,
                            "size_vram": 100,
                            "context_length": 8192,
                        }
                    ]
                },
            )
        body = json.loads(request.content)
        calls.append(body)
        assert body["think"] is False and body["format"]["title"] == "TriageExtraction"
        reply = replies[(len(calls) - 1) % len(replies)]
        if reply is None:
            return httpx.Response(500, json={"error": "synthetic"})
        return httpx.Response(
            200,
            json={
                "message": {"content": reply},
                "prompt_eval_count": 400,
                "eval_count": 70,
                "done_reason": "stop",
            },
        )

    ticks = iter(range(0, 10_000, 5))
    report = workload_probe(
        httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler)),
        settings,
        minutes=5,
        sample_every_s=10,
        now=lambda: float(next(ticks)),
        gpu=lambda: {"vram_used_mib": 3500, "vram_total_mib": 8188, "temp_c": 61, "util_pct": 90},
    )
    summary = report["summary"]
    assert summary["valid_outputs"] >= 1 and summary["completed"] > summary["valid_outputs"]
    # valid / invalid JSON / server error repeat in that order: each kind is counted separately,
    # and a server error is an error, not an invalid answer.
    errors = summary["requests"] - summary["completed"]
    assert errors >= 1 and summary["errors"] == {"ollama_error": errors}
    assert summary["valid_outputs"] >= 1
    assert summary["completed"] - summary["valid_outputs"] >= 1  # the invalid JSON answers
    assert summary["max_prompt_tokens"] == 400 and summary["over_input_budget"] == 0
    assert summary["peak_vram_mib"] == 3500 and summary["always_resident"] is True
    assert summary["min_gpu_fraction"] == 1.0
    assert INPUT_BUDGET == 6144
    # The prompts are the real triage prompt and rendered message lines, never raw text.
    user_turns = [m["content"] for body in calls for m in body["messages"] if m["role"] == "user"]
    assert all(turn.startswith("EARLIER messages (context only):") for turn in user_turns)
