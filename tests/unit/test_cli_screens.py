"""The screens of design spec section 4, as drawn: doctor, logs, the setup checklist, tasks, why,
inbox, help, the banner, the first-run card and the stop messages.

The expected texts are the plain mock-ups of the spec. Where the user-facing word differs on
purpose ("proposed" for the spec's "suggestion", decision 10 not approved) the test says so.
"""

# ruff: noqa: RUF001 - the en dash is the design spec's "skipped" marker, asserted as drawn
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from tests.cli_support import NOW, assert_snapshot, make_ui

from pa.channel.commands import NOT_FOUND_TEXT
from pa.cli import screens, voice
from pa.cli.render import Marker
from pa.cli.views import (
    BannerRow,
    BannerView,
    InboxEntry,
    InboxView,
    LogEntry,
    TaskItem,
    TasksView,
    WhyView,
    build_doctor_view,
    build_logs_view,
    build_sections_view,
)
from pa.ops.config import Settings
from pa.ops.doctor import Check, Status, attach_fixes

URL = "http://127.0.0.1:11434"


def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument


# --- doctor -------------------------------------------------------------------------------


def failing_checks() -> list[Check]:
    checks = [
        Check("python", Status.OK, "3.12.13 (project pins 3.12)"),
        Check("time zone", Status.OK, "Europe/Brussels, 25 Oct 2026 DST change correct (tzdata)"),
        Check("sqlite", Status.OK, "3.53.1, FTS5, WAL, foreign keys, WAL-reset fix"),
        Check("data dir", Status.OK, "C:\\Users\\demo\\AppData\\Local\\personal-assistant-agent"),
        Check("mode", Status.OK, "personal (admitted only if the checks below pass)"),
        Check("secret store", Status.OK, "Windows Credential Manager works"),
        Check("storage", Status.FAIL, "volume_encryption: not verified"),
        Check("ollama host", Status.OK, f"{URL} (loopback)"),
        Check("ollama server", Status.OK, "version 0.40.6"),
        Check("agent model", Status.FAIL, "pa-qwen3.5-4b:8k not found; run: ollama create ..."),
    ]
    return attach_fixes(checks, settings())


DOCTOR_80 = """\
John AI health check · personal mode

This computer
  ✓ Python          3.12.13
  ✓ Time zones      Europe/Brussels, 25 Oct clock change handled
  ✓ SQLite          3.53.1 (search, WAL, foreign keys)
Storage and secrets
  ✓ Data folder     C:\\Users\\demo\\AppData\\Local\\personal-assistant-agent
  ✓ Secret store    Windows Credential Manager works
  ✗ Storage         Not verified: disk encryption
      → Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR to a
        folder on an encrypted drive. Then run john doctor.
Local model
  ✓ Ollama          0.40.6 at http://127.0.0.1:11434 (this computer only)
  ✗ Model           pa-qwen3.5-4b:8k is not installed
      → ollama pull qwen3.5:4b
      → ollama create pa-qwen3.5-4b:8k -f models/Modelfile
  – Context size    not checked: the model is missing
  – Tool calling    not checked: the model is missing

✗ 2 problems. Fix the first one, then run john doctor again.
"""


def draw_doctor(checks: list[Check], profile: str = "plain80", *, load: bool = False) -> str:
    ui, buffer = make_ui(profile)
    screens.draw_doctor(ui, build_doctor_view(checks, load=load, mode="personal"), ollama_url=URL)
    return buffer.getvalue()


def test_doctor_with_failures_is_the_spec_mockup() -> None:
    # One difference: the fix text wraps at the full width ("to a" stay on the first line), where
    # the hand-drawn mock-up broke a word earlier.
    assert draw_doctor(failing_checks()) == DOCTOR_80


