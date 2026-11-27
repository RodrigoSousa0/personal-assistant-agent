"""TV2-a (AD-37 section 2, acceptance 9): a task that waits for someone else delivers only its
follow-up and the owner's own `/remind` jobs. Any other reminder of it, for its revision or an
older one, is suppressed. The follow-up notice asks whether the task is still waiting and names
`/resume` and `/done`; nothing changes state by itself. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.channel.notifications import ReminderReport, deliver_due_reminders
from pa.channel.owner_text import task_handle
from pa.core.ids import JobId
from pa.core.models import Job, JobKind, JobState, ObligationState
from pa.db.jobs import JobRepository
from pa.obligations.reminders import add_reminder
from tests.integration.d6_support import T0, World, build_world, rows
from tests.integration.test_task_edits_service import OWNER_CTX


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(T0)
    yield world
    world.store.close()


def deliver(w: World) -> ReminderReport:
    return deliver_due_reminders(w.ctx, w.store, w.channel, w.clock, "worker_1")


def leftover(w: World, name: str, revision: int) -> None:
    """A normal reminder job (the kind a derived reminder or a snooze is) at `revision`."""
    with w.store.writer.transaction() as conn:
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId(f"job_{name}"),
                owner_id=w.ctx.owner_id,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key=f"leftover:{name}",
                run_at=T0 + timedelta(minutes=1),
                state=JobState.PENDING,
                obligation_id=w.obligation_id,
                obligation_revision=revision,
                created_at=T0,
            ),
        )


def states(w: World) -> dict[str, str]:
    found = rows(w.store, "SELECT dedupe_key, state FROM jobs WHERE kind = 'obligation_reminder'")
    return {r["dedupe_key"].split(":")[0]: r["state"] for r in found}


def test_a_waiting_task_delivers_its_follow_up_and_remind_job_and_nothing_else(w: World) -> None:
    waiting = w.obligations.wait_external(
        OWNER_CTX, w.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    add_reminder(
        w.store,
        OWNER_CTX,
        w.obligation_id,
        expected_revision=waiting.revision,
        run_at=T0 + timedelta(hours=2),
        receipt_key="own",
        now=T0,
    )
    leftover(w, "same_revision", waiting.revision)  # a normal reminder that was left behind
    leftover(w, "older_revision", 1)
    w.clock.set_wall(T0 + timedelta(days=4))

    report = deliver(w)

    assert report.delivered == 2 and report.suppressed_stale == 2
    texts = [m.text for m in w.channel.log]
    follow = next(t for t in texts if "Still waiting?" in t)
    handle = task_handle(w.obligation_id)
    assert f"/resume {handle}" in follow and f"/done {handle}" in follow
    assert states(w)["leftover"] == "succeeded"  # closed as suppressed, never delivered
    assert len(texts) == 2  # the follow-up and the /remind reminder, not the leftovers
    # Nothing changed state by itself.
    task = w.obligations.get_obligation(OWNER_CTX, w.obligation_id)
    assert task is not None
    assert (task.state, task.revision) == (ObligationState.WAITING_EXTERNAL, waiting.revision)


def test_a_remind_job_of_a_revision_the_task_left_is_not_delivered(w: World) -> None:
    waiting = w.obligations.wait_external(
        OWNER_CTX, w.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    add_reminder(
        w.store,
        OWNER_CTX,
        w.obligation_id,
        expected_revision=waiting.revision,
        run_at=T0 + timedelta(hours=2),
        receipt_key="own",
        now=T0,
    )
    # The task moves on without carrying the job (a state that carries nothing): the job names a
    # revision the task is no longer at.
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET revision = revision + 1 WHERE obligation_id = ?",
            (w.obligation_id,),
        )
    w.clock.set_wall(T0 + timedelta(days=4))

    report = deliver(w)

    assert report.delivered == 0 and report.suppressed_stale == 2
    assert w.channel.log == []


def test_a_follow_up_whose_task_is_active_again_is_not_delivered(w: World) -> None:
    waiting = w.obligations.wait_external(
        OWNER_CTX, w.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    w.obligations.resume(OWNER_CTX, w.obligation_id, expected_revision=waiting.revision, now=T0)
    w.clock.set_wall(T0 + timedelta(days=4))

    report = deliver(w)

    assert not any("Still waiting?" in m.text for m in w.channel.log)
    assert report.delivered == 1  # the normal reminder of the new revision, as for any active task


def test_a_normal_reminder_of_an_active_task_is_unchanged(w: World) -> None:
    w.clock.set_wall(T0 + timedelta(days=2))
    report = deliver(w)
    assert (report.delivered, report.suppressed_stale) == (1, 0)


def waiting_tasks(w: World, count: int) -> None:
    from tests.integration.test_task_edits_service import add_task

    for _ in range(count):
        task = add_task(w)
        w.obligations.wait_external(
            OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
        )


def test_a_follow_up_among_many_due_reminders_keeps_its_wording_and_is_not_in_the_digest(
    w: World,
) -> None:
    from tests.integration.test_task_edits_service import add_task

    waiting_tasks(w, 1)
    for _ in range(4):  # four normal reminders: enough for a digest
        add_task(w)
    w.clock.set_wall(T0 + timedelta(days=4))

    report = deliver(w)

    assert report.digests == 1
    follow = [m.text for m in w.channel.log if "Still waiting?" in m.text]
    assert len(follow) == 1 and "/resume #" in follow[0] and "/done #" in follow[0]
    digest = next(m.text for m in w.channel.log if "Still waiting?" not in m.text)
    assert "Still waiting?" not in digest


def test_follow_ups_alone_are_each_sent_on_their_own_even_past_the_digest_size(
    w: World,
) -> None:
    waiting_tasks(w, 4)
    w.clock.set_wall(T0 + timedelta(days=4))

    report = deliver(w)

    # the world's own task adds one normal reminder: five in all, none of them a digest
    assert report.digests == 0 and report.delivered == 5
    assert sum("Still waiting?" in m.text for m in w.channel.log) == 4
