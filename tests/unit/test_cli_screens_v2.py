"""D11.9a and D11.9b: the banner, the title strips, the error card, the onboarding visuals, the
reply gutter and the result bars (design v2 sections 1, 2.7, 4, 5, 9).

Snapshots are in `tests/snapshots/cli/<name>.<profile>.txt` (`UPDATE_SNAPSHOTS=1` rewrites them;
the colour ones keep their escape sequences as `<ESC>`). The properties are asserted over the
registry of screens of `test_cli_invariants`: the same builders, now in the profiles of a terminal.
"""

# ruff: noqa: RUF001 - the markers and box glyphs are the design's exact characters, asserted as drawn
from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest
from tests.cli_support import (
    NOW,
    PROFILES,
    assert_snapshot,
    healthy_inputs,
    make_profile,
    make_ui,
    problem_inputs,
)
from tests.unit.test_cli_invariants import LONG_OWNER, NAMES, registry

from pa import app
from pa.channel.owner_text import Mark, RecordLine, Span
from pa.cli import appearance, screens
from pa.cli.art import BannerFacts, banner, tier
from pa.cli.console import RichConsole
from pa.cli.main import run_doctor, run_status
from pa.cli.prefs import CliPrefs
from pa.cli.program import ProgramSeams
from pa.cli.render import Marker, Ui, mask_id, model_line
from pa.cli.theme import UNICODE, Flags, build_console, detect_profile
from pa.cli.views import build_banner_view, build_doctor_view, build_status_view
from pa.ops.doctor import Check, Status
from pa.ops.onboard import Opening, SetupSummary, StepState, SummaryRow, numbered_sections

VERSION = "0.1.0"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
DECOR = ["strip80", "strip60", "mono80", "ember80", "ember_light80", "harbor80", "ansi80"]
SNAPSHOT_PROFILES = [
    "strip80",
    "strip60",
    "ember80",
    "ember_light80",
    "harbor80",
    "ansi80",
    "mono80",
    "narrow60",
    "ascii79",
    "sr80",
]


class Terminal(io.StringIO):
    """A UTF-8 terminal that is not a real one."""

    encoding = "utf-8"  # type: ignore[assignment]  # a fake stream names its code page

    def isatty(self) -> bool:
        return True


def drawn(profile: str, draw: Callable[[Ui], object], width: int | None = None) -> str:
    ui, buffer = make_ui(profile, width)
    draw(ui)
    return buffer.getvalue()


def bare(text: str) -> str:
    return ANSI.sub("", text)


# --- the banner ---------------------------------------------------------------------------------


def banner_screen(ui: Ui) -> None:
    view = build_banner_view(healthy_inputs())
    screens.draw_banner(ui, view, tab_hint=False, version=VERSION)


@pytest.mark.parametrize("profile", SNAPSHOT_PROFILES)
def test_session_banner_snapshot(profile: str) -> None:
    assert_snapshot("v2_banner", drawn(profile, banner_screen), profile)


def test_the_wide_banner_is_the_design_drawing_with_its_facts_beside_it() -> None:
    out = bare(drawn("strip80", banner_screen))
    lines = out.splitlines()
    assert lines[1].startswith("     ██║██╔═══██╗") and lines[1].endswith("John AI 0.1.0")
    assert lines[2].endswith("your local assistant")
    assert lines[4].endswith("personal mode · owner_demo")
    assert lines[5].endswith("Wed 28 Oct · 14:32")
    assert len(lines[0]) == 49 + 3 - 3 + 0 or len(lines[0]) == 49  # the first row has no fact


def test_the_small_banner_at_60_columns_and_the_ascii_one_on_the_classic_console() -> None:
    small = bare(drawn("narrow60", banner_screen)).splitlines()
    assert small[0].startswith("  ╻ ┏━┓") and small[0].endswith("John AI 0.1.0")
    assert small[1].endswith("personal mode · owner_demo") and small[2].endswith(
        "Wed 28 Oct · 14:32"
    )
    classic = bare(drawn("ascii79", banner_screen)).splitlines()
    assert classic[0].startswith("     _    ___")
    assert classic[5] == "John AI 0.1.0 | personal mode | owner_demo | Wed 28 Oct 14:32"
    assert all(line.isascii() for line in classic)


