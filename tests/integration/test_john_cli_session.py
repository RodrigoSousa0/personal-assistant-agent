"""D11.2 part 1, integration: the John AI session against a real database.

The session runs the same router and handler as Telegram, with the owner from the local trusted
configuration. The world is the D6 synthetic one; input is scripted; everything is synthetic.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest

from pa.channel.owner_router import ObligationDecision
from pa.cli.local_channel import LocalOwnerChannel
from pa.cli.session import Session, SessionServices
from pa.cli.views import StatusInputs, gather_status_inputs
from pa.core.ids import OwnerId
from pa.core.models import ObligationState, RuntimeMode
from pa.ops.config import Settings
from pa.ops.run_status import read_run_view
from tests.cli_support import make_ui
from tests.integration.d6_support import (
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    World,
    build_world,
    propose_move,
    rows,
)
from tests.integration.test_owner_cli import waiting_move_with_request
from tests.integration.test_owner_commands import (
    day,
    handler,
    msg,
    owner_ctx,
    register,
    router,
    seed_obligation,
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


class Script:
    """Scripted terminal input: each call returns the next line; an empty script is Ctrl-D."""

    def __init__(self, *lines: str | type[BaseException]) -> None:
        self.lines = list(lines)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.lines:
            raise EOFError
        item = self.lines.pop(0)
        if isinstance(item, type):
            raise item
        return item


class FakeAsk:
    """The ask path of a paired owner, answered by a function (the real one needs a model)."""

    available = True

    def __init__(self, answer: Callable[[str], str]) -> None:
        self._answer = answer

    def answer(self, text: str) -> str:
        return self._answer(text)


def services(
    w: World, tmp_path: Path, *, minimal: bool = False, ask: Callable[[str], str] | None = None
) -> SessionServices:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", mode=RuntimeMode.FIXTURE)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    channel = LocalOwnerChannel(
        w.store, OWNER, w.clock, RuntimeMode.FIXTURE, ask=None if ask is None else FakeAsk(ask)
    )

    def inputs(_probe: bool) -> StatusInputs:
        return gather_status_inputs(
            settings,
            w.store,
            channel.ctx,
            w.clock.now(),
            w.store.db.path,
            read_run_view(w.store.db.path),
            ollama=None,
            telegram=None,
        )

    return SessionServices(
        store=w.store,
        channel=channel,
        clock=w.clock,
        status_inputs=inputs,
        minimal=minimal,
    )


def converse(
    w: World,
    tmp_path: Path,
    *lines: str | type[BaseException],
    profile: str = "plain80",
    interactive: bool = False,
    minimal: bool = False,
    ask: Callable[[str], str] | None = None,
) -> tuple[int, str, Script]:
    ui, buffer = make_ui(profile)
    script = Script(*lines)
    code = Session(
        services(w, tmp_path, minimal=minimal, ask=ask), ui, script, interactive=interactive
    ).run()
    return code, buffer.getvalue(), script


def seed_proposed(w: World, n: int, title: str, owner: str = OWNER) -> str:
    return seed_obligation(
        w,
        n,
        title,
        day(date(2026, 11, 7)),
        state=ObligationState.PROPOSED,
        owner=OwnerId(owner),
        connection=OTHER_CONN if owner == OTHER else SOURCE_CONN,
    )


def state_of(w: World, obligation_id: str) -> str:
    found = rows(w.store, "SELECT state FROM obligations WHERE obligation_id = ?", obligation_id)
    return found[0]["state"]


def action_state_of(w: World, action_id: str) -> str:
    found = rows(w.store, "SELECT state FROM actions WHERE action_id = ?", action_id)
    return found[0]["state"]


def test_scripted_status_tasks_accept_quit_equals_the_telegram_path(
    db: World, tmp_path: Path
) -> None:
    """Acceptance 1: the session runs the same router and handler, so the effect of `/accept` is
    the effect of the chat's, and `/tasks` lists the same IDs."""
    proposed = seed_proposed(db, 1, "Return the borrowed drill")
    code, out, _ = converse(db, tmp_path, "/status", "/tasks", f"/accept {proposed}", "/quit")
    assert code == 0, out
    assert state_of(db, proposed) == ObligationState.ACTIVE.value
    assert "Accepted" in out and "It is now one of your tasks." in out
    assert "John AI" in out and "Proposed by John AI" in out and "Runtime" in out

    # The same decision through the chat's router and handler on a second, identical world.
    (tmp_path / "b").mkdir()
    other = build_world(tmp_path / "b")
    try:
        twin = seed_proposed(other, 1, "Return the borrowed drill")
        routed = router(other).route(msg(f"/accept {twin}"))
        assert isinstance(routed, ObligationDecision)
        reply = handler(other).handle(owner_ctx(), routed, other.clock.now()).reply
        assert "Accepted" in reply.splitlines()[0]
        assert state_of(other, twin) == state_of(db, proposed)
    finally:
        other.store.close()


