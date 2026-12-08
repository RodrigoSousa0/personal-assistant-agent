"""D11.9c and D11.9d, integration: the session with the keyboard layer, against a real database.

The prompt, menus and key watcher are scripted fakes (`tests/keyboard_support.py`); the widgets
themselves are tested with prompt_toolkit's pipe input in `tests/unit`. What is proven here is what
the session does with them: the completion rows, the activity lines, Esc, the menus' parity with
typing (P14), the collapse of a closed list into the typed command's screen, the confirmation card
with No focused, `/skin` and `/theme`, and that nothing reaches the network or Ollama.
"""

from __future__ import annotations

import re
import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from pa.channel.owner_text import task_handle
from pa.cli import voice
from pa.cli.local_channel import AskPort, LocalOwnerChannel, LocalResult
from pa.cli.prefs import CliPrefs, load_prefs
from pa.cli.session import AppearanceHook, Session, SessionServices
from pa.cli.uiports import PromptRelay
from pa.cli.views import StatusInputs
from pa.core.models import ObligationState, RuntimeMode
from tests.cli_support import make_profile, make_ui
from tests.integration.d6_support import OWNER, World, build_world, rows
from tests.integration.test_john_cli_session import (
    Script,
    seed_proposed,
    services,
)
from tests.integration.test_owner_commands import day, seed_obligation
from tests.keyboard_support import FakeMenus, FakePrompt, FakeStop, calendar_confirmation_text


@pytest.fixture
def db(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def run_session(
    w: World,
    tmp_path: Path,
    *,
    prompt: FakePrompt | None = None,
    menus: FakeMenus | None = None,
    stop: FakeStop | None = None,
    profile: str = "strip80",
    typed: tuple[str, ...] = (),
    ask: Callable[..., str] | None = None,
    minimal: bool = False,
    live: bool = False,
    svc: SessionServices | None = None,
) -> tuple[int, str, Session]:
    ui, buffer = make_ui(profile, in_session=True)
    if live:
        ui.profile = replace(ui.profile, live=True)
        ui.scheduler = lambda delay, call: _NoTimer()  # no spinner thread in a test
    script = Script(*typed, "/quit")
    session = Session(
        svc or services(w, tmp_path, minimal=minimal, ask=ask),
        ui,
        script,
        interactive=True,
        prompt=prompt,
        menus=menus,
        stop=stop,
    )
    code = session.run()
    return code, buffer.getvalue(), session


class _NoTimer:
    def cancel(self) -> None:
        return None


def seeded_tasks(w: World) -> tuple[str, str, str]:
    a = seed_obligation(w, 1, "Book flights for Christmas", day(date(2026, 12, 24)))
    b = seed_obligation(w, 2, "Renew library card", day(date(2026, 11, 6)))
    c = seed_proposed(w, 3, "Return the borrowed drill")
    return a, b, c


# --- completion rows -----------------------------------------------------------------------


def test_the_slash_menu_lists_the_router_commands_in_help_order_with_a_summary(
    db: World, tmp_path: Path
) -> None:
    prompt = FakePrompt(["/quit"])
    _, _, session = run_session(db, tmp_path, prompt=prompt)
    assert prompt.attached is session
    items = session.completion_items("/")
    assert [i.text for i in items] == [f"/{n}" for n in voice.COMMAND_NAMES]
    for item, spec in zip(items, voice.COMMANDS, strict=True):
        assert item.meta == (spec.short or spec.summary) and item.meta


def test_the_menu_comes_from_the_one_registry_so_every_router_word_is_in_it() -> None:
    """The completion menu and `/help` read `voice.COMMANDS`; `test_command_parity` ties that table
    to the router's grammar. Here: no command has a second, private list."""
    import inspect

    from pa.cli import session as session_module

    source = inspect.getsource(session_module.Session.completion_items)
    assert "voice.COMMANDS" in source


def test_free_text_and_unknown_words_complete_to_nothing(db: World, tmp_path: Path) -> None:
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]))
    assert session.completion_items("what is due") == []
    assert session.completion_items("/nope x") == []
    assert session.completion_items("/tasks ") == []


def test_an_argument_menu_lists_ids_with_state_due_and_a_clipped_title(
    db: World, tmp_path: Path
) -> None:
    seeded_tasks(db)
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]))
    items = session.completion_items("/why ")
    metas = {i.text: i.meta for i in items}
    assert len(items) == 4  # the three seeded here and the world's own
    flights = next(m for m in metas.values() if "Book flights" in m)
    assert flights.startswith("open") and "24 Dec" in flights
    assert any(m.startswith("proposed") and "Return the borrowed" in m for m in metas.values())
    assert all(len(m.split("  ")[-1]) <= 22 for m in metas.values())  # the title is clipped


