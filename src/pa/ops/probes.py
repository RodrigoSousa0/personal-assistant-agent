"""Gate G0 probes (plan D1.2/D1.3): runtime profile, context fit and the cost of thinking.

Every input is synthetic. A probe returns a JSON-serialisable report; `pa probe <name> --out
docs/probes` keeps it as evidence. A report describes one machine at one moment: it is a
measurement, not a guarantee about later runs.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import inspect
import json
import math
import os
import platform
import random
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx

from pa.agents.tokens import Calibration, estimate_wire, script_units
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import ModelProvider, Settings
from pa.ops.doctor import parse_num_ctx
from pa.ops.engine import owner_timezone_profile, sqlite_profile
from pa.ops.probe_samples import VisionSample, embedding_corpus, render_pngs, vision_samples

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


def local_model_only[**P, R](probe: Callable[P, R]) -> Callable[P, R]:
    """Refuse a hosted `Settings` inside the probe itself, before any request (AD-34 section 5).

    Each existing probe measures the local Ollama, and a hosted model has no digest to record.
    The refusal is per probe, not at the dispatcher: a later `john probe claude` target must be
    able to run on the hosted provider."""
    signature = inspect.signature(probe)

    @functools.wraps(probe)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
        bound = signature.bind(*args, **kwargs)
        settings = bound.arguments["settings"]
        if settings.model_provider is not ModelProvider.OLLAMA:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                f"this probe measures the local model; PA_MODEL_PROVIDER is "
                f"{settings.model_provider.value}, set it to ollama",
            )
        return probe(*args, **kwargs)

    return guarded


def header(
    settings: Settings, probe: str, *, model: str | None = None, expected_num_ctx: int | None = None
) -> dict[str, Any]:
    return {
        "probe": probe,
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": model or settings.agent_model,
        "expected_num_ctx": expected_num_ctx or settings.agent_num_ctx,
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
    messages: list[dict[str, Any]],
    *,
    think: bool,
    num_predict: int,
    seed: int = 7,
    fmt: dict[str, Any] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """One non-streaming request to Ollama's native chat API, with wall time added."""
    body: dict[str, Any] = {
        "model": model or settings.agent_model,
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


@local_model_only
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


@local_model_only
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


@local_model_only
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
    fields = [part.strip() for part in done.stdout.splitlines()[0].split(",")]
    if len(fields) != 4:
        return None
    used, total, temp, util = (_reading(field) for field in fields)
    return {"vram_used_mib": used, "vram_total_mib": total, "temp_c": temp, "util_pct": util}


def _reading(field: str) -> int | None:
    """One `nvidia-smi` value as a whole number. Drivers differ: some print `56.88` for a
    temperature and `[N/A]` for a value they cannot read, so a decimal is rounded and anything
    else is None, never a crash of the probe that asked for it."""
    try:
        value = float(field)
    except ValueError:
        return None
    return round(value) if math.isfinite(value) else None


def _same_model(listed: object, wanted: str) -> bool:
    """Ollama lists an untagged model as `name:latest`."""
    return listed == wanted or (":" not in wanted and listed == f"{wanted}:latest")


def _residency(client: httpx.Client, settings: Settings) -> dict[str, Any]:
    try:
        models = client.get("/api/ps").json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return {"error": "ps unavailable"}
    entry = next((m for m in models if _same_model(m.get("name"), settings.agent_model)), None)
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


@local_model_only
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


# --- D1.3 vision, 4k/8k contexts and embeddings -----------------------------------------------

DEFAULT_4K_MODEL = "pa-qwen3.5-4b:4k"
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"
CONTEXT_4K = 4096
CONTEXT_8K = 8192
# Prompt sizes (tokens) of the 4k/8k comparison; an over-size case is added per model.
CONTEXT_TARGETS = (("1k", 1000), ("3k", 3000), ("3.9k", 3900), ("6k", 6000))
OVERSIZE_EXTRA_TOKENS = 2048
# Below this share of the calibrated estimate the server kept fewer tokens than it was sent.
TRUNCATION_RATIO = 0.97
_FILLER_SEED = 31  # one seed: every shorter filler is a prefix of the longer ones
_CALIBRATION_SENTENCES = (20, 100)

# Documented task prefixes of the embedding models (model cards, October 2026). They change
# the vectors, so the report records which ones were applied. An unknown model gets none.
EMBEDDING_PREFIXES: dict[str, dict[str, str]] = {
    "nomic-embed-text": {"query": "search_query: ", "document": "search_document: "},
    "mxbai-embed-large": {
        "query": "Represent this sentence for searching relevant passages: ",
        "document": "",
    },
    "embeddinggemma": {
        "query": "task: search result | query: ",
        "document": "title: none | text: ",
    },
    "bge-m3": {"query": "", "document": ""},
}
EMBED_BATCH_SIZE = 50
_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "boolean": bool,
    "object": dict,
    "array": list,
    "null": type(None),
}


def _failure(head: dict[str, Any], category: ErrorCategory, message: str) -> dict[str, Any]:
    return {**head, "error": message, "category": category.value}


