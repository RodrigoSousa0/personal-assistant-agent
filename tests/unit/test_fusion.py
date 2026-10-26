"""Reciprocal Rank Fusion (D4.8, acceptance 9): hand-computed orders, protected exact IDs."""

from __future__ import annotations

import pytest

from pa.core.results import ErrorCategory, PaError
from pa.memory.fusion import rrf


def order(rankings: list[list[str]], k: int = 60, exact_ids: tuple[str, ...] = ()) -> list[str]:
    return [item.item_id for item in rrf(rankings, k, exact_ids=exact_ids)]


def test_a_known_pair_of_rankings_gives_the_hand_computed_order() -> None:
    # k=60. a: 1/61. b: 1/62 + 1/61. c: 1/63 + 1/62. d: 1/63.
    # b (0.03252) > c (0.03200) > a (0.01639) > d (0.01587).
    fused = rrf([["a", "b", "c"], ["b", "c", "d"]])
    assert [item.item_id for item in fused] == ["b", "c", "a", "d"]
    scores = {item.item_id: item.score for item in fused}
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["c"] == pytest.approx(1 / 63 + 1 / 62)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["d"] == pytest.approx(1 / 63)
    assert not any(item.exact for item in fused)


def test_k_changes_how_much_a_top_rank_is_worth() -> None:
    # b is fifth in two lists, a and c are first in one each.
    rankings = [["a", "p", "q", "r", "b"], ["c", "s", "t", "u", "b"]]
    # k=60: b = 2/65 = 0.0308 beats a = 1/61 = 0.0164.
    assert order(rankings)[0] == "b"
    # k=1: b = 2/6 = 0.333 loses to a = 1/2.
    assert order(rankings, k=1)[:2] == ["a", "c"]


def test_exact_ids_are_kept_first_in_the_order_given() -> None:
    fused = rrf([["a", "b", "c"], ["b", "c", "d"]], exact_ids=("d", "zz"))
    assert [item.item_id for item in fused] == ["d", "zz", "b", "c", "a"]
    assert [item.exact for item in fused] == [True, True, False, False, False]
    assert fused[1].score == 0.0  # an exact ID no ranking contains still leads


def test_an_exact_id_is_not_listed_twice() -> None:
    assert order([["a", "b"]], exact_ids=("b", "b")) == ["b", "a"]


def test_equal_scores_tie_by_best_rank_then_first_seen() -> None:
    # a and x tie exactly at 1/61; b and y tie exactly at 1/62 in separate lists.
    assert order([["a", "b"], ["x", "y"]]) == ["a", "x", "b", "y"]
    # p: rank 2 in list 0 plus nothing = 1/62. q: rank 2 in list 1 = 1/62. List order decides.
    assert order([["m", "p"], ["n", "q"]]) == ["m", "n", "p", "q"]


def test_a_repeated_id_in_one_list_counts_once_at_its_best_rank() -> None:
    assert order([["a", "b", "a"], ["c"]]) == ["a", "c", "b"]


def test_no_rankings_gives_nothing_and_the_input_is_not_mutated() -> None:
    assert rrf([]) == ()
    rankings = [["a", "b"]]
    rrf(rankings, exact_ids=("z",))
    assert rankings == [["a", "b"]]


@pytest.mark.parametrize("k", [0, -1, True])
def test_a_non_positive_k_is_invalid_input(k: object) -> None:
    with pytest.raises(PaError) as caught:
        rrf([["a"]], k=k)  # type: ignore[arg-type] # the point is to pass a bad value
    assert caught.value.category is ErrorCategory.INVALID_INPUT
