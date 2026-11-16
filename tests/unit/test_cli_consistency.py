"""D11.11: one name, one form, one line. Eight places where the terminal said the same thing in
two ways. Each test draws the real screen and reads the text; the items are numbered as in the
brief (`docs/slices/D11.11-cli-consistency.md`).
"""

from __future__ import annotations

import importlib
import re
import sys
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from tests.cli_support import NOW, make_ui, problem_inputs
from tests.unit.test_cli_screens_v2 import bare, drawn, onboarding

from pa import app
from pa.cli import parser, screens, views
from pa.cli.render import Ui
from pa.cli.session import task_picker_rows
from pa.cli.views import (
    TaskItem,
    TasksView,
    build_status_view,
)
from pa.ops.onboard import StepState, numbered_sections
from pa.ops.tools_catalog import Mark, McpServerEntry, SkillEntry, SourceEntry, ToolsOverview

DECOR = ["strip80", "ember80", "narrow60", "ascii79"]


def _draw(profile: str, draw: Callable[[Ui], object], *, session: bool, width: int | None = None):
    ui, buffer = make_ui(profile, width, in_session=session)
    draw(ui)
    return bare(buffer.getvalue())


# --- 1. a step is one line ----------------------------------------------------------------------


def _step_text(profile: str, name: str) -> str:
    console, buffer = onboarding(profile, done=0)
    buffer.seek(0)
    buffer.truncate()
    console.step(name, StepState.START)
    console.step(f"{name}: x", StepState.DONE, "found")
    return bare(buffer.getvalue())


def _rule_glyph(profile: str) -> str:
    return "=" if profile == "ascii79" else "━"


@pytest.mark.parametrize("profile", DECOR)
def test_a_step_is_one_line_that_holds_the_rule_and_the_whole_title(profile: str) -> None:
    out = _step_text(profile, "telegram")
    glyph = _rule_glyph(profile)
    holding = [line for line in out.splitlines() if glyph in line]
    assert len(holding) == 1, out
    assert "Step 4 of 7: Telegram" in holding[0]
    # the heavy part never ends inside the title: the rule starts right after it
    head = holding[0].index("Telegram") + len("Telegram")
    assert holding[0][head : head + 2] == f" {glyph}", holding[0]
    width = {"strip80": 80, "ember80": 80, "narrow60": 60, "ascii79": 79}[profile]
    assert len(holding[0]) == width


@pytest.mark.parametrize("profile", DECOR)
def test_the_heavy_part_of_the_step_line_grows_with_the_step(profile: str) -> None:
    glyph = _rule_glyph(profile)
    rest = "." if profile == "ascii79" else "╌"
    names = numbered_sections(autostart=False)
    shown = (_step_text(profile, name).splitlines() for name in names)
    # the doctor step prints nothing on its own here: it holds its rows until it ends
    lines = [ln for text in shown for ln in text if re.search(r"Step \d of 7", ln)]
    assert len(lines) >= 6, lines
    heavy = [line.count(glyph) for line in lines]
    assert heavy == sorted(heavy) and heavy[0] < heavy[-1], heavy
    assert lines[0].endswith(rest), lines[0]  # the rest of the line is the bar's "not yet" glyph
    assert rest not in lines[-1], lines[-1]  # the last step is all heavy


def test_the_screen_reader_step_prints_the_title_alone() -> None:
    out = _step_text("sr80", "telegram")
    assert "Step 4 of 7: Telegram" in out
    assert "━" not in out and "=" not in out and "╌" not in out


# --- 2. a hint speaks the form of the place it is printed in -------------------------------------

_SLASH = re.compile(r"(?<![\w/])/(sources|skills|mcp|sites|pause|resume)\b")
_JOHN = re.compile(r"\bjohn (sources|skills|mcp|sites|pause|resume)\b")


def _overview() -> ToolsOverview:
    sources = (
        SourceEntry("gmail", "accounts", "Gmail", Mark.OK, "connected", ("6 min",)),
        SourceEntry("telegram", "control", "Telegram", Mark.OK, "paired", ("john_example_bot",)),
    )
    skills = (SkillEntry("travel", "built_in", True),)
    mcp = (McpServerEntry("Notes", False, ("read_note",), key="notes", program="notes-server"),)
    return ToolsOverview("personal", "owner_demo", sources, skills, mcp, ())


def _hint_line(out: str, needle: str) -> str:
    return next(line for line in out.splitlines() if needle in line)


