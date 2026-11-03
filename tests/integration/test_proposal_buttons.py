# ruff: noqa: F811  (a pytest fixture is imported and named again as a test parameter)
"""D4.17d item 5 (AD-30 12.2): John AI's own proposals ask with one Yes/No tap.

The prepared meeting of D6.7 proposes a calendar move from the background (an `exact` action, origin
`worker`). The owner now gets, beside the typed `/approve` line, one notice with a Confirm and a
Cancel button. The token maps on the server to the exact action ID and payload hash and is spent
once; the tap is recorded as the exact owner approval, with a receipt that names the button. The
first block drives the real supervisor, a planner and the fake calendar; the second block is the
approval service itself. Synthetic data only.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.actions.approvals import ApprovalService
from pa.actions.notice_buttons import ButtonKind
from pa.actions.proposals import ProposedAction
from pa.channel.confirmations import TelegramConfirmations, confirmation_request
from pa.channel.telegram import BUTTON_LABELS
from pa.core.models import (
    ActionState,
    Connection,
    ConnectionState,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.obligations.service import ObligationService
from tests.integration.d6_support import (
    OWNER,
    action_state,
    approve,
    count,
    propose_move,
    rows,
)
from tests.integration.tap_support import TapRig, build_tap_rig
from tests.integration.telegram_support import (
    OTHER_USER_ID,
    callback,
    user,
)
from tests.integration.test_end_to_end import (  # noqa: F401  (`prepared_meeting` is a fixture)
    CALENDAR_CONN,
    PreparedMeeting,
    World,
    prepared_meeting,
    running,
    say_as,
)
from tests.integration.test_end_to_end import OWNER as E2E_OWNER

pytestmark = pytest.mark.anyio


# --- the whole path: the prepared meeting, the notice, the tap ----------------------------------


def button_notice(world: World) -> tuple[int, dict[str, str]]:
    """The message id of the notice that carries the Confirm and Cancel of the move, and the
    `callback_data` of each (by the symbol shown on it)."""
    for index, body in enumerate(world.fake.sent):
        markup = body.get("reply_markup")
        if markup and "Needs your OK" in body["text"].splitlines()[0]:
            row = markup["inline_keyboard"][0]
            return 9001 + index, {b["text"]: b["callback_data"] for b in row}
    raise AssertionError("no notice with buttons was sent")


async def proposed(world: World) -> None:
    """Run until the move is proposed and its notices are out (a bounded loop). The calendar
    connection the move targets is registered first, as `connect calendar` does."""
    vt = world.vt
    sup = world.supervisor
    sup.store.connections.register_connection(
        issue_trusted_context(E2E_OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
        Connection(
            connection_id=CALENDAR_CONN,
            owner_id=E2E_OWNER,
            provider="calendar_fixture",
            provider_principal="principal_calendar_fixture",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        vt.clock.now(),
    )
    for _ in range(40):
        await vt.run_for(timedelta(minutes=1))
        if world.query("SELECT 1 FROM actions WHERE capability = 'calendar_move_event'"):
            break
    await vt.run_for(timedelta(seconds=30))


def press(world: World, data: str, message_id: int, **kwargs: Any) -> None:
    world.updates += 1
    world.fake.pending.append(callback(world.updates, data, message_id=message_id, **kwargs))


def decisions(world: World) -> list[tuple[Any, ...]]:
    return world.query(
        "SELECT decision, channel, provider_message_id, payload_hash FROM approval_decisions"
    )


CONFIRM, CANCEL = BUTTON_LABELS[ButtonKind.CONFIRM], BUTTON_LABELS[ButtonKind.CANCEL]


async def test_the_proposal_comes_with_a_typed_line_and_one_tap_notice(
    prepared_meeting: PreparedMeeting,
) -> None:
    world = prepared_meeting.world
    async with running(world.supervisor):
        await proposed(world)
    replies = world.replies()
    assert any(
        t.startswith("\U0001f449 Waiting for your approval") and "/approve" in t for t in replies
    )
    _, data = button_notice(world)
    assert set(data) == {CONFIRM, CANCEL}
    assert world.query("SELECT COUNT(*) FROM confirmation_tokens") == [(1,)]
    await world.close()


async def test_a_tap_approves_the_move_once_and_the_task_closes_on_the_receipt(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor) as sup:
        await proposed(world)
        message_id, data = button_notice(world)
        (action,) = world.query(
            "SELECT action_id, payload_hash, obligation_id FROM actions"
            " WHERE capability = 'calendar_move_event'"
        )
        assert calendar.moves == 0

        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=2))

        assert calendar.moves == 1
        assert world.query("SELECT state FROM actions WHERE action_id = ?", action[0]) == [
            ("confirmed",)
        ]
        # The exact owner approval: the payload hash of the preview, a receipt naming the button.
        (row,) = decisions(world)
        assert (row[0], row[1]) == ("approve", "owner_chat")
        assert row[2].startswith("button:") and row[3] == action[1]
        # The task closes on the verified receipt, as it does after the typed line.
        closed = ObligationService(sup.store).get_obligation(sup.ctx, str(action[2]))
        assert closed is not None and closed.state is ObligationState.CLOSED
        assert any(t.startswith("\u2705 Moved: ") for t in world.replies())

        # The same button again, and more ticks: nothing is sent a second time.
        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 1 and len(decisions(world)) == 1
    assert [a["text"] for a in world.fake.answers][-1] == "✗"
    await world.close()


async def test_a_failing_task_close_still_sends_the_result_line_after_one_dispatch(
    prepared_meeting: PreparedMeeting, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise PaError(ErrorCategory.STALE_REVISION, "the task moved on")

    monkeypatch.setattr("pa.ops.prepare.close_obligation_on_tap", refuse)
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 1
    assert any(t.startswith("\u2705 Moved: ") for t in world.replies())
    await world.close()


async def test_the_typed_approve_line_still_works_and_a_later_tap_is_refused(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        line = next(
            t.split("Approve: ", 1)[1].split("\n", 1)[0]
            for t in world.replies()
            if t.startswith("\U0001f449 Waiting for your approval")
        )
        world.say(line)
        await world.vt.run_for(timedelta(minutes=3))
        assert calendar.moves == 1
        (before,) = decisions(world)
        assert not before[2].startswith("button:")  # the typed line's own receipt

        answers_before = len(world.fake.answers)
        press(world, data[CONFIRM], message_id)  # a tap after the typed approve
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 1 and decisions(world) == [before]  # no second dispatch or decision
    assert [a["text"] for a in world.fake.answers[answers_before:]] == ["✗"]
    await world.close()


async def test_a_tap_first_then_the_typed_line_changes_nothing(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        line = next(
            t.split("Approve: ", 1)[1].split("\n", 1)[0]
            for t in world.replies()
            if t.startswith("\U0001f449 Waiting for your approval")
        )
        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=2))
        assert calendar.moves == 1
        world.say(line)
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 1 and len(decisions(world)) == 1
    await world.close()


async def test_cancel_denies_it_for_good_like_the_typed_deny(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        press(world, data[CANCEL], message_id)
        await world.vt.run_for(timedelta(minutes=2))
        assert world.query(
            "SELECT state FROM actions WHERE capability = 'calendar_move_event'"
        ) == [("denied",)]
        # Standing, not ten minutes: the refusal has no end time (H-11, like `/deny`).
        assert world.query("SELECT until FROM rejection_controls") == [(None,)]
        # The typed line cannot approve what was cancelled.
        line = next(
            t.split("Approve: ", 1)[1].split("\n", 1)[0]
            for t in world.replies()
            if t.startswith("\U0001f449 Waiting for your approval")
        )
        world.say(line)
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 0
    assert decisions(world)[0][0] == "deny" and len(decisions(world)) == 1
    await world.close()


@pytest.mark.parametrize(
    "variant",
    [
        {"sender": user(OTHER_USER_ID)},  # another account in the owner's chat
        {"chat_id": OTHER_USER_ID, "sender": user(OTHER_USER_ID)},  # another chat
        {"chat_id": -1001234567890, "chat_type": "group"},  # a group
    ],
    ids=["wrong-sender", "wrong-chat", "group"],
)
async def test_a_tap_from_anyone_else_does_nothing(
    prepared_meeting: PreparedMeeting,
    variant: dict[str, Any],
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        press(world, data[CONFIRM], message_id, **variant)
        await world.vt.run_for(timedelta(minutes=2))
        assert calendar.moves == 0 and decisions(world) == []
        assert world.query(
            "SELECT state FROM actions WHERE capability = 'calendar_move_event'"
        ) == [("awaiting_approval",)]
        # The owner's own tap still works afterwards: nothing was spent.
        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 1
    await world.close()


async def test_an_expired_token_does_nothing(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        message_id, data = button_notice(world)
        await world.vt.run_for(timedelta(minutes=11))
        press(world, data[CONFIRM], message_id)
        await world.vt.run_for(timedelta(minutes=1))
    assert calendar.moves == 0 and decisions(world) == []
    assert [a["text"] for a in world.fake.answers][-1] == "✗"
    await world.close()


async def test_a_third_partys_approved_changes_nothing_and_is_not_a_tap(
    prepared_meeting: PreparedMeeting,
) -> None:
    world, calendar = prepared_meeting.world, prepared_meeting.calendar
    async with running(world.supervisor):
        await proposed(world)
        _, data = button_notice(world)
        say_as(world, data[CONFIRM], who=OTHER_USER_ID)  # the token as text, from someone else
        world.say(data[CONFIRM])  # and as the owner's text: a message, never a tap
        await world.vt.run_for(timedelta(minutes=2))
    assert calendar.moves == 0 and decisions(world) == []
    await world.close()


# --- the approval service -----------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Any:
    built = build_tap_rig(tmp_path)
    yield built
    built.close()


WORKER = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
CLI = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def waiting_move(rig: TapRig) -> ProposedAction:
    proposal = propose_move(rig.w)
    assert proposal.state is ActionState.AWAITING_APPROVAL
    return proposal


def test_a_background_proposal_is_exact_and_a_chat_token_cannot_be_issued_for_it(
    rig: TapRig,
) -> None:
    proposal = waiting_move(rig)
    approvals = ApprovalService(rig.w.store)
    stored = rows(
        rig.w.store,
        "SELECT approval_mode, origin FROM actions WHERE capability = 'calendar_move_event'",
    )
    assert [(r["approval_mode"], r["origin"]) for r in stored] == [("exact", "worker")]
    with pytest.raises(PaError) as caught:
        approvals.issue_confirmation(rig.ctx, proposal.proposal.action_id, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_proposal_button_is_not_issued_for_a_chat_write_or_from_the_terminal(
    rig: TapRig,
) -> None:
    chat = rig.tainted_create()  # confirm_token mode
    approvals = ApprovalService(rig.w.store)
    with pytest.raises(PaError) as caught:
        approvals.issue_proposal_button(rig.ctx, chat.proposal.action_id, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    proposal = waiting_move(rig)
    with pytest.raises(PaError) as terminal:
        approvals.issue_proposal_button(CLI, proposal.proposal.action_id, rig.w.clock.now())
    assert terminal.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(rig.w.store, "confirmation_tokens") == 0


def test_the_token_is_bound_to_the_owner_chat_and_cannot_be_spent_at_the_terminal(
    rig: TapRig,
) -> None:
    proposal = waiting_move(rig)
    approvals = ApprovalService(rig.w.store)
    token = approvals.issue_proposal_button(WORKER, proposal.proposal.action_id, rig.w.clock.now())
    with pytest.raises(PaError) as caught:
        approvals.consume_confirmation(CLI, token, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(rig.w.store, proposal.proposal.action_id) == "awaiting_approval"
    receipt = approvals.consume_confirmation(rig.ctx, token, rig.w.clock.now())
    assert receipt.state is ActionState.READY


def test_the_presenter_shows_a_background_proposal_once(rig: TapRig) -> None:
    proposal = waiting_move(rig)
    port = TelegramConfirmations(WORKER, rig.w.store, rig.adapter, rig.w.clock)
    request = confirmation_request(proposal)
    first, second = port.present(request), port.present(request)
    assert first.status is second.status
    assert len(rig.fake.sent) == 1 and "reply_markup" in rig.fake.sent[0]
    assert count(rig.w.store, "confirmation_tokens") == 1


def extend_life(rig: TapRig, action_id: str, hours: int) -> None:
    """Give a stored proposal a longer window than the ten minutes of today's policy, as a future
    policy change (or a reissue) would, so the token's own life is what the test measures."""
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET expires_at = ? WHERE action_id = ?",
            (to_text(rig.w.clock.now() + timedelta(hours=hours)), action_id),
        )