def test_doctor_all_good_ends_with_the_load_hint() -> None:
    checks = [c for c in failing_checks() if c.status is Status.OK]
    out = draw_doctor(checks)
    assert out.endswith(
        "✓ Everything checks out.\n"
        "The model was not loaded. john doctor --load tests it (about 20 s).\n"
    )
    loaded = [
        *checks,
        Check("loaded model", Status.OK, "x"),
        Check("loaded context", Status.OK, "8192"),
        Check("gpu placement", Status.OK, "100% GPU, 3.4 GB"),
        Check("resident models", Status.WARN, "also loaded: other"),
    ]
    out = draw_doctor(attach_fixes(loaded, settings()), load=True)
    assert "Model in memory" in out and "! Other models" in out
    assert out.endswith("✓ Everything checks out.\n")  # a warning does not fail


def test_doctor_snapshots_are_pinned() -> None:
    for profile in ("plain80", "ascii80"):
        assert_snapshot("doctor_failures", draw_doctor(failing_checks(), profile), profile)


def test_every_failing_doctor_check_has_a_fix() -> None:
    names = [
        "python",
        "time zone",
        "sqlite",
        "data dir",
        "secret store",
        "storage",
        "ollama host",
        "ollama server",
        "agent model",
        "model num_ctx",
        "model capabilities",
        "loaded model",
        "loaded context",
        "gpu placement",
    ]
    fixed = attach_fixes([Check(n, Status.FAIL, "x") for n in names], settings())
    assert all(c.fix for c in fixed)
    assert all(
        c.fix is None for c in attach_fixes([Check(n, Status.OK, "x") for n in names], settings())
    )
    model = next(c for c in fixed if c.name == "agent model")
    assert (
        model.fix
        == "`ollama pull qwen3.5:4b`\n`ollama create pa-qwen3.5-4b:8k -f models/Modelfile`"
    )


# --- logs ---------------------------------------------------------------------------------


def at(hour: int, minute: int, second: int) -> datetime:
    return datetime(2026, 10, 28, hour - 1, minute, second, tzinfo=UTC)


LOG_ENTRIES = [
    LogEntry(at(14, 12, 40), "run", Marker.DONE, "started"),
    LogEntry(at(14, 13, 2), "sync", Marker.DONE, "Gmail: 3 new items"),
    LogEntry(at(14, 13, 4), "check", Marker.DONE, "checked a message for tasks"),
    LogEntry(at(14, 13, 5), "task", Marker.ATTENTION, "proposed task created", "obl_a41b77"),
    LogEntry(at(14, 18, 30), "sync", Marker.DONE, "Google Calendar: no changes"),
    LogEntry(at(14, 24, 11), "action", Marker.ATTENTION, "waiting for approval", "act_5d19e0"),
    LogEntry(at(14, 26, 40), "action", Marker.DONE, "approved, ready to send", "act_5d19e0"),
    LogEntry(at(14, 26, 42), "action", Marker.DONE, "sent and confirmed", "act_5d19e0"),
    LogEntry(at(14, 31, 50), "run", Marker.ATTENTION, "Gmail is rate limited, retrying"),
]

LOGS_80 = """\
Recent activity · newest last · times Europe/Brussels

  Time      Area    What                               Ref
  14:12:40  run     ✓ started
  14:13:02  sync    ✓ Gmail: 3 new items
  14:13:04  check   ✓ checked a message for tasks
  14:13:05  task    ! proposed task created            obl_a41b77
  14:18:30  sync    ✓ Google Calendar: no changes
  14:24:11  action  ! waiting for approval             act_5d19e0
  14:26:40  action  ✓ approved, ready to send          act_5d19e0
  14:26:42  action  ✓ sent and confirmed               act_5d19e0
  14:31:50  run     ! Gmail is rate limited, retrying

Showing the last 9 entries. Keep watching: john logs --follow
"""


def draw_logs(entries: list[LogEntry], profile: str = "plain80", lines: int = 20) -> str:
    ui, buffer = make_ui(profile)
    screens.draw_logs(ui, build_logs_view(entries, lines))
    return buffer.getvalue()


def test_logs_screen_is_the_spec_mockup_with_one_consistent_column_width() -> None:
    # Two deliberate differences: the spec says "suggestion created" and "proposed" stays as in
    # Telegram (decision 10); and the What column is as wide as the longest phrase, which the
    # hand-drawn mock-up did not do for its last row.
    assert draw_logs(LOG_ENTRIES) == LOGS_80


