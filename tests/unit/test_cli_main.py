"""Command runners, exit codes and the process-level guard (design spec 5.2, 5.6 to 5.8)."""

from __future__ import annotations

import argparse
import io
import json
import re
from dataclasses import dataclass
from datetime import timedelta

import pytest
from tests.cli_support import NOW, healthy_inputs, make_ui, problem_inputs

from pa.cli.main import (
    EXIT_INTERRUPTED,
    add_global_flags,
    build_ui,
    flags_from_args,
    follow_logs,
    guarded,
    run_doctor,
    run_first_run,
    run_logs,
    run_sections,
    run_status,
)
from pa.cli.render import Marker
from pa.cli.theme import Flags
from pa.cli.views import LogEntry
from pa.core.results import ErrorCategory, PaError
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, attach_fixes


def sink() -> tuple[list[str], object]:
    written: list[str] = []
    return written, written.append


# --- status -------------------------------------------------------------------------------


def test_status_exit_code_is_zero_unless_check_finds_something() -> None:
    ui, buffer = make_ui()
    assert run_status(ui, problem_inputs()) == 0  # it rendered
    assert run_status(ui, problem_inputs(), check=True) == 1
    assert run_status(ui, healthy_inputs(), check=True) == 0  # a decision waiting is not a problem
    assert "3 things need attention." in buffer.getvalue()


def test_status_json_is_one_document_and_draws_nothing() -> None:
    ui, buffer = make_ui()
    written, out = sink()
    assert run_status(ui, problem_inputs(), as_json=True, out=out) == 0  # type: ignore[arg-type]
    assert buffer.getvalue() == ""
    document = json.loads("".join(written))
    assert document["schema"] == 1 and document["verdict"] == "attention"
    assert "5.0" not in "".join(written) and "1234564821" not in "".join(written)


# --- doctor -------------------------------------------------------------------------------

SETTINGS = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument


def checks(status: Status) -> list[Check]:
    return attach_fixes(
        [Check("python", Status.OK, "3.12.13"), Check("storage", status, "x")], SETTINGS
    )


def test_doctor_exit_code_follows_failures_not_warnings() -> None:
    kwargs = {"load": False, "mode": "personal", "ollama_url": "http://127.0.0.1:11434"}
    ui, _ = make_ui()
    assert run_doctor(ui, checks(Status.FAIL), **kwargs) == 1
    assert run_doctor(ui, checks(Status.WARN), **kwargs) == 0
    assert run_doctor(ui, checks(Status.OK), **kwargs) == 0


def test_doctor_says_fix_it_for_one_problem_and_the_first_one_for_several() -> None:
    kwargs = {"load": False, "mode": "personal", "ollama_url": "http://127.0.0.1:11434"}
    ui, buffer = make_ui()
    run_doctor(ui, checks(Status.FAIL), **kwargs)
    assert "1 problem." in buffer.getvalue() and "Fix it, then run" in buffer.getvalue()
    two = [*checks(Status.FAIL), Check("sqlite", Status.FAIL, "old")]
    ui, buffer = make_ui()
    run_doctor(ui, two, **kwargs)
    assert "2 problems." in buffer.getvalue() and "Fix the first one, then" in buffer.getvalue()


def test_doctor_json_numbers_the_issues_and_carries_the_fix() -> None:
    ui, buffer = make_ui()
    written, out = sink()
    code = run_doctor(
        ui,
        checks(Status.FAIL),
        load=False,
        mode="personal",
        ollama_url="x",
        as_json=True,
        out=out,  # type: ignore[arg-type]
    )
    document = json.loads("".join(written))
    assert code == 1 and buffer.getvalue() == ""
    assert document["ok"] is False and document["problems"] == 1
    storage = next(c for c in document["checks"] if c["name"] == "storage")
    assert storage["number"] == 1 and storage["fix"] and "`" not in json.dumps(storage["fix"])
    assert set(storage["fix"][0]) == {"command", "note"}  # P6: a command and its words, apart
    python = next(c for c in document["checks"] if c["name"] == "python")
    assert python["number"] is None and python["fix"] == []


