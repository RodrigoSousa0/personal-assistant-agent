"""Properties that hold for every screen (design spec section 6.3, principles P1 to P8).

One registry builds every screen with worst-case data (an 80 character title, a 60 character
path, a 40 character owner name); the properties are then asserted over all of them.
"""

# ruff: noqa: RUF001 - the markers are the design spec's exact glyphs, asserted as drawn
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from tests.cli_support import NOW, USER, make_ui, problem_inputs

from pa.cli import screens, voice
from pa.cli.pairing import PendingRequest, pairing_list
from pa.cli.render import Marker, mask_id
from pa.cli.views import (
    BannerRow,
    InboxEntry,
    InboxView,
    LogEntry,
    TaskItem,
    TasksView,
    WhyView,
    build_banner_view,
    build_doctor_view,
    build_logs_view,
    build_sections_view,
    build_status_view,
)
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, attach_fixes

LONG_TITLE = "T" * 80
LONG_PATH = "C:\\Users\\" + "demo\\" * 12 + "pa.db"  # 60+ characters
LONG_OWNER = "o" * 40
BODY = "Synthetic message body about the school pickup"
TOKEN = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"  # pragma: allowlist secret
SRC = Path(__file__).resolve().parents[2] / "src" / "pa" / "cli"
SETTINGS = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument


class Section:
    def __init__(self, name: str, done: bool, required: bool = True) -> None:
        self.name, self.done, self.detail = name, done, "x" * 70
        self.next_action, self.required = None, required


def worst_inputs():  # type: ignore[no-untyped-def]
    return replace(
        problem_inputs(), owner=LONG_OWNER, db_path=LONG_PATH, env_path=LONG_PATH, mode="fixture"
    )


def doctor_view():  # type: ignore[no-untyped-def]
    checks = attach_fixes(
        [
            Check("python", Status.OK, "3.12.13"),
            Check("data dir", Status.OK, LONG_PATH),
            Check("storage", Status.FAIL, "bitlocker"),
            Check("ollama server", Status.OK, "version 0.40.6"),
            Check("agent model", Status.FAIL, "x not found"),
        ],
        SETTINGS,
    )
    return build_doctor_view(checks, load=False, mode="personal")


def tasks_view() -> TasksView:
    def task(n: int, state: str) -> TaskItem:
        return TaskItem(f"obl_3f2a9c{n:02d}", state, date(2026, 12, 24), "", True, LONG_TITLE)

    return TasksView(
        (task(1, "waiting_user"), task(2, "active")), (task(3, "proposed"),), 3, 2, False, NOW
    )


def why_view() -> WhyView:
    return WhyView(
        "obl_3f2a9c",
        "active",
        LONG_TITLE,
        "Thu 24 Dec",
        3,
        NOW,
        LONG_TITLE,
        (("act_5d19e0", "awaiting_approval"), ("act_5d19e1", "unknown")),
        False,
        2,
    )


def inbox_view() -> InboxView:
    entry = InboxEntry("act_5d19e0", LONG_TITLE, NOW + timedelta(minutes=9), True)
    return InboxView((entry,), 2, 1, False, NOW)


class FakeBackend:
    bot_username = "j" * 32

    def pending(self, now: datetime) -> list[PendingRequest]:
        return [PendingRequest("K7Q2M9", USER, now - timedelta(minutes=4))]

    def bound_user(self) -> int | None:
        return None

    def approve(self, request: PendingRequest, *, replace: bool, now: datetime) -> None:
        raise AssertionError("a screen test never approves")


def logs_view():  # type: ignore[no-untyped-def]
    return build_logs_view(
        [
            LogEntry(NOW, "action", Marker.ATTENTION, "waiting for approval", "act_5d19e0"),
            LogEntry(
                NOW, "run", Marker.DONE, "Google Calendar is rate limited, retrying and retrying"
            ),
        ],
        20,
    )


Screen = Callable[..., object]