def test_logs_empty_say_how_to_start() -> None:
    assert draw_logs([]).endswith("– No activity yet. Start John AI: john run\n")


def test_logs_show_the_last_n_newest_last_and_cap_at_200() -> None:
    many = [LogEntry(NOW + timedelta(seconds=i), "run", Marker.DONE, "started") for i in range(250)]
    assert len(build_logs_view(many, 25).entries) == 25
    assert len(build_logs_view(many, 5000).entries) == 200
    assert build_logs_view(many, 3).entries[-1].at == many[-1].at


def test_logs_compact_layout_and_ascii() -> None:
    narrow = draw_logs(LOG_ENTRIES, "plain60")
    assert all(len(line) <= 60 for line in narrow.splitlines())
    ascii_out = draw_logs(LOG_ENTRIES, "ascii80")
    assert (
        ascii_out.isascii() and "+ started" in ascii_out and "! waiting for approval" in ascii_out
    )
    for profile in ("plain80", "ascii80", "plain60"):
        assert_snapshot("logs", draw_logs(LOG_ENTRIES, profile), profile)


# --- onboard --non-interactive ------------------------------------------------------------


@dataclass
class Section:
    name: str
    done: bool
    detail: str
    next_action: str | None = None
    required: bool = True


NON_INTERACTIVE_80 = """\
John AI setup · what is left

  ✓ Settings   personal mode, owner_demo
  ✓ Checks     environment and storage are fine
  ○ Your data  no database for owner_demo yet
      → john onboard instance
  ○ Telegram   no bot token saved
      → john onboard telegram  (needs you at the keyboard)
  ○ Model      optional: Ollama is not reachable at http://127.0.0.1:11434
      → Start the Ollama app, then run john onboard model

! 2 required steps are left. Next: john onboard instance
"""


def sections() -> list[Section]:
    return [
        Section("settings", True, "personal mode, owner_demo"),
        Section("doctor", True, "environment and storage are fine"),
        Section("instance", False, "no database for owner_demo yet", "x"),
        Section("telegram", False, "no bot token saved", "x"),
        Section("model", False, "Ollama is not reachable at http://127.0.0.1:11434", "x", False),
        Section("next", False, "instance is not done", "x"),
    ]


def draw_sections(items: list[Section], profile: str = "plain80") -> str:
    ui, buffer = make_ui(profile)
    screens.draw_sections(ui, build_sections_view(items))
    return buffer.getvalue()


def test_non_interactive_screen_is_the_spec_mockup() -> None:
    assert draw_sections(sections()) == NON_INTERACTIVE_80


def test_non_interactive_complete_and_snapshots() -> None:
    done = [Section(s.name, True, s.detail, None, s.required) for s in sections()]
    assert draw_sections(done).endswith("✓ Everything is set up. Start John AI: john run\n")
    for profile in ("plain80", "plain60"):
        assert_snapshot("onboard_missing", draw_sections(sections(), profile), profile)
        assert all(len(line) <= 60 for line in draw_sections(sections(), "plain60").splitlines())


def test_a_required_row_is_followed_by_a_fix_and_an_optional_one_may_be() -> None:
    view = build_sections_view(sections())
    assert view.missing_required == 2 and view.first_required == "onboard instance"
    for row in view.rows:
        if not row.done:
            assert row.fix, row.name


# --- tasks, why, inbox --------------------------------------------------------------------

DUE_DEC = date(2026, 12, 24)


def task(
    oid: str, state: str, due: date | datetime | None, title: str, prefix: str = ""
) -> TaskItem:
    return TaskItem(oid, state, due, prefix, False, title)


TASKS_80 = """\
Your tasks (2)
  ID       State      Due              Task
  #3f2a9c  needs you  Thu 24 Dec       Book flights for Christmas
  #81c0de  open       Fri 6 Nov 09:00  Renew library card

Proposed by John AI (1)
  ID       Due        Task
  #a41b77  Sat 7 Nov  Return the borrowed drill

  Keep it   /accept #a41b77
  Drop it   /dismiss #a41b77
"""

