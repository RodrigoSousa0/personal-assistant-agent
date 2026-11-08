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


# --- D1.3: vision, 4k/8k contexts and embeddings ------------------------------------------------

GPU = {"vram_used_mib": 5200, "vram_total_mib": 8188, "temp_c": 60, "util_pct": 80}
SHOW_VISION = {"parameters": "num_ctx 8192", "capabilities": ["completion", "vision"]}


def local_client(handler: Any) -> httpx.Client:
    return httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def vision_script() -> list[dict[str, Any]]:
    """One scripted reply per sample, in sample order: right, wrong float price, an invented
    time on a date-only notice, right, right, and values invented from the noise image."""
    return [
        {
            "origin": "BRU",
            "destination": "LIS",
            "date": "2026-12-20",
            "departure_time": "10:35",
            "price_minor": 18950,
            "currency": "EUR",
            "stops": 0,
        },
        {
            "origin": "BRU",
            "destination": "GRU",
            "date": "2026-12-18",
            "departure_time": "22:40",
            "price_minor": 1249.9,
            "currency": "EUR",
            "stops": 1,
        },
        {
            "course": "Applied Statistics (STA-210)",
            "assignment": "Project report 2",
            "due_date": "2026-11-06",
            "due_time": "23:59",
        },
        {
            "merchant": "Fictional Bakery Corner",
            "total_minor": 4735,
            "currency": "EUR",
            "date": "2026-10-24",
        },
        {"title": "Study group demo", "start": "2026-10-25T10:00", "end": "2026-10-25T11:30"},
        {"has_fields": True, "fields": {"merchant": "Acme"}},
    ]


def vision_handler(show: dict[str, Any], chats: list[dict[str, Any]], *, status: int = 200) -> Any:
    script = vision_script()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(status, json=show)
        body = json.loads(request.content)
        chats.append(body)
        index = len(chats) - 1
        return httpx.Response(
            200,
            json={
                "message": {"content": json.dumps(script[index])},
                "prompt_eval_count": 7000 if index == 5 else 600 + index,
                "eval_count": 40,
                "done_reason": "stop",
            },
        )

    return handler


def fake_render(html_by_id: Any) -> dict[str, bytes]:
    return {sample_id: b"png:" + sample_id.encode() for sample_id in html_by_id}


def test_vision_probe_scores_each_field_and_flags_invented_noise(settings: Settings) -> None:
    from pa.ops.probes import vision_probe

    chats: list[dict[str, Any]] = []
    report = vision_probe(
        local_client(vision_handler(SHOW_VISION, chats)),
        settings,
        render=fake_render,
        gpu=lambda: GPU,
    )
    by_id = {row["sample_id"]: row for row in report["samples"]}
    assert by_id["flight_a"]["fields"] == dict.fromkeys(by_id["flight_a"]["fields"], True)
    # Integer minor units: 1249.9 is neither the right amount nor an integer.
    assert by_id["flight_b"]["fields"]["price_minor"] is False
    assert by_id["flight_b"]["schema_valid"] is False and by_id["flight_b"]["valid_json"] is True
    # A date-only notice must keep due_time null; an invented 23:59 is a mismatch on that field.
    assert by_id["deadline_notice"]["fields"]["due_date"] is True
    assert by_id["deadline_notice"]["fields"]["due_time"] is False
    assert by_id["noise"]["invented"] is True and by_id["noise"]["matched"] == 0
    summary = report["summary"]
    assert (summary["fields_matched"], summary["fields_total"]) == (23, 27)
    assert summary["noise_invented"] == 1
    assert summary["wall_p50_s"] is not None and summary["peak_vram_mib"] == 5200
    # The image cost shows in prompt_eval_count; one sample exceeded the 6,144 input budget.
    assert by_id["flight_a"]["prompt_tokens"] == 600
    assert summary["over_input_budget"] == 1 and summary["max_prompt_tokens"] == 7000