def _check_model(
    client: httpx.Client, model: str, *, expected_ctx: int | None, capability: str | None
) -> tuple[ErrorCategory, str] | None:
    """Validate a model against the running server before any sample: it must exist, run the
    context it was built for (a silent 4k fallback invalidates every measurement) and offer the
    capability the probe needs. Returns (category, message) or None when it is fine."""
    try:
        response = client.post("/api/show", json={"model": model}, timeout=PROBE_TIMEOUT_S)
        show: Any = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as exc:
        return ErrorCategory.SOURCE_UNAVAILABLE, f"Ollama unreachable: {type(exc).__name__}"
    if response.status_code != 200 or not isinstance(show, dict):
        return ErrorCategory.SOURCE_UNAVAILABLE, (
            f"model {model!r} is not available (HTTP {response.status_code})"
        )
    if expected_ctx is not None:
        actual = parse_num_ctx(str(show.get("parameters", "")))
        if actual != expected_ctx:
            return ErrorCategory.INVALID_INPUT, (
                f"model {model!r} runs num_ctx {actual}, expected {expected_ctx}"
            )
    if capability is not None and capability not in (show.get("capabilities") or []):
        return ErrorCategory.INVALID_INPUT, f"model {model!r} lacks the {capability!r} capability"
    return None


def _unload(client: httpx.Client, model: str) -> None:
    """Free the GPU between models; a failure only means the model stays loaded."""
    with contextlib.suppress(httpx.HTTPError):
        client.post(
            "/api/generate", json={"model": model, "keep_alive": 0}, timeout=PROBE_TIMEOUT_S
        )


def _vram(reading: dict[str, Any] | None) -> int | None:
    return reading["vram_used_mib"] if reading else None


def _is_type(value: Any, name: str) -> bool:
    if name == "integer":
        return type(value) is int
    if name == "number":
        return type(value) in (int, float)
    return isinstance(value, _JSON_TYPES[name]) and not (name == "object" and value is None)


def validate_schema(value: Any, schema: dict[str, Any]) -> bool:
    """The JSON Schema subset the probe schemas use (type, enum, properties, required,
    additionalProperties), so no schema library is needed. `True` is not an integer."""
    declared = schema.get("type")
    if declared is not None:
        names = [declared] if isinstance(declared, str) else declared
        if not any(_is_type(value, name) for name in names):
            return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if any(key not in value for key in schema.get("required", ())):
            return False
        extra = schema.get("additionalProperties")
        for key, item in value.items():
            if key in properties:
                if not validate_schema(item, properties[key]):
                    return False
            elif extra is False or (isinstance(extra, dict) and not validate_schema(item, extra)):
                return False
    return True


def score_fields(expected: dict[str, Any], parsed: Any) -> dict[str, bool]:
    """Exact match per expected field. The type must match too: 1 is not True, 18950 is not
    18950.0, and null is not an empty string (integer minor units, date-only values)."""
    actual = parsed if isinstance(parsed, dict) else {}
    return {
        name: name in actual and type(actual[name]) is type(value) and actual[name] == value
        for name, value in expected.items()
    }


