"""D11.9c: the prompt_toolkit prompt, driven by real key sequences (prompt_toolkit's pipe input and
a dummy output, no terminal): completion, ghost text, history, paste, keys and the toolbar cache.

The session's rows and toolbar values are scripted (`FakeSource`); what the real session feeds in
is tested in `tests/integration/test_cli_keyboard_session.py`.
"""

from __future__ import annotations

import stat
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import time as clock_time
from pathlib import Path

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import PipeInput, create_pipe_input
from prompt_toolkit.output import DummyOutput
from tests.cli_support import healthy_inputs, make_profile

from pa.channel.quiet_hours import QuietHours
from pa.cli import voice
from pa.cli.prompt import (
    HISTORY_LINES,
    TOOLBAR_TTL_S,
    KeyWatcher,
    OwnerHistory,
    PtPrompt,
    SlashAutoSuggest,
    SlashCompleter,
)
from pa.cli.session import history_allowed
from pa.cli.toolbar import ToolbarFacts, toolbar_facts
from pa.cli.uiports import CompletionItem

ENTER = "\r"
TAB = "\t"
ESC = "\x1b"
CTRL_C = "\x03"
CTRL_D = "\x04"
UP = "\x1b[A"
DOWN = "\x1b[B"
RIGHT = "\x1b[C"

COMMANDS = [CompletionItem(f"/{s.name}", s.short or s.summary) for s in voice.COMMANDS]
IDS = [
    CompletionItem("obl_3f2a9c", "needs you  Thu 24 Dec  Book flights for Chr…"),
    CompletionItem("obl_81c0de", "open  Fri 6 Nov  Renew library card"),
]


class FakeSource:
    """The session's side of `PromptSource`: commands, or IDs after a command that takes one."""

    def __init__(self) -> None:
        self.reads = 0

    def completion_items(self, buffer: str) -> list[CompletionItem]:
        text = buffer.lstrip()
        if not text.startswith("/"):
            return []
        return COMMANDS if " " not in text else IDS

    def toolbar_facts(self) -> ToolbarFacts:
        self.reads += 1
        return toolbar_facts(
            healthy_inputs(),
            owner="owner_demo",
            quiet=QuietHours(clock_time(22, 0), clock_time(8, 0)),
            now=healthy_inputs().now,
        )


def completions(text: str, items: Sequence[CompletionItem] = COMMANDS) -> list[tuple[str, str]]:
    completer = SlashCompleter(lambda _buffer: items)
    found = completer.get_completions(Document(text, len(text)), CompleteEvent())
    return [(c.text, c.display_meta_text) for c in found]


@contextmanager
def prompt_with(
    keys: str, history: Path | None = None, source: FakeSource | None = None
) -> Iterator[PtPrompt]:
    with create_pipe_input() as pipe:
        pipe.send_text(keys)
        prompt = PtPrompt(
            make_profile("strip80"), history_path=history, input=pipe, output=DummyOutput()
        )
        prompt.attach(source or FakeSource())
        yield prompt


STEP_S = 0.25  # the completer runs in a thread: give the menu time to open between keys


def staged(pipe: PipeInput, chunks: Sequence[str], first_wait_s: float = 0.0) -> None:
    def send() -> None:
        time.sleep(first_wait_s)
        for chunk in chunks:
            time.sleep(STEP_S)
            pipe.send_text(chunk)

    threading.Thread(target=send, daemon=True).start()


def read(keys: str | Sequence[str], history: Path | None = None) -> str:
    chunks = [keys] if isinstance(keys, str) else list(keys)
    with create_pipe_input() as pipe:
        prompt = PtPrompt(
            make_profile("strip80"), history_path=history, input=pipe, output=DummyOutput()
        )
        prompt.attach(FakeSource())
        # prompt_toolkit loads the history in a thread: on a slow runner a quick third Up can
        # arrive before the oldest line is loaded, so give the load time first.
        staged(pipe, chunks, first_wait_s=1.0 if history else 0.0)
        return prompt.read()


def read_then_hang_up(chunks: Sequence[str]) -> BaseException:
    """The keys leave the prompt waiting: hang the input up and return what that raises."""
    with create_pipe_input() as pipe:
        prompt = PtPrompt(
            make_profile("strip80"), history_path=None, input=pipe, output=DummyOutput()
        )
        prompt.attach(FakeSource())
        staged(pipe, chunks)
        threading.Timer(2.0, pipe.close).start()
        with pytest.raises(BaseException) as raised:
            prompt.read()
        return raised.value


