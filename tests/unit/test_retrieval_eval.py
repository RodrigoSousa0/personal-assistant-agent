"""D4.9 acceptance 6: the retrieval evaluation runs offline and writes the Ragas export.

The tests assert the computation (the metrics against hand-worked rankings, the export against the
reports, the two profiles over one corpus), not a retrieval-quality claim: the fake embedder only
knows the concept table in the evaluation module. Fixtures are synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.evaluation.retrieval_eval import (
    COMPUTATION_ONLY_NOTE,
    SYNTHETIC_CONCEPTS,
    LabelledQuery,
    QueryKind,
    cosine_calibration,
    evaluate_profile,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    run_synthetic_evaluation,
    synthetic_documents,
    synthetic_queries,
    write_ragas_jsonl,
)
from pa.memory.chunk_index import _query_terms
from pa.memory.chunks import Corpus
from pa.memory.dense import FakeEmbedder
from pa.ops.config import RetrievalProfile

# --- the metrics, worked by hand ------------------------------------------------------------------


def test_recall_precision_and_reciprocal_rank_on_a_worked_ranking() -> None:
    ranked = ["x", "a", "y", "b", "z", "c"]
    relevant = {"a", "b", "c", "missing"}
    # Top 5 holds a and b of the four relevant: recall 2/4. Two of five slots are relevant.
    assert recall_at_k(ranked, relevant, 5) == pytest.approx(2 / 4)
    assert precision_at_k(ranked, relevant, 5) == pytest.approx(2 / 5)
    # A shorter ranking is not rewarded: one hit in a list of two is 1/5 at k=5.
    assert precision_at_k(["a", "x"], {"a"}, 5) == pytest.approx(1 / 5)
    assert reciprocal_rank(ranked, relevant) == pytest.approx(1 / 2)  # a is second
    assert reciprocal_rank(["x", "y"], relevant) == 0.0
    assert recall_at_k([], relevant, 5) == 0.0
    assert recall_at_k(ranked, set(), 5) == 0.0


def test_evaluate_profile_scores_per_corpus_and_kind_and_treats_a_refused_query_as_empty() -> None:
    queries = (
        LabelledQuery("q1", Corpus.PERSONAL, QueryKind.PARAPHRASE, "one", ("d1",)),
        LabelledQuery("q2", Corpus.PERSONAL, QueryKind.EXACT_ID, "two", ("d2",)),
        LabelledQuery("q3", Corpus.OBSERVATION, QueryKind.PARAPHRASE, "three", ("d3",)),
        LabelledQuery("q4", Corpus.OBSERVATION, QueryKind.TEMPORAL, "four", ("d4",)),
    )
    answers = {"one": ["d1"], "two": ["x", "d2", "d2"], "three": ["x", "y", "z", "w", "v", "d3"]}

    def search(query: LabelledQuery) -> list[str]:
        if query.question == "four":
            raise PaError(ErrorCategory.INVALID_INPUT, "refused")
        return answers[query.question]

    report = evaluate_profile(RetrievalProfile.LEXICAL, queries, search, k=5)

    assert [r.ranked for r in report.results] == [
        ("d1",),
        ("x", "d2"),  # a repeated key counts once
        ("x", "y", "z", "w", "v", "d3"),
        (),
    ]
    assert report.overall.queries == 4
    assert report.overall.recall == pytest.approx((1 + 1 + 0 + 0) / 4)  # d3 is sixth, outside k=5
    assert report.by_corpus[Corpus.PERSONAL].recall == 1.0
    assert report.by_corpus[Corpus.OBSERVATION].recall == 0.0
    assert report.by_kind[QueryKind.PARAPHRASE].recall == pytest.approx(0.5)
    assert report.by_kind[QueryKind.TEMPORAL].mrr == 0.0
    assert "recall@5" in report.summary()


def test_a_failure_other_than_a_refused_query_is_not_swallowed() -> None:
    query = LabelledQuery("q1", Corpus.PERSONAL, QueryKind.PARAPHRASE, "one", ("d1",))

    def search(_: LabelledQuery) -> list[str]:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "database gone")

    with pytest.raises(PaError):
        evaluate_profile(RetrievalProfile.HYBRID, (query,), search)


# --- the synthetic corpus ------------------------------------------------------------------------


def test_the_labelled_set_covers_the_required_kinds_and_both_corpora() -> None:
    queries = synthetic_queries()
    docs = {doc.key: doc for doc in synthetic_documents()}

    assert len(queries) >= 60
    assert len({q.query_id for q in queries}) == len(queries)
    assert {q.kind for q in queries} == set(QueryKind)
    assert {q.corpus for q in queries} == {Corpus.PERSONAL, Corpus.OBSERVATION}
    for query in queries:
        assert query.relevant and all(key in docs for key in query.relevant)
        assert all(docs[key].corpus is query.corpus for key in query.relevant)
        assert 1 <= len(query.question) <= 256
        _query_terms(query.question)  # the lexical lane refuses more than 8 distinct terms
    for kind in QueryKind:  # no kind is a token presence
        assert sum(q.kind is kind for q in queries) >= 8


def test_a_paraphrase_query_shares_no_word_with_its_answer() -> None:
    docs = {doc.key: doc for doc in synthetic_documents()}
    for query in synthetic_queries():
        if query.kind is not QueryKind.PARAPHRASE:
            continue
        question = set(query.question.casefold().split())
        text = {w.strip(".,:").casefold() for w in docs[query.relevant[0]].text.split()}
        assert not question & text, query.query_id


def test_the_concept_table_maps_each_word_to_one_concept() -> None:
    # The table is built by overwriting: a word listed under two concepts would silently keep one.
    from pa.evaluation import retrieval_eval as module

    seen: dict[str, str] = {}
    for concepts in (*(t.concepts for t in module._TOPICS), *(o.concepts for o in module._OFFERS)):
        for concept, words in concepts.items():
            for word in words:
                assert seen.setdefault(word, concept) == concept, word
    assert dict(SYNTHETIC_CONCEPTS) == seen


# --- running both profiles offline ---------------------------------------------------------------


def run(tmp_path: Path, embedder: FakeEmbedder | None = None):
    with open_store(tmp_path / "eval.db") as store:
        return run_synthetic_evaluation(
            store, embedder or FakeEmbedder(concepts=SYNTHETIC_CONCEPTS)
        )


def test_hybrid_recall_on_the_paraphrase_subset_is_at_least_the_lexical_recall(
    tmp_path: Path,
) -> None:
    result = run(tmp_path)

    lexical = result.lexical.subset(QueryKind.PARAPHRASE)
    hybrid = result.hybrid.subset(QueryKind.PARAPHRASE)

    assert lexical.queries == hybrid.queries >= 20
    assert hybrid.recall >= lexical.recall
    # The same metrics, recomputed from the raw rankings, agree with the report.
    paraphrases = [r for r in result.hybrid.results if r.query.kind is QueryKind.PARAPHRASE]
    assert hybrid.recall == pytest.approx(
        sum(recall_at_k(r.ranked, r.query.relevant, 5) for r in paraphrases) / len(paraphrases)
    )
    assert set(result.hybrid.by_corpus) == {Corpus.PERSONAL, Corpus.OBSERVATION}


def test_the_two_profiles_are_scored_on_the_same_queries_and_exact_ids_are_pinned(
    tmp_path: Path,
) -> None:
    result = run(tmp_path)

    assert [r.query for r in result.lexical.results] == [r.query for r in result.hybrid.results]
    exact = result.hybrid.subset(QueryKind.EXACT_ID)
    assert exact.recall == 1.0  # a named identifier is pinned first, whatever the ranking says
    assert all(
        r.ranked[0] in r.query.relevant
        for r in result.hybrid.results
        if r.query.kind is QueryKind.EXACT_ID
    )
    # No comparison with the lexical profile here: its lane has no identifier lookup, so its
    # score on exact-ID queries is zero by construction and would not be a fair contrast.


def test_an_embedder_that_is_down_makes_hybrid_equal_lexical(tmp_path: Path) -> None:
    down = FakeEmbedder(concepts=SYNTHETIC_CONCEPTS)
    down.available = False

    result = run(tmp_path, down)

    lexical_ranked = [r.ranked for r in result.lexical.results]
    hybrid_ranked = [r.ranked for r in result.hybrid.results]
    # Exact IDs are still pinned (that needs no vector), everything else degrades to lexical.
    for query_result, lex, hyb in zip(
        result.hybrid.results, lexical_ranked, hybrid_ranked, strict=True
    ):
        if query_result.query.kind is not QueryKind.EXACT_ID:
            assert hyb == lex


def test_the_evaluation_is_deterministic(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = run(tmp_path / "a")
    second = run(tmp_path / "b")
    assert first.lexical == second.lexical
    assert first.hybrid == second.hybrid


# --- the Ragas export ----------------------------------------------------------------------------


def test_the_ragas_export_has_one_line_per_profile_and_query_and_matches_the_reports(
    tmp_path: Path,
) -> None:
    result = run(tmp_path)
    path = tmp_path / "ragas.jsonl"

    count = write_ragas_jsonl(path, result.reports)

    queries = synthetic_queries()
    assert count == 2 * len(queries)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == count
    assert {line["profile"] for line in lines} == {"lexical", "hybrid"}
    for line in lines:
        assert set(line) == {
            "profile",
            "embedder",
            "note",
            "query_id",
            "corpus",
            "kind",
            "question",
            "user_input",
            "retrieved_context_ids",
            "reference_context_ids",
        }
        assert line["question"] == line["user_input"]
        assert len(line["retrieved_context_ids"]) <= 5
    by_id = {q.query_id: q for q in queries}
    for line in lines:
        assert line["reference_context_ids"] == list(by_id[line["query_id"]].relevant)
    # Recomputing recall@5 from the file alone gives the report's number.
    hybrid_lines = [line for line in lines if line["profile"] == "hybrid"]
    recomputed = sum(
        recall_at_k(row["retrieved_context_ids"], row["reference_context_ids"], 5)
        for row in hybrid_lines
    ) / len(hybrid_lines)
    assert recomputed == pytest.approx(result.hybrid.overall.recall)


def test_the_export_carries_identifiers_not_document_text(tmp_path: Path) -> None:
    result = run(tmp_path)
    path = tmp_path / "ragas.jsonl"
    write_ragas_jsonl(path, result.reports)
    exported = path.read_text(encoding="utf-8")
    for doc in synthetic_documents():
        assert doc.text not in exported


# --- honesty about what a number means ------------------------------------------------------------


def test_numbers_from_the_fake_embedder_are_labelled_computation_only(tmp_path: Path) -> None:
    result = run(tmp_path)
    for report in result.reports:
        assert report.computation_only is True
        assert COMPUTATION_ONLY_NOTE in report.summary()
        assert report.embedder == "fake-embed"
    path = tmp_path / "ragas.jsonl"
    write_ragas_jsonl(path, result.reports)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {line["note"] for line in lines} == {COMPUTATION_ONLY_NOTE}
    assert {line["embedder"] for line in lines} == {"fake-embed"}


def test_a_report_that_is_not_from_the_fake_embedder_carries_no_such_note(tmp_path: Path) -> None:
    query = LabelledQuery("q1", Corpus.PERSONAL, QueryKind.PARAPHRASE, "one", ("d1",))
    report = evaluate_profile(
        RetrievalProfile.HYBRID, (query,), lambda _: ["d1"], embedder="nomic-embed-text"
    )
    assert COMPUTATION_ONLY_NOTE not in report.summary()
    path = tmp_path / "ragas.jsonl"
    write_ragas_jsonl(path, (report,))
    (line,) = [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
    assert (line["note"], line["embedder"]) == ("", "nomic-embed-text")


def test_the_cosine_calibration_separates_relevant_from_irrelevant_documents() -> None:
    numbers = cosine_calibration(FakeEmbedder(concepts=SYNTHETIC_CONCEPTS))
    assert set(numbers) == {
        "relevant_min",
        "relevant_p10",
        "relevant_median",
        "irrelevant_median",
        "irrelevant_p95",
        "irrelevant_max",
    }
    assert numbers["relevant_median"] > numbers["irrelevant_median"]
    assert numbers["relevant_min"] <= numbers["relevant_p10"] <= numbers["relevant_median"]
    assert numbers["irrelevant_median"] <= numbers["irrelevant_p95"] <= numbers["irrelevant_max"]


def test_the_settings_floor_and_the_dense_default_agree_and_the_evaluation_takes_a_floor(
    tmp_path: Path,
) -> None:
    from pa.memory import dense
    from pa.ops.config import Settings

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    assert settings.dense_min_cosine == dense.DEFAULT_DENSE_MIN_COSINE
    with open_store(tmp_path / "floor.db") as store:
        result = run_synthetic_evaluation(
            store, FakeEmbedder(concepts=SYNTHETIC_CONCEPTS), min_cosine=0.99
        )
    # A floor no chunk reaches empties the dense lane; hybrid is then the lexical result plus pins.
    assert result.hybrid.subset(QueryKind.PARAPHRASE).recall == 0.0