def _json_object(content: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


@local_model_only
def vision_probe(
    client: httpx.Client,
    settings: Settings,
    *,
    model: str | None = None,
    samples: Sequence[VisionSample] | None = None,
    render: Callable[[Mapping[str, str]], dict[str, bytes]] = render_pngs,
    gpu: Callable[[], dict[str, Any] | None] = gpu_sample,
) -> dict[str, Any]:
    """D1.3: structured extraction from six synthetic images (Ollama native chat with `images`
    and a JSON schema per sample). Scores exact matches per field and flags values invented from
    the noise image. The report keeps sample IDs and field names, never the image text."""
    name = model or settings.agent_model
    head = header(settings, "vision", model=name)
    problem = _check_model(client, name, expected_ctx=settings.agent_num_ctx, capability="vision")
    if problem is not None:
        return _failure(head, *problem)
    cases = tuple(samples) if samples is not None else vision_samples()
    try:
        images = render({case.sample_id: case.html for case in cases})
    except Exception as exc:  # any browser failure is a missing prerequisite
        return _failure(
            head, ErrorCategory.SOURCE_UNAVAILABLE, f"image rendering failed: {type(exc).__name__}"
        )

    baseline = gpu()
    readings = [baseline] if baseline else []
    rows: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        picture = images[case.sample_id]
        row: dict[str, Any] = {
            "sample_id": case.sample_id,
            "kind": case.kind,
            "image_bytes": len(picture),
        }
        message = {
            "role": "user",
            "content": case.prompt,
            "images": [base64.b64encode(picture).decode("ascii")],
        }
        error: str | None = None
        try:
            data = chat(
                client,
                settings,
                [message],
                think=False,
                num_predict=OUTPUT_BUDGET,
                seed=index,
                fmt=case.schema,
                model=name,
            )
            if "error" in data:  # Ollama answers a failed request with an error body
                error = "ollama_error"
        except (httpx.HTTPError, ValueError) as exc:
            data, error = {}, type(exc).__name__
        reading = gpu()
        if reading:
            readings.append(reading)
        row["vram_used_mib"] = _vram(reading)
        parsed: dict[str, Any] | None = None
        if error is not None:
            row["error"] = error
        else:
            content = str(data.get("message", {}).get("content", ""))
            parsed = _json_object(content)
            row.update(
                prompt_tokens=data.get("prompt_eval_count"),
                output_tokens=data.get("eval_count"),
                wall_s=data.get("wall_s"),
                done_reason=data.get("done_reason"),
                thinking_chars=len(str(data.get("message", {}).get("thinking") or "")),
            )
        fields = score_fields(case.expected, parsed)
        row.update(
            valid_json=parsed is not None,
            schema_valid=parsed is not None and validate_schema(parsed, case.schema),
            fields=fields,
            matched=sum(fields.values()),
            total=len(fields),
        )
        if case.kind == "noise":
            row["invented"] = parsed is not None and (
                parsed.get("has_fields") is True or bool(parsed.get("fields"))
            )
        rows.append(row)

    walls = [float(r["wall_s"]) for r in rows if r.get("wall_s") is not None]
    prompts = [int(r["prompt_tokens"]) for r in rows if isinstance(r.get("prompt_tokens"), int)]
    matched, total = sum(r["matched"] for r in rows), sum(r["total"] for r in rows)
    by_kind: dict[str, list[int]] = {}
    for row in rows:
        counts = by_kind.setdefault(row["kind"], [0, 0])
        counts[0] += row["matched"]
        counts[1] += row["total"]
    summary = {
        "samples": len(rows),
        "errors": sum(1 for r in rows if "error" in r),
        "valid_json": sum(1 for r in rows if r["valid_json"]),
        "schema_valid": sum(1 for r in rows if r["schema_valid"]),
        "fields_matched": matched,
        "fields_total": total,
        "field_accuracy": round(matched / total, 4) if total else None,
        "accuracy_by_kind": {k: round(m / t, 4) if t else None for k, (m, t) in by_kind.items()},
        "noise_invented": sum(1 for r in rows if r.get("invented")),
        "thinking_seen": sum(1 for r in rows if r.get("thinking_chars")),
        "max_prompt_tokens": max(prompts, default=None),
        "over_input_budget": sum(1 for p in prompts if p > INPUT_BUDGET),
        "wall_p50_s": _percentile(walls, 0.5),
        "wall_max_s": max(walls, default=None),
        "peak_vram_mib": max((r["vram_used_mib"] for r in readings), default=None),
        "gpu_samples": len(readings),
    }
    return {**head, "gpu_before": baseline, "summary": summary, "samples": rows}


# --- 4k versus 8k context ---------------------------------------------------------------------


def _sentinel_messages(code: str, sentences: int) -> list[dict[str, str]]:
    """The extraction call with a sentinel instruction at the very start. Truncation from the
    front removes the instruction first, so a lost sentinel shows what the model never saw."""
    system = (
        f"SENTINEL {code}: put the code {code} in the time_window field of your answer. "
        + EXTRACTION_MESSAGES[0]["content"]
    )
    lead_in = f"{filler(sentences, _FILLER_SEED)}\n\n" if sentences else ""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": lead_in + EXTRACTION_MESSAGES[1]["content"]},
    ]


def _context_case(
    client: httpx.Client,
    settings: Settings,
    model: str,
    sentences: int,
    rng: random.Random,
    gpu: Callable[[], dict[str, Any] | None],
) -> dict[str, Any]:
    code = str(rng.randint(100_000, 999_999))  # fresh per request: no prompt-cache reuse
    case: dict[str, Any] = {"sentences": sentences}
    try:
        data = chat(
            client,
            settings,
            _sentinel_messages(code, sentences),
            think=False,
            num_predict=OUTPUT_BUDGET,
            seed=7,
            fmt=EXTRACTION_SCHEMA,
            model=model,
        )
    except (httpx.HTTPError, ValueError) as exc:
        case["error"] = type(exc).__name__
        return case
    case["vram_used_mib"] = _vram(gpu())
    if "error" in data:
        case["error"] = "ollama_error"
        return case
    content = str(data.get("message", {}).get("content", ""))
    parsed = _json_object(content)
    case.update(
        prompt_eval_count=data.get("prompt_eval_count"),
        eval_count=data.get("eval_count"),
        done_reason=data.get("done_reason"),
        wall_s=data.get("wall_s"),
        valid=parsed is not None and validate_schema(parsed, EXTRACTION_SCHEMA),
        sentinel_kept=code in content,
    )
    return case