# --- completion rows -----------------------------------------------------------------------


def test_slash_lists_every_command_in_help_order_with_its_summary() -> None:
    found = completions("/")
    assert [text for text, _ in found] == [f"/{name}" for name in voice.COMMAND_NAMES]
    assert all(meta for _, meta in found)


def test_typing_s_lists_the_s_commands_in_help_order() -> None:
    found = [text for text, _ in completions("/s")]
    assert found == [t for t in (f"/{n}" for n in voice.COMMAND_NAMES) if t.startswith("/s")]
    assert {"/status", "/snooze", "/sources", "/skills", "/sites"} <= set(found)


def test_matching_is_by_prefix_and_ignores_case() -> None:
    assert [t for t, _ in completions("/STAT")] == ["/status"]
    assert completions("/zzz") == []


def test_free_text_is_never_completed() -> None:
    assert completions("status") == [] and completions("what is due") == []


def test_after_a_command_the_candidates_are_ids_with_their_meta() -> None:
    found = completions("/why ", IDS)
    assert [t for t, _ in found] == ["obl_3f2a9c", "obl_81c0de"]
    assert "Thu 24 Dec" in found[0][1]
    assert [t for t, _ in completions("/why obl_8", IDS)] == ["obl_81c0de"]


def test_a_completion_replaces_only_the_word_being_typed() -> None:
    completer = SlashCompleter(lambda _b: IDS)
    document = Document("/why obl_8", 10)
    (only,) = list(completer.get_completions(document, CompleteEvent()))
    assert only.start_position == -len("obl_8") and only.text == "obl_81c0de"


# --- ghost text ----------------------------------------------------------------------------


def suggestion(text: str, items: Sequence[CompletionItem] = COMMANDS) -> str | None:
    suggest = SlashAutoSuggest(lambda _b: items)
    found = suggest.get_suggestion(Buffer(), Document(text, len(text)))
    return None if found is None else found.text


def test_ghost_text_is_the_rest_of_the_first_row() -> None:
    assert suggestion("/s") == "tatus"  # the first row of the menu is /status
    assert suggestion("/sta") == "tus"
    assert suggestion("/status") is None  # nothing left to suggest


def test_ghost_text_agrees_with_the_first_completion_row() -> None:
    first = completions("/s")[0][0]
    assert "/s" + (suggestion("/s") or "") == first


def test_ghost_text_is_only_for_commands_and_ids_never_free_text_or_history() -> None:
    assert suggestion("hello") is None and suggestion("") is None
    assert suggestion("/why ", IDS) == "obl_3f2a9c"
    assert suggestion("/why obl_8", IDS) == "1c0de"


def test_ghost_text_is_not_shown_when_the_cursor_is_in_the_middle() -> None:
    suggest = SlashAutoSuggest(lambda _b: COMMANDS)
    assert suggest.get_suggestion(Buffer(), Document("/st", 2)) is None


# --- keys: Tab, Enter, Esc, Ctrl-C, Ctrl-D ---------------------------------------------------


def test_a_typed_line_is_returned_on_enter() -> None:
    assert read("/status" + ENTER) == "/status"


def test_tab_selects_the_first_row_and_enter_inserts_without_sending() -> None:
    raised = read_then_hang_up(["/s", TAB, ENTER])  # Enter closed the menu; nothing was sent
    assert isinstance(raised, EOFError)


def test_a_second_enter_sends_the_inserted_completion() -> None:
    assert read(["/s", TAB, ENTER, ENTER]) == "/status"


def test_tab_walks_down_the_rows_and_enter_enter_sends_the_chosen_one() -> None:
    second = completions("/s")[1][0]
    assert read(["/s", TAB, TAB, ENTER, ENTER]) == second


def test_enter_on_a_typed_line_with_the_menu_open_sends_it() -> None:
    assert read("/status" + ENTER) == "/status"  # no row is highlighted: Enter is a send


def test_accepting_a_completion_never_runs_a_mutating_command() -> None:
    spec = voice.spec_for("approve")
    assert spec is not None and spec.mutating
    raised = read_then_hang_up(["/appr", TAB, ENTER])
    assert isinstance(raised, EOFError)  # the line is in the buffer, unsent