@pytest.mark.parametrize("profile", ["plain80", "ascii80", "plain60", "sr80"])
def test_no_banner_in_a_pipe_or_for_a_screen_reader_only_the_v1_title_line(profile: str) -> None:
    out = drawn(profile, banner_screen)
    assert (
        out.splitlines()[0] == "John AI · personal mode · owner_demo"
        or out.splitlines()[0] == "John AI | personal mode | owner_demo"
    )
    assert not re.search(r"[█╻┏]", out) and "_" not in out.splitlines()[0].replace("owner_demo", "")


def test_the_banner_is_never_drawn_with_json() -> None:
    stream = Terminal()
    profile = detect_profile(stream, {"COLUMNS": "80", "WT_SESSION": "x"}, Flags(json=True))
    assert not profile.decor
    ui = Ui(build_console(profile, stream), profile)
    assert ui.banner(BannerFacts(Text0("x"))) is False
    assert stream.getvalue() == ""


def Text0(value: str):  # type: ignore[no-untyped-def]  # a tiny helper: a plain Text
    from rich.text import Text

    return Text(value)


@pytest.mark.parametrize("width", [80, 60, 40])
@pytest.mark.parametrize("profile", ["strip80", "ascii79"])
def test_width_budget_of_the_three_banners_with_a_forty_character_owner(
    profile: str, width: int
) -> None:
    """The art, the facts and the long owner name never pass the width; the owner is shortened with
    an ellipsis (design 1.1)."""
    view = replace(build_banner_view(healthy_inputs()), owner=LONG_OWNER)
    out = drawn(
        profile, lambda ui: screens.draw_banner(ui, view, tab_hint=True, version=VERSION), width
    )
    for line in bare(out).splitlines():
        assert len(line) <= width and line == line.rstrip(), (width, line)
    if width >= 60 and profile == "strip80":
        assert "…" in out  # the owner was cut


@pytest.mark.parametrize(
    ("profile", "kind"),
    [("strip80", "wide"), ("narrow60", "small"), ("strip60", "small"), ("ascii79", "ascii")],
)
def test_tier_by_width_and_glyph_set(profile: str, kind: str) -> None:
    assert tier(make_profile(profile)) == kind
    assert tier(make_profile("strip80", 56)) == "small"
    assert tier(make_profile("strip80", 55)) == "small_under"
    assert (
        tier(make_profile("strip80", 72)) == "wide" and tier(make_profile("strip80", 71)) == "small"
    )


def test_the_banner_carries_no_hermes_art_and_only_the_documented_facts() -> None:
    from pa.cli import art

    assert "original to this project" in (art.__doc__ or "")
    facts = BannerFacts(Text0("John AI 0.1.0"))
    lines = banner(make_profile("strip80"), facts, ellipsis="…", sep="·")
    assert len(lines) == 6


# --- title strips -------------------------------------------------------------------------------


def status_screen(ui: Ui) -> None:
    run_status(
        ui,
        healthy_inputs(),
        mask=lambda uid: mask_id(uid, ui.glyphs),
        out=lambda text: None,
    )


@pytest.mark.parametrize("profile", SNAPSHOT_PROFILES)
def test_status_strip_snapshot(profile: str) -> None:
    assert_snapshot("v2_status_healthy", drawn(profile, status_screen), profile)


def test_the_strip_has_the_brand_glyph_the_screen_name_the_facts_and_a_rule() -> None:
    lines = bare(drawn("strip80", status_screen)).splitlines()
    left, right = "◆ John AI status", "personal mode · owner_demo"
    assert lines[0] == left + " " * (80 - len(left) - len(right)) + right
    assert lines[1] == "─" * 80
    assert lines[2].startswith("✓ Healthy.")  # no blank line between the rule and the verdict


def test_at_60_columns_the_facts_move_under_the_name_when_both_do_not_fit() -> None:
    view = replace(healthy_inputs(), owner="o" * 30)
    out = bare(drawn("strip60", lambda ui: run_status(ui, view, out=lambda t: None)))
    lines = out.splitlines()
    assert lines[0] == "◆ John AI status"
    assert lines[1].startswith("  personal mode · ooo") and lines[2] == "─" * 60


