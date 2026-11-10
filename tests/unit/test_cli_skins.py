"""D11.9a: the skins, the glyph tiers and the profile matrix (design v2 sections 1.2, 1.3, 5.1).

Contrast is recomputed from `theme.py`, not copied from the design, so a changed value that stops
being readable fails here. The profile matrix is tested row by row with the environment variables
the design names.
"""

from __future__ import annotations

import io
import re

import pytest
from rich.text import Text

from pa.cli.theme import (
    ASCII,
    DEFAULT_SKIN,
    RESULT_MARKERS,
    SKIN_NAMES,
    UNICODE,
    Flags,
    ResultKind,
    Role,
    build_console,
    detect_profile,
    palette,
    prompt_style,
    result_glyph,
    role_styles,
    theme_for,
)

ESC = "\x1b"
ROLES = [
    "brand1",
    "brand2",
    "brand3",
    "brand4",
    "accent",
    "accent2",
    "ok",
    "warn",
    "error",
    "muted",
    "id",
    "link",
    "border",
    "toolbar_bg",
    "toolbar_fg",
    "toolbar_key",
    "menu_bg",
    "menu_fg",
    "menu_sel_bg",
    "menu_sel_fg",
    "menu_meta",
]
NAMED = ("ember", "harbor")
POLARITIES = ("dark", "light")


