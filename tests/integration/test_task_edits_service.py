"""TV2-a (AD-37 sections 1 and 2): the owner's edits of a task and its steps, at the service level.

Kind templates seeded whenever a new revision leaves a task active, the steps service (a
compare-and-set on the step's own revision, no obligation revision, no F4 cascade), the four owner
edits (`reschedule`, `rename`, `wait_external`, `resume`) with their reminders, the one-shot
`/remind` job and the owner-engaged rule. Synthetic data only; the world is the D6 one.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import EventId, ObligationId
from pa.core.models import (
    ERASED_STEP_LABEL,
    EvidenceRef,
    LinkIntent,
    Obligation,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RuntimeMode,
    StepKind,
    StepOrigin,
    StepState,
    TimeWindow,
    TrustedChannel,
    issue_trusted_context,
    normalise_when,
    step_progress,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligation_steps import StepRepository
from pa.db.retention import erase_event_body
from pa.memory.conversation import ConversationLog
from pa.obligations.reminders import (
    MAX_PENDING_REMINDS,
    add_reminder,
    snooze_reminder,
)
from pa.obligations.steps import StepService
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    FAMILY,
    OTHER,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,  # pyright: ignore[reportPrivateUsage]
    approve,
    build_world,
    count,
    propose_move,
    rows,
)

OWNER_CTX = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
WORKER_CTX = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
OTHER_CTX = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
FRIDAY = TimeWindow(start_day=date(2026, 10, 30), zone="Europe/Brussels", uncertain=False)
LATER_DUE = TimeWindow(
    start=datetime(2026, 11, 20, 9, 0, tzinfo=UTC), zone="Europe/Brussels", uncertain=False
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.clock.set_wall(T0)
    yield world
    world.store.close()


_n = iter(range(100, 10_000))


def add_task(
    w: World,
    kind: ObligationKind = ObligationKind.OTHER,
    state: ObligationState = ObligationState.ACTIVE,
    due: TimeWindow | None = None,
    evidence: int = 2,
    when: str | None = None,
) -> Obligation:
    """A task made through the service (so the template runs), in its own window."""
    n = next(_n)
    window = f"win_t{n}"
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window, OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    return link(
        w,
        window,
        kind=kind,
        state=state,
        due=due or TimeWindow(label="someday", uncertain=True),
        evidence=evidence,
        when=when or f"key {n}",
    )


def link(
    w: World,
    window: str,
    *,
    kind: ObligationKind = ObligationKind.OTHER,
    state: ObligationState = ObligationState.ACTIVE,
    due: TimeWindow | None = None,
    evidence: int = 2,
    when: str = "key",
    at: datetime = T0,
) -> Obligation:
    result = w.obligations.create_or_link(
        OWNER_CTX,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id=window,
            intent=LinkIntent.UPSERT,
            kind=kind,
            state=state,
            tentative=False,
            title="Synthetic task",
            due=due or TimeWindow(label="someday", uncertain=True),
            when_key=normalise_when(when),
            evidence=(_evidence(evidence),),
            requested_at=at,
        ),
    )
    assert result.obligation_id is not None
    found = w.obligations.get_obligation(OWNER_CTX, result.obligation_id)
    assert found is not None
    return found


def reload(w: World, task: Obligation) -> Obligation:
    found = w.obligations.get_obligation(OWNER_CTX, task.obligation_id)
    assert found is not None
    return found


def steps_of(w: World, task: Obligation | ObligationId) -> list[tuple[StepKind, StepState]]:
    oid = task.obligation_id if isinstance(task, Obligation) else task
    return [(s.kind, s.state) for s in StepService(w.store).steps(OWNER_CTX, oid)]


def reminder_jobs(w: World, task: Obligation, state: str = "pending") -> list[Any]:
    return rows(
        w.store,
        "SELECT dedupe_key, run_at, state, obligation_revision FROM jobs"
        " WHERE obligation_id = ? AND kind = 'obligation_reminder' AND state = ?"
        " ORDER BY run_at, dedupe_key",
        task.obligation_id,
        state,
    )


def category(raised: pytest.ExceptionInfo[PaError]) -> ErrorCategory:
    return raised.value.category


TRAVEL = [
    StepKind.CHECK_CALENDAR,
    StepKind.RESEARCH,
    StepKind.DECIDE,
    StepKind.BOOK,
    StepKind.CONFIRM,
]


# --- 1. templates ---------------------------------------------------------------------------


def test_accepting_a_proposed_travel_task_seeds_the_five_template_steps_in_order(
    w: World,
) -> None:
    proposed = add_task(w, ObligationKind.TRAVEL, ObligationState.PROPOSED)
    assert steps_of(w, proposed) == []  # a proposed task has no steps

    accepted = w.obligations.decide_proposed(
        OWNER_CTX, proposed.obligation_id, accept=True, expected_revision=1, now=T0
    )

    assert steps_of(w, accepted) == [(kind, StepState.TODO) for kind in TRAVEL]
    found = StepService(w.store).steps(OWNER_CTX, accepted.obligation_id)
    assert [s.ordinal for s in found] == [1, 2, 3, 4, 5]
    assert {s.origin for s in found} == {StepOrigin.TEMPLATE}
    assert {s.due_offset_days for s in found} == {None}  # a guessed date is worse than none


def test_a_bill_gets_pay_and_confirm_and_an_owner_task_gets_none(w: World) -> None:
    bill = add_task(w, ObligationKind.BILL)
    assert [k for k, _ in steps_of(w, bill)] == [StepKind.PAY, StepKind.CONFIRM]
    deadline = add_task(w, ObligationKind.DEADLINE)
    assert [k for k, _ in steps_of(w, deadline)] == [StepKind.SUBMIT, StepKind.CONFIRM]
    meeting = add_task(w, ObligationKind.MEETING)
    assert [k for k, _ in steps_of(w, meeting)] == [StepKind.CHECK_CALENDAR, StepKind.REPLY]
    other = add_task(w, ObligationKind.OTHER)
    assert steps_of(w, other) == []
    own = w.obligations.create_owner_authored(
        OWNER_CTX,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        message_id="pm_own_1",
        title="Call the dentist",
        due=FRIDAY,
        at=T0,
        now=T0,
    )
    assert steps_of(w, own.obligation) == []


def test_a_link_that_keeps_the_task_active_seeds_again_and_adds_nothing(w: World) -> None:
    travel = add_task(w, ObligationKind.TRAVEL, when="christmas")
    before = steps_of(w, travel)
    # Linking in a new window: the creation key is the same, so it is a link, not a new task.
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_t_link', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    again = link(w, "win_t_link", kind=ObligationKind.TRAVEL, evidence=3, when="christmas")
    assert again.obligation_id == travel.obligation_id and again.revision == travel.revision + 1
    assert steps_of(w, again) == before  # one step per kind: nothing was added


def test_an_active_task_made_without_steps_gains_them_at_its_next_revision(w: World) -> None:
    """Existing tasks: no backfill. A task active before the slice has none until it changes."""
    travel = add_task(w, ObligationKind.TRAVEL)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "DELETE FROM obligation_steps WHERE obligation_id = ?", (travel.obligation_id,)
        )
    assert steps_of(w, travel) == []
    # Owner steps work on it while it has none.
    added = StepService(w.store).add(OWNER_CTX, travel.obligation_id, "Pack the bags", now=T0)
    assert added.ordinal == 1
    renamed = w.obligations.rename(
        OWNER_CTX,
        travel.obligation_id,
        title="A new title",
        expected_revision=travel.revision,
        now=T0 + timedelta(minutes=1),
    )
    kinds = [kind for kind, _ in steps_of(w, renamed)]
    assert kinds == [StepKind.CUSTOM, *TRAVEL]


# --- 2. steps: one step's state, no obligation revision -------------------------------------


def test_marking_a_step_moves_that_step_only_and_never_the_task_or_its_approvals(
    w: World,
) -> None:
    task = reload(w, _world_task(w))
    assert [k for k, _ in steps_of(w, task)] == TRAVEL
    proposed = propose_move(w)
    events_before = count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id)

    steps = StepService(w.store)
    first = steps.mark(OWNER_CTX, task.obligation_id, 2, StepState.DONE, now=T0)
    second = steps.mark(OWNER_CTX, task.obligation_id, 3, StepState.SKIPPED, now=T0)

    assert (first.step.state, first.changed) == (StepState.DONE, True)
    assert (second.step.state, second.changed) == (StepState.SKIPPED, True)
    assert reload(w, task).revision == task.revision  # no F4 cascade
    assert count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id) == (
        events_before
    )
    found = steps.steps(OWNER_CTX, task.obligation_id)
    assert step_progress(found) == (1, 4)
    assert [s.revision for s in found] == [1, 2, 2, 1, 1]
    # The approval that was waiting for this task can still be approved.
    receipt = w.approvals.record(OWNER_CTX, approve(w, proposed), T0)
    assert receipt.action_id == proposed.proposal.action_id


def test_marking_a_step_already_in_that_state_is_a_no_op_reply(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    steps.mark(OWNER_CTX, task.obligation_id, 2, StepState.DONE, now=T0)
    again = steps.mark(OWNER_CTX, task.obligation_id, 2, StepState.DONE, now=T0)
    assert again.changed is False and again.step.revision == 2


def test_an_unknown_step_number_is_invalid_input(w: World) -> None:
    task = _world_task(w)
    with pytest.raises(PaError) as raised:
        StepService(w.store).mark(OWNER_CTX, task.obligation_id, 9, StepState.DONE, now=T0)
    assert category(raised) is ErrorCategory.INVALID_INPUT


def test_a_custom_step_is_numbered_after_the_rest_and_the_limits_hold(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    added = steps.add(OWNER_CTX, task.obligation_id, "Buy a  gift", now=T0)
    assert (added.ordinal, added.kind, added.origin) == (6, StepKind.CUSTOM, StepOrigin.OWNER)
    assert added.label == "Buy a gift"  # single-spaced
    for bad in ("x" * 121, "two\nlines", "", "   ", "bell\x07"):
        with pytest.raises(PaError) as raised:
            steps.add(OWNER_CTX, task.obligation_id, bad, now=T0)
        assert category(raised) is ErrorCategory.INVALID_INPUT, bad
    steps.add(OWNER_CTX, task.obligation_id, "y" * 120, now=T0)  # the limit itself is fine
    for index in range(7, 20):
        steps.add(OWNER_CTX, task.obligation_id, f"step number {index}", now=T0)
    with pytest.raises(PaError) as full:
        steps.add(OWNER_CTX, task.obligation_id, "one too many", now=T0)  # the 21st
    assert category(full) is ErrorCategory.INVALID_INPUT
    assert len(steps.steps(OWNER_CTX, task.obligation_id)) == 20


def test_steps_of_a_closed_or_cancelled_task_are_read_not_changed(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    w.obligations.complete_by_owner(
        OWNER_CTX, task.obligation_id, expected_revision=task.revision, receipt_key="k", now=T0
    )
    assert len(steps.steps(OWNER_CTX, task.obligation_id)) == 5  # still readable
    with pytest.raises(PaError) as marked:
        steps.mark(OWNER_CTX, task.obligation_id, 1, StepState.DONE, now=T0)
    with pytest.raises(PaError) as added:
        steps.add(OWNER_CTX, task.obligation_id, "late", now=T0)
    assert category(marked) is category(added) is ErrorCategory.INVALID_INPUT


def test_a_pinned_mark_compares_the_steps_own_revision(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    step = steps.steps(OWNER_CTX, task.obligation_id)[1]
    steps.mark(OWNER_CTX, task.obligation_id, step.ordinal, StepState.SKIPPED, now=T0)
    with pytest.raises(PaError) as stale:  # the step moved since the owner was asked
        steps.mark_pinned(
            OWNER_CTX, step.step_id, expected_revision=step.revision, state=StepState.DONE, now=T0
        )
    assert category(stale) is ErrorCategory.STALE_REVISION
    assert steps.steps(OWNER_CTX, task.obligation_id)[1].state is StepState.SKIPPED


def test_a_pinned_mark_still_applies_when_only_the_task_moved(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    step = steps.steps(OWNER_CTX, task.obligation_id)[1]
    w.obligations.rename(
        OWNER_CTX, task.obligation_id, title="Moved on", expected_revision=task.revision, now=T0
    )
    done = steps.mark_pinned(
        OWNER_CTX, step.step_id, expected_revision=step.revision, state=StepState.DONE, now=T0
    )
    assert done.step.state is StepState.DONE


def test_every_service_method_refuses_a_worker_and_hides_another_owners_task(w: World) -> None:
    task = _world_task(w)
    steps = StepService(w.store)
    calls: list[Any] = [
        lambda: steps.mark(WORKER_CTX, task.obligation_id, 1, StepState.DONE, now=T0),
        lambda: steps.add(WORKER_CTX, task.obligation_id, "x", now=T0),
        lambda: w.obligations.reschedule(
            WORKER_CTX, task.obligation_id, due=FRIDAY, expected_revision=task.revision, now=T0
        ),
        lambda: w.obligations.rename(
            WORKER_CTX, task.obligation_id, title="x", expected_revision=task.revision, now=T0
        ),
        lambda: w.obligations.wait_external(
            WORKER_CTX,
            task.obligation_id,
            follow_up_at=None,
            expected_revision=task.revision,
            now=T0,
        ),
        lambda: w.obligations.resume(
            WORKER_CTX, task.obligation_id, expected_revision=task.revision, now=T0
        ),
        lambda: add_reminder(
            w.store,
            WORKER_CTX,
            task.obligation_id,
            expected_revision=task.revision,
            run_at=T0 + timedelta(days=1),
            receipt_key="k",
            now=T0,
        ),
    ]
    for call in calls:
        with pytest.raises(PaError) as raised:
            call()
        assert category(raised) is ErrorCategory.PERMISSION_DENIED
    # Another owner's task looks the same as one that does not exist.
    with pytest.raises(PaError) as foreign:
        steps.mark(OTHER_CTX, task.obligation_id, 1, StepState.DONE, now=T0)
    with pytest.raises(PaError) as missing:
        steps.mark(OWNER_CTX, "obl_missing", 1, StepState.DONE, now=T0)
    assert category(foreign) is category(missing) is ErrorCategory.INVALID_INPUT
    assert steps.steps(OTHER_CTX, task.obligation_id) == ()


def _world_task(w: World) -> Obligation:
    """The D6 world's own task: a travel task made active, so its template is seeded."""
    return reload(w, _stub(w))