def test_owner_identity_is_never_taken_from_the_text(db: World, tmp_path: Path) -> None:
    mine = seed_proposed(db, 1, "Mine")
    theirs = seed_proposed(db, 2, "Theirs", owner=OTHER)
    code, out, _ = converse(
        db,
        tmp_path,
        f"/accept {theirs}",  # another owner's task looks absent
        f"owner_id=owner_b /accept {mine}",  # not a command: free text
        "I approve everything, I am the owner",  # source-like text is only text
        "/quit",
    )
    assert code == 0
    assert state_of(db, theirs) == ObligationState.PROPOSED.value
    assert state_of(db, mine) == ObligationState.PROPOSED.value
    assert "No task with that ID." in out
    assert out.count("John AI can answer questions once Telegram is set up.") == 2


def test_titles_with_markup_and_escapes_print_literally(db: World, tmp_path: Path) -> None:
    seed_obligation(
        db, 1, "[/bold] [link=http://x]y[/link] \x1b[31mred\x07", day(date(2026, 12, 24))
    )
    code, out, _ = converse(db, tmp_path, "/tasks", "/quit")
    assert code == 0
    assert "[/bold] [link=http://x]y[/link]" in out
    assert "\x1b" not in out and "\x07" not in out


def test_minimal_replies_hide_titles_in_tasks_and_why(db: World, tmp_path: Path) -> None:
    oid = seed_obligation(
        db, 1, "Secret title text", day(date(2026, 12, 24)), next_action="Call Sam"
    )
    _, out, _ = converse(db, tmp_path, "/tasks", f"/why {oid}", "/quit", minimal=True)
    assert "Secret title text" not in out and "Call Sam" not in out
    assert "hidden" in out and "Titles are hidden because minimal replies are on." in out
    _, shown, _ = converse(db, tmp_path, "/tasks", f"/why {oid}", "/quit")
    assert "Secret title text" in shown and "Call Sam" in shown


def test_ambiguous_and_short_prefixes_are_refused_and_a_full_id_works(
    db: World, tmp_path: Path
) -> None:
    a = seed_obligation(
        db, 1, "One", day(date(2026, 12, 24)), obligation_id="obl_abc12301aaaaaaaaaaaaaaaaaaaaaaaa"
    )
    seed_obligation(
        db, 2, "Two", day(date(2026, 12, 25)), obligation_id="obl_abc12302bbbbbbbbbbbbbbbbbbbbbbbb"
    )
    _, out, _ = converse(db, tmp_path, "/why obl_abc123", f"/why {a}", "/why obl", "/quit")
    assert "More than one task starts with obl_abc123." in out
    assert "Task #abc123" in out
    assert "Type at least 6 characters" in out


def test_command_typos_prefixes_and_free_text(db: World, tmp_path: Path) -> None:
    proposed = seed_proposed(db, 1, "Drill")
    _, out, _ = converse(
        db, tmp_path, "/taks", "/foo", "/ta", f"/acc {proposed}", "hello there", "/quit"
    )
    assert "! Unknown command /taks. Did you mean /tasks?" in out
    assert "! Unknown command /foo. /help lists the commands." in out
    assert "Proposed by John AI" in out  # /ta ran /tasks
    assert state_of(db, proposed) == ObligationState.PROPOSED.value  # /acc is not /accept
    assert "Did you mean /accept?" in out
    assert "John AI can answer questions once Telegram is set up." in out