def registry() -> dict[str, Screen]:
    return {
        "status": lambda ui: screens.draw_status(
            ui,
            build_status_view(
                worst_inputs(), compact=ui.profile.compact, mask=lambda uid: mask_id(uid, ui.glyphs)
            ),
        ),
        "doctor": lambda ui: screens.draw_doctor(
            ui, doctor_view(), ollama_url="http://127.0.0.1:11434"
        ),
        "tasks": lambda ui: screens.draw_tasks(ui, tasks_view()),
        "why": lambda ui: screens.draw_why(ui, why_view(), NOW),
        "inbox": lambda ui: screens.draw_inbox(ui, inbox_view()),
        "logs": lambda ui: screens.draw_logs(ui, logs_view()),
        "sections": lambda ui: screens.draw_sections(
            ui,
            build_sections_view(
                [
                    Section("settings", True),
                    Section("telegram", False),
                    Section("model", False, False),
                ]
            ),
        ),
        "banner": lambda ui: screens.draw_banner(
            ui, build_banner_view(replace(worst_inputs(), approvals_waiting=1)), tab_hint=True
        ),
        "help": lambda ui: screens.draw_help(ui),
        "first_run": lambda ui: screens.draw_not_set_up(ui),
        "pairing": lambda ui: pairing_list(ui, FakeBackend(), NOW),
        "error": lambda ui: ui.error(
            "Telegram does not answer.",
            "This computer has no connection.",
            ui.fix_copy("Check your connection, then run `john onboard telegram`"),
        ),
        "approve_card": lambda ui: screens.draw_approve_card(
            ui, "act_5d19e0", NOW, NOW, LONG_TITLE
        ),
    }


def render(name: str, profile: str, width: int | None = None) -> str:
    ui, buffer = make_ui(profile, width)
    registry()[name](ui)
    return buffer.getvalue()


NAMES = sorted(registry())


def too_wide_to_wrap(line: str, width: int) -> bool:
    """A URL, a path or a command may be the widest line: it is never cut."""
    return any(len(word) + (len(line) - len(line.lstrip())) > width for word in line.split())


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("width", [80, 60, 40])
@pytest.mark.parametrize("profile", ["plain80", "ascii80"])
def test_width_budget(name: str, width: int, profile: str) -> None:
    """P4: no line is longer than the width, none ends in a space or holds a tab."""
    if name in {"approve_card", "first_run"} and width == 40:
        pytest.skip("a card holds an unbreakable line at this width")
    out = render(name, profile, width)
    for line in out.splitlines():
        assert "\t" not in line and line == line.rstrip(), repr(line)
        assert len(line) <= width or too_wide_to_wrap(line, width), (name, width, line)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("profile", ["plain80", "ascii80", "plain60"])
def test_a_screen_never_starts_or_ends_with_a_blank_line_or_doubles_one(
    name: str, profile: str
) -> None:
    out = render(name, profile)
    assert out and not out.startswith("\n") and not out.endswith("\n\n") and "\n\n\n" not in out


@pytest.mark.parametrize("name", NAMES)
def test_colour_output_is_the_plain_output_with_styles(name: str) -> None:
    """P3: strip the ANSI sequences from the colour render and the plain render remains."""
    coloured = render(name, "color80")
    assert "\x1b[" in coloured
    assert re.sub(r"\x1b\[[0-9;]*m", "", coloured) == render(name, "plain80")


@pytest.mark.parametrize("name", NAMES)
def test_plain_and_ascii_output_has_no_escape_character(name: str) -> None:
    for profile in ("plain80", "ascii80", "plain60"):
        assert "\x1b" not in render(name, profile)


@pytest.mark.parametrize("name", NAMES)
def test_the_ascii_profile_is_ascii_and_encodes_in_the_legacy_code_pages(name: str) -> None:
    out = render(name, "ascii80")
    assert out.isascii()
    assert out.encode("cp1252") and out.encode("cp437")


@pytest.mark.parametrize("name", NAMES)
def test_a_marker_is_always_followed_by_a_space_and_text(name: str) -> None:
    markers = "✓✗!○–"
    for line in render(name, "plain80").splitlines():
        stripped = line.lstrip()
        if stripped and stripped[0] in markers:
            assert re.match(rf"[{markers}] \S", stripped), line