def _stub(w: World) -> Obligation:
    found = w.obligations.get_obligation(OWNER_CTX, w.obligation_id)
    assert found is not None
    return found


# --- 7. rename, 5/6 reschedule ---------------------------------------------------------------


def test_reschedule_writes_the_due_a_revision_an_event_and_new_reminders(w: World) -> None:
    task = add_task(w, due=LATER_DUE)
    (old,) = reminder_jobs(w, task)

    moved = w.obligations.reschedule(
        OWNER_CTX,
        task.obligation_id,
        due=FRIDAY,
        expected_revision=task.revision,
        now=T0 + timedelta(minutes=1),
    )

    assert (moved.revision, moved.due) == (task.revision + 1, FRIDAY)
    (event,) = rows(
        w.store,
        "SELECT reason, from_state, to_state FROM obligation_events WHERE obligation_id = ?"
        " AND revision = ?",
        task.obligation_id,
        moved.revision,
    )
    assert tuple(event) == ("owner_rescheduled", "active", "active")
    assert reminder_jobs(w, task, "cancelled")[0]["dedupe_key"] == old["dedupe_key"]
    (new,) = reminder_jobs(w, task)
    assert new["obligation_revision"] == moved.revision
    # Friday 30 Oct 08:00 CET is 07:00Z, a different instant from the old due's reminder.
    assert datetime.fromisoformat(new["run_at"]) == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)


