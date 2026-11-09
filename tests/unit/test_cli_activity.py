"""D11.9c: the activity lines (v2 section 2.7) and the prompt styles that carry them.

The catalogue is code-written text beside model text, so it needs both languages and a generic line
for a tool it does not know; the drawn line fits every width and never prints more than the family
and the phrase.
"""

from __future__ import annotations

import re

import pytest
from prompt_toolkit.styles import Style
from tests.cli_support import assert_snapshot, make_ui

from pa.cli import activity
from pa.cli.activity import ActivityLine, activity_line
from pa.cli.theme import POLARITIES, SKIN_NAMES, prompt_style

TOOLS = (
    "calendar_read",
    "calendar_create",
    "calendar_move",
    "calendar_delete",
    "flight_search",
    "offers",
    "search",
    "memory",
    "task_create",
    "task_update",
    "site_add",
    "source_pause",
    "source_resume",
    "web_search",
    "web_read",
)


def test_both_languages_cover_the_same_tools() -> None:
    assert set(activity._CATALOGUE["en"]) == set(activity._CATALOGUE["pt"]) == set(TOOLS)


def test_every_tool_has_a_family_and_a_phrase_in_each_language() -> None:
    for language in ("en", "pt"):
        for tool in TOOLS:
            line = activity_line(tool, None, language)
            assert line.family and line.phrase and len(line.family) <= 9, (language, tool)


def test_the_family_column_is_the_same_for_a_failed_call() -> None:
    ok = activity_line("calendar_read", None)
    failed = activity_line("calendar_read", "source_unavailable")
    blocked = activity_line("calendar_read", "blocked")
    assert ok.family == failed.family == blocked.family == "Calendar"
    assert failed.phrase == "looked at your calendar, it did not work"
    assert blocked.phrase == "looked at your calendar, not repeated"


def test_an_unknown_tool_is_the_generic_line_and_never_its_name() -> None:
    line = activity_line("mcp_dentist_notes_lookup", None)
    assert line == ActivityLine("Tool", "used a tool")
    assert "dentist" not in repr(line)
    assert activity_line("x" * 500, "anything") == ActivityLine(
        "Tool", "used a tool, it did not work"
    )


def test_an_unknown_language_is_english_and_a_regional_tag_is_its_language() -> None:
    assert activity_line("calendar_read", None, "xx") == activity_line("calendar_read", None, "en")
    assert activity_line("calendar_read", None, "pt-BR").phrase == "consultou a tua agenda"
    assert activity_line("calendar_read", None, None).family == "Calendar"


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79", "mono80"])
def test_activity_lines_snapshot(profile: str) -> None:
    ui, buffer = make_ui(profile, in_session=True)
    for tool, category in (
        ("calendar_read", None),
        ("calendar_create", "known_not_sent"),
        ("web_search", "blocked"),
        ("memory", None),
        ("mcp_unknown", None),
    ):
        line = activity_line(tool, category)
        ui.activity(line.family, line.phrase)
    assert_snapshot("activity", buffer.getvalue(), profile)


def test_an_activity_line_never_exceeds_the_width() -> None:
    for profile in ("strip60", "narrow60", "ascii79"):
        ui, buffer = make_ui(profile, width=40)
        ui.activity("Calendar", "looked at your calendar, it did not work at all today")
        plain = re.sub(r"\x1b\[[0-9;]*m", "", buffer.getvalue())
        assert all(len(line) <= 40 for line in plain.splitlines()), profile


def test_the_family_is_cut_to_the_label_column() -> None:
    ui, buffer = make_ui("strip80")
    ui.activity("A very long family name", "did something")
    assert "A very lo did something" in buffer.getvalue()


# --- the prompt styles ---------------------------------------------------------------------------


@pytest.mark.parametrize("skin", SKIN_NAMES)
@pytest.mark.parametrize("polarity", [*POLARITIES, None])
@pytest.mark.parametrize("color_system", ["truecolor", "256", "standard"])
def test_every_prompt_style_is_one_prompt_toolkit_accepts(
    skin: str, polarity: str | None, color_system: str
) -> None:
    """The 256-colour tier once produced `ansicolor80`, which prompt_toolkit refuses: hex values
    are passed and prompt_toolkit picks the nearest colour itself."""
    table = prompt_style(skin, polarity, color_system)
    Style.from_dict(table)
    for name in ("bottom-toolbar", "picker", "picker.sel", "picker.header", "placeholder"):
        assert name in table, (skin, name)