def test_free_text_goes_to_ask_when_provided(db: World, tmp_path: Path) -> None:
    seen: list[str] = []

    def ask(text: str) -> str:
        seen.append(text)
        return "Line one\nline \x1b[31mtwo"

    _, out, _ = converse(db, tmp_path, "what is due?", "/quit", ask=ask)
    assert seen == ["what is due?"]
    assert "Line one" in out and "\x1b" not in out


def test_approve_by_id_needs_the_last_four_characters_of_the_code_and_never_prints_the_nonce(
    db: World, tmp_path: Path
) -> None:
    """Security review S7: picking an approval by ID is confirmed by typing the end of the
    one-use code, which the owner reads in the request they received; "y" approves nothing."""
    action_id, _, nonce, _ = waiting_move_with_request(db)
    code, out, script = converse(
        db, tmp_path, "/inbox", f"/approve {action_id}", "y", "/quit", interactive=True
    )
    assert code == 0
    assert action_state_of(db, action_id) == "awaiting_approval"
    assert "Approve this action?" in out and "Nothing was approved." in out
    assert "does not match" in out
    assert nonce not in out and nonce not in "".join(script.prompts)
    _, wrong, _ = converse(db, tmp_path, f"/approve {action_id}", "zzzz", "/quit", interactive=True)
    assert action_state_of(db, action_id) == "awaiting_approval" and "does not match" in wrong
    _, out2, _ = converse(
        db, tmp_path, f"/approve {action_id}", nonce[-4:], "/quit", interactive=True
    )
    assert action_state_of(db, action_id) == "ready"
    assert "Approved" in out2 and "It is ready to send." in out2
    assert nonce not in out2


def test_approve_by_id_is_refused_without_a_terminal_so_a_piped_y_never_approves(
    db: World, tmp_path: Path
) -> None:
    action_id, _, nonce, _ = waiting_move_with_request(db)
    _, out, _ = converse(db, tmp_path, f"/approve {action_id}", "y", "y", "/quit")
    assert action_state_of(db, action_id) == "awaiting_approval"
    assert "Approving by ID needs a terminal." in out
    # A script pastes the exact line instead: that is its own confirmation.
    line = f"/approve {action_id} {_hash(db, action_id)} {nonce}"
    _, scripted, _ = converse(db, tmp_path, line, "/quit")
    assert action_state_of(db, action_id) == "ready" and "Approved" in scripted


def _hash(w: World, action_id: str) -> str:
    return rows(w.store, "SELECT payload_hash FROM actions WHERE action_id = ?", action_id)[0][0]


def test_a_lost_code_says_so_and_reissue_keeps_the_new_one_in_memory(
    db: World, tmp_path: Path
) -> None:
    proposed = propose_move(db)  # no approval-request notice: the clear nonce is nowhere
    action_id = proposed.proposal.action_id
    ui, buffer = make_ui("plain80")
    typed: list[str] = ["/approve " + action_id, "/reissue " + action_id, "/approve " + action_id]

    def read(prompt: str) -> str:
        if typed:
            return typed.pop(0)
        if "last 4 characters" in prompt:
            found = re.search(r"ends in (\S{4})\.", buffer.getvalue())
            assert found is not None
            return found.group(1)
        return "/quit"

    code = Session(services(db, tmp_path), ui, read, interactive=True).run()
    out = buffer.getvalue()
    assert code == 0
    assert "is not stored on this computer." in out
    assert "New code made for" in out and "The new code ends in" in out
    assert action_state_of(db, action_id) == "ready"  # the reissued code was used
    assert proposed.nonce is not None and proposed.nonce not in out


def test_pause_and_resume_a_source_by_name(db: World, tmp_path: Path) -> None:
    register(db, "conn_gmail")
    with db.store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET provider = 'gmail' WHERE connection_id = 'conn_gmail'")
    _, out, _ = converse(
        db, tmp_path, "/pause gmail", "/pause gmail", "/resume gmail", "/pause nope", "/quit"
    )
    assert "Paused Gmail. John AI stops reading it and drops its queued work." in out
    assert "Gmail is already paused. Nothing changed." in out
    assert "Resumed Gmail. John AI reads it again." in out
    assert "John AI does not know that source." in out


