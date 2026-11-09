"""D11.9d: the onboarding answers as menus (v2 section 3.7): only another way to answer.

The pinned question text is the menu's header, so the D3.18 question test still finds it; a menu
answer equals the typed one; without menus or without a terminal every question is the typed one
it always was. The WhatsApp checklist gives back the same rows as the typed `1 3`.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pa.cli.console import RichConsole
from pa.cli.render import Ui
from pa.cli.theme import build_console
from pa.ops import onboard
from pa.ops.onboard import OnboardContext, PlainConsole
from pa.ops.sources import ChatRow
from tests.cli_support import make_profile
from tests.keyboard_support import FakeMenus

SOURCES_QUESTION = onboard.SOURCES_QUESTION


def console(
    menus: FakeMenus | None, *, tty: bool = True, typed: list[str] | None = None
) -> tuple[RichConsole, io.StringIO, list[str]]:
    buffer = io.StringIO()
    profile = make_profile("strip80")
    ui = Ui(build_console(profile, buffer), profile)
    asked: list[str] = []
    script = list(typed or [])

    def read(prompt: str) -> str:
        asked.append(prompt)
        return script.pop(0) if script else ""

    return RichConsole(ui, read=read, stdin_tty=tty, menus=menus), buffer, asked


# --- confirm: the pinned question is the header --------------------------------------------


def test_a_default_yes_question_is_a_bar_with_yes_focused_and_the_pinned_text_as_header() -> None:
    menus = FakeMenus([0])
    rich, out, asked = console(menus)
    assert rich.confirm("Test it now? The first answer takes about 20 s.", default=True) is True
    kind, header, words = menus.shown[0]
    assert kind == "bar" and header == "Test it now? The first answer takes about 20 s."
    assert words == ("Yes", "No") and asked == []  # nothing typed was asked
    assert "Test it now? The first answer takes about 20 s. Yes" in out.getvalue()


def test_choosing_no_on_a_default_yes_bar_answers_no_and_esc_answers_no() -> None:
    for answer in (1, None):
        rich, _, _ = console(FakeMenus([answer]))
        assert rich.confirm("Start?", default=True) is False


def test_a_default_no_question_is_a_confirmation_with_no_focused() -> None:
    menus = FakeMenus([False])
    rich, out, asked = console(menus)
    assert rich.confirm(SOURCES_QUESTION, default=False) is False
    assert menus.shown[0][0] == "confirm" and menus.shown[0][2] == ("No", "Yes")
    assert menus.yes_keys == [("y",)] and asked == []
    assert SOURCES_QUESTION in out.getvalue() and out.getvalue().rstrip().endswith("No")


def test_the_optional_whatsapp_offer_stays_a_no_unless_the_owner_says_yes() -> None:
    menus = FakeMenus([True])
    rich, _, _ = console(menus)
    assert rich.confirm(onboard.WHATSAPP_QUESTION, default=False) is True
    rich, _, _ = console(FakeMenus([False]))
    assert rich.confirm(onboard.WHATSAPP_QUESTION, default=False) is False


# --- fallbacks: the typed question, word for word ------------------------------------------------


@pytest.mark.parametrize(("typed", "default", "expected"), [("", True, True), ("n", True, False)])
def test_without_menus_the_typed_question_is_asked_as_before(
    typed: str, default: bool, expected: bool
) -> None:
    rich, _, asked = console(None, typed=[typed])
    assert rich.confirm("Start?", default=default) is expected
    assert asked and asked[0].endswith(": ") and ("[Y/n]" if default else "[y/N]") in asked[0]


def test_without_a_terminal_menus_never_open_and_the_typed_answer_is_read() -> None:
    menus = FakeMenus([])
    rich, _, asked = console(menus, tty=False, typed=["y"])
    assert rich.confirm("Start?", default=False) is True
    assert menus.shown == [] and len(asked) == 1


# --- the WhatsApp checklist ---------------------------------------------------------------------


def chats() -> list[ChatRow]:
    return [
        ChatRow("ref_a", "wa_a41b77", False, 612, False),
        ChatRow("ref_b", "wa_3f2a9c", True, 410, False),
        ChatRow("ref_c", "wa_81c0de", False, 95, False),
        ChatRow("ref_d", "wa_9a1c33", True, 40, False),
    ]


def context_with(console_: object) -> OnboardContext:
    return cast(OnboardContext, SimpleNamespace(console=console_))


def test_the_checklist_returns_the_rows_the_typed_one_three_would() -> None:
    typed = PlainConsole(write=lambda text: None, read=lambda prompt: "1 3")
    by_typing = onboard._pick_exclusions(context_with(typed), chats())
    rich, _, _ = console(FakeMenus([(0, 2)]))
    by_menu = onboard._pick_exclusions(context_with(rich), chats())
    assert [row.ref for row in by_menu] == [row.ref for row in by_typing] == ["ref_a", "ref_c"]


def test_the_checklist_rows_are_busiest_first_with_kind_short_id_and_message_count() -> None:
    menus = FakeMenus([()])
    rich, _, _ = console(menus)
    assert onboard._pick_exclusions(context_with(rich), chats()) == ()
    kind, title, rows = menus.shown[0]
    assert kind == "checklist" and title == onboard.CHECKLIST_TITLE
    assert rows[0].startswith("chat  wa_a41b77") and "612 messages" in rows[0]
    assert rows[1].startswith("group wa_3f2a9c")
    assert all("@" not in row and "+" not in row for row in rows)  # a hashed reference only


def test_esc_on_the_checklist_leaves_every_chat_in() -> None:
    rich, _, _ = console(FakeMenus([()]))
    assert onboard._pick_exclusions(context_with(rich), chats()) == ()


def test_without_menus_the_typed_picker_runs_unchanged() -> None:
    rich_no_menus, _, asked = console(None, typed=["2"])
    context = context_with(rich_no_menus)
    chosen = onboard._pick_exclusions(context, chats())
    assert [row.ref for row in chosen] == ["ref_b"] and asked  # the typed question was asked


def test_a_console_without_the_checklist_method_is_the_typed_picker() -> None:
    plain = PlainConsole(write=lambda text: None, read=lambda prompt: "")
    assert not hasattr(plain, "check_many")
    assert onboard._pick_exclusions(context_with(plain), chats()) == ()


def test_typing_types_are_unchanged() -> None:
    rich, _, _ = console(None)
    assert not isinstance(cast(Any, rich)._menus, FakeMenus)
