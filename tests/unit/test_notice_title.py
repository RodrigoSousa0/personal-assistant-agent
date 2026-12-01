"""D4.17a fix round: the task title on a new-task notice is cleaned and clipped, the invitation
buttons exist, and the terminal's language comes from the locale. Synthetic data only."""

from __future__ import annotations

import locale

import pytest

from pa.actions.notice_buttons import ButtonKind, NoticeButton, encode_buttons, parse_buttons
from pa.channel import transport_language
from pa.channel.button_tap import TapAnswer, TapOutcome
from pa.channel.confirmations import yes_answers
from pa.channel.previews import MAX_NOTICE_TITLE_CHARS, TITLE_PREFIX, notice_title
from pa.channel.telegram import BUTTON_LABELS
from pa.channel.transport_language import cli_language

ELLIPSIS = "…"


def test_a_plain_title_is_kept_as_it_is() -> None:
    assert notice_title("Dinner with Dana") == "Dinner with Dana"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Dinner\nwith\r\nDana", "Dinner with Dana"),
        ("  Dinner \t with   Dana  ", "Dinner with Dana"),
        (
            "Din" + chr(0x202E) + "ner" + chr(0x200B) + " with " + chr(0x2066) + "Dana",
            "Dinner with Dana",
        ),  # bidi and zero-width
        ("Dinner\x1b[2J with Dana", "Dinner [2J with Dana"),
        ("Line" + chr(0x2028) + "two" + chr(0x2029) + "three", "Line two three"),
        ("\x00\x07\x1f", ""),
    ],
)
def test_control_format_and_separator_characters_are_removed_or_spaced(
    raw: str, clean: str
) -> None:
    assert notice_title(raw) == clean


def test_a_long_title_is_clipped_to_the_limit_with_an_ellipsis() -> None:
    clipped = notice_title("x" * 500)

    assert len(clipped) == MAX_NOTICE_TITLE_CHARS == 80
    assert clipped == "x" * 79 + ELLIPSIS
    assert notice_title("y" * 80) == "y" * 80  # exactly at the limit: untouched


def test_no_title_can_add_a_second_task_line_to_the_notice() -> None:
    assert "\n" not in notice_title("a\nTask: b")
    assert TITLE_PREFIX == "Task: "


def test_accept_and_dismiss_are_buttons_with_symbols_and_survive_the_argument_round_trip() -> None:
    buttons = [
        NoticeButton(ButtonKind.ACCEPT, "tokA"),
        NoticeButton(ButtonKind.DISMISS, "tokB"),
        NoticeButton(ButtonKind.WHY, "tokC"),
    ]
    assert parse_buttons(encode_buttons(buttons)) == tuple(buttons)
    assert {kind: BUTTON_LABELS[kind] for kind in ButtonKind} == {
        ButtonKind.DONE: "\u2705",
        ButtonKind.LATER: "\u23f0",
        ButtonKind.WHY: "\u2139\ufe0f",
        ButtonKind.CONFIRM: "\u2705",
        ButtonKind.CANCEL: "\u2716\ufe0f",
        ButtonKind.ACCEPT: "\U0001f44d",
        ButtonKind.DISMISS: "\U0001f5d1\ufe0f",
        ButtonKind.PAGE_SOURCES: "\U0001f4e5",
        ButtonKind.PAGE_SKILLS: "\U0001f9e9",
        ButtonKind.PAGE_SITES: "\U0001f310",
        ButtonKind.PAGE_WEB: "\U0001f50e",
        ButtonKind.PAGE_MCP: "\U0001f50c",
        ButtonKind.PAGE_SETTINGS: "\u2699\ufe0f",
        ButtonKind.SOURCE_YES: "\u2705",
        ButtonKind.SOURCE_NO: "\u2716\ufe0f",
        ButtonKind.SKILL_UNDO: "\u21a9\ufe0f",
        ButtonKind.WF_ON: "\u25b6\ufe0f",
        ButtonKind.WF_NO: "\u23f8\ufe0f",
        ButtonKind.EDIT_YES: "\u2705",
        ButtonKind.EDIT_NO: "\u2716\ufe0f",
    }
    # Fifteen symbols for twenty kinds: done, confirm, the source Yes and the held-edit Yes share
    # one on purpose (all say yes); cancel, the source No and the held-edit No share another;
    # accept, dismiss, why, later, the skill Undo, the workflow Switch on and Not now, and every hub
    # page never share one.
    assert len({BUTTON_LABELS[k] for k in ButtonKind}) == 15