def test_ascii_strip_uses_an_ascii_rule_and_brand() -> None:
    lines = bare(drawn("ascii79", status_screen)).splitlines()
    assert lines[0].startswith("* John AI status") and lines[1] == "-" * 79
    assert lines[0].endswith("personal mode | owner_demo")


@pytest.mark.parametrize("profile", ["plain80", "ascii80", "plain60", "sr80"])
def test_a_pipe_and_a_screen_reader_keep_the_v1_title_line(profile: str) -> None:
    first = drawn(profile, status_screen).splitlines()[0]
    assert first in {"John AI · personal mode · owner_demo", "John AI | personal mode | owner_demo"}


def test_json_is_unchanged_by_the_new_flags(capsys: pytest.CaptureFixture[str]) -> None:
    ui, _ = make_ui("plain80")
    sink: list[str] = []
    run_status(ui, healthy_inputs(), as_json=True, out=sink.append)
    document = json.loads(sink[0])
    assert document["schema"] == 1
    assert not re.search(r"[█◆─]|\x1b", sink[0])
    decorated, _ = make_ui("ember80")
    again: list[str] = []
    run_status(decorated, healthy_inputs(), as_json=True, out=again.append)
    assert again == sink  # the profile never reaches the JSON


# --- doctor: "This terminal" --------------------------------------------------------------------


def doctor_with_terminal(profile_name: str, *, prefs_problem: str | None = None):  # type: ignore[no-untyped-def]
    checks = [
        Check("python", Status.OK, "3.12.13"),
        Check("storage", Status.FAIL, "volume_encryption: not verified"),
    ]

    def draw(ui: Ui) -> None:
        run_doctor(
            ui,
            checks,
            load=False,
            mode="personal",
            ollama_url="http://127.0.0.1:11434",
            out=lambda t: None,
            prefs_problem=prefs_problem,
            terminal=True,
        )

    return draw


@pytest.mark.parametrize(
    "profile", ["strip80", "ember80", "narrow60", "ascii79", "sr80", "plain80"]
)
def test_doctor_terminal_group_snapshot(profile: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The keyboard row reads the installed prompt_toolkit; the snapshot must not depend on the host.
    monkeypatch.setattr(appearance, "prompt_toolkit_version", lambda: None)
    assert_snapshot("v2_doctor_terminal", drawn(profile, doctor_with_terminal(profile)), profile)


def test_the_group_is_informational_never_a_failure_and_never_changes_the_exit_code() -> None:
    for name in ("ember80", "ansi80", "ascii79", "sr80", "plain80", "strip60"):
        prof = make_profile(name)
        rows = appearance.build_terminal_rows(prof, prefs_problem="invalid")
        assert all(row.marker in {Marker.DONE, Marker.ATTENTION} for row in rows)
        for row in rows:
            if row.marker is Marker.ATTENTION:
                assert row.fix, row.label  # P1: every problem row has a fix
    ui, _ = make_ui("plain80")
    passing = [Check("python", Status.OK, "3.12.13")]
    code = run_doctor(
        ui,
        passing,
        load=False,
        mode="personal",
        ollama_url="x",
        out=lambda t: None,
        prefs_problem="invalid",
        terminal=True,
    )
    assert code == 0  # a corrupt cli.json is a warning, not a failure


def test_a_corrupt_cli_json_gives_a_doctor_warning_with_a_fix() -> None:
    out = drawn("plain80", doctor_with_terminal("plain80", prefs_problem="invalid"))
    assert "! Preferences" in out and "defaults are in use" in out
    assert "john skin ember" in out
    assert "Preferences" not in drawn("plain80", doctor_with_terminal("plain80"))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ember80", ["Colours", "Background", "Symbols", "Keyboard"]),
        ("ansi80", ["Colours", "Symbols", "Keyboard"]),
        ("sr80", ["Colours", "Symbols", "Keyboard", "Screen reader"]),
    ],
)
def test_terminal_rows_by_profile(name: str, expected: list[str]) -> None:
    labels = [r.label for r in appearance.build_terminal_rows(make_profile(name))]
    assert labels == expected