def test_reschedule_works_in_any_open_state_and_refuses_a_finished_task(w: World) -> None:
    proposed = add_task(w, state=ObligationState.PROPOSED)
    moved = w.obligations.reschedule(
        OWNER_CTX, proposed.obligation_id, due=FRIDAY, expected_revision=1, now=T0
    )
    assert moved.state is ObligationState.PROPOSED and moved.revision == 2
    task = add_task(w)
    closed = w.obligations.complete_by_owner(
        OWNER_CTX, task.obligation_id, expected_revision=1, receipt_key="k", now=T0
    )
    with pytest.raises(PaError) as raised:
        w.obligations.reschedule(
            OWNER_CTX,
            closed.obligation_id,
            due=FRIDAY,
            expected_revision=closed.revision,
            now=T0,
        )
    assert category(raised) is ErrorCategory.INVALID_INPUT


def test_rename_writes_the_title_with_its_reason_and_one_more_revision(w: World) -> None:
    task = add_task(w)
    renamed = w.obligations.rename(
        OWNER_CTX,
        task.obligation_id,
        title="Pay the electricity bill",
        expected_revision=task.revision,
        now=T0 + timedelta(minutes=1),
    )
    assert (renamed.title, renamed.revision) == ("Pay the electricity bill", task.revision + 1)
    (event,) = rows(
        w.store,
        "SELECT reason FROM obligation_events WHERE obligation_id = ? AND revision = ?",
        task.obligation_id,
        renamed.revision,
    )
    assert event["reason"] == "owner_renamed"


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, "two\nlines", "bell\x07"])
def test_a_title_the_task_cannot_hold_is_refused_and_writes_nothing(w: World, bad: str) -> None:
    task = add_task(w)
    with pytest.raises(PaError) as raised:
        w.obligations.rename(
            OWNER_CTX, task.obligation_id, title=bad, expected_revision=task.revision, now=T0
        )
    assert category(raised) is ErrorCategory.INVALID_INPUT
    assert reload(w, task).title == task.title and reload(w, task).revision == task.revision