def test_titles_are_absent_from_the_argument_menu_under_minimal_replies(
    db: World, tmp_path: Path
) -> None:
    seeded_tasks(db)
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]), minimal=True)
    metas = [i.meta for i in session.completion_items("/why ")]
    assert metas and not any("Book" in m or "Renew" in m or "drill" in m for m in metas)


def test_accept_completes_only_proposed_tasks_and_done_only_open_ones(
    db: World, tmp_path: Path
) -> None:
    seeded_tasks(db)
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]))
    accept = session.completion_items("/accept ")
    done = session.completion_items("/done ")
    assert len(accept) == 1 and "proposed" in accept[0].meta
    assert len(done) == 3 and all("proposed" not in i.meta for i in done)


def test_source_names_complete_for_pause(db: World, tmp_path: Path) -> None:
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]))
    texts = [i.text for i in session.completion_items("/pause ")]
    assert {"gmail", "calendar", "whatsapp"} <= set(texts)


# --- the prompt drives the loop ----------------------------------------------------------


def test_the_session_reads_its_lines_from_the_prompt_and_leaves_on_quit(
    db: World, tmp_path: Path
) -> None:
    prompt = FakePrompt(["/status", "/quit"])
    code, out, _ = run_session(db, tmp_path, prompt=prompt)
    assert code == 0 and "Runtime" in out
    assert prompt.lines == []


def test_the_input_rule_is_drawn_above_each_prompt_and_the_hint_names_the_keys(
    db: World, tmp_path: Path
) -> None:
    prompt = FakePrompt(["/help", "/quit"])
    _, out, _ = run_session(db, tmp_path, prompt=prompt)
    assert out.count("─" * 80) >= 2  # the rule above each of the two prompts
    assert "Tab" in out and "completes" in out and "Esc" in out


def test_without_a_prompt_the_session_is_the_typed_one_with_the_v1_hint(
    db: World, tmp_path: Path
) -> None:
    _, out, _ = run_session(db, tmp_path, typed=("/help",))
    _, with_prompt, _ = run_session(db, tmp_path, prompt=FakePrompt(["/help", "/quit"]))
    rule = "─" * 80
    assert with_prompt.count(rule) == out.count(rule) + 2  # a rule above each prompt, only there
    assert "Type /help for commands, /quit to leave." in out


def test_ctrl_c_twice_leaves_with_zero_and_once_warns(db: World, tmp_path: Path) -> None:
    prompt = FakePrompt([KeyboardInterrupt, KeyboardInterrupt])
    code, out, _ = run_session(db, tmp_path, prompt=prompt)
    assert code == 0 and "Press Ctrl-C again or type /quit to leave." in out


def test_ctrl_d_at_the_prompt_leaves(db: World, tmp_path: Path) -> None:
    code, _, _ = run_session(db, tmp_path, prompt=FakePrompt([]))
    assert code == 0


def test_a_snooze_choice_prefills_the_next_prompt_instead_of_sending(
    db: World, tmp_path: Path
) -> None:
    seeded_tasks(db)
    menus = FakeMenus([0, 2])  # first task, then Snooze
    prompt = FakePrompt(["/tasks", "/quit"])
    run_session(db, tmp_path, prompt=prompt, menus=menus)
    assert prompt.prefills[0] == "" and prompt.prefills[1].startswith("/snooze #seed")
    assert prompt.prefills[1].endswith(" ")


# --- the toolbar reads only the database and the run-status file ---------------------------


def test_the_toolbar_reads_no_network_and_asks_for_no_probe(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the toolbar must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr("pa.cli.views.probe_ollama", refuse)
    base = services(db, tmp_path)
    probes: list[bool] = []

    def inputs(probe: bool) -> StatusInputs:
        probes.append(probe)
        return base.status_inputs(probe)

    svc = replace(base, status_inputs=inputs)
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]), svc=svc)
    probes.clear()
    facts = session.toolbar_facts()
    assert probes == [False]  # never the Ollama probe
    assert facts.owner == OWNER


def test_the_toolbar_owner_is_the_trusted_owner_even_when_the_typed_line_names_another(
    db: World, tmp_path: Path
) -> None:
    prompt = FakePrompt(["owner_id=owner_b hello", "/quit"])
    _, _, session = run_session(db, tmp_path, prompt=prompt)
    assert session.toolbar_facts().owner == OWNER
    assert session.toolbar_facts().owner != "owner_b"


