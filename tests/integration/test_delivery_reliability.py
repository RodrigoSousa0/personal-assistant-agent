"""DR1b: owner messages survive outages, a token fix reaches every cache, the reconciler never
starves (findings F2, F3, F9 and F10 of the 18 November deep review).

Offline: the real Telegram adapter over `httpx.MockTransport`, the real outbox and delivery passes,
`VirtualClock`. A real Telegram connection drop was NOT tested, only a fake that raises
`httpx.ConnectError`.

Acceptance numbers in the test names follow `docs/slices/DR1b-delivery-reliability.md`.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

import pa.ops.runtime as runtime_module
from pa.actions.adapters import FakeOwnerChannel, send_hold
from pa.actions.notice_buttons import CONFIRMATION_TEMPLATE
from pa.actions.outbox import Outbox
from pa.channel.confirmations import ConfirmationStatus
from pa.channel.inbound import HeldReplyReport, LoopOutcome, deliver_held_replies
from pa.channel.new_task_notices import NewTaskReport, deliver_new_task_notices
from pa.channel.notifications import (
    MAX_ATTEMPTS,
    ReminderReport,
    deliver_due_reminders,
    notify_owner_payload,
)
from pa.channel.prepared_notices import APPROVAL_TEMPLATE
from pa.channel.quiet_hours import QuietHours, QuietHoursAdapter
from pa.channel.status import read_status
from pa.channel.telegram import (
    HOLD_OFFLINE,
    HOLD_STOPPED,
    HOLD_VOICE,
    TelegramApiError,
    TelegramChannel,
)
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.ops.runtime import RECONCILE_BATCH
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    World,
    action_state,
    approve,
    approved_move,
    build_world,
    count,
    move_payload,
    rows,
)
from tests.integration.telegram_support import (
    TOKEN,
    FakeTelegram,
    failure,
    raise_error,
)
from tests.integration.test_new_task_notice import invite
from tests.integration.test_run_supervisor import FakeChannel, VirtualTime, make_rig, running
from tests.integration.test_telegram_loop import BINDING, Rig, build_rig
from tests.integration.test_telegram_resilience import (
    propose_notice,
    reminder_job,
    telegram_adapter,
)

OFFLINE = raise_error(lambda r: httpx.ConnectError("synthetic refusal", request=r))


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    built.client.close()
    built.w.store.close()


def attempt_rows(w: World) -> int:
    return count(w.store, "dispatch_attempts")


def with_attempts(adapter: Any, w: World) -> None:
    """What production wires in `build_telegram_channel`: the claimed action's attempt number,
    read from the row (never an in-memory counter, so a restart cannot cost a notice)."""
    adapter.set_attempt_reader(
        lambda action_id: int(
            rows(w.store, "SELECT attempts FROM actions WHERE action_id = ?", action_id)[0][0]
        )
    )


def refused_poll() -> TelegramApiError:
    return TelegramApiError(ErrorCategory.SOURCE_UNAVAILABLE, "synthetic", not_connected=True)


# --- typed flags ----------


@pytest.mark.parametrize(
    ("error", "flag"),
    [
        (lambda r: httpx.ConnectError("x", request=r), "not_connected"),
        (lambda r: httpx.ConnectTimeout("x", request=r), "not_connected"),
        (lambda r: httpx.PoolTimeout("x", request=r), "not_connected"),
        (lambda r: httpx.ReadTimeout("x", request=r), None),
    ],
)
def test_a_connection_that_never_opened_is_flagged_and_a_read_timeout_is_not(
    w: World, error: Any, flag: str | None
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["getMe"] = raise_error(error)
    with pytest.raises(TelegramApiError) as caught:
        adapter._client.get_me()  # pyright: ignore[reportPrivateUsage] - the client under test
    assert caught.value.not_connected is (flag == "not_connected")
    assert caught.value.token_rejected is False


@pytest.mark.parametrize(
    ("answer", "rejected"),
    [
        (lambda _r: failure(401), True),
        (lambda _r: failure(404), True),  # Telegram's own error body
        (lambda _r: httpx.Response(404, text="not telegram"), False),
        (lambda _r: failure(403, "Forbidden: something else"), False),
    ],
)
def test_only_telegrams_own_401_or_404_is_a_rejected_token(
    w: World, answer: Any, rejected: bool
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["getMe"] = answer
    with pytest.raises(TelegramApiError) as caught:
        adapter._client.get_me()  # pyright: ignore[reportPrivateUsage] - the client under test
    assert caught.value.token_rejected is rejected
    assert caught.value.not_connected is False


# --- 1. a ten-minute outage ----------


def test_1_a_ten_minute_outage_with_no_poller_costs_one_attempt_and_the_probe_releases(
    w: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two new-task notices and one reminder are due and no poll runs at all. The first send
    discovers the outage (one attempt, one HTTP call). A window ending only makes a probe due; a
    failed probe re-arms the window and spends no attempt, and only a probe that answers lets
    sends through. Afterwards each message goes out exactly once."""
    invite(w)  # the second new-task notice
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.script["sendMessage"] = [OFFLINE]  # the first send meets the outage
    fake.script["getMe"] = [OFFLINE] * 40  # the probe finds the outage until it is cleared
    table = ["minute | attempt rows | sendMessage calls | getMe probes | messages sent"]

    def passes() -> None:
        deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)
        deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1")

    def row(minute: int) -> None:
        table.append(
            f"{minute} | {attempt_rows(w)} | {fake.count('sendMessage')}"
            f" | {fake.count('getMe')} | {len(fake.sent)}"
        )

    passes()
    assert (attempt_rows(w), fake.count("sendMessage")) == (1, 1)
    assert adapter.hold_reason() == HOLD_OFFLINE
    row(0)

    for minute in range(1, 11):
        w.clock.advance(timedelta(minutes=1))
        adapter.probe_if_due()  # the supervisor's outbox tick does this off the loop
        assert adapter.hold_reason() == HOLD_OFFLINE  # a window ending alone releases nothing
        passes()
        assert (attempt_rows(w), fake.count("sendMessage")) == (1, 1)
        row(minute)
    assert fake.sent == [] and fake.count("getMe") >= 3
    states = {r["state"] for r in rows(w.store, "SELECT state FROM actions")}
    assert states <= {"ready", "known_not_sent"}

    fake.script["getMe"].clear()  # the network is back
    minute = 10
    while adapter.hold_reason() is not None and minute < 40:
        minute += 1
        w.clock.advance(timedelta(minutes=1))
        adapter.probe_if_due()
    assert adapter.hold_reason() is None
    passes()
    row(minute)
    passes()  # a further pass sends nothing new
    assert len(fake.sent) == 3  # two notices and the reminder, once each
    assert count(w.store, "actions", "state = 'confirmed'") == 3
    assert attempt_rows(w) == 4  # one failed first attempt, then one per message
    with capsys.disabled():
        sys.stdout.write("\n".join(table) + "\n")


