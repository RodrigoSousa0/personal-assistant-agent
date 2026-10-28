"""D3.14b item 5: `pa run` wires the hybrid retrieval profile and the supervisor builds its index.

`PA_RETRIEVAL_PROFILE=hybrid` gives `pa run` a `ChunkIndex` with a `DenseIndex` (floor from
`PA_DENSE_MIN_COSINE`); the lexical default builds nothing. The supervisor chunks what sync
published and embeds it in bounded passes, and a missing embedding model is a degraded health
line, never a failure. Fake embedder and `httpx.MockTransport` only: no Ollama call is made.
Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from pa.app import FIXTURE_OWNER, RuntimeSeams, _runtime_parts
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode
from pa.db.store import Store, open_store
from pa.memory.chunk_index import ChunkIndex
from pa.memory.dense import DenseIndex, Embedder, FakeEmbedder, OllamaEmbedder
from pa.ops.config import RetrievalProfile
from tests.integration.d6_support import OWNER, build_world, count
from tests.integration.telegram_support import memory_secrets
from tests.integration.test_run_prepares import Model, prepared_notices, query, settle, world
from tests.integration.test_run_supervisor import Rig, make_rig, running, settings_for

pytestmark = pytest.mark.anyio

HEALTH = "index_missing_personal"


def fixture_rig(tmp_path: Path, make_index: Callable[[Store, Rig], ChunkIndex | None]) -> Rig:
    """The D6 world's database (three eligible messages) under a supervisor with this index."""
    world = build_world(tmp_path)
    world.store.close()
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", start=world.clock.now())
    rig.parts.index = lambda store: make_index(store, rig)
    return rig


def hybrid(embedder: Embedder) -> Callable[[Store, Rig], ChunkIndex | None]:
    def build(store: Store, rig: Rig) -> ChunkIndex | None:
        dense = DenseIndex(store, embedder, clock=rig.vt.clock)
        return ChunkIndex(store, dense, embed_on_index=False)

    return build


def vector_counts(db: Path) -> tuple[int, int]:
    with open_store(db) as store:
        return count(store, "retrieval_chunks"), count(store, "chunk_vectors")


async def test_the_supervisor_chunks_and_embeds_what_sync_published(tmp_path: Path) -> None:
    rig = fixture_rig(tmp_path, hybrid(FakeEmbedder()))

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        lines = sup.health.status_lines()

    chunks, vectors = vector_counts(rig.db)
    assert chunks >= 3 and vectors == chunks  # every chunk of the three messages has a vector
    assert not any(HEALTH in line or "index" in line for line in lines), lines


async def test_without_the_embedding_model_everything_stays_lexical_and_is_marked_degraded(
    tmp_path: Path,
) -> None:
    embedder = FakeEmbedder()
    embedder.available = False  # a stopped Ollama, or `nomic-embed-text` never pulled
    rig = fixture_rig(tmp_path, hybrid(embedder))

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=5))
        lines = sup.health.status_lines()

    chunks, vectors = vector_counts(rig.db)
    assert chunks >= 3 and vectors == 0  # the lexical index is built; there are no vectors
    degraded = [line for line in lines if line.startswith(f"{HEALTH}:")]
    assert len(degraded) == 1 and "lexical only" in degraded[0] and "degraded" in degraded[0]
    assert not any("failing" in line for line in lines), lines  # a state, never an error


async def test_vectors_are_built_when_the_model_comes_back_and_the_note_goes(
    tmp_path: Path,
) -> None:
    embedder = FakeEmbedder()
    embedder.available = False
    rig = fixture_rig(tmp_path, hybrid(embedder))

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=2))
        assert any(line.startswith(f"{HEALTH}:") for line in sup.health.status_lines())
        embedder.available = True
        await rig.vt.run_for(timedelta(minutes=5))  # past the embedder's 60 s breaker
        lines = sup.health.status_lines()

    chunks, vectors = vector_counts(rig.db)
    assert vectors == chunks > 0
    assert not any(line.startswith(f"{HEALTH}:") for line in lines)


async def test_an_ollama_that_lacks_the_embedding_model_is_degraded_not_failing(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"models": [{"name": "pa-qwen3.5-4b:8k", "digest": "x"}]})

    embedder = OllamaEmbedder("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    rig = fixture_rig(tmp_path, hybrid(embedder))

    async with running(rig.supervisor(OWNER)) as sup:
        await rig.vt.run_for(timedelta(minutes=3))
        lines = sup.health.status_lines()

    assert calls and set(calls) == {"/api/tags"}  # it asked what is installed, and nothing else
    assert any(line.startswith(f"{HEALTH}: degraded, lexical only") for line in lines), lines
    assert not any("failing" in line for line in lines)
    embedder.close()


async def test_the_lexical_profile_builds_no_index_and_runs_no_index_pass(tmp_path: Path) -> None:
    world = build_world(tmp_path)
    world.store.close()
    settings = settings_for(tmp_path)  # the default profile is lexical
    parts, close = _runtime_parts(
        settings,
        OWNER,
        RuntimeSeams(secrets=memory_secrets(), clock=make_rig(tmp_path).vt.clock),
    )
    with open_store(tmp_path / "pa.db") as store:
        assert parts.index is not None and parts.index(store) is None
    await close()


async def test_the_real_wiring_builds_a_dense_index_with_the_configured_floor(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path)
    world.store.close()
    settings = settings_for(
        tmp_path, mode=RuntimeMode.FIXTURE, retrieval_profile="hybrid", dense_min_cosine=0.31
    )
    fake = FakeEmbedder()
    parts, close = _runtime_parts(
        settings,
        OwnerId(str(OWNER)),
        RuntimeSeams(
            secrets=memory_secrets(), clock=make_rig(tmp_path).vt.clock, embedder=lambda: fake
        ),
    )
    with open_store(tmp_path / "pa.db") as store:
        assert parts.index is not None
        index = parts.index(store)
        assert isinstance(index, ChunkIndex) and index.dense is not None
        assert index.dense.min_cosine == 0.31
        assert index.dense.embedder is fake
    await close()


# --- D4.13: the specialist's history follows the configured profile ----------------------------


async def test_pa_run_prepares_through_the_hybrid_profile_when_the_index_is_on(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    rig.settings = rig.settings.model_copy(update={"retrieval_profile": RetrievalProfile.HYBRID})
    rig.parts.index = lambda store: hybrid(FakeEmbedder())(store, rig)

    async with running(rig.supervisor(FIXTURE_OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))

    (prompt,) = scripted.prompts
    assert "'history_status'" in prompt  # hybrid always tells the specialist how the history came
    (row,) = query(rig.db, "SELECT output_json FROM specialist_runs")
    assert "retrieval hybrid" in str(row[0])


async def test_pa_run_without_the_index_keeps_the_lexical_specialist_payload(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())

    async with running(rig.supervisor(FIXTURE_OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))

    (prompt,) = scripted.prompts
    assert "history_status" not in prompt
    (row,) = query(rig.db, "SELECT output_json FROM specialist_runs")
    assert "retrieval" not in str(row[0])


async def test_an_index_under_the_lexical_setting_does_not_make_the_specialist_hybrid(
    tmp_path: Path,
) -> None:
    scripted = Model()
    rig, channel = await world(tmp_path, scripted.build())
    rig.parts.index = lambda store: hybrid(FakeEmbedder())(store, rig)  # settings stay lexical

    async with running(rig.supervisor(FIXTURE_OWNER)):
        await settle(rig, lambda: bool(prepared_notices(channel)))

    (prompt,) = scripted.prompts
    assert "history_status" not in prompt
