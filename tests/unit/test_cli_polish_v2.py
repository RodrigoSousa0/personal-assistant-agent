"""D11.9e: the polish of the v2 terminal (overdue words, the reply time, the help examples, the
step hint, counted headings, the error card's pointer) and the screen gallery.

Every addition is decoration: it appears only where `Profile.decor` is true, and the pipe, `--json`
and the screen reader keep the exact v1 text (asserted below against the plain profiles).
"""

from __future__ import annotations

import importlib
import re
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from tests.cli_support import NOW
from tests.unit.test_cli_screens_v2 import bare, drawn, onboarding

from pa.cli import screens
from pa.cli.render import Ui, overdue_days
from pa.cli.views import TaskItem, TasksView
from pa.ops.onboard import StepState

DECOR = ["strip80", "ember80", "ember_light80", "harbor80", "mono80", "narrow60", "ascii79"]
QUIET = ["plain80", "ascii80", "plain60", "sr80"]


def late_tasks() -> TasksView:
    def task(n: int, due: date | None, state: str = "active", uncertain: bool = False) -> TaskItem:
        return TaskItem(f"obl_3f2a9c{n:02d}", state, due, "", uncertain, f"Task {n}")

    return TasksView(
        (task(1, date(2026, 10, 26)), task(2, date(2026, 10, 28)), task(3, date(2026, 10, 30))),
        (task(4, date(2026, 10, 20), "proposed", True),),
        0,
        0,
        False,
        NOW,
    )


# --- overdue words ------------------------------------------------------------------------------


def test_overdue_days_counts_whole_brussels_days_and_ignores_today_and_later() -> None:
    assert overdue_days(date(2026, 10, 26), NOW) == 2
    assert overdue_days(date(2026, 10, 28), NOW) is None  # today
    assert overdue_days(date(2026, 10, 30), NOW) is None
    assert overdue_days(None, NOW) is None
    assert overdue_days(date(1, 1, 1), NOW) is None  # an absurd date is not "overdue"
    assert overdue_days(date(2026, 10, 26), NOW.replace(tzinfo=None)) is None  # naive now


@pytest.mark.parametrize("profile", DECOR)
def test_a_past_due_date_reads_overdue_in_words_on_a_terminal(profile: str) -> None:
    out = bare(drawn(profile, lambda ui: screens.draw_tasks(ui, late_tasks())))
    assert "overdue 2d" in out and "overdue 8d (uncertain)" in out
    assert "Wed 28 Oct" not in out and "today" in out and "Fri 30 Oct" in out


def test_overdue_has_its_words_without_colour_and_a_warning_colour_with_it() -> None:
    mono = drawn("mono80", lambda ui: screens.draw_tasks(ui, late_tasks()))
    assert "overdue 2d" in mono and not re.search(r"\x1b\[[0-9;]*3[0-7]m", mono)
    ember = drawn("ember80", lambda ui: screens.draw_tasks(ui, late_tasks()))
    assert re.search(r"\x1b\[[0-9;]*m(overdue 2d)", ember)


@pytest.mark.parametrize("profile", QUIET)
def test_a_pipe_and_a_screen_reader_keep_the_v1_dates(profile: str) -> None:
    out = drawn(profile, lambda ui: screens.draw_tasks(ui, late_tasks()))
    assert "overdue" not in out and "Mon 26 Oct" in out


# --- the reply time -----------------------------------------------------------------------------


def test_the_reply_label_carries_the_turn_time_on_a_terminal_only() -> None:
    def draw(ui: Ui) -> None:
        ui.reply("Hello", NOW)

    assert bare(drawn("strip80", draw)).splitlines()[0] == "John AI  14:32"
    assert drawn("sr80", draw).splitlines()[0] == "John AI"
    assert drawn("plain80", draw).splitlines()[0] == "John AI"
    assert bare(drawn("ember80", lambda ui: ui.reply("Hello"))).splitlines()[0] == "John AI"
    assert "\x1b[" in drawn("ember80", draw)  # the time is muted, not plain


def test_a_reply_time_is_the_brussels_wall_time_across_a_clock_change() -> None:
    from datetime import UTC, datetime

    after = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET, after the clocks went back
    out = bare(drawn("strip80", lambda ui: ui.reply("x", after)))
    assert out.splitlines()[0] == "John AI  02:30"


# --- help, the error card, the tools headings, the step hint ------------------------------------


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79"])
def test_help_ends_with_three_things_to_try_on_a_terminal(profile: str) -> None:
    out = bare(drawn(profile, screens.draw_help))
    tail = out.rstrip().splitlines()[-4:]
    assert tail[0] == "Try" and "/tasks" in tail[1] and "what is on this week?" in tail[3]