TASKS_60 = """\
Your tasks (2)
  #3f2a9c  needs you  Thu 24 Dec
    Book flights for Christmas
  #81c0de  open       Fri 6 Nov 09:00
    Renew library card

Proposed by John AI (1)
  #a41b77  Sat 7 Nov
    Return the borrowed drill

  Keep it   /accept #a41b77
  Drop it   /dismiss #a41b77
"""


def tasks_view(**kw: object) -> TasksView:
    defaults: dict[str, object] = {
        "open": (
            task("obl_3f2a9c", "waiting_user", DUE_DEC, "Book flights for Christmas"),
            task(
                "obl_81c0de", "active", datetime(2026, 11, 6, 8, tzinfo=UTC), "Renew library card"
            ),
        ),
        "proposed": (
            task("obl_a41b77", "proposed", date(2026, 11, 7), "Return the borrowed drill"),
        ),
        "more_open": 0,
        "more_proposed": 0,
        "titles_hidden": False,
        "now": NOW,
    }
    return TasksView(**{**defaults, **kw})  # type: ignore[arg-type]


def draw_tasks(view: TasksView, profile: str = "plain80", *, in_session: bool = True) -> str:
    ui, buffer = make_ui(profile, in_session=in_session)
    screens.draw_tasks(ui, view)
    return buffer.getvalue()


def test_tasks_screen_is_the_spec_mockup_at_80_and_60() -> None:
    assert draw_tasks(tasks_view()) == TASKS_80  # "Proposed by John AI" for the spec's "Suggested"
    assert draw_tasks(tasks_view(), "plain60") == TASKS_60


def test_the_tasks_screen_names_shell_commands_when_it_is_not_in_the_session() -> None:
    out = draw_tasks(tasks_view(), in_session=False)
    assert "  Keep it   john accept a41b77\n  Drop it   john dismiss a41b77\n" in out
    assert "/accept" not in out and "/dismiss" not in out


def test_tasks_variants_empty_hidden_more_and_only_proposed() -> None:
    assert draw_tasks(tasks_view(open=(), proposed=())) == (
        "No open tasks yet. John AI adds one when it notices something you need to do.\n"
    )
    hidden = tasks_view(
        open=(task("obl_3f2a9c", "active", DUE_DEC, ""),), proposed=(), titles_hidden=True
    )
    out = draw_tasks(hidden)
    assert "hidden" in out and "Titles are hidden because minimal replies are on." in out
    more = draw_tasks(tasks_view(more_open=3))
    assert "+3 more. /tasks all lists every task." in more
    assert "+3 more. john tasks --all lists every task." in draw_tasks(
        tasks_view(more_open=3), in_session=False
    )
    only = draw_tasks(tasks_view(open=()))
    assert only.startswith("No open tasks yet.\n\nProposed by John AI (1)")
    for profile in ("plain80", "ascii80", "plain60"):
        assert_snapshot("tasks_full", draw_tasks(tasks_view(), profile), profile)
        assert_snapshot("tasks_hidden", draw_tasks(hidden, profile), profile)


def test_task_titles_with_markup_do_not_change_the_layout() -> None:
    odd = tasks_view(
        open=(task("obl_3f2a9c", "active", DUE_DEC, "[/bold] [link=x]y[/link] " * 6),),
        proposed=(),
    )
    for profile in ("plain80", "plain60", "color80"):
        out = draw_tasks(odd, profile)
        assert "[/bold] [link=x]y[/link]" in out or "[/bold]" in out


WHY_80 = """\
Task #3f2a9c  needs you
  Title       Book flights for Christmas
  Due         Thu 24 Dec
  Evidence    2 messages, first seen Fri 23 Oct 18:04
  Next step   Choose one of the 3 flight options
  Waiting on  1 approval, act_5d19e0
"""