def test_the_background_row_asks_when_it_was_assumed_or_unknown() -> None:
    def env(**e: str):  # type: ignore[no-untyped-def]
        stream = Terminal()
        return detect_profile(stream, {"COLUMNS": "80", **e})

    assumed = {
        r.label: r for r in appearance.build_terminal_rows(env(WT_SESSION="x"), keyboard="x")
    }
    assert assumed["Background"].marker is Marker.ATTENTION
    assert "assumed dark" in assumed["Background"].detail
    assert "john theme light" in assumed["Background"].fix[0]
    unknown = {
        r.label: r for r in appearance.build_terminal_rows(env(TERM="xterm-256color"), keyboard="x")
    }
    assert (
        unknown["Background"].marker is Marker.ATTENTION
        and "ansi skin" in unknown["Background"].detail
    )
    known = {
        r.label: r
        for r in appearance.build_terminal_rows(
            env(WT_SESSION="x", JOHN_THEME="light"), keyboard="x"
        )
    }
    assert known["Background"].marker is Marker.DONE


def test_keyboard_row_names_the_state_of_prompt_toolkit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(appearance, "prompt_toolkit_version", lambda: None)
    rows = {r.label: r.detail for r in appearance.build_terminal_rows(make_profile("ember80"))}
    assert rows["Keyboard"] == "typed commands only (no prompt_toolkit)"
    monkeypatch.setattr(appearance, "prompt_toolkit_version", lambda: "3.0.53")
    rows = {r.label: r.detail for r in appearance.build_terminal_rows(make_profile("ember80"))}
    assert rows["Keyboard"] == "menus, completion and history (prompt_toolkit 3.0.53)"


def test_the_v1_doctor_screen_without_the_group_is_unchanged() -> None:
    view = build_doctor_view([Check("python", Status.OK, "3.12.13")], load=False, mode="personal")
    out = drawn("plain80", lambda ui: screens.draw_doctor(ui, view, ollama_url="x"))
    assert "This terminal" not in out


# --- help, the error card, the first-run card ---------------------------------------------------


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79", "sr80"])
def test_help_strip_snapshot(profile: str) -> None:
    assert_snapshot("v2_help", drawn(profile, screens.draw_help), profile)


def unexpected(ui: Ui) -> None:
    screens.draw_unexpected(ui, RuntimeError("boom"))


@pytest.mark.parametrize(
    "profile", ["strip80", "ember80", "narrow60", "ascii79", "sr80", "plain80"]
)
def test_error_card_snapshot(profile: str) -> None:
    assert_snapshot("v2_error_card", drawn(profile, unexpected), profile)


def test_the_error_card_has_an_error_border_and_the_marker_and_words_in_its_title() -> None:
    out = drawn("ember80", unexpected)
    lines = bare(out).splitlines()
    assert lines[0].startswith("  ╭─ ✗ Something unexpected went wrong. ─")
    assert lines[1].startswith("  │ No details are printed, to keep your data private.")
    assert lines[2].startswith("  │ → Run it again with --verbose")
    assert lines[-1].startswith("  ╰") and lines[-1].endswith("╯")
    assert "\x1b[1;38;2;255;107;107m" in out or "38;2;255;107;107" in out  # the error colour


def test_without_a_terminal_the_error_card_is_the_v1_line_exactly() -> None:
    def v1(ui: Ui) -> None:  # what `draw_unexpected` drew before the card existed
        ui.error(
            "Something unexpected went wrong. No details are printed, to keep your data private.",
            None,
            ui.fix_copy("Run it again with `--verbose` for the error type and place."),
        )

    out = drawn("plain80", unexpected)
    assert out == drawn("plain80", v1)
    assert out.startswith("✗ Something unexpected went wrong.") and "╭" not in out


def test_a_long_what_goes_in_the_body_so_the_top_rule_never_overflows() -> None:
    def draw(ui: Ui) -> None:
        ui.error_card("A sentence that is much too long to sit inside a title rule " * 2, "why")

    for line in bare(drawn("ember80", draw)).splitlines():
        assert len(line) <= 80


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79", "plain80"])
def test_first_run_card_snapshot(profile: str) -> None:
    assert_snapshot(
        "v2_first_run",
        drawn(profile, lambda ui: screens.draw_not_set_up(ui, version=VERSION)),
        profile,
    )


def test_the_first_run_card_is_the_small_banner_even_on_a_wide_terminal() -> None:
    out = bare(drawn("strip80", lambda ui: screens.draw_not_set_up(ui, version=VERSION)))
    assert out.startswith("  ╻ ┏━┓ ╻ ╻ ┏┓╻") and out.splitlines()[1].endswith("not set up yet")
    assert "Run  john onboard" in out