def test_esc_closes_the_menu_and_keeps_the_text() -> None:
    assert read(["/st", ESC, ENTER]) == "/st"


def test_the_right_arrow_accepts_the_ghost_text() -> None:
    assert read(["/stat", RIGHT, ENTER]) == "/status"


def test_ctrl_c_raises_keyboard_interrupt_and_ctrl_d_at_an_empty_line_leaves() -> None:
    with prompt_with(CTRL_C) as prompt, pytest.raises(KeyboardInterrupt):
        prompt.read()
    with prompt_with(CTRL_D) as prompt, pytest.raises(EOFError):
        prompt.read()


def test_a_prefill_is_the_start_of_the_line() -> None:
    with create_pipe_input() as pipe:
        pipe.send_text("in two days" + ENTER)
        prompt = PtPrompt(
            make_profile("strip80"), history_path=None, input=pipe, output=DummyOutput()
        )
        prompt.attach(FakeSource())
        assert prompt.read("/snooze obl_3f2a9c ") == "/snooze obl_3f2a9c in two days"


def test_a_pasted_text_with_line_breaks_becomes_one_line_without_markers() -> None:
    pasted = "\x1b[200~first line\r\nsecond line\nthird\x1b[201~" + ENTER
    assert read(pasted) == "first line second line third"


# --- history -------------------------------------------------------------------------------


def test_history_keeps_known_commands_and_up_recalls_them(tmp_path: Path) -> None:
    path = tmp_path / "cli_history"
    assert read("/tasks" + ENTER, path) == "/tasks"
    assert path.read_text(encoding="utf-8").splitlines() == ["/tasks"]
    assert read([UP, ENTER], path) == "/tasks"  # a new prompt: recalled from the file


def test_history_never_keeps_free_text_approvals_or_codes(tmp_path: Path) -> None:
    path = tmp_path / "cli_history"
    lines = [
        "/status",
        "what is due on friday?",
        "/approve act_5d19e0 deadbeefdeadbeef ABCD2345",
        "/correct the dentist is on Tuesday",
        "/reissue act_5d19e0",
        "/sources confirm ABCD-EFGH",
        "/nope",
        "/pairing ABCD2345",
        "/tasks",
    ]
    for line in lines:
        assert read(line + ENTER, path) == line
    assert path.read_text(encoding="utf-8").splitlines() == ["/status", "/tasks"]
    assert read([UP, UP, ENTER], path) == "/status"  # only the two kept lines are there to recall


def test_a_recall_walks_back_and_forward(tmp_path: Path) -> None:
    def history(name: str) -> Path:
        path = tmp_path / name  # a fresh file each time: a sent line is added to the history
        path.write_text("/status\n/tasks\n/inbox\n", encoding="utf-8")
        return path

    assert read([UP, ENTER], history("a")) == "/inbox"  # newest first
    assert read([UP, UP, ENTER], history("b")) == "/tasks"
    assert read([UP, UP, UP, ENTER], history("c")) == "/status"
    assert read([UP, UP, DOWN, ENTER], history("d")) == "/inbox"


def test_a_line_the_filter_refuses_is_not_recalled_within_the_same_prompt(tmp_path: Path) -> None:
    history = OwnerHistory(tmp_path / "h")
    history.append_string("/approve act_1 abc ABCD2345")
    history.append_string("/status")
    assert list(history.get_strings()) == ["/status"]


def test_history_is_capped_at_two_hundred_lines_newest_last(tmp_path: Path) -> None:
    path = tmp_path / "cli_history"
    history = OwnerHistory(path)
    for number in range(HISTORY_LINES + 25):
        history.store_string(f"/why obl_{number:06d}")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == HISTORY_LINES and lines[-1] == f"/why obl_{HISTORY_LINES + 24:06d}"
    assert next(iter(OwnerHistory(path).load_history_strings())) == lines[-1]  # newest first


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ignores the POSIX mode bits")
def test_the_history_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "cli_history"
    OwnerHistory(path).store_string("/status")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_unreadable_or_unwritable_history_is_ignored_silently(tmp_path: Path) -> None:
    folder = tmp_path / "is_a_folder"
    folder.mkdir()
    history = OwnerHistory(folder)  # a directory where the file should be
    history.store_string("/status")
    assert list(history.load_history_strings()) == []
    broken = tmp_path / "bad"
    broken.write_bytes(b"\xff\xfe\x00 not utf-8 \xff")
    assert list(OwnerHistory(broken).load_history_strings()) == []
    assert list(OwnerHistory(None).load_history_strings()) == []


