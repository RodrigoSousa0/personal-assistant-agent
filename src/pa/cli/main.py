"""Command runners and process-level behaviour for the John AI command line (spec 5.6 to 5.8).

Part 2 wires `pa.app.main` to these: each `run_*` takes plain data and a `Ui` and returns the exit
code, so a test drives it with fakes. Exit codes: 0 done or nothing to do, 1 something is wrong or
missing and the screen said what, 2 wrong usage (argparse), 130 interrupted.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TextIO

from pa.cli import appearance, screens
from pa.cli.render import Marker, Ui, mask_id, t
from pa.cli.theme import Flags, PrefsView, Profile, Role, build_console, detect_profile
from pa.cli.views import (
    LogEntry,
    LogsView,
    SectionLike,
    StatusInputs,
    build_doctor_view,
    build_logs_view,
    build_sections_view,
    build_status_view,
    doctor_to_json,
    sections_to_json,
    status_to_json,
)
from pa.cli.voice import error_copy
from pa.core.results import PaError
from pa.ops.doctor import Check
from pa.ops.install import owner_command

__all__ = [
    "EXIT_INTERRUPTED",
    "add_global_flags",
    "build_ui",
    "flags_from_args",
    "follow_logs",
    "guarded",
    "run_doctor",
    "run_first_run",
    "run_logs",
    "run_sections",
    "run_status",
    "silence_stdout",
]

EXIT_INTERRUPTED = 130


def add_global_flags(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    """The flags every screen understands (spec 5.7). The root parser gets them with their
    defaults; a verb's parser gets them with `suppress=True`, so a flag given before the verb is
    not overwritten by the verb's own default. A flag the parser already has (a verb with a
    `--json` of its own, or a second call) is left as it is."""
    default: object = argparse.SUPPRESS if suppress else False
    taken = parser._option_string_actions  # argparse has no public lookup of a parser's options
    flags: tuple[tuple[tuple[str, ...], str], ...] = (
        (("-v", "--verbose"), "add internal names"),
        (("--json",), "print one JSON document"),
        (("--no-color",), "same as NO_COLOR=1"),
        (("--ascii",), "use ASCII symbols"),
        (("--screen-reader",), "no art or animation, numbered menus"),
        (("--no-menus",), "type commands instead of using arrow-key menus"),
    )
    for names, text in flags:
        free = tuple(name for name in names if name not in taken)
        if free and free[-1] == names[-1]:
            parser.add_argument(*free, action="store_true", default=default, help=text)


def flags_from_args(args: argparse.Namespace) -> Flags:
    return Flags(
        no_color=bool(getattr(args, "no_color", False)),
        ascii=bool(getattr(args, "ascii", False)),
        verbose=bool(getattr(args, "verbose", False)),
        json=bool(getattr(args, "json", False)),
        screen_reader=bool(getattr(args, "screen_reader", False)),
    )


def build_ui(
    stream: TextIO,
    env: Mapping[str, str] | None = None,
    flags: Flags | None = None,
    *,
    in_session: bool = False,
    prefs: PrefsView | None = None,
) -> Ui:
    """The `Ui` for this run. A stream that cannot carry the Unicode glyphs gets the ASCII set,
    and its errors mode becomes `replace`, so a stray character can never raise on output. `prefs`
    are the owner's saved skin, background and screen-reader choice (`pa.cli.prefs`)."""
    environment = os.environ if env is None else env
    flags = flags or Flags()
    with contextlib.suppress(AttributeError, OSError, ValueError):
        reconfigure = stream.reconfigure  # type: ignore[attr-defined]  # only a real text stream has it
        reconfigure(errors="replace")
    profile: Profile = detect_profile(stream, environment, flags, prefs=prefs)
    return Ui(
        build_console(profile, stream),
        profile,
        in_session=in_session,
        verbose=flags.verbose,
    )


def _stdout(text: str) -> None:
    sys.stdout.write(text)


def _emit_json(data: object, out: Callable[[str], None]) -> None:
    out(json.dumps(data, indent=2, sort_keys=True) + "\n")


# --- the verbs -----------------------------------------------------------------------------------


def run_status(
    ui: Ui,
    inputs: StatusInputs,
    *,
    mask: Callable[[int], str] | None = None,
    as_json: bool = False,
    check: bool = False,
    out: Callable[[str], None] = _stdout,
) -> int:
    """`john status`: exit 0 whenever it could render; with `--check`, 1 when something needs
    attention (for scripts)."""
    view = build_status_view(
        inputs,
        compact=ui.profile.compact,
        mask=mask or (lambda uid: mask_id(uid, ui.glyphs)),
    )
    if as_json:
        _emit_json(status_to_json(view), out)
    else:
        screens.draw_status(ui, view)
    return 1 if check and view.attention else 0