class Stream(io.StringIO):
    def __init__(self, *, tty: bool = True, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty, self._encoding = tty, encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:  # type: ignore[override]  # a fake stream names its code page
        return self._encoding


def profile(env: dict[str, str] | None = None, *, tty: bool = True, platform: str = "linux", **kw):  # type: ignore[no-untyped-def]
    return detect_profile(
        Stream(tty=tty), {"COLUMNS": "100", **(env or {})}, platform=platform, **kw
    )


# --- the tables ------------------------------------------------------------------------------


def test_the_default_skin_is_ember_and_there_are_four() -> None:
    assert DEFAULT_SKIN == "ember"
    assert SKIN_NAMES == ("ember", "harbor", "ansi", "mono")


@pytest.mark.parametrize("skin", NAMED)
@pytest.mark.parametrize("polarity", POLARITIES)
def test_every_named_skin_has_every_role_in_hex_and_256(skin: str, polarity: str) -> None:
    table = palette(skin, polarity)
    assert sorted(table) == sorted(ROLES)
    for role, (hex_value, index) in table.items():
        assert re.fullmatch(r"#[0-9A-F]{6}", hex_value), (role, hex_value)
        assert 0 <= index <= 255, role


def _rgb_of_hex(value: str) -> tuple[int, int, int]:
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def _rgb_of_256(index: int) -> tuple[int, int, int]:
    """The xterm 256-colour table: 16 to 231 are a 6x6x6 cube, 232 to 255 a grey ramp."""
    if index < 16:
        raise AssertionError("the design never uses the 16 system colours in a skin")
    if index >= 232:
        grey = 8 + 10 * (index - 232)
        return grey, grey, grey
    cube = (0, 95, 135, 175, 215, 255)
    n = index - 16
    return cube[n // 36], cube[(n // 6) % 6], cube[n % 6]


def _luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# Windows Terminal's default dark background and white (design 1.2).
BACKGROUND = {"dark": (12, 12, 12), "light": (255, 255, 255)}
TEXT_ROLES = ("accent", "ok", "warn", "error", "muted", "id", "link")
ART_ROLES = ("brand1", "brand2", "brand3", "brand4", "accent2")
ON_SURFACE = (
    ("toolbar_fg", "toolbar_bg"),
    ("toolbar_key", "toolbar_bg"),
    ("menu_fg", "menu_bg"),
    ("menu_meta", "menu_bg"),
    ("menu_sel_fg", "menu_sel_bg"),
)


@pytest.mark.parametrize("skin", NAMED)
@pytest.mark.parametrize("polarity", POLARITIES)
@pytest.mark.parametrize("system", ("hex", "256"))
def test_skin_contrast(skin: str, polarity: str, system: str) -> None:
    """Text roles 4.5:1 on the terminal background, text on a surface 4.5:1, art 3:1. The same
    thresholds hold for the explicit 256-colour value of every role."""
    table = palette(skin, polarity)

    def rgb(role: str) -> tuple[int, int, int]:
        hex_value, index = table[role]
        return _rgb_of_hex(hex_value) if system == "hex" else _rgb_of_256(index)

    background = BACKGROUND[polarity]
    for role in TEXT_ROLES:
        assert ratio(rgb(role), background) >= 4.5, (skin, polarity, system, role)
    for role in ART_ROLES:
        assert ratio(rgb(role), background) >= 3.0, (skin, polarity, system, role)
    for fg, bg in ON_SURFACE:
        assert ratio(rgb(fg), rgb(bg)) >= 4.5, (skin, polarity, system, fg, bg)


# --- the profile matrix -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "system"),
    [
        ({"COLORTERM": "truecolor"}, "truecolor"),
        ({"COLORTERM": "24bit"}, "truecolor"),
        ({"WT_SESSION": "x"}, "truecolor"),
        ({"TERM_PROGRAM": "vscode"}, "truecolor"),
        ({"TERM_PROGRAM": "iTerm.app"}, "truecolor"),
        ({"TERM_PROGRAM": "WezTerm"}, "truecolor"),
        ({"TERM": "xterm-256color"}, "256"),
        ({"TERM": "xterm"}, "standard"),
        ({}, "standard"),
        ({"TERM": "xterm-256color", "COLORTERM": "truecolor"}, "truecolor"),  # first match wins
    ],
)
def test_colour_system(env: dict[str, str], system: str) -> None:
    assert profile(env).color_system == system


@pytest.mark.parametrize(
    ("env", "polarity", "source"),
    [
        ({"JOHN_THEME": "light"}, "light", "setting"),
        ({"JOHN_THEME": "dark", "COLORFGBG": "0;15"}, "dark", "setting"),  # a setting wins
        ({"COLORFGBG": "0;15"}, "light", "terminal"),
        ({"COLORFGBG": "15;0"}, "dark", "terminal"),
        ({"COLORFGBG": "0;7"}, "light", "terminal"),
        ({"COLORFGBG": "7;8"}, "dark", "terminal"),
        ({"COLORFGBG": "garbage"}, None, "unknown"),
        ({"WT_SESSION": "x"}, "dark", "assumed"),
        ({"WT_SESSION": "x", "COLORFGBG": "0;15"}, "light", "terminal"),
        ({"JOHN_THEME": "auto"}, None, "unknown"),
        ({}, None, "unknown"),
    ],
)
def test_polarity(env: dict[str, str], polarity: str | None, source: str) -> None:
    found = profile(env)
    assert (found.polarity, found.polarity_source) == (polarity, source)


@pytest.mark.parametrize(
    ("env", "kwargs", "skin"),
    [
        ({"WT_SESSION": "x"}, {}, "ember"),  # truecolor and dark assumed: the default skin
        ({"WT_SESSION": "x", "JOHN_SKIN": "harbor"}, {}, "harbor"),
        ({"WT_SESSION": "x", "JOHN_SKIN": "ansi"}, {}, "ansi"),
        ({"WT_SESSION": "x", "JOHN_SKIN": "mono"}, {}, "mono"),
        ({"WT_SESSION": "x", "JOHN_SKIN": "nonsense"}, {}, "ember"),
        ({"TERM": "xterm-256color"}, {}, "ansi"),  # 256 colours but the background is not known
        ({"TERM": "xterm-256color", "COLORFGBG": "0;15"}, {}, "ember"),
        ({"TERM": "xterm"}, {}, "ansi"),  # 16 colours
        ({"WT_SESSION": "x", "NO_COLOR": "1"}, {}, "mono"),
        ({"WT_SESSION": "x"}, {"tty": False}, "mono"),  # a pipe
        ({"TERM": "dumb"}, {}, "mono"),
        ({"WT_SESSION": "x", "JOHN_SCREEN_READER": "1"}, {}, "mono"),
        ({}, {"platform": "win32"}, "ansi"),  # the classic console: ansi, through Win32
        (
            {"TERM": "xterm-256color", "COLORFGBG": "0;15", "FORCE_COLOR": "1"},
            {"tty": False},
            "ember",
        ),
    ],
)
def test_skin_used(env: dict[str, str], kwargs: dict[str, object], skin: str) -> None:
    assert profile(env, **kwargs).skin == skin  # type: ignore[arg-type]


def test_the_legacy_console_gets_the_ansi_skin_even_when_a_named_one_is_chosen() -> None:
    legacy = detect_profile(Stream(), {"COLUMNS": "100", "JOHN_SKIN": "harbor"}, platform="win32")
    assert legacy.legacy and legacy.skin == "ansi"
    assert not profile({"ANSICON": "1"}, platform="win32").legacy  # a VT hint: not the legacy one


@pytest.mark.parametrize(
    ("env", "kwargs", "emoji"),
    [
        ({"WT_SESSION": "x"}, {"platform": "win32"}, True),
        ({"TERM_PROGRAM": "vscode"}, {}, True),
        ({"TERM_PROGRAM": "iTerm.app"}, {}, True),
        ({"TERM_PROGRAM": "WezTerm"}, {}, True),
        ({"LANG": "en_US.UTF-8"}, {}, True),
        ({"LC_ALL": "pt_PT.utf8"}, {}, True),
        ({"LC_ALL": "C", "LANG": "en_US.UTF-8"}, {}, False),  # LC_ALL decides
        ({"LANG": "C"}, {}, False),
        ({}, {}, False),
        ({"LANG": "en_US.UTF-8"}, {"platform": "win32"}, False),  # no VT hint: the classic console
        ({"WT_SESSION": "x", "JOHN_SCREEN_READER": "1"}, {}, False),
        ({"WT_SESSION": "x", "JOHN_ASCII": "1"}, {}, False),
        ({"WT_SESSION": "x"}, {"tty": False}, False),
        ({"LANG": "en_US.UTF-8", "TERM": "dumb"}, {}, False),
    ],
)
def test_emoji_tier(env: dict[str, str], kwargs: dict[str, object], emoji: bool) -> None:
    assert profile(env, **kwargs).emoji is emoji  # type: ignore[arg-type]


def test_screen_reader_from_the_environment_the_flag_and_the_saved_choice() -> None:
    class Saved:
        skin = None
        theme = "auto"
        screen_reader = True

    assert profile({"JOHN_SCREEN_READER": "1"}).screen_reader
    assert not profile({"JOHN_SCREEN_READER": "0"}).screen_reader
    found = detect_profile(Stream(), {"COLUMNS": "100"}, Flags(screen_reader=True))
    assert found.screen_reader and not found.decor
    assert profile(prefs=Saved()).screen_reader  # type: ignore[arg-type]


def test_saved_preferences_choose_the_skin_and_the_polarity_and_the_environment_wins() -> None:
    class Saved:
        skin = "harbor"
        theme = "light"
        screen_reader = False

    base = {"WT_SESSION": "x"}
    found = profile(base, prefs=Saved())  # type: ignore[arg-type]
    assert (found.skin, found.polarity) == ("harbor", "light")
    over = profile({**base, "JOHN_SKIN": "ember", "JOHN_THEME": "dark"}, prefs=Saved())  # type: ignore[arg-type]
    assert (over.skin, over.polarity) == ("ember", "dark")


@pytest.mark.parametrize(
    ("kwargs", "env", "decor"),
    [
        ({}, {}, True),
        ({"tty": False}, {}, False),  # a pipe: no art, no strip, no colour
        ({}, {"TERM": "dumb"}, False),
        ({}, {"JOHN_SCREEN_READER": "1"}, False),
        ({}, {"NO_COLOR": "1"}, True),  # NO_COLOR keeps the art and the strip, drops the hue
        ({}, {"JOHN_ASCII": "1"}, True),
        ({"platform": "win32"}, {}, True),  # the classic console still gets the ASCII banner
    ],
)
def test_decoration_is_for_a_terminal_only(
    kwargs: dict[str, object], env: dict[str, str], decor: bool
) -> None:
    assert profile(env, **kwargs).decor is decor  # type: ignore[arg-type]


def test_json_never_draws_decoration() -> None:
    found = detect_profile(Stream(), {"COLUMNS": "100"}, Flags(json=True))
    assert not found.decor


# --- the Rich theme -----------------------------------------------------------------------------


def render(prof_env: dict[str, str], **kw: object) -> str:
    stream = Stream()
    prof = detect_profile(stream, {"COLUMNS": "80", **prof_env}, **kw)  # type: ignore[arg-type]
    console = build_console(prof, stream)
    console.print(
        Text.assemble(("a", Role.ACCENT.value), ("b", Role.OK.value), ("c", Role.MUTED.value)),
        soft_wrap=True,
    )
    return stream.getvalue()


def test_a_named_skin_draws_true_colour_on_a_truecolor_terminal() -> None:
    # The platform is named: with the host's own, Windows saw no VT hint in this environment,
    # took it for the legacy console and drew the ansi skin, so the test could not pass there.
    out = render({"COLORTERM": "truecolor", "JOHN_THEME": "dark"}, platform="linux")
    assert f"{ESC}[1;38;2;249;199;79m" in out  # ember dark accent #F9C74F, bold
    assert f"{ESC}[38;2;126;226;168m" in out  # ok #7EE2A8


def test_windows_terminal_draws_true_colour_and_the_legacy_console_does_not() -> None:
    modern = render({"WT_SESSION": "synthetic", "JOHN_THEME": "dark"}, platform="win32")
    assert f"{ESC}[1;38;2;249;199;79m" in modern
    legacy = render({"COLORTERM": "truecolor", "JOHN_THEME": "dark"}, platform="win32")
    assert "38;2;" not in legacy and "38;5;" not in legacy


def test_a_named_skin_draws_its_explicit_256_value_on_a_256_terminal() -> None:
    out = render({"TERM": "xterm-256color", "JOHN_THEME": "light"})
    assert f"{ESC}[1;38;5;94m" in out  # ember light accent: 256 value 94, bold
    assert f"{ESC}[38;5;22m" in out  # ok: 22 (not the nearest match to the hex)
    assert "38;2;" not in out


def test_the_ansi_skin_is_the_v1_palette() -> None:
    out = render({"TERM": "xterm"})
    assert f"{ESC}[1;36m" in out and f"{ESC}[32m" in out and f"{ESC}[2m" in out
    assert "38;5;" not in out and "38;2;" not in out


def test_mono_has_no_hue_and_never_dims() -> None:
    out = render({"TERM": "xterm", "NO_COLOR": "1"})
    assert f"{ESC}[1m" in out
    assert not re.search(rf"{ESC}\[[0-9;]*(3[0-7]|9[0-7]|38;)", out)
    assert f"{ESC}[2m" not in out


def test_a_pipe_has_no_escape_character_in_any_skin() -> None:
    for skin in SKIN_NAMES:
        stream = Stream(tty=False)
        prof = detect_profile(stream, {"COLUMNS": "80", "JOHN_SKIN": skin, "WT_SESSION": "x"})
        build_console(prof, stream).print(Text("x", style=Role.ACCENT.value), soft_wrap=True)
        assert ESC not in stream.getvalue(), skin


def test_every_role_has_a_style_in_every_profile() -> None:
    for env in ({}, {"WT_SESSION": "x"}, {"NO_COLOR": "1"}, {"TERM": "xterm-256color"}):
        styles = role_styles(profile(env))
        assert set(styles) == set(Role)
        assert theme_for(profile(env)).styles  # builds


def test_prompt_style_comes_from_the_same_role_table() -> None:
    """The prompt_toolkit classes use the same hex values as the Rich theme (one table, two
    renderers, v2 section 1.2); `ansi` and `mono` mark the selected row with reverse video."""
    ember = prompt_style("ember", "dark")
    assert palette("ember", "dark")["toolbar_bg"][0] in ember["bottom-toolbar"]
    assert palette("ember", "dark")["menu_sel_bg"][0] in ember["completion-menu.completion.current"]
    assert palette("ember", "dark")["accent"][0] in ember["prompt"]
    for plain in (prompt_style("ansi", None), prompt_style("mono", "dark")):
        assert "reverse" in plain["completion-menu.completion.current"]
        assert "reverse" in plain["bottom-toolbar"]
        assert "#" not in "".join(plain.values())


# --- glyphs -------------------------------------------------------------------------------------


def test_the_new_glyphs_are_one_cell_in_both_sets_and_the_ascii_set_is_ascii() -> None:
    for name in ("brand", "rule", "step_rule", "bar_fill", "bar_rest", "gutter", "record_bar"):
        assert len(getattr(UNICODE, name)) == 1
        ascii_glyph = getattr(ASCII, name)
        assert len(ascii_glyph) == 1 and ascii_glyph.isascii(), name
        assert ascii_glyph.encode("cp437") and ascii_glyph.encode("cp1252")


@pytest.mark.parametrize("name", ["plain", "emoji", "ascii"])
def test_record_markers_by_tier(name: str) -> None:
    """All seven markers in the emoji, Unicode and ASCII tiers (v2 section 1.3)."""
    from tests.cli_support import make_profile

    prof = {
        "plain": make_profile("strip80"),
        "emoji": make_profile("emoji80"),
        "ascii": make_profile("ascii79"),
    }[name]
    table = {
        "plain": ["✓", "✗", "!", "○", "…", "!", "○"],
        "emoji": ["✅", "❌", "⚠️", "\U0001f449", "⏳", "⏰", "\U0001f195"],
        "ascii": ["+", "x", "!", "o", "...", "!", "*"],
    }[name]
    kinds = list(ResultKind)
    assert [result_glyph(prof, kind) for kind in kinds] == table
    if name == "ascii":
        assert all(g.isascii() for g in table)


def test_every_marker_has_a_bar_role_and_a_word_free_glyph() -> None:
    assert set(RESULT_MARKERS) == set(ResultKind)
    roles = {kind: marker.role for kind, marker in RESULT_MARKERS.items()}
    assert roles[ResultKind.DONE] is Role.OK
    assert roles[ResultKind.NOT_DONE] is Role.ERROR
    assert roles[ResultKind.UNKNOWN] is Role.WARN
