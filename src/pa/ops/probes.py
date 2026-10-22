"""Gate G0 probes (plan D1.2/D1.3): runtime profile, context fit and the cost of thinking.

Every input is synthetic. A probe returns a JSON-serialisable report; `pa probe <name> --out
docs/probes` keeps it as evidence. A report describes one machine at one moment: it is a
measurement, not a guarantee about later runs.
"""

from __future__ import annotations

import json
import platform
import random
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx

from pa.ops.config import Settings
from pa.ops.doctor import parse_num_ctx
from pa.ops.engine import owner_timezone_profile, sqlite_profile

# Proposed 8k text profile (plan 24.1): input <= 6,144 tokens, output <= 1,024, headroom 1,024.
INPUT_BUDGET = 6144
OUTPUT_BUDGET = 1024
PROBE_TIMEOUT_S = 600.0
PACKAGES = (
    "pydantic-ai-slim",
    "pydantic",
    "fastmcp",
    "mcp",
    "openai",
    "httpx",
    "pydantic-settings",
    "tzdata",
)
_COLOURS = ("red", "blue", "green", "grey", "yellow", "white", "black", "orange")
_ITEMS = ("box", "folder", "lamp", "chair", "crate", "binder", "kettle", "ladder")

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_obligation": {"type": "boolean"},
        "kind": {"type": "string", "enum": ["travel", "meeting", "bill", "study", "other", "none"]},
        "tentative": {"type": "boolean"},
        "time_window": {"type": ["string", "null"]},
        "airport": {"type": ["string", "null"]},
    },
    "required": ["is_obligation", "kind", "tentative", "time_window", "airport"],
}
EXTRACTION_MESSAGES = [
    {
        "role": "system",
        "content": (
            "Decide whether the owner has a new obligation in this chat window and extract it. "
            "Use null for anything not stated. Never invent dates or airports."
        ),
    },
    {
        "role": "user",
        "content": (
            "Chat window (synthetic fixture):\n"
            "[Father 19:02] Vens cá a casa no Natal?\n"
            "[Owner 19:05] Sim, depois dos exames. Vejo voos amanhã."
        ),
    },
]


def header(settings: Settings, probe: str) -> dict[str, Any]:
    return {
        "probe": probe,
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": settings.agent_model,
        "expected_num_ctx": settings.agent_num_ctx,
        "inputs": "synthetic",
    }