def _model_contexts(
    client: httpx.Client,
    settings: Settings,
    model: str,
    num_ctx: int,
    gpu: Callable[[], dict[str, Any] | None],
    seed: int,
) -> dict[str, Any]:
    rng = random.Random(seed)  # noqa: S311 - synthetic inputs, not security
    low_n, high_n = _CALIBRATION_SENTENCES
    low = _context_case(client, settings, model, low_n, rng, gpu)
    high = _context_case(client, settings, model, high_n, rng, gpu)
    low_tokens, high_tokens = low.get("prompt_eval_count"), high.get("prompt_eval_count")
    if not isinstance(low_tokens, int) or not isinstance(high_tokens, int):
        return {"model": model, "num_ctx": num_ctx, "error": "calibration failed"}
    per_sentence = (high_tokens - low_tokens) / (high_n - low_n)
    fixed = low_tokens - low_n * per_sentence
    targets = [*CONTEXT_TARGETS, ("oversize", num_ctx + OVERSIZE_EXTRA_TOKENS)]
    cases: dict[str, Any] = {}
    for label, target in targets:
        sentences = max(0, round((target - fixed) / per_sentence))
        case = _context_case(client, settings, model, sentences, rng, gpu)
        expected = round(fixed + sentences * per_sentence)
        counted = case.get("prompt_eval_count")
        case.update(
            target_tokens=target,
            expected_tokens=expected,
            expected_truncation=expected > num_ctx,
            truncated=isinstance(counted, int) and counted < TRUNCATION_RATIO * expected,
        )
        cases[label] = case
    walls = [float(c["wall_s"]) for c in cases.values() if c.get("wall_s") is not None]
    vram = [c["vram_used_mib"] for c in cases.values() if c.get("vram_used_mib") is not None]
    summary = {
        "valid": sum(1 for c in cases.values() if c.get("valid")),
        "errors": sum(1 for c in cases.values() if "error" in c),
        "truncated": [label for label, c in cases.items() if c.get("truncated")],
        "sentinel_lost": [label for label, c in cases.items() if c.get("sentinel_kept") is False],
        "wall_p50_s": _percentile(walls, 0.5),
        "wall_max_s": max(walls, default=None),
        "peak_vram_mib": max(vram, default=None),
    }
    return {
        "model": model,
        "num_ctx": num_ctx,
        "calibration": {
            "tokens_per_sentence": round(per_sentence, 3),
            "fixed_tokens": round(fixed, 1),
        },
        "cases": cases,
        "summary": summary,
    }


@local_model_only
def context_compare_probe(
    client: httpx.Client,
    settings: Settings,
    *,
    model_4k: str | None = None,
    model_8k: str | None = None,
    gpu: Callable[[], dict[str, Any] | None] = gpu_sample,
    seed: int = 2026,
) -> dict[str, Any]:
    """D1.3: the same extraction call at 1k, 3k, 3.9k, 6k and over-size prompts on a 4k and an 8k
    model. Truncation shows as `prompt_eval_count` below the calibrated estimate and as the
    start-of-prompt sentinel instruction being lost. Expected: the 4k model loses it at 6k."""
    four, eight = model_4k or DEFAULT_4K_MODEL, model_8k or settings.agent_model
    head = header(settings, "contexts", model=f"{four} | {eight}")
    head["expected_num_ctx"] = {"4k": CONTEXT_4K, "8k": CONTEXT_8K}
    for name, num_ctx in ((four, CONTEXT_4K), (eight, CONTEXT_8K)):
        problem = _check_model(client, name, expected_ctx=num_ctx, capability=None)
        if problem is not None:
            return _failure(head, *problem)
    models: dict[str, Any] = {}
    for label, name, num_ctx in (("4k", four, CONTEXT_4K), ("8k", eight, CONTEXT_8K)):
        models[label] = _model_contexts(client, settings, name, num_ctx, gpu, seed)
        _unload(client, name)
    report: dict[str, Any] = {**head, "models": models}
    if any("error" in m for m in models.values()):
        report["error"] = "calibration failed"
        report["category"] = ErrorCategory.SOURCE_UNAVAILABLE.value
        return report
    c4, c8 = models["4k"]["cases"], models["8k"]["cases"]
    report["findings"] = {
        "reproduces_4k_truncation_at_6k": c4["6k"].get("truncated") is True
        and c4["6k"].get("sentinel_kept") is False,
        "sentinel_kept_at_6k_on_8k": c8["6k"].get("sentinel_kept") is True,
        "oversize_truncated_on_8k": c8["oversize"].get("truncated") is True,
    }
    return report


# --- embedding screen -------------------------------------------------------------------------


def cosine_rank(
    query: Sequence[float], documents: Sequence[Sequence[float]], ids: Sequence[str]
) -> list[str]:
    """Document IDs by exact cosine similarity, best first (ties keep input order). A zero
    vector has no direction and scores 0 rather than dividing by zero."""

    def norm(vector: Sequence[float]) -> float:
        return math.sqrt(sum(x * x for x in vector))

    q_norm = norm(query)
    scored: list[tuple[float, int]] = []
    for position, vector in enumerate(documents):
        d_norm = norm(vector)
        dot = sum(a * b for a, b in zip(query, vector, strict=True))
        scored.append((dot / (q_norm * d_norm) if q_norm and d_norm else 0.0, position))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [ids[position] for _, position in scored]


def recall_at_k(ranked: Sequence[str], relevant: Collection[str], k: int) -> float:
    """Share of the relevant IDs that appear among the first k ranked IDs."""
    return len(set(ranked[:k]) & set(relevant)) / len(relevant) if relevant else 0.0