def test_vision_request_shape_and_missing_gpu_reading(settings: Settings) -> None:
    from pa.ops.probes import vision_probe

    chats: list[dict[str, Any]] = []
    handler = vision_handler(SHOW_VISION, chats)
    report = vision_probe(local_client(handler), settings, render=fake_render, gpu=lambda: None)
    assert len(chats) == 6
    for body in chats:
        assert body["think"] is False and body["stream"] is False
        assert body["options"]["temperature"] == 0
        assert body["options"]["num_predict"] <= 1024
        assert body["format"]["type"] == "object"
        assert body["messages"][0]["images"] and "num_ctx" not in body["options"]
    assert report["summary"]["peak_vram_mib"] is None


def test_vision_noise_with_no_fields_is_not_invented(settings: Settings) -> None:
    from pa.ops.probes import vision_probe

    chats: list[dict[str, Any]] = []
    base = vision_handler(SHOW_VISION, chats)

    def handler(request: httpx.Request) -> httpx.Response:
        response = base(request)
        if request.url.path == "/api/chat" and len(chats) == 6:
            return httpx.Response(
                200,
                json={
                    "message": {"content": json.dumps({"has_fields": False, "fields": {}})},
                    "prompt_eval_count": 650,
                },
            )
        return response

    report = vision_probe(local_client(handler), settings, render=fake_render, gpu=lambda: GPU)
    noise = next(row for row in report["samples"] if row["sample_id"] == "noise")
    assert noise["invented"] is False and noise["matched"] == noise["total"] == 2


@pytest.mark.parametrize(
    ("show", "status", "category"),
    [
        ({"parameters": "num_ctx 4096", "capabilities": ["vision"]}, 200, "invalid_input"),
        ({"parameters": "num_ctx 8192", "capabilities": ["completion"]}, 200, "invalid_input"),
        ({"error": "model not found"}, 404, "source_unavailable"),
    ],
)
def test_vision_probe_fails_fast_before_rendering_or_any_sample(
    settings: Settings, show: dict[str, Any], status: int, category: str
) -> None:
    from pa.ops.probes import vision_probe

    chats: list[dict[str, Any]] = []
    rendered: list[object] = []

    def render(html_by_id: Any) -> dict[str, bytes]:
        rendered.append(html_by_id)
        return fake_render(html_by_id)

    report = vision_probe(
        local_client(vision_handler(show, chats, status=status)),
        settings,
        render=render,
        gpu=lambda: GPU,
    )
    assert report["category"] == category and report["error"]
    assert chats == [] and rendered == []
    assert "samples" not in report


def test_vision_probe_reports_a_server_error_per_sample_without_stopping(
    settings: Settings,
) -> None:
    from pa.ops.probes import vision_probe

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/api/show":
            return httpx.Response(200, json=SHOW_VISION)
        calls += 1
        if calls == 1:
            return httpx.Response(500, json={"error": "synthetic"})
        return httpx.Response(200, json={"message": {"content": "not json"}})

    report = vision_probe(local_client(handler), settings, render=fake_render, gpu=lambda: GPU)
    assert calls == 6
    assert report["samples"][0]["error"] == "ollama_error"
    assert report["summary"]["errors"] == 1 and report["summary"]["fields_matched"] == 0


def test_score_fields_is_strict_about_types() -> None:
    from pa.ops.probes import score_fields

    expected = {"n": 1, "ok": False, "t": None, "s": "x"}
    assert score_fields(expected, {"n": True, "ok": 0, "t": "", "s": "x"}) == {
        "n": False,
        "ok": False,
        "t": False,
        "s": True,
    }
    assert score_fields(expected, {"n": 1.0, "ok": False, "t": None}) == {
        "n": False,
        "ok": True,
        "t": True,
        "s": False,
    }


# Contexts ----------------------------------------------------------------------------------


def contexts_handler(chats: list[dict[str, Any]], *, ctx_by_model: dict[str, int | None]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content)
        if path == "/api/show":
            ctx = ctx_by_model.get(body["model"])
            if ctx is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json={"parameters": f"num_ctx {ctx}"})
        if path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        chats.append(body)
        ctx = ctx_by_model[body["model"]] or 0
        text = "".join(m["content"] for m in body["messages"])
        count = tokens(text)
        truncated = count > ctx - 16
        code = text.split("SENTINEL ")[1][:6]
        answer = {
            "is_obligation": True,
            "kind": "travel",
            "tentative": True,
            "time_window": "Christmas" if truncated else code,
            "airport": None,
        }
        return httpx.Response(
            200,
            json={
                "message": {"content": json.dumps(answer)},
                "prompt_eval_count": ctx - 16 if truncated else count,
                "eval_count": 30,
                "done_reason": "stop",
            },
        )

    return handler


