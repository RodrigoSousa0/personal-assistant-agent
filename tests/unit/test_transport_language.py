"""D4.17a: the transport language is a small, forgetful, in-memory map (AD-30 section 11.7)."""

from __future__ import annotations

import pytest

from pa.channel.transport_language import (
    DEFAULT_LANGUAGE,
    TransportLanguages,
    primary_language,
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("pt", "pt"),
        ("pt-BR", "pt"),
        ("PT_br", "pt"),
        ("en", "en"),
        ("zh-hans-CN", "zh"),
        ("fil", "fil"),
    ],
)
def test_a_language_tag_gives_its_primary_subtag(code: str, expected: str) -> None:
    assert primary_language(code) == expected


@pytest.mark.parametrize(
    "code",
    [None, 5, "", "p", "portuguese", "p1", "pt-", "pt--BR", "pt BR", "pt-é", "a" * 17, "én"],
)
def test_anything_that_is_not_a_language_tag_is_ignored(code: object) -> None:
    assert primary_language(code) is None
    languages = TransportLanguages()
    languages.note("m1", code)
    assert languages.lookup("m1") == DEFAULT_LANGUAGE == "en"


def test_a_message_is_found_by_its_provider_id_and_unknown_ones_are_english() -> None:
    languages = TransportLanguages()
    languages.note("1:10", "pt-BR")
    languages.note("1:11", "fr")

    assert (languages.lookup("1:10"), languages.lookup("1:11")) == ("pt", "fr")
    assert languages.lookup("1:12") == "en"


def test_a_restart_forgets_everything() -> None:
    languages = TransportLanguages()
    languages.note("1:10", "pt")
    assert TransportLanguages().lookup("1:10") == "en"


def test_the_memory_is_bounded_and_forgets_the_oldest_first() -> None:
    languages = TransportLanguages(max_entries=3)
    for n in range(5):
        languages.note(f"m{n}", "pt")
    assert [languages.lookup(f"m{n}") for n in range(5)] == ["en", "en", "pt", "pt", "pt"]
    languages.note("m2", "fr")  # a fresh sighting makes m2 the newest
    languages.note("m9", "de")
    assert languages.lookup("m2") == "fr" and languages.lookup("m3") == "en"


def test_a_memory_of_nothing_is_refused() -> None:
    with pytest.raises(ValueError):
        TransportLanguages(max_entries=0)