# --- logs ---------------------------------------------------------------------------------


def entry(seconds: int, ref: str = "") -> LogEntry:
    return LogEntry(NOW + timedelta(seconds=seconds), "run", Marker.DONE, "started", ref)


def test_logs_json_is_one_object_per_line() -> None:
    ui, buffer = make_ui()
    written, out = sink()
    assert run_logs(ui, [entry(0), entry(1, "job_8c1f2a")], as_json=True, out=out) == 0  # type: ignore[arg-type]
    lines = [json.loads(line) for line in "".join(written).splitlines()]
    assert [d["ref"] for d in lines] == [None, "job_8c1f2a"] and buffer.getvalue() == ""


def test_follow_prints_only_new_entries_and_ctrl_c_ends_it_silently_with_zero() -> None:
    ui, buffer = make_ui()
    batches = [[entry(0)], [entry(0)], [entry(0), entry(5, "act_5d19e0")]]
    calls = {"n": 0}

    def fetch() -> list[LogEntry]:
        batch = batches[min(calls["n"], len(batches) - 1)]
        calls["n"] += 1
        return batch

    def sleep(_: float) -> None:
        if calls["n"] >= 3:
            raise KeyboardInterrupt

    assert follow_logs(ui, fetch, sleep=sleep) == 0
    out = buffer.getvalue()
    assert "Following new activity. Ctrl-C stops." in out
    assert out.count("started") == 2  # the first entry once, the new one once
    assert "^C" not in out and "Stopped" not in out


# --- onboard --non-interactive ------------------------------------------------------------


@dataclass
class Section:
    name: str
    done: bool
    detail: str
    next_action: str | None = None
    required: bool = True


def test_sections_exit_one_while_a_required_step_is_missing_and_zero_when_done() -> None:
    ui, _ = make_ui()
    missing = [Section("settings", True, "ok"), Section("telegram", False, "no token")]
    assert run_sections(ui, missing) == 1
    done = [Section("settings", True, "ok"), Section("model", False, "x", required=False)]
    assert run_sections(ui, done) == 0  # an optional step does not fail the run
    written, out = sink()
    assert run_sections(ui, missing, as_json=True, out=out) == 1  # type: ignore[arg-type]
    document = json.loads("".join(written))
    assert document["complete"] is False and document["missing_required"] == 1


# --- the first-run card -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "go"), [("", True), ("y", True), ("YES", True), ("n", False), ("no", False)]
)
def test_bare_john_at_a_terminal_asks_and_exits_zero(answer: str, go: bool) -> None:
    ui, buffer = make_ui()
    code, onboard = run_first_run(ui, bare=True, tty=True, read=lambda prompt: answer)
    assert (code, onboard) == (0, go)
    assert buffer.getvalue().startswith("John AI isn't set up yet.")


def test_without_a_terminal_the_card_is_shown_without_a_question() -> None:
    ui, buffer = make_ui()
    asked: list[str] = []
    assert run_first_run(ui, bare=True, tty=False, read=lambda p: asked.append(p) or "") == (
        0,
        False,
    )
    assert asked == [] and "Set it up now?" not in buffer.getvalue()


def test_any_verb_that_needs_setup_exits_one() -> None:
    ui, _ = make_ui()
    assert run_first_run(ui, bare=False, tty=True, read=lambda p: "y") == (1, False)


# --- the guard ----------------------------------------------------------------------------


def raising(exc: BaseException):  # type: ignore[no-untyped-def]
    def run() -> int:
        raise exc

    return run


def test_ctrl_c_ends_with_a_stop_line_and_exit_130_and_no_traceback() -> None:
    ui, buffer = make_ui()
    assert guarded(raising(KeyboardInterrupt()), ui) == EXIT_INTERRUPTED == 130
    assert "Stopped." in buffer.getvalue() and "Traceback" not in buffer.getvalue()
    ui, buffer = make_ui()
    assert guarded(raising(EOFError()), ui) == 130  # Ctrl-D at a prompt is a stop as well
    assert "Stopped." in buffer.getvalue()