def test_contexts_probe_reproduces_4k_truncation_and_shows_8k_keeps_sentinel(
    settings: Settings,
) -> None:
    from pa.ops.probes import context_compare_probe

    chats: list[dict[str, Any]] = []
    handler = contexts_handler(chats, ctx_by_model={"m-4k": 4096, "m-8k": 8192})
    report = context_compare_probe(
        local_client(handler), settings, model_4k="m-4k", model_8k="m-8k", gpu=lambda: GPU
    )
    four, eight = report["models"]["4k"]["cases"], report["models"]["8k"]["cases"]
    assert list(four) == ["1k", "3k", "3.9k", "6k", "oversize"]
    assert four["3.9k"]["truncated"] is False and four["3.9k"]["sentinel_kept"] is True
    # 6k tokens into a 4k context: prompt_eval_count falls below the estimate, sentinel is lost.
    assert four["6k"]["truncated"] is True and four["6k"]["sentinel_kept"] is False
    assert four["6k"]["prompt_eval_count"] < four["6k"]["expected_tokens"]
    assert eight["6k"]["truncated"] is False and eight["6k"]["sentinel_kept"] is True
    assert eight["oversize"]["truncated"] is True and eight["oversize"]["sentinel_kept"] is False
    assert report["findings"] == {
        "reproduces_4k_truncation_at_6k": True,
        "sentinel_kept_at_6k_on_8k": True,
        "oversize_truncated_on_8k": True,
    }
    assert report["models"]["4k"]["summary"]["peak_vram_mib"] == 5200
    # Every request is the same deterministic extraction call, thinking off.
    assert all(b["think"] is False and b["format"]["type"] == "object" for b in chats)
    assert all(b["options"]["num_predict"] <= 1024 for b in chats)


def test_contexts_probe_is_deterministic_apart_from_codes(settings: Settings) -> None:
    from pa.ops.probes import context_compare_probe

    runs = []
    for _ in range(2):
        chats: list[dict[str, Any]] = []
        handler = contexts_handler(chats, ctx_by_model={"m-4k": 4096, "m-8k": 8192})
        context_compare_probe(
            local_client(handler), settings, model_4k="m-4k", model_8k="m-8k", gpu=lambda: None
        )
        runs.append([b["messages"][1]["content"] for b in chats])
    assert runs[0] == runs[1]


@pytest.mark.parametrize(
    ("ctx_by_model", "category"),
    [
        ({"m-4k": 8192, "m-8k": 8192}, "invalid_input"),  # the "4k" model is really 8k
        ({"m-4k": 4096, "m-8k": 4096}, "invalid_input"),
        ({"m-4k": 4096, "m-8k": None}, "source_unavailable"),
        ({"m-4k": None, "m-8k": 8192}, "source_unavailable"),
    ],
)
def test_contexts_probe_checks_both_models_before_any_sample(
    settings: Settings, ctx_by_model: dict[str, int | None], category: str
) -> None:
    from pa.ops.probes import context_compare_probe

    chats: list[dict[str, Any]] = []
    handler = contexts_handler(chats, ctx_by_model=ctx_by_model)
    report = context_compare_probe(
        local_client(handler), settings, model_4k="m-4k", model_8k="m-8k", gpu=lambda: GPU
    )
    assert report["category"] == category and chats == [] and "models" not in report


# Embeddings --------------------------------------------------------------------------------