def test_why_is_the_spec_mockup_and_hides_content_when_minimal() -> None:
    view = WhyView(
        "obl_3f2a9c",
        "waiting_user",
        "Book flights for Christmas",
        "Thu 24 Dec",
        2,
        datetime(2026, 10, 23, 16, 4, tzinfo=UTC),
        "Choose one of the 3 flight options",
        (("act_5d19e0", "awaiting_approval"),),
        False,
        3,
    )
    ui, buffer = make_ui()
    screens.draw_why(ui, view, NOW)
    assert buffer.getvalue() == WHY_80
    hidden = WhyView("obl_3f2a9c", "waiting_user", "", "Thu 24 Dec", 2, None, "", (), True, 3)
    ui, buffer = make_ui()
    screens.draw_why(ui, hidden, NOW)
    out = buffer.getvalue()
    assert "Book flights" not in out and "Waiting on  nothing" in out and "hidden" in out


INBOX_80 = """\
Waiting for your approval (1)
  act_5d19e0  Reply to the school office: confirm Thursday pickup
              valid until today 14:41 (in 9 min)

  Look at it   /approve act_5d19e0
  Refuse it    /deny act_5d19e0
"""


def test_inbox_is_the_spec_mockup() -> None:
    entry = InboxEntry(
        "act_5d19e0",
        "Reply to the school office: confirm Thursday pickup",
        NOW + timedelta(minutes=9, seconds=30),
        True,
    )
    ui, buffer = make_ui(in_session=True)
    screens.draw_inbox(ui, InboxView((entry,), 0, 0, False, NOW))
    assert buffer.getvalue() == INBOX_80
    ui, buffer = make_ui()  # the same screen after `john inbox`: shell commands, not slash ones
    screens.draw_inbox(ui, InboxView((entry,), 0, 0, False, NOW))
    shell = "  Look at it   john approve act_5d19e0\n  Refuse it    john deny act_5d19e0\n"
    assert shell in buffer.getvalue()
    ui, buffer = make_ui()
    screens.draw_inbox(ui, InboxView((), 0, 2, False, NOW))
    assert buffer.getvalue() == (
        "– No approvals are waiting for you.\n  2 expired without an answer.\n"
    )


# --- the session's small screens ----------------------------------------------------------

HELP_80 = """\
What is happening
  /status                How John AI is doing: run state, model, sources
  /tasks                 Your open tasks and the ones John AI proposes
  /why <task>            Why a task exists: evidence and next step
  /inbox                 Approvals waiting for you
  /plan <task>           The steps of a task and how far along it is
Decide
  /accept <task>         Keep a proposed task
  /dismiss <task>        Drop a proposed task
  /done <task>           Mark one of your tasks as finished
  /snooze <task> <when>  Move the reminder of one of your tasks
  /due <task> <when>     Change when one of your tasks is due
  /rename <task> <text>  Give one of your tasks another title
  /remind <task> <when>  One more reminder for a task, at a time you pick
  /wait <task>           A task waits for someone else
  /step <task> <step>    Tick off, skip or add a step of a task
  /approve <approval>    Approve an action, after you have seen it
  /deny <approval>       Refuse an action
  /reissue <approval>    New approval code when the old one is lost
Teach and control
  /correct <text>        Tell John AI something it got wrong
  /new                   Start a new conversation
  /stop                  End the answer John AI is working on
  /forget chat           Erase our conversation
Tools and sources
  /tools                 Everything John AI uses, on one screen
  /sources [source]      What John AI reads, and what it cannot see
  /mcp [server]          Tools from other programs (MCP servers)
  /pause <source>        Stop reading a source, for example gmail
  /resume <source>       Start reading it again, or take a waiting task back
  /skills [skill]        The skills John AI has; turn one on or off
  /workflows [name]      What John AI learned to do; on, off, pin, delete
  /memory [forget <id>]  What John AI remembers; forget, pin or unpin one
  /sites                 Web sites John AI may read: list, add, remove
This session
  /help [command]        This list, or details for one command
  /skin [name]           Choose the colours: ember, harbor, ansi or mono
  /theme [mode]          Say whether your terminal background is dark or light
  /clear                 Clear the screen
  /quit                  Leave (Ctrl-D works too)
"""


