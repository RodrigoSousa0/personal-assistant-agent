"""D4.4r: the first embedding call after the model went cold gets a longer timeout.

Ollama unloads the embedding model after `keep_alive` (5 minutes); the first query after that
loads it again (13.7 s in the embeddings probe) and used to hit the 5 s query timeout, so the
search degraded to lexical. `httpx.MockTransport` shows which timeout each call carried; no
Ollama call is made. Synthetic data only."""

from __future__ import annotations

import httpx
import pytest

from pa.core.results import PaError
from pa.memory.dense import OLLAMA_KEEP_ALIVE, OllamaEmbedder

QUERY_S, COLD_S = 5.0, 30.0


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def build(clock: Clock, seen: list[float], *, fail: bool = False) -> OllamaEmbedder:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "nomic-embed-text", "digest": "d"}]}
            )
        seen.append(request.extensions["timeout"]["read"])
        if fail:
            return httpx.Response(500)
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]]})

    return OllamaEmbedder(
        "http://127.0.0.1:11434",
        "nomic-embed-text",
        query_timeout_s=QUERY_S,
        cold_timeout_s=COLD_S,
        transport=httpx.MockTransport(handler),
        monotonic=clock,
    )


def test_the_first_query_is_cold_and_the_next_within_keep_alive_is_not() -> None:
    clock, seen = Clock(), []
    embedder = build(clock, seen)

    embedder.embed_query("a")
    clock.now += 60
    embedder.embed_query("b")

    assert seen == [COLD_S, QUERY_S]


def test_a_query_after_the_model_could_have_been_unloaded_is_cold_again() -> None:
    clock, seen = Clock(), []
    embedder = build(clock, seen)
    embedder.embed_query("a")

    clock.now += 5 * 60 + 1  # past OLLAMA_KEEP_ALIVE of "5m"
    embedder.embed_query("b")
    clock.now += 10
    embedder.embed_query("c")

    assert OLLAMA_KEEP_ALIVE == "5m"
    assert seen == [COLD_S, COLD_S, QUERY_S]


def test_a_failed_call_does_not_mark_the_model_warm() -> None:
    clock, seen = Clock(), []
    embedder = build(clock, seen, fail=True)
    for _ in range(2):
        with pytest.raises(PaError):
            embedder.embed_query("a")

    assert seen == [COLD_S, COLD_S]
