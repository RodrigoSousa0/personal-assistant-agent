"""D10 scripts: they compile and import without the training stack, refuse unsafe runs, and score
failures as failures. Nothing here trains, exports or calls a model: the heavy packages are not
installed in the root environment and the Ollama calls are replaced by in-process fakes.
"""

from __future__ import annotations

import ast
import http.client
import importlib.util
import json
import py_compile
import sys
import tomllib
import types
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
FINETUNE = ROOT / "finetune"
SCRIPTS = ("dataset.py", "train.py", "export.py", "evaluate.py")
HEAVY = (
    "torch",
    "transformers",
    "peft",
    "trl",
    "unsloth",
    "datasets",
    "bitsandbytes",
    "accelerate",
    "httpx",
)


def _load(name: str) -> ModuleType:
    path = FINETUNE / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"pa_finetune_{name}_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ds = _load("dataset")
train = _load("train")
export = _load("export")
evaluate = _load("evaluate")


# --- (6) compile and import without heavy packages -----------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
def test_script_compiles(script: str, tmp_path: Path) -> None:
    py_compile.compile(str(FINETUNE / script), cfile=str(tmp_path / "out.pyc"), doraise=True)


@pytest.mark.parametrize("script", SCRIPTS)
def test_module_level_imports_are_standard_library_only(script: str) -> None:
    tree = ast.parse((FINETUNE / script).read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    assert roots <= set(sys.stdlib_module_names), sorted(roots - set(sys.stdlib_module_names))


def test_dataset_module_uses_the_standard_library_everywhere() -> None:
    tree = ast.parse((FINETUNE / "dataset.py").read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):  # also imports hidden inside functions
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    assert roots <= set(sys.stdlib_module_names), sorted(roots - set(sys.stdlib_module_names))


def test_importing_the_scripts_does_not_pull_in_the_training_stack(tmp_path: Path) -> None:
    before = {name for name in HEAVY if name in sys.modules}
    for name in ("dataset", "train", "export", "evaluate"):
        _load(name)
    assert {name for name in HEAVY if name in sys.modules} == before


def test_finetune_is_its_own_project_outside_the_runtime_lock() -> None:
    project = tomllib.loads((FINETUNE / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["requires-python"] == ">=3.12,<3.13"
    assert project["project"]["dependencies"] == []
    extra = " ".join(project["project"]["optional-dependencies"]["train"])
    for package in ("torch", "transformers", "peft", "bitsandbytes"):
        assert package in extra
    # The GPU machine created finetune/uv.lock (27 Oct 2026): its own lock, torch from the CUDA
    # index, and nothing of it in the runtime lock (checked below).
    lock = FINETUNE / "uv.lock"
    if lock.exists():
        lock_text = lock.read_text(encoding="utf-8")
        assert 'name = "pa-finetune"' in lock_text
        assert "download.pytorch.org/whl/cu" in lock_text
    root_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "finetune" not in root_text
    root = tomllib.loads(root_text)
    declared = " ".join(root["project"]["dependencies"])
    for package in ("torch", "transformers", "peft", "bitsandbytes", "trl", "unsloth"):
        assert package not in declared
    assert "pa-finetune" not in (ROOT / "uv.lock").read_text(encoding="utf-8")


# --- evaluate.py: loopback only ---------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://LOCALHOST",
        "http://127.1.2.3:8080/path",
        "http://[::1]:11434",
    ],
)
def test_loopback_urls_are_accepted(url: str) -> None:
    assert evaluate.is_loopback_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "127.0.0.1:11434",  # no scheme
        "https://127.0.0.1:11434",  # Ollama does not serve TLS; keep the rule narrow
        "ftp://127.0.0.1",
        "http://example.com:11434",
        "http://localhost.example.com:11434",
        "http://127.0.0.1.example.com:11434",
        "http://127.0.0.1@example.com:11434",  # the host is example.com
        "http://user:pw@127.0.0.1:11434",  # pragma: allowlist secret (synthetic userinfo case)
        "http://0.0.0.0:11434",
        "http://192.168.1.20:11434",
        "http://10.0.0.5:11434",
        "http://[::ffff:8.8.8.8]:11434",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:abc",
        "http://",
    ],
)
def test_other_urls_are_refused(url: str) -> None:
    assert not evaluate.is_loopback_url(url)