def _seconds(nanoseconds: Any) -> float | None:
    return round(nanoseconds / 1e9, 3) if isinstance(nanoseconds, int | float) else None


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def chat(
    client: httpx.Client,
    settings: Settings,
    messages: list[dict[str, str]],
    *,
    think: bool,
    num_predict: int,
    seed: int = 7,
    fmt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One non-streaming request to Ollama's native chat API, with wall time added."""
    body: dict[str, Any] = {
        "model": settings.agent_model,
        "messages": messages,
        "stream": False,
        "think": think,
        "keep_alive": "5m",
        "options": {"temperature": 0, "seed": seed, "num_predict": num_predict},
    }
    if fmt is not None:
        body["format"] = fmt
    started = time.perf_counter()
    data: dict[str, Any] = client.post("/api/chat", json=body, timeout=PROBE_TIMEOUT_S).json()
    data["wall_s"] = round(time.perf_counter() - started, 3)
    return data


def filler(sentences: int, seed: int) -> str:
    rng = random.Random(seed)  # noqa: S311 - synthetic text, not security
    return " ".join(
        f"Log {i}: the {rng.choice(_COLOURS)} {rng.choice(_ITEMS)} moved to shelf "
        f"{rng.randint(1, 999)} on day {rng.randint(1, 28)}."
        for i in range(sentences)
    )


def needle_prompt(sentences: int, code: str, filler_seed: int) -> str:
    """A probe code at the very start (truncation from the front then shows), then filler.

    A fresh code per request also stops Ollama's prompt cache from reusing an earlier case.
    """
    return (
        f"Remember this probe code: {code}.\n\n{filler(sentences, filler_seed)}\n\n"
        "What was the probe code? Reply with the six digits only."
    )


def needle_case(
    client: httpx.Client, settings: Settings, sentences: int, rng: random.Random
) -> dict[str, Any]:
    code, filler_seed = str(rng.randint(100_000, 999_999)), rng.randint(0, 2**31)
    prompt = needle_prompt(sentences, code, filler_seed)
    started = time.perf_counter()
    response = client.post(
        "/api/chat",
        json={
            "model": settings.agent_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "keep_alive": "5m",
            "options": {"temperature": 0, "seed": 7, "num_predict": 16},
        },
        timeout=PROBE_TIMEOUT_S,
    )
    case: dict[str, Any] = {
        "sentences": sentences,
        "filler_seed": filler_seed,
        "prompt_chars": len(prompt),
        "http_status": response.status_code,
        "wall_s": round(time.perf_counter() - started, 3),
    }
    if response.status_code != 200:
        case["error"] = response.text[:300]
        return case
    data = response.json()
    case.update(
        prompt_eval_count=data.get("prompt_eval_count"),
        eval_count=data.get("eval_count"),
        done_reason=data.get("done_reason"),
        recalled=code in str(data.get("message", {}).get("content", "")),
        prompt_eval_s=_seconds(data.get("prompt_eval_duration")),
        eval_s=_seconds(data.get("eval_duration")),
    )
    return case


def openai_prompt_tokens(
    client: httpx.Client, settings: Settings, case: dict[str, Any], rng: random.Random
) -> int | None:
    """Prompt tokens on the OpenAI-compatible route that OllamaModel uses, for the same text.

    Only the six-digit code differs from the native case, so the counts are comparable.
    """
    prompt = needle_prompt(
        case["sentences"], str(rng.randint(100_000, 999_999)), case["filler_seed"]
    )
    data = client.post(
        "/v1/chat/completions",
        json={
            "model": settings.agent_model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 16,
            "temperature": 0,
        },
        timeout=PROBE_TIMEOUT_S,
    ).json()
    tokens = data.get("usage", {}).get("prompt_tokens")
    return int(tokens) if isinstance(tokens, int) else None


def context_probe(client: httpx.Client, settings: Settings, *, seed: int = 2026) -> dict[str, Any]:
    """Calibrate tokens per filler sentence, then test the input budget, near-full and oversize."""
    rng = random.Random(seed)  # noqa: S311 - synthetic inputs, not security
    low, high = needle_case(client, settings, 20, rng), needle_case(client, settings, 80, rng)
    low_tokens, high_tokens = low.get("prompt_eval_count"), high.get("prompt_eval_count")
    if not isinstance(low_tokens, int) or not isinstance(high_tokens, int):
        return {
            **header(settings, "context"),
            "error": "calibration failed",
            "calibration": [low, high],
        }
    per_sentence = (high_tokens - low_tokens) / 60
    fixed = low_tokens - 20 * per_sentence

    targets = {
        "input_budget": INPUT_BUDGET,
        "near_full": settings.agent_num_ctx - 64,
        "oversize": settings.agent_num_ctx + 2048,
    }
    cases: dict[str, Any] = {}
    for name, target in targets.items():
        sentences = max(1, round((target - fixed) / per_sentence))
        case = needle_case(client, settings, sentences, rng)
        expected = round(fixed + sentences * per_sentence)
        counted = case.get("prompt_eval_count")
        case["target_tokens"] = target
        case["expected_tokens"] = expected
        case["truncated"] = isinstance(counted, int) and counted < 0.97 * expected
        cases[name] = case

    v1_tokens = openai_prompt_tokens(client, settings, cases["input_budget"], rng)
    native = cases["input_budget"].get("prompt_eval_count")
    return {
        **header(settings, "context"),
        "calibration": {
            "tokens_per_sentence": round(per_sentence, 3),
            "fixed_tokens": round(fixed, 1),
            "chars_per_token": round(high["prompt_chars"] / high_tokens, 3),
            "cases": [low, high],
        },
        "cases": cases,
        "openai_route": {
            "prompt_tokens": v1_tokens,
            "native_prompt_eval_count": native,
            "difference": v1_tokens - native
            if isinstance(v1_tokens, int) and isinstance(native, int)
            else None,
        },
        "budget": {"input": INPUT_BUDGET, "output": OUTPUT_BUDGET},
    }


def _score_extraction(content: str) -> dict[str, Any]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {"valid_json": False}
    return {
        "valid_json": True,
        "kind_travel": parsed.get("kind") == "travel",
        "airport_null": parsed.get("airport") is None,
        "output": parsed,
    }


def thinking_probe(client: httpx.Client, settings: Settings, *, runs: int = 3) -> dict[str, Any]:
    """One synthetic structured extraction with thinking off and on: a smoke test, not a study."""
    results: dict[str, list[dict[str, Any]]] = {"off": [], "on": []}
    for label, think in (("off", False), ("on", True)):
        for seed in range(1, runs + 1):
            data = chat(
                client,
                settings,
                EXTRACTION_MESSAGES,
                think=think,
                num_predict=OUTPUT_BUDGET,
                seed=seed,
                fmt=EXTRACTION_SCHEMA,
            )
            message = data.get("message", {})
            results[label].append(
                {
                    "seed": seed,
                    "eval_count": data.get("eval_count"),
                    "thinking_chars": len(str(message.get("thinking") or "")),
                    "done_reason": data.get("done_reason"),
                    "wall_s": data.get("wall_s"),
                    **_score_extraction(str(message.get("content", ""))),
                }
            )
    summary = {
        label: {
            "valid": sum(bool(r.get("valid_json")) for r in rows),
            "kind_travel": sum(bool(r.get("kind_travel")) for r in rows),
            "airport_null": sum(bool(r.get("airport_null")) for r in rows),
            "mean_eval_count": round(sum(r.get("eval_count") or 0 for r in rows) / len(rows), 1),
            "mean_wall_s": round(sum(r.get("wall_s") or 0 for r in rows) / len(rows), 2),
        }
        for label, rows in results.items()
    }
    return {**header(settings, "thinking"), "runs": results, "summary": summary}


def runtime_probe(client: httpx.Client, settings: Settings) -> dict[str, Any]:
    """Exact versions and engine facts for the run manifest. No host name or user data."""
    report: dict[str, Any] = {
        **header(settings, "runtime"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "packages": {name: _package_version(name) for name in PACKAGES},
        "sqlite": asdict(sqlite_profile()),
        "timezone": asdict(owner_timezone_profile()),
    }
    try:
        ollama: dict[str, Any] = {"version": client.get("/api/version").json().get("version")}
        tags = client.get("/api/tags").json().get("models", [])
        entry = next((m for m in tags if m.get("name") == settings.agent_model), {})
        # The 12-character ID that `ollama list` shows; the full digest trips the secret scan.
        ollama["model_id"] = str(entry.get("digest") or "")[:12] or None
        show = client.post("/api/show", json={"model": settings.agent_model}).json()
        ollama["num_ctx"] = parse_num_ctx(str(show.get("parameters", "")))
        ollama["capabilities"] = show.get("capabilities")
        ollama["quantization"] = show.get("details", {}).get("quantization_level")
    except (httpx.HTTPError, ValueError) as exc:
        ollama = {"error": str(exc)}
    report["ollama"] = ollama
    return report


def write_report(report: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    day = str(report["recorded_at"])[:10]
    path = out_dir / f"{report['probe']}-{day}.json"
    text = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")  # LF on Windows too
    return path
