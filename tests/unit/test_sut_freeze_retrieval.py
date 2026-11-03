"""Review B, M6: the system-under-test freeze pins what D4.4 and D4.4r changed in retrieval.

The cold embedding timeout, the trigger-only AND fallback and the shown-source filter live in
code, so the freeze hashes the source of the modules that hold them next to the settings that
tune them and the embedder's identity. Changing any of them changes the freeze hash and the run
check names it."""

from __future__ import annotations

import pytest

from pa.evaluation import sut_freeze
from pa.evaluation.sut_freeze import SutFreeze, live_sut_freeze, sut_problems

MODEL = "pa-qwen3.5-4b:8k"
DIGEST = "sha256:" + "d" * 64
EMBED_DIGEST = "sha256:" + "e" * 64


def live(**changes: object) -> SutFreeze:
    fields: dict[str, object] = {
        "model_name": MODEL,
        "model_digest": DIGEST,
        "retrieval_profile": "hybrid",
        "embedder_model": "nomic-embed-text",
        "embedder_digest": EMBED_DIGEST,
    }
    fields.update(changes)
    return live_sut_freeze(**fields)  # type: ignore[arg-type]  # a loose dict of keyword arguments


def test_the_same_system_has_the_same_freeze() -> None:
    assert live().content_hash == live().content_hash


@pytest.mark.parametrize(
    ("change", "setting"),
    [
        ({"embed_cold_timeout_s": 12.0}, "embed_cold_timeout_s"),
        ({"embed_query_timeout_s": 9.0}, "embed_query_timeout_s"),
        ({"dense_min_cosine": 0.35}, "dense_min_cosine"),
        ({"embedder_model": "another-embedder"}, "embedder_model"),
        ({"embedder_digest": "sha256:" + "f" * 64}, "embedder_digest"),
    ],
)
def test_changing_a_retrieval_setting_changes_the_hash_and_the_check_names_it(
    change: dict[str, object], setting: str
) -> None:
    frozen, changed = live(), live(**change)
    assert changed.content_hash != frozen.content_hash
    problems = sut_problems(frozen, changed)
    assert any(setting in problem and "changed since the freeze" in problem for problem in problems)


def test_changing_the_retrieval_code_changes_the_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    """The trigger-only AND and the shown-source filter are behaviour, not settings: the hash of
    the code that holds them is part of the freeze."""
    frozen = live()
    monkeypatch.setattr(sut_freeze, "retrieval_source_hash", lambda: "sha256:" + "0" * 64)
    changed = live()
    assert changed.content_hash != frozen.content_hash
    assert any("retrieval_source" in p for p in sut_problems(frozen, changed))


def test_the_source_hash_covers_the_modules_that_hold_the_behaviour() -> None:
    covered = sut_freeze.RETRIEVAL_SOURCES
    assert "pa.memory.retrieval" in covered  # trigger-only AND fallback
    assert "pa.memory.dense" in covered  # cold embed timeout
    assert "pa.agents.runtime" in covered  # shown-source filter
    assert sut_freeze.retrieval_source_hash().startswith("sha256:")


def test_a_hybrid_freeze_without_the_embedder_digest_is_not_enough_for_a_real_run() -> None:
    bare = live(embedder_digest=None)
    problems = sut_problems(bare, live())
    assert any("embedder digest is not recorded" in p for p in problems)


def test_a_lexical_freeze_needs_no_embedder_digest() -> None:
    lexical = live(retrieval_profile="lexical", embedder_model=None, embedder_digest=None)
    assert not [p for p in sut_problems(lexical, lexical) if "embedder" in p]