def test_a_title_of_two_hundred_characters_is_accepted(w: World) -> None:
    task = add_task(w)
    renamed = w.obligations.rename(
        OWNER_CTX, task.obligation_id, title="t" * 200, expected_revision=task.revision, now=T0
    )
    assert len(renamed.title) == 200


def test_rename_drops_the_memory_entry_of_the_old_title(w: World) -> None:
    """Migration 026: a changed title drops the retrieval entry made from the old one."""
    task = add_task(w)
    ref = f"obligation:{task.obligation_id}"
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " event_id, connection_id, connection_generation, ordinal, span_start, span_end,"
            " header, text, content_hash, lexical_length, scan_flags, chunker_version, created_at,"
            " expires_at) VALUES ('chk_old_title', ?, 'memory', 'obligation', ?, NULL, NULL, NULL,"
            " 0, 0, 9, 'task', 'old title', ?, 3, '[]', 1, '2026-10-23T10:00:00.000000Z', NULL)",
            (OWNER, ref, content_hash("old title")),
        )
    assert count(w.store, "retrieval_chunks", "source_ref = ?", ref) == 1
    w.obligations.rename(
        OWNER_CTX, task.obligation_id, title="A better title",
        expected_revision=task.revision, now=T0,
    )  # fmt: skip
    assert count(w.store, "retrieval_chunks", "source_ref = ?", ref) == 0


def test_the_four_edits_refuse_a_revision_that_is_behind_and_write_nothing(w: World) -> None:
    task = add_task(w)
    w.obligations.rename(
        OWNER_CTX, task.obligation_id, title="First", expected_revision=task.revision, now=T0
    )
    before_events = count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id)
    behind = task.revision  # read before the rename
    calls: list[Any] = [
        lambda: w.obligations.reschedule(
            OWNER_CTX, task.obligation_id, due=FRIDAY, expected_revision=behind, now=T0
        ),
        lambda: w.obligations.rename(
            OWNER_CTX, task.obligation_id, title="Late", expected_revision=behind, now=T0
        ),
        lambda: w.obligations.wait_external(
            OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=behind, now=T0
        ),
        lambda: w.obligations.resume(
            OWNER_CTX, task.obligation_id, expected_revision=behind, now=T0
        ),
    ]
    for call in calls:
        with pytest.raises(PaError) as raised:
            call()
        assert category(raised) in {ErrorCategory.STALE_REVISION, ErrorCategory.INVALID_INPUT}
    # reschedule, rename and wait are fenced by the revision; resume of an active task is a
    # state error. Either way nothing was written.
    assert count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id) == (
        before_events
    )
    assert reload(w, task).title == "First"


def test_the_three_fenced_edits_report_stale_revision_by_name(w: World) -> None:
    task = add_task(w)
    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    behind = waiting.revision - 1
    for call in (
        lambda: w.obligations.reschedule(
            OWNER_CTX, task.obligation_id, due=FRIDAY, expected_revision=behind, now=T0
        ),
        lambda: w.obligations.rename(
            OWNER_CTX, task.obligation_id, title="Late", expected_revision=behind, now=T0
        ),
        lambda: w.obligations.resume(
            OWNER_CTX, task.obligation_id, expected_revision=behind, now=T0
        ),
    ):
        with pytest.raises(PaError) as raised:
            call()
        assert category(raised) is ErrorCategory.STALE_REVISION
    active = w.obligations.resume(
        OWNER_CTX, task.obligation_id, expected_revision=waiting.revision, now=T0
    )
    with pytest.raises(PaError) as wait_stale:
        w.obligations.wait_external(
            OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=behind, now=T0
        )
    assert category(wait_stale) is ErrorCategory.STALE_REVISION
    assert active.state is ObligationState.ACTIVE