@pytest.mark.parametrize("profile", QUIET)
def test_help_for_a_pipe_has_no_examples(profile: str) -> None:
    assert "Try" not in drawn(profile, screens.draw_help)


@pytest.mark.parametrize("profile", DECOR)
def test_the_error_card_says_where_to_read_more(profile: str) -> None:
    def draw(ui: Ui) -> None:
        ui.error_card("Telegram does not answer.", "No connection.", ui.fix_copy("Run `john run`"))

    out = bare(drawn(profile, draw))
    assert "More detail: john logs" in out
    assert out.rstrip().splitlines()[-1].lstrip().startswith(("╰", "+-", "`-", "└"))


@pytest.mark.parametrize("profile", QUIET)
def test_the_error_without_a_terminal_is_unchanged(profile: str) -> None:
    def draw(ui: Ui) -> None:
        ui.error_card("Telegram does not answer.", "No connection.", ui.fix_copy("Run `john run`"))

    assert "More detail" not in drawn(profile, draw)


def test_every_decorated_screen_stays_within_the_width() -> None:
    cases: dict[str, Callable[[Ui], object]] = {
        "tasks": lambda ui: screens.draw_tasks(ui, late_tasks()),
        "help": screens.draw_help,
        "reply": lambda ui: ui.reply("word " * 40, NOW),
        "error": lambda ui: ui.error_card("What " * 20, "Why " * 30, ui.fix_copy("Run `john x`")),
    }
    for name, draw in cases.items():
        for profile, width in (("strip80", 80), ("strip60", 60), ("ascii79", 79), ("narrow60", 60)):
            for line in bare(drawn(profile, draw, width)).splitlines():
                assert len(line) <= width and line == line.rstrip(), (name, profile, line)


def test_a_numbered_step_shows_its_place_and_how_to_change_it_later() -> None:
    def run(profile: str) -> str:
        console, buffer = onboarding(profile, done=0)
        console.step("telegram", StepState.START)
        console.step("telegram: bot", StepState.DONE, "found")
        return buffer.getvalue()

    text = bare(run("strip80"))
    assert "You can change this later with john onboard telegram" in text
    assert "━" in text and "Step 4 of 7" in text and "4/7" not in text  # D11.10: one count
    assert "later with" not in run("plain80") and "/7" not in run("plain80")
    ascii_text = run("ascii79")
    assert "You can change this later with john onboard telegram" in bare(ascii_text)
    assert all(len(line) <= 79 for line in bare(ascii_text).splitlines())


def test_tools_headings_carry_counts_on_a_terminal_only() -> None:
    from pa.ops.tools_catalog import Mark, SkillEntry, SourceEntry, ToolsOverview

    ov = ToolsOverview(
        "personal",
        "owner_demo",
        (
            SourceEntry("gmail", "accounts", "Gmail", Mark.OK, "connected", ("6 min",)),
            SourceEntry(
                "calendar", "accounts", "Google Calendar", Mark.OK, "connected", ("6 min",)
            ),
        ),
        (SkillEntry("travel", "built_in", True),),
        (),
    )
    assert "Sources (2)" in bare(drawn("strip80", lambda ui: screens.draw_tools(ui, ov)))
    assert "Skills (1)" in bare(drawn("strip80", lambda ui: screens.draw_tools(ui, ov)))
    plain = drawn("plain80", lambda ui: screens.draw_tools(ui, ov))
    assert "Sources\n" in plain and "(2)" not in plain


# --- the gallery --------------------------------------------------------------------------------


@pytest.fixture
def gallery():  # type: ignore[no-untyped-def]
    root = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(root))
    try:
        yield importlib.import_module("render_cli_gallery")
    finally:
        sys.path.remove(str(root))
        sys.modules.pop("render_cli_gallery", None)


def test_the_gallery_draws_every_screen_in_every_profile(gallery, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    out = tmp_path / "g.html"
    gallery.build(out)
    page = out.read_text(encoding="utf-8")
    for title in (
        "john: start, one turn",
        "john status",
        "john doctor",
        "john tools",
        "john sources",
        "/tasks",
        "/skills picker",
        "error card",
        "john --help",
        "john onboard: summary",
    ):
        assert title in page, title
    for _, label, _, _ in gallery.PROFILES:
        assert label in page
    assert not re.search(r"(src|href)=.?https?:", page) and "<link" not in page
    assert "\x1b" not in page


def test_ansi_to_html_keeps_text_and_styles_and_escapes_markup(gallery) -> None:  # type: ignore[no-untyped-def]
    html_out = gallery.ansi_to_html("\x1b[1;38;2;255;0;0m<b>x</b>\x1b[0m plain")
    assert "color:#ff0000" in html_out and "font-weight:700" in html_out
    assert "&lt;b&gt;x&lt;/b&gt;" in html_out and html_out.endswith(" plain")
