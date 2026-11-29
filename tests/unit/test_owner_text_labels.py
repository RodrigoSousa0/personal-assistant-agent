"""D4.19c: the words the saved-lines record uses exist in English and Portuguese."""

from __future__ import annotations

import pytest

from pa.channel.owner_text import LABELS, REASON, label, reason

NEW_LABELS = ("saved", "not_kept", "more_saved")
FACTS_REASONS = (
    "facts_invalid",
    "facts_budget_exhausted",
    "facts_verifier_failed",
    "facts_given_up",
    "facts_permission_denied",
    "facts_rate_limited",
)


@pytest.mark.parametrize("key", NEW_LABELS)
def test_every_new_label_exists_in_en_and_pt(key: str) -> None:
    assert LABELS["en"][key] and LABELS["pt"][key]
    assert label(key, "en") != label(key, "pt")


@pytest.mark.parametrize("key", FACTS_REASONS)
def test_every_facts_reason_exists_in_en_and_pt(key: str) -> None:
    assert REASON["en"][key] and REASON["pt"][key]
    assert reason(key, "en") != reason(key, "pt")


def test_the_more_label_takes_a_count() -> None:
    assert label("more_saved", "en").format(n=2) == "+2 more (john memory)"
    assert label("more_saved", "pt").format(n=2) == "+2 mais (john memory)"


@pytest.mark.parametrize("key", ("still_stored", "source_message"))
def test_the_chat_forget_pointer_words_exist_in_en_and_pt(key: str) -> None:
    """H5b: the record line under a chat forget of a note from the owner's own message."""
    assert LABELS["en"][key] and LABELS["pt"][key]
    assert label(key, "en") != label(key, "pt")