def test_the_filter_is_the_session_one() -> None:
    history = OwnerHistory(None)
    assert history.append_string is not None
    assert history_allowed("/tasks") and not history_allowed("free text")


# --- the toolbar ---------------------------------------------------------------------------


def clock() -> tuple[Callable[[], float], list[float]]:
    now = [0.0]
    return (lambda: now[0]), now


def test_the_toolbar_is_read_once_and_cached_for_five_seconds() -> None:
    source = FakeSource()
    now, tick = clock()
    spawned: list[Callable[[], None]] = []
    prompt = PtPrompt(
        make_profile("strip80"),
        history_path=None,
        monotonic=now,
        spawn=spawned.append,
    )
    prompt.attach(source)
    first = prompt.toolbar_fragments(100)
    assert source.reads == 1 and first
    tick[0] = TOOLBAR_TTL_S - 0.1
    assert prompt.toolbar_fragments(100) == first and source.reads == 1 and spawned == []


def test_a_stale_toolbar_is_shown_at_once_and_refreshed_in_the_background() -> None:
    source = FakeSource()
    now, tick = clock()
    spawned: list[Callable[[], None]] = []
    prompt = PtPrompt(
        make_profile("strip80"), history_path=None, monotonic=now, spawn=spawned.append
    )
    prompt.attach(source)
    prompt.toolbar_fragments(100)
    tick[0] = TOOLBAR_TTL_S + 0.1
    stale = prompt.toolbar_fragments(100)  # does not read: it hands the refresh to a thread
    assert stale and source.reads == 1 and len(spawned) == 1
    prompt.toolbar_fragments(100)
    assert len(spawned) == 1  # one refresh in flight at a time
    spawned[0]()  # the background read
    assert source.reads == 2
    tick[0] += TOOLBAR_TTL_S + 0.1
    prompt.toolbar_fragments(100)
    assert len(spawned) == 2  # and the next stale look starts the next one


def test_a_fault_while_reading_the_toolbar_leaves_the_bar_empty_not_an_error() -> None:
    class Broken(FakeSource):
        def toolbar_facts(self) -> ToolbarFacts:
            raise RuntimeError("no database")

    prompt = PtPrompt(make_profile("strip80"), history_path=None)
    prompt.attach(Broken())
    assert prompt.toolbar_fragments(100) == []


def test_toolbar_fragments_carry_the_toolbar_classes() -> None:
    prompt = PtPrompt(make_profile("ember80"), history_path=None)
    prompt.attach(FakeSource())
    classes = {cls for cls, _ in prompt.toolbar_fragments(100)}
    assert "class:bottom-toolbar.key" in classes and "class:bottom-toolbar" in classes
    text = "".join(t for _, t in prompt.toolbar_fragments(100))
    assert text.startswith(" owner_demo") and len(text) <= 100


def test_without_a_source_there_is_no_toolbar() -> None:
    assert PtPrompt(make_profile("strip80"), history_path=None).toolbar_fragments(80) == []


def test_restyle_rebuilds_with_the_new_profile() -> None:
    prompt = PtPrompt(make_profile("strip80"), history_path=None)
    prompt.attach(FakeSource())
    before = prompt.toolbar_fragments(100)
    prompt.restyle(replace(make_profile("ember80")))
    assert prompt.toolbar_fragments(100) == before  # same facts, same text; the style is rebuilt


# --- Esc while the model answers -----------------------------------------------------------


def watch(keys: str) -> bool:
    with create_pipe_input() as pipe:
        watcher = KeyWatcher(input=pipe)
        with watcher.watch() as stop:
            pipe.send_text(keys)
            return stop.wait(1.5)


def test_esc_stops_the_wait() -> None:
    assert watch(ESC) is True


def test_ctrl_c_stops_the_wait() -> None:
    assert watch(CTRL_C) is True


def test_other_keys_do_not_stop_the_wait() -> None:
    assert watch("abc" + UP) is False