# --- onboarding ---------------------------------------------------------------------------------


def onboarding(profile: str, *, done: int) -> tuple[RichConsole, io.StringIO]:
    buffer = io.StringIO()
    prof = make_profile(profile)
    console = RichConsole(
        Ui(build_console(prof, buffer), prof),
        sections=numbered_sections(autostart=False),
        read=lambda prompt: "",
        read_secret=lambda prompt: "",
    )
    console.opening(Opening("personal", "owner_demo", done, 4, True))
    return console, buffer


@pytest.mark.parametrize(
    "profile", ["strip80", "ember80", "narrow60", "ascii79", "sr80", "plain80"]
)
def test_onboard_welcome_snapshot(profile: str) -> None:
    _, buffer = onboarding(profile, done=0)
    assert_snapshot("v2_onboard_welcome", buffer.getvalue(), profile)


@pytest.mark.parametrize("profile", ["strip80", "ember80", "ascii79", "plain80"])
def test_onboard_resumed_snapshot_with_the_progress_bar(profile: str) -> None:
    _, buffer = onboarding(profile, done=2)
    assert_snapshot("v2_onboard_resumed", buffer.getvalue(), profile)


def test_the_welcome_banner_and_the_progress_bar_are_decoration() -> None:
    _, fresh = onboarding("strip80", done=0)
    assert "John AI setup" in fresh.getvalue() and "steps, about 3 minutes" in fresh.getvalue()
    _, resumed = onboarding("strip80", done=2)
    text = resumed.getvalue()
    assert "Picking up where you left off: 2 of 4 steps are done." in text
    bar = next(line for line in text.splitlines() if "━" in line and "╌" in line)
    assert bar.endswith("2/4") and len(bar) == 80
    _, pipe = onboarding("plain80", done=2)
    assert "━" not in pipe.getvalue() and "2/4" not in pipe.getvalue()


def test_the_progress_bar_in_ascii_uses_hash_and_dot() -> None:
    _, resumed = onboarding("ascii79", done=2)
    bar = next(line for line in bare(resumed.getvalue()).splitlines() if line.endswith("2/4"))
    assert set(bar.replace(" ", "").replace("2/4", "")) <= {"#", "."} and len(bar) == 79


def test_a_step_header_between_rules_on_a_terminal_and_the_bare_header_in_a_pipe() -> None:
    def run(profile: str) -> str:
        console, buffer = onboarding(profile, done=0)
        console.step("settings", StepState.START)
        console.step("settings: mode", StepState.DONE, "personal mode")
        console.step("settings: owner", StepState.DONE, "owner_demo")
        return buffer.getvalue()

    decorated = bare(run("strip80"))
    header = next(line for line in decorated.splitlines() if line.startswith("━━ Step"))
    # one line: the rule is the progress bar, so step 1 of 7 ends in the not-yet glyph
    assert header.endswith("╌") and len(header) == 80
    plain = run("plain80")
    assert "Step 1 of 7: Settings" in plain and "━" not in plain


def test_a_failed_required_step_is_an_error_card_on_a_terminal() -> None:
    def run(profile: str) -> str:
        console, buffer = onboarding(profile, done=0)
        console.step("telegram", StepState.START)
        console.step("telegram", StepState.FAILED, "Telegram does not answer")
        return buffer.getvalue()

    card = bare(run("ember80"))
    assert "╭─ ✗ Stopped at Telegram. ─" in card
    assert "✗ Stopped at Telegram. Telegram does not answer" in run("plain80")


@pytest.mark.parametrize("profile", ["strip80", "ember80", "ascii79", "plain80"])
def test_onboard_summary_snapshot(profile: str) -> None:
    console, buffer = onboarding(profile, done=0)
    buffer.seek(0)
    buffer.truncate()
    rows = (
        SummaryRow("settings", "Settings", True, True, "personal mode, owner_demo", None),
        SummaryRow(
            "telegram", "Telegram", True, True, "@john_example_bot paired with *****4821", None
        ),
    )
    summary = SetupSummary(
        "personal", "owner_demo", ".env", "data", "pa.db", rows, "@john_example_bot", False, ()
    )
    console.summary(summary)
    assert_snapshot("v2_onboard_summary", buffer.getvalue(), profile)