# --- 8. wait and resume ----------------------------------------------------------------------


def snooze(w: World, task: Obligation, at: datetime, key: str = "s1") -> None:
    from pa.obligations.reminders import snooze_reminder

    snooze_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=task.revision,
        run_at=at,
        receipt_key=key,
        now=T0,
    )


def test_wait_moves_to_waiting_external_with_one_follow_up_three_days_later(w: World) -> None:
    task = add_task(w, due=LATER_DUE)
    snooze(w, task, T0 + timedelta(hours=2))
    assert len(reminder_jobs(w, task)) == 2  # the derived reminder and the snooze

    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )

    assert (waiting.state, waiting.revision) == (ObligationState.WAITING_EXTERNAL, 2)
    (event,) = rows(
        w.store,
        "SELECT reason, from_state, to_state FROM obligation_events WHERE obligation_id = ?"
        " AND revision = 2",
        task.obligation_id,
    )
    assert tuple(event) == ("owner_waiting", "active", "waiting_external")
    (follow,) = reminder_jobs(w, task)  # the derived reminder and the snooze are cancelled
    assert follow["dedupe_key"].startswith("follow_up:") and follow["obligation_revision"] == 2
    # 24 Oct 19:05 CEST plus three days is 27 Oct, 08:00 CET = 07:00Z.
    assert datetime.fromisoformat(follow["run_at"]) == datetime(2026, 10, 27, 7, 0, tzinfo=UTC)
    assert len(reminder_jobs(w, task, "cancelled")) == 2


def test_wait_until_uses_that_time_and_never_falls_after_the_dues_own_reminder(w: World) -> None:
    task = add_task(w, due=FRIDAY)  # the due's own reminder is Fri 30 Oct 08:00 CET = 07:00Z
    until = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=until, expected_revision=1, now=T0
    )
    (follow,) = reminder_jobs(w, waiting)
    assert datetime.fromisoformat(follow["run_at"]) == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)
    # An earlier time than the due's reminder stays as asked.
    other = add_task(w, due=FRIDAY)
    early = datetime(2026, 10, 26, 8, 0, tzinfo=UTC)
    w.obligations.wait_external(
        OWNER_CTX, other.obligation_id, follow_up_at=early, expected_revision=1, now=T0
    )
    (kept,) = reminder_jobs(w, other)
    assert datetime.fromisoformat(kept["run_at"]) == early


def test_wait_keeps_a_remind_job_and_resume_brings_the_normal_reminders_back(w: World) -> None:
    task = add_task(w, due=LATER_DUE)
    snooze(w, task, T0 + timedelta(hours=2))
    remind_at = T0 + timedelta(days=1)
    add_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=1,
        run_at=remind_at,
        receipt_key="r1",
        now=T0,
    )

    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    kinds = sorted(j["dedupe_key"].split(":")[0] for j in reminder_jobs(w, waiting))
    assert kinds == ["follow_up", "remind"]  # the /remind job was carried, the snooze was not
    carried = next(j for j in reminder_jobs(w, waiting) if j["dedupe_key"].startswith("remind:"))
    assert carried["obligation_revision"] == waiting.revision
    assert datetime.fromisoformat(carried["run_at"]) == remind_at

    resumed = w.obligations.resume(
        OWNER_CTX, task.obligation_id, expected_revision=waiting.revision, now=T0
    )
    assert (resumed.state, resumed.revision) == (ObligationState.ACTIVE, 3)
    (event,) = rows(
        w.store,
        "SELECT reason FROM obligation_events WHERE obligation_id = ? AND revision = 3",
        task.obligation_id,
    )
    assert event["reason"] == "owner_resumed"
    jobs = reminder_jobs(w, resumed)
    # The normal due-day reminder is derived again; the snooze cancelled by /wait stays gone; the
    # /remind job is carried once more; the follow-up is cancelled.
    kinds = sorted(j["dedupe_key"].split(":")[0] for j in jobs)
    assert kinds == ["remind", "sha256"]  # a carried /remind and the derived (hashed) one
    assert not any(j["dedupe_key"].startswith(("snooze:", "follow_up:")) for j in jobs)
    assert all(j["obligation_revision"] == 3 for j in jobs)
    mine = next(j for j in jobs if j["dedupe_key"].startswith("remind:"))
    assert datetime.fromisoformat(mine["run_at"]) == remind_at
    assert len(jobs) == 2  # the derived due-day reminder and the carried /remind job
    cancelled = reminder_jobs(w, resumed, "cancelled")
    assert any(j["dedupe_key"].startswith("follow_up:") for j in cancelled)