@pytest.mark.parametrize("width", [80, 60])
def test_the_mcp_details_hint_speaks_the_form_of_its_place(width: int) -> None:
    draw = lambda ui: screens.draw_mcp(ui, _overview())  # noqa: E731 - a one-line test seam
    session = _hint_line(_draw("plain80", draw, session=True, width=width), "Details")
    shell = _hint_line(_draw("plain80", draw, session=False, width=width), "Details")
    assert "/mcp <server>" in session and "john mcp" not in session
    assert "john mcp <server>" in shell and not _SLASH.search(shell)


@pytest.mark.parametrize("width", [80, 60])
def test_the_sources_hint_speaks_the_form_of_its_place(width: int) -> None:
    draw = lambda ui: screens.draw_sources(ui, _overview())  # noqa: E731
    session = _draw("plain80", draw, session=True, width=width)
    shell = _draw("plain80", draw, session=False, width=width)
    in_session = " ".join(session.split()[-16:])
    from_shell = " ".join(shell.split()[-16:])
    assert "/pause gmail" in in_session and "/sources gmail" in in_session
    assert not _JOHN.search(in_session)
    assert "john pause gmail" in from_shell and "john sources gmail" in from_shell
    assert not _SLASH.search(from_shell)


@pytest.mark.parametrize("width", [80, 60])
def test_the_tools_details_line_speaks_the_form_of_its_place(width: int) -> None:
    draw = lambda ui: screens.draw_tools(ui, _overview())  # noqa: E731
    session = " ".join(_draw("plain80", draw, session=True, width=width).split()[-16:])
    shell = " ".join(_draw("plain80", draw, session=False, width=width).split()[-16:])
    assert "/sources" in session and "/skills" in session and not _JOHN.search(session)
    assert "john sources" in shell and "john sites" in shell and not _SLASH.search(shell)


def test_the_mcp_detail_commands_name_the_form_of_their_place() -> None:
    ov = _overview()
    draw = lambda ui: screens.draw_mcp_server(ui, ov, "notes", NOW)  # noqa: E731
    session = _draw("plain80", draw, session=True)
    shell = _draw("plain80", draw, session=False)
    assert "/mcp disable notes" in session and "/mcp off notes" in session
    assert "john mcp disable notes" in shell and "john mcp off notes" in shell
    # forgetting a server exists in the shell only, so it is `john mcp forget` in both places
    assert "john mcp forget notes" in session and "john mcp forget notes" in shell


def test_a_shell_only_verb_keeps_its_shell_form_in_the_session() -> None:
    ui, _ = make_ui("plain80", in_session=True)
    for command in ("john mcp add x", "john mcp forget x", "john skills delete x"):
        assert ui.program(f"`{command}`") == f"`{command}`"
    assert ui.program("`john mcp notes`") == "`/mcp notes`"


# --- 3. the "Try" block is two columns ----------------------------------------------------------


@pytest.mark.parametrize("profile", ["strip80", "narrow60", "ember80"])
def test_every_explanation_of_the_try_block_starts_in_one_column(profile: str) -> None:
    out = _draw(profile, screens.draw_help, session=True)
    block = out[out.index("Try\n") :].splitlines()[1:4]
    assert len(block) == 3
    starts = {
        line.index(text)
        for line, text in zip(
            block,
            ("see what you have", "see where a task", "or just ask"),
            strict=True,
        )
    }
    assert len(starts) == 1, block
    longest = max(len(line.split("  ")[1]) for line in block)
    assert starts == {2 + longest + 2}, block


# --- 4. the picker words a due date as the list does --------------------------------------------


def _three_tasks() -> TasksView:
    def task(n: int, due: date | None) -> TaskItem:
        return TaskItem(f"obl_3f2a9c{n:02d}", "active", due, "", False, f"Task {n}")

    open_ = (task(1, date(2026, 10, 27)), task(2, date(2026, 10, 30)), task(3, None))
    return TasksView(open_, (), 0, 0, False, NOW)


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "plain80"])
def test_the_picker_and_the_list_hold_the_same_due_text(profile: str) -> None:
    view = _three_tasks()
    ui, buffer = make_ui(profile)
    screens.draw_tasks(ui, view)
    listed = bare(buffer.getvalue()).splitlines()
    picker = task_picker_rows(view.open, view.now, ui, minimal=False)
    for n, row in enumerate(picker, start=1):
        line = next(ln for ln in listed if f"#3f2a9c0{n}" in ln)
        due = re.split(r"\s{2,}", row.strip())[2]  # handle, state, due, title
        assert due in line, (due, line)
    if ui.profile.decor:  # the words the brief names, so the check cannot agree with itself
        for text, row in zip(("overdue 1d", "Fri 30 Oct", "no date"), picker, strict=True):
            assert text in row, picker