def test_the_toolbar_shows_the_model_state_the_run_status_file_recorded(
    db: World, tmp_path: Path
) -> None:
    _, _, session = run_session(db, tmp_path, prompt=FakePrompt(["/quit"]))
    facts = session.toolbar_facts()
    assert facts.model.value in {"unknown", "ready", "loading", "unreachable"}


# --- activity lines and the stop key ------------------------------------------------------


class ReportingAsk:
    """The ask path of a paired owner that reports its tool calls (like `LazyCliAsk`)."""

    available = True
    reports_activity = True

    def __init__(self, calls: list[tuple[str, str | None]], reply: str = "Done.") -> None:
        self._calls = calls
        self._reply = reply
        self.activity_given = False

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str:
        self.activity_given = on_activity is not None
        if on_activity is not None:
            for tool, category in self._calls:
                on_activity(tool, category)
        return self._reply


def services_with_ask(w: World, tmp_path: Path, ask: AskPort) -> SessionServices:
    base = services(w, tmp_path)
    channel = LocalOwnerChannel(w.store, OWNER, w.clock, RuntimeMode.FIXTURE, ask=ask)
    return replace(base, channel=channel)


def test_each_tool_call_prints_one_catalogued_activity_line(db: World, tmp_path: Path) -> None:
    ask = ReportingAsk(
        [("calendar_read", None), ("calendar_read", None), ("web_search", "blocked")]
    )
    svc = services_with_ask(db, tmp_path, ask)
    prompt = FakePrompt(["can dinner move?", "/quit"])
    _, out, _ = run_session(db, tmp_path, prompt=prompt, svc=svc, live=True)
    assert ask.activity_given
    assert out.count("┊ Calendar  looked at your calendar") == 2
    assert "┊ Web       searched the web, not repeated" in out


def test_an_unknown_tool_gets_the_generic_line_never_its_name(db: World, tmp_path: Path) -> None:
    ask = ReportingAsk([("mcp_secret_title_tool", None)])
    svc = services_with_ask(db, tmp_path, ask)
    _, out, _ = run_session(
        db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc, live=True
    )
    assert "┊ Tool      used a tool" in out and "secret_title" not in out


def test_activity_lines_follow_the_transport_language(db: World, tmp_path: Path) -> None:
    ask = ReportingAsk([("calendar_read", None)])
    svc = replace(services_with_ask(db, tmp_path, ask), language="pt")
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["olá?", "/quit"]), svc=svc, live=True)
    assert "consultou a tua agenda" in out


def test_without_a_live_terminal_there_are_no_activity_lines(db: World, tmp_path: Path) -> None:
    """The callback a terminal that cannot animate gets draws nothing per tool call; only a
    question the model has not started on gets its one line (below)."""
    ask = ReportingAsk([("calendar_read", None)])
    svc = services_with_ask(db, tmp_path, ask)
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc)
    assert "┊" not in out and "Waiting for the model" not in out


def test_without_a_live_terminal_a_question_the_model_has_not_started_on_gets_one_line(
    db: World, tmp_path: Path
) -> None:
    from pa.cli.harness_client import SLOW, STAGE

    ask = ReportingAsk([(STAGE, "waiting"), (SLOW, None)])
    svc = services_with_ask(db, tmp_path, ask)
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc)
    assert out.count("Waiting for the model") == 1 and "Ctrl+C" in out
    assert "┊" not in out


def test_the_screen_reader_gets_one_working_line_and_no_activity(db: World, tmp_path: Path) -> None:
    ask = ReportingAsk([("calendar_read", None)])
    svc = services_with_ask(db, tmp_path, ask)
    _, out, _ = run_session(db, tmp_path, typed=("hello?",), svc=svc, profile="sr80", live=True)
    assert out.count("Working on it...") == 1 and "┊" not in out