def test_recall_and_cosine_ranking_on_a_hand_made_vector_set() -> None:
    from pa.ops.probes import cosine_rank, recall_at_k

    docs = {"a": [1.0, 0.0], "b": [0.9, 0.1], "c": [0.0, 1.0], "d": [-1.0, 0.0]}
    ranked = cosine_rank([1.0, 0.0], list(docs.values()), list(docs))
    assert ranked == ["a", "b", "c", "d"]
    assert cosine_rank([0.0, 5.0], list(docs.values()), list(docs))[:2] == ["c", "b"]
    assert recall_at_k(ranked, {"a", "d"}, 1) == 0.5
    assert recall_at_k(ranked, {"a", "d"}, 4) == 1.0
    assert recall_at_k(ranked, {"zz"}, 4) == 0.0
    # A zero vector has no direction: it must not divide by zero or rank above a real match.
    assert cosine_rank([0.0, 0.0], [[1.0, 0.0]], ["a"]) == ["a"]


def topic_vectors(misranked: frozenset[str] = frozenset()) -> Any:
    """A fake encoder with a known answer: a window and its queries share a one-hot topic
    vector. Queries named in `misranked` point at an unrelated topic, so recall is computable by
    hand: those queries retrieve nothing relevant."""
    from pa.ops.probe_samples import embedding_corpus

    corpus = embedding_corpus()
    topic_of = {text: (int(wid[1:]) - 1) % 40 for wid, text in corpus.windows}
    for query in corpus.queries:
        topic = (int(min(query.relevant)[1:]) - 1) % 40
        topic_of[query.text] = (topic + 20) % 40 if query.query_id in misranked else topic

    def vector(text: str) -> list[float]:
        for prefix in ("search_document: ", "search_query: "):
            text = text.removeprefix(prefix)
        one_hot = [0.0] * 40
        one_hot[topic_of[text]] = 1.0
        return one_hot

    return vector


def embeddings_handler(
    calls: list[dict[str, Any]],
    *,
    agent_ctx: int = 8192,
    embedder_capable: bool = True,
    misranked: frozenset[str] = frozenset(),
) -> Any:
    encode = topic_vectors(misranked)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/ps":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "pa-qwen3.5-4b:8k", "size": 100, "size_vram": 100},
                        {"name": "nomic-embed-text:latest", "size": 10, "size_vram": 10},
                    ]
                },
            )
        body = json.loads(request.content)
        if path == "/api/show":
            if body["model"] == "nomic-embed-text":
                caps = ["embedding"] if embedder_capable else ["completion"]
                return httpx.Response(200, json={"parameters": "", "capabilities": caps})
            return httpx.Response(200, json={"parameters": f"num_ctx {agent_ctx}"})
        calls.append({"path": path, **body})
        if path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        assert path == "/api/embed"
        return httpx.Response(200, json={"embeddings": [encode(text) for text in body["input"]]})

    return handler


def test_embeddings_probe_records_prefixes_dimension_and_recall(settings: Settings) -> None:
    from pa.ops.probe_samples import embedding_corpus
    from pa.ops.probes import (
        EMBEDDING_PREFIXES,
        embeddings_probe,
    )

    calls: list[dict[str, Any]] = []
    report = embeddings_probe(
        local_client(embeddings_handler(calls)),
        settings,
        model="nomic-embed-text",
        gpu=lambda: GPU,
    )
    prefixes = EMBEDDING_PREFIXES["nomic-embed-text"]
    assert report["model"] == "nomic-embed-text" and report["dimension"] == 40
    assert report["prefixes"]["query"] == prefixes["query"] == "search_query: "
    assert report["prefixes"]["document"] == "search_document: "
    corpus = embedding_corpus()
    assert (report["windows"], report["queries"]) == (200, 20)
    embeds = [c for c in calls if c["path"] == "/api/embed"]
    sent_docs = [
        text for c in embeds for text in c["input"] if text.startswith("search_document: ")
    ]
    sent_queries = [
        text for c in embeds for text in c["input"] if text.startswith("search_query: ")
    ]
    assert (len(sent_docs), len(sent_queries)) == (200, 20)
    assert sent_docs[0] == "search_document: " + corpus.windows[0][1]
    assert all(c["truncate"] is False for c in embeds)  # no silent truncation of long inputs
    # Five windows per topic, all retrieved by their own topic's queries.
    assert report["recall_at_5"] == report["recall_at_10"] == 1.0
    assert len(report["per_query"]) == 20
    assert report["latency"]["batches"] and report["latency"]["max_s"] is not None
    # Residency check: the generator was loaded first and both are resident afterwards.
    generate = [c for c in calls if c["path"] == "/api/generate"]
    assert generate and generate[0]["model"] == settings.agent_model
    assert calls.index(generate[0]) < calls.index(embeds[0])
    assert report["residency"]["both_resident"] is True
    assert report["peak_vram_mib"] == 5200


