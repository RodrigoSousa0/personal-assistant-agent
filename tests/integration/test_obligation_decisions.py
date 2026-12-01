"""D3.14b item 3: `/accept <id>` and `/dismiss <id>` decide an invited (`proposed`) obligation.

The owner arrives only from the transport (the router binds the configured handle and control
chat), the transition goes through `ObligationService` with a revision check, and `/tasks` lists
the invited ones apart with both commands named. A forwarded, quoted, replayed or third-party
message never reaches either command. Synthetic data only; the world is the D6 one.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.channel.commands import CommandResult
from pa.channel.owner_router import (
    HelpRequest,
    ObligationDecision,
    ObligationDecisionKind,
    OwnerQuestion,
)
from pa.channel.owner_text import task_handle
from pa.core.ids import EventId, OwnerId
from pa.core.models import (
    JobKind,
    ObligationState,
    OwnerCommand,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.retention import erase_event_body
from pa.obligations.service import ObligationService
from tests.integration.d6_support import OTHER, OWNER, T0, World, build_world, count, rows
from tests.integration.test_owner_commands import (
    Session,
    day,
    msg,
    owner_ctx,
    seed_obligation,
)

PROPOSED_TITLE = "Dinner invitation from a contact"
UNKNOWN = "obl_does_not_exist"


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


class DecisionSession(Session):
    """`Session` insists a routed message is an `OwnerCommand`; these decisions are not."""

    def run(self, text: str, **overrides: Any) -> CommandResult:
        routed = self.router.route(msg(text, **overrides))
        assert isinstance(routed, ObligationDecision | OwnerCommand)
        return self.handler.handle(owner_ctx(), routed, self.w.clock.now())


@pytest.fixture
def s(w: World) -> Session:
    return DecisionSession(w)


def invited(w: World, n: int = 1) -> str:
    return seed_obligation(
        w, n, PROPOSED_TITLE, day(date(2026, 10, 30)), state=ObligationState.PROPOSED
    )


def state_of(w: World, obligation_id: str) -> tuple[str, int]:
    row = rows(
        w.store, "SELECT state, revision FROM obligations WHERE obligation_id = ?", obligation_id
    )[0]
    return row["state"], row["revision"]


def decision(kind: ObligationDecisionKind, obligation_id: str) -> ObligationDecision:
    return ObligationDecision(
        owner_id=OWNER,
        kind=kind,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_decision",
        received_at=T0,
        obligation_id=obligation_id,
    )


# --- accept ---------------------------------------------------------------------------------


def test_accept_makes_an_invited_obligation_active_with_a_history_row_and_a_reminder(
    w: World, s: Session
) -> None:
    obligation_id = invited(w)
    assert (
        count(
            w.store, "jobs", "obligation_id = ? AND kind = ?", obligation_id, "obligation_reminder"
        )
        == 0
    )

    result = s.run(f"/accept {obligation_id}")

    assert result.executed is True
    assert (
        result.reply
        == f"\U0001f44d Accepted \u2014 it is now an open task\n{task_handle(obligation_id)}"
    )
    assert PROPOSED_TITLE not in result.reply  # the reply names the ID, never the source's text
    assert state_of(w, obligation_id) == (ObligationState.ACTIVE.value, 2)
    history = rows(
        w.store,
        "SELECT from_state, to_state, reason FROM obligation_events WHERE obligation_id = ?",
        obligation_id,
    )
    assert [tuple(r) for r in history] == [("proposed", "active", "owner_accepted")]
    (reminder,) = rows(
        w.store,
        "SELECT state, obligation_revision FROM jobs WHERE obligation_id = ? AND kind = ?",
        obligation_id,
        JobKind.OBLIGATION_REMINDER.value,
    )
    assert (reminder["state"], reminder["obligation_revision"]) == ("pending", 2)


def test_dismiss_cancels_an_invited_obligation_and_leaves_no_reminder(w: World, s: Session) -> None:
    obligation_id = invited(w)

    result = s.run(f"/dismiss {obligation_id}")

    assert result.executed is True
    assert (
        result.reply
        == f"\U0001f5d1\ufe0f Dismissed \u2014 it will not be tracked\n{task_handle(obligation_id)}"
    )
    assert state_of(w, obligation_id) == (ObligationState.CANCELLED.value, 2)
    assert (
        count(
            w.store, "jobs", "obligation_id = ? AND kind = ?", obligation_id, "obligation_reminder"
        )
        == 0
    )
    tasks = s.run("/tasks").reply
    assert task_handle(obligation_id) not in tasks  # a dismissed task is not listed again


# --- /tasks ---------------------------------------------------------------------------------


def test_tasks_lists_invited_obligations_apart_and_names_both_commands(
    w: World, s: Session
) -> None:
    open_id = seed_obligation(w, 9, "An ordinary open task", day(date(2026, 10, 27)))
    obligation_id = invited(w)

    reply = s.run("/tasks").reply

    lines = reply.splitlines()
    open_header = next(i for i, line in enumerate(lines) if line.startswith("Open tasks"))
    proposed_header = next(i for i, line in enumerate(lines) if line.startswith("Proposed"))
    assert "Open tasks \u00b7 2" in reply  # the world's own travel obligation and the seeded one
    assert task_handle(open_id) in "\n".join(lines[open_header:proposed_header])
    handle = task_handle(obligation_id)
    assert handle not in "\n".join(lines[open_header:proposed_header])
    assert handle in "\n".join(lines[proposed_header:])
    # The footer shows each command with a real handle from the list (D11.10).
    assert lines[-1] == f"/done {task_handle(open_id)}  /accept {handle}  /dismiss {handle}"
    assert lines[proposed_header] == "Proposed \u00b7 1"


def test_the_minimal_reply_keeps_ids_and_dates_of_invited_tasks_and_drops_their_titles(
    w: World, s: Session
) -> None:
    from pa.channel.telegram import minimal_reply

    obligation_id = invited(w)

    reply = minimal_reply(s.run("/tasks").reply)

    assert PROPOSED_TITLE not in reply
    assert (
        f"2026-10-30 \u00b7 {task_handle(obligation_id)}" in reply and "Proposed \u00b7 1" in reply
    )
    assert f"/accept {task_handle(obligation_id)}" in reply


def test_tasks_with_only_an_invited_obligation_does_not_call_it_an_open_task(
    tmp_path: Path,
) -> None:
    (tmp_path / "only").mkdir()
    world = build_world(tmp_path / "only")
    try:
        with world.store.writer.transaction() as conn:
            conn.execute("UPDATE obligations SET state = 'cancelled'")
        invited(world)
        reply = DecisionSession(world).run("/tasks").reply
        assert reply.startswith("Proposed \u00b7 1") and "Open tasks" not in reply
        assert "Proposed \u00b7 1" in reply
    finally:
        world.store.close()


# --- refusals --------------------------------------------------------------------------------


def test_a_decision_on_an_obligation_that_is_not_proposed_changes_nothing(
    w: World, s: Session
) -> None:
    result = s.run(f"/accept {w.obligation_id}")  # the world's own obligation is already active

    assert result.executed is False
    assert "Not waiting for a decision \u2014 it is open" in result.reply
    assert state_of(w, w.obligation_id) == (ObligationState.ACTIVE.value, 1)
    # `/dismiss` does take an open extracted task back (DR1a, deep review F6); only `/accept`
    # is for a proposal.
    dismissed = s.run(f"/dismiss {w.obligation_id}")
    assert dismissed.executed is True
    assert state_of(w, w.obligation_id) == (ObligationState.CANCELLED.value, 2)


def test_an_unknown_obligation_is_not_found_without_echoing_the_id(w: World, s: Session) -> None:
    result = s.run(f"/accept {UNKNOWN}")

    assert (result.executed, result.reply) == (
        False,
        "\u26a0\ufe0f No task with that ID. Send /tasks to see yours.",
    )


def test_a_second_accept_after_the_first_is_not_applied_twice(w: World, s: Session) -> None:
    obligation_id = invited(w)
    s.run(f"/accept {obligation_id}")

    again = s.run(f"/accept {obligation_id}")

    assert again.executed is False
    assert state_of(w, obligation_id) == (ObligationState.ACTIVE.value, 2)
    assert count(w.store, "obligation_events", "obligation_id = ?", obligation_id) == 1


def test_a_change_between_reading_and_writing_is_stale_revision_and_nothing_is_decided(
    w: World, s: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    obligation_id = invited(w)
    from pa.channel import commands

    original = commands._find_task  # pyright: ignore[reportPrivateUsage] - the read the race follows

    def racing(*args: object) -> object:
        found = original(*args)  # type: ignore[arg-type] # test double over the real read
        with w.store.writer.transaction() as conn:  # a link lands after the owner's view was read
            conn.execute("UPDATE obligations SET revision = revision + 1")
        return found

    monkeypatch.setattr(commands, "_find_task", racing)

    with pytest.raises(PaError) as caught:
        s.run(f"/accept {obligation_id}")

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value


def test_the_service_refuses_a_stale_revision_and_a_state_that_is_not_proposed(
    w: World,
) -> None:
    obligation_id = invited(w)
    service = ObligationService(w.store)
    ctx = owner_ctx()

    with pytest.raises(PaError) as stale:
        service.decide_proposed(ctx, obligation_id, accept=True, expected_revision=7, now=T0)
    assert stale.value.category is ErrorCategory.STALE_REVISION

    service.decide_proposed(ctx, obligation_id, accept=False, expected_revision=1, now=T0)
    with pytest.raises(PaError) as wrong_state:
        service.decide_proposed(ctx, obligation_id, accept=True, expected_revision=2, now=T0)
    assert wrong_state.value.category is ErrorCategory.INVALID_INPUT
    assert state_of(w, obligation_id)[0] == ObligationState.CANCELLED.value


def test_a_decision_from_another_owner_or_a_non_owner_channel_is_refused(
    w: World, s: Session
) -> None:
    obligation_id = invited(w)
    other = issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)

    with pytest.raises(PaError) as wrong_owner:
        s.handler.handle(other, decision(ObligationDecisionKind.ACCEPT, obligation_id), T0)
    assert wrong_owner.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as wrong_channel:
        s.handler.handle(worker, decision(ObligationDecisionKind.ACCEPT, obligation_id), T0)
    assert wrong_channel.value.category is ErrorCategory.PERMISSION_DENIED

    # The other owner's own context cannot see this owner's obligation at all.
    unseen = s.handler.handle(
        issue_trusted_context(OTHER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE),
        ObligationDecision(
            owner_id=OTHER,
            kind=ObligationDecisionKind.DISMISS,
            channel=TrustedChannel.OWNER_CHAT,
            provider_message_id="pm_other",
            received_at=T0,
            obligation_id=obligation_id,
        ),
        T0,
    )
    assert unseen.reply == "\u26a0\ufe0f No task with that ID. Send /tasks to see yours."
    assert state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value
    assert OwnerId("owner_a") != OTHER


# --- the router never turns anything else into a decision ----------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"forwarded": True},
        {"quoted_message_id": "pm_quoted"},
        {"edited": True},
        {"deleted": True},
    ],
)
def test_a_forwarded_quoted_edited_or_deleted_decision_changes_nothing(
    w: World, s: Session, overrides: dict[str, object]
) -> None:
    obligation_id = invited(w)

    with pytest.raises(PaError) as caught:
        s.router.route(msg(f"/accept {obligation_id}", **overrides))

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value


def test_a_third_party_or_another_chat_cannot_decide_and_a_replay_is_refused(
    w: World, s: Session
) -> None:
    obligation_id = invited(w)

    third_party = s.router.route(msg(f"/accept {obligation_id}", sender_handle="+00 000 000 001"))
    elsewhere = s.router.route(msg(f"/accept {obligation_id}", chat_id="chat_family"))
    assert type(third_party).__name__ == "SourceContent"  # ordinary source text, not a command
    assert type(elsewhere).__name__ == "SourceContent"

    replayed = msg(f"/dismiss {obligation_id}", provider_message_id="pm_same")
    first = s.router.route(replayed)
    assert isinstance(first, ObligationDecision)
    with pytest.raises(PaError) as caught:
        s.router.route(replayed)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert (
        state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value
    )  # routing alone decides nothing


@pytest.mark.parametrize(
    "text",
    [
        "please /accept obl_1",
        "/accept obl_1 and obl_2",
        "/accept",
        "/accept  obl_1",
        "/ACCEPT obl_1",
        "/accept obl_1\n/dismiss obl_2",
        "accept obl_1",
    ],
)
def test_only_the_exact_command_shape_is_a_decision(w: World, s: Session, text: str) -> None:
    # Plain words are a question for John since D4.11; what matters is that they never decide.
    try:
        routed = s.router.route(msg(text))
    except PaError:
        return
    assert isinstance(routed, OwnerQuestion | HelpRequest)


def test_the_reminder_of_an_accepted_task_is_at_its_due_day_digest(w: World, s: Session) -> None:
    """D4.10: a certain due day moves the reminder to that morning's 08:00 digest (Brussels)."""
    obligation_id = invited(w)  # due 2026-10-30, certain
    s.run(f"/accept {obligation_id}")

    (reminder,) = rows(
        w.store,
        "SELECT run_at FROM jobs WHERE obligation_id = ? AND kind = ?",
        obligation_id,
        JobKind.OBLIGATION_REMINDER.value,
    )
    assert from_text(reminder["run_at"]) == datetime(2026, 10, 30, 7, 0, tzinfo=UTC)


