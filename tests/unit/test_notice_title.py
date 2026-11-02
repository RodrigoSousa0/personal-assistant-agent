"""D4.17a fix round: the task title on a new-task notice is cleaned and clipped, the invitation
buttons exist, and the terminal's language comes from the locale. Synthetic data only."""

from __future__ import annotations

import locale

import pytest

from pa.actions.notice_buttons import ButtonKind, NoticeButton, encode_buttons, parse_buttons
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
        ButtonKind.DONE: "✓",
        ButtonKind.LATER: "⏰",
        ButtonKind.WHY: "?",
        ButtonKind.CONFIRM: "✓",
        ButtonKind.CANCEL: "✗",
        ButtonKind.ACCEPT: "✓",
        ButtonKind.DISMISS: "✗",
    }


def test_an_outcome_can_leave_the_keyboard_as_it_is() -> None:
    assert TapOutcome(TapAnswer.NO).remaining == ()  # the default removes it
    assert TapOutcome(TapAnswer.NO, None).remaining is None  # None: no edit at all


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
    monkeypatch: pytest.MonkeyPatch, name: str | None, expected: str
) -> None:
    monkeypatch.setattr(locale, "getlocale", lambda *_a, **_k: (name, "UTF-8"))
    assert cli_language() == expected


def test_an_unreadable_locale_is_english(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> tuple[str, str]:
        raise ValueError("unknown locale")

    monkeypatch.setattr(locale, "getlocale", broken)
    assert cli_language() == "en"


def test_the_yes_table_is_small_and_english_is_the_default() -> None:
    assert yes_answers("pt") == ("s", "sim")
    assert yes_answers("fr") == ("o", "oui")
    assert yes_answers("es") == ("s", "si", "sí")
    assert yes_answers("xx") == yes_answers("en") == ("y", "yes")
    assert all(len(yes_answers(code)) <= 3 for code in ("en", "pt", "fr", "de", "es", "nl"))