def run_doctor(
    ui: Ui,
    checks: Sequence[Check],
    *,
    load: bool,
    mode: str,
    ollama_url: str,
    as_json: bool = False,
    out: Callable[[str], None] = _stdout,
    prefs_problem: str | None = None,
    terminal: bool = False,
    hosted: bool = False,
) -> int:
    """`john doctor`: the checks as a list with the fix under each failure. Exit 1 when any
    check failed; warnings are listed but do not fail. `terminal` adds the informational group
    "This terminal" (skin, symbols, keyboard); it never changes the exit code."""
    if as_json:
        _emit_json(doctor_to_json(checks), out)
    else:
        rows = (
            appearance.build_terminal_rows(ui.profile, prefs_problem=prefs_problem)
            if terminal
            else ()
        )
        screens.draw_doctor(
            ui,
            build_doctor_view(checks, load=load, mode=mode, hosted=hosted),
            ollama_url=ollama_url,
            terminal=rows,
        )
    return 1 if any(c.status.value == "fail" for c in checks) else 0


def run_logs(
    ui: Ui,
    entries: Sequence[LogEntry],
    *,
    lines: int = 20,
    as_json: bool = False,
    out: Callable[[str], None] = _stdout,
) -> int:
    view: LogsView = build_logs_view(entries, lines)
    if as_json:
        for entry in view.entries:
            out(
                json.dumps(
                    {
                        "schema": 1,
                        "at": entry.at.isoformat(),
                        "area": entry.area,
                        "what": entry.phrase,
                        "ref": entry.ref or None,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
        return 0
    screens.draw_logs(ui, view)
    return 0


def follow_logs(
    ui: Ui,
    fetch: Callable[[], Sequence[LogEntry]],
    *,
    lines: int = 20,
    sleep: Callable[[float], None] = time.sleep,
    poll_s: float = 1.0,
    rounds: int | None = None,
) -> int:
    """`john logs --follow`: the last entries, then every new one. Ctrl-C ends it silently with
    exit 0. `rounds` bounds the loop for a test."""
    view = build_logs_view(fetch(), lines)
    layout = screens.draw_logs(ui, view, follow=True)
    seen = {(e.at, e.area, e.ref, e.phrase) for e in view.entries}
    try:
        count = 0
        while rounds is None or count < rounds:
            count += 1
            sleep(poll_s)
            for entry in build_logs_view(fetch(), 200).entries:
                key = (entry.at, entry.area, entry.ref, entry.phrase)
                if key not in seen:
                    seen.add(key)
                    screens.log_follow_line(ui, entry, layout)
    except KeyboardInterrupt:
        return 0
    return 0


def run_sections(
    ui: Ui,
    statuses: Sequence[SectionLike],
    *,
    as_json: bool = False,
    out: Callable[[str], None] = _stdout,
    numbered: Sequence[str] = (),
    sees: Mapping[str, bool | int] | None = None,
) -> int:
    """`john onboard --non-interactive`: what is missing and the one next action for each. Exit 1
    when a required section is missing."""
    view = build_sections_view(statuses, numbered=numbered, sees=sees)
    if as_json:
        _emit_json(sections_to_json(view), out)
    else:
        screens.draw_sections(ui, view)
    return 1 if view.missing_required else 0


def run_first_run(
    ui: Ui,
    *,
    bare: bool,
    tty: bool,
    searched: Sequence[str] = (),
) -> tuple[int, bool]:
    """John AI is not set up. A bare `john` at a terminal starts the setup by itself (the install
    is done, so the next thing a person wants is the setup; asking "set it up now?" first is one
    more step to answer). Anything else draws the card that says how to start.
    Returns (exit code, whether to run `john onboard` now). A bare `john` only guides (exit 0);
    any verb that needs setup exits 1."""
    if bare and tty:
        ui.line(t(("John AI", Role.ACCENT), " isn't set up yet. Starting the setup."))
        ui.para(
            f"You can stop with Ctrl-C and continue later with `{owner_command('onboard')}`.",
            indent=2,
            muted=True,
        )
        ui.blank()
        return 0, True
    screens.draw_not_set_up(ui, searched)
    return (0 if bare else 1), False


# --- process-level guard -------------------------------------------------------------------------


def silence_stdout() -> None:
    """Point stdout at the null device so the interpreter's own flush at exit stays quiet after
    the reader of a pipe went away."""
    with contextlib.suppress(OSError, ValueError):
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def guarded(
    command: Callable[[], int], ui: Ui, *, on_broken_pipe: Callable[[], None] = silence_stdout
) -> int:
    """Run a command so nothing leaves as a traceback: Ctrl-C ends with `Stopped.` (130), a closed
    pipe (`john logs | head`) ends quietly with 0, and an unexpected error says so without its
    details (exit 1)."""
    try:
        return command()
    except KeyboardInterrupt:
        ui.line("")
        ui.note(Marker.SKIPPED, "Stopped.")
        return EXIT_INTERRUPTED
    except EOFError:  # Ctrl-D at a prompt ends the same way as Ctrl-C
        ui.line("")
        ui.note(Marker.SKIPPED, "Stopped.")
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        on_broken_pipe()
        return 0
    except PaError as exc:
        from pa.channel.commands import owner_sentence  # lazy: the chat side is heavy

        sentence = owner_sentence(exc)
        if sentence is not None:
            ui.note(Marker.FAILED, sentence)
            return 1
        what, do = error_copy(exc.category.value)
        ui.error_card(what, None, ui.fix_copy(do), category=exc.category.value)
        return 1
    except Exception as exc:
        screens.draw_unexpected(ui, exc)
        return 1