# --- an erased invitation cannot be activated ---------------------------------------------------


def erase_source(w: World, event_id: str = "evt_1") -> None:
    """The owner erases the message the invitation came from, through the real erasure."""
    assert erase_event_body(w.store, w.ctx, EventId(event_id)) is True


def test_accepting_an_invitation_whose_source_was_erased_is_refused_and_leaves_no_reminder(
    w: World, s: Session
) -> None:
    obligation_id = invited(w)
    erase_source(w)
    before = state_of(w, obligation_id)

    with pytest.raises(PaError) as refused:
        s.run(f"/accept {obligation_id}")

    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert state_of(w, obligation_id) == before == (ObligationState.PROPOSED.value, 1)
    assert count(w.store, "obligation_events", "obligation_id = ?", obligation_id) == 0
    assert (
        count(
            w.store, "jobs", "obligation_id = ? AND kind = ?", obligation_id, "obligation_reminder"
        )
        == 0
    )


def test_a_deleted_source_takes_the_invitation_out_of_proposed_so_accept_has_nothing_to_do(
    w: World, s: Session
) -> None:
    from tests.integration.test_retraction import delete_msg

    obligation_id = invited(w)  # cites msg_1 / evt_1
    delete_msg(w, 1)  # the retraction flags it, as it does for any open obligation

    result = s.run(f"/accept {obligation_id}")

    assert result.executed is False and "Not waiting for a decision" in result.reply
    assert state_of(w, obligation_id)[0] == ObligationState.WAITING_USER.value


