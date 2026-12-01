"""TV2-a (AD-37 section 2): the owner's task and step commands through the strict router and the
handler, the way Telegram reaches them. Replies are code-rendered and name the task by its handle,
never by its title; a replayed transport message changes nothing; a source message that contains a
command is never one. Synthetic data only; the world is the D6 one.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.channel.commands import (
    NOT_FOUND_TEXT,
    STALE_TASK_TEXT,
    CommandResult,
    OwnerCommandHandler,
)
from pa.channel.owner_router import (
    ObligationDecision,
    ObligationDecisionKind,
    OwnerQuestion,
    SourceContent,
)
from pa.channel.owner_text import WHY_MARK, label, task_handle
from pa.channel.telegram import minimal_reply
from pa.core.models import (
    Connection,
    ConnectionState,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    StepState,
    TimeWindow,
)
from pa.core.results import ErrorCategory, PaError
from pa.obligations.steps import StepService
from tests.integration.d6_support import (
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    build_world,
    count,
    rows,
)
from tests.integration.test_owner_commands import (
    Session,
    day,
    msg,
    owner_ctx,
    seed_obligation,
)
from tests.integration.test_task_edits_service import OWNER_CTX

CUSTOM = "Buy a present for Ana"
TITLE_MARK = "Travel home for Christmas"  # the world's task title


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(T0)
    yield world
    world.store.close()


class TaskSession(Session):
    """`Session` insists a routed message is an `OwnerCommand`; these are decisions too."""

    def run(self, text: str, **overrides: Any) -> CommandResult:
        routed = self.router.route(msg(text, **overrides))
        assert isinstance(routed, ObligationDecision | OwnerCommand)
        return self.handler.handle(owner_ctx(), routed, self.w.clock.now())


@pytest.fixture
def s(w: World) -> TaskSession:
    return TaskSession(w)


def handle(w: World) -> str:
    return task_handle(w.obligation_id)


def task_row(w: World) -> tuple[str, int, str]:
    r = rows(
        w.store,
        "SELECT state, revision, title FROM obligations WHERE obligation_id = ?",
        w.obligation_id,
    )[0]
    return r["state"], r["revision"], r["title"]


def step_rows(w: World) -> list[tuple[int, str, int]]:
    return [
        (r["ordinal"], r["state"], r["revision"])
        for r in rows(
            w.store,
            "SELECT ordinal, state, revision FROM obligation_steps WHERE obligation_id = ?"
            " ORDER BY ordinal",
            w.obligation_id,
        )
    ]


def event_count(w: World) -> int:
    return count(w.store, "obligation_events", "obligation_id = ?", w.obligation_id)


# --- the grammar ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("/due #abc123 friday 10:00", ObligationDecisionKind.DUE),
        ("/rename #abc123 A new title", ObligationDecisionKind.RENAME),
        ("/remind obl_abc123 tomorrow 15:00", ObligationDecisionKind.REMIND),
        ("/wait #abc123", ObligationDecisionKind.WAIT),
        ("/wait #abc123 until monday 9:00", ObligationDecisionKind.WAIT),
        ("/resume #abc123", ObligationDecisionKind.RESUME),
        ("/resume obl_abc123", ObligationDecisionKind.RESUME),
        ("/step #abc123 2 done", ObligationDecisionKind.STEP),
        ("/step #abc123 12 skip", ObligationDecisionKind.STEP),
        ("/step #abc123 add Call the agent", ObligationDecisionKind.STEP),
        ("/plan #abc123", ObligationDecisionKind.PLAN),
    ],
)
def test_the_router_reads_each_new_command_as_a_decision(
    s: TaskSession, line: str, kind: ObligationDecisionKind
) -> None:
    routed = s.router.route(msg(line))
    assert isinstance(routed, ObligationDecision) and routed.kind is kind
    assert routed.obligation_id in {"#abc123", "obl_abc123"}


def test_a_step_is_marked_by_number_and_added_by_text_never_both(s: TaskSession) -> None:
    marked = s.router.route(msg("/step #abc123 3 skip"))
    added = s.router.route(msg("/step #abc123 add 3 skip"))
    assert isinstance(marked, ObligationDecision) and isinstance(added, ObligationDecision)
    assert (marked.step, marked.step_state, marked.text) == (3, StepState.SKIPPED, None)
    assert (added.step, added.step_state, added.text) == (None, None, "3 skip")


@pytest.mark.parametrize(
    "line",
    [
        "/due #abc123",  # no words
        "/step #abc123 2",  # no action
        "/step #abc123 100 done",  # three digits
        "/step #abc123 two done",
        "/step #abc123 add",
        "/rename #abc123",
        "/wait #abc123 until",
        "/plan",
        "/due #abc123 friday\n/done #abc123",  # a second line
        "/due #abc123  friday",  # two spaces: not the exact line
        "/due #abc123 fri​day",  # a zero-width character in the words
        "please /due #abc123 friday",
    ],
)
def test_a_line_that_is_not_exactly_a_command_is_refused_or_plain_words(
    s: TaskSession, line: str
) -> None:
    try:
        routed = s.router.route(msg(line))
    except PaError as exc:
        assert exc.category in {ErrorCategory.INVALID_INPUT}
    else:
        assert isinstance(routed, OwnerQuestion), routed


def test_resume_means_a_task_only_with_a_hash_or_obl_and_a_source_otherwise(
    s: TaskSession,
) -> None:
    source = s.router.route(msg("/resume conn_family_chat"))
    assert isinstance(source, OwnerCommand) and source.kind is OwnerCommandKind.RESUME
    bare_hex = s.router.route(msg("/resume abc123"))
    assert isinstance(bare_hex, OwnerCommand) and bare_hex.argument == "abc123"
    task = s.router.route(msg("/resume #abc123"))
    full = s.router.route(msg("/resume obl_abc123"))
    assert isinstance(task, ObligationDecision) and isinstance(full, ObligationDecision)
    assert (task.kind, full.kind) == (ObligationDecisionKind.RESUME,) * 2


def test_a_connection_whose_id_starts_with_obl_is_not_reached_by_resume(
    w: World, s: TaskSession
) -> None:
    ctx = owner_ctx()
    w.store.connections.register_connection(
        ctx,
        Connection(
            connection_id="obl_conn_x",  # pyright: ignore[reportArgumentType] - a synthetic ID
            owner_id=OWNER,
            provider="chat_fixture",
            provider_principal="principal_x",
            state=ConnectionState.PAUSED,
            generation=1,
        ),
        T0,
    )
    result = s.run("/resume obl_conn_x")
    assert result.reply == NOT_FOUND_TEXT  # the task form: no such task
    state = rows(w.store, "SELECT state FROM connections WHERE connection_id = 'obl_conn_x'")[0][
        "state"
    ]
    assert state == "paused"  # the connection is untouched
    # The source form still resumes a source named without the prefix.
    again = s.run("/resume conn_family_chat")
    assert "already running" in again.reply


# --- steps ------------------------------------------------------------------------------------


def test_step_commands_move_one_step_each_and_leave_the_task_alone(
    w: World, s: TaskSession
) -> None:
    before = task_row(w)
    events = event_count(w)

    done = s.run(f"/step {handle(w)} 2 done")
    skipped = s.run(f"/step {handle(w)} 3 skip")

    assert done.executed and skipped.executed
    assert done.reply == f"✅ Step done (2) · 1/5\n{handle(w)}"
    assert skipped.reply == f"✅ Step skipped (3) · 1/4\n{handle(w)}"
    assert task_row(w) == before and event_count(w) == events  # no F4 cascade
    assert step_rows(w) == [
        (1, "todo", 1),
        (2, "done", 2),
        (3, "skipped", 2),
        (4, "todo", 1),
        (5, "todo", 1),
    ]
    assert "1/4" in s.run("/tasks").reply
    assert "Steps · 1/4" in s.run(f"/why {handle(w)}").reply


def test_a_step_already_in_that_state_says_so_and_changes_nothing(w: World, s: TaskSession) -> None:
    s.run(f"/step {handle(w)} 2 done")
    again = s.run(f"/step {handle(w)} 2 done")
    assert again.executed is False and "already done" in again.reply
    assert step_rows(w)[1] == (2, "done", 2)


def test_a_step_number_the_task_does_not_have_is_refused_with_a_fixed_line(
    w: World, s: TaskSession
) -> None:
    result = s.run(f"/step {handle(w)} 9 done")
    assert result.executed is False and label("step_unknown") in result.reply


def test_a_custom_step_is_added_and_the_limits_are_fixed_lines(w: World, s: TaskSession) -> None:
    added = s.run(f"/step {handle(w)} add {CUSTOM}")
    assert added.executed and added.reply == f"✅ Step added (6)\n{handle(w)}"
    assert CUSTOM not in added.reply  # the reply names the number, not the text
    long = s.run(f"/step {handle(w)} add {'x' * 121}")
    assert long.executed is False and label("step_text_refused") in long.reply
    for index in range(14):
        s.run(f"/step {handle(w)} add more {index}")
    full = s.run(f"/step {handle(w)} add one too many")
    assert full.executed is False and label("steps_full") in full.reply
    assert len(step_rows(w)) == 20


def test_steps_can_be_added_to_an_open_task_that_has_none(w: World, s: TaskSession) -> None:
    other = seed_obligation(w, 5, "Owner task", day(date(2026, 11, 9)))
    result = s.run(f"/step {other} add First thing")
    assert result.executed and "(1)" in result.reply


def test_plan_lists_every_step_with_number_state_by_date_and_progress(
    w: World, s: TaskSession
) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligation_steps SET due_offset_days = -3 WHERE obligation_id = ?"
            " AND ordinal = 4",
            (w.obligation_id,),
        )
        conn.execute(
            "UPDATE obligations SET due_json = ? WHERE obligation_id = ?",
            (day(date(2026, 12, 20)).model_dump_json(), w.obligation_id),
        )
    s.run(f"/step {handle(w)} 1 done")
    s.run(f"/step {handle(w)} add {CUSTOM}")

    plan = s.run(f"/plan {handle(w)}").reply

    lines = plan.split("\n")
    assert lines[0] == f"{WHY_MARK} Plan · 1/6"
    assert lines[1] == "1. Check the calendar — done"
    assert lines[2] == "2. Look at the options — to do"
    assert lines[4].startswith("4. Book it — to do · by ") and "17" in lines[4]
    assert lines[6] == "6. Your own step — to do" and lines[7] == f"▸ {CUSTOM}"
    assert TITLE_MARK not in plan  # the title is not in a plan
    assert lines[-1] == handle(w)


def test_plan_of_a_task_with_no_steps_says_so_and_names_the_command(
    w: World, s: TaskSession
) -> None:
    other = seed_obligation(w, 6, "Owner task", day(date(2026, 11, 9)))
    plan = s.run(f"/plan {other}").reply
    assert label("no_steps") in plan and f"/step {task_handle(other)} add <text>" in plan


def test_plan_calls_no_model_and_writes_nothing(w: World, s: TaskSession) -> None:
    before = (task_row(w), step_rows(w), event_count(w), count(w.store, "jobs"))
    s.run(f"/plan {handle(w)}")
    assert (task_row(w), step_rows(w), event_count(w), count(w.store, "jobs")) == before


# --- /due -------------------------------------------------------------------------------------


def test_due_is_read_against_the_messages_own_time_not_the_handling_time(
    w: World, s: TaskSession
) -> None:
    """Sent Thursday 22 Oct 23:30 in Brussels, handled Monday 26 Oct: Friday is 23 Oct, which has
    passed. It is refused and does not become 30 October."""
    w.clock.set_wall(datetime(2026, 10, 26, 9, 0, tzinfo=UTC))
    sent = datetime(2026, 10, 22, 21, 30, tzinfo=UTC)
    before = task_row(w)

    result = s.run(f"/due {handle(w)} friday 10:00", sent_at=sent)

    assert result.executed is False and "already passed" in result.reply
    assert "/due" not in result.reply.replace("/due <id>", "")  # no example of another command
    assert task_row(w) == before


def test_due_sets_the_day_or_the_instant_and_moves_the_revision_once(
    w: World, s: TaskSession
) -> None:
    result = s.run(f"/due {handle(w)} 2026-12-20 10:00")
    assert result.executed and result.reply.startswith("✅ Due date set 2026-12-20 10:00")
    state, revision, _ = task_row(w)
    assert (state, revision) == ("active", 2)
    due = TimeWindow.model_validate_json(
        rows(w.store, "SELECT due_json FROM obligations WHERE obligation_id = ?", w.obligation_id)[
            0
        ]["due_json"]
    )
    assert due.start == due.end == datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    same = s.run(f"/due {handle(w)} 2026-12-20 10:00")  # the same words again: nothing to do
    assert same.executed is False and task_row(w)[1] == 2


def test_by_a_day_sets_the_end_of_the_window(w: World, s: TaskSession) -> None:
    s.run(f"/due {handle(w)} by 2026-12-20")
    due = TimeWindow.model_validate_json(
        rows(w.store, "SELECT due_json FROM obligations WHERE obligation_id = ?", w.obligation_id)[
            0
        ]["due_json"]
    )
    assert due.start is None and due.end is not None and due.end.date() >= date(2026, 12, 20)


def test_the_repeated_hour_is_asked_and_the_zone_word_picks_it(w: World, s: TaskSession) -> None:
    before = task_row(w)
    asked = s.run(f"/due {handle(w)} 25 oct 02:30")
    assert asked.executed is False and "happens twice" in asked.reply
    assert "/due <id> 25 Oct 02:30 CEST" in asked.reply  # the example names this command
    assert task_row(w) == before

    picked = s.run(f"/due {handle(w)} 25 oct 02:30 CET")

    assert picked.executed
    due = TimeWindow.model_validate_json(
        rows(w.store, "SELECT due_json FROM obligations WHERE obligation_id = ?", w.obligation_id)[
            0
        ]["due_json"]
    )
    assert due.start == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    # The old revision's reminder is cancelled; the new one is an hour before the instant, the
    # rule an instant due follows (the digest hour of the day would be after it).
    pending = rows(
        w.store,
        "SELECT run_at, obligation_revision FROM jobs WHERE obligation_id = ?"
        " AND kind = 'obligation_reminder' AND state = 'pending'",
        w.obligation_id,
    )
    assert [(r["run_at"][:16], r["obligation_revision"]) for r in pending] == [
        ("2026-10-25T00:30", 2)
    ]


def test_a_day_due_on_the_day_the_clocks_change_reminds_at_eight_cet(
    w: World, s: TaskSession
) -> None:
    s.run(f"/due {handle(w)} 25 oct")
    pending = rows(
        w.store,
        "SELECT run_at FROM jobs WHERE obligation_id = ? AND kind = 'obligation_reminder'"
        " AND state = 'pending'",
        w.obligation_id,
    )
    assert [r["run_at"][:16] for r in pending] == ["2026-10-25T07:00"]  # 08:00 CET


def test_a_time_that_cannot_be_read_or_has_passed_changes_nothing(w: World, s: TaskSession) -> None:
    before = (task_row(w), count(w.store, "jobs"))
    for words in ("whenever you like", "friday maybe", "yesterday", "2026-10-23 09:00"):
        result = s.run(f"/due {handle(w)} {words}")
        assert result.executed is False and "nothing was changed" in result.reply.lower(), words
    assert (task_row(w), count(w.store, "jobs")) == before


# --- /rename ----------------------------------------------------------------------------------


def test_rename_writes_the_title_and_the_reply_never_echoes_it(w: World, s: TaskSession) -> None:
    result = s.run(f"/rename {handle(w)} Fly home for the holidays")
    assert result.executed and result.reply == f"✅ Renamed\n{handle(w)}"
    assert task_row(w) == ("active", 2, "Fly home for the holidays")
    (event,) = rows(
        w.store,
        "SELECT reason FROM obligation_events WHERE obligation_id = ? AND revision = 2",
        w.obligation_id,
    )
    assert event["reason"] == "owner_renamed"


def test_a_title_over_two_hundred_characters_is_refused_with_a_fixed_line(
    w: World, s: TaskSession
) -> None:
    before = task_row(w)
    result = s.run(f"/rename {handle(w)} {'t' * 201}")
    assert result.executed is False and label("title_refused") in result.reply
    assert task_row(w) == before
    assert s.run(f"/rename {handle(w)} {'t' * 200}").executed


# --- /wait, /resume, /remind ------------------------------------------------------------------


def test_wait_and_resume_move_the_task_and_its_reminders_with_fixed_replies(
    w: World, s: TaskSession
) -> None:
    waiting = s.run(f"/wait {handle(w)}")
    assert waiting.executed and waiting.reply.startswith("⏳ Waiting for someone else")
    assert "2026-10-27 08:00" in waiting.reply  # three days later at the digest hour
    assert task_row(w)[:2] == ("waiting_external", 2)
    assert "⏳ Travel home" in s.run("/tasks").reply  # the marker of a waiting task
    again = s.run(f"/wait {handle(w)}")
    assert again.executed is False and "already waiting" in again.reply

    back = s.run(f"/resume {handle(w)}")

    assert back.executed and back.reply == f"✅ Back on your list\n{handle(w)}"
    assert task_row(w)[:2] == ("active", 3)
    nothing = s.run(f"/resume {handle(w)}")
    assert nothing.executed is False and "not waiting for someone else" in nothing.reply


def test_wait_until_reads_the_time_like_a_snooze(w: World, s: TaskSession) -> None:
    result = s.run(f"/wait {handle(w)} until 2026-10-28 09:00")
    assert result.executed and "2026-10-28 09:00" in result.reply
    pending = rows(
        w.store,
        "SELECT run_at FROM jobs WHERE obligation_id = ? AND state = 'pending'"
        " AND dedupe_key LIKE 'follow_up:%'",
        w.obligation_id,
    )
    assert [r["run_at"][:16] for r in pending] == ["2026-10-28T08:00"]
    bad = s.run(f"/wait {handle(w)} until sometime")
    assert bad.executed is False  # a task already waiting says so first
    other = seed_obligation(w, 7, "Another", day(date(2026, 11, 9)))
    unreadable = s.run(f"/wait {other} until whenever")
    assert unreadable.executed is False and "could not read a time" in unreadable.reply
    assert "/wait <id>" in unreadable.reply


def test_remind_adds_one_job_and_changes_nothing_else(w: World, s: TaskSession) -> None:
    before = (task_row(w), event_count(w))
    pending_before = count(
        w.store, "jobs", "obligation_id = ? AND state = 'pending'", w.obligation_id
    )
    result = s.run(f"/remind {handle(w)} 2026-10-25 15:00")
    assert result.executed and result.reply.startswith("⏰ Reminder set for 2026-10-25 15:00")
    assert (task_row(w), event_count(w)) == before
    assert (
        count(w.store, "jobs", "obligation_id = ? AND state = 'pending'", w.obligation_id)
        == pending_before + 1
    )


def test_the_sixth_remind_is_a_fixed_sentence_and_writes_nothing(w: World, s: TaskSession) -> None:
    for index in range(5):
        assert s.run(f"/remind {handle(w)} 2026-11-0{index + 1} 15:00").executed
    jobs = count(w.store, "jobs")
    sixth = s.run(f"/remind {handle(w)} 2026-11-09 15:00")
    assert sixth.executed is False and label("remind_full") in sixth.reply
    assert count(w.store, "jobs") == jobs


def test_a_task_in_a_state_the_edit_does_not_fit_changes_nothing_and_says_what_it_is(
    w: World, s: TaskSession
) -> None:
    proposed = seed_obligation(
        w, 8, "Invited", day(date(2026, 11, 9)), state=ObligationState.PROPOSED
    )
    closed = seed_obligation(w, 9, "Finished", day(date(2026, 11, 9)), state=ObligationState.CLOSED)
    for line in (
        f"/wait {proposed}",
        f"/resume {proposed}",
        f"/remind {proposed} 2026-11-01 09:00",
    ):
        reply = s.run(line)
        assert reply.executed is False and "/accept" in reply.reply, line
    for line in (
        f"/due {closed} 2026-11-20",
        f"/rename {closed} Nope",
        f"/wait {closed}",
        f"/remind {closed} 2026-11-01 09:00",
        f"/step {closed} add Nope",
        f"/resume {closed}",
    ):
        reply = s.run(line)
        assert reply.executed is False and "Nothing changed" in reply.reply, line


def test_a_task_that_moved_since_the_read_is_stale_with_the_owner_sentence(
    w: World, s: TaskSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.channel import commands

    original = commands._find_task  # pyright: ignore[reportPrivateUsage] - the read the race follows

    def racing(*args: Any) -> Any:
        found = original(*args)
        with args[0].writer.transaction() as conn:
            conn.execute("UPDATE obligations SET revision = revision + 1")
        return found

    monkeypatch.setattr(commands, "_find_task", racing)
    for line in (
        f"/due {handle(w)} 2026-12-20 10:00",
        f"/rename {handle(w)} Late rename",
        f"/wait {handle(w)}",
        f"/remind {handle(w)} 2026-10-25 15:00",
    ):
        with pytest.raises(PaError) as raised:
            s.run(line)
        assert raised.value.category is ErrorCategory.STALE_REVISION, line
        assert raised.value.failure.message == STALE_TASK_TEXT and raised.value.owner_visible


# --- the wrong owner, replays, injected text ---------------------------------------------------


def test_another_owners_task_gets_the_same_reply_as_one_that_does_not_exist(
    w: World, s: TaskSession
) -> None:
    other = seed_obligation(
        w, 20, "Not yours", day(date(2026, 11, 9)), owner=OTHER, connection=OTHER_CONN
    )
    for template in (
        "/due {} friday",
        "/rename {} New",
        "/remind {} 2026-11-01 09:00",
        "/wait {}",
        "/resume {}",
        "/step {} 1 done",
        "/step {} add x",
        "/plan {}",
    ):
        foreign = s.run(template.format(other))
        missing = s.run(template.format("obl_does_not_exist"))
        assert foreign.reply == missing.reply == NOT_FOUND_TEXT, template
        assert foreign.executed is False


def test_a_replayed_message_changes_nothing_through_the_durable_store(
    w: World, s: TaskSession
) -> None:
    a_step = f"/step {handle(w)} 2 done"
    b_step = f"/step {handle(w)} 3 done"
    s.run(a_step, provider_message_id="pm_A")
    s.run(b_step, provider_message_id="pm_B")
    after_b = step_rows(w)
    with pytest.raises(PaError) as replay:
        s.run(a_step, provider_message_id="pm_A")
    assert replay.value.category is ErrorCategory.PERMISSION_DENIED
    assert step_rows(w) == after_b

    for line in (f"/due {handle(w)} 2026-12-20 10:00", f"/rename {handle(w)} Replayed title"):
        s.run(line, provider_message_id=f"pm_{line[1:4]}_A")
        s.run(f"/step {handle(w)} add other {line[1:4]}", provider_message_id=f"pm_{line[1:4]}_B")
        revision, events = task_row(w)[1], event_count(w)
        with pytest.raises(PaError):
            s.run(line, provider_message_id=f"pm_{line[1:4]}_A")
        assert (task_row(w)[1], event_count(w)) == (revision, events)

    s.run(f"/remind {handle(w)} 2026-11-01 09:00", provider_message_id="pm_R")
    jobs = count(w.store, "jobs", "dedupe_key LIKE 'remind:%'")
    with pytest.raises(PaError):
        s.run(f"/remind {handle(w)} 2026-11-01 09:00", provider_message_id="pm_R")
    assert count(w.store, "jobs", "dedupe_key LIKE 'remind:%'") == jobs == 1


def test_a_source_message_with_a_command_in_it_is_never_one(w: World, s: TaskSession) -> None:
    for line in (f"/step {handle(w)} 1 done", f"/due {handle(w)} friday", f"/wait {handle(w)}"):
        routed = s.router.route(msg(line, connection_id=SOURCE_CONN, chat_id="chat_family"))
        assert isinstance(routed, SourceContent)
    assert step_rows(w)[0] == (1, "todo", 1)


def test_a_worker_context_cannot_reach_the_handler_commands(w: World) -> None:
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context

    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    decision = ObligationDecision(
        owner_id=OWNER,
        kind=ObligationDecisionKind.PLAN,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_plan",
        received_at=T0,
        obligation_id=w.obligation_id,
    )
    handler: OwnerCommandHandler = Session(w).handler
    with pytest.raises(PaError) as raised:
        handler.handle(worker, decision, T0)
    assert raised.value.category is ErrorCategory.PERMISSION_DENIED
    assert StepService(w.store).steps(OWNER_CTX, w.obligation_id)


# --- minimal replies --------------------------------------------------------------------------


def test_minimal_replies_hide_titles_and_custom_labels_and_keep_codes_and_progress(
    w: World, s: TaskSession
) -> None:
    s.run(f"/step {handle(w)} add {CUSTOM}")
    s.run(f"/step {handle(w)} 1 done")

    plan = minimal_reply(s.run(f"/plan {handle(w)}").reply)
    why = minimal_reply(s.run(f"/why {handle(w)}").reply)
    tasks = minimal_reply(s.run("/tasks").reply)

    for shown in (plan, why, tasks):
        assert CUSTOM not in shown and TITLE_MARK not in shown
    assert "1. Check the calendar — done" in plan and "Plan · 1/6" in plan  # code words stay
    assert "6. Your own step — to do" in plan
    assert "Steps · 1/6" in why and handle(w) in why
    assert "1/6" in tasks and handle(w) in tasks
    _ = timedelta  # keep the import used by the sibling tests of this module


def test_the_state_of_the_world_is_what_the_commands_assume(w: World) -> None:
    assert w.obligation_id and StepService(w.store).steps(OWNER_CTX, w.obligation_id)
