"""D11.10: the layout polish found by rendering every screen at 80 columns.

Each test draws the real screen and reads the text, so a moved column or a broken command fails
here. The six product items and the three gallery items are numbered as in the brief.
"""

from __future__ import annotations

import importlib
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from tests.cli_support import NOW, healthy_inputs
from tests.unit.test_cli_screens_v2 import bare, drawn, onboarding

from pa import __version__
from pa.cli import parser, screens
from pa.cli.render import Ui
from pa.cli.session import skill_picker_rows
from pa.cli.theme import ASCII, UNICODE
from pa.cli.views import (
    InboxEntry,
    InboxView,
    TaskItem,
    TasksView,
    build_banner_view,
)
from pa.ops.onboard import StepState
from pa.ops.tools_catalog import (
    Mark,
    McpServerEntry,
    SkillEntry,
    SourceEntry,
    ToolsOverview,
)

PROFILES = ["plain80", "ascii80", "plain60", "ember80", "narrow60", "ascii79", "sr80"]
WIDTHS = [("plain80", 80), ("plain60", 60), ("plain80", 40), ("ember80", 80), ("narrow60", 60)]
COMMAND = re.compile(r"(?:/|john )(accept|dismiss|approve|deny)\b")


def _tasks(prefix: str = "obl_3f2a9c") -> TasksView:
    def task(n: int, state: str) -> TaskItem:
        return TaskItem(f"{prefix}{n:02d}", state, date(2026, 10, 30), "", False, f"Task {n}")

    return TasksView((task(1, "active"),), (task(4, "proposed"),), 0, 0, False, NOW)


def _inbox(prefix: str = "act_5d19e0") -> InboxView:
    entry = InboxEntry(f"{prefix}01", "Move Dinner with Mark", NOW.replace(hour=14), True)
    return InboxView((entry,), 0, 0, False, NOW)


def _draw(profile: str, width: int, draw: Callable[[Ui], object], *, session: bool) -> str:
    from tests.cli_support import make_ui

    ui, buffer = make_ui(profile, width, in_session=session)
    draw(ui)
    return bare(buffer.getvalue())


# --- 1. a command is never broken across lines --------------------------------------------------


@pytest.mark.parametrize("session", [True, False])
@pytest.mark.parametrize(("profile", "width"), WIDTHS)
@pytest.mark.parametrize("prefix", ["obl_3f2a9c", "obl_3f2a9c3f2a9c"])
def test_tasks_hint_keeps_each_command_with_its_id_on_one_line(
    profile: str, width: int, session: bool, prefix: str
) -> None:
    view = _tasks(prefix)
    out = _draw(profile, width, lambda ui: screens.draw_tasks(ui, view), session=session)
    shown = [line for line in out.splitlines() if COMMAND.search(line)]
    assert len(shown) == 2
    # The task is named by its handle, longer when two share it: `#3f2a9c04` in the session and,
    # because `#` starts a comment in a shell, `3f2a9c04` in a command printed for the shell.
    handle = r"#3f2a9c\w+" if session else r" 3f2a9c\w+"
    assert all(re.search(handle, line) for line in shown), out
    assert "Keep it" in out and "Drop it" in out and "or drop it with" not in out


@pytest.mark.parametrize("session", [True, False])
@pytest.mark.parametrize(("profile", "width"), WIDTHS)
@pytest.mark.parametrize("prefix", ["act_5d19e0", "act_5d19e05d19e0"])
def test_inbox_hint_keeps_each_command_with_its_id_on_one_line(
    profile: str, width: int, session: bool, prefix: str
) -> None:
    view = _inbox(prefix)
    out = _draw(profile, width, lambda ui: screens.draw_inbox(ui, view), session=session)
    shown = [line for line in out.splitlines() if COMMAND.search(line)]
    assert len(shown) == 2
    assert all(re.search(r"act_5d19e0\w*", line) for line in shown), out
    assert "Look at it" in out and "Refuse it" in out and ", or refuse it with" not in out


def test_the_hint_lines_read_label_then_command_with_the_labels_in_one_column() -> None:
    tasks = _draw("plain80", 80, lambda ui: screens.draw_tasks(ui, _tasks()), session=True)
    assert "  Keep it   /accept #3f2a9c04\n" in tasks
    assert "  Drop it   /dismiss #3f2a9c04\n" in tasks
    inbox = _draw("plain80", 80, lambda ui: screens.draw_inbox(ui, _inbox()), session=True)
    assert "  Look at it   /approve act_5d19e0\n" in inbox
    assert "  Refuse it    /deny act_5d19e0\n" in inbox
    shell = _draw("plain80", 80, lambda ui: screens.draw_tasks(ui, _tasks()), session=False)
    assert "  Keep it   john accept 3f2a9c04\n" in shell


def test_the_command_in_the_hint_is_drawn_as_a_command() -> None:
    ui, buffer = _ui("ember80", 80)
    screens.draw_tasks(ui, _tasks())
    keep = next(line for line in buffer.getvalue().splitlines() if "Keep it" in line)
    drop = next(line for line in buffer.getvalue().splitlines() if "/accept" in line)
    assert keep == drop  # the label and the command share one line
    sgr = re.findall(r"\x1b\[[0-9;]*m", keep)
    assert len(sgr) >= 4  # a muted label, then a command in its own colour