def test_help_is_grouped_by_purpose_and_per_command() -> None:
    ui, buffer = make_ui()
    screens.draw_help(ui)
    assert buffer.getvalue() == HELP_80
    ui, buffer = make_ui("plain60")
    screens.draw_help(ui)
    assert all(len(line) <= 60 for line in buffer.getvalue().splitlines())
    ui, buffer = make_ui()
    screens.draw_help(ui, "approve")
    assert buffer.getvalue().startswith("/approve <approval>\n  Approve an action, after you")
    ui, buffer = make_ui()
    screens.draw_help(ui, "nope")
    assert "Unknown command /nope" in buffer.getvalue()
    assert_snapshot("help", HELP_80)


def test_unknown_command_messages_and_free_text() -> None:
    ui, buffer = make_ui()
    screens.draw_unknown_command(ui, "taks", voice.did_you_mean("taks"))
    screens.draw_unknown_command(ui, "foo", voice.did_you_mean("foo"))
    screens.draw_free_text(ui)
    assert buffer.getvalue() == (
        "! Unknown command /taks. Did you mean /tasks?\n"
        "! Unknown command /foo. /help lists the commands.\n"
        "– John AI can answer questions once Telegram is set up. Until then it runs\n"
        "  commands: /help lists them.\n"
        "  → john onboard telegram\n"
    )


BANNER_80 = """\
John AI · personal mode · owner_demo

✓ John AI is running  last tick 12 s ago
✓ 2 open tasks        1 proposed task to review
! 1 approval waiting  → /inbox

Type /help for commands, /quit to leave. Tab completes commands and IDs.
"""


def test_banner_is_the_spec_mockup_and_demo_mode_is_marked() -> None:
    view = BannerView(
        "personal",
        "owner_demo",
        (
            BannerRow(Marker.DONE, "John AI is running", "last tick 12 s ago"),
            BannerRow(Marker.DONE, "2 open tasks", "1 proposed task to review"),
            BannerRow(Marker.ATTENTION, "1 approval waiting", fix="`/inbox`"),
        ),
        None,
    )
    ui, buffer = make_ui(in_session=True)
    screens.draw_banner(ui, view, tab_hint=True)
    assert buffer.getvalue() == BANNER_80
    ui, buffer = make_ui("ascii80", in_session=True)
    screens.draw_banner(ui, view, tab_hint=False)
    assert buffer.getvalue().splitlines()[0] == "John AI | personal mode | owner_demo"
    assert buffer.getvalue().splitlines()[-1] == "Type /help for commands, /quit to leave."
    demo = BannerView("fixture", "owner_demo", view.rows, None)
    ui, buffer = make_ui()
    screens.draw_banner(ui, demo, tab_hint=True)
    assert buffer.getvalue().startswith("John AI · demo mode · owner_demo\n")
    assert_snapshot("banner", BANNER_80)


def test_first_run_card_and_stop_messages_are_the_spec() -> None:
    ui, buffer = make_ui()
    screens.draw_not_set_up(ui)
    assert buffer.getvalue() == (
        "John AI isn't set up yet.\n\n"
        "  John AI needs an owner name, a Telegram bot and a quick check of this\n"
        "  computer. Setup takes about 3 minutes, and you can stop and continue.\n\n"
        "  Run  john onboard\n"
    )
    ui, buffer = make_ui()
    screens.draw_not_set_up(ui, ("/data/john", "/home/me"))
    assert buffer.getvalue().endswith(
        "  Run  john onboard\n\n  Looked for .env in /data/john and /home/me.\n"
    )
    ui, buffer = make_ui()
    screens.draw_stopped(
        ui,
        ["Settings", "Checks", "Your data", "Bot token"],
        "`john onboard` continues at Telegram pairing (with a new code).",
    )
    assert buffer.getvalue() == (
        "– Stopped. Nothing is half-done.\n"
        "  Done so far: Settings, Checks, Your data, Bot token.\n"
        "  → john onboard continues at Telegram pairing (with a new code).\n"
    )