def test_the_service_refuses_to_accept_when_a_cited_revision_is_retracted(w: World) -> None:
    obligation_id = invited(w)
    with w.store.writer.transaction() as conn:  # a retraction the flagging has not reached yet
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, 'evt_1', 'evt_2', ?)",
            (OWNER, to_text(T0)),
        )

    with pytest.raises(PaError) as refused:
        ObligationService(w.store).decide_proposed(
            owner_ctx(), obligation_id, accept=True, expected_revision=1, now=T0
        )

    assert refused.value.category is ErrorCategory.INVALID_INPUT
    assert state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value


def test_dismissing_an_invitation_whose_source_was_erased_still_works(w: World, s: Session) -> None:
    obligation_id = invited(w)
    erase_source(w)

    result = s.run(f"/dismiss {obligation_id}")

    assert result.executed is True
    assert state_of(w, obligation_id) == (ObligationState.CANCELLED.value, 2)


def test_the_service_refuses_to_accept_an_erased_invitation_and_a_non_owner_channel(
    w: World,
) -> None:
    obligation_id = invited(w)
    service = ObligationService(w.store)
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.PERSONAL)

    with pytest.raises(PaError) as wrong_channel:
        service.decide_proposed(worker, obligation_id, accept=False, expected_revision=1, now=T0)
    assert wrong_channel.value.category is ErrorCategory.PERMISSION_DENIED

    erase_source(w)
    with pytest.raises(PaError) as erased:
        service.decide_proposed(
            owner_ctx(), obligation_id, accept=True, expected_revision=1, now=T0
        )
    assert erased.value.category is ErrorCategory.INVALID_INPUT
    assert state_of(w, obligation_id)[0] == ObligationState.PROPOSED.value