# --- 5. a task has one name ---------------------------------------------------------------------


@pytest.mark.parametrize("session", [True, False])
@pytest.mark.parametrize(("profile", "width"), [("plain80", 80), ("narrow60", 60)])
def test_the_unconfirmed_hint_names_the_task_by_the_handle_the_list_prints(
    profile: str, width: int, session: bool
) -> None:
    inputs = problem_inputs()
    view = build_status_view(inputs, compact=width < 72, mask=lambda uid: str(uid))
    out = _draw(profile, lambda ui: screens.draw_status(ui, view), session=session, width=width)
    flat = " ".join(out.split())
    # The handle the lists print; from the shell without its `#`, which a shell reads as a comment.
    assert "obl_3f2a9c" not in flat
    assert ("/why #3f2a9c" if session else "john why 3f2a9c") in flat


# --- 6. "+N more" explains itself once ----------------------------------------------------------


def _both_cut(open_more: int, proposed_more: int) -> TasksView:
    def task(n: int, state: str) -> TaskItem:
        return TaskItem(f"obl_3f2a9c{n:02d}", state, date(2026, 10, 30), "", False, f"Task {n}")

    return TasksView(
        (task(1, "active"),), (task(4, "proposed"),), open_more, proposed_more, False, NOW
    )


@pytest.mark.parametrize("session", [True, False])
@pytest.mark.parametrize(("profile", "width"), [("plain80", 80), ("strip80", 80), ("narrow60", 60)])
def test_both_groups_cut_explain_the_way_to_the_full_list_once(
    profile: str, width: int, session: bool
) -> None:
    out = _draw(
        profile, lambda ui: screens.draw_tasks(ui, _both_cut(3, 2)), session=session, width=width
    )
    flat = " ".join(out.split())
    assert flat.count("--all" if not session else "/tasks all") == 1, out
    more = [ln for ln in out.splitlines() if "more" in ln and "+" in ln]
    assert len(more) == 2 and "+3 more." in more[0] and more[1].strip() == "+2 more", more
    assert "lists every task" in more[0]


def test_one_cut_group_keeps_its_explanation() -> None:
    only_proposed = _draw(
        "plain80", lambda ui: screens.draw_tasks(ui, _both_cut(0, 2)), session=False
    )
    only_open = _draw("plain80", lambda ui: screens.draw_tasks(ui, _both_cut(3, 0)), session=False)
    assert "+2 more. john tasks --all lists every task." in only_proposed
    assert "+3 more. john tasks --all lists every task." in only_open


# --- 7. john --help lists the probes that exist -------------------------------------------------