def _embed(client: httpx.Client, model: str, texts: list[str]) -> tuple[list[list[float]], float]:
    started = time.perf_counter()
    response = client.post(
        "/api/embed",
        # truncate=False: an input over the model's context is an error, not a silent cut.
        json={"model": model, "input": texts, "truncate": False, "keep_alive": "5m"},
        timeout=PROBE_TIMEOUT_S,
    )
    data = response.json()
    wall = round(time.perf_counter() - started, 3)
    if response.status_code != 200 or "error" in data:
        raise ValueError("embed request failed")
    return data.get("embeddings", []), wall


def _resident(client: httpx.Client) -> list[dict[str, Any]] | None:
    try:
        models = client.get("/api/ps").json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return None
    return [
        {
            "model": m.get("name"),
            "gpu_fraction": round((m.get("size_vram") or 0) / m["size"], 3)
            if m.get("size")
            else None,
        }
        for m in models
    ]


@local_model_only
def embeddings_probe(
    client: httpx.Client,
    settings: Settings,
    *,
    model: str | None = None,
    gpu: Callable[[], dict[str, Any] | None] = gpu_sample,
    batch_size: int = EMBED_BATCH_SIZE,
) -> dict[str, Any]:
    """D1.3 / plan 24.12: embed 200 synthetic message windows and 20 queries with the embedding
    model while the agent model is also loaded, then rank by exact cosine in Python and report
    latency per batch, peak VRAM, dimension and recall@5 and @10. A sanity screen, not the D4
    evaluation."""
    name = model or DEFAULT_EMBEDDING_MODEL
    head = {**header(settings, "embeddings", model=name), "generator_model": settings.agent_model}
    for target, ctx, capability in (
        (settings.agent_model, settings.agent_num_ctx, None),
        (name, None, "embedding"),
    ):
        problem = _check_model(client, target, expected_ctx=ctx, capability=capability)
        if problem is not None:
            return _failure(head, *problem)

    known = EMBEDDING_PREFIXES.get(name.split(":")[0])
    prefixes = known or {"query": "", "document": ""}
    corpus = embedding_corpus()
    try:  # residency check: the agent model is loaded first, as it is in production
        client.post(
            "/api/generate",
            json={"model": settings.agent_model, "keep_alive": "5m"},
            timeout=PROBE_TIMEOUT_S,
        ).raise_for_status()
        baseline = gpu()
        readings = [baseline] if baseline else []
        batches: list[dict[str, Any]] = []
        doc_vectors: list[list[float]] = []
        documents = [prefixes["document"] + text for _, text in corpus.windows]
        for start in range(0, len(documents), batch_size):
            chunk = documents[start : start + batch_size]
            vectors, wall = _embed(client, name, chunk)
            reading = gpu()
            readings.extend([reading] if reading else [])
            batches.append(
                {"kind": "documents", "size": len(chunk), "wall_s": wall, "vram": _vram(reading)}
            )
            if len(vectors) != len(chunk):
                return _failure(
                    head, ErrorCategory.VERIFIER_FAILED, "embedding count does not match inputs"
                )
            doc_vectors.extend(vectors)
        questions = [prefixes["query"] + q.text for q in corpus.queries]
        query_vectors, wall = _embed(client, name, questions)
    except (httpx.HTTPError, ValueError) as exc:
        return _failure(
            head, ErrorCategory.SOURCE_UNAVAILABLE, f"embedding failed: {type(exc).__name__}"
        )
    reading = gpu()
    readings.extend([reading] if reading else [])
    batches.append(
        {"kind": "queries", "size": len(questions), "wall_s": wall, "vram": _vram(reading)}
    )
    if len(query_vectors) != len(questions):
        return _failure(
            head, ErrorCategory.VERIFIER_FAILED, "embedding count does not match inputs"
        )
    dimensions = {len(v) for v in [*doc_vectors, *query_vectors]}
    if len(dimensions) != 1 or 0 in dimensions:
        return _failure(head, ErrorCategory.VERIFIER_FAILED, "embedding dimensions disagree")

    ids = [window_id for window_id, _ in corpus.windows]
    per_query: list[dict[str, Any]] = []
    for query, vector in zip(corpus.queries, query_vectors, strict=True):
        ranked = cosine_rank(vector, doc_vectors, ids)
        per_query.append(
            {
                "query_id": query.query_id,
                "relevant": len(query.relevant),
                "recall_at_5": round(recall_at_k(ranked, query.relevant, 5), 4),
                "recall_at_10": round(recall_at_k(ranked, query.relevant, 10), 4),
            }
        )
    walls = [float(b["wall_s"]) for b in batches]
    resident = _resident(client)
    names = [m["model"] for m in resident or []]
    both = any(_same_model(n, settings.agent_model) for n in names) and any(
        _same_model(n, name) for n in names
    )
    return {
        **head,
        "dimension": dimensions.pop(),
        "windows": len(corpus.windows),
        "queries": len(corpus.queries),
        "prefixes": {**prefixes, "documented": known is not None},
        "recall_at_5": round(sum(r["recall_at_5"] for r in per_query) / len(per_query), 4),
        "recall_at_10": round(sum(r["recall_at_10"] for r in per_query) / len(per_query), 4),
        "per_query": per_query,
        "latency": {
            "batches": batches,
            "p50_s": _percentile(walls, 0.5),
            "max_s": max(walls),
            "ms_per_text": round(1000 * sum(walls) / (len(documents) + len(questions)), 2),
        },
        "gpu_before_embedding": baseline,
        "peak_vram_mib": max((r["vram_used_mib"] for r in readings), default=None),
        "residency": {"both_resident": both, "resident": resident},
    }