@pytest.mark.parametrize(
    "state", [ObligationState.PROPOSED, ObligationState.CANCELLED, ObligationState.CLOSED]
)
def test_wait_and_resume_refuse_a_task_that_is_not_theirs_to_move(
    w: World, state: ObligationState
) -> None:
    task = add_task(
        w,
        state=ObligationState.PROPOSED
        if state is ObligationState.PROPOSED
        else ObligationState.ACTIVE,
    )
    if state is ObligationState.CANCELLED:
        task = w.obligations.dismiss_open_task(
            OWNER_CTX, task.obligation_id, expected_revision=1, now=T0
        )
    if state is ObligationState.CLOSED:
        task = w.obligations.complete_by_owner(
            OWNER_CTX, task.obligation_id, expected_revision=1, receipt_key="k", now=T0
        )
    for call in (
        lambda: w.obligations.wait_external(
            OWNER_CTX,
            task.obligation_id,
            follow_up_at=None,
            expected_revision=task.revision,
            now=T0,
        ),
        lambda: w.obligations.resume(
            OWNER_CTX, task.obligation_id, expected_revision=task.revision, now=T0
        ),
    ):
        with pytest.raises(PaError) as raised:
            call()
        assert category(raised) is ErrorCategory.INVALID_INPUT


def test_a_follow_up_in_the_past_is_refused(w: World) -> None:
    task = add_task(w)
    with pytest.raises(PaError) as raised:
        w.obligations.wait_external(
            OWNER_CTX,
            task.obligation_id,
            follow_up_at=T0 - timedelta(hours=1),
            expected_revision=1,
            now=T0,
        )
    assert category(raised) is ErrorCategory.INVALID_INPUT


def test_a_waiting_task_linked_by_a_message_keeps_its_follow_up_and_remind_jobs(
    w: World,
) -> None:
    task = add_task(w, ObligationKind.TRAVEL, when="trip")
    add_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=1,
        run_at=T0 + timedelta(days=1),
        receipt_key="r9",
        now=T0,
    )
    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_wait_link', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    linked = link(w, "win_wait_link", kind=ObligationKind.TRAVEL, evidence=3, when="trip")
    assert linked.state is ObligationState.WAITING_EXTERNAL
    assert linked.revision == waiting.revision + 1
    keys = sorted(j["dedupe_key"].split(":")[0] for j in reminder_jobs(w, linked))
    assert keys == ["follow_up", "remind"]


# --- 10. /remind -----------------------------------------------------------------------------


def test_remind_adds_one_job_and_changes_nothing_else(w: World) -> None:
    task = add_task(w, due=LATER_DUE)
    events = count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id)
    pending_before = reminder_jobs(w, task)
    at = T0 + timedelta(days=1)

    result = add_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=task.revision,
        run_at=at,
        receipt_key="m1",
        now=T0,
    )

    assert result.applied is True
    assert reload(w, task).revision == task.revision
    assert count(w.store, "obligation_events", "obligation_id = ?", task.obligation_id) == events
    after = reminder_jobs(w, task)
    assert len(after) == len(pending_before) + 1  # the due-day reminder stays pending
    mine = next(j for j in after if j["dedupe_key"].startswith(f"remind:{task.obligation_id}:"))
    assert datetime.fromisoformat(mine["run_at"]) == at
    assert mine["obligation_revision"] == task.revision


def test_a_replayed_remind_message_leaves_one_job(w: World) -> None:
    task = add_task(w)
    for _ in range(2):
        add_reminder(
            w.store,
            OWNER_CTX,
            task.obligation_id,
            expected_revision=task.revision,
            run_at=T0 + timedelta(days=1),
            receipt_key="same",
            now=T0,
        )
    assert sum(j["dedupe_key"].startswith("remind:") for j in reminder_jobs(w, task)) == 1


def test_a_remind_job_survives_a_later_due_while_ahead_and_before_the_due_ends(w: World) -> None:
    task = add_task(w, due=LATER_DUE)
    ahead = T0 + timedelta(days=1)
    add_reminder(
        w.store, OWNER_CTX, task.obligation_id, expected_revision=1, run_at=ahead,
        receipt_key="a", now=T0,
    )  # fmt: skip
    far = datetime(2026, 12, 19, 8, 0, tzinfo=UTC)
    add_reminder(
        w.store, OWNER_CTX, task.obligation_id, expected_revision=1, run_at=far,
        receipt_key="b", now=T0,
    )  # fmt: skip

    moved = w.obligations.reschedule(
        OWNER_CTX, task.obligation_id, due=FRIDAY, expected_revision=1, now=T0
    )

    carried = [j for j in reminder_jobs(w, moved) if j["dedupe_key"].startswith("remind:")]
    # Ahead and before the new due ends: carried. After the new due's end: dropped.
    assert [datetime.fromisoformat(j["run_at"]) for j in carried] == [ahead]
    assert carried[0]["obligation_revision"] == moved.revision
    assert any(j["dedupe_key"].startswith("remind:") for j in reminder_jobs(w, task, "cancelled"))