def test_an_outcome_can_leave_the_keyboard_as_it_is() -> None:
    assert TapOutcome(TapAnswer.NO).remaining == ()  # the default removes it
    assert TapOutcome(TapAnswer.NO, None).remaining is None  # None: no edit at all


LOCALE_VARIABLES = ("LC_ALL", "LC_MESSAGES", "LANG")


@pytest.fixture
def bare_locale(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No environment variable and no Windows user locale: only what a test puts back counts."""
    for variable in LOCALE_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(transport_language, "_windows_locale", lambda: None)
    return monkeypatch


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("pt_PT", "pt"),
        ("pt_BR", "pt"),
        ("en_US", "en"),
        ("de_DE", "de"),
        (None, "en"),
        ("C", "en"),
        ("POSIX", "en"),
        ("", "en"),
    ],
)
def test_the_terminal_language_is_the_locales_primary_language(
    bare_locale: pytest.MonkeyPatch, name: str | None, expected: str
) -> None:
    bare_locale.setattr(locale, "getlocale", lambda *_a, **_k: (name, "UTF-8"))
    assert cli_language() == expected


def test_an_unreadable_locale_is_english(bare_locale: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> tuple[str, str]:
        raise ValueError("unknown locale")

    bare_locale.setattr(locale, "getlocale", broken)
    assert cli_language() == "en"


@pytest.mark.parametrize(
    ("variable", "value", "expected"),
    [
        ("LANG", "pt_PT.UTF-8", "pt"),
        ("LANG", "de_DE.UTF-8@euro", "de"),
        ("LC_MESSAGES", "fr_FR", "fr"),
        ("LC_ALL", "es_ES.UTF-8", "es"),
        ("LANG", "C.UTF-8", "en"),
        ("LANG", "POSIX", "en"),
    ],
)
def test_the_environment_is_read_when_the_locale_module_names_no_language(
    bare_locale: pytest.MonkeyPatch, variable: str, value: str, expected: str
) -> None:
    """The one terminal reader also covers what `john ask` used to read on its own: the POSIX
    variables, when `locale.getlocale()` gives no language tag."""
    bare_locale.setattr(locale, "getlocale", lambda *_a, **_k: (None, None))
    bare_locale.setenv(variable, value)
    assert cli_language() == expected


def test_lc_all_wins_over_lang(bare_locale: pytest.MonkeyPatch) -> None:
    bare_locale.setattr(locale, "getlocale", lambda *_a, **_k: (None, None))
    bare_locale.setenv("LANG", "de_DE.UTF-8")
    bare_locale.setenv("LC_ALL", "nl_NL.UTF-8")
    assert cli_language() == "nl"


def test_the_windows_user_locale_is_the_last_resort(bare_locale: pytest.MonkeyPatch) -> None:
    """Python on Windows names the locale `Portuguese_Portugal`, which is no language tag; the
    user's own locale name (`pt-PT`) is."""
    bare_locale.setattr(locale, "getlocale", lambda *_a, **_k: ("Portuguese_Portugal", "1252"))
    bare_locale.setattr(transport_language, "_windows_locale", lambda: "pt")
    assert cli_language() == "pt"


def test_there_is_one_terminal_locale_reader() -> None:
    """The session and `john ask` share `cli_language`; `pa.cli.ask` has no reader of its own."""
    import pa.cli.ask as ask_module

    assert not hasattr(ask_module, "os_language")


def test_the_yes_table_is_small_and_english_is_the_default() -> None:
    assert yes_answers("pt") == ("s", "sim")
    assert yes_answers("fr") == ("o", "oui")
    assert yes_answers("es") == ("s", "si", "sí")
    assert yes_answers("xx") == yes_answers("en") == ("y", "yes")
    assert all(len(yes_answers(code)) <= 3 for code in ("en", "pt", "fr", "de", "es", "nl"))