# --- S0a: the token estimator against the model's own count (AD-30 section 4) ---------------


@dataclass(frozen=True, slots=True)
class TokenSample:
    key: str
    text: str


# The same short request in each language (a reminder, a flight, a meeting), so the counts differ
# by script and not by topic. Synthetic: no real names, places of residence, numbers or chats.
TOKEN_SAMPLES: tuple[TokenSample, ...] = (
    TokenSample(
        "en",
        "Please remind me on Thursday morning to book a flight to Lisbon for Christmas, and check "
        "my calendar for a free weekend before the exams start. The study group meeting moved to "
        "14:30 in room B2.",
    ),
    TokenSample(
        "pt",
        "Lembra-me na quinta de manhã de reservar o voo para Lisboa no Natal e vê no calendário um "
        "fim de semana livre antes dos exames. A reunião do grupo de estudo passou para as 14h30 "
        "na sala B2.",
    ),
    TokenSample(
        "fr",
        "Rappelle-moi jeudi matin de réserver un vol pour Lisbonne à Noël et vérifie dans mon "
        "agenda un week-end libre avant les examens. La réunion du groupe d'étude est déplacée à "
        "14 h 30 en salle B2.",
    ),
    TokenSample(
        "de",
        "Erinnere mich am Donnerstagmorgen daran, einen Flug nach Lissabon für Weihnachten zu "
        "buchen, und prüfe in meinem Kalender ein freies Wochenende vor den Prüfungen. Das Treffen "
        "der Lerngruppe wurde auf 14:30 Uhr in Raum B2 verschoben.",
    ),
    TokenSample(
        "es",
        "Recuérdame el jueves por la mañana que reserve el vuelo a Lisboa para Navidad y busca en "
        "mi calendario un fin de semana libre antes de los exámenes. La reunión del grupo de "
        "estudio pasó a las 14:30 en el aula B2.",
    ),
    TokenSample(
        "nl",
        "Herinner me donderdagochtend eraan een vlucht naar Lissabon voor Kerstmis te boeken en "
        "zoek in mijn agenda een vrij weekend voor de examens. De vergadering van de studiegroep "
        "is verplaatst naar 14:30 uur in lokaal B2.",
    ),
    TokenSample(
        "ru",
        "Напомни мне в четверг утром забронировать билет в Лиссабон на Рождество и найди в "
        "календаре свободные выходные перед экзаменами. Встреча учебной группы перенесена на "
        "14:30 в аудиторию B2.",
    ),
    TokenSample(
        "ar",
        "ذكرني صباح الخميس بحجز رحلة إلى لشبونة لعيد الميلاد وابحث في التقويم عن عطلة نهاية "
        "أسبوع فارغة قبل الامتحانات. تم نقل اجتماع مجموعة الدراسة إلى الساعة 14:30 في القاعة B2.",
    ),
    TokenSample(
        "zh",
        "请在周四早上提醒我预订圣诞节去里斯本的机票，并在日历里找一个考试前的空闲周末。学习小组的会议"  # noqa: RUF001 - the sample's own punctuation
        "改到下午14:30，地点在B2教室。",  # noqa: RUF001 - the sample's own punctuation
    ),
    TokenSample(
        "ja",
        "木曜日の朝に、クリスマスのリスボン行きの航空券を予約するよう知らせてください。試験の前に空い"
        "ている週末をカレンダーで探してください。勉強会は14時30分にB2教室へ変更されました。",
    ),
    TokenSample(
        "emoji",
        "🎄✈️🇵🇹 Christmas flight 🎅🎁 — 📅 Thursday ⏰ 14:30 👨‍👩‍👧‍👦 family dinner 🍽️ "
        "🙂🙂🙂 see you there 👋 bring the 🎁🎁 and a 🧣 please 🙏",
    ),
)

TOKEN_PROBE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "calendar_lookup",
        "description": "Look up what is on the owner's calendar on one day.",
        "parameters": {
            "type": "object",
            "properties": {
                "day": {"type": "string", "description": "The day, as an ISO date."},
                "calendar": {"type": "string", "description": "Which calendar to read."},
            },
            "required": ["day"],
            "additionalProperties": False,
        },
    },
}


