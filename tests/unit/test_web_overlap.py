"""D5.8 fix round: the overlap guard on a web query (a character-run match, no wording)."""

from __future__ import annotations

import pytest

from pa.core.results import ErrorCategory, PaError
from pa.web.search import OVERLAP_CHARS, check_overlap

PACK = ["Agenda: Quarterly review with Vandenbroucke & Partners at 15:00"]
RUN = "Quarterly review with Vandenbroucke"


def test_a_copied_run_of_the_pack_is_refused() -> None:
    with pytest.raises(PaError) as caught:
        check_overlap("who is Vandenbroucke & Partners", PACK, "what is on tomorrow")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_the_comparison_ignores_case_width_and_spacing() -> None:
    with pytest.raises(PaError):
        check_overlap("QUARTERLY   REVIEW\twith   Vandenbroucke", PACK, "hello")
    with pytest.raises(PaError):
        wide = "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in "QUARTERLY REVIEW with")
        check_overlap(wide, PACK, "hello")


def test_words_of_the_owners_own_message_pass_even_when_the_pack_repeats_them() -> None:
    check_overlap("quarterly review with vandenbroucke", PACK, f"look up {RUN} please")


def test_a_run_one_short_of_the_limit_passes_and_the_limit_is_refused() -> None:
    source = ["abcdefghijklmnopqrstuvwxyz"]
    check_overlap("abcdefghijklmnopqrs", source, "x")  # 19 characters
    assert OVERLAP_CHARS == 20
    with pytest.raises(PaError):
        check_overlap("abcdefghijklmnopqrst", source, "x")  # 20 characters


def test_general_words_not_in_the_pack_pass() -> None:
    check_overlap("night train Brussels Lisbon fares", PACK, "find a night train")