def test_an_ask_path_without_activity_is_called_the_old_way(db: World, tmp_path: Path) -> None:
    """Telegram and `john ask` pass no callback; a plain ask path never gets the keyword."""
    seen: list[str] = []

    class Plain:
        available = True

        def answer(self, text: str) -> str:
            seen.append(text)
            return "ok"

    svc = services_with_ask(db, tmp_path, Plain())
    _, out, _ = run_session(
        db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc, live=True
    )
    assert seen == ["hello?"] and "┊" not in out
    channel = LocalOwnerChannel(db.store, OWNER, db.clock, RuntimeMode.FIXTURE, ask=Plain())
    assert channel.run("a question").text == "ok"
    called: list[object] = []
    reporting = ReportingAsk([("calendar_read", None)])
    chan2 = LocalOwnerChannel(db.store, OWNER, db.clock, RuntimeMode.FIXTURE, ask=reporting)
    chan2.run("a question")
    assert not reporting.activity_given  # no callback given: none passed
    chan2.run("a question", on_activity=lambda t, c: called.append((t, c)))
    assert called == [("calendar_read", None)]


def test_esc_while_the_model_answers_prints_the_stop_line_and_returns_to_the_prompt(
    db: World, tmp_path: Path
) -> None:
    release = threading.Event()

    class Slow:
        available = True

        def answer(self, text: str) -> str:
            release.wait(5)
            return "too late"

    svc = services_with_ask(db, tmp_path, Slow())
    stop = FakeStop(after_s=0.1)
    try:
        code, out, _ = run_session(
            db,
            tmp_path,
            prompt=FakePrompt(["a slow question", "/status", "/quit"]),
            svc=svc,
            stop=stop,
        )
    finally:
        release.set()
    assert code == 0 and stop.watching == 1
    assert "\u2013 Stopped. John AI did not finish this answer." in out
    assert "too late" not in out and "Runtime" in out  # the next command ran


def test_a_result_that_finished_before_the_stop_is_still_shown(db: World, tmp_path: Path) -> None:
    class Quick:
        available = True

        def answer(self, text: str) -> str:
            return "Saturday works."

    svc = services_with_ask(db, tmp_path, Quick())
    stop = FakeStop()  # never pressed
    _, out, _ = run_session(
        db, tmp_path, prompt=FakePrompt(["can it move?", "/quit"]), svc=svc, stop=stop
    )
    assert "Saturday works." in out and "Stopped" not in out


def test_a_failure_in_the_answer_reaches_the_session_not_the_thread(
    db: World, tmp_path: Path
) -> None:
    class Broken:
        available = True

        def answer(self, text: str) -> str:
            raise RuntimeError("boom with a stack")

    svc = services_with_ask(db, tmp_path, Broken())
    code, out, session = run_session(
        db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc, stop=FakeStop()
    )
    assert code == 0 and session.failed
    assert "Traceback" not in out


def test_the_first_answer_hint_is_printed_once_per_session(db: World) -> None:
    ui, buffer = make_ui("ember80", in_session=True)
    ui.profile = replace(ui.profile, live=True)
    ticks: list[Callable[[], None]] = []

    def schedule(delay: float, call: Callable[[], None]) -> _NoTimer:
        ticks.append(call)
        return _NoTimer()

    ui.scheduler = schedule
    clock = [0.0]
    ui.clock = lambda: clock[0]
    ui.status_factory = lambda label: _Handle()
    for _ in range(2):
        with ui.spinner("Thinking…", hint="the first answer can take about 20 s"):
            for call in list(ticks):
                call()  # the 300 ms show
            clock[0] += 16.0
            for call in list(ticks):
                call()  # a tick at 16 s
        ticks.clear()
        clock[0] = 0.0
    assert buffer.getvalue().count("the first answer can take about 20 s") == 1


class _Handle:
    def update(self, label: str) -> None:
        return None

    def stop(self) -> None:
        return None


# --- menus: parity with typing, collapse, bars --------------------------------------------


def typed_output(w: World, tmp_path: Path, *lines: str, profile: str = "strip80") -> str:
    ui, buffer = make_ui(profile, in_session=True)
    Session(services(w, tmp_path), ui, Script(*lines, "/quit"), interactive=True).run()
    return buffer.getvalue()


