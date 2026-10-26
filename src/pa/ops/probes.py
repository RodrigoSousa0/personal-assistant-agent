"""Gate G0 probes (plan D1.2/D1.3): runtime profile, context fit and the cost of thinking.

Every input is synthetic. A probe returns a JSON-serialisable report; `pa probe <name> --out
docs/probes` keeps it as evidence. A report describes one machine at one moment: it is a
measurement, not a guarantee about later runs.
"""

from __future__ import annotations

import json
import os
import platform
import random
import subprocess
import sys
import time
from collections.abc import Callable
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


# --- D1.3 representative workload ------------------------------------------------------------

# Synthetic chat windows that the triage role sees, from a two-message exchange up to a large
# lead-in near the input budget (about 250 filler sentences, roughly 5,000 counted tokens).
_WORKLOAD_CHATS: tuple[tuple[tuple[str, str], ...], ...] = (
    (("contact", "Vens cá a casa no Natal?"), ("owner", "Sim, depois dos exames.")),
    (("contact", "Viste o jogo ontem?"), ("owner", "Vi, foi incrível!")),
    (("contact", "Afinal no Natal vamos estar fora."), ("owner", "Ok, fica para outra altura.")),
    (("contact", "A reunião de quinta passou para sexta."), ("owner", "Combinado, eu mudo.")),
)
_WORKLOAD_FILLER_SIZES = (0, 0, 60, 250)
GPU_QUERY = "memory.used,memory.total,temperature.gpu,utilization.gpu"


def _nvidia_smi() -> Path | None:
    """The driver's `nvidia-smi` from fixed system locations only. A PATH lookup would also search
    the current directory on Windows, so a planted executable could run (CWE-426)."""
    if sys.platform == "win32":
        root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        candidates = [
            root / "System32" / "nvidia-smi.exe",
            files / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
        ]
    else:
        candidates = [Path("/usr/bin/nvidia-smi"), Path("/usr/local/bin/nvidia-smi")]
    return next((path for path in candidates if path.is_file()), None)


def gpu_sample() -> dict[str, Any] | None:
    """One `nvidia-smi` reading (MiB, degrees C, percent), or None when it is missing or fails."""
    tool = _nvidia_smi()
    if tool is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603 - fixed system path and argv, no shell or input
            [str(tool), f"--query-gpu={GPU_QUERY}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
            # The inherited environment is kept: NVML fails to initialise ("Unknown Error") with
            # a minimal one. The executable path, not the environment, was the injection risk.
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout.strip():
        return None
    used, total, temp, util = (part.strip() for part in done.stdout.splitlines()[0].split(","))
    return {
        "vram_used_mib": int(used),
        "vram_total_mib": int(total),
        "temp_c": int(temp),
        "util_pct": int(util),
    }


def _residency(client: httpx.Client, settings: Settings) -> dict[str, Any]:
    try:
        models = client.get("/api/ps").json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return {"error": "ps unavailable"}
    entry = next((m for m in models if m.get("name") == settings.agent_model), None)
    if entry is None:
        return {"loaded": False, "resident_models": len(models)}
    size, vram = entry.get("size") or 0, entry.get("size_vram") or 0
    return {
        "loaded": True,
        "resident_models": len(models),
        "context_length": entry.get("context_length"),
        "gpu_fraction": round(vram / size, 3) if size else None,
    }


def _workload_messages(index: int) -> list[dict[str, str]]:
    from pa.ingest.triage_prompt import SYSTEM_PROMPT, message_line, render_user_prompt

    chat_lines = _WORKLOAD_CHATS[index % len(_WORKLOAD_CHATS)]
    sentences = _WORKLOAD_FILLER_SIZES[index % len(_WORKLOAD_FILLER_SIZES)]
    earlier = [message_line("contact", "18:40", filler(sentences, index))] if sentences else []
    new = [message_line(author, f"19:0{n}", text) for n, (author, text) in enumerate(chat_lines)]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": render_user_prompt(earlier, new)},
    ]


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


def workload_probe(
    client: httpx.Client,
    settings: Settings,
    *,
    minutes: float,
    sample_every_s: float = 30.0,
    now: Callable[[], float] = time.monotonic,
    gpu: Callable[[], dict[str, Any] | None] = gpu_sample,
) -> dict[str, Any]:
    """D1.3: run the triage role continuously for `minutes` on synthetic windows of varied size,
    thinking off, and record validity, tokens, latency, errors, GPU memory and temperature and
    model residency. One request at a time (the single GPU queue). A measurement, not a
    guarantee about other machines or later runs."""
    from pa.core.models import TriageExtraction

    schema = TriageExtraction.model_json_schema()
    started = now()
    deadline = started + minutes * 60
    calls: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    errors: dict[str, int] = {}
    next_sample = started
    index = 0
    while now() < deadline:
        if now() >= next_sample:
            reading = {"t_s": round(now() - started, 1), "gpu": gpu()}
            samples.append(reading | _residency(client, settings))
            next_sample += sample_every_s
        try:
            data = chat(
                client,
                settings,
                _workload_messages(index),
                think=False,
                num_predict=OUTPUT_BUDGET,
                seed=index,
                fmt=schema,
            )
        except (httpx.HTTPError, ValueError) as exc:
            errors[type(exc).__name__] = errors.get(type(exc).__name__, 0) + 1
            index += 1
            continue
        if "error" in data:  # Ollama answers a failed request with an error body, not an exception
            errors["ollama_error"] = errors.get("ollama_error", 0) + 1
            index += 1
            continue
        message = data.get("message", {})
        try:
            TriageExtraction.model_validate_json(str(message.get("content", "")))
            valid = True
        except ValueError:
            valid = False
        calls.append(
            {
                "i": index,
                "prompt_tokens": data.get("prompt_eval_count"),
                "output_tokens": data.get("eval_count"),
                "wall_s": data.get("wall_s"),
                "done_reason": data.get("done_reason"),
                "thinking_chars": len(str(message.get("thinking") or "")),
                "valid": valid,
            }
        )
        index += 1
    samples.append({"t_s": round(now() - started, 1), "gpu": gpu()} | _residency(client, settings))
    walls = [float(c["wall_s"]) for c in calls if c["wall_s"] is not None]
    prompts = [int(c["prompt_tokens"]) for c in calls if c["prompt_tokens"] is not None]
    readings = [s["gpu"] for s in samples if s.get("gpu")]
    fractions = [s["gpu_fraction"] for s in samples if s.get("gpu_fraction") is not None]
    summary = {
        "minutes": minutes,
        "requests": len(calls) + sum(errors.values()),
        "completed": len(calls),
        "valid_outputs": sum(1 for c in calls if c["valid"]),
        "errors": errors,
        "thinking_seen": sum(1 for c in calls if c["thinking_chars"]),
        "max_prompt_tokens": max(prompts, default=None),
        "over_input_budget": sum(1 for p in prompts if p > INPUT_BUDGET),
        "wall_p50_s": _percentile(walls, 0.5),
        "wall_p95_s": _percentile(walls, 0.95),
        "wall_max_s": max(walls, default=None),
        "peak_vram_mib": max((r["vram_used_mib"] for r in readings), default=None),
        "max_temp_c": max((r["temp_c"] for r in readings), default=None),
        "gpu_samples": len(readings),
        "always_resident": bool(samples) and all(s.get("loaded") for s in samples),
        "min_gpu_fraction": min(fractions, default=None),
    }
    return {**header(settings, "workload"), "summary": summary, "samples": samples, "calls": calls}
