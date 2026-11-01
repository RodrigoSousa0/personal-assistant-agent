"""S0a: the offline parts of `pa probe tokens` (AD-30 section 4), against a fake Ollama.

The real numbers come from the integration owner's laptop run; no GPU is involved here. These
tests check what the probe sends (every request must pass the same admission the application
uses), how it compares the provider's count with the estimate, and what it reports.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.agents import tokens
from pa.agents.request_guard import account_request
from pa.agents.tokens import Script, estimate_wire
from pa.ops.config import Settings
from pa.ops.probes import TOKEN_SAMPLES, tokens_probe, write_report

LANGUAGES = {"en", "pt", "fr", "de", "es", "nl", "ru", "ar", "zh", "ja", "emoji"}


def fake_ollama(
    actual: Callable[[dict[str, Any], int], int | None],
    seen: list[dict[str, Any]] | None = None,
    status: int = 200,
) -> httpx.Client:
    """A fake `/v1/chat/completions` that reports `actual(body, estimate)` prompt tokens."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        account_request(request.content)  # the probe's own requests pass the application's guard
        if seen is not None:
            seen.append(body)
        if status != 200:
            return httpx.Response(status, text="boom")
        count = actual(body, estimate_wire(body).total)
        usage = None if count is None else {"prompt_tokens": count, "completion_tokens": 1}
        return httpx.Response(200, json={"choices": [], "usage": usage})

    return httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def test_the_corpus_covers_every_language_the_brief_names() -> None:
    assert {sample.key for sample in TOKEN_SAMPLES} == LANGUAGES
    for sample in TOKEN_SAMPLES:
        assert 40 <= len(sample.text) <= 600, sample.key
    mix = {sample.key: tokens.script_units(sample.text) for sample in TOKEN_SAMPLES}
    assert Script.WIDE in mix["zh"] and Script.WIDE in mix["ja"]
    assert Script.OTHER in mix["ru"] and Script.OTHER in mix["ar"]
    assert Script.LATIN in mix["en"] and Script.LATIN in mix["pt"]
    assert mix["emoji"][Script.BYTES] > 100  # emoji are charged by their bytes