def _ui(profile: str, width: int, *, session: bool = True) -> Any:
    from tests.cli_support import make_ui

    return make_ui(profile, width, in_session=session)


# --- 2. help options line up --------------------------------------------------------------------


def test_every_help_option_description_starts_in_the_same_column() -> None:
    lines = parser.john_help().splitlines()
    start = lines.index("Options (before or after the command)") + 1
    options = []
    for line in lines[start:]:
        if not line:
            break
        options.append(line)
    assert len(options) == len(parser._OPTIONS)
    columns = {line.index(text) for line, (_, text) in zip(options, parser._OPTIONS, strict=True)}
    assert len(columns) == 1, options
    longest = max(len(flag) for flag, _ in parser._OPTIONS)
    assert columns == {2 + longest + 2}


# --- 3. one value column per screen -------------------------------------------------------------


def _overview() -> ToolsOverview:
    sources = (
        SourceEntry("gmail", "accounts", "Gmail", Mark.OK, "connected", ("6 min",)),
        SourceEntry("calendar", "accounts", "Google Calendar", Mark.OK, "connected", ("6 min",)),
        SourceEntry("web_search", "web", "", Mark.OK, "search_on"),
        SourceEntry("telegram", "control", "Telegram", Mark.OK, "paired", ("john_example_bot",)),
    )
    skills = (
        SkillEntry("travel", "built_in", True),
        SkillEntry("gift ideas", "by_john", True),
        SkillEntry("web search", "built_in", False, "no_key"),
    )
    mcp = (
        McpServerEntry("John AI context", True, ("calendar_busy",), key="context"),
        McpServerEntry("weather", False, (), key="weather"),
    )
    return ToolsOverview("personal", "owner_demo", sources, skills, mcp)


def _value_columns(out: str) -> set[int]:
    """The column where the value starts on every row that has a marker, a label and a value."""
    columns = set()
    for line in out.splitlines():
        match = re.match(r"^ {2}\S (\S+(?: \S+)*?) {2,}(\S)", line)
        if match and not line.lstrip().startswith(("→", "->")):
            columns.add(match.start(2))
    return columns


@pytest.mark.parametrize("profile", ["plain80", "plain60", "ember80", "narrow60", "ascii80"])
def test_tools_sources_and_mcp_start_every_value_in_one_column(profile: str) -> None:
    ov = _overview()
    for draw in (screens.draw_tools, screens.draw_sources, screens.draw_mcp):
        out = bare(drawn(profile, lambda ui, draw=draw: draw(ui, ov)))
        columns = _value_columns(out)
        assert len(columns) == 1, (draw.__name__, columns, out)


def test_the_tools_value_column_is_the_longest_label_on_the_screen_plus_one() -> None:
    out = bare(drawn("plain80", lambda ui: screens.draw_tools(ui, _overview())))
    row = next(line for line in out.splitlines() if "Google Calendar" in line)
    assert (
        row.index("connected") == 2 + 2 + len("Google Calendar") + 2
    )  # indent, marker, label, gap


LONG_NAME = "a-very-long-mcp-server-name-that-exceeds-what-any-column-can-hold"


def _with_long_name() -> ToolsOverview:
    ov = _overview()
    return replace(ov, mcp=(*ov.mcp, McpServerEntry(LONG_NAME, False, (), key="long")))


@pytest.mark.parametrize(("profile", "width"), [("plain80", 80), ("plain60", 60)])
def test_one_long_name_does_not_move_the_column_of_the_whole_screen(
    profile: str, width: int
) -> None:
    """Review: the column was the longest label on the screen, so one 62-character server name
    pushed every value to the middle of the screen and was cut anyway. Now it takes a line of
    its own and the other rows stay where they were."""
    for draw in (screens.draw_tools, screens.draw_mcp):
        plain = bare(drawn(profile, lambda ui, draw=draw: draw(ui, _overview())))
        long = bare(drawn(profile, lambda ui, draw=draw: draw(ui, _with_long_name())))
        assert _value_columns(long) == _value_columns(plain), draw.__name__
        assert all(len(line) <= width for line in long.splitlines()), draw.__name__
        if len(LONG_NAME) + 5 <= width:
            assert LONG_NAME in long, draw.__name__  # whole, not shortened


# --- 4. one progress line under a step ----------------------------------------------------------


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79"])
def test_a_step_header_prints_the_fraction_once_and_the_bar_spans_the_width(profile: str) -> None:
    console, buffer = onboarding(profile, done=0)
    buffer.seek(0)
    buffer.truncate()
    console.step("telegram", StepState.START)
    console.step("telegram: bot", StepState.DONE, "found")
    out = bare(buffer.getvalue())
    assert len(re.findall(r"\b4(?:/| of )7\b", out)) == 1, out
    assert "Step 4 of 7: Telegram" in out
    width = {"strip80": 80, "ember80": 80, "narrow60": 60, "ascii79": 79}[profile]
    lines = out.splitlines()
    header = next(i for i, line in enumerate(lines) if "Step 4 of 7: Telegram" in line)
    assert len(lines[header]) == width, out  # D11.11: the rule is the bar, one line
    assert not set(lines[header + 1]) <= set("━╌#. "), out  # no second bar under it


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79"])
def test_the_welcome_screen_keeps_its_count(profile: str) -> None:
    _, buffer = onboarding(profile, done=2)
    assert len(re.findall(r"\b2/4\b", bare(buffer.getvalue()))) == 1