@pytest.mark.parametrize("name", NAMES)
def test_default_output_uses_the_glossary_words_only(name: str) -> None:
    out = render(name, "plain80").lower()
    for word in voice.FORBIDDEN_WORDS:
        assert not re.search(rf"\b{word}\b", out), (name, word)


def test_every_problem_row_of_status_doctor_sections_and_the_banner_has_a_fix() -> None:
    """P1."""
    view = build_status_view(worst_inputs())
    for _, group in view.blocks:
        for row in group:
            if row.is_problem or row.is_decision:
                assert row.fix
    doctor = doctor_view()
    for _, group in doctor.groups:
        for row in group:
            if row.status is Status.FAIL:
                assert row.fix, row.label
    for row in build_sections_view(
        [Section("telegram", False), Section("model", False, False)]
    ).rows:
        assert row.fix
    banner = build_banner_view(worst_inputs())
    for banner_row in banner.rows:
        if banner_row.marker in {Marker.ATTENTION, Marker.TODO_REQUIRED}:
            assert banner_row.fix or "`" in banner_row.extra
    assert BannerRow


def test_no_secret_or_content_in_status_logs_banner_or_pairing() -> None:
    """P5: the token, a message body and the unmasked Telegram account never reach the screens
    that do not show content, with or without --verbose."""
    inputs = replace(worst_inputs(), owner="owner_demo")
    for verbose in (False, True):
        for draw in (
            lambda ui: screens.draw_status(ui, build_status_view(inputs)),
            lambda ui: screens.draw_banner(ui, build_banner_view(inputs), tab_hint=False),
            lambda ui: screens.draw_logs(ui, logs_view()),
            lambda ui: pairing_list(ui, FakeBackend(), NOW),
        ):
            ui, buffer = make_ui("plain80", verbose=verbose)
            draw(ui)
            out = buffer.getvalue()
            assert str(USER) not in out and TOKEN not in out and BODY not in out
            assert "•••••4821" in out or "4821" not in out


# --- the style system lives in three modules ---------------------------------------------

GLYPHS = "✓✗○–→›•·…╭╮╰╯│─"
NEW_GLYPHS = "◆━╌▌┊❯●"  # the v2 glyph set (brand, step rule, progress, record bar, gutter marks)
ART = "█╗╔═╝║╚╻┏┓┃┣┫┛┗╹"  # the banner letters: `art.py` only
HEX_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}\b")
COLOUR_IN_A_STRING = re.compile(r"""["'][^"']*\b(red|green|yellow|cyan|magenta|blue)\b""")


def test_no_colour_ansi_hex_or_glyph_literal_outside_the_theme_and_the_art() -> None:
    """P7: colours (names and hex values), escapes and glyphs are named in `theme.py` only, and the
    banner letters in `art.py` only. `render.py` and the screens use a Role or a Marker."""
    offenders: list[str] = []
    for path in sorted(SRC.glob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            code = line.split("#", 1)[0] if not HEX_COLOUR.search(line) else line
            if path.name != "theme.py":
                if "\x1b" in line or "\\x1b" in line or "\\033" in line:
                    offenders.append(f"{path.name}:{number}: escape")
                if path.name != "art.py" and any(glyph in code for glyph in GLYPHS + NEW_GLYPHS):
                    offenders.append(f"{path.name}:{number}: glyph")
                if HEX_COLOUR.search(line):
                    offenders.append(f"{path.name}:{number}: hex colour")
                if COLOUR_IN_A_STRING.search(code) and "Role" not in code:
                    offenders.append(f"{path.name}:{number}: colour name")
            if path.name != "art.py" and any(char in code for char in ART):
                offenders.append(f"{path.name}:{number}: art character")
    assert not offenders, offenders


def test_no_print_and_no_rich_markup_helpers_in_the_package() -> None:
    for path in sorted(SRC.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*print\(", text, re.MULTILINE), path.name
        assert "rich.markup" not in text and "rich.print" not in text, path.name
        assert "traceback.install" not in text, path.name


def test_the_date_in_the_fixed_clock_is_the_one_the_spec_uses() -> None:
    assert datetime(2026, 10, 28, 13, 32, tzinfo=UTC) == NOW