def _eval_argv(tmp_path: Path, *extra: str, url: str = "http://127.0.0.1:11434") -> list[str]:
    return [
        "--data",
        str(tmp_path / "no-such-data"),
        "--out",
        str(tmp_path / "out"),
        "--model",
        "m:1",
        "--label",
        "tuned",
        "--base-url",
        url,
        *extra,
    ]


def test_a_non_loopback_url_exits_before_any_file_or_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a connection was attempted")

    monkeypatch.setattr(evaluate.http.client, "HTTPConnection", forbidden)
    argv = _eval_argv(tmp_path, "--confirm-restarted", url="http://example.com:11434")
    with pytest.raises(SystemExit) as caught:
        evaluate.main(argv)
    assert caught.value.code == 2  # argparse error, not a FileNotFoundError from the data dir
    assert "loopback" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_restart_confirmation_is_required(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as caught:
        evaluate.parse_args(_eval_argv(tmp_path))
    assert caught.value.code == 2
    args = evaluate.parse_args(_eval_argv(tmp_path, "--confirm-restarted"))
    assert (args.shots, args.format) == (0, "schema")


# --- evaluate.py: scoring ------------------------------------------------------------------------

USER = "EARLIER messages (context only):\n  (none)\nNEW messages:\n  contact 10:00: Vais na Páscoa?"
GOOD = {
    "kind": "travel",
    "commitment": "invited",
    "owner_must_act": True,
    "when_quote": "Páscoa",
    "destination_quote": None,
    "origin_airport_quote": None,
    "title": "Easter visit",
}


def _score(raw: str, label: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"done_reason": "stop", "prompt_tokens": 400}
    options.update(kwargs)
    return evaluate.score_case(label or GOOD, raw, USER, **options)


def test_a_correct_answer_scores_exact() -> None:
    result = _score(json.dumps(GOOD))
    assert result["status"] == "ok" and result["exact"] is True
    assert all(result["fields"].values()) and result["unsupported_quotes"] == 0


def test_a_wrong_field_is_not_exact_but_still_valid() -> None:
    result = _score(json.dumps({**GOOD, "commitment": "tentative", "title": "Anything"}))
    assert result["status"] == "ok" and result["exact"] is False
    assert result["fields"]["commitment"] is False and result["fields"]["kind"] is True


@pytest.mark.parametrize(
    ("raw", "status"),
    [
        ("not json at all", "invalid"),
        ("```json\n" + json.dumps(GOOD) + "\n```", "invalid"),  # no repair of fenced output
        (json.dumps({**GOOD, "extra": 1}), "invalid"),
        (json.dumps({k: v for k, v in GOOD.items() if k != "title"}), "invalid"),
        (json.dumps({**GOOD, "kind": "party"}), "invalid"),
        (json.dumps({**GOOD, "owner_must_act": "true"}), "invalid"),
        (json.dumps({**GOOD, "title": ""}), "invalid"),
        (json.dumps([GOOD]), "invalid"),
    ],
)
def test_invalid_output_is_a_failure_with_every_field_wrong(raw: str, status: str) -> None:
    result = _score(raw)
    assert result["status"] == status and result["exact"] is False
    assert not any(result["fields"].values())


def test_truncated_oversized_and_failed_requests_are_failures_even_if_the_text_is_perfect() -> None:
    perfect = json.dumps(GOOD)
    assert _score(perfect, done_reason="length")["status"] == "truncated"
    assert _score(perfect, done_reason=None)["status"] == "truncated"
    assert _score(perfect, prompt_tokens=evaluate.MAX_PROMPT_TOKENS + 1)["status"] == "oversized"
    errored = _score("", error="OSError: refused")
    assert errored["status"] == "error" and errored["exact"] is False


def test_a_quote_that_is_not_in_the_window_is_counted_as_unsupported() -> None:
    result = _score(json.dumps({**GOOD, "when_quote": "25 December"}))
    assert result["unsupported_quotes"] == 1
    assert result["fields"]["when_quote"] is False


def test_window_message_text_drops_labels_and_headings() -> None:
    assert evaluate.window_message_text(USER) == "Vais na Páscoa?"


def test_summary_keeps_failures_in_the_denominator_and_counts_invented_quotes() -> None:
    label_b = {**GOOD, "when_quote": None}
    outputs = [json.dumps(GOOD), json.dumps(GOOD), "oops", json.dumps(GOOD)]
    labels = [GOOD, label_b, GOOD, GOOD]
    reasons = ["stop", "stop", "stop", "length"]
    cases = []
    for raw, label, reason in zip(outputs, labels, reasons, strict=True):
        parsed, _ = evaluate.validate_output(raw)
        result = _score(raw, label, done_reason=reason)
        cases.append({"result": result, "output": parsed})
    summary = evaluate.summarize(cases, labels)
    assert summary["cases"] == 4
    assert (summary["exact"], summary["valid"], summary["invalid"], summary["truncated"]) == (
        1,
        2,
        1,
        1,
    )
    # label_b has three null quotes: the model kept two null and invented one ("Páscoa").
    assert summary["abstention"] == {
        "opportunities": 2 + 3 + 2 + 2,
        "correct": 2 + 2,
        "invented": 1,
    }


def test_output_schema_matches_the_application_contract() -> None:
    assert tuple(evaluate.OUTPUT_SCHEMA["properties"]) == ds.LABEL_FIELDS
    assert evaluate.OUTPUT_SCHEMA["required"] == list(ds.LABEL_FIELDS)
    assert evaluate.OUTPUT_SCHEMA["additionalProperties"] is False


def test_chat_payload_is_buffered_cold_deterministic_and_thinking_off() -> None:
    payload = evaluate.chat_payload("m:1", [{"role": "user", "content": "x"}], 5)
    assert payload["stream"] is False and payload["think"] is False
    assert payload["options"]["temperature"] == 0 and payload["options"]["num_ctx"] == 8192
    assert payload["format"] == evaluate.OUTPUT_SCHEMA
    assert "format" not in evaluate.chat_payload("m:1", [], 5, "none")


# --- evaluate.py: the whole run against an in-process fake server --------------------------------


class _FakeOllama:
    """Stands in for `evaluate.http_json`; answers from the labels of a dataset directory."""

    def __init__(
        self,
        data_dir: Path,
        *,
        loaded: bool = False,
        fail_on: str | None = None,
        faults: dict[str, BaseException] | None = None,
        bad_reply: dict[str, Any] | None = None,
    ) -> None:
        self.labels = ds.load_check_labels(data_dir)
        self.users = {
            row["messages"][-1]["content"]: row["id"]
            for row in ds.read_jsonl(data_dir / ds.CHECK_INPUTS_FILE)
        }
        self.loaded = loaded
        self.fail_on = fail_on
        self.faults = faults or {}
        self.bad_reply = bad_reply or {}
        self.events: list[str] = []
        self.payloads: list[dict[str, Any]] = []

    def __call__(
        self, base_url: str, path: str, payload: dict[str, Any] | None, timeout: float
    ) -> dict[str, Any]:
        assert evaluate.is_loopback_url(base_url)
        if path == "/api/version":
            return {"version": "0.0.fake"}
        if path == "/api/ps":
            return {"models": [{"name": "m:1", "model": "m:1"}] if self.loaded else []}
        assert path == "/api/chat" and payload is not None
        self.events.append("chat")
        self.payloads.append(payload)
        check_id = self.users[payload["messages"][-1]["content"]]
        if check_id == self.fail_on:
            raise OSError("connection reset")
        if check_id in self.faults:
            raise self.faults[check_id]
        if check_id in self.bad_reply:
            return self.bad_reply[check_id]
        return {
            "message": {"content": json.dumps(self.labels[check_id])},
            "done_reason": "length" if check_id == "check-002" else "stop",
            "prompt_eval_count": 450,
            "eval_count": 70,
        }


def _write_data(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    ds.write_dataset(ds.build_dataset(), data)
    return data


def test_a_full_run_scores_eight_cases_and_reads_labels_only_after_the_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _write_data(tmp_path)
    fake = _FakeOllama(data, fail_on="check-005")
    monkeypatch.setattr(evaluate, "http_json", fake)
    real_read_text = Path.read_text

    def spy(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == ds.CHECK_LABELS_FILE and "chat" in fake.events:
            fake.events.append("labels")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    out = tmp_path / "out"
    argv = ["--data", str(data), "--out", str(out), "--model", "m:1", "--label", "tuned"]
    assert evaluate.main([*argv, "--confirm-restarted", "--shots", "2"]) == 0
    record = json.loads((out / "results.json").read_text(encoding="utf-8"))
    summary = record["summary"]
    assert summary["cases"] == 8
    assert summary["truncated"] == 1 and summary["errors"] == 1  # both stay in the denominator
    assert summary["valid"] == 6 and summary["exact"] == 6
    assert {c["result"]["status"] for c in record["cases"]} == {"ok", "truncated", "error"}
    assert "labels" in fake.events and fake.events.index("labels") > len(fake.payloads) - 1
    assert fake.events.count("chat") == 8
    for payload in fake.payloads:
        assert payload["think"] is False and payload["stream"] is False
        assert [m["role"] for m in payload["messages"]] == [
            "system", "user", "assistant", "user", "assistant", "user",
        ]  # fmt: skip
        blob = json.dumps(payload)
        assert "check-" not in blob  # no id, family or label reaches the model
    assert record["meta"]["confirm_restarted"] is True and record["meta"]["shots"] == 2
    assert (out / "results.md").read_text(encoding="utf-8").startswith("# Evaluation `tuned`")


def test_requests_are_the_same_whatever_the_labels_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[list[str]] = []
    for name in ("a", "b"):
        data = tmp_path / name / "data"
        ds.write_dataset(ds.build_dataset(), data)
        if name == "b":  # same inputs, different (re-hashed) labels
            labels = ds.read_jsonl(data / ds.CHECK_LABELS_FILE)
            labels = [{"id": r["id"], "label": labels[0]["label"]} for r in labels]
            (data / ds.CHECK_LABELS_FILE).write_bytes(ds.serialize_jsonl(labels))
            manifest = json.loads((data / ds.MANIFEST_FILE).read_text(encoding="utf-8"))
            manifest["files"][ds.CHECK_LABELS_FILE] = ds.sha256_hex(
                (data / ds.CHECK_LABELS_FILE).read_bytes()
            )
            (data / ds.MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")
        fake = _FakeOllama(data)
        # The fake looks answers up by window text, so give it the original check windows.
        monkeypatch.setattr(evaluate, "http_json", fake)
        argv = ["--data", str(data), "--out", str(tmp_path / name / "out"), "--model", "m:1"]
        evaluate.main([*argv, "--label", "x", "--confirm-restarted"])
        sent.append([json.dumps(p, sort_keys=True) for p in fake.payloads])
    assert sent[0] == sent[1]


def test_a_model_that_is_already_loaded_is_refused_unless_waived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _write_data(tmp_path)
    fake = _FakeOllama(data, loaded=True)
    monkeypatch.setattr(evaluate, "http_json", fake)
    argv = ["--data", str(data), "--out", str(tmp_path / "out"), "--model", "m:1"]
    argv += ["--label", "tuned", "--confirm-restarted"]
    with pytest.raises(SystemExit, match="already loaded"):
        evaluate.main(argv)
    assert not fake.payloads  # refused before the first chat call
    assert evaluate.main([*argv, "--allow-warm"]) == 0
    assert len(fake.payloads) == 8


# --- train.py ------------------------------------------------------------------------------------


def test_training_refuses_without_the_stack_or_without_cuda_before_touching_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "run"
    argv = ["--data", str(tmp_path / "data"), "--out", str(out)]
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch -> ImportError
    with pytest.raises(SystemExit, match="training stack is not installed"):
        train.main(argv)
    cpu_only = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, "torch", cpu_only)
    with pytest.raises(SystemExit, match="CUDA is not available"):
        train.main(argv)
    assert not out.exists()


def test_the_step_plan_is_seeded_and_covers_every_window_twice() -> None:
    plan = train.plan_steps(20, 20, 2, seed=1)
    assert len(plan) == 20 and all(len(step) == 2 for step in plan)
    drawn = sorted(i for step in plan for i in step)
    assert drawn == sorted(list(range(20)) * 2)  # two epochs, no window skipped
    assert plan == train.plan_steps(20, 20, 2, seed=1)
    assert plan != train.plan_steps(20, 20, 2, seed=2)
    with pytest.raises(ValueError):
        train.plan_steps(0, 20, 2, seed=1)


def test_only_answer_tokens_carry_loss() -> None:
    assert train.mask_prompt_labels([1, 2, 3], [1, 2, 3, 7, 8]) == [-100, -100, -100, 7, 8]
    with pytest.raises(ValueError, match="strict prefix"):
        train.mask_prompt_labels([1, 2, 3], [1, 9, 3, 7])  # tokens merged across the boundary
    with pytest.raises(ValueError, match="strict prefix"):
        train.mask_prompt_labels([1, 2, 3], [1, 2, 3])  # no answer at all


class _CharTokenizer:
    eos_token = "!"

    def apply_chat_template(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        assert kwargs["add_generation_prompt"] is True and kwargs["enable_thinking"] is False
        return "".join(f"<{m['role']}>{m['content']}" for m in messages) + "<assistant>"

    def __call__(self, text: str, add_special_tokens: bool) -> dict[str, list[int]]:
        assert add_special_tokens is False
        return {"input_ids": [ord(c) for c in text]}


def test_training_examples_are_rendered_like_inference_with_the_end_token() -> None:
    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": '{"a":1}'},
    ]
    ids, labels = train.encode_example(_CharTokenizer(), messages)
    prompt = "<system>S<user>U<assistant>"
    assert "".join(chr(i) for i in ids) == prompt + '{"a":1}!'
    assert labels[: len(prompt)] == [-100] * len(prompt)
    assert "".join(chr(i) for i in labels[len(prompt) :]) == '{"a":1}!'


# --- export.py -----------------------------------------------------------------------------------

BASE_MODELFILE = '''# Modelfile generated by "ollama show"
FROM /models/blobs/sha256-0000
TEMPLATE """{{ if .System }}<|im_start|>system
{{ .System }}<|im_end|>
{{ end }}<|im_start|>assistant
"""
PARAMETER stop <|im_end|>
PARAMETER num_ctx 4096
PARAMETER temperature 0.7
RENDERER qwen-test
PARSER qwen-test
LICENSE """Apache License
PARAMETER stop <|should-not-be-copied|>
"""
'''


def test_only_the_prompt_rendering_part_of_the_base_modelfile_is_copied() -> None:
    kept = export.extract_template_lines(BASE_MODELFILE)
    assert kept.splitlines()[0].startswith('TEMPLATE """{{ if .System }}')
    assert "{{ end }}<|im_start|>assistant" in kept
    assert "PARAMETER stop <|im_end|>" in kept
    assert "RENDERER qwen-test" in kept and "PARSER qwen-test" in kept
    for dropped in ("FROM", "num_ctx", "temperature", "LICENSE", "should-not-be-copied"):
        assert dropped not in kept
    assert export.extract_template_lines('FROM x\nTEMPLATE """{{ .Prompt }}"""\n') == (
        'TEMPLATE """{{ .Prompt }}"""'
    )
    assert export.extract_template_lines("FROM x\nPARAMETER num_ctx 4096\n") == ""


def test_the_rendered_modelfile_serves_the_gguf_with_the_base_template_and_8k_context() -> None:
    template = (FINETUNE / "Modelfile.template").read_text(encoding="utf-8")
    kept = export.extract_template_lines(BASE_MODELFILE)
    rendered = export.render_modelfile(template, "./pa-triage-ft.gguf", kept)
    assert "@@" not in rendered
    assert "\nFROM ./pa-triage-ft.gguf\n" in rendered
    assert "PARAMETER num_ctx 8192" in rendered and kept in rendered
    runtime = (ROOT / "models" / "Modelfile").read_text(encoding="utf-8")
    assert "PARAMETER num_ctx 8192" in runtime  # the tuned model keeps the operational context
    with pytest.raises(ValueError, match="no TEMPLATE or RENDERER"):
        export.render_modelfile(template, "./x.gguf", "")
    with pytest.raises(ValueError, match="exactly once"):
        export.render_modelfile("FROM x\n", "./x.gguf", kept)
    with pytest.raises(ValueError, match="exactly once"):
        export.render_modelfile(template + export.GGUF_MARKER, "./x.gguf", kept)


# --- evaluate.py: review hardening -----------------------------------------------------------


def _run_argv(tmp_path: Path, data: Path, *extra: str) -> list[str]:
    argv = ["--data", str(data), "--out", str(tmp_path / "out"), "--model", "m:1"]
    return [*argv, "--label", "tuned", "--confirm-restarted", *extra]


@pytest.mark.parametrize(
    "reply",
    [
        [],
        "text",
        {},
        {"message": "oops"},
        {"message": None},
        {"message": {"content": None}},
        {"message": {"content": 5}},
        {"message": {"content": "{}"}, "done_reason": 3},
    ],
)
def test_a_malformed_reply_is_rejected_by_read_reply(reply: Any) -> None:
    with pytest.raises(ValueError):
        evaluate.read_reply(reply)


def test_read_reply_keeps_only_well_typed_fields() -> None:
    good = {
        "message": {"content": "{}", "thinking": "hmm"},
        "done_reason": "stop",
        "prompt_eval_count": True,  # a bool is not a token count
        "eval_count": 7,
    }
    assert evaluate.read_reply(good) == {
        "raw": "{}",
        "done_reason": "stop",
        "prompt_tokens": None,
        "output_tokens": 7,
        "thinking_returned": True,
    }


def test_transport_and_shape_failures_are_failed_checks_not_crashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _write_data(tmp_path)
    fake = _FakeOllama(
        data,
        faults={
            "check-001": http.client.RemoteDisconnected("closed"),
            "check-003": http.client.IncompleteRead(b"par", 10),
            "check-004": TimeoutError("slow"),
        },
        bad_reply={"check-005": {"message": "oops"}, "check-006": ["not", "an", "object"]},
    )
    monkeypatch.setattr(evaluate, "http_json", fake)
    assert evaluate.main(_run_argv(tmp_path, data)) == 0
    record = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))
    statuses = {c["id"]: c["result"]["status"] for c in record["cases"]}
    assert [statuses[f"check-00{n}"] for n in (1, 3, 4, 5, 6)] == ["error"] * 5
    assert record["summary"]["cases"] == 8 and record["summary"]["errors"] == 5
    assert record["summary"]["valid"] == 2 and record["summary"]["truncated"] == 1


class _Crash(Exception):
    pass


def test_a_late_crash_keeps_the_outputs_captured_so_far(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _write_data(tmp_path)
    monkeypatch.setattr(evaluate, "http_json", _FakeOllama(data, faults={"check-005": _Crash()}))
    with pytest.raises(_Crash):
        evaluate.main(_run_argv(tmp_path, data))
    kept = json.loads((tmp_path / "out" / "captured.json").read_text(encoding="utf-8"))
    assert [c["id"] for c in kept["captured"]] == [f"check-00{n}" for n in (1, 2, 3, 4)]
    assert all(c["raw"] or c["done_reason"] for c in kept["captured"])
    assert all("label" not in c for c in kept["captured"])  # no expected fields in the capture
    assert not (tmp_path / "out" / "results.json").exists()


def test_the_prompt_bound_is_checked_before_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = [{"content": "x" * 100}]
    assert evaluate.estimate_prompt_tokens(small) == 100 + 256
    assert evaluate.estimate_prompt_tokens([{"content": "é" * 10}]) == 20 + 256  # bytes, not chars
    data = _write_data(tmp_path)
    requests = ds.load_check_requests(data, 20)
    assert all(
        evaluate.estimate_prompt_tokens(r["messages"]) > evaluate.MAX_PROMPT_TOKENS
        for r in requests
    ), "20 shots must exceed the 6,144-token input budget for this test to mean anything"
    fake = _FakeOllama(data)
    monkeypatch.setattr(evaluate, "http_json", fake)
    assert evaluate.main(_run_argv(tmp_path, data, "--shots", "20")) == 0
    assert fake.payloads == []  # nothing was sent
    record = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))
    assert record["summary"]["oversized"] == 8 and record["summary"]["valid"] == 0
    assert all(c["sent"] is False for c in record["cases"])
    # A normal 3-shot request is under the bound and is sent.
    normal = ds.load_check_requests(data, 3)
    assert all(evaluate.estimate_prompt_tokens(r["messages"]) < 6144 for r in normal)


