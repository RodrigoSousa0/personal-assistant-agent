"""The dense lane against the real `nomic-embed-text` on the local Ollama. Not run in CI.

Run by the integration owner, one GPU job at a time, with the embedding model pulled:

    ollama pull nomic-embed-text
    uv run pytest -m local_model tests/local/test_dense_local.py -s

It indexes the synthetic evaluation corpus, embeds it with the real model, and prints recall@5,
precision@5 and MRR for the `lexical` and `hybrid` profiles, overall, per corpus and per query
kind. Set `PA_EVAL_OUT` to a directory outside the repository to also keep the Ragas JSON lines.
The assertions check that the pipeline ran (the model answered, every chunk got a vector, nothing
was degraded, the exact-ID pins held); they make no claim that hybrid beats lexical, because that
number is what this run is for. Synthetic data only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from pa.core.results import PaError
from pa.db.store import open_store
from pa.evaluation.retrieval_eval import (
    QueryKind,
    cosine_calibration,
    run_synthetic_evaluation,
    synthetic_documents,
    synthetic_queries,
    write_ragas_jsonl,
)
from pa.memory.dense import OllamaEmbedder
from pa.ops.config import Settings

pytestmark = pytest.mark.local_model


def test_real_embedder_recall_for_both_profiles(tmp_path: Path) -> None:
    settings = Settings()
    embedder = OllamaEmbedder(
        settings.ollama_url,
        settings.embedding_model,
        query_timeout_s=settings.embed_query_timeout_s,
    )
    try:
        identity = embedder.identity()
    except PaError as exc:
        pytest.fail(f"{settings.embedding_model} is not available on {settings.ollama_url}: {exc}")
    assert identity.dimension > 0 and identity.digest

    with open_store(tmp_path / "eval.db") as store:
        run = run_synthetic_evaluation(store, embedder, min_cosine=settings.dense_min_cosine)
        with store.db.reader() as conn:
            chunks = conn.execute("SELECT count(*) FROM retrieval_chunks").fetchone()[0]
            vectors = conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0]
            generations = conn.execute(
                "SELECT model, model_digest, dimension, prefix_scheme, state "
                "FROM vector_generations"
            ).fetchall()
    calibration = cosine_calibration(embedder)
    embedder.close()

    out = os.environ.get("PA_EVAL_OUT")
    exported = write_ragas_jsonl(
        Path(out) / "retrieval-ragas.jsonl" if out else tmp_path / "r.jsonl", run.reports
    )
    sys.stdout.write(
        f"\nembedder {identity.model} {identity.digest[:19]} dim={identity.dimension} "
        f"scheme={identity.prefix_scheme}; {chunks} chunks, {vectors} vectors; "
        f"{exported} export lines\n{run.lexical.summary()}\n{run.hybrid.summary()}\n"
        "cosine calibration (bare text; the index also embeds a header):\n"
        + "".join(f"  {name:<18} {value:.3f}\n" for name, value in calibration.items())
        + f"PA_DENSE_MIN_COSINE is {settings.dense_min_cosine}. Calibration: choose a value"
        " between irrelevant_p95 and relevant_p10, then re-run to see recall@5 at that floor;"
        " the 0.2 default was set without the real embedder.\n"
    )

    assert chunks == len(synthetic_documents()) == vectors
    assert [tuple(g) for g in generations] == [
        (identity.model, identity.digest, identity.dimension, identity.prefix_scheme, "complete")
    ]
    assert run.lexical.overall.queries == run.hybrid.overall.queries == len(synthetic_queries())
    # A named identifier is pinned whatever the model thinks of the text.
    assert run.hybrid.subset(QueryKind.EXACT_ID).recall == 1.0
    assert 0.0 <= run.lexical.overall.recall <= 1.0
    assert 0.0 <= run.hybrid.overall.recall <= 1.0