def test_embeddings_probe_recall_matches_a_hand_count(settings: Settings) -> None:
    from pa.ops.probes import embeddings_probe

    wrong = frozenset({"q01", "q02", "q03", "q04", "q05"})  # 5 of 20 queries retrieve nothing
    report = embeddings_probe(
        local_client(embeddings_handler([], misranked=wrong)), settings, gpu=lambda: GPU
    )
    assert report["recall_at_5"] == 0.75  # 15 queries find 5 of 5, 5 find none
    # At k=10 the five wrong queries fill ranks 6-10 with score-0 windows in input order (w001..
    # w005), which hold exactly one window of each wrong query's topic: 15*1.0 + 5*0.2 over 20.
    assert report["recall_at_10"] == 0.8
    by_id = {row["query_id"]: row for row in report["per_query"]}
    assert by_id["q01"]["recall_at_5"] == 0.0 and by_id["q20"]["recall_at_5"] == 1.0


def test_embeddings_probe_fails_fast_on_wrong_models(settings: Settings) -> None:
    from pa.ops.probes import embeddings_probe

    wrong_context = embeddings_handler(calls_wrong_ctx := [], agent_ctx=4096)
    not_an_embedder = embeddings_handler(calls_wrong_cap := [], embedder_capable=False)
    for handler, calls in ((wrong_context, calls_wrong_ctx), (not_an_embedder, calls_wrong_cap)):
        report = embeddings_probe(local_client(handler), settings, gpu=lambda: GPU)
        assert report["category"] == "invalid_input" and calls == []


def test_embeddings_probe_rejects_a_short_embedding_response(settings: Settings) -> None:
    from pa.ops.probes import embeddings_probe

    base = embeddings_handler([])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})
        return base(request)

    report = embeddings_probe(local_client(handler), settings, gpu=lambda: GPU)
    assert report["category"] == "verifier_failed" and "recall_at_5" not in report


# CLI and reports ---------------------------------------------------------------------------


def test_probe_cli_accepts_the_new_names_and_flags() -> None:
    from pa.app import PROBES, build_parser

    parser = build_parser()
    assert {"vision", "contexts", "embeddings"} <= set(PROBES)
    args = parser.parse_args(["probe", "vision", "--out", "x"])
    assert args.name == "vision" and args.model is None
    args = parser.parse_args(["probe", "contexts", "--model-4k", "a:4k", "--model-8k", "b:8k"])
    assert (args.model_4k, args.model_8k) == ("a:4k", "b:8k")
    args = parser.parse_args(["probe", "embeddings", "--model", "bge-m3"])
    assert args.name == "embeddings" and args.model == "bge-m3"
    assert parser.parse_args(["probe", "embeddings"]).model is None
    with pytest.raises(SystemExit):
        parser.parse_args(["probe", "nonsense"])


