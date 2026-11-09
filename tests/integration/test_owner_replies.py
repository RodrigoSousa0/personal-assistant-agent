"""D11.3b: what the owner is told. Code-authored refusals reach the chat, late reminders say when
they were due, a burst becomes one digest, a long reply is clipped visibly, and `/snooze` moves a
reminder without guessing the time.

The worlds are the D6 synthetic one (fake owner channel) and the Telegram rig (fake Bot API).
Marker strings are planted where source or exception text could leak, so an absence assertion
proves it did not.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.actions.adapters import FakeOwnerChannel
from pa.channel import inbound
from pa.channel.commands import (
    EXPIRED_APPROVE_TEXT,
    EXPIRED_DENY_TEXT,
    OWNER_SENTENCES,
    STALE_APPROVAL_TEXT,
    STALE_CONNECTION_TEXT,
    STALE_TASK_TEXT,
    OwnerCommandHandler,
)
from pa.channel.inbound import (
    DEFAULT_REFUSAL_TEXT,
    MAX_REPLY_CHARS,
    REFUSAL_TEXT,
    LoopOutcome,
    OwnerChannelLoop,
    clip_reply,
    deliver_owner_answer,
)
from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.channel.owner_text import task_handle
from pa.channel.prepared_notices import APPROVAL_TEMPLATE
from pa.channel.previews import render_approval_request
from pa.core.ids import ActionId, JobId, ObligationId
from pa.core.models import (
    Job,
    JobKind,
    JobState,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    TimeWindow,
    TrustedChannel,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.jobs import JobRepository
from pa.obligations.service import ObligationService
from tests.integration.d6_support import (
    DUE,
    FAMILY,
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,
    build_world,
    count,
    propose_move,
    rows,
)
from tests.integration.test_owner_channel_loop import MARKER, make_loop, msg, owner_ctx
from tests.integration.test_owner_commands import day, seed_obligation
from tests.integration.test_telegram_loop import Rig, build_rig


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    assert built.fake.violations == []
    built.client.close()
    built.w.store.close()


def last_reply(w: World) -> str:
    return w.channel.log[-1].text


def telegram_says(rig: Rig, update_id: int, text: str) -> str:
    """Send `text` as the paired owner and return the one reply Telegram was asked to send."""
    before = len(rig.fake.sent)
    rig.say(update_id, text)
    rig.poller.poll_once(0)
    assert len(rig.fake.sent) == before + 1, "exactly one reply per message"
    return str(rig.fake.sent[-1]["text"])


# --- 1. code-authored refusals reach the owner ---------------------------------------------------


def race_a_revision(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A link lands after the owner's view was read: the write then finds a newer revision."""
    original = ObligationService.list_obligations

    def racing(self: ObligationService, ctx: Any, *args: Any) -> Any:
        found = original(self, ctx, *args)
        with w.store.writer.transaction() as conn:
            conn.execute("UPDATE obligations SET revision = revision + 1")
        return found

    monkeypatch.setattr(ObligationService, "list_obligations", racing)