def test_a_tap_two_hours_later_approves_while_the_action_is_still_valid(rig: TapRig) -> None:
    proposal = waiting_move(rig)
    action_id = proposal.proposal.action_id
    extend_life(rig, action_id, 3)
    approvals = ApprovalService(rig.w.store)
    token = approvals.issue_proposal_button(WORKER, action_id, rig.w.clock.now())
    rig.w.clock.advance(timedelta(hours=2))
    receipt = approvals.consume_confirmation(rig.ctx, token, rig.w.clock.now())
    assert receipt.state is ActionState.READY
    assert count(rig.w.store, "approval_decisions", "action_id = ?", action_id) == 1


def test_an_expired_token_is_spent_and_leaves_the_typed_approve_working(rig: TapRig) -> None:
    proposal = waiting_move(rig)
    action_id = proposal.proposal.action_id
    extend_life(rig, action_id, 3)
    approvals = ApprovalService(rig.w.store)
    token = approvals.issue_proposal_button(WORKER, action_id, rig.w.clock.now())
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE confirmation_tokens SET expires_at = ?",
            (to_text(rig.w.clock.now() + timedelta(minutes=1)),),
        )
    rig.w.clock.advance(timedelta(minutes=5))
    with pytest.raises(PaError) as caught:
        approvals.consume_confirmation(rig.ctx, token, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(rig.w.store, action_id) == "awaiting_approval"
    receipt = rig.w.approvals.record(rig.w.ctx, approve(rig.w, proposal), rig.w.clock.now())
    assert receipt.state is ActionState.READY


def test_a_reissue_voids_the_open_button_token(rig: TapRig) -> None:
    proposal = waiting_move(rig)
    action_id = proposal.proposal.action_id
    approvals = ApprovalService(rig.w.store)
    token = approvals.issue_proposal_button(WORKER, action_id, rig.w.clock.now())
    approvals.reissue(CLI, action_id, rig.w.clock.now())
    with pytest.raises(PaError) as caught:
        approvals.consume_confirmation(rig.ctx, token, rig.w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(rig.w.store, action_id) == "awaiting_approval"
    assert count(rig.w.store, "approval_decisions", "action_id = ?", action_id) == 0
