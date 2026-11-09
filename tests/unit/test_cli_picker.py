"""D11.9d: the keyboard pickers, driven by real key sequences (prompt_toolkit's pipe input and a
dummy output, no terminal). Every shape: list, choice bar, confirmation and checklist.

The widget returns an index and runs nothing; what a choice means is the session's business (see
`test_cli_menus_parity`).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from pa.cli.picker import PtMenus
from pa.cli.theme import ASCII, UNICODE, Glyphs, prompt_style

UP = "\x1b[A"
DOWN = "\x1b[B"
LEFT = "\x1b[D"
RIGHT = "\x1b[C"
ENTER = "\r"
ESC = "\x1b"
CTRL_C = "\x03"
TAB = "\t"
BACKSPACE = "\x7f"

ROWS = ("obl_3f2a9c  needs you  Thu 24 Dec", "obl_81c0de  open  Fri 6 Nov", "obl_a41b77  proposed")
MANY = tuple(f"row {n:02d}" for n in range(1, 24))


@contextmanager
def menus(keys: str, glyphs: Glyphs = UNICODE, skin: str = "ember") -> Iterator[PtMenus]:
    with create_pipe_input() as pipe:
        pipe.send_text(keys)
        polarity = "dark" if skin == "ember" else None
        yield PtMenus(glyphs, prompt_style(skin, polarity), input=pipe, output=DummyOutput())


def pick(keys: str, rows: Sequence[str] = ROWS, *, focus: int = 0) -> int | None:
    with menus(keys) as m:
        return m.pick_one("Your tasks (3)", rows, focus=focus)


def choose(
    keys: str, words: Sequence[str] = ("Why", "Done", "Snooze", "Back"), **kw: int
) -> int | None:
    with menus(keys) as m:
        return m.choose("obl_3f2a9c", words, **kw)


def confirm(keys: str, *, yes_keys: Sequence[str] = ("y",)) -> bool:
    with menus(keys) as m:
        return m.confirm("Yes", "No", yes_keys=yes_keys)


def check(keys: str, rows: Sequence[str] = ROWS) -> tuple[int, ...] | None:
    with menus(keys) as m:
        return m.check_many("Is there a chat John AI should never read?", rows)


# --- list ----------------------------------------------------------------------------------------


def test_list_enter_chooses_the_focused_row_first_by_default() -> None:
    assert pick(ENTER) == 0


def test_list_arrows_move_the_focus() -> None:
    assert pick(DOWN + ENTER) == 1
    assert pick(DOWN + DOWN + ENTER) == 2


def test_list_wraps_at_both_ends() -> None:
    assert pick(UP + ENTER) == 2
    assert pick(DOWN * 3 + ENTER) == 0
    assert pick(UP * 4 + ENTER) == 2


def test_list_tab_and_shift_tab_move_too() -> None:
    assert pick(TAB + ENTER) == 1
    assert pick("\x1b[Z" + ENTER) == 2


def test_list_number_chooses_that_row_at_once() -> None:
    assert pick("2") == 1
    assert pick("3") == 2


def test_list_number_beyond_the_rows_does_nothing() -> None:
    assert pick("9" + DOWN + ENTER) == 1


def test_list_esc_closes_and_chooses_nothing() -> None:
    assert pick(ESC) is None


def test_list_ctrl_c_closes_and_chooses_nothing() -> None:
    assert pick(CTRL_C) is None


def test_list_focus_argument_starts_there() -> None:
    assert pick(ENTER, focus=2) == 2


def test_an_empty_list_chooses_nothing_without_opening() -> None:
    assert pick(ENTER, rows=()) is None


def test_long_list_letters_filter_and_enter_chooses_among_the_matches() -> None:
    assert pick("1" + ENTER, rows=MANY) == 0  # a digit chooses row 1 outright
    assert pick("r" + "o" + "w" + " " + "2" + ENTER, rows=MANY) is not None
    index = pick("w 17" + ENTER, rows=MANY)
    assert index == MANY.index("row 17")


def test_long_list_backspace_widens_the_filter_again() -> None:
    assert pick("zz" + BACKSPACE + BACKSPACE + ENTER, rows=MANY) == 0


def test_long_list_scrolls_to_rows_below_the_first_page() -> None:
    assert pick(DOWN * 10 + ENTER, rows=MANY) == 10
    assert pick(UP + ENTER, rows=MANY) == len(MANY) - 1


def test_short_list_letters_are_not_a_filter() -> None:
    assert pick("zz" + ENTER) == 0


# --- choice bar ----------------------------------------------------------------------------------


def test_bar_enter_chooses_the_first_word_by_default() -> None:
    assert choose(ENTER) == 0


def test_bar_arrows_move_and_wrap() -> None:
    assert choose(RIGHT + ENTER) == 1
    assert choose(LEFT + ENTER) == 3
    assert choose(RIGHT * 4 + ENTER) == 0


def test_bar_numbers_choose() -> None:
    assert choose("3") == 2


def test_bar_esc_closes() -> None:
    assert choose(ESC) is None
    assert choose(RIGHT + CTRL_C) is None


def test_bar_focus_argument_starts_there() -> None:
    assert choose(ENTER, ("Start", "Not now"), focus=1) == 1


# --- confirmation: No is focused ----------------------------------------------------------------


def test_confirm_enter_on_the_default_declines() -> None:
    assert confirm(ENTER) is False


def test_confirm_moving_to_yes_then_enter_confirms() -> None:
    assert confirm(RIGHT + ENTER) is True
    assert confirm(TAB + ENTER) is True


def test_confirm_moving_back_to_no_declines_again() -> None:
    assert confirm(RIGHT + LEFT + ENTER) is False


def test_confirm_the_yes_letter_confirms_at_once_in_either_case() -> None:
    assert confirm("y") is True
    assert confirm("Y") is True


def test_confirm_a_portuguese_owner_confirms_with_s_and_y_does_nothing() -> None:
    assert confirm("s", yes_keys=("s",)) is True
    assert confirm("y" + ENTER, yes_keys=("s",)) is False  # y is not yes here; Enter declines


def test_confirm_n_declines_at_once() -> None:
    assert confirm("n") is False


def test_confirm_esc_and_ctrl_c_decline() -> None:
    assert confirm(ESC) is False
    assert confirm(RIGHT + CTRL_C) is False


def test_confirm_any_other_key_is_not_a_yes() -> None:
    assert confirm("x" + ENTER) is False
    assert confirm("1" + ENTER) is False


# --- checklist -----------------------------------------------------------------------------------


def test_checklist_space_marks_and_enter_confirms() -> None:
    assert check(" " + DOWN + DOWN + " " + ENTER) == (0, 2)


def test_checklist_space_again_unmarks() -> None:
    assert check(" " + " " + ENTER) == ()


def test_checklist_numbers_mark_that_row() -> None:
    assert check("2" + ENTER) == (1,)
    assert check("1" + "3" + ENTER) == (0, 2)


def test_checklist_enter_without_marks_leaves_every_chat_in() -> None:
    assert check(ENTER) == ()


def test_checklist_esc_leaves_every_chat_in() -> None:
    assert check(" " + ESC) == ()


# --- the glyph tiers -----------------------------------------------------------------------------


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
def test_every_shape_runs_in_both_glyph_sets(glyphs: Glyphs) -> None:
    with menus(ENTER, glyphs, "mono") as m:
        assert m.pick_one("x", ROWS) == 0
    with menus(ENTER, glyphs, "mono") as m:
        assert m.choose("x", ("a", "b")) == 0


def test_the_default_factory_builds_the_menus_when_they_are_on() -> None:
    import io

    from pa.cli.keyboard import default_keyboard
    from pa.cli.main import build_ui

    class Tty(io.StringIO):
        encoding = "utf-8"

        def isatty(self) -> bool:
            return True

    profile = build_ui(Tty(), {"WT_SESSION": "x", "COLUMNS": "100"}).profile
    keyboard = default_keyboard(profile, True, None)
    assert keyboard is not None and isinstance(keyboard.menus, PtMenus)
