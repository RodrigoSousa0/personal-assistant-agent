"""Run the 8 held-out checks against a model served by a local Ollama and write a result table.

    uv run python evaluate.py --data runs/data --model pa-triage-ft:8k --label tuned \
        --out runs/eval-tuned --confirm-restarted

Run it once per condition on the same checks and decoding: the base model zero-shot (`--shots 0`),
the base model few-shot (`--shots 3`) and the tuned model. Only the standard library is used, so
this file imports anywhere; the requests go to a loopback Ollama and nowhere else.

Rules this script enforces (plan 15.3, 24.8):

- The base URL must be loopback; anything else exits before a file is read or a socket opened.
- Requests are built from `checks.inputs.jsonl` (and training rows for few-shot) only. The labels
  are read after every output is captured, never before.
- The model must not already be resident (`/api/ps`): that is the objective evidence that the
  server was restarted (or the model unloaded) since export, and `--confirm-restarted` records the
  operator's statement. `--allow-warm` waives the residency check for the base model only.
- Buffered (non-streaming) responses, thinking off, temperature 0, fixed seed and `num_ctx`.
- Invalid JSON, a schema violation, a truncated output (`done_reason` other than `stop`), an
  oversized prompt and a transport error all count as failures; none is dropped from the 8.
- Teacher-forced likelihood is not reported; only generated fields are scored.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import ipaddress
import json
import re
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
NUM_CTX = 8192
NUM_PREDICT = 512
MAX_PROMPT_TOKENS = 6144  # AGENTS.md budget; a larger prompt risks silent truncation
SCORED_FIELDS = (
    "kind",
    "commitment",
    "owner_must_act",
    "when_quote",
    "destination_quote",
    "origin_airport_quote",
)
QUOTE_FIELDS = ("when_quote", "destination_quote", "origin_airport_quote")
KINDS = frozenset({"travel", "bill", "deadline", "meeting", "other"})
COMMITMENTS = frozenset({"invited", "tentative", "confirmed", "cancelled", "none"})
LABEL_KEYS = frozenset({*SCORED_FIELDS, "title"})
_NULLABLE_TEXT = {"anyOf": [{"type": "string"}, {"type": "null"}]}
# The application asks for `NativeOutput(TriageExtraction)`, which Ollama serves as constrained
# decoding against the model's JSON schema. This hand-written equivalent (a root test compares it
# with `TriageExtraction.model_json_schema()`) lets `--format schema` reproduce that path without
# importing the application. Length limits are left to `validate_output`: grammar support for
# them varies between Ollama releases.
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": sorted(KINDS)},
        "commitment": {"type": "string", "enum": sorted(COMMITMENTS)},
        "owner_must_act": {"type": "boolean"},
        "when_quote": _NULLABLE_TEXT,
        "destination_quote": _NULLABLE_TEXT,
        "origin_airport_quote": _NULLABLE_TEXT,
        "title": {"type": "string"},
    },
    "required": [*SCORED_FIELDS, "title"],
    "additionalProperties": False,
}
_RENDERED_MESSAGE = re.compile(r"^ {2}(?:owner|contact) [0-2][0-9]:[0-5][0-9]: (.*)$", re.MULTILINE)


def load_dataset_module() -> ModuleType:
    """`dataset.py` next to this file, loaded by path so the script works from any directory."""
    name = "pa_finetune_dataset"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("dataset.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load dataset.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up while it executes
    spec.loader.exec_module(module)
    return module


# --- Pure functions (unit-tested in the root suite) ---------------------------------------------


def is_loopback_url(url: str) -> bool:
    """True only for `http://localhost`, `http://127.x.x.x` or `http://[::1]` with a valid port.

    Anything else is refused: another scheme, a name that merely starts with "localhost" or an
    IP literal, credentials in front of the host (`http://127.0.0.1@example.org` parses to
    example.org), an unspecified address (0.0.0.0) and a private LAN address.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # raises ValueError for an out-of-range or non-numeric port
    except ValueError:
        return False
    if parts.scheme != "http" or not host or parts.username or parts.password:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_output(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    """Strict parse of one generated answer: `(label, None)` or `(None, reason)`.

    Mirrors `TriageExtraction` (exact key set, enum members, a real boolean, quotes null or
    1 to 200 characters, a 1 to 200 character title) without importing the application. No
    code-fence stripping or other repair: output that needs repair is output that failed.
    """
    try:
        value = json.loads(raw)
    except ValueError:
        return None, "not JSON"
    if not isinstance(value, dict):
        return None, "not a JSON object"
    if set(value) != LABEL_KEYS:
        return None, f"keys differ: {sorted(set(value) ^ LABEL_KEYS)}"
    if value["kind"] not in KINDS:
        return None, "unknown kind"
    if value["commitment"] not in COMMITMENTS:
        return None, "unknown commitment"
    if not isinstance(value["owner_must_act"], bool):
        return None, "owner_must_act is not a boolean"
    for field in (*QUOTE_FIELDS, "title"):
        item = value[field]
        optional = field in QUOTE_FIELDS
        if item is None and optional:
            continue
        if not isinstance(item, str) or not 1 <= len(item) <= 200:
            return None, f"{field} is not a 1 to 200 character string"
    return value, None


def window_message_text(user_content: str) -> str:
    """The message texts of a rendered window (labels and headings removed), one per line."""
    return "\n".join(_RENDERED_MESSAGE.findall(user_content))


def score_case(
    label: Mapping[str, Any],
    raw_output: str,
    user_content: str,
    *,
    done_reason: str | None,
    prompt_tokens: int | None,
    error: str | None = None,
) -> dict[str, Any]:
    """One check's result. Every failure mode keeps the case in the denominator."""
    result: dict[str, Any] = {"status": "ok", "reason": None, "unsupported_quotes": 0}
    result["fields"] = dict.fromkeys(SCORED_FIELDS, False)
    result["exact"] = False
    if error is not None:
        return {**result, "status": "error", "reason": error}
    # `prompt_tokens` is the pre-send estimate for a refused request. For a sent one it is
    # Ollama's own count, which is advisory only: after a silent truncation the server reports
    # the kept tokens, so this branch cannot prove a sent prompt was intact.
    if prompt_tokens is not None and prompt_tokens > MAX_PROMPT_TOKENS:
        return {**result, "status": "oversized", "reason": f"prompt {prompt_tokens} tokens"}
    if done_reason != "stop":
        return {**result, "status": "truncated", "reason": f"done_reason={done_reason!r}"}
    output, reason = validate_output(raw_output)
    if output is None:
        return {**result, "status": "invalid", "reason": reason}
    text = window_message_text(user_content)
    result["unsupported_quotes"] = sum(
        1 for f in QUOTE_FIELDS if output[f] is not None and output[f] not in text
    )
    result["fields"] = {f: output[f] == label[f] for f in SCORED_FIELDS}
    result["exact"] = all(result["fields"].values())
    return result


def summarize(
    cases: Sequence[Mapping[str, Any]], labels: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Aggregate counts over all cases (`cases[i]["result"]` pairs with `labels[i]`)."""
    n = len(cases)
    results = [c["result"] for c in cases]
    abstain_total = abstain_ok = invented = 0
    for case, label in zip(cases, labels, strict=True):
        output = case.get("output")
        for field in QUOTE_FIELDS:
            if label[field] is None:
                abstain_total += 1
                if (
                    case["result"]["status"] == "ok"
                    and output is not None
                    and output[field] is None
                ):
                    abstain_ok += 1
                elif case["result"]["status"] == "ok":
                    invented += 1
    return {
        "cases": n,
        "exact": sum(r["exact"] for r in results),
        "valid": sum(r["status"] == "ok" for r in results),
        "invalid": sum(r["status"] == "invalid" for r in results),
        "truncated": sum(r["status"] == "truncated" for r in results),
        "oversized": sum(r["status"] == "oversized" for r in results),
        "errors": sum(r["status"] == "error" for r in results),
        "unsupported_quotes": sum(r["unsupported_quotes"] for r in results),
        "field_correct": {f: sum(r["fields"][f] for r in results) for f in SCORED_FIELDS},
        "abstention": {"opportunities": abstain_total, "correct": abstain_ok, "invented": invented},
    }


def render_table(
    meta: Mapping[str, Any], cases: Sequence[Mapping[str, Any]], summary: Mapping[str, Any]
) -> str:
    """Markdown result table: one row per check, then the aggregate lines."""
    mark = {True: "yes", False: "no"}
    header = ["id", "status", *SCORED_FIELDS, "exact", "ms"]
    lines = [
        f"# Evaluation `{meta['label']}` ({meta['model']})",
        "",
        f"Shots {meta['shots']}, output format {meta['format']}.",
        "",
        f"Run at {meta['started_at']}; server {meta['ollama_version']}; seed {meta['seed']}.",
        "",
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    for case in cases:
        r = case["result"]
        row = [case["id"], r["status"], *(mark[r["fields"][f]] for f in SCORED_FIELDS)]
        row += [mark[r["exact"]], str(case["milliseconds"])]
        lines.append("| " + " | ".join(row) + " |")
    s = summary
    lines += [
        "",
        f"- exact (all six fields): {s['exact']}/{s['cases']}",
        f"- valid / invalid / truncated / oversized / transport error: "
        f"{s['valid']} / {s['invalid']} / {s['truncated']} / {s['oversized']} / {s['errors']}",
        "- per field correct: "
        + ", ".join(f"{f} {n}/{s['cases']}" for f, n in s["field_correct"].items()),
        f"- unsupported quotes (not in the window): {s['unsupported_quotes']}",
        f"- abstention (null quote kept null): {s['abstention']['correct']}/"
        f"{s['abstention']['opportunities']}, invented {s['abstention']['invented']}",
        "- title is free text and is not scored.",
        "",
    ]
    return "\n".join(lines)


# --- Command line -------------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score the 8 held-out checks on a local Ollama.")
    parser.add_argument("--data", type=Path, required=True, help="dataset.py output directory")
    parser.add_argument("--out", type=Path, required=True, help="result directory (created)")
    parser.add_argument("--model", required=True, help="Ollama model tag to test")
    parser.add_argument("--label", required=True, help="condition name, e.g. base-zero-shot, tuned")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="loopback Ollama URL only")
    parser.add_argument("--shots", type=int, default=0, help="training rows used as examples")
    parser.add_argument(
        "--format",
        choices=("schema", "none"),
        default="schema",
        help="schema: constrained decoding as the application's NativeOutput; none: free text",
    )
    parser.add_argument("--seed", type=int, default=20261025)
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds per request")
    parser.add_argument("--confirm-restarted", action="store_true", help="Ollama was restarted")
    parser.add_argument("--allow-warm", action="store_true", help="skip the model-not-loaded check")
    args = parser.parse_args(argv)
    # Both checks run before any file is read or any socket is opened.
    if not is_loopback_url(args.base_url):
        parser.error("--base-url must be a loopback http URL (localhost, 127.x.x.x or [::1])")
    if not args.confirm_restarted:
        parser.error("restart Ollama after export, then pass --confirm-restarted")
    if args.shots < 0:
        parser.error("--shots must be zero or more")
    return args


def http_json(
    base_url: str, path: str, payload: Mapping[str, Any] | None, timeout: float
) -> dict[str, Any]:
    """GET or POST JSON to the loopback server. http.client does not read proxy variables."""
    parts = urlsplit(base_url)
    if not is_loopback_url(base_url) or parts.hostname is None:
        raise ValueError("refusing a non-loopback URL")
    connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    try:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        connection.request(
            "GET" if body is None else "POST",
            path,
            body=body,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        data = response.read()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status} from {path}")
        return json.loads(data)
    finally:
        connection.close()


def chat_payload(
    model: str, messages: Sequence[Mapping[str, str]], seed: int, output_format: str = "schema"
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": list(messages),
        "stream": False,  # buffered: one complete answer per request
        "think": False,  # explicit per role; the qwen3.5 default is on
        "keep_alive": "10m",
        "options": {"temperature": 0, "seed": seed, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT},
    }
    if output_format == "schema":
        payload["format"] = OUTPUT_SCHEMA
    return payload


def estimate_prompt_tokens(messages: Sequence[Mapping[str, str]]) -> int:
    """Conservative upper bound on the rendered prompt: one token per UTF-8 byte plus framing.

    The application's own admission estimate uses the same rule. It runs before the request is
    sent, because Ollama truncates an over-long prompt silently with HTTP 200.
    """
    return sum(len(m["content"].encode("utf-8")) for m in messages) + 256


def read_reply(reply: Any) -> dict[str, Any]:
    """The fields of an `/api/chat` reply, or ValueError when the shape is wrong.

    A malformed reply is a failed check (recorded as an error), never a crash that loses the
    outputs captured so far.
    """
    if not isinstance(reply, dict):
        raise ValueError("reply is not a JSON object")
    message = reply.get("message")
    if not isinstance(message, dict):
        raise ValueError("reply has no message object")
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("message content is not text")
    reason = reply.get("done_reason")
    if reason is not None and not isinstance(reason, str):
        raise ValueError("done_reason is not text")

    def count(key: str) -> int | None:
        value = reply.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return {
        "raw": content,
        "done_reason": reason,
        "prompt_tokens": count("prompt_eval_count"),
        "output_tokens": count("eval_count"),
        "thinking_returned": bool(message.get("thinking")),
    }


def query_model(args: argparse.Namespace, request: Mapping[str, Any]) -> dict[str, Any]:
    """One check's captured answer. Every failure is data in the entry, none escapes."""
    started = time.monotonic()
    messages = request["messages"]
    entry: dict[str, Any] = {
        "id": request["id"],
        "raw": "",
        "done_reason": None,
        "error": None,
        "prompt_tokens": None,
        "prompt_estimate": estimate_prompt_tokens(messages),
        "sent": False,
        "user_content": messages[-1]["content"],
    }
    if entry["prompt_estimate"] > MAX_PROMPT_TOKENS:
        # Refused before sending: scored as `oversized`, never silently truncated by the server.
        entry["prompt_tokens"] = entry["prompt_estimate"]
    else:
        entry["sent"] = True
        try:
            reply = http_json(
                args.base_url,
                "/api/chat",
                chat_payload(args.model, messages, args.seed, args.format),
                args.timeout,
            )
            entry.update(read_reply(reply))
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
            entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    entry["milliseconds"] = round((time.monotonic() - started) * 1000)
    return entry


def write_json(path: Path, record: Mapping[str, Any]) -> None:
    text = json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def model_is_loaded(ps: Mapping[str, Any], model: str) -> bool:
    loaded = {str(m.get("name", "")) for m in ps.get("models", [])}
    loaded |= {str(m.get("model", "")) for m in ps.get("models", [])}
    return model in loaded or f"{model}:latest" in loaded


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    ds = load_dataset_module()
    # Requests first, from source windows only. The labels file is opened further down.
    try:
        requests = ds.load_check_requests(args.data, args.shots)
    except ds.ShotCountError as exc:
        sys.stderr.write(f"evaluate.py: error: {exc}\n")
        raise SystemExit(2) from exc
    version = http_json(args.base_url, "/api/version", None, args.timeout).get("version", "unknown")
    if not args.allow_warm and model_is_loaded(
        http_json(args.base_url, "/api/ps", None, args.timeout), args.model
    ):
        raise SystemExit(
            f"{args.model} is already loaded: restart Ollama (or unload it) and run again"
        )
    meta = {
        "label": args.label,
        "model": args.model,
        "shots": args.shots,
        "format": args.format,
        "seed": args.seed,
        "ollama_version": version,
        "started_at": datetime.now(UTC).isoformat(),
        "confirm_restarted": True,
        "warm_check_skipped": args.allow_warm,
        "dataset_files": ds.read_manifest(args.data)["files"],  # recorded hashes, no file read
        "request_sha256": ds.sha256_hex(ds.serialize_requests(requests)),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    captured: list[dict[str, Any]] = []
    for request in requests:
        captured.append(query_model(args, request))
        # Rewritten after every answer so a late crash keeps what was captured (no labels in it).
        write_json(args.out / "captured.json", {"meta": meta, "captured": captured})
    # Only now are the expected fields read.
    labels = ds.load_check_labels(args.data)
    cases: list[dict[str, Any]] = []
    for entry in captured:
        label = labels[entry["id"]]
        result = score_case(
            label,
            entry["raw"],
            entry["user_content"],
            done_reason=entry["done_reason"],
            prompt_tokens=entry["prompt_tokens"],
            error=entry["error"],
        )
        parsed, _ = validate_output(entry["raw"])
        cases.append({**entry, "label": label, "result": result, "output": parsed})
    summary = summarize(cases, [c["label"] for c in cases])
    write_json(args.out / "results.json", {"meta": meta, "summary": summary, "cases": cases})
    table = render_table(meta, cases, summary)
    (args.out / "results.md").write_text(table, encoding="utf-8", newline="\n")
    sys.stdout.write(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