# --- 5. the banner says "local" only when it is -------------------------------------------------


def test_the_banner_line_is_local_for_the_local_provider_and_not_for_the_hosted_one() -> None:
    def banner(inputs: Any) -> str:
        def draw(ui: Ui) -> None:
            screens.draw_banner(ui, build_banner_view(inputs), tab_hint=False)

        return bare(drawn("strip80", draw))

    assert "your local assistant" in banner(healthy_inputs())
    hosted = banner(replace(healthy_inputs(), hosted=True))
    assert "your assistant" in hosted and "local" not in hosted


def test_the_help_banner_never_says_local_because_it_cannot_know(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`john --help` is drawn before any settings file is read, so a provider the owner set in
    `.env` is invisible to it. It does not say where inference runs, whatever the environment
    holds; the session banner, which has the settings, does."""
    text, groups = parser.john_help(), [n for n, _ in parser.help_rows()]
    for value in ("anthropic", "ollama", None):
        if value is None:
            monkeypatch.delenv("PA_MODEL_PROVIDER", raising=False)
        else:
            monkeypatch.setenv("PA_MODEL_PROVIDER", value)
        out = bare(drawn("strip80", lambda ui: screens.draw_john_help(ui, text, groups)))
        assert "your assistant" in out and "your local assistant" not in out, value


# --- 6. the skills picker columns line up -------------------------------------------------------


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
def test_the_skills_picker_origin_starts_in_one_column_on_and_off(glyphs: Any) -> None:
    skills = [
        SkillEntry("travel", "built_in", True),
        SkillEntry("web search", "built_in", False, "no_key"),
        SkillEntry("gift ideas", "by_john", True),
    ]
    rows = skill_picker_rows(skills, glyphs)
    assert [row.index("built in") for row in rows[:2]] == [rows[0].index("built in")] * 2
    assert rows[2].index("by John AI") == rows[0].index("built in")
    assert rows[1].endswith("needs a key")


# --- 7. nothing else moves ----------------------------------------------------------------------


@pytest.mark.parametrize("profile", ["plain80", "ascii80", "sr80"])
def test_plain_profiles_keep_the_other_screens_as_they_were(profile: str) -> None:
    ov = _overview()
    tools = bare(drawn(profile, lambda ui: screens.draw_tools(ui, ov)))
    assert "Everything you set up works." in tools
    assert "\x1b" not in drawn(profile, lambda ui: screens.draw_tools(ui, ov))
    # drawn from the shell, so the hint names the shell form (D11.11 item 2)
    assert "Details: john sources, john skills, john mcp, john sites" in tools


# --- 8. the gallery shows the product -----------------------------------------------------------


@pytest.fixture
def gallery() -> Any:
    root = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(root))
    try:
        yield importlib.import_module("render_cli_gallery")
    finally:
        sys.path.remove(str(root))
        sys.modules.pop("render_cli_gallery", None)


def _screen(gallery: Any, title: str) -> str:
    for _, name, text in gallery.screens_for("ember80"):
        if name == title:
            return bare(text)
    raise AssertionError(title)


def test_the_gallery_doctor_runs_the_checks_a_real_run_returns(gallery: Any) -> None:
    out = _screen(gallery, "john doctor")
    for label in ("Time zones", "SQLite", "Data folder", "Secret store", "Ollama"):
        row = next(line for line in out.splitlines() if label in line)
        assert "not checked" not in row, row
    unchecked = [line for line in out.splitlines() if "not checked" in line]
    assert len(unchecked) == 2  # only the two checks that need the model


def test_the_gallery_banner_and_help_share_the_package_version(gallery: Any) -> None:
    assert __version__ == gallery.VERSION
    assert f"John AI {__version__}" in _screen(gallery, "john: start, one turn")
    assert f"John AI {__version__}" in _screen(gallery, "john --help")


def test_the_gallery_skills_picker_uses_the_sessions_own_rows(gallery: Any) -> None:
    out = _screen(gallery, "/skills picker")
    assert "built in" in out and "by John AI" in out
    assert "built_in" not in out and "by_john" not in out
    rows = [line for line in out.splitlines() if re.match(r"^\s+\S?\s*\d\s", line)]
    assert (
        len(rows) == 4
        and len({row.index("built in" if "built" in row else "by") for row in rows[:2]}) == 1
    )


def test_the_gallery_builder_still_writes_the_page(gallery: Any, tmp_path: Path) -> None:
    out = tmp_path / "g.html"
    gallery.build(out)
    page = out.read_text(encoding="utf-8")
    assert "Keep it" in page and "Look at it" in page
    assert "your local assistant" in page