@local_model_only
def tokens_probe(client: httpx.Client, settings: Settings, *, seed: int = 2026) -> dict[str, Any]:
    """Send each fixed synthetic text, with and without a tool schema, through the
    OpenAI-compatible route the application uses, and put Ollama's `prompt_tokens` beside the
    estimate for the same body.

    The estimate is made with the default weights (a fresh `Calibration`), so the report measures
    the starting weights and not whatever this machine has already learned. The report holds
    counts and ratios only, never the sample text. `suggested_factors` is what calibrating on
    these cases alone would set; the integration owner decides whether to adopt it. The probe
    never touches the application's own persisted calibration."""
    rng = random.Random(seed)  # noqa: S311 - synthetic nonces, not security
    defaults = Calibration()  # never observed: every estimate below uses the starting weights
    scratch = Calibration()  # collects what the shortfalls would set
    cases: list[dict[str, Any]] = []
    for sample in TOKEN_SAMPLES:
        for with_tools in (False, True):
            # A fresh id first: Ollama reports only the tokens it newly evaluated, so a cached
            # prefix would otherwise hide the real count.
            nonce = rng.randint(100_000, 999_999)
            body: dict[str, Any] = {
                "model": settings.agent_model,
                "messages": [{"role": "user", "content": f"Probe id {nonce}.\n{sample.text}"}],
                "max_tokens": 1,
                "reasoning_effort": "none",
                "stream": False,
                "temperature": 0,
            }
            if with_tools:
                body["tools"] = [TOKEN_PROBE_TOOL]
            estimate = estimate_wire(body, calibration=defaults)
            case: dict[str, Any] = {
                "sample": sample.key,
                "tools": with_tools,
                "chars": len(sample.text),
                "cost_by_class": {
                    s.value: round(n, 1) for s, n in script_units(sample.text).items()
                },
                "estimate": estimate.total,
            }
            try:
                response = client.post("/v1/chat/completions", json=body, timeout=PROBE_TIMEOUT_S)
                response.raise_for_status()
                usage = response.json().get("usage") or {}
                actual = usage.get("prompt_tokens")
            except (httpx.HTTPError, ValueError) as exc:
                case["error"] = f"request failed: {type(exc).__name__}"
                cases.append(case)
                continue
            if type(actual) is not int or actual <= 0:
                case["error"] = "the reply carried no prompt token count"
                cases.append(case)
                continue
            scratch.observe(estimate, actual)
            case.update(
                prompt_tokens=actual,
                ratio=round(actual / estimate.total, 4),
                undercount=actual > estimate.total,
            )
            cases.append(case)
    measured = [c for c in cases if "error" not in c]
    ratios = [c["ratio"] for c in measured]
    return {
        **header(settings, "tokens"),
        "route": "/v1/chat/completions",
        "estimate_basis": "default weights, no calibration",
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "errors": len(cases) - len(measured),
            "undercounts": sum(1 for c in measured if c["undercount"]),
            "over_input_budget": sum(1 for c in measured if c["prompt_tokens"] > INPUT_BUDGET),
            "max_ratio": max(ratios, default=None),
            "mean_ratio": round(sum(ratios) / len(ratios), 4) if ratios else None,
            "suggested_factors": {k: round(v, 4) for k, v in scratch.snapshot().items()},
        },
    }


# --- D4.17b: tool calling on the OpenAI-compatible route and the native one (AD-30 7) ------
#
# OpenClaw reports that Ollama's `/v1` endpoint can break tool calling. The application talks to
# `/v1`, so before the chat agent is trusted three facts are measured with the real model, on
# synthetic prompts only:
#
# 1. the rate at which a request that needs a tool comes back as a structured tool call on `/v1`,
#    on the native `/api/chat`, and as text (a `<tool_call>` block in the content, the failure the
#    agent's re-ask and read-only fallback exist for);
# 2. whether `reasoning_effort: "none"` on `/v1` turns thinking off (the reasoning field is empty
#    and no tokens are spent on it) compared with leaving it unset;
# 3. whether `parallel_tool_calls: false` is honoured (a prompt that asks for two lookups answers
#    with at most one call), compared with `true`.
#
# The pure scoring below is unit-tested offline with a fake transport; only the laptop run needs
# the model. A report holds counts only, never a prompt or an answer.

TOOLS_PROBE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "calendar_read",
        "description": "List events from day (YYYY-MM-DD).",
        "parameters": {
            "type": "object",
            "properties": {"day": {"type": "string"}, "days": {"type": "integer"}},
            "required": ["day"],
        },
    },
}
TOOLS_PROBE_SYSTEM = "You are a calendar assistant. Use the tool when you need the calendar."
TOOLS_PROBE_ONE = "What is on my calendar on 2026-10-30?"
TOOLS_PROBE_TWO = "What is on my calendar on 2026-10-30 and also on 2026-10-31? Look up both."
TOOLS_PROBE_TEXT_MARKERS = ("<tool_call>", "<function=")