def test_unexpected_errors_never_print_details_by_default() -> None:
    ui, buffer = make_ui()
    screens.draw_unexpected(ui, ValueError("secret message body"))
    out = buffer.getvalue()
    assert "secret message body" not in out and "ValueError" not in out and "Traceback" not in out
    assert "No details are printed, to keep your data\n  private." in out
    ui, buffer = make_ui(verbose=True)
    screens.draw_unexpected(ui, ValueError("secret message body"))
    assert "(ValueError in builtins)" in buffer.getvalue()
    assert "secret message body" not in buffer.getvalue()


def test_reply_screen_shortens_ids_and_adds_the_fix() -> None:
    full = "obl_3f2a9c0123456789abcdef0123456789"  # pragma: allowlist secret  (a synthetic ID)
    ui, buffer = make_ui(in_session=True)
    screens.draw_reply(
        ui,
        voice.reword_reply("accept", f"\U0001f44d Accepted \u2014 it is now an open task\n{full}"),
    )
    screens.draw_reply(ui, voice.reword_reply("why", NOT_FOUND_TEXT))
    assert buffer.getvalue() == (
        "✓ Accepted #3f2a9c. It is now one of your tasks.\n"
        "✗ No task with that ID.\n"
        "  → /tasks lists yours.\n"
    )
    ui, buffer = make_ui()  # run as `john why`: no slash commands exist there
    screens.draw_reply(ui, voice.reword_reply("why", NOT_FOUND_TEXT))
    assert buffer.getvalue().endswith("  → john tasks lists yours.\n")


def test_logs_never_glue_the_area_to_the_marker_and_follow_lines_use_the_table_columns() -> None:
    for width in (80, 60, 40):
        out = draw_logs(LOG_ENTRIES, "plain80", 20) if width == 80 else None
        ui, buffer = make_ui("plain80", width)
        layout = screens.draw_logs(ui, build_logs_view(LOG_ENTRIES, 20))
        body = buffer.getvalue()
        for line in body.splitlines():
            assert "action!" not in line and "action✓" not in line, line
            assert len(line) <= width or "john logs" in line, line
        assert out is None or out == LOGS_80
    # `--follow` at 80: a new entry sits in the same columns as the rows above it.
    ui, buffer = make_ui("plain80")
    layout = screens.draw_logs(ui, build_logs_view(LOG_ENTRIES, 20), follow=True)
    reference = next(ln for ln in buffer.getvalue().splitlines() if "act_5d19e0" in ln)
    ui2, buffer2 = make_ui("plain80")
    screens.log_follow_line(
        ui2,
        LogEntry(at(14, 40, 0), "action", Marker.DONE, "approved, ready to send", "act_5d19e0"),
        layout,
    )
    follow = buffer2.getvalue().splitlines()[0]
    assert follow.index("act_5d19e0") == reference.index("act_5d19e0")


def test_a_wrapped_log_entry_keeps_the_phrase_column_at_40() -> None:
    ui, buffer = make_ui("plain80", 40)
    long = LogEntry(
        at(14, 31, 50),
        "run",
        Marker.ATTENTION,
        "Google Calendar is rate limited, retrying",
        "job_8c1f2a",
    )
    screens.draw_logs(ui, build_logs_view([long], 20))
    lines = buffer.getvalue().splitlines()
    rows = [ln for ln in lines if ln.startswith("  14:31:50")]
    assert rows and all(len(ln) <= 40 for ln in lines)
    continuation = lines[lines.index(rows[0]) + 1]
    assert continuation.startswith(" " * 22) and not continuation.startswith(" " * 23)


def test_an_ascii_console_gets_the_reply_symbols_in_their_ascii_forms() -> None:
    """A reworded reply drawn on an ASCII console keeps its words and accented letters; only the
    symbols a classic code page lacks are translated."""
    reply = voice.Reply(Marker.DONE, "Step 2 ✓ done · next — Café → ok…")
    ui, buffer = make_ui("ascii80")
    screens.draw_reply(ui, reply)
    out = buffer.getvalue()
    assert "Step 2 + done - next - Café -> ok..." in out
    assert not any(ch in out for ch in "✓·—→…")
