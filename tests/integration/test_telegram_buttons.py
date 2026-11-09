"""D4.17a acceptance: inline buttons on notices, taps, confirmations and swipe-reply context,
end to end over a real database, the fake Bot API and the fake calendar. Synthetic data only.

Each test names the behaviour of the brief it proves; the failure shapes (a stranger's tap, an
unknown, expired or reused token, a tap on the wrong message) change nothing and are answered
once with a fixed symbol.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.notice_buttons import ButtonKind
from pa.channel.button_tap import TapAnswer
from pa.channel.confirmations import ConfirmationStatus, confirmation_request
from pa.channel.inbound import LoopOutcome
from pa.channel.new_task_notices import NEW_TASK_TEMPLATE, deliver_new_task_notices
from pa.channel.notifications import ReminderReport, notify_owner_payload
from pa.channel.owner_text import task_handle
from pa.channel.previews import render_new_task_notice
from pa.channel.reply_context import QuotedReplies, task_ref_for_question
from pa.channel.telegram import DropReason, map_update
from pa.channel.transport_language import TransportLanguages
from pa.core.models import (
    ActionState,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    TimeWindow,
    normalise_when,
)
from pa.db.codec import to_text
from pa.obligations.service import ObligationService
from tests.integration.d6_support import (
    FAMILY,
    OWNER,
    SOURCE_CONN,
    T0,
    _evidence,  # pyright: ignore[reportPrivateUsage] - the world's own synthetic evidence
    action_state,
    count,
    rows,
)
from tests.integration.tap_support import (
    BINDING,
    CONN,
    FIRST_MESSAGE_ID,
    TapRig,
    build_tap_rig,
    calendar_creates,
    notice_buttons_of,
)
from tests.integration.telegram_support import (
    GROUP_ID,
    OTHER_USER_ID,
    USER_ID,
    message,
    update,
    user,
)

OK, NO, WORKING = TapAnswer.OK.value, TapAnswer.NO.value, TapAnswer.WORKING.value
KIND = ButtonKind


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path)
    yield built
    assert built.fake.violations == []
    built.close()


def task_state(rig: TapRig) -> str:
    task = rig.w.obligations.get_obligation(rig.w.ctx, rig.w.obligation_id)
    assert task is not None
    return task.state.value


def answers(rig: TapRig) -> list[str]:
    return [body["text"] for body in rig.fake.answers]


def reminder_tokens(rig: TapRig) -> dict[ButtonKind, str]:
    assert rig.deliver_reminder().delivered == 1
    return rig.buttons_on()


def removed_keyboard(message_id: int = FIRST_MESSAGE_ID) -> dict[str, object]:
    return {"chat_id": USER_ID, "message_id": message_id, "reply_markup": {"inline_keyboard": []}}


# --- notices carry buttons -----------------------------------------------------------------------


def test_a_reminder_carries_done_later_and_why_with_short_opaque_tokens(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)

    assert set(tokens) == {KIND.DONE, KIND.LATER, KIND.WHY}
    (row,) = rig.fake.sent[0]["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for b in row] == [
        tokens[k] for k in (KIND.DONE, KIND.LATER, KIND.WHY)
    ]
    assert all(len(b["callback_data"].encode()) <= 64 for b in row)
    assert [b["text"] for b in row] == ["\u2705", "\u23f0", "\u2139\ufe0f"]  # symbols, no words
    # No token carries the task, a hash or a nonce.
    assert all(rig.w.obligation_id not in t and "sha256" not in t for t in tokens.values())


def test_delivering_the_same_reminder_again_sends_and_stores_nothing_more(rig: TapRig) -> None:
    reminder_tokens(rig)
    assert rig.deliver_reminder() == ReminderReport()
    assert len(rig.fake.sent) == 1 and count(rig.w.store, "actions") == 1


def test_a_new_task_notice_carries_done_later_why_and_an_invitation_accept_dismiss_why(
    rig: TapRig,
) -> None:
    sent = deliver_new_task_notices(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert sent.delivered == 1
    assert [b.kind for b in notice_buttons_of(rig, 0)] == [KIND.DONE, KIND.LATER, KIND.WHY]

    invited = invite(rig)
    sent = deliver_new_task_notices(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert sent.delivered == 1
    assert [b.kind for b in notice_buttons_of(rig, 1)] == [KIND.ACCEPT, KIND.DISMISS, KIND.WHY]
    assert task_handle(invited) in rig.fake.sent[1]["text"]


def invite(rig: TapRig) -> str:
    """A second obligation, only invited: `proposed` until the owner decides."""
    with rig.w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_invite', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = rig.w.obligations.create_or_link(
        rig.w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_invite",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.MEETING,
            state=ObligationState.PROPOSED,
            tentative=True,
            title="Dana invites you to a synthetic dinner",
            due=TimeWindow(start_day=date(2026, 10, 30), zone="Europe/Brussels", uncertain=False),
            when_key=normalise_when("dinner"),
            evidence=(_evidence(3),),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    return str(result.obligation_id)


# --- taps ----------------------------------------------------------------------------------------


def test_done_completes_the_task_answers_once_and_removes_the_keyboard(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)

    rig.tap(tokens[KIND.DONE])
    rig.poll()

    assert task_state(rig) == "closed"
    assert answers(rig) == [OK] and rig.fake.count("answerCallbackQuery") == 1
    assert rig.fake.keyboards == [removed_keyboard()]
    assert rig.poller.stats.taps == 1


def test_later_moves_the_reminder_to_the_next_digest_hour_and_the_new_one_has_new_buttons(
    rig: TapRig,
) -> None:
    tokens = reminder_tokens(rig)

    rig.tap(tokens[KIND.LATER])
    rig.poll()

    assert task_state(rig) == "active"
    assert answers(rig) == [OK] and rig.fake.keyboards == [removed_keyboard()]
    (pending,) = (
        j
        for j in rig.w.store.jobs.list_jobs(rig.w.ctx)
        if j.kind.value == "obligation_reminder" and j.state.value == "pending"
    )
    # 08:00 Brussels (CET), the first digest hour an hour or more after the tap (25 Oct 07:00Z).
    assert pending.run_at == datetime(2026, 10, 26, 7, 0, tzinfo=UTC)
    assert rig.deliver_reminder() == ReminderReport()  # not yet
    rig.w.clock.set_wall(pending.run_at)
    assert rig.deliver_reminder().delivered == 1
    again = rig.buttons_on(FIRST_MESSAGE_ID + 1)
    assert set(again) == set(tokens) and all(again[k] != tokens[k] for k in tokens)


def test_a_second_later_tap_on_the_same_notice_changes_nothing(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)
    for _ in range(2):
        rig.tap(tokens[KIND.LATER])
        rig.poll()

    assert answers(rig) == [OK, NO]
    pending = [
        j
        for j in rig.w.store.jobs.list_jobs(rig.w.ctx)
        if j.kind.value == "obligation_reminder" and j.state.value == "pending"
    ]
    assert len(pending) == 1


def test_why_sends_the_same_evidence_text_as_the_why_command_and_keeps_the_other_buttons(
    rig: TapRig,
) -> None:
    tokens = reminder_tokens(rig)
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.WHY,
        channel=rig.ctx.channel,
        provider_message_id="pm_expected",
        received_at=rig.w.clock.now(),
        argument=rig.w.obligation_id,
    )
    expected = rig.handler.handle(rig.ctx, command, rig.w.clock.now()).reply

    rig.tap(tokens[KIND.WHY])
    rig.poll()

    assert rig.fake.sent[1]["text"] == expected and expected.startswith(
        "\u2139\ufe0f Why this task"
    )
    assert task_state(rig) == "active"
    assert answers(rig) == [OK]
    (row,) = rig.fake.keyboards[0]["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for b in row] == [tokens[KIND.DONE], tokens[KIND.LATER]]

    rig.tap(tokens[KIND.WHY])  # the same button again: the evidence is not sent twice
    rig.poll()
    assert len(rig.fake.sent) == 2 and answers(rig) == [OK, NO]


# --- taps that change nothing --------------------------------------------------------------------


def test_a_tap_from_another_user_or_another_chat_is_dropped_unanswered(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)

    rig.tap(tokens[KIND.DONE], sender=user(OTHER_USER_ID))
    rig.tap(tokens[KIND.DONE], chat_id=GROUP_ID, chat_type="supergroup")
    rig.tap(tokens[KIND.DONE], sender=user(is_bot=True))
    rig.poll()

    assert task_state(rig) == "active"
    assert rig.fake.answers == [] and rig.fake.keyboards == []
    dropped = rig.poller.stats.dropped
    assert (dropped[DropReason.WRONG_USER], dropped[DropReason.NOT_PRIVATE]) == (1, 1)
    assert dropped[DropReason.BOT_SENDER] == 1 and rig.poller.stats.taps == 0


@pytest.mark.parametrize("data", ["unknown_token_0123456789", "x" * 65, "has space", "tok:en", "é"])
def test_an_unknown_or_malformed_token_changes_nothing_and_is_answered_once(
    rig: TapRig, data: str
) -> None:
    reminder_tokens(rig)
    before = count(rig.w.store, "actions"), count(rig.w.store, "jobs")

    rig.tap(data)
    rig.poll()

    assert task_state(rig) == "active"
    assert answers(rig) == [NO]
    assert (count(rig.w.store, "actions"), count(rig.w.store, "jobs")) == before


def test_an_expired_notice_token_changes_nothing(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)
    rig.w.clock.advance(timedelta(days=3))

    rig.tap(tokens[KIND.DONE])
    rig.poll()

    assert task_state(rig) == "active" and answers(rig) == [NO]


def test_a_reused_done_token_changes_nothing_the_second_time(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)
    for _ in range(2):
        rig.tap(tokens[KIND.DONE])
        rig.poll()

    assert answers(rig) == [OK, NO]
    assert rig.fake.count("answerCallbackQuery") == 2  # once per tap, never twice for one tap


def test_a_token_pressed_on_a_message_that_is_not_its_notice_changes_nothing(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)

    rig.tap(tokens[KIND.DONE], message_id=FIRST_MESSAGE_ID + 50)
    rig.poll()

    assert task_state(rig) == "active" and answers(rig) == [NO]


def test_a_tap_when_the_task_is_already_closed_changes_nothing(rig: TapRig) -> None:
    tokens = reminder_tokens(rig)
    task = ObligationService(rig.w.store).get_obligation(rig.w.ctx, rig.w.obligation_id)
    assert task is not None
    rig.w.obligations.complete_by_owner(
        rig.ctx,
        task.obligation_id,
        expected_revision=task.revision,
        receipt_key="k",
        now=rig.w.clock.now(),
    )

    rig.tap(tokens[KIND.LATER])
    rig.poll()

    assert answers(rig) == [NO]
    assert not [
        j
        for j in rig.w.store.jobs.list_jobs(rig.w.ctx)
        if j.kind.value == "obligation_reminder" and j.state.value == "pending"
    ]


# --- confirmations -------------------------------------------------------------------------------


def test_a_confirmation_is_shown_as_confirm_and_cancel_and_nothing_happens_before_a_tap(
    rig: TapRig,
) -> None:
    proposed = rig.tainted_create()
    assert proposed.state is ActionState.AWAITING_APPROVAL

    result = rig.confirmations().present(confirmation_request(proposed))

    assert result.status is ConfirmationStatus.ASKED
    assert result.line == f"\U0001f449 Needs confirmation: {proposed.proposal.preview}"
    assert rig.fake.sent[0]["text"] == (
        "\U0001f4c5 Add to your calendar?\nDentist\n2026-10-30 15:00\u201316:00"
    )
    tokens = rig.buttons_on()
    assert set(tokens) == {KIND.CONFIRM, KIND.CANCEL}
    assert all(len(t.encode()) <= 64 for t in tokens.values())
    assert calendar_creates(rig) == 0


def test_asking_twice_shows_one_notice_and_leaves_the_first_token_valid(rig: TapRig) -> None:
    proposed = rig.tainted_create()
    request = confirmation_request(proposed)
    rig.confirmations().present(request)
    again = rig.confirmations().present(request)

    assert again.status is ConfirmationStatus.ASKED and len(rig.fake.sent) == 1
    rig.tap(rig.buttons_on()[KIND.CONFIRM])
    rig.poll()
    assert calendar_creates(rig) == 1


def test_confirm_dispatches_the_change_once_and_reports_the_code_line(rig: TapRig) -> None:
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))
    confirm = rig.buttons_on()[KIND.CONFIRM]

    rig.tap(confirm)
    rig.poll()

    assert calendar_creates(rig) == 1
    assert action_state(rig.w.store, proposed.proposal.action_id) == "confirmed"
    assert rig.fake.sent[-1]["text"] == "\u2705 Added: Dentist \u00b7 2026-10-30 15:00\u201316:00"
    # The callback is answered first ("working"), once; the result follows as a message.
    assert answers(rig) == [WORKING] and rig.fake.keyboards == [removed_keyboard()]

    rig.tap(confirm)  # reused: nothing is sent to the calendar or to the chat again
    rig.poll()
    assert calendar_creates(rig) == 1 and answers(rig) == [WORKING, NO]
    assert len(rig.fake.sent) == 2


def test_cancel_declines_the_change_and_the_confirm_button_then_does_nothing(rig: TapRig) -> None:
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))
    tokens = rig.buttons_on()

    rig.tap(tokens[KIND.CANCEL])
    rig.poll()

    assert answers(rig) == [OK] and rig.fake.keyboards == [removed_keyboard()]
    assert action_state(rig.w.store, proposed.proposal.action_id) == "denied"
    rig.tap(tokens[KIND.CONFIRM])
    rig.poll()
    assert calendar_creates(rig) == 0 and answers(rig) == [OK, NO]


def test_an_expired_confirmation_token_dispatches_nothing(rig: TapRig) -> None:
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))
    confirm = rig.buttons_on()[KIND.CONFIRM]
    rig.w.clock.advance(timedelta(minutes=11))

    rig.tap(confirm)
    rig.poll()

    assert calendar_creates(rig) == 0 and answers(rig) == [NO]
    assert action_state(rig.w.store, proposed.proposal.action_id) == "expired"
    assert (
        count(rig.w.store, "dispatch_attempts", "action_id = ?", proposed.proposal.action_id) == 0
    )


def test_a_confirm_tap_from_another_user_is_dropped_and_the_token_stays_unspent(
    rig: TapRig,
) -> None:
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))
    confirm = rig.buttons_on()[KIND.CONFIRM]

    rig.tap(confirm, sender=user(OTHER_USER_ID))
    rig.poll()
    assert calendar_creates(rig) == 0 and rig.fake.answers == []

    rig.tap(confirm)
    rig.poll()
    assert calendar_creates(rig) == 1


def test_without_a_calendar_writer_a_confirm_tap_consumes_nothing(tmp_path: Path) -> None:
    built = build_tap_rig(tmp_path, effects=False)
    try:
        proposed = built.tainted_create()
        built.confirmations().present(confirmation_request(proposed))

        built.tap(built.buttons_on()[KIND.CONFIRM])
        built.poll()

        assert answers(built) == [NO] and calendar_creates(built) == 0
        assert built.fake.keyboards == []  # nothing was spent: the buttons stay
        assert action_state(built.w.store, proposed.proposal.action_id) == "awaiting_approval"
        (token,) = rows(built.w.store, "SELECT outcome FROM confirmation_tokens")
        assert token["outcome"] is None
    finally:
        built.close()


# --- swipe-reply context --------------------------------------------------------------------------


def stored(rig: TapRig, provider_message_id: str) -> bool:
    found = rig.log.find_message(
        rig.ctx, connection_id=str(CONN), provider_message_id=provider_message_id
    )
    return found is not None


def reply_task(rig: TapRig, provider_message_id: str) -> str | None:
    return task_ref_for_question(
        rig.ctx,
        rig.w.store,
        rig.w.clock,
        connection_id=str(CONN),
        chat_id=str(USER_ID),
        provider_message_id=provider_message_id,
    )


def test_a_swipe_reply_to_a_reminder_is_stored_with_the_notices_task(rig: TapRig) -> None:
    reminder_tokens(rig)

    reply = rig.say("done", reply_to_message={"message_id": FIRST_MESSAGE_ID})
    rig.poll()

    assert rig.poller.results[-1].outcome is LoopOutcome.QUEUED
    assert stored(rig, reply)
    assert reply_task(rig, reply) == rig.w.obligation_id


def test_a_question_that_quoted_nothing_has_no_task(rig: TapRig) -> None:
    reminder_tokens(rig)
    plain = rig.say("what is next?")
    rig.poll()

    assert stored(rig, plain) and reply_task(rig, plain) is None


def test_a_reply_to_one_of_johns_answers_is_a_question_with_no_task(rig: TapRig) -> None:
    reminder_tokens(rig)
    rig.say("/status")
    rig.poll()  # John's reply is the second message he sent
    reply = rig.say("and tomorrow?", reply_to_message={"message_id": FIRST_MESSAGE_ID + 1})
    rig.poll()

    assert rig.poller.results[-1].outcome is LoopOutcome.QUEUED
    assert stored(rig, reply) and reply_task(rig, reply) is None


@pytest.mark.parametrize(
    "extra",
    [
        {"reply_to_message": {"message_id": 4242}},  # a message John AI did not send
        {"reply_to_message": {"message_id": FIRST_MESSAGE_ID}, "forward_origin": {"type": "user"}},
        {"external_reply": {"origin": {"type": "user"}}},  # a reply of some other kind
        {"quote": {"text": "x", "position": 0}},
    ],
    ids=["unknown message", "forwarded", "external reply", "quote"],
)
def test_a_reply_to_anything_else_is_refused_and_gives_no_context(
    rig: TapRig, extra: dict[str, object]
) -> None:
    reminder_tokens(rig)

    reply = rig.say("done", **extra)
    rig.poll()

    assert not stored(rig, reply) and reply_task(rig, reply) is None
    assert task_state(rig) == "active"
    assert rig.poller.results[-1].refused


def test_a_command_inside_a_swipe_reply_is_still_not_a_command(rig: TapRig) -> None:
    reminder_tokens(rig)

    reply = rig.say(
        f"/done {rig.w.obligation_id}", reply_to_message={"message_id": FIRST_MESSAGE_ID}
    )
    rig.poll()

    assert task_state(rig) == "active" and not stored(rig, reply)
    assert rig.poller.results[-1].refused


def test_a_typed_yes_in_a_reply_to_a_confirmation_approves_nothing(rig: TapRig) -> None:
    proposed = rig.tainted_create()
    rig.confirmations().present(confirmation_request(proposed))

    reply = rig.say("yes", reply_to_message={"message_id": FIRST_MESSAGE_ID})
    rig.poll()

    # AD-30: "yes" is text for the chat agent, stored as a question like any other (D4.17c); it
    # confirms nothing, because only the button token or the exact line does.
    assert calendar_creates(rig) == 0 and stored(rig, reply)
    assert action_state(rig.w.store, proposed.proposal.action_id) == "awaiting_approval"


def test_the_same_reply_delivered_twice_records_its_quote_once(rig: TapRig) -> None:
    reminder_tokens(rig)
    uid = rig.update_id()

    item = update(
        uid,
        message(
            uid + 1000, "later", date=rig.date, reply_to_message={"message_id": FIRST_MESSAGE_ID}
        ),
    )

    mapped = map_update(item, BINDING, CONN)
    assert not isinstance(mapped, DropReason)

    rig.loop.process(mapped)
    rig.loop.process(mapped)

    assert count(rig.w.store, "owner_command_receipts", "message_key LIKE 'quote%'") == 1
    assert (
        QuotedReplies(rig.w.store, rig.w.clock).quoted(
            rig.ctx,
            connection_id=str(CONN),
            chat_id=str(USER_ID),
            provider_message_id=mapped.provider_message_id,
        )
        == f"{USER_ID}:{FIRST_MESSAGE_ID}"
    )


# --- the sender's language ------------------------------------------------------------------------


def test_the_language_code_is_kept_per_message_and_is_unknown_after_a_restart(rig: TapRig) -> None:
    portuguese = rig.say("ola", sender={**user(), "language_code": "pt-BR"})
    unknown = rig.say("hello")
    stranger_text = rig.say("hola", sender={**user(OTHER_USER_ID), "language_code": "es"})
    rig.poll()

    languages = rig.poller.languages
    assert languages.lookup(portuguese) == "pt"
    assert languages.lookup(unknown) is None  # no code sent: unknown stays unknown
    assert languages.lookup(stranger_text) is None  # dropped before anything was read
    assert TransportLanguages().lookup(portuguese) is None  # a restart forgets


def test_a_notice_stored_before_buttons_existed_is_resumed_as_it_was_stored(rig: TapRig) -> None:
    obligation = rig.w.obligations.get_obligation(rig.w.ctx, rig.w.obligation_id)
    assert obligation is not None
    plain = notify_owner_payload(
        OWNER,
        target=rig.adapter.chat_id,
        text=render_new_task_notice(obligation).text,
        template=NEW_TASK_TEMPLATE,
        obligation_id=obligation.obligation_id,
        obligation_revision=obligation.revision,
    )
    proposed = rig.w.actions.propose(
        rig.w.ctx,
        plain,
        intent_key=f"new_task:{obligation.obligation_id}:{obligation.revision}",
        now=rig.w.clock.now(),
        target_connection_id=CONN,
    )
    assert proposed.state is ActionState.READY  # ... and the process stopped before it was sent

    report = deliver_new_task_notices(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)

    assert report.delivered == 1 and report.failed == 0
    assert "reply_markup" not in rig.fake.sent[0] and count(rig.w.store, "actions") == 1


def test_a_tap_handler_with_an_empty_writer_map_consumes_nothing(tmp_path: Path) -> None:
    """Fixture mode passes an empty adapter map; a confirm tap must behave as with none."""
    built = build_tap_rig(tmp_path, effects={})
    try:
        proposed = built.tainted_create()
        built.confirmations().present(confirmation_request(proposed))

        built.tap(built.buttons_on()[KIND.CONFIRM])
        built.poll()

        assert answers(built) == [NO] and calendar_creates(built) == 0
        assert action_state(built.w.store, proposed.proposal.action_id) == "awaiting_approval"
    finally:
        built.close()