def score_tool_reply(route: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """What one reply did, for either route: how many structured tool calls it made, whether their
    arguments are valid JSON for the probe tool, whether a tool call came back as text, and how
    much thinking text came with it. Counts and flags only."""
    if route == "native":
        message = data.get("message") or {}
        raw_calls = message.get("tool_calls") or []
        calls = [(c.get("function") or {}) for c in raw_calls if isinstance(c, Mapping)]
        thinking = str(message.get("thinking") or "")
        usage = data.get("eval_count")
    else:
        choices = data.get("choices") or [{}]
        message = (choices[0] or {}).get("message") or {}
        raw_calls = message.get("tool_calls") or []
        calls = [(c.get("function") or {}) for c in raw_calls if isinstance(c, Mapping)]
        thinking = str(message.get("reasoning") or message.get("reasoning_content") or "")
        usage = (data.get("usage") or {}).get("completion_tokens")
    content = str(message.get("content") or "")
    valid = 0
    for function in calls:
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = None
        if function.get("name") == "calendar_read" and isinstance(arguments, Mapping):
            valid += isinstance(arguments.get("day"), str)
    return {
        "tool_calls": len(calls),
        "valid_calls": valid,
        "as_text": any(marker in content for marker in TOOLS_PROBE_TEXT_MARKERS),
        "thinking_chars": len(thinking),
        "completion_tokens": usage if type(usage) is int else None,
    }


def _tools_request(
    client: httpx.Client,
    settings: Settings,
    route: str,
    prompt: str,
    *,
    seed: int,
    effort: str | None = None,
    parallel: bool | None = None,
) -> dict[str, Any]:
    messages = [
        {"role": "system", "content": TOOLS_PROBE_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    if route == "native":
        body: dict[str, Any] = {
            "model": settings.agent_model,
            "messages": messages,
            "tools": [TOOLS_PROBE_TOOL],
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "seed": seed, "num_predict": 256},
        }
        path = "/api/chat"
    else:
        body = {
            "model": settings.agent_model,
            "messages": messages,
            "tools": [TOOLS_PROBE_TOOL],
            "stream": False,
            "temperature": 0,
            "seed": seed,
            "max_tokens": 256,
        }
        if effort is not None:
            body["reasoning_effort"] = effort
        if parallel is not None:
            body["parallel_tool_calls"] = parallel
        path = "/v1/chat/completions"
    try:
        response = client.post(path, json=body, timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
        return score_tool_reply(route, response.json())
    except (httpx.HTTPError, ValueError) as exc:
        return {"error": f"request failed: {type(exc).__name__}"}


def _rates(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    done = [r for r in rows if "error" not in r]
    count = len(done)
    return {
        "runs": len(rows),
        "errors": len(rows) - count,
        "structured_call": sum(1 for r in done if r["valid_calls"] >= 1),
        "as_text": sum(1 for r in done if r["as_text"]),
        "no_call": sum(1 for r in done if r["tool_calls"] == 0 and not r["as_text"]),
        "more_than_one_call": sum(1 for r in done if r["tool_calls"] > 1),
        "thinking_runs": sum(1 for r in done if r["thinking_chars"] > 0),
        "mean_completion_tokens": (
            round(sum(r["completion_tokens"] or 0 for r in done) / count, 1) if count else None
        ),
    }


@local_model_only
def tools_probe(client: httpx.Client, settings: Settings, *, runs: int = 5) -> dict[str, Any]:
    """The three measurements above, `runs` seeds each. Never writes anything and never reads the
    owner's data."""
    seeds = range(1, runs + 1)
    arms: dict[str, list[dict[str, Any]]] = {
        "v1_effort_none": [
            _tools_request(client, settings, "v1", TOOLS_PROBE_ONE, seed=s, effort="none")
            for s in seeds
        ],
        "v1_effort_unset": [
            _tools_request(client, settings, "v1", TOOLS_PROBE_ONE, seed=s) for s in seeds
        ],
        "native_think_false": [
            _tools_request(client, settings, "native", TOOLS_PROBE_ONE, seed=s) for s in seeds
        ],
        "v1_parallel_false": [
            _tools_request(
                client, settings, "v1", TOOLS_PROBE_TWO, seed=s, effort="none", parallel=False
            )
            for s in seeds
        ],
        "v1_parallel_true": [
            _tools_request(
                client, settings, "v1", TOOLS_PROBE_TWO, seed=s, effort="none", parallel=True
            )
            for s in seeds
        ],
    }
    summary = {name: _rates(rows) for name, rows in arms.items()}
    none, unset = summary["v1_effort_none"], summary["v1_effort_unset"]
    off, on = summary["v1_parallel_false"], summary["v1_parallel_true"]
    findings = {
        # Thinking is off when `reasoning_effort: "none"` leaves no reasoning text that the unset
        # request has.
        "reasoning_effort_none_turns_thinking_off": (
            none["thinking_runs"] == 0 and unset["thinking_runs"] > 0
            if unset["errors"] < unset["runs"] and none["errors"] < none["runs"]
            else None
        ),
        # `parallel_tool_calls: false` is honoured when no reply made two calls.
        "parallel_tool_calls_false_is_honoured": (
            off["more_than_one_call"] == 0 if off["errors"] < off["runs"] else None
        ),
        "parallel_tool_calls_true_can_make_two": (
            on["more_than_one_call"] > 0 if on["errors"] < on["runs"] else None
        ),
        "v1_structured_rate": f"{none['structured_call']}/{none['runs']}",
        "native_structured_rate": (
            f"{summary['native_think_false']['structured_call']}/"
            f"{summary['native_think_false']['runs']}"
        ),
    }
    return {
        **header(settings, "tools"),
        "route_under_test": "/v1/chat/completions",
        "arms": arms,
        "summary": summary,
        "findings": findings,
    }