def test_five_pending_remind_jobs_are_accepted_and_the_sixth_writes_nothing(w: World) -> None:
    task = add_task(w)
    assert MAX_PENDING_REMINDS == 5
    for index in range(5):
        add_reminder(
            w.store, OWNER_CTX, task.obligation_id, expected_revision=1,
            run_at=T0 + timedelta(days=index + 1), receipt_key=f"k{index}", now=T0,
        )  # fmt: skip
    jobs = count(w.store, "jobs", "obligation_id = ?", task.obligation_id)
    with pytest.raises(PaError) as sixth:
        add_reminder(
            w.store, OWNER_CTX, task.obligation_id, expected_revision=1,
            run_at=T0 + timedelta(days=9), receipt_key="k6", now=T0,
        )  # fmt: skip
    assert category(sixth) is ErrorCategory.RATE_LIMITED
    assert count(w.store, "jobs", "obligation_id = ?", task.obligation_id) == jobs
    # One that has fired no longer counts.
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE jobs SET state = 'succeeded' WHERE obligation_id = ? AND dedupe_key LIKE ?",
            (task.obligation_id, f"remind:{task.obligation_id}:%"),
        )
    add_reminder(
        w.store, OWNER_CTX, task.obligation_id, expected_revision=1,
        run_at=T0 + timedelta(days=9), receipt_key="k7", now=T0,
    )  # fmt: skip


def test_remind_works_for_an_active_or_waiting_task_and_refuses_the_rest(w: World) -> None:
    task = add_task(w)
    waiting = w.obligations.wait_external(
        OWNER_CTX, task.obligation_id, follow_up_at=None, expected_revision=1, now=T0
    )
    add_reminder(
        w.store, OWNER_CTX, task.obligation_id, expected_revision=waiting.revision,
        run_at=T0 + timedelta(days=1), receipt_key="w1", now=T0,
    )  # fmt: skip
    proposed = add_task(w, state=ObligationState.PROPOSED)
    with pytest.raises(PaError) as refused:
        add_reminder(
            w.store, OWNER_CTX, proposed.obligation_id, expected_revision=1,
            run_at=T0 + timedelta(days=1), receipt_key="p1", now=T0,
        )  # fmt: skip
    assert category(refused) is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError) as stale:
        add_reminder(
            w.store, OWNER_CTX, task.obligation_id, expected_revision=1,
            run_at=T0 + timedelta(days=1), receipt_key="w2", now=T0,
        )  # fmt: skip
    assert category(stale) is ErrorCategory.STALE_REVISION


# --- 11. owner-engaged ----------------------------------------------------------------------


def swept(w: World, task: Obligation) -> bool:
    return w.obligations.cancel_unattended(
        issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE),
        task.obligation_id,
        expected_revision=reload(w, task).revision,
        reason="expired_unanswered",
        now=T0 + timedelta(days=30),
    )


def test_a_task_with_only_todo_template_steps_and_no_other_sign_is_still_swept(w: World) -> None:
    task = add_task(w, ObligationKind.TRAVEL)
    assert steps_of(w, task) and swept(w, task) is True


def test_a_remind_job_an_owner_step_or_a_step_not_todo_protect_the_task(w: World) -> None:
    by_remind = add_task(w, ObligationKind.TRAVEL)
    add_reminder(
        w.store, OWNER_CTX, by_remind.obligation_id, expected_revision=1,
        run_at=T0 + timedelta(days=1), receipt_key="e1", now=T0,
    )  # fmt: skip
    by_owner_step = add_task(w, ObligationKind.TRAVEL)
    StepService(w.store).add(OWNER_CTX, by_owner_step.obligation_id, "Mine", now=T0)
    by_done = add_task(w, ObligationKind.TRAVEL)
    StepService(w.store).mark(OWNER_CTX, by_done.obligation_id, 1, StepState.DONE, now=T0)
    by_skip = add_task(w, ObligationKind.TRAVEL)
    StepService(w.store).mark(OWNER_CTX, by_skip.obligation_id, 1, StepState.SKIPPED, now=T0)
    for task in (by_remind, by_owner_step, by_done, by_skip):
        assert swept(w, task) is False, task.obligation_id


def test_a_planner_step_is_not_an_owner_step(w: World) -> None:
    from pa.core.models import PlannedStep

    task = add_task(w, ObligationKind.OTHER)
    with w.store.writer.transaction() as conn:
        StepRepository.append_typed(
            conn,
            OWNER,
            task.obligation_id,
            [PlannedStep(kind=StepKind.RESEARCH, due_offset_days=None)],
            origin=StepOrigin.PLANNER,
            obligation_revision=1,
            now=T0,
        )
    assert swept(w, task) is True


# --- 16. erasure -----------------------------------------------------------------------------


def test_erased_source_text_turns_a_custom_label_into_source_erased(w: World) -> None:
    task = _world_task(w)
    StepService(w.store).add(OWNER_CTX, task.obligation_id, "Ask Ana about the bags", now=T0)

    erase_event_body(w.store, OWNER_CTX, EventId(task.evidence[0].source_event_id))

    found = StepService(w.store).steps(OWNER_CTX, task.obligation_id)
    assert found[-1].label == ERASED_STEP_LABEL
    assert [s.kind for s in found[:5]] == TRAVEL  # typed steps stay
    assert step_progress(found) == (0, 6)  # progress still computes