def test_every_sample_is_measured_with_and_without_a_tool_schema() -> None:
    seen: list[dict[str, Any]] = []
    report = tokens_probe(fake_ollama(lambda body, est: est // 2, seen), settings())
    assert len(report["cases"]) == 2 * len(LANGUAGES)
    assert len(seen) == 2 * len(LANGUAGES)
    with_tools = [body for body in seen if "tools" in body]
    assert len(with_tools) == len(LANGUAGES)
    assert all(body["max_tokens"] <= 16 and body["stream"] is False for body in seen)
    assert {case["tools"] for case in report["cases"]} == {True, False}
    assert {case["sample"] for case in report["cases"]} == LANGUAGES


def test_the_requests_carry_a_fresh_nonce_so_the_prompt_cache_cannot_hide_the_count() -> None:
    seen: list[dict[str, Any]] = []
    tokens_probe(fake_ollama(lambda body, est: est, seen), settings())
    prompts = [body["messages"][-1]["content"] for body in seen]
    assert len(set(prompts)) == len(prompts)


def test_an_honest_provider_means_no_undercount_and_no_calibration() -> None:
    report = tokens_probe(fake_ollama(lambda body, est: est * 6 // 10), settings())
    summary = report["summary"]
    assert summary["undercounts"] == 0 and summary["errors"] == 0
    assert 0.5 <= summary["max_ratio"] <= 0.7
    assert all(value == 1.0 for value in summary["suggested_factors"].values())
    assert all(
        case["ratio"] == pytest.approx(case["prompt_tokens"] / case["estimate"], abs=1e-4)
        for case in report["cases"]
    )
    assert all(not case["undercount"] for case in report["cases"])


def test_a_script_the_estimate_undercounts_is_flagged_with_a_suggested_factor() -> None:
    def russian_costs_more(body: dict[str, Any], estimate: int) -> int:
        text = body["messages"][-1]["content"]
        return estimate + 400 if "Напомни" in text else estimate // 2

    report = tokens_probe(fake_ollama(russian_costs_more), settings())
    flagged = [case for case in report["cases"] if case["undercount"]]
    assert {case["sample"] for case in flagged} == {"ru"}
    assert len(flagged) == 2  # with and without the tool schema
    assert all(case["prompt_tokens"] > case["estimate"] for case in flagged)
    summary = report["summary"]
    assert summary["undercounts"] == 2
    assert summary["suggested_factors"]["other"] > 1.0
    assert summary["suggested_factors"]["wide"] == 1.0  # scripts not undercounted stay at 1.0
    assert summary["max_ratio"] > 1.0


def test_the_probe_does_not_change_the_applications_own_calibration() -> None:
    tokens_probe(fake_ollama(lambda body, est: est + 500), settings())
    assert tokens.calibration.snapshot() == {script.value: 1.0 for script in Script}


def test_a_missing_count_or_an_http_error_is_recorded_not_hidden() -> None:
    report = tokens_probe(fake_ollama(lambda body, est: None), settings())
    assert report["summary"]["errors"] == len(report["cases"])
    assert all("error" in case for case in report["cases"])
    failing = tokens_probe(fake_ollama(lambda body, est: est, status=500), settings())
    assert failing["summary"]["errors"] == len(failing["cases"])
    assert failing["summary"]["undercounts"] == 0


def test_the_report_holds_counts_and_ratios_never_the_sample_text(tmp_path: Path) -> None:
    report = tokens_probe(fake_ollama(lambda body, est: est // 2), settings())
    path = write_report(report, tmp_path)
    text = path.read_text(encoding="utf-8")
    assert path.name.startswith("tokens-")
    assert json.loads(text)["probe"] == "tokens"
    for sample in TOKEN_SAMPLES:
        assert sample.text[:30] not in text
    assert report["inputs"] == "synthetic"


def test_the_probe_is_wired_into_the_command() -> None:
    from pa.app import PROBES, build_parser

    assert "tokens" in PROBES
    args = build_parser().parse_args(["probe", "tokens", "--out", "docs/probes"])
    assert args.name == "tokens"


def test_the_owner_can_adopt_the_probes_suggested_factors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`pa probe tokens --apply-calibration` is the owner-run path to a stored calibration: it
    writes the suggestion at once (clamped to the caps), where a chat turn needs three."""
    from pa import app
    from pa.agents.tokens import calibration_file
    from pa.ops.doctor import Check, Status

    report = {
        "probe": "tokens",
        "recorded_at": "2026-11-01T10:00:00+00:00",
        "summary": {"suggested_factors": {"other": 1.4, "wide": 5.0, "latin": 1.0}},
    }
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(app, "_probe", lambda settings, args: report)
    monkeypatch.setattr(app, "check_ollama_host", lambda settings: Check("ollama", Status.OK, ""))

    assert app.main(["probe", "tokens", "--apply-calibration", "--out", str(tmp_path / "out")]) == 0

    stored = json.loads(calibration_file(tmp_path / "data").read_text(encoding="utf-8"))["factors"]
    assert stored["other"] == 1.4 and stored["wide"] == 2.0 and stored["latin"] == 1.0
    assert "calibration adopted" in capsys.readouterr().out


def test_without_the_flag_the_probe_changes_no_stored_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa import app
    from pa.agents.tokens import calibration_file
    from pa.ops.doctor import Check, Status

    report = {
        "probe": "tokens",
        "recorded_at": "2026-11-01T10:00:00+00:00",
        "summary": {"suggested_factors": {"other": 1.4}},
    }
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(app, "_probe", lambda settings, args: report)
    monkeypatch.setattr(app, "check_ollama_host", lambda settings: Check("ollama", Status.OK, ""))
    assert app.main(["probe", "tokens", "--out", str(tmp_path / "out")]) == 0
    assert not calibration_file(tmp_path / "data").exists()