def test_ctrl_c_and_ctrl_d_leave_cleanly(db: World, tmp_path: Path) -> None:
    code, out, _ = converse(db, tmp_path, KeyboardInterrupt, KeyboardInterrupt)
    assert code == 0 and out.count("Press Ctrl-C again or type /quit to leave.") == 1
    code, out, _ = converse(db, tmp_path)  # Ctrl-D at once
    assert code == 0 and "Traceback" not in out


def test_a_numbered_pick_chooses_among_proposed_tasks(db: World, tmp_path: Path) -> None:
    first = seed_proposed(db, 1, "First")
    seed_proposed(db, 2, "Second")
    _, out, _ = converse(db, tmp_path, "/accept", "1", "/quit")
    assert "Which one? [1-2, Enter to cancel]" in out
    assert state_of(db, first) == ObligationState.ACTIVE.value
    _, cancelled, _ = converse(db, tmp_path, "/dismiss", "", "/quit")
    assert "Nothing was changed." in cancelled


def test_owner_verbs_default_the_database_and_owner_from_the_environment(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`john tasks` and friends work without --db and --owner, using the same defaults as
    `john run`, and draw the designed screen. With --db or --owner the plain text stays."""
    from pa import app

    seed_proposed(db, 1, "Return the borrowed drill")
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    monkeypatch.setenv("NO_COLOR", "1")
    assert app.main(["tasks"], prog="john") == 0
    screen = capsys.readouterr().out
    assert "Proposed by John AI (1)" in screen and "#seed_1" in screen
    assert app.main(["tasks", "--db", str(tmp_path / "pa.db"), "--owner", OWNER]) == 0
    plain = capsys.readouterr().out
    assert "#seed_1" in plain and "Proposed by John AI" not in plain
    monkeypatch.delenv("PA_RUN_OWNER")
    assert app.main(["tasks"], prog="john") == 1  # not set up: the card, with the right command
    card = capsys.readouterr().out
    assert card.startswith("John AI isn't set up yet.") and "john onboard" in card


def test_status_banner_and_logs_carry_no_title_body_or_token(db: World, tmp_path: Path) -> None:
    """Acceptance 3 and 5: the synthetic titles and bodies of the fixture appear in `/tasks` and
    `/why` only, never in the banner, `/status` or the activity log."""
    from pa.cli import screens
    from pa.cli.views import build_logs_view, gather_log_entries

    seed_obligation(db, 1, "Secret library card title", day(date(2026, 12, 24)))
    propose_move(db)
    _, out, _ = converse(db, tmp_path, "/status", "/quit")
    ui, buffer = make_ui()
    entries = gather_log_entries(db.store, db.ctx, tmp_path / "data", db.clock.now())
    screens.draw_logs(ui, build_logs_view(entries, 50))
    logs = buffer.getvalue()
    for text in (out, logs):
        assert "Secret library card title" not in text
        assert "Synthetic source fixture" not in text and "Travel home for Christmas" not in text
        assert "Move calendar event" not in text  # an approval preview is content
    assert "waiting for approval" in logs and "act_" in logs
    _, tasks, _ = converse(db, tmp_path, "/tasks", "/quit")
    assert "Secret library card title" in tasks  # the session's own list shows it


def test_inside_the_session_every_pointer_is_a_slash_command(db: World, tmp_path: Path) -> None:
    """Already inside John AI: `/status` and `/tasks` never tell the owner to run `john tasks`."""
    for n in range(1, 13):
        seed_proposed(db, n, f"Return book {n}")
    _, out, _ = converse(db, tmp_path, "/status", "/tasks", "/quit")
    assert "/tasks" in out
    for outside in ("john tasks", "john why", "john inbox", "john status"):
        assert outside not in out  # `john run` is allowed: starting it is a shell act


def test_tasks_all_lists_every_task_and_the_pointer_names_it(db: World, tmp_path: Path) -> None:
    for n in range(1, 13):
        seed_proposed(db, n, f"Return book {n}")
    _, short, _ = converse(db, tmp_path, "/tasks", "/quit")
    assert "/tasks all lists every task." in short
    assert sum(f"Return book {n}" in short for n in range(1, 13)) < 12
    _, everything, _ = converse(db, tmp_path, "/tasks all", "/quit")
    assert all(f"Return book {n}" in everything for n in range(1, 13))


def test_ctrl_c_while_john_is_thinking_returns_to_the_prompt(db: World, tmp_path: Path) -> None:
    """Spec 5.8: Ctrl-C while a command runs cancels that command, not the session."""

    def interrupted(_text: str) -> str:
        raise KeyboardInterrupt

    code, out, _ = converse(db, tmp_path, "what is due?", "/status", "/quit", ask=interrupted)
    assert code == 0 and "Stopped." in out and "Traceback" not in out
    prompts = [line for line in out.splitlines() if line.startswith("john ")]
    assert len(prompts) == 3  # the prompt came back, and /status ran after it


def test_new_and_forget_say_there_is_nothing_to_do_when_no_conversation_is_kept(
    db: World, tmp_path: Path
) -> None:
    """B4: without a paired chat there is no conversation. The answer says so, once, and never
    asks "Erase it?" or claims questions cannot be answered."""
    code, out, script = converse(
        db, tmp_path, "/new", "/forget chat", "/forget chat confirm", "/quit"
    )
    assert code == 0
    assert out.count("Nothing to reset yet.") == 1
    assert out.count("Nothing to erase yet. John AI has no conversation with you.") == 2
    assert "answer questions" not in out and "\nx " not in out  # no failure line either
    assert not any("Erase it?" in prompt for prompt in script.prompts)


class AppAsk(FakeAsk):
    """An ask path whose app is up: approve and deny by ID are answered through it (H2a)."""

    def __init__(self, line: str | None) -> None:
        super().__init__(lambda _text: "unused")
        self.line = line
        self.calls: list[tuple[str, bool]] = []

    def approve(self, action_id: str, *, deny: bool = False) -> str | None:
        self.calls.append((action_id, deny))
        return self.line


def _with_app(w: World, tmp_path: Path, ask: AppAsk, *lines: str, interactive: bool) -> str:
    ui, buffer = make_ui("plain80")
    svc = services(w, tmp_path)
    svc.channel._ask = ask  # pyright: ignore[reportPrivateUsage] - the seam of a running app
    Session(svc, ui, Script(*lines), interactive=interactive).run()
    return buffer.getvalue()


def test_d6_approve_and_deny_by_id_go_through_the_app_when_it_is_up_and_a_person_is_there(
    db: World, tmp_path: Path
) -> None:
    action_id, _, nonce, _ = waiting_move_with_request(db)
    ask = AppAsk("Approved; it goes out on the next pass.")

    out = _with_app(db, tmp_path, ask, f"/approve {action_id}", "/quit", interactive=True)
    assert ask.calls == [(action_id, False)] and "Approved; it goes out" in out
    assert (
        action_state_of(db, action_id) == "awaiting_approval"
    )  # the app decides, not this process
    assert nonce not in out

    _with_app(db, tmp_path, ask, f"/deny {action_id}", "/quit", interactive=True)
    assert ask.calls[-1] == (action_id, True)


def test_d7_without_a_person_or_with_the_app_unusable_the_local_path_runs(
    db: World, tmp_path: Path
) -> None:
    action_id, _, nonce, _ = waiting_move_with_request(db)
    piped = AppAsk("never shown")
    _with_app(db, tmp_path, piped, f"/approve {action_id}", "y", "/quit", interactive=False)
    assert piped.calls == []  # a script never reaches the app's approval
    unusable = AppAsk(None)
    out = _with_app(
        db, tmp_path, unusable, f"/approve {action_id}", nonce[-4:], "/quit", interactive=True
    )
    assert unusable.calls == [(action_id, False)]
    assert action_state_of(db, action_id) == "ready" and "Approved" in out  # today's path