def test_a_stale_accept_in_telegram_says_what_changed_and_what_to_send(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_obligation(
        rig.w, 1, "First proposed", day(date(2026, 11, 7)), state=ObligationState.PROPOSED
    )
    race_a_revision(rig.w, monkeypatch)

    text = telegram_says(rig, 1, "/accept obl_seed_1")

    assert text == STALE_TASK_TEXT
    assert "changed" in text and "nothing was changed" in text and "/tasks" in text
    assert text != REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    (state,) = rows(rig.w.store, "SELECT state FROM obligations WHERE obligation_id='obl_seed_1'")
    assert state[0] == ObligationState.PROPOSED.value


def test_an_expired_approve_in_telegram_says_it_expired_and_nothing_was_sent(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    rig.w.clock.advance(timedelta(minutes=11))  # the approval lifetime is 10 minutes
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )

    text = telegram_says(rig, 1, line)

    assert text == EXPIRED_APPROVE_TEXT
    assert "expired" in text and "nothing was sent" in text and "again" in text
    assert str(proposed.nonce) not in text and proposed.proposal.payload_hash not in text
    (state,) = rows(rig.w.store, "SELECT state FROM actions WHERE capability='calendar_move_event'")
    assert state[0] == "expired"


def test_an_expired_deny_has_its_own_text(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    rig.w.clock.advance(timedelta(minutes=11))

    text = telegram_says(rig, 1, f"/deny {proposed.proposal.action_id}")

    assert text == EXPIRED_DENY_TEXT != EXPIRED_APPROVE_TEXT
    assert "expired" in text


def test_an_approve_for_a_task_that_moved_on_says_so(w: World) -> None:
    proposed = propose_move(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET revision = revision + 1")  # the pin is now stale
    loop = make_loop(w)
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )

    result = loop.process(msg(line))

    assert result.refused is True
    assert last_reply(w) == STALE_APPROVAL_TEXT
    assert "no longer applies" in STALE_APPROVAL_TEXT and "nothing was sent" in STALE_APPROVAL_TEXT


def test_a_connection_that_changed_in_between_has_its_own_text(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lose_the_race(*args: Any, **kwargs: Any) -> Any:
        raise PaError(ErrorCategory.STALE_REVISION, "internal detail from the repository")

    monkeypatch.setattr(type(w.store.connections), "set_connection_state", lose_the_race)

    make_loop(w).process(msg("/pause conn_family_chat"))

    assert last_reply(w) == STALE_CONNECTION_TEXT
    assert "connection" in STALE_CONNECTION_TEXT and "/status" in STALE_CONNECTION_TEXT
    assert "internal detail" not in last_reply(w)


def test_every_error_category_has_its_own_what_happened_and_what_to_do() -> None:
    assert set(REFUSAL_TEXT) == set(ErrorCategory)
    assert len(set(REFUSAL_TEXT.values())) == len(ErrorCategory)
    for category, text in REFUSAL_TEXT.items():
        assert text != DEFAULT_REFUSAL_TEXT, category
        assert all(line.isprintable() for line in text.split("\n")), category
        assert len(text) < 300 and text.startswith("\u26a0\ufe0f "), category
        assert text.count("\n") <= 2  # a short first line, then what to do; never a command


@pytest.mark.parametrize("category", list(ErrorCategory))
def test_an_error_not_marked_visible_never_shows_its_message(
    w: World, category: ErrorCategory
) -> None:
    """A message that came from source text, the owner's words or a library is never echoed:
    the reply is the fixed text of the category."""

    class Failing(OwnerCommandHandler):
        def handle(self, ctx: Any, command: Any, now: Any) -> Any:
            raise PaError(category, f"details {MARKER}")

    loop = make_loop(w, handler=Failing(w.approvals))

    result = loop.process(msg("/status"))

    assert result.refused is True
    assert last_reply(w) == REFUSAL_TEXT[category]
    assert MARKER not in last_reply(w)
    assert MARKER not in (rows(w.store, "SELECT payload_json FROM actions")[0][0] or "")


def test_a_registered_sentence_marked_visible_is_shown_exactly_as_written(w: World) -> None:
    class Failing(OwnerCommandHandler):
        def handle(self, ctx: Any, command: Any, now: Any) -> Any:
            raise PaError(ErrorCategory.STALE_REVISION, STALE_TASK_TEXT, owner_visible=True)

    make_loop(w, handler=Failing(w.approvals)).process(msg("/status"))

    assert last_reply(w) == STALE_TASK_TEXT


def test_the_flag_alone_shows_nothing_a_sentence_must_be_registered(w: World) -> None:
    """A `PaError(owner_visible=True)` whose message is not one of `OWNER_SENTENCES` shows the
    fixed text of its category instead, so the flag is not the boundary by itself."""

    class Failing(OwnerCommandHandler):
        def handle(self, ctx: Any, command: Any, now: Any) -> Any:
            raise PaError(
                ErrorCategory.RATE_LIMITED, f"Your words came back {MARKER}", owner_visible=True
            )

    make_loop(w, handler=Failing(w.approvals)).process(msg("/status"))

    assert last_reply(w) == REFUSAL_TEXT[ErrorCategory.RATE_LIMITED]
    assert MARKER not in last_reply(w)
    assert STALE_TASK_TEXT in OWNER_SENTENCES and len(OWNER_SENTENCES) == 7


def test_an_exception_from_a_library_is_never_shown_to_the_owner(rig: Rig) -> None:
    """The poller contains it (nothing is sent) and the text never reaches the chat."""

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError(f"disk I/O error {MARKER}")  # not caught by the loop

    rig.handler.handle = boom  # type: ignore[method-assign]  # test double over the real handler
    rig.say(1, "/status")

    with pytest.raises(sqlite3.OperationalError):
        rig.poller.poll_once(0)  # a busy database is retried by Telegram, not answered

    assert all(MARKER not in str(body) for body in rig.fake.sent)


def test_a_value_error_with_source_text_is_contained_and_not_sent(rig: Rig) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(f"cannot parse {MARKER}")

    rig.handler.handle = boom  # type: ignore[method-assign]  # test double over the real handler
    rig.say(1, "/status")

    rig.poller.poll_once(0)

    assert rig.poller.stats.loop_errors == 1
    assert all(MARKER not in str(body) for body in rig.fake.sent)


# --- 3. a long reply is clipped on a line boundary and stays one send ----------------------------


def short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The list is two lines a task now, so a smaller reply limit stands in for a longer list."""
    monkeypatch.setattr(inbound, "MAX_REPLY_CHARS", 700)


def many_tasks(w: World) -> None:
    """12 active and 6 proposed tasks: `/tasks` shows 10 and 5 lines of about 140 characters."""
    for n in range(10, 22):
        seed_obligation(
            w, n, f"Synthetic long task title number {n} " + "x" * 40, day(date(2026, 11, 9))
        )
    for n in range(40, 46):
        seed_obligation(
            w, n, "Proposed " + "y" * 70, day(date(2026, 11, 10)), state=ObligationState.PROPOSED
        )


def full_tasks_text(w: World, loop: OwnerChannelLoop) -> str:
    """The `/tasks` reply as the handler builds it, before the loop clips it."""
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.TASKS,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_full",
        received_at=w.clock.now(),
    )
    return loop._handler.handle(owner_ctx(), command, w.clock.now()).reply


def test_a_long_tasks_reply_is_clipped_on_a_line_and_says_how_much_is_missing(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_limit(monkeypatch)
    many_tasks(w)
    loop = make_loop(w)
    full = full_tasks_text(w, loop).split("\n")
    assert sum(len(line) + 1 for line in full) > inbound.MAX_REPLY_CHARS  # really too long

    result = loop.process(msg("/tasks"))

    assert result.outcome is LoopOutcome.REPLIED
    (notice,) = rows(w.store, "SELECT * FROM actions WHERE capability = 'notify_owner'")
    assert notice["state"] == "confirmed"
    assert count(w.store, "action_receipts") == 1 and len(w.channel.log) == 1  # one send
    text = last_reply(w)
    assert len(text) <= inbound.MAX_REPLY_CHARS
    *kept, footer = text.split("\n")
    assert kept[0].startswith("Open tasks") and len(kept) >= 5
    # Every kept line is a whole line of the full reply: nothing is cut in the middle.
    assert kept == full[: len(kept)]
    assert footer == f"+{len(full) - len(kept)} more lines, send /tasks"


def test_the_long_reply_reaches_telegram_as_one_message_with_its_footer(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_limit(monkeypatch)
    many_tasks(rig.w)

    text = telegram_says(rig, 1, "/tasks")

    assert text.rstrip().endswith("more lines, send /tasks")
    assert len(text) <= inbound.MAX_REPLY_CHARS and "[truncated]" not in text
    assert len(rig.fake.sent) == 1
    assert count(rig.w.store, "action_receipts") == 1


def test_a_reply_that_fits_is_sent_unchanged() -> None:
    text = "Status (fixture mode)\nJobs: 0 pending, 0 leased\nOpen obligations: 1"
    assert clip_reply(text, 1500) == text
    assert clip_reply("x" * 1500, 1500) == "x" * 1500


def test_clipping_never_ends_mid_line_and_counts_the_lines_left_out() -> None:
    lines = [f"line {n:03d} " + "w" * 40 for n in range(100)]
    text = "\n".join(lines)

    clipped = clip_reply(text, 400, hint="send /tasks")

    *kept, footer = clipped.split("\n")
    assert len(clipped) <= 400
    assert kept == lines[: len(kept)] and len(kept) >= 4
    assert footer == f"+{100 - len(kept)} more lines, send /tasks"


def test_a_single_very_long_line_is_cut_at_a_word_and_says_so() -> None:
    text = " ".join(f"word{n}" for n in range(1000))

    clipped = clip_reply(text, 300)

    body, footer = clipped.rsplit("\n", 1)
    assert len(clipped) <= 300 and footer.startswith("+") and "more characters" in footer
    assert text.startswith(body) and not body.endswith(" ")
    assert body.split(" ")[-1] in text.split(" ")  # whole words only
    assert int(footer.split()[0].lstrip("+")) == len(text) - len(body)


def test_a_line_longer_than_the_limit_with_no_space_is_cut_and_still_flagged() -> None:
    clipped = clip_reply("a" * 5000, 300)

    assert len(clipped) <= 300 and "more characters" in clipped.split("\n")[-1]


def test_an_answer_is_clipped_visibly_too(w: World) -> None:
    long_answer = "\n".join(f"Answer line {n} " + "z" * 50 for n in range(60))

    outcome = deliver_owner_answer(
        w.ctx, w.store, w.channel, w.clock, provider_message_id="pm_q1", text=long_answer
    )

    assert outcome is not None
    sent = last_reply(w)
    assert len(sent) <= MAX_REPLY_CHARS and "more lines" in sent.split("\n")[-1]
    assert len(w.channel.log) == 1


# --- 2. late reminders and the digest ------------------------------------------------------------


def deliver(w: World, channel: FakeOwnerChannel | None = None) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, channel or w.channel, w.clock, "worker_1")


def add_due(w: World, n: int, *, run_at: datetime, base: int = 100) -> list[str]:
    """`n` more active tasks, each with one pending reminder due at `run_at` plus a minute each."""
    ids: list[str] = []
    for i in range(n):
        oid = seed_obligation(
            w,
            base + i,
            f"Secret title {MARKER} {base + i}",
            day(date(2026, 11, 20 + i % 5)),
            obligation_id=f"obl_{base + i:04d}seed",  # distinct in the first six characters
        )
        ids.append(oid)
        with w.store.writer.transaction() as conn:
            JobRepository.insert_job(
                conn,
                Job(
                    job_id=JobId(f"job_seed_{base + i}"),
                    owner_id=OWNER,
                    kind=JobKind.OBLIGATION_REMINDER,
                    dedupe_key=f"reminder_seed_{base + i}",
                    run_at=run_at,
                    state=JobState.PENDING,
                    obligation_id=ObligationId(oid),
                    obligation_revision=1,
                    created_at=T0,
                ),
            )
    return ids


def reminder_states(w: World) -> list[JobState]:
    return [j.state for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER]


def test_a_reminder_on_time_has_no_label(w: World) -> None:
    assert deliver(w) == ReminderReport(delivered=1)
    assert "was due" not in last_reply(w)


def test_a_reminder_delivered_late_after_an_outage_says_when_it_was_due(w: World) -> None:
    w.clock.advance(timedelta(hours=3))  # the reminder was due at 08:00 CET

    report = deliver(w)

    assert report == ReminderReport(delivered=1, late=1)
    first, second = last_reply(w).split("\n")  # the task, then its facts; no hint line
    assert first.startswith("\u23f0 Possible task")
    assert second.endswith("\u00b7 was due 2026-10-26 08:00") or " was due " in second
    assert task_handle(w.obligation_id) not in last_reply(w)  # the buttons carry it


def test_a_reminder_a_day_late_names_the_day(w: World) -> None:
    w.clock.advance(timedelta(days=1, hours=2))

    deliver(w)

    assert last_reply(w).split("\n")[1].endswith("was due 2026-10-25 08:00")


def test_the_repeated_hour_of_the_autumn_change_is_told_apart(w: World) -> None:
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    add_due(w, 2, run_at=first, base=200)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE jobs SET run_at = ? WHERE job_id = 'job_seed_201'", (to_text(second),))
        conn.execute(
            "UPDATE jobs SET state = 'cancelled' WHERE obligation_id = ?", (w.obligation_id,)
        )
    w.clock.set_wall(datetime(2026, 10, 25, 3, 30, tzinfo=UTC))

    report = deliver(w)

    assert report == ReminderReport(delivered=2, late=2)
    texts = [r.text for r in w.channel.log]
    seconds = [text.split("\n")[1] for text in texts]
    assert seconds[0].endswith("was due 2026-10-25 02:30 CEST")
    assert seconds[1].endswith("was due 2026-10-25 02:30 CET")


def test_five_reminders_after_a_three_day_outage_are_one_digest_and_none_is_dropped(
    w: World,
) -> None:
    ids = add_due(w, 4, run_at=DUE)  # with the world's own reminder: five
    w.clock.advance(timedelta(days=3))

    report = deliver(w)

    assert report == ReminderReport(delivered=5, late=5, digests=1)
    assert len(w.channel.log) == 1
    text = last_reply(w)
    assert text.startswith("\u23f0 5 reminders came due together")
    for oid in (*ids, str(w.obligation_id)):
        assert task_handle(oid) in text
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5
    assert count(w.store, "sent_messages") == 1 and count(w.store, "actions") == 1


def test_the_digest_holds_typed_records_only_never_a_title(w: World) -> None:
    add_due(w, 4, run_at=DUE)
    w.clock.advance(timedelta(hours=5))

    deliver(w)

    text = last_reply(w)
    assert MARKER not in text and "Secret title" not in text and "Travel home" not in text
    assert text.endswith("\n\n/tasks")  # several tasks: one command to see them
    assert "\U0001f4cc" in text and "\u2708\ufe0f" in text and "Due 2026-11-2" in text
    assert len(text) < 1500


def test_a_second_pass_after_the_digest_sends_nothing(w: World) -> None:
    add_due(w, 4, run_at=DUE)
    w.clock.advance(timedelta(days=3))
    deliver(w)

    for _ in range(2):
        w.clock.advance(timedelta(hours=1))
        assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1


def test_three_reminders_are_still_sent_one_by_one(w: World) -> None:
    add_due(w, 2, run_at=DUE)
    w.clock.advance(timedelta(hours=1))

    report = deliver(w)

    assert report == ReminderReport(delivered=3, late=3)
    assert len(w.channel.log) == 3
    assert all("was due 2026-10-" in r.text for r in w.channel.log)  # 08:00 to 08:02


def test_four_on_time_reminders_are_a_digest_too(w: World) -> None:
    add_due(w, 3, run_at=DUE)
    w.clock.advance(timedelta(minutes=5))  # nobody is late yet

    report = deliver(w)

    assert report == ReminderReport(delivered=4, digests=1)
    assert len(w.channel.log) == 1


def test_a_stale_reminder_is_suppressed_and_does_not_count_towards_the_digest(w: World) -> None:
    ids = add_due(w, 4, run_at=DUE)  # five in all
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'cancelled' WHERE obligation_id IN (?, ?)", ids[:2]
        )
    w.clock.advance(timedelta(hours=1))

    report = deliver(w)

    assert report == ReminderReport(delivered=3, suppressed_stale=2, late=3)
    assert len(w.channel.log) == 3  # three left: sent one by one


def test_more_than_one_digest_of_reminders_is_paced_across_passes_and_none_is_lost(
    w: World,
) -> None:
    ids = add_due(w, 20, run_at=DUE)  # 21 in all
    w.clock.advance(timedelta(days=2))

    first = deliver(w)
    assert first.digests == 1 and first.delivered == 15
    assert reminder_states(w).count(JobState.PENDING) == 6
    second = deliver(w)
    assert second.digests == 1 and second.delivered == 6
    assert deliver(w) == ReminderReport()

    assert reminder_states(w) == [JobState.SUCCEEDED] * 21
    shown = "\n".join(r.text for r in w.channel.log)
    for oid in (*ids, str(w.obligation_id)):
        assert shown.count(task_handle(oid)) == 1  # listed once across the two digests
    assert all(len(r.text) < 2000 for r in w.channel.log)


def test_a_digest_that_was_refused_is_retried_whole_and_sent_once(w: World) -> None:
    add_due(w, 4, run_at=DUE)
    w.clock.advance(timedelta(hours=2))
    w.channel.refuse_next()

    assert deliver(w) == ReminderReport(known_not_sent=5)
    assert w.channel.log == []

    w.clock.advance(timedelta(minutes=6))
    assert deliver(w).delivered == 5
    assert len(w.channel.log) == 1 and last_reply(w).startswith("\u23f0 5 reminders")
    assert count(w.store, "actions") == 1 and count(w.store, "dispatch_attempts") == 2
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5


def test_a_lost_answer_for_a_digest_is_never_sent_again(w: World) -> None:
    add_due(w, 4, run_at=DUE)
    w.clock.advance(timedelta(hours=2))
    w.channel.crash_after_accept_next()

    assert deliver(w) == ReminderReport(unknown=5)
    sent = len(w.channel.log)

    for _ in range(2):
        w.clock.advance(timedelta(hours=1))
        assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == sent == 1
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5


def test_a_reminder_that_turns_late_between_attempts_is_still_sent_once(w: World) -> None:
    """The first attempt proposed the plain text; by the retry the reminder is late. The retry
    finds that action instead of conflicting with it."""
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=1)
    w.clock.advance(timedelta(minutes=20))  # now past the grace window

    report = deliver(w)

    assert report.delivered == 1
    assert len(w.channel.log) == 1 and count(w.store, "actions") == 1


def test_a_late_reminder_retried_after_midnight_finds_the_notice_it_sent_before(w: World) -> None:
    """Attempt one (23:30 on the due day) wrote "was due 08:00" and was refused; attempt two
    (00:40 the next day) would write "was due Sun 08:00". It finds the first notice, not a
    conflict that would hold the reminder back."""
    w.clock.set_wall(datetime(2026, 10, 25, 22, 30, tzinfo=UTC))  # 23:30 CET
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=1)
    w.clock.set_wall(datetime(2026, 10, 25, 23, 40, tzinfo=UTC))  # 00:40 CET, the next day

    report = deliver(w)

    assert report == ReminderReport(delivered=1, late=1)
    assert last_reply(w).split("\n")[1].endswith("was due 2026-10-25 08:00")  # the first
    assert count(w.store, "actions") == 1 and len(w.channel.log) == 1
    assert reminder_states(w) == [JobState.SUCCEEDED]


# --- 4. /snooze ----------------------------------------------------------------------------------


def jobs_of(w: World, oid: str | None = None) -> list[sqlite3.Row]:
    return rows(
        w.store,
        "SELECT job_id, state, run_at, dedupe_key FROM jobs WHERE kind = 'obligation_reminder'"
        " AND obligation_id = ? ORDER BY rowid",
        oid or w.obligation_id,
    )


def snooze(w: World, words: str, *, oid: str | None = None, **overrides: Any) -> tuple[Any, str]:
    loop = make_loop(w)
    result = loop.process(msg(f"/snooze {oid or w.obligation_id} {words}", **overrides))
    return result, last_reply(w) if w.channel.log else ""


def pending(w: World, oid: str | None = None) -> list[str]:
    return [r["run_at"] for r in jobs_of(w, oid) if r["state"] == "pending"]


def test_snooze_moves_the_reminder_across_the_autumn_change(w: World) -> None:
    w.clock.set_wall(T0)  # the owner writes on the Saturday evening
    assert len(pending(w)) == 1

    result, reply = snooze(w, "tomorrow 9am")

    assert result.refused is False
    assert reply.endswith(f"\n{task_handle(w.obligation_id)}")
    assert "2026-10-25 09:00" in reply and reply.startswith("\u23f0 Snoozed until")
    (job,) = [r for r in jobs_of(w) if r["state"] == "pending"]
    assert datetime.fromisoformat(job["run_at"]) == datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    assert [r["state"] for r in jobs_of(w)].count("cancelled") == 1  # the 08:00 CET one moved
    assert w.obligations.get_obligation(w.ctx, w.obligation_id).revision == 1  # type: ignore[union-attr]  # the task itself is untouched


def test_a_second_snooze_supersedes_the_first_even_when_it_is_sooner(w: World) -> None:
    w.clock.set_wall(T0)
    snooze(w, "2026-11-03 09:00")
    first = [r for r in jobs_of(w) if r["state"] == "pending"]
    assert len(first) == 1

    snooze(w, "2026-10-26 14:00")

    now_pending = [r for r in jobs_of(w) if r["state"] == "pending"]
    assert len(now_pending) == 1
    assert datetime.fromisoformat(now_pending[0]["run_at"]) == datetime(
        2026, 10, 26, 13, 0, tzinfo=UTC
    )
    assert first[0]["job_id"] in {r["job_id"] for r in jobs_of(w) if r["state"] == "cancelled"}


def test_a_later_reminder_of_the_same_task_is_kept(w: World) -> None:
    """Snoozing a heads-up must not cancel the due-day reminder that comes after it."""
    w.clock.set_wall(T0)
    with w.store.writer.transaction() as conn:
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId("job_due_day"),
                owner_id=OWNER,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key="due_day_reminder",
                run_at=datetime(2026, 12, 1, 7, 0, tzinfo=UTC),
                state=JobState.PENDING,
                obligation_id=w.obligation_id,
                obligation_revision=1,
                created_at=T0,
            ),
        )

    snooze(w, "tomorrow 9am")

    states = {r["job_id"]: r["state"] for r in jobs_of(w)}
    assert states["job_due_day"] == "pending"
    assert list(states.values()).count("pending") == 2


def test_the_snoozed_reminder_arrives_at_the_new_time_once(w: World) -> None:
    w.clock.set_wall(T0)
    snooze(w, "tomorrow 9am")
    w.clock.set_wall(DUE)  # the original 08:00 CET moment

    assert deliver(w) == ReminderReport()  # the old job was moved, so nothing is due
    w.clock.set_wall(datetime(2026, 10, 25, 8, 0, tzinfo=UTC))
    assert deliver(w) == ReminderReport(delivered=1)
    assert "was due" not in last_reply(w)
    assert deliver(w) == ReminderReport()
    assert len([r for r in w.channel.log if r.text.startswith("\u23f0 Possible task")]) == 1


def test_the_double_hour_is_asked_and_nothing_moves(w: World) -> None:
    w.clock.set_wall(T0)
    before = jobs_of(w)

    result, reply = snooze(w, "25 Oct 02:30")

    assert result.refused is False
    assert "02:30" in reply and "twice" in reply and "CEST" in reply and "CET" in reply
    assert "nothing was changed" in reply.lower()
    assert [tuple(r) for r in jobs_of(w)] == [tuple(r) for r in before]

    _, answered = snooze(w, "25 Oct 02:30 CET")
    assert answered.startswith("\u23f0 Snoozed") and "02:30 CET" in answered
    moved = [datetime.fromisoformat(r["run_at"]) for r in jobs_of(w) if r["state"] == "pending"]
    # The later 08:00 CET reminder stays; the answered one is the second 02:30 (01:30Z).
    assert datetime(2026, 10, 25, 1, 30, tzinfo=UTC) in moved and len(moved) == 2


def test_words_are_read_against_the_message_time_not_the_processing_time(w: World) -> None:
    """Sent on Saturday evening, handled on Tuesday: "tomorrow 9am" was Sunday, and that has
    passed, so it is refused and not turned into Wednesday."""
    w.clock.set_wall(T0 + timedelta(days=3))
    before = jobs_of(w)

    _, reply = snooze(w, "tomorrow 9am")

    assert "already passed" in reply and "nothing was changed" in reply.lower()
    assert [tuple(r) for r in jobs_of(w)] == [tuple(r) for r in before]


@pytest.mark.parametrize(
    ("words", "fragment"),
    [
        ("whenever", "could not read"),
        ("friday maybe", "could not read"),
        ("by friday", "more than one way"),
        ("today 9:30", "more than one way"),
        ("next week", "time of day"),
        ("14h", "Do you mean 14:00 or in 14 hours?"),
        ("in two weeks 14:00", "could not read"),
        ("maybe 14:00", "could not read"),
        ("1 December 2027", "too far"),
    ],
)
def test_a_phrase_that_cannot_be_used_says_why_and_changes_nothing(
    w: World, words: str, fragment: str
) -> None:
    w.clock.set_wall(T0)
    before = [tuple(r) for r in jobs_of(w)]

    result, reply = snooze(w, words)

    assert result.refused is False and result.outcome is LoopOutcome.REPLIED
    assert fragment in reply and "nothing was changed" in reply.lower()
    assert words not in reply  # the owner's words are not echoed back
    assert [tuple(r) for r in jobs_of(w)] == before


def test_snooze_of_an_unknown_or_foreign_task_is_the_same_plain_answer(w: World) -> None:
    w.clock.set_wall(T0)
    foreign = seed_obligation(
        w, 9, "Other owner task", day(date(2026, 11, 9)), owner=OTHER, connection=OTHER_CONN
    )

    _, unknown = snooze(w, "tomorrow 9am", oid="obl_does_not_exist")
    _, other = snooze(w, "tomorrow 9am", oid=foreign)

    assert unknown == other == "\u26a0\ufe0f No task with that ID. Send /tasks to see yours."
    assert foreign not in other


def test_a_proposed_or_finished_task_has_no_reminder_to_move(w: World) -> None:
    w.clock.set_wall(T0)
    proposed = seed_obligation(
        w, 1, "Invited", day(date(2026, 11, 9)), state=ObligationState.PROPOSED
    )
    closed = seed_obligation(w, 2, "Finished", day(date(2026, 11, 9)), state=ObligationState.CLOSED)

    _, reply_proposed = snooze(w, "tomorrow 9am", oid=proposed)
    _, reply_closed = snooze(w, "tomorrow 9am", oid=closed)

    assert "Only proposed" in reply_proposed and "/accept" in reply_proposed
    assert "not an active task" in reply_closed or "no reminder to move" in reply_closed
    assert jobs_of(w, proposed) == [] and jobs_of(w, closed) == []


def test_a_task_that_changed_between_reading_and_snoozing_is_refused_with_its_text(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w.clock.set_wall(T0)
    before = [tuple(r) for r in jobs_of(w)]
    race_a_revision(w, monkeypatch)

    result, reply = snooze(w, "tomorrow 9am")

    assert result.refused is True and reply == STALE_TASK_TEXT
    assert [tuple(r) for r in jobs_of(w)] == before


def test_a_forwarded_or_quoted_snooze_does_nothing(w: World) -> None:
    w.clock.set_wall(T0)
    before = [tuple(r) for r in jobs_of(w)]

    variants: list[dict[str, Any]] = [
        {"forwarded": True},
        {"quoted_message_id": "pm_q"},
        {"edited": True},
    ]
    for overrides in variants:
        result, reply = snooze(w, "tomorrow 9am", **overrides)
        assert result.refused is True
        assert reply == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    assert [tuple(r) for r in jobs_of(w)] == before


def test_a_snooze_from_anyone_else_or_inside_a_sentence_is_not_a_command(w: World) -> None:
    w.clock.set_wall(T0)
    before = [tuple(r) for r in jobs_of(w)]
    loop = make_loop(w)

    loop.process(msg(f"/snooze {w.obligation_id} tomorrow 9am", sender_handle="+00 000 000 999"))
    loop.process(msg(f"please /snooze {w.obligation_id} tomorrow 9am"))
    loop.process(msg(f"/snooze {w.obligation_id} tomorrow 9am\n/done {w.obligation_id}"))

    assert [tuple(r) for r in jobs_of(w)] == before
    (state,) = rows(
        w.store, "SELECT state FROM obligations WHERE obligation_id = ?", w.obligation_id
    )
    assert state[0] == "active"


def test_a_snooze_delivered_twice_moves_the_reminder_once(w: World) -> None:
    w.clock.set_wall(T0)
    loop = make_loop(w)
    same = msg(f"/snooze {w.obligation_id} tomorrow 9am", provider_message_id="pm_snooze_1")

    assert loop.process(same).outcome is LoopOutcome.REPLIED
    assert loop.process(same).outcome is LoopOutcome.DUPLICATE
    assert len(pending(w)) == 1 and len(w.channel.log) == 1


def test_the_same_phrase_sent_twice_still_leaves_one_pending_reminder(w: World) -> None:
    w.clock.set_wall(T0)

    snooze(w, "tomorrow 9am")
    snooze(w, "tomorrow 9am")

    assert len(pending(w)) == 1
    assert [r["state"] for r in jobs_of(w)].count("cancelled") == 2


# =============================================================================================
# Security review of D11.3b (28 October): fixes 1, 3, 4, 5, 6, 7, 8 and 9
# =============================================================================================


# --- 1. a reminder is never sent twice after a crash --------------------------------------------


@contextlib.contextmanager
def jobs_never_completed(w: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The process dies after the sends of a pass and before any job is completed: the notices
    are settled, the jobs stay leased."""
    with monkeypatch.context() as patch:
        patch.setattr(type(w.store.jobs), "complete", lambda self, *args, **kwargs: None)
        yield


def sent_texts(w: World) -> list[str]:
    return [record.text for record in w.channel.log]


def test_three_sent_singles_are_not_listed_again_when_two_more_fall_due(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_due(w, 2, run_at=DUE)  # three in all: sent one by one
    with jobs_never_completed(w, monkeypatch):
        assert deliver(w) == ReminderReport(delivered=3)
    assert len(w.channel.log) == 3

    add_due(w, 2, run_at=DUE, base=300)  # two more fall due; five jobs are now leasable
    w.clock.advance(timedelta(minutes=6))  # the dead worker's leases run out
    report = deliver(w)

    assert report == ReminderReport(delivered=2, already_handled=3)
    texts = sent_texts(w)
    assert len(texts) == 5 and not any("came due together" in text for text in texts)
    titles = [f"Secret title {MARKER} {n}" for n in (100, 101, 300, 301)]
    for title in titles:
        assert sum(title in text for text in texts) == 1
    assert sum("Travel home" in text for text in texts) == 1
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5
    assert count(w.store, "actions") == 5


def test_a_later_digest_lists_only_the_reminders_that_were_not_sent(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = add_due(w, 2, run_at=DUE)
    with jobs_never_completed(w, monkeypatch):
        assert deliver(w) == ReminderReport(delivered=3)
    new = add_due(w, 4, run_at=DUE, base=300)
    w.clock.advance(timedelta(minutes=6))

    report = deliver(w)

    assert report == ReminderReport(delivered=4, already_handled=3, digests=1)
    digest = last_reply(w)
    assert digest.startswith("\u23f0 4 reminders came due together")
    assert all(task_handle(oid) in digest for oid in new)
    assert not any(task_handle(oid) in digest for oid in (*old, str(w.obligation_id)))
    assert len(w.channel.log) == 4  # three singles, one digest


def test_an_unknown_single_is_never_listed_in_a_digest_or_sent_again(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w.channel.timeout_next()  # the world's own reminder: no answer, outcome unknown
    with jobs_never_completed(w, monkeypatch):
        assert deliver(w) == ReminderReport(unknown=1)
    assert w.channel.log == []
    new = add_due(w, 4, run_at=DUE, base=400)
    w.clock.advance(timedelta(minutes=6))

    report = deliver(w)

    assert report == ReminderReport(unknown=1, delivered=4, digests=1)
    assert len(w.channel.log) == 1  # the digest of the four; the unknown one was not resent
    assert all(task_handle(oid) in last_reply(w) for oid in new)
    assert task_handle(w.obligation_id) not in last_reply(w)
    assert rows(w.store, "SELECT state FROM actions ORDER BY rowid")[0][0] == "unknown"
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5


def test_a_digest_that_went_out_before_a_crash_is_not_repeated_when_the_set_grows(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_due(w, 3, run_at=DUE)  # four: one digest
    with jobs_never_completed(w, monkeypatch):
        assert deliver(w) == ReminderReport(delivered=4, digests=1)
    first = len(w.channel.log)
    (extra,) = add_due(w, 1, run_at=DUE, base=500)
    w.clock.advance(timedelta(minutes=6))

    report = deliver(w)

    assert report == ReminderReport(already_handled=4, delivered=1)
    assert len(w.channel.log) == first + 1  # only the new reminder, on its own
    assert "came due together" not in last_reply(w) and "Secret title" in last_reply(w)
    assert extra not in sent_texts(w)[0]  # and the first digest never held it
    assert reminder_states(w) == [JobState.SUCCEEDED] * 5


def test_a_digest_that_was_refused_is_rebuilt_with_the_new_member_and_sent_once(
    w: World,
) -> None:
    add_due(w, 3, run_at=DUE)
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=4)
    (extra,) = add_due(w, 1, run_at=DUE, base=500)
    w.clock.advance(timedelta(minutes=6))

    report = deliver(w)

    assert report == ReminderReport(delivered=5, digests=1)
    assert len(w.channel.log) == 1 and task_handle(extra) in last_reply(w)
    assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1


# --- 3. a digest does not outlive the sources it came from ---------------------------------------


def cite(w: World, oids: list[str], event: int) -> None:
    """Make these tasks rest on source event `event` alone."""
    refs = json.dumps([json.loads(_evidence(event).model_dump_json())])
    with w.store.writer.transaction() as conn:
        for oid in oids:
            conn.execute(
                "UPDATE obligations SET evidence_json = ? WHERE obligation_id = ?", (refs, oid)
            )


def erase(w: World, event: int) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE owner_id = ? AND event_id = ?",
            (OWNER, f"evt_{event}"),
        )


def digest_rows(w: World) -> list[sqlite3.Row]:
    return rows(
        w.store,
        "SELECT state, redacted, payload_json, preview, evidence_json FROM actions"
        " WHERE json_extract(payload_json, '$.arguments.template') = 'reminder_digest'"
        " OR (redacted = 1 AND obligation_id IS NULL AND capability = 'notify_owner')"
        " ORDER BY rowid",
    )


def test_a_settled_digest_keeps_no_copy_of_its_text(w: World) -> None:
    ids = add_due(w, 3, run_at=DUE)
    w.clock.advance(timedelta(hours=1))
    assert deliver(w) == ReminderReport(delivered=4, late=4, digests=1)

    (stored,) = digest_rows(w)

    assert stored["state"] == "confirmed" and stored["redacted"] == 1
    assert stored["payload_json"] is None and stored["preview"] is None
    assert not any(oid in str(tuple(stored)) for oid in ids)
    assert deliver(w) == ReminderReport()  # and the redacted row still stops a second send
    assert len(w.channel.log) == 1


def test_a_pending_digest_cites_its_members_sources(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = add_due(w, 3, run_at=DUE)
    cite(w, ids[:2], 2)
    cite(w, ids[2:], 3)
    from pa.actions.outbox import Outbox

    class Died(BaseException):
        pass

    def die(*args: Any, **kwargs: Any) -> Any:
        raise Died

    monkeypatch.setattr(Outbox, "dispatch", die)
    with pytest.raises(Died):
        deliver(w)

    (pending,) = digest_rows(w)
    cited = {ref["source_event_id"] for ref in json.loads(pending["evidence_json"])}
    assert pending["state"] == "ready" and cited == {"evt_1", "evt_2", "evt_3"}


def test_erasing_a_members_source_cancels_a_pending_digest_and_strips_it(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = add_due(w, 3, run_at=DUE)
    cite(w, ids[:1], 2)
    from pa.actions.outbox import Outbox

    class Died(BaseException):
        pass

    def die(*args: Any, **kwargs: Any) -> Any:
        raise Died

    with monkeypatch.context() as patch:
        patch.setattr(Outbox, "dispatch", die)
        with pytest.raises(Died):
            deliver(w)
    assert digest_rows(w)[0]["state"] == "ready"

    erase(w, 2)

    (gone,) = digest_rows(w)
    assert gone["state"] == "cancelled" and gone["redacted"] == 1
    assert gone["payload_json"] is None and gone["preview"] is None


def test_erasing_a_source_strips_a_refused_digest_and_the_next_one_leaves_that_task_out(
    w: World,
) -> None:
    ids = add_due(w, 5, run_at=DUE)  # six in all
    cite(w, ids[:2], 2)
    cite(w, ids[2:], 3)
    w.channel.refuse_next()
    assert deliver(w) == ReminderReport(known_not_sent=6)

    erase(w, 2)

    (stripped,) = digest_rows(w)
    assert stripped["state"] == "known_not_sent" and stripped["redacted"] == 1
    assert stripped["payload_json"] is None
    w.clock.advance(timedelta(minutes=6))
    report = deliver(w)

    assert report == ReminderReport(suppressed_stale=2, delivered=4, digests=1)
    assert all(task_handle(oid) in last_reply(w) for oid in ids[2:])
    assert not any(task_handle(oid) in last_reply(w) for oid in ids[:2])
    assert reminder_states(w) == [JobState.SUCCEEDED] * 6


# --- 5. a request too long to show is said to be, with when it expires ----------------------


def approval_request(preview: str) -> str:
    return render_approval_request(
        action_id=ActionId("act_clip"),
        payload_hash="sha256:" + "a" * 64,
        nonce="n" * 16,
        preview=preview,
        expires_at=datetime(2026, 10, 25, 7, 10, tzinfo=UTC),
    ).text


def test_a_clipped_approval_request_says_so_and_offers_no_approve_line(w: World) -> None:
    long = approval_request("\n".join(f"Detail line {n} " + "p" * 60 for n in range(40)))
    assert len(long) > MAX_REPLY_CHARS

    outcome = deliver_owner_answer(
        w.ctx,
        w.store,
        w.channel,
        w.clock,
        provider_message_id="pm_long",
        text=long,
        template=APPROVAL_TEMPLATE,
    )

    assert outcome is not None and len(w.channel.log) == 1
    sent = last_reply(w)
    assert len(sent) <= MAX_REPLY_CHARS
    assert sent.endswith(
        "This request was too long to show in full. It expires at 08:10; ask again after that."
    )
    assert "/approve" not in sent and "Approve:" not in sent and "Deny:" not in sent
    assert "more lines" in sent  # and the clip itself is marked


def test_an_approval_request_that_fits_is_sent_whole(w: World) -> None:
    short = approval_request("Move the dinner to Saturday.")

    deliver_owner_answer(
        w.ctx,
        w.store,
        w.channel,
        w.clock,
        provider_message_id="pm_short",
        text=short,
        template=APPROVAL_TEMPLATE,
    )

    assert last_reply(w) == short and "too long" not in short


# --- 6. minimal-replies mode keeps the footer ---------------------------------------------------


def test_minimal_replies_mode_keeps_the_footer_of_a_clipped_tasks_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_limit(monkeypatch)
    rig = build_rig(tmp_path, minimal=True)
    try:
        many_tasks(rig.w)

        text = telegram_says(rig, 1, "/tasks")

        assert text.splitlines()[-1].endswith("more lines, send /tasks")
        assert text.startswith("Open tasks \u00b7 13") and "Synthetic long task" not in text
        assert count(rig.w.store, "action_receipts") == 1
    finally:
        rig.client.close()
        rig.w.store.close()


# --- 7. a snooze outlives a revision of its task -------------------------------------------------


def revise(w: World, at: datetime) -> int:
    """A second window links to the task: the real service makes revision 2 and re-derives."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_rev', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_rev",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.TRAVEL,
            state=ObligationState.ACTIVE,
            tentative=True,
            title="Travel home for Christmas",
            due=TimeWindow(label="Natal", uncertain=True),
            when_key=normalise_when("natal"),
            evidence=(_evidence(1), _evidence(2)),
            requested_at=at,
        ),
    )
    assert result.revision == 2
    return result.revision


def test_a_snooze_survives_a_new_revision_of_its_task(w: World) -> None:
    w.clock.set_wall(T0)
    snooze(w, "2026-11-03 14:00")
    revise(w, T0 + timedelta(hours=1))

    current = [r for r in jobs_of(w) if r["state"] == "pending"]
    assert [datetime.fromisoformat(r["run_at"]) for r in current] == [
        datetime(2026, 11, 3, 13, 0, tzinfo=UTC)
    ]  # the default reminder of revision 2 would have come first, so it was cancelled
    (carried,) = current
    revision = rows(
        w.store, "SELECT obligation_revision FROM jobs WHERE job_id = ?", carried["job_id"]
    )
    assert revision[0][0] == 2 and carried["dedupe_key"].startswith(f"snooze:{w.obligation_id}:")

    w.clock.set_wall(DUE + timedelta(hours=1))
    assert deliver(w) == ReminderReport()  # nothing before the snooze
    w.clock.set_wall(datetime(2026, 11, 3, 13, 0, tzinfo=UTC))
    assert deliver(w).delivered == 1
    assert deliver(w) == ReminderReport()


def test_a_new_snooze_after_a_revision_supersedes_the_carried_one(w: World) -> None:
    w.clock.set_wall(T0)
    snooze(w, "2026-11-03 14:00")
    revise(w, T0 + timedelta(hours=1))

    snooze(w, "2026-11-05 14:00")

    states = [(r["state"], r["run_at"][:10]) for r in jobs_of(w) if "snooze" in r["dedupe_key"]]
    assert [s for s in states if s[0] == "pending"] == [("pending", "2026-11-05")]


def test_a_snooze_that_has_already_passed_is_not_carried(w: World) -> None:
    w.clock.set_wall(T0)
    snooze(w, "in 30m")
    revise(w, T0 + timedelta(hours=2))  # the snoozed time (T0 + 30 minutes) is behind us

    pending_now = [r for r in jobs_of(w) if r["state"] == "pending"]
    assert [r["dedupe_key"].startswith("snooze:") for r in pending_now] == [False]


def test_a_single_reminder_has_no_hint_line_because_it_has_buttons(w: World) -> None:
    deliver(w)

    text = last_reply(w)
    assert text.startswith("\u23f0 ") and "/done" not in text  # the buttons are the hint


def test_minimal_replies_mode_does_not_touch_a_reminder(
    tmp_path: Path,
) -> None:
    """Minimal mode reduces replies to commands only (`owner_reply`). A reminder is a different
    template, so it goes out as built."""
    rig = build_rig(tmp_path, minimal=True)
    try:
        report = deliver_due_reminders(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock, "w1")

        assert report.delivered == 1
        text = str(rig.fake.sent[-1]["text"])
        assert "/done" not in text and text.startswith("\u23f0")
    finally:
        rig.client.close()
        rig.w.store.close()