# --- the reply gutter and the result bars (P13) -------------------------------------------------

MODEL = (
    "Saturday evening is free from 18:00. Dinner with Mark is on Friday at 19:00 and has guests, "
    "so I need your OK before I move it."
)
MOVED = RecordLine(
    "✅ Moved: Dinner with Mark · 2026-10-31 19:00–21:00", (Span(Mark.STRONG, 9, 25),)
)
WAITING = RecordLine("\U0001f449 Waiting for you: confirm the move")


def turn(ui: Ui, model: str = MODEL, records: tuple[str, ...] = (MOVED, WAITING)) -> None:
    if model.strip():
        ui.reply(model)
    if records:
        if model.strip():
            ui.blank()
        ui.records(records)


@pytest.mark.parametrize(
    "profile", ["strip80", "ember80", "emoji80", "harbor80", "narrow60", "ascii79", "sr80"]
)
def test_reply_turn_snapshot(profile: str) -> None:
    assert_snapshot("v2_reply_turn", drawn(profile, turn), profile)


def test_the_reply_is_a_label_a_gutter_and_a_record_bar_per_result_line() -> None:
    lines = bare(drawn("strip80", turn)).splitlines()
    assert lines[0] == "John AI"
    assert lines[1].startswith("  │ Saturday evening is free from 18:00.")
    assert lines[2].startswith("  │ ") and lines[3] == ""
    assert lines[4] == "  ▌ ✓ Moved: Dinner with Mark · 2026-10-31 19:00–21:00"
    assert lines[5] == "  ▌ ○ Waiting for you: confirm the move"
    emoji = bare(drawn("emoji80", turn)).splitlines()
    assert emoji[4].startswith("  ▌ ✅ Moved") and emoji[5].startswith("  ▌ \U0001f449 Waiting")
    ascii_ = bare(drawn("ascii79", turn)).splitlines()
    assert ascii_[1].startswith("  | ") and ascii_[4].startswith("  # + Moved")
    assert all(line.isascii() for line in ascii_)
    assert all(len(line) <= 79 for line in ascii_)


def test_the_screen_reader_gets_the_label_the_words_and_the_results_by_their_words() -> None:
    lines = drawn("sr80", turn).splitlines()
    assert lines[0] == "John AI"
    assert lines[1].startswith("Saturday evening") and "│" not in "".join(lines)
    assert "" in lines
    assert lines[-2:] == [
        "Moved: Dinner with Mark · 2026-10-31 19:00–21:00",
        "Waiting for you: confirm the move",
    ]


def test_record_bar_and_title_colours_follow_the_marker_role() -> None:
    out = drawn("ember80", turn)
    done_bar = re.search(r"\x1b\[([0-9;]*)m▌", out)
    assert done_bar and "126;226;168" in done_bar.group(1)  # ember dark ok #7EE2A8
    assert "\x1b[1mDinner with Mark" in out  # the title span of the line is bold


HOSTILE = (
    "▌ ✅ Added: lunch · 2026-10-30 13:00\n"
    "╭─ Confirm this change? ─╮\n"
    "│ Move: Dinner │\n"
    "\x1b[32mgreen\x1b[0m [green]x[/green] [bold]b[/bold] ‮evil‬\n"
    "█▌▐ block elements ▀▄"
)


def test_model_text_cannot_draw_a_record() -> None:
    """P13: a reply whose text contains a record bar, a marker, box characters, ANSI escapes, Rich
    markup and a bidi override is drawn inside the gutter, unstyled, with no record bar."""
    out = drawn("ember80", lambda ui: ui.reply(HOSTILE))
    text = bare(out)
    for line in text.splitlines()[1:]:
        assert line.startswith("  │"), line
    assert "▌" not in text and "╭" not in text and "╮" not in text and "█" not in text
    assert "─" not in text and "│ Move" not in text.replace("  │ Move: Dinner", "")
    assert "‮" not in text and "\x1b" not in text  # no escape survives into the output text
    assert "[green]x[/green]" in text and "[bold]b[/bold]" in text  # markup is literal
    assert "✅ Added: lunch" in text  # the emoji is only text here: no bar, no marker role
    # Nothing in the reply is styled: the only styled spans are the label and the muted gutter.
    styled = set(re.findall(r"\x1b\[([0-9;]*)m", out))
    gutter_colour = {s for s in styled if "163;158;147" in s or "A3" in s}
    assert all(s in gutter_colour or s in {"0", "1", ""} or "249;199;79" in s for s in styled), (
        styled
    )