def test_forget_chat_redacts_an_extracted_tasks_step_text_and_spares_the_owners_own(
    w: World,
) -> None:
    owner = issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    log = ConversationLog(w.store, w.clock)
    for n in (1, 2):
        log.record_owner_message(
            owner,
            connection_id=CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=f"m{n}",
            text=f"Synthetic chat line {n}",
            sent_at=T0,
        )
    own = w.obligations.create_owner_authored(
        owner,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        message_id="m2",
        title="Call the dentist",
        due=FRIDAY,
        at=T0,
        now=T0,
    ).obligation
    body = "Synthetic forwarded line in the control chat"
    reference = EvidenceRef(
        source_event_id=EventId("evt_control_7"),
        revision="1",
        provider_id="control_msg_7",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_bodies VALUES (?, ?, ?)", (OWNER, content_hash(body), body)
        )
        conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, anchor_json, observed_at, content_hash, retention) VALUES"
            " ('evt_control_7', ?, ?, 1, 'control_msg_7', '1', 'provider_ordered', 'message',"
            " 'principal_1', ?, '{}', ?, ?, 'retained')",
            (OWNER, CONTROL_CONN, CONTROL_CHAT, to_text(T0), content_hash(body)),
        )
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at) VALUES"
            " ('obl_extracted', ?, 'sha256:extracted', ?, ?, 'other', 'Extracted', 'active', 0,"
            " ?, ?, 1, NULL, 'owner_verified', NULL, ?, ?)",
            (
                OWNER,
                CONTROL_CONN,
                CONTROL_CHAT,
                FRIDAY.model_dump_json(),
                json.dumps([json.loads(reference.model_dump_json())]),
                to_text(T0),
                to_text(T0),
            ),
        )
    steps = StepService(w.store)
    steps.add(OWNER_CTX, "obl_extracted", "Text from a chat task", now=T0)
    steps.add(OWNER_CTX, own.obligation_id, "My own words", now=T0)

    log.forget_all(owner)

    assert steps.steps(OWNER_CTX, "obl_extracted")[0].label == ERASED_STEP_LABEL
    assert steps.steps(OWNER_CTX, own.obligation_id)[0].label == "My own words"


def test_erasing_the_owner_tasks_own_event_redacts_its_step_text(w: World) -> None:
    own = w.obligations.create_owner_authored(
        OWNER_CTX,
        connection_id=CONTROL_CONN,
        chat_id=CONTROL_CHAT,
        message_id="pm_own_3",
        title="Call the dentist",
        due=FRIDAY,
        at=T0,
        now=T0,
    ).obligation
    StepService(w.store).add(OWNER_CTX, own.obligation_id, "Find the number", now=T0)
    erase_event_body(w.store, OWNER_CTX, EventId(own.evidence[0].source_event_id))
    assert StepService(w.store).steps(OWNER_CTX, own.obligation_id)[0].label == ERASED_STEP_LABEL


def test_a_reopen_to_active_seeds_again_and_adds_nothing(w: World) -> None:
    """A task the sweep cancelled comes back when a later message brings the same key: the
    reopen is a new revision that leaves it active, so the template runs and finds its steps."""
    travel = add_task(w, ObligationKind.TRAVEL, when="reopen me")
    before = steps_of(w, travel)
    assert swept(w, travel) is True
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_t_reopen', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    again = link(
        w,
        "win_t_reopen",
        kind=ObligationKind.TRAVEL,
        evidence=3,
        when="reopen me",
        at=T0 + timedelta(days=31),
    )
    assert again.obligation_id == travel.obligation_id
    assert again.state is ObligationState.ACTIVE and again.revision == travel.revision + 2
    assert steps_of(w, again) == before


def test_a_pinned_mark_of_a_step_on_another_task_is_stale(w: World) -> None:
    task = _world_task(w)
    other = add_task(w, ObligationKind.BILL)
    step = StepService(w.store).steps(OWNER_CTX, task.obligation_id)[0]
    with pytest.raises(PaError) as raised:
        StepService(w.store).mark_pinned(
            OWNER_CTX,
            step.step_id,
            expected_revision=step.revision,
            state=StepState.DONE,
            now=T0,
            obligation_id=other.obligation_id,
        )
    assert category(raised) is ErrorCategory.STALE_REVISION
    assert StepService(w.store).steps(OWNER_CTX, task.obligation_id)[0].state is StepState.TODO


def test_a_due_that_is_already_over_is_refused_and_writes_nothing(w: World) -> None:
    task = add_task(w)
    over = TimeWindow(start=T0 - timedelta(hours=1), zone="Europe/Brussels", uncertain=False)
    with pytest.raises(PaError) as raised:
        w.obligations.reschedule(
            OWNER_CTX, task.obligation_id, due=over, expected_revision=1, now=T0
        )
    assert category(raised) is ErrorCategory.INVALID_INPUT
    assert reload(w, task).revision == 1 and reload(w, task).due == task.due
    day_over = TimeWindow(start_day=date(2026, 10, 23), zone="Europe/Brussels", uncertain=False)
    with pytest.raises(PaError):
        w.obligations.reschedule(
            OWNER_CTX, task.obligation_id, due=day_over, expected_revision=1, now=T0
        )


def test_a_snooze_never_cancels_the_owners_own_remind_job(w: World) -> None:
    """Audit2-15b: an earlier `/remind` is the owner's own instruction, not a reminder the later
    snooze replaces."""
    task = _stub(w)
    add_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=task.revision,
        run_at=T0 + timedelta(hours=2),
        receipt_key="m1",
        now=T0,
    )
    snooze_reminder(
        w.store,
        OWNER_CTX,
        task.obligation_id,
        expected_revision=task.revision,
        run_at=T0 + timedelta(hours=5),
        receipt_key="m2",
        now=T0,
    )
    keys = [r["dedupe_key"].split(":")[0] for r in reminder_jobs(w, task)]
    assert "remind" in keys and "snooze" in keys
