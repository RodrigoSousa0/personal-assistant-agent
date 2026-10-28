"""D4.13: the Portuguese and English stop words the lexical lanes drop (data from OpenClaw)."""

from __future__ import annotations

from pathlib import Path

from pa.memory.stopwords import STOP_WORDS, content_words, fold

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = (
    "2e5c67e203e66b27d598370fba591a2cc91b201c"  # pragma: allowlist secret - public Git commit ID
)


def test_function_words_of_both_languages_are_dropped_with_accents_and_case_folded() -> None:
    for word in ("The", "FOR", "de", "para", "são", "AMANHÃ", "você", "Nós"):
        assert fold(word) in STOP_WORDS, word


def test_one_letter_words_are_never_stop_words() -> None:
    """ "site a" and "site b" differ by one letter (workflow memory); a, e, i, o, y stay words."""
    for word in ("a", "A", "e", "é", "i", "o", "y", "b"):
        assert fold(word) not in STOP_WORDS, word
    assert content_words(("site", "a")) == ("site", "a")


def test_content_words_and_months_are_kept() -> None:
    # "may" is a stop word upstream; here it is also a month a deadline query needs.
    for word in ("May", "voo", "dezembro", "Lisboa", "reservar", "flight", "december", "Natal"):
        assert fold(word) not in STOP_WORDS, word
    assert content_words(("May", "the", "flight", "de", "Lisboa")) == ("May", "flight", "Lisboa")


def test_a_query_of_only_stop_words_is_not_emptied() -> None:
    assert content_words(("who", "is", "it")) == ("who", "is", "it")
    assert content_words(()) == ()


def test_order_and_spelling_of_the_kept_words_are_unchanged() -> None:
    assert content_words(("Reservar", "de", "VOO")) == ("Reservar", "VOO")


def test_the_upstream_licence_and_notice_travel_with_the_data() -> None:
    licence = (ROOT / "licenses" / "OpenClaw-MIT.txt").read_text(encoding="utf-8")
    assert licence.startswith("MIT License") and "OpenClaw Foundation" in licence
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert UPSTREAM in notices and "OpenClaw-MIT.txt" in notices
    reuse = (ROOT / "docs" / "upstream-reuse.md").read_text(encoding="utf-8")
    assert "query-expansion.ts" in reuse
    module = (ROOT / "src" / "pa" / "memory" / "stopwords.py").read_text(encoding="utf-8")
    assert UPSTREAM in module