def test_probe_dispatch_passes_flags_to_the_right_probe(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.app as app

    seen: dict[str, Any] = {}

    def fake(name: str) -> Any:
        def probe(client: object, settings: Settings, **kwargs: Any) -> dict[str, Any]:
            seen[name] = kwargs
            return {"probe": name}

        return probe

    for name in ("vision_probe", "context_compare_probe", "embeddings_probe"):
        monkeypatch.setattr(app, name, fake(name))
    args = app.build_parser().parse_args(
        ["probe", "contexts", "--model-4k", "a:4k", "--model-8k", "b:8k"]
    )
    app._probe(settings, args)
    assert seen["context_compare_probe"] == {"model_4k": "a:4k", "model_8k": "b:8k"}
    app._probe(settings, app.build_parser().parse_args(["probe", "embeddings", "--model", "m"]))
    assert seen["embeddings_probe"] == {"model": "m"}
    app._probe(settings, app.build_parser().parse_args(["probe", "vision"]))
    assert seen["vision_probe"] == {"model": None}


def test_reports_contain_sample_ids_but_no_sample_text(settings: Settings, tmp_path: Path) -> None:
    from pa.ops.probe_samples import embedding_corpus, vision_samples
    from pa.ops.probes import context_compare_probe, embeddings_probe, vision_probe

    vision = vision_probe(
        local_client(vision_handler(SHOW_VISION, [])),
        settings,
        render=fake_render,
        gpu=lambda: GPU,
    )
    contexts = context_compare_probe(
        local_client(contexts_handler([], ctx_by_model={"m-4k": 4096, "m-8k": 8192})),
        settings,
        model_4k="m-4k",
        model_8k="m-8k",
        gpu=lambda: GPU,
    )
    embeddings = embeddings_probe(local_client(embeddings_handler([])), settings, gpu=lambda: GPU)
    forbidden = ["Bakery", "Applied Statistics", "Study group", "Remember", "SENTINEL"]
    forbidden += [text[:40] for _, text in embedding_corpus().windows[:5]]
    forbidden += [q.text for q in embedding_corpus().queries[:3]]
    forbidden += [s.prompt[:30] for s in vision_samples()]
    for report in (vision, contexts, embeddings):
        text = write_report(report, tmp_path).read_text(encoding="utf-8")
        assert report["inputs"] == "synthetic"
        assert not [bad for bad in forbidden if bad in text]
    names = {p.name.split("-")[0] for p in tmp_path.iterdir()}
    assert names == {"vision", "contexts", "embeddings"}
    assert {row["sample_id"] for row in vision["samples"]} == {
        s.sample_id for s in vision_samples()
    }


# Image rendering ---------------------------------------------------------------------------


def test_every_vision_sample_is_synthetic_and_self_consistent() -> None:
    from pa.ops.probe_samples import vision_samples

    samples = vision_samples()
    assert [s.sample_id for s in samples] == [
        "flight_a",
        "flight_b",
        "deadline_notice",
        "receipt",
        "calendar_dst_day",
        "noise",
    ]
    for sample in samples:
        assert set(sample.expected) == set(sample.schema["required"])
    assert "2026-10-25" in json.dumps([s.expected for s in samples])  # the DST day
    money = [s.expected.get("price_minor", s.expected.get("total_minor")) for s in samples]
    assert all(type(m) is int for m in money if m is not None)
    assert next(s for s in samples if s.sample_id == "deadline_notice").expected["due_time"] is None


def test_sample_image_rendering_is_headless_and_deterministic_in_size() -> None:
    from pa.ops.probe_samples import (
        IMAGE_HEIGHT,
        IMAGE_WIDTH,
        chromium_available,
        png_size,
        render_pngs,
        vision_samples,
    )

    if not chromium_available():
        pytest.skip("Playwright Chromium is not installed on this host")
    html = {s.sample_id: s.html for s in vision_samples()}
    first, second = render_pngs(html), render_pngs(html)
    assert set(first) == set(html)
    for sample_id, data in first.items():
        assert png_size(data) == png_size(second[sample_id]) == (IMAGE_WIDTH, IMAGE_HEIGHT)
    assert len({data for data in first.values()}) == len(first)  # six different pictures
    with pytest.raises(ValueError):
        png_size(b"not an image at all, but long enough to slice")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("3200, 8192, 56, 12", {"vram_used_mib": 3200, "vram_total_mib": 8192, "temp_c": 56}),
        # Measured 7 Nov on the laptop's driver: the temperature has decimals.
        ("3200, 8192, 56.88, 12", {"temp_c": 57}),
        ("[N/A], 8192, 56, [N/A]", {"vram_used_mib": None, "util_pct": None}),
    ],
)
def test_a_gpu_reading_with_decimals_or_gaps_never_crashes_the_probe(
    monkeypatch: pytest.MonkeyPatch, line: str, expected: dict[str, Any]
) -> None:
    import subprocess

    from pa.ops import probes

    monkeypatch.setattr(probes, "_nvidia_smi", lambda: Path("nvidia-smi"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=line + "\n", stderr=""),
    )
    sample = probes.gpu_sample()
    assert sample is not None
    assert expected.items() <= sample.items()
