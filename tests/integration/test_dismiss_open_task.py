"""DR1a (deep review F6): the owner can dismiss any open task, and a closure the owner made sticks.

Before the slice an extracted task could only be finished with `/done`: `/dismiss`, the chat and
the held-edit tap all refused it ("nothing to decide"), and `decide()` brought an owner-closed
obligation back when a later window carried the same key. Synthetic data only; the world is the
D6 one.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.proposals import obligation_pin_problem
from pa.channel.owner_router import ObligationDecision, ObligationDecisionKind
from pa.channel.owner_text import task_handle
from pa.core.models import (
    LinkIntent,
    LinkOutcome,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from tests.integration.d6_support import (
    FAMILY,
    OTHER,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    _evidence,  # pyright: ignore[reportPrivateUsage]
    build_world,
    count,
    rows,
)
from tests.integration.test_migration_037 import (
    _pending_action,  # pyright: ignore[reportPrivateUsage]
)
from tests.integration.test_obligation_decisions import (
    DecisionSession,
    decision,
    invited,
    state_of,
)
from tests.integration.test_owner_commands import day, owner_ctx, seed_obligation
from tests.integration.test_stale_proposals import LATER, link_again, make, past

TITLE = "Dinner with a contact"
DISMISSED_LINE = "\U0001f5d1️ Dismissed — it will not be tracked\n{handle}"
NOT_WAITING = "Not waiting for a decision"
OPEN_STATES = (
    ObligationState.ACTIVE,
    ObligationState.WAITING_USER,
    ObligationState.WAITING_EXTERNAL,
    ObligationState.BLOCKED,
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def s(w: World) -> DecisionSession:
    return DecisionSession(w)


def open_task_with_work(w: World, s: DecisionSession, state: ObligationState) -> str:
    """An extracted task in `state` with a pending reminder and an action awaiting approval,
    pinned to its current revision."""
    obligation_id = invited(w)
    assert s.run(f"/accept {obligation_id}").executed is True  # derives the reminder
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = ? WHERE obligation_id = ?",
            (state.value, obligation_id),
        )
        _pending_action(conn, OWNER, "act_pinned", obligation_id, 1)
        revision = conn.execute(
            "SELECT revision FROM obligations WHERE obligation_id = ?", (obligation_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE actions SET obligation_revision = ? WHERE action_id = 'act_pinned'",
            (revision,),
        )
    return obligation_id


def work_rows(w: World, obligation_id: str) -> tuple[list[tuple[object, ...]], tuple[object, ...]]:
    reminders = [
        tuple(r)
        for r in rows(
            w.store,
            "SELECT state, obligation_revision FROM jobs WHERE obligation_id = ?"
            " AND kind = 'obligation_reminder' ORDER BY run_at",
            obligation_id,
        )
    ]
    action = tuple(
        rows(
            w.store,
            "SELECT state, redacted, payload_json IS NOT NULL, preview FROM actions"
            " WHERE action_id = 'act_pinned'",
        )[0]
    )
    return reminders, action


@pytest.mark.parametrize("state", OPEN_STATES)
def test_dismiss_cancels_an_extracted_task_in_every_open_state_and_its_reminders(
    w: World, s: DecisionSession, state: ObligationState
) -> None:
    obligation_id = open_task_with_work(w, s, state)
    reminders, action_before = work_rows(w, obligation_id)
    assert reminders and all(r[0] == "pending" for r in reminders)
    assert action_before[:3] == ("awaiting_approval", 0, 1)

    result = s.run(f"/dismiss {obligation_id}")

    assert result.executed is True
    assert result.reply == DISMISSED_LINE.format(handle=task_handle(obligation_id))
    assert state_of(w, obligation_id)[0] == "cancelled"
    history = w.obligations.history(owner_ctx(), obligation_id)
    assert history[-1].reason == "owner_dismissed"
    after_reminders, action_after = work_rows(w, obligation_id)
    assert all(r[0] == "cancelled" for r in after_reminders)
    # Its pending action is not written to: the pin check is what stops it.
    assert action_after == action_before


def test_a_dismissed_tasks_pending_action_can_no_longer_be_approved(
    w: World, s: DecisionSession
) -> None:
    obligation_id = open_task_with_work(w, s, ObligationState.ACTIVE)
    with w.store.db.reader() as conn:
        revision = conn.execute(
            "SELECT revision FROM obligations WHERE obligation_id = ?", (obligation_id,)
        ).fetchone()[0]
        assert obligation_pin_problem(conn, OWNER, obligation_id, revision) is None

    s.run(f"/dismiss {obligation_id}")

    with w.store.db.reader() as conn:
        pinned_revision = conn.execute(
            "SELECT obligation_revision FROM actions WHERE action_id = 'act_pinned'"
        ).fetchone()[0]
        problem = obligation_pin_problem(conn, OWNER, obligation_id, pinned_revision)
    assert problem is not None and problem.category is ErrorCategory.STALE_REVISION


def test_dismissing_the_same_task_twice_changes_nothing_the_second_time(
    w: World, s: DecisionSession
) -> None:
    obligation_id = open_task_with_work(w, s, ObligationState.ACTIVE)
    s.run(f"/dismiss {obligation_id}")
    before = (
        state_of(w, obligation_id),
        work_rows(w, obligation_id),
        count(w.store, "obligation_events"),
    )

    again = s.run(f"/dismiss {obligation_id}")

    assert again.executed is False and NOT_WAITING in again.reply
    after = (
        state_of(w, obligation_id),
        work_rows(w, obligation_id),
        count(w.store, "obligation_events"),
    )
    assert after == before


def test_a_dismissal_whose_expected_revision_is_behind_is_stale_and_cancels_nothing(
    w: World, s: DecisionSession
) -> None:
    obligation_id = open_task_with_work(w, s, ObligationState.ACTIVE)
    _, revision = state_of(w, obligation_id)
    before = work_rows(w, obligation_id)

    with pytest.raises(PaError) as stale:
        w.obligations.dismiss_open_task(
            owner_ctx(), obligation_id, expected_revision=revision - 1, now=T0
        )

    assert stale.value.category is ErrorCategory.STALE_REVISION
    assert state_of(w, obligation_id) == ("active", revision)
    assert work_rows(w, obligation_id) == before


def test_a_dismissal_of_another_owners_task_is_not_found_and_changes_nothing(
    w: World, s: DecisionSession
) -> None:
    obligation_id = open_task_with_work(w, s, ObligationState.ACTIVE)
    other = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    foreign = ObligationDecision(
        owner_id=OTHER,
        kind=ObligationDecisionKind.DISMISS,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_other",
        received_at=T0,
        obligation_id=obligation_id,
    )
    unknown = decision(ObligationDecisionKind.DISMISS, "obl_does_not_exist")

    from pa.channel.commands import NOT_FOUND_TEXT

    assert s.handler.handle(other, foreign, T0).reply == NOT_FOUND_TEXT
    assert s.run("/dismiss obl_does_not_exist").reply == NOT_FOUND_TEXT
    assert unknown.obligation_id == "obl_does_not_exist"
    assert state_of(w, obligation_id)[0] == "active"
    with pytest.raises(PaError) as caught:
        w.obligations.dismiss_open_task(other, obligation_id, expected_revision=2, now=T0)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("state", [ObligationState.CLOSED, ObligationState.CANCELLED])
def test_a_finished_task_is_not_waiting_and_is_not_dismissed(
    w: World, s: DecisionSession, state: ObligationState
) -> None:
    obligation_id = seed_obligation(w, 5, TITLE, day(T0.date()), state=state)

    result = s.run(f"/dismiss {obligation_id}")

    assert result.executed is False and NOT_WAITING in result.reply
    assert state_of(w, obligation_id)[0] == state.value


# --- sticky closure ----------------------------------------------------------------------------


def commit_again(w: World, name: str, window: str) -> LinkOutcome:
    return link_again(w, name, window, ObligationState.ACTIVE).outcome


def snapshot(w: World, obligation_id: str) -> tuple[object, ...]:
    found = w.obligations.get_obligation(w.ctx, obligation_id)
    assert found is not None
    return (
        found.state,
        found.revision,
        count(w.store, "jobs"),
        count(w.store, "obligations"),
        len(w.obligations.history(w.ctx, obligation_id)),
    )


def test_a_task_the_owner_finished_stays_closed_when_the_same_key_comes_back(w: World) -> None:
    done = make(w, "done", past(-5), state=ObligationState.ACTIVE, created=T0)
    revision = w.obligations.get_obligation(w.ctx, done)
    assert revision is not None
    w.obligations.complete_by_owner(
        w.ctx,
        done,
        expected_revision=revision.revision,
        receipt_key="k",
        now=LATER,
    )
    before = snapshot(w, done)

    assert commit_again(w, "done", "win_done_2") is LinkOutcome.UNCHANGED

    assert snapshot(w, done) == before
    found = w.obligations.get_obligation(w.ctx, done)
    assert found is not None and found.state is ObligationState.CLOSED


def test_a_dismissed_proposal_stays_cancelled_when_the_owner_commits_to_the_same_key(
    w: World,
) -> None:
    dismissed = make(w, "no", past(-5))
    w.obligations.decide_proposed(w.ctx, dismissed, accept=False, expected_revision=1, now=LATER)
    before = snapshot(w, dismissed)

    assert commit_again(w, "no", "win_no_2") is LinkOutcome.UNCHANGED

    assert snapshot(w, dismissed) == before


def test_a_dismissed_open_task_stays_cancelled_when_the_same_key_comes_back(w: World) -> None:
    gone = make(w, "gone", past(-5), state=ObligationState.ACTIVE, created=T0)
    found = w.obligations.get_obligation(w.ctx, gone)
    assert found is not None
    w.obligations.dismiss_open_task(w.ctx, gone, expected_revision=found.revision, now=LATER)
    before = snapshot(w, gone)

    assert commit_again(w, "gone", "win_gone_2") is LinkOutcome.UNCHANGED

    assert snapshot(w, gone) == before
    final = w.obligations.get_obligation(w.ctx, gone)
    assert final is not None and final.state is ObligationState.CANCELLED


def test_one_a_contacts_cancel_closed_comes_back_when_the_owner_commits_again(w: World) -> None:
    called_off = make(w, "off", past(-5), state=ObligationState.ACTIVE, created=T0)
    cancel = cancel_command(w, "off", "win_off_cancel")
    assert w.obligations.create_or_link(w.ctx, cancel).outcome is LinkOutcome.CANCELLED

    result = link_again(w, "off", "win_off_2", ObligationState.ACTIVE)

    assert (result.outcome, result.obligation_id) == (LinkOutcome.REOPENED, called_off)


def cancel_command(w: World, name: str, window: str) -> ObligationLinkCommand:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window, OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    return ObligationLinkCommand(
        owner_id=OWNER,
        connection_id=SOURCE_CONN,
        resource_id=FAMILY,
        window_id=window,
        intent=LinkIntent.CANCEL,
        kind=ObligationKind.MEETING,
        state=ObligationState.ACTIVE,
        tentative=True,
        title=f"Synthetic {name}",
        due=past(-5),
        when_key=normalise_when(name),
        evidence=(_evidence(3),),
        requested_at=LATER + timedelta(days=1),
    )
