"""D6 acceptance 8: due reminders reach the fake owner channel exactly once, and a reminder
that went stale before it was due is suppressed. Real reminder jobs come from the obligation
service; the owner channel is the in-memory fake."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.notifications import (
    MAX_ATTEMPTS,
    ReminderReport,
    deliver_due_reminders,
    notify_owner_payload,
)
from pa.channel.previews import render_reminder_text
from pa.core.models import Job, JobKind, JobState
from tests.integration.d6_support import (
    CONTROL_CHAT,
    DUE,
    OTHER,
    OWNER,
    World,
    build_world,
    bump_revision,
    cancel_obligation,
    count,
    ctx,
    rows,
)

EXPECTED_TEXT = 'Possible task — dates unclear: Travel home for Christmas (source wording: "Natal")'


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def deliver(w: World) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")


def reminder_job(w: World) -> Job:
    (job,) = (j for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER)
    return job


def test_a_due_reminder_is_sent_once_with_a_receipt_and_a_sent_message_id(w: World) -> None:
    assert reminder_job(w).run_at == DUE and reminder_job(w).state is JobState.PENDING

    report = deliver(w)

    assert report == ReminderReport(delivered=1)
    assert [r.text for r in w.channel.log] == [EXPECTED_TEXT]
    assert reminder_job(w).state is JobState.SUCCEEDED
    (action,) = rows(w.store, "SELECT * FROM actions")
    assert action["state"] == "confirmed" and action["capability"] == "notify_owner"
    assert (action["obligation_id"], action["obligation_revision"]) == (w.obligation_id, 1)
    (receipt,) = rows(w.store, "SELECT * FROM action_receipts")
    assert (receipt["phase"], receipt["origin"]) == ("accepted", "action_caused")
    (sent,) = rows(w.store, "SELECT * FROM sent_messages")
    assert (sent["connection_id"], sent["chat_id"], sent["provider_message_id"]) == (
        w.channel.connection_id,
        CONTROL_CHAT,
        "fake_msg_1",
    )
    # Delivering a reminder neither closes nor touches the obligation.
    (obligation,) = rows(w.store, "SELECT state, revision, receipt_id FROM obligations")
    assert tuple(obligation) == ("active", 1, None)


def test_running_the_delivery_again_sends_nothing_more(w: World) -> None:
    deliver(w)
    for _ in range(2):
        w.clock.advance(timedelta(hours=1))
        assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == 1
    assert count(w.store, "actions") == 1 and count(w.store, "sent_messages") == 1


def test_a_reminder_that_is_not_yet_due_is_left_alone(w: World) -> None:
    w.clock.set_wall(DUE - timedelta(hours=1))
    assert deliver(w) == ReminderReport()
    assert w.channel.log == [] and count(w.store, "actions") == 0
    assert reminder_job(w).state is JobState.PENDING


def test_a_reminder_cancelled_with_its_obligation_before_it_is_due_sends_nothing(
    w: World,
) -> None:
    cancel_obligation(w)  # the service also cancels the pending reminder job

    assert deliver(w) == ReminderReport()
    assert w.channel.log == [] and count(w.store, "actions") == 0
    assert reminder_job(w).state is JobState.CANCELLED


def test_a_leased_reminder_whose_obligation_was_cancelled_meanwhile_is_suppressed(
    w: World,
) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'cancelled'")  # job left in place
    report = deliver(w)
    assert report == ReminderReport(suppressed_stale=1)
    assert w.channel.log == [] and count(w.store, "actions") == 0
    assert reminder_job(w).state is JobState.SUCCEEDED


def test_a_reminder_for_a_revision_that_has_moved_on_is_suppressed(w: World) -> None:
    bump_revision(w)  # the obligation is at revision 2; the job was derived for revision 1
    assert deliver(w) == ReminderReport(suppressed_stale=1)
    assert w.channel.log == [] and count(w.store, "actions") == 0
    assert count(w.store, "dispatch_attempts") == 0


def test_another_owners_worker_never_leases_these_reminders(w: World) -> None:
    other_report = deliver_due_reminders(ctx(OTHER), w.store, w.channel, w.clock, "worker_2")
    assert other_report == ReminderReport()
    assert reminder_job(w).state is JobState.PENDING
    assert deliver(w) == ReminderReport(delivered=1)


def test_a_crash_between_propose_and_dispatch_resumes_without_a_second_notice(w: World) -> None:
    job = w.store.jobs.lease_next(
        w.ctx, "worker_1", w.clock.now(), timedelta(minutes=5), kinds={JobKind.OBLIGATION_REMINDER}
    )
    assert job is not None
    obligation = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert obligation is not None
    proposed = w.actions.propose(
        w.ctx,
        notify_owner_payload(
            OWNER,
            target=CONTROL_CHAT,
            text=render_reminder_text(obligation),
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        ),
        intent_key=f"reminder:{job.dedupe_key}",
        now=w.clock.now(),
    )
    assert proposed.state.value == "ready"  # ... and the process dies here

    w.clock.advance(timedelta(minutes=6))  # the lease expires; the job is leased again
    report = deliver(w)

    assert report == ReminderReport(delivered=1)
    assert count(w.store, "actions") == 1  # linked to the proposal made before the crash
    assert rows(w.store, "SELECT action_id FROM actions")[0][0] == proposed.proposal.action_id
    assert len(w.channel.log) == 1


@pytest.mark.parametrize("failure", ["timeout_next", "crash_after_accept_next"])
def test_an_unknown_notice_is_reported_and_never_sent_again(w: World, failure: str) -> None:
    getattr(w.channel, failure)()

    assert deliver(w) == ReminderReport(unknown=1)
    sent_once = len(w.channel.log)
    assert reminder_job(w).state is JobState.SUCCEEDED

    for _ in range(2):
        w.clock.advance(timedelta(hours=2))
        assert deliver(w) == ReminderReport()
    assert len(w.channel.log) == sent_once  # 0 after a timeout, 1 after a lost answer
    assert rows(w.store, "SELECT state FROM actions")[0][0] == "unknown"


def test_a_provably_unsent_notice_is_retried_by_the_gateway_on_the_next_lease(w: World) -> None:
    w.channel.refuse_next()

    assert deliver(w) == ReminderReport(known_not_sent=1)
    assert w.channel.log == []
    assert reminder_job(w).state is JobState.LEASED  # nothing completes it yet

    w.clock.advance(timedelta(minutes=6))
    assert deliver(w) == ReminderReport(delivered=1)
    assert len(w.channel.log) == 1
    assert count(w.store, "actions") == 1 and count(w.store, "dispatch_attempts") == 2
    assert reminder_job(w).state is JobState.SUCCEEDED


def test_the_gateway_gives_up_after_the_attempt_limit(w: World) -> None:
    reports = []
    for _ in range(MAX_ATTEMPTS):
        w.channel.refuse_next()
        reports.append(deliver(w))
        w.clock.advance(timedelta(minutes=6))

    assert reports[:-1] == [ReminderReport(known_not_sent=1)] * (MAX_ATTEMPTS - 1)
    assert reports[-1] == ReminderReport(failed=1)
    assert w.channel.log == []
    assert reminder_job(w).state is JobState.FAILED
    assert count(w.store, "dispatch_attempts") == MAX_ATTEMPTS
    assert deliver(w) == ReminderReport()  # and it does not start over