def test_a_closed_pipe_exits_zero_without_a_word() -> None:
    ui, buffer = make_ui()
    silenced: list[bool] = []
    assert (
        guarded(raising(BrokenPipeError()), ui, on_broken_pipe=lambda: silenced.append(True)) == 0
    )
    assert buffer.getvalue() == "" and silenced == [True]


def test_a_typed_error_and_an_unexpected_one_are_one_clean_error_each() -> None:
    ui, buffer = make_ui()
    assert guarded(raising(PaError(ErrorCategory.SOURCE_UNAVAILABLE, "RAW DETAIL")), ui) == 1
    assert guarded(raising(RuntimeError("RAW BODY")), ui) == 1
    out = buffer.getvalue()
    assert "RAW" not in out and "Traceback" not in out and "RuntimeError" not in out
    assert (
        "John AI cannot reach that service right now." in out
    )  # the category copy, not a catch-all
    assert "Something unexpected went wrong." in out


def test_a_normal_command_returns_its_own_code() -> None:
    ui, _ = make_ui()
    assert guarded(lambda: 7, ui) == 7


# --- the stream ---------------------------------------------------------------------------


def test_a_legacy_code_page_never_raises_on_output() -> None:
    """Even with Unicode forced, a cp437 stream gets `replace`, so a glyph can never crash."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp437", errors="strict", newline="\n")
    ui = build_ui(stream, {"JOHN_UNICODE": "1", "COLUMNS": "80"}, Flags())
    ui.note(Marker.DONE, "Done ✓ and → arrows ◆")
    stream.flush()
    assert raw.getvalue() == b"? Done ? and ? arrows ?\n"  # no cp437 byte: replaced, not raised


def test_the_default_stream_choice_is_ascii_without_a_terminal_and_flags_are_read() -> None:
    stream = io.StringIO()
    ui = build_ui(stream, {"COLUMNS": "80"}, Flags(verbose=True), prog="pa")
    assert ui.glyphs.done == "+" and ui.verbose and ui.prog == "pa"
    parser = argparse.ArgumentParser()
    add_global_flags(parser)
    flags = flags_from_args(parser.parse_args(["-v", "--json", "--no-color", "--ascii"]))
    assert flags == Flags(no_color=True, ascii=True, verbose=True, json=True)
    assert flags_from_args(parser.parse_args([])) == Flags()


class Tty(io.StringIO):
    """A terminal stand-in: the profile asks `isatty` and the encoding."""

    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


def status_through(env: dict[str, str], flags: Flags | None = None) -> str:
    stream = Tty()
    ui = build_ui(stream, {"COLUMNS": "80", **env}, flags)
    assert run_status(ui, problem_inputs()) == 0
    return stream.getvalue()


def test_no_color_on_a_terminal_keeps_bold_but_no_colour_and_no_dim() -> None:
    # WT_SESSION marks a capable terminal on Windows too, so the test is the same on every OS.
    out = status_through({"NO_COLOR": "1", "TERM": "xterm", "WT_SESSION": "1"})
    assert "\x1b[1m" in out and "\x1b[2m" not in out  # bold stays, nothing is dimmed
    assert not re.search(r"\x1b\[(3[0-7]|9[0-7]|1;3[0-7])m", out)
    assert "✓" in out  # Unicode glyphs stay on a capable terminal


def test_term_dumb_and_a_pipe_have_no_escape_and_use_ascii() -> None:
    dumb = status_through({"TERM": "dumb"})
    assert "\x1b" not in dumb and dumb.isascii() and "+ " in dumb
    piped = io.StringIO()
    ui = build_ui(piped, {"COLUMNS": "80"})
    run_status(ui, problem_inputs())
    assert "\x1b" not in piped.getvalue() and piped.getvalue().isascii()


def test_the_colour_terminal_uses_the_palette_and_the_ascii_flag_overrides_the_glyphs() -> None:
    out = status_through({"TERM": "xterm"})
    assert "\x1b[33m" in out and "\x1b[1;36m" in out  # warn and accent
    ascii_out = status_through({"TERM": "xterm"}, Flags(ascii=True))
    assert ascii_out.isascii() and "\x1b[33m" in ascii_out  # ASCII glyphs, colour kept
