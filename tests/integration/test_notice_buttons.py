"""S0b: an owner notice may carry up to three buttons and a task ref, and a tap or a swipe-reply
finds its notice again (D4.17 reads these)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.actions.notice_buttons import ButtonKind, NoticeButton, with_buttons
from pa.core.models import ActionState, DispatchOutcome, TrustedChannel
from pa.core.results import ErrorCategory, PaError
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    World,
    build_world,
    bump_revision,
    count,
    ctx,
    notice_payload,
    rows,
)

BUTTONS = (
    NoticeButton(ButtonKind.DONE, "tk_done_1"),
    NoticeButton(ButtonKind.LATER, "tk_later_1"),
    NoticeButton(ButtonKind.WHY, "tk_why_1"),
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def propose_notice(w: World, text: str = "Synthetic reminder", **kwargs):
    base = notice_payload(w, text, pinned=kwargs.pop("pinned", False))
    payload = with_buttons(base, BUTTONS) if kwargs.pop("buttons", True) else base
    return w.actions.propose(w.ctx, payload, intent_key=f"n:{text}", now=w.clock.now(), **kwargs)


def test_a_tap_finds_its_notice_and_its_button_from_the_stored_action(w: World) -> None:
    proposed = propose_notice(w)
    found = w.actions.find_by_button(w.ctx, "tk_later_1")
    assert found is not None
    action, button = found
    assert action.action_id == proposed.proposal.action_id
    assert button == NoticeButton(ButtonKind.LATER, "tk_later_1")
    assert w.actions.find_by_button(w.ctx, "tk_nothing") is None
    assert w.actions.find_by_button(ctx(OTHER), "tk_later_1") is None  # another owner's tap


def test_a_redacted_notice_no_longer_answers_a_tap(w: World) -> None:
    propose_notice(w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET state = 'confirmed', payload_json = NULL, preview = NULL,"
            " redacted = 1"
        )
    assert w.actions.find_by_button(w.ctx, "tk_done_1") is None


def test_a_notice_with_buttons_is_sent_once_and_its_message_finds_the_notice_again(
    w: World,
) -> None:
    proposed = propose_notice(w, task_ref="obl_task_42")
    assert proposed.state is ActionState.READY and proposed.proposal.task_ref == "obl_task_42"
    result = w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.channel, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert len(w.channel.log) == 1 and w.channel.log[0].text == "Synthetic reminder"
    sent = rows(w.store, "SELECT provider_message_id FROM sent_messages")[0]["provider_message_id"]

    reply_to = w.actions.find_by_sent_message(w.ctx, CONTROL_CONN, CONTROL_CHAT, sent)
    assert reply_to is not None and reply_to.action_id == proposed.proposal.action_id
    assert reply_to.task_ref == "obl_task_42"
    assert w.actions.find_by_sent_message(w.ctx, CONTROL_CONN, CONTROL_CHAT, "other") is None
    assert w.actions.find_by_sent_message(w.ctx, CONTROL_CONN, "chat_elsewhere", sent) is None
    assert w.actions.find_by_sent_message(ctx(OTHER), CONTROL_CONN, CONTROL_CHAT, sent) is None


def test_the_task_ref_defaults_to_the_pinned_obligation_and_never_changes(w: World) -> None:
    pinned = propose_notice(w, "pinned one", pinned=True, buttons=False)
    assert pinned.proposal.task_ref == w.obligation_id
    unpinned = propose_notice(w, "plain one", buttons=False)
    assert unpinned.proposal.task_ref is None
    stored = w.actions.get(w.ctx, pinned.proposal.action_id)
    assert stored is not None and stored.task_ref == w.obligation_id
    with w.store.writer.transaction() as conn, pytest.raises(Exception, match="cannot be changed"):
        conn.execute("UPDATE actions SET task_ref = 'obl_other'")


def test_a_task_ref_survives_a_revision_that_cancels_a_pinned_notice(w: World) -> None:
    pinned = propose_notice(w, "pinned", pinned=True, buttons=False)
    kept = propose_notice(w, "ref only", task_ref=w.obligation_id, buttons=False)
    bump_revision(w)
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, pinned.proposal.action_id, w.channel, w.clock.now())
    assert caught.value.category is ErrorCategory.STALE_REVISION  # the pin cancels it
    result = w.outbox.dispatch(w.ctx, kept.proposal.action_id, w.channel, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED  # a ref names the task, it does not pin


def test_a_malformed_or_foreign_buttons_argument_is_refused_and_nothing_is_stored(
    w: World,
) -> None:
    good = notice_payload(w)
    cases = [
        good.model_copy(update={"arguments": {**good.arguments, "buttons": "[]"}}),
        good.model_copy(update={"arguments": {**good.arguments, "buttons": "not json"}}),
        good.model_copy(update={"arguments": {**good.arguments, "buttons": 3}}),
        good.model_copy(update={"arguments": {**good.arguments, "url": "https://example.test"}}),
        good.model_copy(update={"arguments": {"text": "no template"}}),
    ]
    for payload in cases:
        with pytest.raises(PaError) as caught:
            w.actions.propose(w.ctx, payload, intent_key="n:bad", now=w.clock.now())
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "actions") == 0


def test_a_calendar_payload_cannot_smuggle_a_buttons_argument(w: World) -> None:
    from tests.integration.d6_support import move_payload

    move = move_payload(w)
    smuggled = move.model_copy(
        update={
            "arguments": {
                **move.arguments,
                "buttons": with_buttons(notice_payload(w), BUTTONS).arguments["buttons"],
            }
        }
    )
    with pytest.raises(PaError) as caught:
        w.actions.propose(w.ctx, smuggled, intent_key="m:1", now=w.clock.now())
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_the_chat_channel_is_not_needed_to_look_a_tap_up(w: World) -> None:
    propose_notice(w)
    for channel in (TrustedChannel.OWNER_CHAT, TrustedChannel.CLI, TrustedChannel.WORKER):
        assert w.actions.find_by_button(ctx(OWNER, channel), "tk_why_1") is not None