def _developer_group(text: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index("Developer") + 1
    end = next(i for i in range(start, len(lines)) if lines[i] == "")
    return lines[start:end]


def test_the_help_names_every_probe_that_exists() -> None:
    group = " ".join(_developer_group(parser.john_help()))
    names = (*app.PROBES, *app.LIVE_PROBES, app.WHATSAPP_PROBE, app.CLAUDE_PROBE)
    missing = [name for name in names if not re.search(rf"\b{name}\b", group)]
    assert not missing, missing


def test_the_help_says_what_the_costly_and_account_probes_do() -> None:
    group = " ".join(line.strip() for line in _developer_group(parser.john_help()))
    assert re.search(r"claude: checks the Claude API; it costs money and asks first", group)
    assert "gmail, calendar, whatsapp: read your own accounts once" in group


def test_every_line_of_the_help_fits_80_columns() -> None:
    assert all(len(line) <= 80 for line in parser.john_help().splitlines())


def test_a_probe_the_help_does_not_name_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test above reads the registry, so a new probe fails it until the help names it."""
    monkeypatch.setattr(app, "PROBES", (*app.PROBES, "newprobe"))
    group = " ".join(_developer_group(parser.john_help()))
    assert "newprobe" in group, "the help is built from pa.app, so it cannot drift"


# --- 8. the gallery shows the hosted provider too ----------------------------------------------

HOSTED = ("hosted: session banner", "hosted: john status", "hosted: john doctor")


@pytest.fixture
def gallery() -> Iterator[Any]:
    root = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(root))
    try:
        yield importlib.import_module("render_cli_gallery")
    finally:
        sys.path.remove(str(root))
        sys.modules.pop("render_cli_gallery", None)


def test_the_gallery_holds_three_hosted_samples_that_never_say_local(gallery: Any) -> None:
    shown = {title: bare(text) for _, title, text in gallery.screens_for("ember80")}
    for title in HOSTED:
        assert title in shown, sorted(shown)
        # the data folder's own path (AppData\Local) is not a claim about the model
        lines = shown[title].lower().splitlines()
        text = "\n".join(line for line in lines if "data folder" not in line)
        assert "local" not in text and "this computer only" not in text, title
    assert "Claude API" in shown["hosted: john status"]
    assert "Claude API" in shown["hosted: john doctor"]
    assert "your assistant" in shown["hosted: session banner"]


def test_the_hosted_samples_are_built_from_the_hosted_inputs(gallery: Any) -> None:
    inputs = gallery.hosted_inputs()
    assert inputs.hosted is True and inputs.claude_model and inputs.hosted_key is True
    status = bare(drawn("ember80", lambda ui: gallery.hosted_status(ui)))
    assert "Claude API" in status and "Ollama" not in status


def test_the_gallery_tasks_picker_uses_the_sessions_own_rows(gallery: Any) -> None:
    shown = {title: bare(text) for _, title, text in gallery.screens_for("ember80")}
    assert "overdue 1d" in shown["/tasks picker"] and "overdue 1d" in shown["/tasks"]


# --- review: a command printed for the shell must survive the shell ------------------------------


def test_a_task_handle_in_a_shell_command_has_no_hash_and_names_the_same_task() -> None:
    """`#` starts a comment in PowerShell and in a POSIX shell: `john accept #3f2a9c04`, typed
    or pasted there, runs `john accept` with nothing after it. From the shell the hint prints
    the handle without `#`, which resolves to the same task; in the session `#` stays."""
    from tests.unit.test_cli_polish_v3 import _draw, _tasks

    view = _tasks()
    shell = _draw("plain80", 80, lambda ui: screens.draw_tasks(ui, view), session=False)
    typed = [line for line in shell.splitlines() if "john accept" in line or "john dismiss" in line]
    assert len(typed) == 2 and all("#" not in line for line in typed), shell
    assert "john accept 3f2a9c04" in shell
    session = _draw("plain80", 80, lambda ui: screens.draw_tasks(ui, view), session=True)
    assert "/accept #3f2a9c04" in session
    ids = [item.obligation_id for item in (*view.open, *view.proposed)]
    bare = views.resolve_prefix("3f2a9c04", ids)
    assert bare.full is not None and bare == views.resolve_prefix("#3f2a9c04", ids)


def test_the_status_fix_for_a_script_is_a_command_the_shell_runs_whole() -> None:
    fix = views.fix_to_json("Check the result yourself, then run `john why #3f2a9c`")
    assert fix["command"] == "john why 3f2a9c"


def test_a_sites_command_with_an_option_keeps_its_shell_form_in_the_session() -> None:
    """The session's `/sites` takes no options, so `/sites add <address> --every 12` would not
    work there."""
    from tests.cli_support import make_ui

    ui, _ = make_ui("plain80", 80, in_session=True)
    assert ui.program("`john sites add <address> --every 12`") == (
        "`john sites add <address> --every 12`"
    )
    assert ui.program("`john sites`") == "`/sites`"


def test_a_help_row_too_long_for_the_screen_keeps_its_indent_and_hangs_under_its_text() -> None:
    """At 60 columns every row that wrapped started at the left edge, the continuation too, so
    the groups could not be told from their rows. A row keeps its two spaces and the rest of
    its description continues under the description."""
    groups = [name for name, _ in parser.help_rows()]
    headings = {*groups, "Options (before or after the command)"}
    out = bare(drawn("narrow60", lambda ui: screens.draw_john_help(ui, parser.john_help(), groups)))
    lines = out.splitlines()
    body = lines[lines.index(groups[0]) : lines.index("Options (before or after the command)")]
    rows = [line for line in body if line and line not in headings]
    assert rows and all(line.startswith("  ") for line in rows), out
    assert all(len(line) <= 60 for line in lines)
    start = body.index("  skin [name]              Choose the colours: ember,")
    assert body[start + 1] == " " * 27 + "harbor, ansi or mono"