def channel_lines(w: World, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    original = LocalOwnerChannel.run

    def record(self: LocalOwnerChannel, text: str, **kwargs: Any) -> LocalResult:
        seen.append(text)
        return original(self, text, **kwargs)

    monkeypatch.setattr(LocalOwnerChannel, "run", record)
    return seen


def test_a_closed_task_list_leaves_exactly_the_typed_tasks_screen(
    db: World, tmp_path: Path
) -> None:
    seeded_tasks(db)
    menus = FakeMenus([None])  # opened, then Esc
    _, with_menu, _ = run_session(db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=menus)
    plain = typed_output(db, tmp_path, "/tasks")
    # the same screen after the same banner and rule: the menu added nothing to the transcript
    assert with_menu.count("Your tasks") == plain.count("Your tasks") == 1
    table = plain[plain.index("Your tasks") :].split("\n\n")[0]
    assert table in with_menu
    kind, title, rows_ = menus.shown[0]
    assert kind == "list" and title.startswith("Your tasks (3)") and "proposed (1)" in title
    assert len(rows_) == 4


def test_task_menu_rows_carry_the_short_id_state_due_and_title(db: World, tmp_path: Path) -> None:
    seeded_tasks(db)
    menus = FakeMenus([None])
    run_session(db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=menus)
    rows_ = menus.shown[0][2]
    assert rows_[0].startswith("#seed_2") and "Renew library card" in rows_[0]  # soonest first
    assert "open" in rows_[0] and "6 Nov" in rows_[0]
    assert any("proposed" in r and "Return the borrowed drill" in r for r in rows_)


def test_choosing_why_runs_the_typed_why_line_and_echoes_it(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded_tasks(db)
    lines = channel_lines(db, monkeypatch)
    menus = FakeMenus([0, 0])  # the first row (soonest), then Why
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=menus)
    rows_ = menus.shown[0][2]
    short = rows_[0].split()[0]
    assert menus.shown[1][2] == ("Why", "Done", "Snooze", "Back")
    assert f"→ /why {short}" in out and "Task " in out and "Renew library card" in out
    # `/why` is a read that never reaches the channel: the menu sent nothing typed `/why` would not
    assert lines == []
    typed = typed_output(db, tmp_path, f"/why {short}")
    assert typed[typed.index("Task ") :].split("\n\n")[0] in out


def test_menu_actions_send_exactly_the_typed_line_through_the_channel(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P14: Done and Dismiss and Accept from the action bar change what typing them changes, and
    send the same channel line."""
    _, _, c = seeded_tasks(db)
    sent = channel_lines(db, monkeypatch)
    # rows: b (Renew, 6 Nov), a (Flights, 24 Dec), the world's own task, the proposed c; after b is
    # done the proposed one is the third row
    for index, bar_index, expected in ((0, 1, "/done"), (2, 0, "/accept")):
        sent.clear()
        run_session(
            db,
            tmp_path,
            prompt=FakePrompt(["/tasks", "/quit"]),
            menus=FakeMenus([index, bar_index]),
        )
        assert len(sent) == 1 and sent[0].startswith(
            expected + " obl_seed_"
        )  # the channel gets the full ID
    assert rows(db.store, "SELECT state FROM obligations WHERE obligation_id = ?", c)[0][0] == (
        ObligationState.ACTIVE.value
    )
    # the same effect when typed, on a second world
    (tmp_path / "typed").mkdir()
    other = build_world(tmp_path / "typed")
    try:
        _, _, c2 = seeded_tasks(other)
        monkeypatch.undo()
        channel_lines(other, monkeypatch)
        typed_output(other, tmp_path, f"/accept {c2}")
        assert rows(other.store, "SELECT state FROM obligations WHERE obligation_id = ?", c2)[0][
            0
        ] == (ObligationState.ACTIVE.value)
    finally:
        other.store.close()


def test_back_and_escape_do_nothing(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded_tasks(db)
    sent = channel_lines(db, monkeypatch)
    for answers in ([0, 3], [0, None]):  # Back, then Esc on the bar
        run_session(
            db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=FakeMenus(list(answers))
        )
    assert sent == []


def test_a_proposed_task_gets_accept_dismiss_why_back(db: World, tmp_path: Path) -> None:
    seeded_tasks(db)
    menus = FakeMenus([3, 3])  # the proposed task is the last row
    run_session(db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=menus)
    assert menus.shown[1][2] == ("Accept", "Dismiss", "Why", "Back")


def test_a_bare_command_opens_a_list_and_the_choice_is_echoed(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, c = seeded_tasks(db)
    sent = channel_lines(db, monkeypatch)
    menus = FakeMenus([0])  # `/accept` with no ID: the only proposed task
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/accept", "/quit"]), menus=menus)
    assert sent == [f"/accept {c}"] and f"→ /accept {task_handle(c)}" in out
    assert rows(db.store, "SELECT state FROM obligations WHERE obligation_id = ?", c)[0][0] == (
        ObligationState.ACTIVE.value
    )
    assert menus.shown[0][0] == "list" and menus.shown[0][1] == "Which one?"


def test_menus_never_open_for_a_shell_verb(db: World, tmp_path: Path) -> None:
    from pa.cli.session import run_line

    seeded_tasks(db)
    ui, _ = make_ui("ember80")
    menus = FakeMenus([])
    session = Session(
        services(db, tmp_path), ui, Script(), interactive=True, in_session=False, menus=menus
    )
    assert session.run_line("/tasks") == 0 and menus.shown == []
    assert run_line is not None


def test_inbox_offers_look_at_it_and_deny(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.integration.test_owner_cli import waiting_move_with_request

    waiting_move_with_request(db)
    sent = channel_lines(db, monkeypatch)
    menus = FakeMenus([0, 1])  # the approval, then Deny
    run_session(db, tmp_path, prompt=FakePrompt(["/inbox", "/quit"]), menus=menus)
    assert menus.shown[1][2] == ("Look at it", "Deny", "Back")
    assert sent and sent[-1].startswith("/deny ")


def test_tools_opens_a_page_bar_that_runs_the_typed_page(db: World, tmp_path: Path) -> None:
    menus = FakeMenus([1])  # Skills
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/tools", "/quit"]), menus=menus)
    assert menus.shown[0][1] == "Open a page:"
    assert menus.shown[0][2] == ("Sources", "Skills", "MCP servers", "Web sites")
    assert "→ /skills" in out


def test_sources_list_then_the_account_actions(db: World, tmp_path: Path) -> None:
    menus = FakeMenus([None])
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/sources", "/quit"]), menus=menus)
    kind, title, rows_ = menus.shown[0]
    assert kind == "list" and title.startswith("Sources")
    assert any("Gmail" in r for r in rows_) and "Sources" in out  # the static screen stays


def test_skills_list_has_details_and_turn_off(db: World, tmp_path: Path) -> None:
    menus = FakeMenus([0, 1])  # first skill, then Turn off
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/skills", "/quit"]), menus=menus)
    assert menus.shown[1][2] == ("Details", "Turn off", "Back")
    assert "→ /skills disable " in out


# --- confirmation cards: No is focused ----------------------------------------------------


def test_a_confirmation_is_a_card_then_a_bar_with_the_language_yes_letter(
    db: World, tmp_path: Path
) -> None:
    menus = FakeMenus([False])
    _, out, _ = run_session(
        db,
        tmp_path,
        prompt=FakePrompt(["/sites add https://docs.example.org", "/quit"]),
        menus=menus,
    )
    assert menus.shown[-1][0] == "confirm" and menus.yes_keys == [("y",)]
    assert menus.shown[-1][2] == ("No", "Yes")  # No is the first and the focused word
    assert "Add this site?" in out and "Nothing was changed." in out


def test_a_portuguese_owner_gets_sim_nao_and_s(db: World, tmp_path: Path) -> None:
    menus = FakeMenus([False])
    svc = replace(services(db, tmp_path), language="pt")
    run_session(
        db,
        tmp_path,
        prompt=FakePrompt(["/sites add https://docs.example.org", "/quit"]),
        menus=menus,
        svc=svc,
    )
    assert menus.shown[-1][2] == ("Não", "Sim") and menus.yes_keys == [("s",)]


def test_declining_the_card_changes_nothing_and_confirming_does(db: World, tmp_path: Path) -> None:
    def sites(answer: bool) -> list[str]:
        menus = FakeMenus([answer])
        run_session(
            db,
            tmp_path,
            prompt=FakePrompt(["/sites add https://docs.example.org", "/quit"]),
            menus=menus,
        )
        return [r["host"] for r in rows(db.store, "SELECT host FROM web_sites")]

    assert sites(False) == []
    assert len(sites(True)) == 1


def test_the_relay_turns_a_calendar_confirmation_into_a_card(db: World, tmp_path: Path) -> None:
    text = calendar_confirmation_text()
    menus = FakeMenus([True, False])
    relay = PromptRelay(lambda prompt: "typed")
    svc = replace(services(db, tmp_path), relay=relay)
    seen: list[tuple[str, str]] = []

    class Probe(FakePrompt):
        def read(self, prefill: str = "") -> str:
            if relay.card is not None and not seen:
                seen.append(("yes", relay.card(text)))
                seen.append(("no", relay.card(text)))
            return super().read(prefill)

    ui_out = run_session(db, tmp_path, prompt=Probe(["/quit"]), menus=menus, svc=svc)[1]
    assert seen == [("yes", "y"), ("no", "")]
    assert "Confirm this change?" in ui_out and "Move: Dinner with Mark" in ui_out
    assert relay.card is None  # removed when the session ends
    assert relay("anything") == "typed"  # and the typed path is the fallback


def test_the_relay_card_title_and_yes_letter_follow_the_language(db: World, tmp_path: Path) -> None:
    text = calendar_confirmation_text()
    relay = PromptRelay(lambda prompt: "typed")
    svc = replace(services(db, tmp_path), relay=relay, language="pt")
    answers: list[str] = []

    class Probe(FakePrompt):
        def read(self, prefill: str = "") -> str:
            if relay.card is not None and not answers:
                answers.append(relay.card(text))
            return super().read(prefill)

    out = run_session(db, tmp_path, prompt=Probe(["/quit"]), menus=FakeMenus([True]), svc=svc)[1]
    assert answers == ["s"] and "Confirmar esta alteração?" in out


def test_a_text_that_is_not_a_confirmation_is_asked_the_old_way(db: World, tmp_path: Path) -> None:
    relay = PromptRelay(lambda prompt: "typed answer")
    svc = replace(services(db, tmp_path), relay=relay)
    got: list[str] = []

    class Probe(FakePrompt):
        def read(self, prefill: str = "") -> str:
            if relay.card is not None and not got:
                got.append(relay.card("Some other question? "))
            return super().read(prefill)

    run_session(db, tmp_path, prompt=Probe(["/quit"]), menus=FakeMenus([]), svc=svc)
    assert got == ["/quit"]  # the session's own typed input answered it


def test_no_card_is_installed_without_menus(db: World, tmp_path: Path) -> None:
    relay = PromptRelay(lambda prompt: "typed")
    svc = replace(services(db, tmp_path), relay=relay)
    seen: list[object] = []

    class Probe(FakePrompt):
        def read(self, prefill: str = "") -> str:
            seen.append(relay.card)
            return super().read(prefill)

    run_session(db, tmp_path, prompt=Probe(["/quit"]), menus=None, svc=svc)
    assert seen == [None]


# --- /skin and /theme ---------------------------------------------------------------------


def test_skin_inside_the_session_saves_and_rebuilds_the_prompt_and_menus(
    db: World, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    env: dict[str, str] = {}
    fresh_ui, fresh_out = make_ui("harbor80", in_session=True)
    hook = AppearanceHook(data, lambda: load_prefs(data), env, lambda: fresh_ui)
    svc = replace(services(db, tmp_path), appearance=hook)
    prompt = FakePrompt(["/skin harbor", "/quit"])
    menus = FakeMenus([])
    _, out, session = run_session(db, tmp_path, prompt=prompt, menus=menus, svc=svc)
    out += fresh_out.getvalue()  # the console was swapped for the new skin's
    assert session._ui.profile.skin == "harbor"
    assert load_prefs(data).prefs == CliPrefs(skin="harbor")
    assert prompt.restyled == [fresh_ui.profile] and menus.restyled == [fresh_ui.profile]
    assert "Skin set to" in out


def test_theme_inside_the_session_and_a_bad_name(db: World, tmp_path: Path) -> None:
    data = tmp_path / "data"
    fresh_ui, fresh_out = make_ui("ember_light80", in_session=True)
    hook = AppearanceHook(data, lambda: load_prefs(data), {}, lambda: fresh_ui)
    svc = replace(services(db, tmp_path), appearance=hook)
    prompt = FakePrompt(["/theme light", "/theme purple", "/skin nope", "/quit"])
    _, out, _ = run_session(db, tmp_path, prompt=prompt, svc=svc)
    out += fresh_out.getvalue()  # after the first change the console is the new skin's
    assert load_prefs(data).prefs.theme == "light" and load_prefs(data).prefs.skin is None
    assert len(prompt.restyled) == 1  # only the successful change rebuilds
    assert "dark, light or auto" in out and "There is no skin called nope" in out


def test_skin_without_an_argument_lists_and_does_not_rebuild(db: World, tmp_path: Path) -> None:
    data = tmp_path / "data"
    fresh_ui, _ = make_ui("ember80", in_session=True)
    hook = AppearanceHook(data, lambda: load_prefs(data), {}, lambda: fresh_ui)
    svc = replace(services(db, tmp_path), appearance=hook)
    prompt = FakePrompt(["/skin", "/quit"])
    _, out, _ = run_session(db, tmp_path, prompt=prompt, svc=svc)
    assert "Skins" in out and "ember" in out and prompt.restyled == []


def test_skin_without_a_hook_says_so(db: World, tmp_path: Path) -> None:
    _, out, session = run_session(db, tmp_path, prompt=FakePrompt(["/skin ember", "/quit"]))
    assert "/skin is not available here." in out and session.failed


# --- snapshots across the design's profiles -----------------------------------------------


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79", "mono80"])
def test_menu_rows_and_bars_snapshot(db: World, tmp_path: Path, profile: str) -> None:
    from tests.cli_support import assert_snapshot

    seeded_tasks(db)
    menus = FakeMenus([0, 3])
    run_session(db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=menus, profile=profile)
    lines = []
    for kind, title, shown in menus.shown:
        lines.append(f"{kind}: {title!r}")
        lines.extend(f"  | {row}" for row in shown)
    # the world's own task has a random ID: the snapshot pins the layout, not the hash
    text = re.sub(r"#[0-9a-f]{6}\b", "#xxxxxx", "\n".join(lines))
    assert_snapshot("menu_tasks", text + "\n", profile)


@pytest.mark.parametrize("profile", ["strip80", "ember80", "narrow60", "ascii79", "mono80"])
def test_confirmation_card_snapshot(db: World, tmp_path: Path, profile: str) -> None:
    from tests.cli_support import assert_snapshot

    relay = PromptRelay(lambda prompt: "typed")
    svc = replace(services(db, tmp_path), relay=relay)

    class Probe(FakePrompt):
        def read(self, prefill: str = "") -> str:
            if relay.card is not None and not self.prefills:
                relay.card(calendar_confirmation_text())
            return super().read(prefill)

    _, out, _ = run_session(
        db, tmp_path, prompt=Probe(["/quit"]), menus=FakeMenus([False]), svc=svc, profile=profile
    )
    lines = out.splitlines()
    first = next(i for i, line in enumerate(lines) if "Confirm this change?" in line)
    assert_snapshot("confirm_card", "\n".join(lines[first : first + 5]) + "\n", profile)


def test_make_profile_is_unchanged_by_the_new_fields() -> None:
    assert make_profile("ember80").decor


def test_a_menu_choice_echoes_the_handle_and_sends_the_full_id(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11.10: the echoed line of a picked task shows `#` and six characters, never the 36
    characters of a real ID; the dispatcher still gets the whole ID."""
    long_id = "obl_0f3a9c1d2e4b4c5d8e6f7a8b9c0d1e2f"
    seed_obligation(db, 1, "Echo task", day(date(2020, 1, 1)), obligation_id=long_id)
    sent = channel_lines(db, monkeypatch)

    _, out, _ = run_session(
        db, tmp_path, prompt=FakePrompt(["/tasks", "/quit"]), menus=FakeMenus([0, 1])
    )

    assert sent == [f"/done {long_id}"]
    assert "/done #0f3a9c" in out and long_id not in out and "obl_0f3a9c" not in out


def test_h2b_a_stage_change_prints_no_line_on_a_live_or_a_still_terminal(
    db: World, tmp_path: Path
) -> None:
    """The stage replaces the spinner's label (`test_the_spinner_label_can_be_replaced`); it never
    adds a line, and a terminal that cannot animate draws nothing for it either."""
    from pa.cli.harness_client import STAGE

    calls: list[tuple[str, str | None]] = [(STAGE, "model 1/8"), (STAGE, "tool calendar 2/8")]
    ask = ReportingAsk(calls)
    svc = services_with_ask(db, tmp_path, ask)
    _, out, _ = run_session(
        db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc, live=True
    )
    assert ask.activity_given and "┊" not in out and "model 1/8" not in out
    quiet = ReportingAsk(calls)
    svc = services_with_ask(db, tmp_path, quiet)
    _, still, _ = run_session(db, tmp_path, prompt=FakePrompt(["hello?", "/quit"]), svc=svc)
    assert "model 1/8" not in still and "┊" not in still


def test_h3_stop_without_john_run_says_nothing_is_running(db: World, tmp_path: Path) -> None:
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/stop", "/quit"]))
    assert "Nothing is running." in out and "Traceback" not in out


def test_h3_stop_with_john_run_up_goes_to_the_supervisor_and_prints_its_line(
    db: World, tmp_path: Path
) -> None:
    class Running(ReportingAsk):
        def stop(self) -> str:
            return "Stopping: John AI makes no further step in this answer."

    svc = services_with_ask(db, tmp_path, Running([]))
    _, out, _ = run_session(db, tmp_path, prompt=FakePrompt(["/stop", "/quit"]), svc=svc)
    assert "Stopping: John AI makes no further step in this answer." in out