def test_more_shots_than_training_rows_is_refused_not_clipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _write_data(tmp_path)
    with pytest.raises(ds.ShotCountError, match="exceeds the 20 training rows"):
        ds.load_check_requests(data, 21)
    assert len(ds.load_check_requests(data, 20)) == 8  # the boundary itself is allowed
    fake = _FakeOllama(data)
    monkeypatch.setattr(evaluate, "http_json", fake)
    with pytest.raises(SystemExit) as caught:
        evaluate.main(_run_argv(tmp_path, data, "--shots", "21"))
    assert caught.value.code == 2
    assert "exceeds the 20 training rows" in capsys.readouterr().err
    assert fake.payloads == [] and not (tmp_path / "out").exists()


def test_result_files_use_lf_line_endings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _write_data(tmp_path)
    monkeypatch.setattr(evaluate, "http_json", _FakeOllama(data))
    evaluate.main(_run_argv(tmp_path, data))
    for name in ("results.json", "results.md", "captured.json"):
        assert b"\r" not in (tmp_path / "out" / name).read_bytes()


def test_export_needs_the_ollama_counterpart_of_the_trained_checkpoint() -> None:
    with pytest.raises(SystemExit) as caught:
        export.parse_args(["--run", "r", "--out", "o", "--llama-cpp", "l"])
    assert caught.value.code == 2  # no silent default that could pair the wrong base
