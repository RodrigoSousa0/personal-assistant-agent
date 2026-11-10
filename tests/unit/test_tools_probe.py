"""D4.17b: `pa probe tools`, the offline parts (AD-30 section 7).

The probe measures, with the real model on the laptop, whether tool calling works on Ollama's
OpenAI-compatible route compared with the native one, whether `reasoning_effort: "none"` turns
thinking off and whether `parallel_tool_calls: false` is honoured. Nothing here calls a model: a
fake transport plays Ollama, so the request bodies, the scoring and the findings are tested."""

from __future__ import annotations

import json
from typing import Any

import httpx

from pa.app import PROBES, build_parser
from pa.ops.config import Settings
from pa.ops.probes import score_tool_reply, tools_probe


def v1_reply(calls: int, *, text_call: bool = False, reasoning: str = "") -> dict[str, Any]:
    tool_calls = [
        {
            "id": f"call_{n}",
            "type": "function",
            "function": {"name": "calendar_read", "arguments": json.dumps({"day": "2026-10-30"})},
        }
        for n in range(calls)
    ]
    message: dict[str, Any] = {
        "role": "assistant",
        "content": '<tool_call>{"name": "calendar_read"}</tool_call>' if text_call else "",
        "tool_calls": tool_calls,
    }
    if reasoning:
        message["reasoning"] = reasoning
    return {"choices": [{"message": message}], "usage": {"completion_tokens": 20}}


def native_reply(calls: int) -> dict[str, Any]:
    return {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "calendar_read", "arguments": {"day": "2026-10-30"}}}
                for _ in range(calls)
            ],
        },
        "eval_count": 18,
    }


def test_a_structured_call_on_either_route_is_scored_the_same() -> None:
    assert score_tool_reply("v1", v1_reply(1))["valid_calls"] == 1
    assert score_tool_reply("native", native_reply(1))["valid_calls"] == 1
    assert score_tool_reply("v1", v1_reply(2))["tool_calls"] == 2


def test_a_call_written_as_text_and_a_cut_off_call_are_not_structured_calls() -> None:
    scored = score_tool_reply("v1", v1_reply(0, text_call=True))
    assert scored["as_text"] is True and scored["valid_calls"] == 0
    broken = v1_reply(1)
    broken["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"day": "2026'
    assert score_tool_reply("v1", broken)["valid_calls"] == 0
    wrong = v1_reply(1)
    wrong["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = "delete_everything"
    assert score_tool_reply("v1", wrong)["valid_calls"] == 0


def test_thinking_text_is_counted_not_stored() -> None:
    scored = score_tool_reply("v1", v1_reply(1, reasoning="hmm " * 10))
    assert scored["thinking_chars"] == 40 and "hmm" not in json.dumps(scored)


class FakeOllama:
    """Answers like a model on which every claim holds: `/v1` and native both call the tool,
    `reasoning_effort: none` removes the reasoning, and `parallel_tool_calls: false` limits the
    reply to one call."""

    def __init__(self, *, parallel_honoured: bool = True) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.parallel_honoured = parallel_honoured

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if request.url.path == "/api/chat":
            return httpx.Response(200, json=native_reply(1))
        asks_two = "also" in body["messages"][1]["content"]
        calls = 2 if asks_two and body.get("parallel_tool_calls", True) else 1
        if asks_two and body.get("parallel_tool_calls") is False and not self.parallel_honoured:
            calls = 2
        reasoning = "" if body.get("reasoning_effort") == "none" else "thinking about it"
        return httpx.Response(200, json=v1_reply(calls, reasoning=reasoning))


def run_probe(fake: FakeOllama, runs: int = 2) -> dict[str, Any]:
    with httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(fake)) as c:
        return tools_probe(c, Settings(_env_file=None), runs=runs)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def test_the_probe_sends_each_arm_with_the_setting_it_is_named_for() -> None:
    fake = FakeOllama()
    run_probe(fake)
    v1 = [b for path, b in fake.requests if path == "/v1/chat/completions"]
    native = [b for path, b in fake.requests if path == "/api/chat"]
    assert len(v1) == 8 and len(native) == 2
    assert sum(b.get("reasoning_effort") == "none" for b in v1) == 6
    assert sum("reasoning_effort" not in b for b in v1) == 2
    assert sum(b.get("parallel_tool_calls") is False for b in v1) == 2
    assert sum(b.get("parallel_tool_calls") is True for b in v1) == 2
    assert all(b["think"] is False for b in native)
    assert all(b["tools"][0]["function"]["name"] == "calendar_read" for _, b in fake.requests)


def test_the_findings_say_what_holds() -> None:
    report = run_probe(FakeOllama())
    findings = report["findings"]
    assert findings["reasoning_effort_none_turns_thinking_off"] is True
    assert findings["parallel_tool_calls_false_is_honoured"] is True
    assert findings["parallel_tool_calls_true_can_make_two"] is True
    assert findings["v1_structured_rate"] == "2/2" and findings["native_structured_rate"] == "2/2"
    assert report["probe"] == "tools" and report["inputs"] == "synthetic"


def test_a_server_that_ignores_parallel_false_is_reported() -> None:
    report = run_probe(FakeOllama(parallel_honoured=False))
    assert report["findings"]["parallel_tool_calls_false_is_honoured"] is False


def test_a_server_that_is_down_gives_errors_and_no_claim() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "x"})

    with httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(down)) as c:
        report = tools_probe(c, Settings(_env_file=None), runs=1)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    assert report["summary"]["v1_effort_none"]["errors"] == 1
    assert report["findings"]["reasoning_effort_none_turns_thinking_off"] is None
    assert report["findings"]["parallel_tool_calls_false_is_honoured"] is None


def test_the_report_holds_counts_only() -> None:
    text = json.dumps(run_probe(FakeOllama()))
    assert "2026-10-30" not in text and "calendar assistant" not in text


def test_the_probe_is_a_cli_choice() -> None:
    assert "tools" in PROBES
    args = build_parser().parse_args(["probe", "tools", "--runs", "2"])
    assert args.name == "tools" and args.runs == 2
