"""The drawing helpers: formatters, safe text, layout, the 300 ms spinner rule.

Includes the rendering-safety tests of comparison item 12 (a title such as `[/bold]` or
`[link=...]` prints literally in plain and colour modes) and the width property of principle P4.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from tests.cli_support import NOW, make_ui

from pa.cli.render import (
    Column,
    Fix,
    Marker,
    Row,
    fmt_ago,
    fmt_clock,
    fmt_in,
    fmt_when,
    mask_id,
    plural,
    safe_text,
    short_id,
    shorten,
    shorten_path,
    strip_controls,
    t,
    wrap_text,
)
from pa.cli.theme import ASCII, UNICODE, Role

# --- formatters ---------------------------------------------------------------------------


def brussels(day: int, hour: int, minute: int = 0, month: int = 10) -> datetime:
    """A wall time in Brussels expressed as UTC (28 October 2026 is CET, UTC+1)."""
    return datetime(2026, month, day, hour - 1, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (brussels(28, 14, 41), "today 14:41"),
        (brussels(29, 9), "tomorrow 09:00"),
        (datetime(2026, 11, 6, 8, tzinfo=UTC), "Fri 6 Nov 09:00"),
        (date(2026, 12, 24), "Thu 24 Dec"),
        (date(2027, 12, 24), "Fri 24 Dec 2027"),
        (date(2026, 10, 28), "today"),
        (date(2026, 10, 29), "tomorrow"),
        (None, "no date"),
        (datetime(1, 1, 1, tzinfo=UTC), "date unclear"),
        (datetime(9999, 12, 31, 23, tzinfo=UTC), "date unclear"),
        (date(9999, 1, 1), "date unclear"),
    ],
)
def test_fmt_when(value: datetime | date | None, expected: str) -> None:
    assert fmt_when(value, NOW) == expected


def test_fmt_when_marks_uncertain_and_names_the_zone_only_in_the_repeated_hour() -> None:
    assert fmt_when(date(2026, 12, 24), NOW, uncertain=True) == "Thu 24 Dec (uncertain)"
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET, an hour later
    assert fmt_when(first, NOW).endswith("02:30 CEST")
    assert fmt_when(second, NOW).endswith("02:30 CET")
    assert "CET" not in fmt_when(brussels(28, 14), NOW)


def test_fmt_when_never_raises_on_naive_or_absurd_input() -> None:
    assert fmt_when(datetime(2026, 1, 1), NOW) == "date unclear"  # noqa: DTZ001 - on purpose
    assert fmt_when(date(2026, 1, 1), datetime(1, 1, 1, tzinfo=UTC)) == "date unclear"


@pytest.mark.parametrize(
    ("seconds", "ago", "ahead"),
    [
        (0, "just now", "now"),
        (12, "12 s ago", "in 12 s"),
        (360, "6 min ago", "in 6 min"),
        (3 * 3600, "3 h ago", "in 3 h"),
        (2 * 86400, "2 d ago", "in 2 d"),
    ],
)
def test_relative_times(seconds: int, ago: str, ahead: str) -> None:
    assert fmt_ago(NOW - timedelta(seconds=seconds), NOW) == ago
    assert fmt_in(NOW + timedelta(seconds=seconds), NOW) == ahead


def test_a_read_older_than_two_weeks_is_an_absolute_date() -> None:
    assert fmt_ago(NOW - timedelta(days=20), NOW) == "Thu 8 Oct"


def test_countdown_clock() -> None:
    assert (fmt_clock(292), fmt_clock(300), fmt_clock(5), fmt_clock(-3)) == (
        "4:52",
        "5:00",
        "0:05",
        "0:00",
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1234564821, "•••••4821"),  # ten digits: the last four
        (123456789, "•••••789"),  # nine digits: 40 percent is three
        (1234, "•••••4"),  # short ID: never more than 40 percent
        (12, "•••••"),
    ],
)
def test_mask_id_keeps_at_most_forty_percent(value: int, expected: str) -> None:
    assert mask_id(value, UNICODE) == expected
    assert mask_id(value, ASCII) == expected.replace("•", "*")


def test_short_ids_grow_until_unique() -> None:
    a = "obl_3f2a9c1111111111"
    b = "obl_3f2a9c2222222222"
    assert short_id(a) == "#3f2a9c"  # a task shows as its handle (D11.10)
    assert short_id(a, [a, b]) == "#3f2a9c1"
    assert short_id(b, [a, b]) == "#3f2a9c2"
    act = "act_3f2a9c1111111111"
    assert short_id(act) == "act_3f2a9c"  # other IDs keep their prefix
    assert short_id("plain") == "plain"[:6]
    assert short_id("obl_ab") == "#ab"


def test_plural() -> None:
    assert (plural(1, "task"), plural(2, "task"), plural(0, "entry", "entries")) == (
        "1 task",
        "2 tasks",
        "0 entries",
    )


def test_shorten_and_shorten_path_respect_the_width_in_cells() -> None:
    assert shorten("abcdefghij", 6, UNICODE) == "abcde…"
    assert shorten("abcdefghij", 6, ASCII) == "abc..."
    assert shorten("short", 6, UNICODE) == "short"
    assert shorten("日本語の名前です", 7, UNICODE).endswith("…")
    path = "C:\\Users\\demo\\AppData\\Local\\personal-assistant-agent\\pa.db"
    shortened = shorten_path(path, 30, UNICODE)
    assert len(shortened) <= 30 and shortened.startswith("C:\\") and shortened.endswith("\\pa.db")
    assert shorten_path(path, 200, UNICODE) == path
    assert len(shorten_path("/a/b/" + "x" * 80, 20, ASCII)) <= 20


def test_wrapping_never_cuts_a_url_or_a_command() -> None:
    url = "https://t.me/john_example_bot?start=K7Q2M9XD4T"
    lines = wrap_text(t("Open ", (url, Role.LINK), " now and press Start please"), 30)
    assert url in [line.plain.strip() for line in lines]
    assert all(len(line.plain) <= 30 or url in line.plain for line in lines)
    assert " ".join(line.plain for line in lines) == f"Open {url} now and press Start please"


# --- safe text ----------------------------------------------------------------------------

HOSTILE = [
    "[/bold]",
    "[bold]x[/bold]",
    "[link=http://example.invalid]y[/link]",
    "[red]x[/red] :smile:",
    "\x1b[31mred\x1b[0m",
    "line1\r\nline2\tx",
    "left\u202eright\u200b",
    "x" * 10_000,
]


@pytest.mark.parametrize("hostile", HOSTILE)
@pytest.mark.parametrize("profile", ["plain80", "ascii80", "color80", "plain60"])
def test_hostile_text_prints_literally_or_sanitised_and_never_raises(
    hostile: str, profile: str
) -> None:
    ui, buffer = make_ui(profile)
    ui.row(Marker.DONE, "Title", safe_text(hostile)[:200])
    ui.para(hostile[:300], indent=2)
    ui.table([Column("ID"), Column("Task", flex=True)], [["obl_1", hostile[:300]]])
    out = buffer.getvalue()
    if profile != "color80":
        assert "\x1b" not in out
    else:
        assert "\x1b[31mred" not in out  # the hostile escape is gone; only our own styles remain
    assert "\r" not in out and "\u202e" not in out and "\u200b" not in out
    if hostile.startswith("["):
        assert hostile.split("]")[0] in out or hostile[:3] in out  # literal, not consumed


def test_strip_controls_and_safe_text() -> None:
    assert strip_controls("a\x1b[1mb\x00c\n d") == "a [1mb c  d"
    assert safe_text("  many   spaces\tand\nlines  ") == "many spaces and lines"


def test_a_title_in_a_colour_render_is_not_styled_by_its_own_brackets() -> None:
    ui, buffer = make_ui("color80")
    ui.line(t("[red]danger[/red]"))
    out = buffer.getvalue()
    assert "[red]danger[/red]" in out
    assert "\x1b[31m" not in out


# --- layout -------------------------------------------------------------------------------


def test_rows_align_on_the_longest_label_and_wrap_a_long_detail_under_the_label() -> None:
    ui, buffer = make_ui("plain60")
    rows = [Row(Marker.DONE, "Search", "exact words"), Row(Marker.DONE, "Google Calendar", "ok")]
    width = ui.label_width(rows)
    ui.block("Sources", rows, label_width=width)
    ui.row(Marker.ATTENTION, "@john_example_bot", "paired with " + "x" * 50, label_width=18)
    lines = buffer.getvalue().splitlines()
    assert lines[1] == "  ✓ Search           exact words"
    assert lines[2] == "  ✓ Google Calendar  ok"
    assert lines[3] == "  ! @john_example_bot"
    assert lines[4] == "      paired with"


def test_fix_lines_sit_at_six_and_continue_at_eight() -> None:
    ui, buffer = make_ui("plain60")
    ui.row(
        Marker.FAILED,
        "Disk encryption",
        "Not verified",
        fix=[
            Fix(
                t(
                    "Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR to a "
                    "folder on an encrypted drive."
                )
            )
        ],
    )
    lines = buffer.getvalue().splitlines()
    assert lines[1].startswith("      → Turn on BitLocker")
    assert lines[2].startswith("        ") and not lines[2].startswith("         ")
    assert all(len(line) <= 60 for line in lines)


def test_blank_lines_never_double_and_never_lead() -> None:
    ui, buffer = make_ui()
    ui.blank()
    ui.line("a")
    ui.blank()
    ui.blank()
    ui.line("b")
    ui.blank()
    assert buffer.getvalue() == "a\n\nb\n"


def test_a_panel_is_the_spec_card_and_grows_for_a_url_only() -> None:
    ui, buffer = make_ui()
    ui.panel(
        [
            t("act_5d19e0", "  ", ("valid until today 14:41", Role.MUTED)),
            t("Reply to the school office: confirm Thursday pickup"),
        ],
        title="Approve this action?",
    )
    assert buffer.getvalue() == (
        "  ╭─ Approve this action? ─────────────────────────────────────╮\n"
        "  │ act_5d19e0  valid until today 14:41                        │\n"
        "  │ Reply to the school office: confirm Thursday pickup        │\n"
        "  ╰────────────────────────────────────────────────────────────╯\n"
    )
    ascii_ui, ascii_buffer = make_ui("ascii80")
    ascii_ui.panel([t("x")], title="Pair your Telegram account")
    assert ascii_buffer.getvalue().splitlines()[0] == (
        "  +- Pair your Telegram account -------------------------------+"
    )


def test_the_error_pattern_is_the_spec_three_parts() -> None:
    ui, buffer = make_ui()
    ui.error(
        "Telegram does not answer.",
        "This computer has no connection, or Telegram is down.",
        ui.fix_copy("Check your connection, then run `john onboard telegram`"),
    )
    assert buffer.getvalue() == (
        "✗ Telegram does not answer.\n"
        "  This computer has no connection, or Telegram is down.\n"
        "  → Check your connection, then run john onboard telegram\n"
    )


def test_commands_name_john_and_never_add_a_runner_in_front() -> None:
    ui, _ = make_ui()
    assert ui.cmd("onboard", "telegram").plain == "john onboard telegram"
    assert ui.cmd("run").plain == "john run"
    assert (
        ui.fix_copy("Run `john doctor` again  (it is quick)").plain
        == "Run john doctor again  (it is quick)"
    )
    assert ui.fix_copy("Nothing to do: John AI retries.").nothing


def test_title_is_cut_before_it_passes_the_width() -> None:
    ui, buffer = make_ui("plain60")
    ui.title("John AI", "personal mode", "o" * 80)
    (line,) = buffer.getvalue().splitlines()
    assert (
        len(line) <= 60 and line.startswith("John AI · personal mode · ooo") and line.endswith("…")
    )


def test_table_cuts_only_the_flexible_column() -> None:
    ui, buffer = make_ui("plain60")
    ui.table(
        [Column("ID"), Column("Due"), Column("Task", flex=True)],
        [["obl_3f2a9c", "Fri 6 Nov 09:00", "T" * 90]],
    )
    header, row = buffer.getvalue().splitlines()
    assert header.startswith("  ID") and len(row) <= 60
    assert "obl_3f2a9c  Fri 6 Nov 09:00  T" in row and row.endswith("…")


# --- the 300 ms spinner rule --------------------------------------------------------------


class FakeScheduler:
    """Records the timers a spinner arms; a test fires them by hand."""

    def __init__(self) -> None:
        self.armed: list[tuple[float, object]] = []
        self.cancelled = 0

    def __call__(self, delay: float, call):  # type: ignore[no-untyped-def]
        entry = (delay, call)
        self.armed.append(entry)
        scheduler = self

        class Handle:
            def cancel(self) -> None:
                scheduler.cancelled += 1

        return Handle()


class RecordingStatus:
    def __init__(self, log: list[str], label: str) -> None:
        self.log = log
        log.append(f"start {label}")

    def update(self, label: str) -> None:
        self.log.append(f"update {label}")

    def stop(self) -> None:
        self.log.append("stop")


def live_ui():  # type: ignore[no-untyped-def]
    ui, _ = make_ui()
    from dataclasses import replace

    ui.profile = replace(ui.profile, live=True)
    log: list[str] = []
    scheduler = FakeScheduler()
    ui.scheduler = scheduler
    ui.status_factory = lambda label: RecordingStatus(log, label)
    return ui, scheduler, log


def test_an_operation_under_300_ms_shows_no_spinner() -> None:
    ui, scheduler, log = live_ui()
    with ui.spinner("Checking the bot token with Telegram"):
        assert scheduler.armed[0][0] == pytest.approx(0.3)  # armed, not yet fired
    assert log == [] and scheduler.cancelled >= 1  # the timer was cancelled before it fired


def test_an_operation_over_300_ms_shows_exactly_one_spinner_then_removes_it() -> None:
    ui, scheduler, log = live_ui()
    with ui.spinner("Checking the bot token with Telegram"):
        scheduler.armed[0][1]()  # type: ignore[operator]  # the 300 ms timer fires
    assert log == ["start Checking the bot token with Telegram", "stop"]


def test_the_spinner_adds_elapsed_seconds_after_ten() -> None:
    ui, scheduler, log = live_ui()
    now = [0.0]
    ui.clock = lambda: now[0]
    with ui.spinner("Loading the model onto the GPU"):
        scheduler.armed[0][1]()  # type: ignore[operator]
        now[0] = 14.0
        scheduler.armed[-1][1]()  # type: ignore[operator]  # the one-second tick
    assert "update Loading the model onto the GPU · 14 s" in log


def test_without_a_live_terminal_nothing_animates() -> None:
    ui, buffer = make_ui()
    with ui.spinner("Checking"):
        pass
    assert buffer.getvalue() == ""


# --- the program name in a hint (D11.5) ---------------------------------------------------


def test_a_hint_names_john_however_this_process_was_started() -> None:
    """The `uv run ` inference is gone: whatever started this process, the owner types `john`."""
    ui, _ = make_ui()
    assert ui.program("Run `john run` first") == "Run `john run` first"
    assert not hasattr(ui, "prefix") and not hasattr(ui, "lead")


def test_inside_the_session_a_read_only_hint_is_a_slash_command() -> None:
    ui, _ = make_ui()
    assert ui.program("`john run`") == "`john run`"
    ui.in_session = True
    assert ui.program("`john run`") == "`john run`"
    assert ui.program("`john tasks`") == "`/tasks`"


def test_the_spinner_label_can_be_replaced_on_the_same_line() -> None:
    """H2b: the stage replaces the spinner's words; no new line, and the seconds stay."""
    ui, scheduler, log = live_ui()
    now = [0.0]
    ui.clock = lambda: now[0]
    with ui.spinner("Thinking") as set_label:
        set_label("model 1/8")  # before the spinner shows: it starts with the new words
        scheduler.armed[0][1]()  # type: ignore[operator]
        set_label("tool calendar 2/8")
        now[0] = 12.0
        scheduler.armed[-1][1]()  # type: ignore[operator]
    assert log == [
        "start model 1/8",
        "update tool calendar 2/8",
        "update tool calendar 2/8 · 12 s",
        "stop",
    ]


def test_a_non_live_terminal_ignores_a_label_change() -> None:
    ui, buffer = make_ui()
    with ui.spinner("Thinking") as set_label:
        set_label("model 1/8")
    assert buffer.getvalue() == ""