def test_1_a_failed_probe_spends_no_attempt_and_the_hold_hook_does_no_io(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.script["getMe"] = [OFFLINE]
    adapter.note_poll_refusal(refused_poll())
    w.clock.advance(timedelta(seconds=31))
    before = len(fake.requests)
    assert adapter.hold_reason() == HOLD_OFFLINE  # `hold_reason` is called on the event loop
    assert send_hold(adapter) == HOLD_OFFLINE
    assert len(fake.requests) == before  # it never touches the network, even with a probe due
    assert adapter.probe_if_due() is True and fake.count("getMe") == 1  # fails, re-arms
    assert adapter.hold_reason() == HOLD_OFFLINE and attempt_rows(w) == 0
    assert adapter.probe_if_due() is False  # not due again until the doubled window ends
    assert fake.count("getMe") == 1


# --- 2. the window ----------


def test_2_the_probe_window_doubles_to_ten_minutes_on_the_monotonic_clock(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.script["getMe"] = [OFFLINE] * 10
    adapter.note_poll_refusal(refused_poll())
    lengths: list[float] = []
    for _ in range(8):
        started = w.clock.monotonic()
        while not adapter.probe_due():
            w.clock.advance(timedelta(seconds=1))
            assert adapter.hold_reason() == HOLD_OFFLINE
        lengths.append(w.clock.monotonic() - started)
        adapter.probe_if_due()  # fails: the next window is double
    assert lengths == [30, 60, 120, 240, 480, 600, 600, 600]


def test_2_a_wall_clock_jump_changes_no_hold_and_only_an_answer_clears_it(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    adapter.note_poll_refusal(refused_poll())
    w.clock.set_wall(w.clock.now() + timedelta(hours=3))  # a DST fall-back or a manual change
    assert adapter.hold_reason() == HOLD_OFFLINE and not adapter.probe_due()
    w.clock.advance(timedelta(seconds=31))
    assert adapter.probe_due() and adapter.hold_reason() == HOLD_OFFLINE  # still held
    assert adapter.probe_if_due() and adapter.hold_reason() is None  # getMe answered
    adapter.note_poll_refusal(refused_poll())  # a new outage starts again at 30 s
    w.clock.advance(timedelta(seconds=29))
    assert not adapter.probe_due()


def test_2_a_refusal_during_the_window_does_not_double_it(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(refused_poll())
    for _ in range(5):
        adapter.note_poll_refusal(refused_poll())
    w.clock.advance(timedelta(seconds=31))
    assert adapter.probe_due()  # the first window, not a stretched one


def test_2_the_window_ending_does_not_release_a_send_a_probe_does(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.script["sendMessage"] = [OFFLINE]
    assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
        DispatchOutcome.KNOWN_NOT_SENT
    )
    assert adapter.hold_reason() == HOLD_OFFLINE
    w.clock.advance(timedelta(seconds=31))
    with pytest.raises(PaError):  # the window ended, but nothing proved Telegram is back
        w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert attempt_rows(w) == 1
    assert adapter.probe_if_due()
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert sent.outcome is DispatchOutcome.CONFIRMED and adapter.hold_reason() is None


def test_p1_a_poll_that_answers_clears_offline_and_stopped(w: World) -> None:
    """A successful `getUpdates` proves the token is valid and Telegram is reachable."""
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = lambda _r: failure(401)  # a send is refused while polls work
    w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
    assert adapter.hold_reason() == HOLD_STOPPED
    adapter.note_poll_refusal(refused_poll())
    adapter.note_poll_ok()  # the next good poll
    assert adapter.hold_reason() is None
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert sent.outcome is DispatchOutcome.CONFIRMED


def test_the_poller_tells_the_adapter_what_a_poll_found(rig: Rig) -> None:
    channel = TelegramChannel(
        client=rig.client,
        binding=BINDING,
        poller=rig.poller,
        adapter=rig.adapter,
        loop=cast(Any, None),
    )
    rig.fake.script["getUpdates"] = [OFFLINE]
    with pytest.raises(TelegramApiError):
        channel.poll_once(0)
    assert rig.adapter.hold_reason() == HOLD_OFFLINE
    rig.w.clock.advance(timedelta(seconds=31))
    assert channel.poll_once(0) == 0  # Telegram answered
    assert rig.adapter.hold_reason() is None


# --- 3. no hold after a request that was sent ----------


@pytest.mark.parametrize(
    "answer",
    [
        raise_error(lambda r: httpx.ReadTimeout("x", request=r)),
        lambda _r: httpx.Response(503, text="down"),
    ],
)
def test_3_a_read_timeout_or_a_5xx_stays_unknown_and_sets_no_hold(w: World, answer: Any) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = answer

    result = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert adapter.hold_reason() is None
    assert action_state(w.store, action_id) == "unknown"


# --- 4. a rejected token ----------


@pytest.mark.parametrize("answer", [lambda _r: failure(401), lambda _r: failure(404)])
def test_4_a_rejected_token_stops_sending_and_the_new_adapter_sends_once(
    w: World, answer: Any
) -> None:
    old_fake = FakeTelegram()
    old = telegram_adapter(w, old_fake)
    old_fake.next["sendMessage"] = answer

    first = deliver_new_task_notices(w.ctx, w.store, old, w.clock)

    assert first.known_not_sent == 1 and old.hold_reason() == HOLD_STOPPED
    spent = attempt_rows(w)
    old_fake.script["getMe"] = [lambda _r: failure(401)] * 5
    for _ in range(3):  # the stopped adapter is not asked again, however long it waits
        w.clock.advance(timedelta(minutes=20))
        old.probe_if_due()  # a probe with the same token is refused again: still stopped
        assert old.hold_reason() == HOLD_STOPPED
        assert deliver_new_task_notices(w.ctx, w.store, old, w.clock).held is True
    assert attempt_rows(w) == spent and old_fake.count("sendMessage") == 1
    assert old_fake.count("getMe") >= 1

    new_fake = FakeTelegram()  # the token was replaced and the channel reopened
    new = telegram_adapter(w, new_fake)
    done = deliver_new_task_notices(w.ctx, w.store, new, w.clock)

    assert done.delivered == 1 and len(new_fake.sent) == 1
    assert old_fake.count("sendMessage") == 1  # nothing more went through the old adapter
    assert count(w.store, "actions") == 1


def test_4_a_404_that_is_not_telegram_sets_offline_not_stopped(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = lambda _r: httpx.Response(404, text="a proxy answered")

    result = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert adapter.hold_reason() == HOLD_OFFLINE


def test_4_a_stopped_adapter_that_is_reused_can_be_released_explicitly(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(
        TelegramApiError(ErrorCategory.PERMISSION_DENIED, "x", token_rejected=True)
    )
    assert adapter.hold_reason() == HOLD_STOPPED
    adapter.clear_stopped()
    assert adapter.hold_reason() is None


def test_a_permission_refusal_that_is_not_the_token_is_not_a_stop(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(TelegramApiError(ErrorCategory.PERMISSION_DENIED, "wrong chat"))
    assert adapter.hold_reason() is None


# --- 5. the voice ----------


def test_5_a_silent_model_for_minutes_still_delivers_notice_and_reminder_once_in_code_text(
    w: World,
) -> None:
    """Voice unavailable for more than three minutes: a refusal on a non-final attempt stays
    `known_not_sent`; the send that would use the last attempt goes out as code wrote it."""
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    with_attempts(adapter, w)
    adapter.set_voice(lambda text, kind: (None, True))  # the model never answers
    reports = []
    reminders = []
    for _ in range(5):
        reports.append(deliver_new_task_notices(w.ctx, w.store, adapter, w.clock))
        reminders.append(deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1"))
        w.clock.advance(timedelta(minutes=6))  # past a reminder's lease
    assert sum(r.delivered for r in reports) == 1 and sum(r.failed for r in reports) == 0
    assert sum(r.delivered for r in reminders) == 1 and sum(r.failed for r in reminders) == 0
    assert len(fake.sent) == 2  # each exactly once
    assert not any(b["text"].startswith("John says") for b in fake.sent)
    assert adapter.voice_fallbacks == 2  # both went out as code wrote them, counted
    assert count(w.store, "actions", "state = 'confirmed'") == 2
    assert attempt_rows(w) == 6  # three attempts each; the third one sent


def test_5_a_voice_that_answers_on_a_later_attempt_still_speaks(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    with_attempts(adapter, w)
    answering = {"on": False}

    def voice(text: str, kind: str) -> tuple[str | None, bool]:
        return (f"John says: {text}", False) if answering["on"] else (None, True)

    adapter.set_voice(voice)
    action_id = propose_notice(w, adapter, template="reminder")
    first = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
    assert first.outcome is DispatchOutcome.KNOWN_NOT_SENT and fake.count("sendMessage") == 0
    assert adapter.hold_reason() is None  # the voice is not a hold: no global delay
    answering["on"] = True
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert sent.outcome is DispatchOutcome.CONFIRMED
    assert fake.sent[0]["text"].startswith("John says:")


def test_5_an_approval_request_and_a_chat_answer_are_not_held_while_the_voice_is_silent(
    w: World,
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    adapter.set_voice(lambda text, kind: (None, True))
    assert adapter.hold_reason() is None
    for template in ("owner_answer", APPROVAL_TEMPLATE, CONFIRMATION_TEMPLATE):
        action_id = propose_notice(w, adapter, f"text for {template}", template=template)
        assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
            DispatchOutcome.CONFIRMED
        )
    assert len(fake.sent) == 3


def test_5_an_exempt_notice_never_waits_for_the_voice_inside_execute(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    adapter.set_voice(lambda text, kind: (None, True))
    action_id = propose_notice(w, adapter, template="owner_answer")
    assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )


# --- 6. a real refusal until the cap ----------


def test_6_a_refused_notice_is_failed_at_the_cap_and_never_retried_after_it(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    for _ in range(5):
        fake.script.setdefault("sendMessage", []).append(lambda _r: failure(400, "bad"))

    reports = [deliver_new_task_notices(w.ctx, w.store, adapter, w.clock) for _ in range(5)]

    assert [r.known_not_sent for r in reports] == [1, 1, 0, 0, 0]
    assert [r.failed for r in reports] == [0, 0, 1, 0, 0]
    assert fake.count("sendMessage") == MAX_ATTEMPTS
    assert action_state(w.store, _only_action(w)) == "known_not_sent"  # and no longer retried


def _only_action(w: World) -> ActionId:
    (row,) = rows(w.store, "SELECT action_id FROM actions")
    return ActionId(row["action_id"])


# --- 8 to 11. held replies and answers ----------


def test_8_a_reply_that_met_a_cooldown_is_sent_once_after_it_and_a_replay_adds_none(
    rig: Rig,
) -> None:
    rig.adapter._note_refusal(  # pyright: ignore[reportPrivateUsage] - what a 429 on a notice does
        TelegramApiError(ErrorCategory.RATE_LIMITED, "x", retry_after=120)
    )
    item = rig.say(1, "/status")
    rig.poller.poll_once(0)

    assert rig.fake.sent == [] and rig.poller.results[-1].outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    (stored,) = rows(rig.w.store, "SELECT state FROM actions")
    assert stored["state"] == "ready"

    rig.w.clock.advance(timedelta(seconds=60))  # not before the cooldown ends
    assert deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock).held is True
    assert rig.fake.sent == []

    rig.w.clock.advance(timedelta(seconds=61))
    report = deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert report.sent == 1 and len(rig.fake.sent) == 1
    again = deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert again.sent == 0 and len(rig.fake.sent) == 1  # not twice

    (rig.files._dir / "offset").unlink()  # pyright: ignore[reportPrivateUsage] - lose the offset
    rig.fake.pending = [item]  # Telegram redelivers the same update
    rig.poller.poll_once(0)
    assert len(rig.fake.sent) == 1  # the replay gets no second reply


def test_8_a_reply_refused_for_real_is_retried_a_bounded_number_of_times(rig: Rig) -> None:
    for _ in range(5):
        rig.fake.script.setdefault("sendMessage", []).append(lambda _r: failure(400, "bad"))
    rig.say(1, "/status")
    rig.poller.poll_once(0)  # attempt 1: refused, `known_not_sent`
    reports = []
    for _ in range(4):
        rig.w.clock.advance(timedelta(seconds=11))  # past the grace of a just-touched reply
        reports.append(deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock))
    assert rig.fake.count("sendMessage") == MAX_ATTEMPTS  # then no more
    # P7: the scan that spends the last attempt reports a failure; later scans find nothing.
    assert [r.failed for r in reports] == [0, 1, 0, 0]


def test_8_a_reply_that_a_scan_just_proposed_is_left_to_its_own_loop(rig: Rig) -> None:
    """A `ready` reply younger than the grace period is still in the hands of the poller thread."""
    rig.adapter._note_refusal(  # pyright: ignore[reportPrivateUsage]
        TelegramApiError(ErrorCategory.RATE_LIMITED, "x", retry_after=1)
    )
    rig.say(1, "/status")
    rig.poller.poll_once(0)
    rig.w.clock.advance(timedelta(seconds=2))  # the cooldown is over, the reply is 2 s old
    assert deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock).sent == 0
    rig.w.clock.advance(timedelta(seconds=30))
    assert deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock).sent == 1


def test_10_a_reply_that_expired_or_lost_its_connection_during_the_hold_is_not_sent(
    w: World,
) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    payload = notify_owner_payload(
        OWNER, target=CONTROL_CHAT, text="a reply", template="owner_reply"
    )
    expired = w.actions.propose(
        w.ctx, payload, intent_key="r:expired", now=w.clock.now(), target_connection_id=CONTROL_CONN
    )
    w.clock.advance(timedelta(days=2))  # past the action's lifetime and the 60 minute cap
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 0 and report.dropped == 1
    assert adapter.log == []
    assert action_state(w.store, expired.proposal.action_id) == "cancelled"

    other = notify_owner_payload(OWNER, target=CONTROL_CHAT, text="b", template="owner_reply")
    paused = w.actions.propose(
        w.ctx, other, intent_key="r:paused", now=w.clock.now(), target_connection_id=CONTROL_CONN
    )
    w.clock.advance(timedelta(minutes=1))
    w.store.connections.set_connection_state(w.ctx, CONTROL_CONN, ConnectionState.PAUSED, T0)
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 0 and adapter.log == []
    # Pausing the connection cancelled the reply (migration 020), so it is not even found.
    assert action_state(w.store, paused.proposal.action_id) == "cancelled"


def _held_reply(w: World, text: str = "a reply", conn: ConnectionId = CONTROL_CONN) -> ActionId:
    payload = notify_owner_payload(OWNER, target=CONTROL_CHAT, text=text, template="owner_reply")
    proposed = w.actions.propose(
        w.ctx, payload, intent_key=f"r:{text}", now=w.clock.now(), target_connection_id=conn
    )
    return proposed.proposal.action_id


def test_b4_a_held_reply_is_sent_at_59_minutes_and_cancelled_and_redacted_at_61(w: World) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    young = _held_reply(w, "young")
    w.clock.advance(timedelta(minutes=59))
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 1 and report.dropped == 0
    assert action_state(w.store, young) == "confirmed"

    old = _held_reply(w, "old")
    w.clock.advance(timedelta(minutes=61))
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 0 and report.dropped == 1
    (row,) = rows(
        w.store, "SELECT state, redacted, payload_json FROM actions WHERE action_id = ?", old
    )
    assert (row["state"], row["redacted"], row["payload_json"]) == ("cancelled", 1, None)
    assert [r.text for r in adapter.log] == ["young"]  # the old one was never sent


def test_p4_twenty_stuck_replies_and_foreign_targets_do_not_keep_a_good_reply_out(
    w: World,
) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    # Aimed at another connection than the adapter's: never this adapter's to send.
    stuck = [_held_reply(w, f"stuck {i}", SOURCE_CONN) for i in range(20)]
    good = _held_reply(w, "good")
    w.clock.advance(timedelta(seconds=30))
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 1 and [r.text for r in adapter.log] == ["good"]
    assert action_state(w.store, good) == "confirmed"
    assert all(action_state(w.store, a) == "ready" for a in stuck)  # left alone, not sent


def test_p4_rows_that_raised_in_a_pass_do_not_starve_newer_ones(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    refused = {str(_held_reply(w, f"refused {i}")) for i in range(25)}
    _held_reply(w, "good")
    w.clock.advance(timedelta(seconds=30))
    real = Outbox.dispatch

    def flaky(self: Outbox, ctx: Any, action_id: ActionId, adapter: Any, now: Any) -> Any:
        if str(action_id) in refused:  # refused before any claim, so the row never changes
            raise PaError(ErrorCategory.STALE_REVISION, "synthetic refusal")
        return real(self, ctx, action_id, adapter, now)

    monkeypatch.setattr(Outbox, "dispatch", flaky)
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 1 and [r.text for r in adapter.log] == ["good"]


def test_11_an_unknown_reply_is_never_sent_again(w: World) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    payload = notify_owner_payload(OWNER, target=CONTROL_CHAT, text="r", template="owner_reply")
    proposed = w.actions.propose(
        w.ctx, payload, intent_key="r:1", now=w.clock.now(), target_connection_id=CONTROL_CONN
    )
    adapter.timeout_next()
    w.clock.advance(timedelta(minutes=1))
    assert w.outbox.dispatch(
        w.ctx, proposed.proposal.action_id, adapter, w.clock.now()
    ).outcome is (DispatchOutcome.UNKNOWN)
    for _ in range(3):
        w.clock.advance(timedelta(minutes=1))
        assert deliver_held_replies(w.ctx, w.store, adapter, w.clock).sent == 0
    assert adapter.log == []


class HeldChannel(FakeOwnerChannel):
    """A fake owner channel with a hold a test can switch."""

    hold: str | None = None

    def hold_reason(self) -> str | None:
        return self.hold


def supervisor_world(tmp_path: Path, **kwargs: Any) -> tuple[Any, Any, HeldChannel, FakeChannel]:
    world = build_world(tmp_path)
    world.store.close()
    vt = VirtualTime(world.clock.now())
    adapter = HeldChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    channel = FakeChannel(adapter)
    rig = make_rig(
        tmp_path, db=tmp_path / "pa.db", channel=channel, start=world.clock.now(), **kwargs
    )
    return rig, world, adapter, channel


@pytest.mark.anyio
async def test_9_a_chat_answer_that_meets_a_hold_is_queued_and_sent_once_when_it_ends(
    tmp_path: Path,
) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q1", "the answer")  # pyright: ignore[reportPrivateUsage]
        assert list(sup._undelivered) == ["q1"]  # pyright: ignore[reportPrivateUsage]
        # B3: only what identifies the stored action is kept, never the answer's text.
        assert "the answer" not in repr(sup._undelivered)  # pyright: ignore[reportPrivateUsage]
        for _ in range(6):  # many passes inside the hold: no tries are used up
            await rig.vt.run_for(timedelta(minutes=1))
            await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert "q1" in sup._undelivered  # pyright: ignore[reportPrivateUsage]
        assert adapter.log == []

        adapter.hold = None
        await rig.vt.run_for(timedelta(minutes=2))
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert [r.text for r in adapter.log if r.text == "the answer"] == ["the answer"]
        assert sup._undelivered == {}  # pyright: ignore[reportPrivateUsage]
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert sum(r.text == "the answer" for r in adapter.log) == 1


@pytest.mark.anyio
async def test_11_an_answer_that_ended_unknown_is_never_sent_again_with_or_without_a_hold(
    tmp_path: Path,
) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    async with running(rig.supervisor(OWNER)) as sup:
        adapter.timeout_next()  # after the start-up tick took the world's reminder
        await sup._deliver(channel, "q2", "the answer")  # pyright: ignore[reportPrivateUsage]
        assert sup._undelivered == {}  # pyright: ignore[reportPrivateUsage]
        adapter.hold = HOLD_OFFLINE
        await rig.vt.run_for(timedelta(minutes=5))
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        adapter.hold = None
        await rig.vt.run_for(timedelta(minutes=5))
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        await sup._deliver(channel, "q2", "the answer")  # pyright: ignore[reportPrivateUsage]
    assert [r for r in adapter.log if r.text == "the answer"] == []


@pytest.mark.anyio
async def test_b4_a_held_answer_older_than_60_minutes_is_dropped_and_the_health_line_names_it(
    tmp_path: Path,
) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q3", "an approval line")  # pyright: ignore[reportPrivateUsage]
        rig.vt.clock.advance(timedelta(minutes=61))  # the hold outlasts the cap
        adapter.hold = None
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        lines = sup.health.status_lines()
        assert sup._undelivered == {}  # pyright: ignore[reportPrivateUsage]
        (row,) = rows(
            sup.store,
            "SELECT state, redacted FROM actions WHERE capability = 'notify_owner'"
            " AND state = 'cancelled'",
        )
        assert row["redacted"] == 1  # the stored text goes with it
    assert [r for r in adapter.log if r.text == "an approval line"] == []
    assert any("ask_delivery" in ln and "60 minutes" in ln for ln in lines)


@pytest.mark.anyio
async def test_b4_a_held_answer_is_still_sent_at_59_minutes(tmp_path: Path) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q4", "a late answer")  # pyright: ignore[reportPrivateUsage]
        rig.vt.clock.advance(timedelta(minutes=59))
        adapter.hold = None
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
    assert [r.text for r in adapter.log if r.text == "a late answer"] == ["a late answer"]


@pytest.mark.anyio
async def test_b3_a_held_answer_whose_source_was_erased_is_not_sent_and_adds_no_action(
    tmp_path: Path,
) -> None:
    """The answer cites event E and the channel is offline; E is erased, and migration 025's own
    trigger cancels and redacts the stored `owner_answer`; the connection returns: nothing is sent
    and no new action row appears."""
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q5", "SECRET-ERASED-TEXT")  # pyright: ignore[reportPrivateUsage]
        before = count(sup.store, "actions")
        stamp = to_text(rig.vt.clock.now())
        with sup.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_sessions (owner_id, session_id, started_at)"
                " VALUES (?, 'sess_b3', ?)",
                (OWNER, stamp),
            )
            conn.execute(  # the owner's question, stored with its own source event
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, event_id,"
                " created_at) VALUES (?, 'sess_b3', 'owner', 'a question', 'evt_2', ?)",
                (OWNER, stamp),
            )
            (seq,) = conn.execute(
                "SELECT seq FROM conversation_turns WHERE event_id = 'evt_2'"
            ).fetchone()
            conn.execute(  # John's answer, citing event E = evt_3
                "INSERT INTO conversation_turns (owner_id, session_id, role, text, reply_to_seq,"
                " cited_json, created_at) VALUES (?, 'sess_b3', 'assistant', 'the answer', ?,"
                " '[\"event:evt_3\"]', ?)",
                (OWNER, seq, stamp),
            )
        with sup.store.writer.transaction() as conn:  # E is erased: migration 025 reacts
            conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = 'evt_3'")
        assert count(sup.store, "actions", "state = 'cancelled' AND redacted = 1") == 1
        adapter.hold = None
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert count(sup.store, "actions") == before  # no fresh `ready` action holds the text
        assert count(sup.store, "actions", "payload_json LIKE '%SECRET%'") == 0
        assert sup._undelivered == {}  # pyright: ignore[reportPrivateUsage]
    assert [r for r in adapter.log if "SECRET" in r.text] == []


class FlickeringChannel(HeldChannel):
    """A hold that is gone again when the caller looks a second time: the outbox sees it, the
    supervisor's own checks do not."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.script: list[str | None] = []

    def hold_reason(self) -> str | None:
        return self.script.pop(0) if self.script else None


@pytest.mark.anyio
async def test_p2_a_hold_that_ends_between_the_checks_still_queues_the_answer(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path)
    world.store.close()
    vt = VirtualTime(world.clock.now())
    adapter = FlickeringChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    channel = FakeChannel(adapter)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", channel=channel, start=world.clock.now())
    async with running(rig.supervisor(OWNER)) as sup:
        # Checks, in order: the supervisor's, the outbox's (a hold), the supervisor's again (none).
        adapter.script = [None, HOLD_OFFLINE, None]
        await sup._deliver(channel, "q6", "kept answer")  # pyright: ignore[reportPrivateUsage]
        assert list(sup._undelivered) == ["q6"]  # pyright: ignore[reportPrivateUsage]
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
    assert [r.text for r in adapter.log if r.text == "kept answer"] == ["kept answer"]


@pytest.mark.anyio
async def test_p3_the_confirmation_cache_is_keyed_by_the_adapter_that_built_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[Any] = []

    class Spy:
        def __init__(self, ctx: Any, store: Any, adapter: Any, clock: Any) -> None:
            built.append(adapter)

        def present(self, request: Any) -> Any:
            return SimpleNamespace(status=ConfirmationStatus.ASKED, line="")

    monkeypatch.setattr(runtime_module, "TelegramConfirmations", Spy)
    rig, _, old_adapter, old = supervisor_world(tmp_path)
    new = FakeChannel(HeldChannel(CONTROL_CONN, "chat_after_the_reopen", rig.vt.clock))
    turn = cast(Any, SimpleNamespace(provider_message_id="m1"))
    async with running(rig.supervisor(OWNER)) as sup:
        show = sup._show_confirmations  # pyright: ignore[reportPrivateUsage]
        await show(old, turn, (cast(Any, object()),))
        await show(old, turn, (cast(Any, object()),))  # the same adapter: one port
        await show(new, turn, (cast(Any, object()),))  # a reopen to another chat: a new port
        await show(old, turn, (cast(Any, object()),))  # a stale turn that took the old channel
    assert built == [old_adapter, new.adapter, old_adapter]


@pytest.mark.anyio
async def test_p5_the_outbox_health_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig, _, adapter, _channel = supervisor_world(tmp_path)
    rig.parts.announce_new_tasks = True
    fresh = [NewTaskReport()]
    due = [ReminderReport()]
    monkeypatch.setattr(runtime_module, "deliver_new_task_notices", lambda *a, **k: fresh[0])
    monkeypatch.setattr(runtime_module, "deliver_due_reminders", lambda *a, **k: due[0])
    async with running(rig.supervisor(OWNER)) as sup:

        async def step(new: NewTaskReport, reminders: ReminderReport | None = None) -> list[str]:
            fresh[0], due[0] = new, reminders or ReminderReport()
            await sup._outbox_step()  # pyright: ignore[reportPrivateUsage]
            return [ln for ln in sup.health.status_lines() if ln.startswith("outbox")]

        assert await step(NewTaskReport()) == []
        failing = await step(NewTaskReport(failed=1))  # a notice refused to the cap
        assert len(failing) == 1 and "failing" in failing[0]
        assert "new-task notice delivery failed" in failing[0]
        again = await step(NewTaskReport())  # the exhausted notice is not looked at again
        assert len(again) == 1 and "failing" in again[0]
        assert await step(NewTaskReport(delivered=1)) == []  # a later delivery clears it
        adapter.hold = HOLD_OFFLINE
        waiting = await step(NewTaskReport(held=True), ReminderReport(held=True))
        assert waiting == [f"outbox: waiting: {HOLD_OFFLINE}"]
        adapter.hold = None
        mixed = await step(NewTaskReport(failed=1, delivered=1))  # failure and delivery together
        assert len(mixed) == 1 and "failing" in mixed[0]
        only_reminders = await step(NewTaskReport(), ReminderReport(delivered=1))
        assert only_reminders == []  # a delivery in a later pass clears it


@pytest.mark.anyio
async def test_p7_a_reply_that_ran_out_of_attempts_fails_the_outbox_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, _, _adapter, channel = supervisor_world(tmp_path)
    monkeypatch.setattr(
        runtime_module, "deliver_held_replies", lambda *a, **k: HeldReplyReport(failed=1)
    )
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        await sup._outbox_step()  # pyright: ignore[reportPrivateUsage]
        lines = [ln for ln in sup.health.status_lines() if ln.startswith("outbox")]
    assert len(lines) == 1 and "failing" in lines[0] and "reply delivery failed" in lines[0]


# --- 12. a token fix reaches every cache ----------


@pytest.mark.anyio
async def test_12_a_reopen_drops_every_cache_that_holds_the_old_adapter(tmp_path: Path) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = _reopen_world(tmp_path, [rejected])
    second = FakeChannel(FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, rig.vt.clock))
    opened: list[int] = []

    def factory(store: Any) -> FakeChannel:
        opened.append(1)
        return first if len(opened) == 1 else second

    rig.parts.owner_channel = factory
    async with running(rig.supervisor(OWNER)) as sup:
        sup._chat_agents[("c", "c")] = cast(Any, object())  # pyright: ignore[reportPrivateUsage]
        sup._confirmations = cast(Any, object())  # pyright: ignore[reportPrivateUsage]
        await rig.vt.run_for(timedelta(minutes=7))  # rejected, then reopened onto `second`
        assert sup._channel is second  # pyright: ignore[reportPrivateUsage]
        assert sup._chat_agents == {}  # pyright: ignore[reportPrivateUsage]
        assert sup._confirmations is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.anyio
async def test_12_a_reopen_that_returns_the_same_adapter_object_also_drops_them(
    tmp_path: Path,
) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    rig, _, first = _reopen_world(tmp_path, [rejected])
    rig.parts.owner_channel = lambda store: first  # the very same channel and adapter
    async with running(rig.supervisor(OWNER)) as sup:
        sup._confirmations = cast(Any, object())  # pyright: ignore[reportPrivateUsage]
        await rig.vt.run_for(timedelta(minutes=7))
        assert sup._confirmations is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.anyio
async def test_12_a_reopen_to_a_different_chat_drops_the_held_answers_and_the_same_chat_keeps_them(
    tmp_path: Path,
) -> None:
    rejected = TelegramApiError(ErrorCategory.PERMISSION_DENIED, "telegram rejected the bot token")
    for other_chat, kept in (("chat_another_owner_9", False), (CONTROL_CHAT, True)):
        folder = tmp_path / ("other" if not kept else "same")
        folder.mkdir()
        rig, _, first = _reopen_world(folder, [rejected])
        chosen = [
            first,
            FakeChannel(FakeOwnerChannel(CONTROL_CONN, other_chat, rig.vt.clock)),
        ]
        rig.parts.owner_channel = lambda store, c=chosen: c.pop(0)
        async with running(rig.supervisor(OWNER)) as sup:
            when = rig.vt.clock.now() + timedelta(hours=1)
            sup._undelivered["q"] = ("act_held", 0, when, when)  # pyright: ignore[reportPrivateUsage]
            await rig.vt.run_for(timedelta(minutes=7))
            assert ("q" in sup._undelivered) is kept  # pyright: ignore[reportPrivateUsage]


def _reopen_world(tmp_path: Path, script: list[Any]) -> tuple[Any, World, FakeChannel]:
    world = build_world(tmp_path)
    world.store.close()
    vt = VirtualTime(world.clock.now())
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    channel = FakeChannel(adapter, script)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", channel=channel, start=world.clock.now())
    return rig, world, channel


# --- 13 and 14. the reconciler ----------


def _unknown_notices(w: World, n: int) -> None:
    for i in range(n):
        payload = notify_owner_payload(
            OWNER, target=CONTROL_CHAT, text=f"synthetic notice {i}", template="custom"
        )
        proposed = w.actions.propose(
            w.ctx,
            payload,
            intent_key=f"unk:{i}",
            now=w.clock.now(),
            target_connection_id=CONTROL_CONN,
        )
        w.channel.timeout_next()  # the call timed out and left no trace at the provider
        result = w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.channel, w.clock.now())
        assert result.outcome is DispatchOutcome.UNKNOWN
        w.clock.advance(timedelta(seconds=1))


def _reconcile_world(tmp_path: Path, notices: int, *, lost_create: bool = True) -> tuple[Any, Any]:
    """`notices` unknown Telegram-like notices (older), then one calendar move that was accepted
    but whose answer was lost (newer), on one database."""
    w = build_world(tmp_path)
    _unknown_notices(w, notices)
    action_id = approved_move(w)
    if lost_create:
        w.calendar.crash_after_accept_next()
    else:
        w.calendar.timeout_next()
    w.clock.advance(timedelta(seconds=1))
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    calendar = w.calendar
    start = w.clock.now()
    w.store.close()
    vt = VirtualTime(start)
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", channel=FakeChannel(adapter), start=start)
    rig.parts.effect_adapters = {CapabilityId.CALENDAR_MOVE_EVENT: calendar}
    return rig, (action_id, calendar)


@pytest.mark.anyio
async def test_13_sixty_unresolvable_notices_never_take_a_slot_from_a_lost_calendar_write(
    tmp_path: Path,
) -> None:
    rig, (action_id, _calendar) = _reconcile_world(tmp_path, 60)
    with open_store(rig.db) as store:  # read before the supervisor starts, as the owner would
        ctx = issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)
        before = read_status(store, ctx, rig.vt.clock.now())
    assert (before.unknown_actions, before.unknown_by_hand) == (1, 60)  # "1 being checked"
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]

        assert action_state(sup.store, action_id) == "confirmed"
        after = read_status(sup.store, sup.ctx, rig.vt.clock.now())
        assert (after.unknown_actions, after.unknown_by_hand) == (0, 60)  # "60 check by hand"


@pytest.mark.anyio
async def test_13_a_still_unknown_row_keeps_its_backoff_and_does_not_block_a_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, (action_id, calendar) = _reconcile_world(tmp_path, 0, lost_create=False)
    asked: list[str] = []
    real = calendar.lookup

    def counting(correlation: str) -> Any:
        asked.append(correlation)
        return real(correlation)

    monkeypatch.setattr(calendar, "lookup", counting)
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert len(asked) == 1
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert len(asked) == 1  # not due yet: the backoff is honoured
        await rig.vt.run_for(timedelta(seconds=31))
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert len(asked) == 2
        assert action_state(sup.store, action_id) == "unknown"


@pytest.mark.anyio
async def test_13_more_unresolvable_calendar_rows_than_a_batch_still_rotate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unresolvable rows that can be asked move to the back after each ask, so the newest one is
    reached within a few passes instead of never."""
    w = build_world(tmp_path)
    ids = []
    for i in range(RECONCILE_BATCH + 5):
        w.calendar.timeout_next()
        payload = move_payload(w, etag=f"etag-{i}")
        proposed = w.actions.propose(w.ctx, payload, intent_key=f"mv:{i}", now=w.clock.now())
        w.approvals.record(w.ctx, approve(w, proposed, message_id=f"pm_{i}"), w.clock.now())
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
        ids.append(str(proposed.proposal.action_id))
        w.clock.advance(timedelta(seconds=1))
    start = w.clock.now()
    calendar = w.calendar
    w.store.close()
    vt = VirtualTime(start)
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    rig = make_rig(tmp_path, db=tmp_path / "pa.db", channel=FakeChannel(adapter), start=start)
    rig.parts.effect_adapters = {CapabilityId.CALENDAR_MOVE_EVENT: calendar}
    seen: set[str] = set()
    real = calendar.lookup
    monkeypatch.setattr(calendar, "lookup", lambda c: (seen.add(c), real(c))[1])
    async with running(rig.supervisor(OWNER)) as sup:
        for _ in range(3):
            sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
            await rig.vt.run_for(timedelta(seconds=1))
    assert seen == set(ids)  # every row was asked at least once, the last one included


@pytest.mark.anyio
async def test_14_an_action_with_an_erased_payload_stays_unknown_is_never_dispatched_and_is_by_hand(
    tmp_path: Path,
) -> None:
    rig, (action_id, calendar) = _reconcile_world(tmp_path, 0)
    with closing(sqlite3.connect(rig.db)) as conn:  # the owner erased the content
        conn.execute(
            "UPDATE actions SET payload_json = NULL, preview = NULL, redacted = 1"
            " WHERE action_id = ?",
            (str(action_id),),
        )
        conn.commit()
    writes = len(calendar._writes)  # pyright: ignore[reportPrivateUsage]
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        snapshot = read_status(sup.store, sup.ctx, rig.vt.clock.now())
        assert action_state(sup.store, action_id) == "unknown"
    assert (snapshot.unknown_actions, snapshot.unknown_by_hand) == (0, 1)
    assert len(calendar._writes) == writes  # pyright: ignore[reportPrivateUsage]


def _make_closable_by_calendar_receipt(db: Path) -> None:
    """The fixture obligation is a trip, whose closure is a booking; a meeting closes on the
    calendar read-back, which is what a move receipt proves."""
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE obligations SET closure = 'calendar_readback'")
        conn.commit()


def _obligation_row(db: Path) -> sqlite3.Row:
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT state, revision, receipt_id FROM obligations").fetchone()


@pytest.mark.anyio
async def test_audit4_a_write_confirmed_by_reconcile_closes_its_task_on_the_receipt(
    tmp_path: Path,
) -> None:
    rig, (action_id, _calendar) = _reconcile_world(tmp_path, 0)
    _make_closable_by_calendar_receipt(rig.db)
    assert _obligation_row(rig.db)["state"] == "active"
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert action_state(sup.store, action_id) == "confirmed"
    with closing(sqlite3.connect(rig.db)) as conn:
        (receipt_id,) = conn.execute(
            "SELECT receipt_id FROM action_receipts WHERE phase = 'domain_completed'"
        ).fetchone()
    closed = _obligation_row(rig.db)
    assert (closed["state"], closed["receipt_id"]) == ("closed", receipt_id)


@pytest.mark.anyio
async def test_audit4_a_reconcile_that_finds_nothing_does_not_close(tmp_path: Path) -> None:
    rig, (action_id, _calendar) = _reconcile_world(tmp_path, 0, lost_create=False)
    _make_closable_by_calendar_receipt(rig.db)
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert action_state(sup.store, action_id) == "unknown"
    assert _obligation_row(rig.db)["state"] == "active"


@pytest.mark.anyio
async def test_audit4_a_known_not_sent_action_is_not_closed_by_the_helper(tmp_path: Path) -> None:
    """The helper itself refuses anything but a confirmed action, so a reconcile cannot close."""
    from pa.ops.prepare import close_obligation_on_tap

    rig, (action_id, _calendar) = _reconcile_world(tmp_path, 0, lost_create=False)
    _make_closable_by_calendar_receipt(rig.db)
    with closing(sqlite3.connect(rig.db)) as conn:
        conn.execute("UPDATE actions SET state = 'known_not_sent' WHERE state = 'unknown'")
        conn.commit()
    async with running(rig.supervisor(OWNER)) as sup:
        assert not close_obligation_on_tap(sup.ctx, sup.store, action_id, rig.vt.clock.now())
    assert _obligation_row(rig.db)["state"] == "active"


@pytest.mark.anyio
async def test_audit4_a_revised_obligation_is_not_closed_by_a_late_reconcile(
    tmp_path: Path,
) -> None:
    rig, (action_id, _calendar) = _reconcile_world(tmp_path, 0)
    _make_closable_by_calendar_receipt(rig.db)
    with closing(sqlite3.connect(rig.db)) as conn:  # the plan changed: a new revision
        conn.execute("UPDATE obligations SET revision = revision + 1")
        conn.commit()
    async with running(rig.supervisor(OWNER)) as sup:
        sup._reconcile_unknown()  # pyright: ignore[reportPrivateUsage]
        assert action_state(sup.store, action_id) == "confirmed"  # the write did happen
    assert _obligation_row(rig.db)["state"] == "active"


def test_13_the_status_reply_names_the_two_counts(rig: Rig) -> None:
    _unknown_notices(rig.w, 2)
    rig.say(1, "/status")
    rig.poller.poll_once(0)
    assert "check by hand" in rig.fake.sent[-1]["text"]


# --- 15. quiet hours and offline together, on the night of 25 October 2026 ----------


def test_15_quiet_hours_and_offline_together_spend_no_attempt_and_send_once_after_both(
    w: World,
) -> None:
    quiet = QuietHours(start=time(22, 0), end=time(8, 0))
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    held = QuietHoursAdapter(adapter, quiet, w.clock.now)
    # 00:30 UTC on 25 Oct 2026 is the first 02:30 local; the clocks go back at 01:00 UTC.
    w.clock.set_wall(datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
    adapter.note_poll_refusal(refused_poll())

    assert send_hold(held) is not None
    for hour in (0, 1):  # 01:30 UTC is the repeated 02:30, still inside the window
        w.clock.advance(timedelta(hours=hour, minutes=1 if hour == 0 else 0))
        adapter.note_poll_refusal(refused_poll())
        assert deliver_new_task_notices(w.ctx, w.store, held, w.clock).held is True
    assert attempt_rows(w) == 0 and fake.count("sendMessage") == 0

    adapter.note_poll_ok()  # offline ends first, quiet hours are still on
    w.clock.advance(timedelta(minutes=1))
    assert (
        send_hold(held) is not None
        and deliver_new_task_notices(w.ctx, w.store, held, w.clock).held is True
    )

    w.clock.set_wall(datetime(2026, 10, 25, 7, 1, tzinfo=UTC))  # 08:01 local
    report = deliver_new_task_notices(w.ctx, w.store, held, w.clock)
    assert report.delivered == 1 and len(fake.sent) == 1
    assert deliver_new_task_notices(w.ctx, w.store, held, w.clock).delivered == 0
    assert len(fake.sent) == 1


# --- 16 and 17. crash and race ----------


def test_16_a_crash_after_the_claim_leaves_the_action_unknown_and_sends_nothing_twice(
    w: World,
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = raise_error(lambda r: httpx.ReadTimeout("x", request=r))
    w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())  # the process "dies" here
    w.clock.advance(timedelta(minutes=45))
    for _ in range(3):
        deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)
        deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1")
    assert action_state(w.store, action_id) == "unknown"
    assert Outbox(w.store).recover_in_flight(w.ctx, w.clock.now()) == 0
    assert fake.count("sendMessage") == 3  # the notice, the new-task notice and the reminder


def test_17_a_hold_that_ends_between_the_check_and_the_claim_still_sends_once(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    adapter.note_poll_refusal(refused_poll())
    assert send_hold(adapter) == HOLD_OFFLINE
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())  # held: nothing changed
    assert action_state(w.store, action_id) == "ready" and attempt_rows(w) == 0
    adapter.note_poll_ok()  # the hold ended just before the next look
    assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )
    assert len(fake.sent) == 1 and fake.count("sendMessage") == 1


# --- 18. privacy ----------


def test_18_the_hold_sentences_name_no_chat_token_or_url(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.set_voice(lambda text, kind: (None, True))
    adapter.note_poll_refusal(refused_poll())
    adapter.note_poll_refusal(
        TelegramApiError(ErrorCategory.PERMISSION_DENIED, "x", token_rejected=True)
    )
    sentences = [HOLD_OFFLINE, HOLD_STOPPED, HOLD_VOICE, adapter.hold_reason() or ""]
    for sentence in sentences:
        assert str(BINDING.chat_id) not in sentence and TOKEN not in sentence
        assert "http" not in sentence and "api.telegram.org" not in sentence
    assert TOKEN not in caplog.text and str(BINDING.chat_id) not in caplog.text


def test_reminder_job_helper_still_finds_the_world_job(w: World) -> None:
    assert reminder_job(w) is not None


def _real_channel(tmp_path: Path) -> tuple[Any, Any, Any]:
    """The channel as `open_telegram_channel` builds it (so `build_telegram_channel` wires it)."""
    from pa.channel.telegram import open_telegram_channel
    from tests.integration.test_telegram_loop import run_command_world

    fake, env, db, _w, _obligation = run_command_world(tmp_path)
    store = open_store(db)
    channel = open_telegram_channel(store, env, OWNER)
    assert channel is not None
    return fake, store, channel


def test_wiring_the_built_adapter_is_a_channel_probe(tmp_path: Path) -> None:
    from pa.channel.telegram import ChannelProbe

    _fake, store, channel = _real_channel(tmp_path)
    try:
        assert isinstance(channel.adapter, ChannelProbe)
    finally:
        channel.close()
        store.close()


def test_wiring_the_built_adapter_reads_the_real_attempt_and_sends_code_text_last(
    tmp_path: Path,
) -> None:
    """No hand-set reader: `_attempts_of` reads the attempt a real outbox claim committed, so a
    silent model costs two refusals and the third send goes out as code wrote it."""
    from pa.actions.proposals import ActionService
    from tests.integration.d6_support import ctx as world_ctx

    fake, store, channel = _real_channel(tmp_path)
    try:
        adapter = channel.adapter
        adapter.set_voice(lambda text, kind: (None, True))  # the model never answers
        payload = notify_owner_payload(
            OWNER, target=adapter.chat_id, text="Code text of a reminder", template="reminder"
        )
        now = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)
        proposed = ActionService(store).propose(
            world_ctx(),
            payload,
            intent_key="wiring:reminder",
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        action_id = proposed.proposal.action_id
        outbox = Outbox(store)
        first = outbox.dispatch(world_ctx(), action_id, adapter, now)
        second = outbox.retry_known_not_sent(world_ctx(), action_id, adapter, now)
        assert (first.outcome, second.outcome) == (
            DispatchOutcome.KNOWN_NOT_SENT,
            DispatchOutcome.KNOWN_NOT_SENT,
        )
        assert fake.count("sendMessage") == 0 and (first.attempt, second.attempt) == (1, 2)
        last = outbox.retry_known_not_sent(world_ctx(), action_id, adapter, now)
        assert last.outcome is DispatchOutcome.CONFIRMED and last.attempt == 3
        assert [b["text"] for b in fake.sent] == ["Code text of a reminder"]
        assert adapter.voice_fallbacks == 1
    finally:
        channel.close()
        store.close()


def test_p6_john_status_shows_the_same_two_counts_as_slash_status() -> None:
    from dataclasses import replace

    from pa.cli.views import build_status_view
    from tests.cli_support import problem_inputs

    view = build_status_view(replace(problem_inputs(), unconfirmed=1, unconfirmed_by_hand=60))
    shown = repr(view)
    assert "60" in shown and "check by hand" in shown
    assert "1 outcome unknown" in shown  # the ones John can still check


# --- review round 3 -------------------------------------------------------------------------


def test_s1_the_age_out_leaves_a_held_reply_for_another_connection_alone(w: World) -> None:
    adapter = FakeOwnerChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)
    other = _held_reply(w, "for another chat", SOURCE_CONN)
    mine = _held_reply(w, "mine")
    w.clock.advance(timedelta(minutes=61))
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.dropped == 1  # only this adapter's own reply
    assert action_state(w.store, mine) == "cancelled"
    (row,) = rows(w.store, "SELECT state, redacted FROM actions WHERE action_id = ?", other)
    assert (row["state"], row["redacted"]) == ("ready", 0)  # untouched by this pass


@pytest.mark.anyio
async def test_s2_after_a_restart_an_old_stored_answer_is_still_aged_out(tmp_path: Path) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as first:
        await first._deliver(channel, "q7", "RESTART-TEXT")  # pyright: ignore[reportPrivateUsage]
        assert list(first._undelivered) == ["q7"]  # pyright: ignore[reportPrivateUsage]
    rig.vt.clock.advance(timedelta(minutes=61))
    async with running(rig.supervisor(OWNER)) as second:  # a restart: the map is empty
        assert second._undelivered == {}  # pyright: ignore[reportPrivateUsage]
        await second._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert count(second.store, "actions", "payload_json LIKE '%RESTART-TEXT%'") == 0
        (row,) = rows(
            second.store,
            "SELECT state, redacted FROM actions WHERE capability = 'notify_owner'"
            " AND state = 'cancelled'",
        )
        assert row["redacted"] == 1
    assert [r for r in adapter.log if "RESTART-TEXT" in r.text] == []


@pytest.mark.anyio
async def test_s2_giving_up_redacts_the_stored_answer(tmp_path: Path) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q8", "GIVEN-UP-TEXT")  # pyright: ignore[reportPrivateUsage]
        action_id, _tries, _due, queued = sup._undelivered["q8"]  # pyright: ignore[reportPrivateUsage]
        now = rig.vt.clock.now()
        sup._undelivered["q8"] = (action_id, 2, now, queued)  # pyright: ignore[reportPrivateUsage]
        adapter.hold = None
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        assert sup._undelivered == {}  # pyright: ignore[reportPrivateUsage]
        assert count(sup.store, "actions", "payload_json LIKE '%GIVEN-UP%'") == 0
    assert [r for r in adapter.log if "GIVEN-UP" in r.text] == []


class ProbingChannel(HeldChannel):
    """A held channel that can be probed: an answered probe ends the hold."""

    probes: int = 0

    def probe_if_due(self) -> bool:
        self.probes += 1
        self.hold = None
        return True


@pytest.mark.anyio
async def test_s3_a_reconciler_that_raises_every_tick_does_not_stop_the_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(tmp_path)
    world.store.close()
    vt = VirtualTime(world.clock.now())
    adapter = ProbingChannel(CONTROL_CONN, CONTROL_CHAT, vt.clock)
    adapter.hold = HOLD_OFFLINE
    rig = make_rig(
        tmp_path, db=tmp_path / "pa.db", channel=FakeChannel(adapter), start=world.clock.now()
    )

    def broken(self: Any) -> None:
        raise RuntimeError("the reconciler is broken")

    monkeypatch.setattr(runtime_module.Supervisor, "_reconcile_unknown", broken)
    async with running(rig.supervisor(OWNER)):
        await rig.vt.run_for(timedelta(minutes=3))
    assert adapter.probes >= 1 and adapter.hold is None  # the probe ran and the hold ended


def test_s3_a_hold_with_no_probe_for_thirty_minutes_forces_one(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    adapter.note_poll_refusal(refused_poll())
    adapter._offline._due = float("inf")  # pyright: ignore[reportPrivateUsage] - a stuck window
    w.clock.advance(timedelta(minutes=29))
    assert adapter.probe_if_due() is False and fake.count("getMe") == 0
    w.clock.advance(timedelta(minutes=2))  # past the ceiling with no probe
    assert adapter.probe_if_due() is True and fake.count("getMe") == 1
    assert adapter.hold_reason() is None  # it forced a probe, never a send
    assert fake.count("sendMessage") == 0


def test_a_retired_adapter_holds_every_send_for_good(w: World) -> None:
    """The paired chat was replaced: a probe that succeeds must not reopen the old chat."""
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    adapter.retire()
    assert adapter.hold_reason() == HOLD_STOPPED
    adapter.note_poll_ok()
    assert adapter.hold_reason() == HOLD_STOPPED
    action_id = propose_notice(w, adapter)
    # A held channel is refused before the claim, as `known_not_sent`: nothing is sent.
    with pytest.raises(PaError) as held:
        w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
    assert held.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert fake.count("sendMessage") == 0