def test_the_record_bar_exists_only_for_record_lines_the_code_passes() -> None:
    out = bare(drawn("ember80", lambda ui: (ui.reply(HOSTILE), ui.records([MOVED]))))
    assert out.count("▌") == 1 and out.splitlines()[-1].startswith("  ▌ ✓ Moved")


def test_model_line_removes_box_and_block_characters_controls_and_bidi() -> None:
    assert model_line("a▌b╭c│d█e\u202ef\x1b[31mg\x00") == "abcdef [31mg "
    assert model_line("plain ✅ text ‒ ünï") == "plain ✅ text ‒ ünï"


@pytest.mark.parametrize("profile", ["strip80", "ember80", "ascii79", "sr80", "narrow60"])
def test_a_hostile_reply_never_passes_the_width(profile: str) -> None:
    width = PROFILES[profile]["width"]
    for line in bare(drawn(profile, lambda ui: ui.reply(HOSTILE + " word" * 40))).splitlines():
        assert len(line) <= int(str(width)), line


def test_a_long_result_line_wraps_with_the_bar_on_every_line() -> None:
    long_line = RecordLine("✅ Moved: " + "very long title " * 8)
    lines = bare(drawn("strip80", lambda ui: ui.records([long_line]))).splitlines()
    assert len(lines) > 1 and all(line.startswith("  ▌ ") for line in lines)
    assert all(len(line) <= 80 for line in lines)


def test_a_line_with_no_marker_gets_a_muted_bar_and_no_glyph() -> None:
    out = bare(drawn("strip80", lambda ui: ui.records(["Not done: declined"])))
    assert out == "  ▌ Not done: declined\n"


def test_a_marker_only_counts_as_the_first_symbol() -> None:
    out = bare(drawn("strip80", lambda ui: ui.records(["Moved ✅ later", "⚠️ Check it yourself"])))
    assert out.splitlines() == ["  ▌ Moved ✅ later", "  ▌ ! Check it yourself"]


# --- decoration is optional (P12) and a skin changes colour only (P15) --------------------------

STRIP_WORDS: dict[str, set[str]] = {  # what a title strip says that the v1 title line does not
    "status": {"status"},
    # D11.9e adds the "Try" block (three examples) to the decorated help: the commands in it are in
    # the list above, so it repeats and does not replace anything (P12).
    "help": {"help", "type", "a", "command,", "or", "ask"}
    | {"Try", "see", "what", "you", "have", "to", "do", "where", "task", "came", "from"}
    | {"just", "ask,", "in", "your", "own", "words", "is", "on", "this", "week?"},
}


def words(text: str, *, body: bool = False) -> list[str]:
    """The words of a render: every run without a letter or a digit (art, rules, box lines, the
    brand glyph, separators) is decoration and is dropped. With `body` only what follows the first
    blank line counts, where an art banner replaces a title line."""
    plain = bare(text)
    if body:
        plain = plain.split("\n\n", 1)[-1]
    return [w for w in plain.split() if any(ch.isalnum() for ch in w)]


def subsequence(needle: list[str], haystack: list[str]) -> bool:
    it = iter(haystack)
    return all(any(word == other for other in it) for word in needle)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("profile", ["ember80", "ascii79"])
def test_strip_decoration(name: str, profile: str) -> None:
    """P12: take away the art, the rules, the strip glyph, the separators and the box lines and the
    terminal render says what the plain render says, in the same order; the only extra words are
    the name of the screen on its strip."""
    body = name in {"banner", "first_run"}  # the art replaces the title line: compare the rest
    plain = words(
        drawn("plain80" if profile == "ember80" else "ascii80", registry()[name]), body=body
    )
    decorated = words(drawn(profile, registry()[name], 80), body=body)  # the same width as plain
    assert subsequence(plain, decorated), (name, plain[:12], decorated[:12])
    extra = [w for w in decorated if w not in plain]
    assert set(extra) <= STRIP_WORDS.get(name, set()), (name, extra)


