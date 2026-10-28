"""How the output stream is judged and how the console is built (design spec section 6).

The detection table of 6.1 is tested row by row, and the console is rendered into a buffer to
prove what the degradation matrix of 6.2 promises: no ANSI at all in a pipe, bold but no colour
under `NO_COLOR`, an ASCII-only profile that every legacy code page can encode.
"""

from __future__ import annotations

import io
import re

import pytest
from rich.text import Text

from pa.cli.theme import ASCII, UNICODE, Flags, Role, build_console, detect_profile, readline_safe

ESC = "\x1b"


class FakeStream(io.StringIO):
    def __init__(self, *, tty: bool, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding


def profile(
    *,
    tty: bool = True,
    env: dict[str, str] | None = None,
    flags: Flags | None = None,
    encoding: str = "utf-8",
    platform: str = "linux",
):
    base = {"COLUMNS": "100"}
    return detect_profile(
        FakeStream(tty=tty, encoding=encoding), {**base, **(env or {})}, flags, platform=platform
    )


@pytest.mark.parametrize(
    ("kwargs", "color", "styles", "unicode_ok", "live"),
    [
        ({}, True, True, True, True),  # a Linux terminal
        ({"env": {"NO_COLOR": "1"}}, False, True, True, True),  # colour off, bold and dim stay
        ({"env": {"NO_COLOR": ""}}, True, True, True, True),  # an empty NO_COLOR is not set
        ({"flags": Flags(no_color=True)}, False, True, True, True),
        ({"tty": False}, False, False, False, False),  # a pipe
        ({"tty": False, "env": {"FORCE_COLOR": "1"}}, True, True, False, False),
        ({"env": {"TERM": "dumb"}}, False, False, False, False),
        ({"encoding": "cp437"}, True, True, False, True),  # the code page cannot carry the glyphs
        ({"encoding": "cp1252"}, True, True, False, True),
        ({"flags": Flags(ascii=True)}, True, True, False, True),
        ({"env": {"JOHN_ASCII": "1"}}, True, True, False, True),
        ({"env": {"JOHN_UNICODE": "1"}, "tty": False}, False, False, True, False),
        ({"platform": "win32"}, True, False, False, False),  # legacy console: no VT hint
        ({"platform": "win32", "env": {"WT_SESSION": "x"}}, True, True, True, True),  # Terminal
    ],
)
def test_the_detection_table(
    kwargs: dict[str, object], color: bool, styles: bool, unicode_ok: bool, live: bool
) -> None:
    found = profile(**kwargs)  # type: ignore[arg-type]
    assert (found.color, found.styles, found.unicode, found.live) == (
        color,
        styles,
        unicode_ok,
        live,
    )
    assert found.glyphs is (UNICODE if unicode_ok else ASCII)


@pytest.mark.parametrize(
    ("columns", "platform", "expected", "compact"),
    [
        ("200", "linux", 80, False),  # a wide terminal does not produce wider output
        ("80", "linux", 80, False),
        ("71", "linux", 71, True),
        ("60", "linux", 60, True),
        ("20", "linux", 40, True),  # never less than 40
        ("80", "win32", 79, False),  # the legacy console loses its last column
    ],
)
def test_width_rules(columns: str, platform: str, expected: int, compact: bool) -> None:
    found = profile(env={"COLUMNS": columns}, platform=platform)
    assert (found.width, found.compact) == (expected, compact)


def render(text: Text, **kwargs: object) -> str:
    stream = FakeStream(**kwargs)  # type: ignore[arg-type]
    found = detect_profile(stream, {"COLUMNS": "80", **kwargs.pop("env", {})}, None)  # type: ignore[arg-type]
    console = build_console(found, stream)
    console.print(text, soft_wrap=True)
    return stream.getvalue()


def styled() -> Text:
    return Text.assemble(
        ("ok", Role.OK.value), " ", ("loud", Role.BOLD.value), " ", ("dim", Role.MUTED.value)
    )


def test_a_pipe_has_no_escape_character_at_all() -> None:
    stream = FakeStream(tty=False)
    console = build_console(detect_profile(stream, {"COLUMNS": "80"}), stream)
    console.print(styled(), soft_wrap=True)
    assert ESC not in stream.getvalue()


def test_a_terminal_with_colour_uses_the_palette() -> None:
    stream = FakeStream(tty=True)
    console = build_console(detect_profile(stream, {"COLUMNS": "80", "TERM": "xterm"}), stream)
    console.print(styled(), soft_wrap=True)
    out = stream.getvalue()
    assert f"{ESC}[32m" in out  # green for ok
    assert f"{ESC}[1m" in out and f"{ESC}[2m" in out  # bold and dim


def test_no_color_keeps_bold_drops_every_colour_and_never_dims() -> None:
    stream = FakeStream(tty=True)
    # A capable terminal on any OS: the legacy Windows console (no VT hint) never styles at all.
    profile = detect_profile(stream, {"COLUMNS": "80", "NO_COLOR": "1"}, platform="linux")
    console = build_console(profile, stream)
    console.print(styled(), soft_wrap=True)
    out = stream.getvalue()
    assert f"{ESC}[1m" in out
    assert f"{ESC}[2m" not in out  # P5: muted text is plain, so nothing is made faint
    assert not re.search(rf"{ESC}\[(3[0-7]|9[0-7])m", out)  # no colour sequence


def test_term_dumb_has_no_escape_character() -> None:
    stream = FakeStream(tty=True)
    console = build_console(detect_profile(stream, {"COLUMNS": "80", "TERM": "dumb"}), stream)
    console.print(styled(), soft_wrap=True)
    assert ESC not in stream.getvalue()


def test_the_console_never_reads_markup_or_emoji() -> None:
    stream = FakeStream(tty=False)
    console = build_console(detect_profile(stream, {"COLUMNS": "80"}), stream)
    console.print(Text("[bold]x[/bold] :smile: [link=http://x]y[/link]"), soft_wrap=True)
    assert stream.getvalue() == "[bold]x[/bold] :smile: [link=http://x]y[/link]\n"


@pytest.mark.parametrize("name", ["done", "failed", "attention", "todo", "skipped", "mask"])
def test_the_ascii_glyph_set_is_encodable_and_one_cell_wide(name: str) -> None:
    glyph = getattr(ASCII, name)
    assert glyph.isascii() and glyph.encode("cp1252") and glyph.encode("cp437")
    assert len(glyph) == len(getattr(UNICODE, name)) == 1


def test_the_whole_ascii_set_encodes_in_the_legacy_code_pages() -> None:
    for glyph in (
        ASCII.fix,
        ASCII.prompt,
        ASCII.sep,
        ASCII.ellipsis,
        ASCII.box.top_left,
        ASCII.box.top,
    ):
        assert glyph.isascii()


def test_readline_markers_wrap_every_escape_sequence() -> None:
    wrapped = readline_safe(f"{ESC}[1;36mjohn >{ESC}[0m ")
    assert wrapped == f"\x01{ESC}[1;36m\x02john >\x01{ESC}[0m\x02 "
    assert readline_safe("plain") == "plain"


def test_a_live_profile_builds_an_interactive_console_and_draws_spinner_frames() -> None:
    """The spinner and the countdown line need `is_interactive`; a console that was forced to
    be non-interactive printed nothing but a hidden cursor on a real terminal."""
    import time

    from pa.cli.render import Ui

    stream = FakeStream(tty=True)
    live = detect_profile(stream, {"COLUMNS": "80", "TERM": "xterm"})
    assert live.live and build_console(live, stream).is_interactive
    piped = FakeStream(tty=False)
    assert not build_console(detect_profile(piped, {"COLUMNS": "80"}), piped).is_interactive

    class Handle:
        def cancel(self) -> None:
            pass

    def scheduler(delay, call):  # type: ignore[no-untyped-def]
        if delay < 0.5:  # the 300 ms timer fires at once; the one-second tick never does
            call()
        return Handle()

    ui = Ui(build_console(live, stream), live, prog="john", prefix="", scheduler=scheduler)
    with ui.spinner("Checking this computer"):
        for _ in range(40):  # the status thread draws a frame every 80 ms
            if "Checking this computer" in stream.getvalue():
                break
            time.sleep(0.05)
    assert "Checking this computer" in stream.getvalue()
