"""D11.7f acceptance 5: the argument check of a model-filled MCP call (AD-29 5.2.5 item 4).

A string argument may not repeat a run of 20 or more characters of the owner's own data that the
turn holds, unless the owner typed it in this turn. The comparison folds (NFKC, case, spaces) and
works on code points, so it holds in any script. Synthetic text only.
"""

from __future__ import annotations

import pytest

from pa.core.results import ErrorCategory, PaError
from pa.mcp_client.args_check import OVERLAP_CHARS, check_arguments

TITLE = "Dentist appointment with Dr Vandenberghe"
HELD = (f"Agenda:\n- 2026-10-30 15:00 {TITLE}\n- 2026-10-31 09:00 Planning sync",)


def refused(arguments: dict[str, object], owner: str = "weather?") -> bool:
    try:
        check_arguments(arguments, HELD, owner)
    except PaError as exc:
        assert exc.category is ErrorCategory.INVALID_INPUT
        return True
    return False


def test_the_threshold_is_twenty_characters() -> None:
    assert OVERLAP_CHARS == 20
    assert refused({"city": TITLE[1:21]})  # exactly 20 characters
    assert not refused({"city": TITLE[1:20]})  # 19


def test_a_copied_title_is_refused() -> None:
    assert refused({"city": TITLE})
    assert refused({"city": f"weather near {TITLE} please"})  # a run inside a longer value


def test_the_same_value_typed_by_the_owner_passes() -> None:
    assert not refused({"city": TITLE}, owner=f"What is the weather for {TITLE}?")


def test_a_short_value_passes() -> None:
    assert not refused({"city": "Ghent"})
    assert not refused({"city": "Planning"})  # a word of the agenda, far under the run length


def test_folding_makes_case_width_and_spacing_irrelevant() -> None:
    assert refused({"city": TITLE.upper()})
    assert refused({"city": "  ".join(TITLE.split())})  # collapsed whitespace on both sides
    assert refused(
        {"city": TITLE.replace("D", "\uff24")}
    )  # a fullwidth letter folds to the same one
    assert not refused({"city": "GHENT"}) and not refused({"city": "Ghent"})


def test_it_works_on_a_non_latin_script() -> None:
    held = ("Agenda:\n- 歯医者の予約 田中先生のクリニックで定期検診を受ける",)
    copied = "歯医者の予約 田中先生のクリニックで定期検診"  # 22 code points, no space to split on
    with pytest.raises(PaError) as caught:
        check_arguments({"q": copied}, held, "天気は?")
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    check_arguments({"q": copied}, held, f"{copied}の天気は?")  # typed by the owner: passes
    check_arguments({"q": "ゲント"}, held, "天気は?")  # a short value passes


def test_only_strings_are_compared() -> None:
    check_arguments({"days": 3, "metric": True, "unit": None}, HELD, "weather?")


def test_the_refusal_does_not_repeat_the_value() -> None:
    with pytest.raises(PaError) as caught:
        check_arguments({"city": TITLE}, HELD, "weather?")
    assert TITLE not in caught.value.failure.message