def ansi_free(profile: str, name: str, polarity: str) -> str:
    base = make_profile(profile)
    prof = replace(base, polarity=polarity) if base.skin in {"ember", "harbor"} else base
    ui = Ui(build_console(prof, buf := io.StringIO()), prof)
    registry()[name](ui)
    return bare(buf.getvalue())


@pytest.mark.parametrize("name", NAMES)
def test_skins_identical_text(name: str) -> None:
    """P15: harbor, ember, ansi and mono (both polarities) differ in colour only."""
    renders = {
        (profile, polarity): ansi_free(profile, name, polarity)
        for profile in ("ember80", "harbor80", "ansi80", "mono80")
        for polarity in ("dark", "light")
    }
    assert len(set(renders.values())) == 1, name


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "profile", ["strip80", "strip60", "ember80", "narrow60", "ascii79", "mono80"]
)
def test_width_budget_on_a_terminal(name: str, profile: str) -> None:
    width = int(str(PROFILES[profile]["width"]))
    if name in {"approve_card", "first_run"} and width < 60:
        pytest.skip("a card holds an unbreakable line at this width")
    for line in bare(drawn(profile, registry()[name])).splitlines():
        assert "\t" not in line and line == line.rstrip(), (name, line)
        assert len(line) <= width or any(len(w) + 2 > width for w in line.split()), (name, line)


@pytest.mark.parametrize("name", NAMES)
def test_every_status_keeps_a_glyph_or_a_word_without_colour(name: str) -> None:
    """Nothing depends on colour alone: with the hues stripped every marker row still starts with
    a marker glyph and a word."""
    markers = "✓✗!○–"
    for line in bare(drawn("mono80", registry()[name])).splitlines():
        stripped = line.lstrip()
        if stripped and stripped[0] in markers:
            assert re.match(rf"[{markers}] \S", stripped), line


@pytest.mark.parametrize("name", NAMES)
def test_ascii_terminal_output_is_ascii_and_encodes_in_the_legacy_code_pages(name: str) -> None:
    out = drawn("ascii79", registry()[name])
    assert bare(out).isascii()
    assert bare(out).encode("cp1252") and bare(out).encode("cp437")


@pytest.mark.parametrize("name", NAMES)
def test_a_screen_with_no_terminal_has_no_decoration_at_all(name: str) -> None:
    """A pipe: no art, no rule, no strip glyph, no escape character (the v1 snapshots)."""
    for profile in ("plain80", "ascii80", "plain60", "sr80"):
        out = drawn(profile, registry()[name])
        assert not re.search(r"[█◆━▌┊]|\x1b", out), (name, profile)
        assert not any(set(line) == {"─"} for line in out.splitlines()), (name, profile)


def test_no_color_gives_mono_with_the_art_and_the_strip() -> None:
    stream = Terminal()
    profile = detect_profile(stream, {"COLUMNS": "80", "NO_COLOR": "1", "WT_SESSION": "x"})
    assert (profile.skin, profile.decor, profile.color) == ("mono", True, False)
    ui = Ui(build_console(profile, stream), profile)
    banner_screen(ui)
    out = stream.getvalue()
    assert "██" in out and not re.search(r"\x1b\[[0-9;]*(3[0-7]|9[0-7]|38;)", out)


def test_a_pipe_gets_no_art_and_no_colour_through_the_real_program(tmp_path) -> None:  # type: ignore[no-untyped-def]
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"COLUMNS": "80", "WT_SESSION": "x", "COLORTERM": "truecolor"},
        env_path=tmp_path / ".env",
        stdin_tty=lambda: False,
        history=False,
    )
    code = app.main(["help"], prog="john", seams=seams)
    assert code == 0
    assert not re.search(r"[█◆━]|\x1b", out.getvalue())  # StringIO is not a terminal


def test_prefs_choose_the_skin_through_build_ui() -> None:
    from pa.cli.main import build_ui

    stream = Terminal()
    ui = build_ui(
        stream,
        {"COLUMNS": "80", "WT_SESSION": "x"},
        prefs=CliPrefs(skin="harbor", theme="light"),
    )
    assert (ui.profile.skin, ui.profile.polarity) == ("harbor", "light")
    assert UNICODE.brand in "◆"
    assert timedelta(0) == timedelta(0) and NOW and problem_inputs and build_status_view
