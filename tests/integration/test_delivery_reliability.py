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
from typing import Any, cast

import httpx
import pytest

from pa.actions.adapters import FakeOwnerChannel, send_hold
from pa.actions.outbox import Outbox
from pa.channel.inbound import LoopOutcome, deliver_held_replies
from pa.channel.new_task_notices import deliver_new_task_notices
from pa.channel.notifications import (
    MAX_ATTEMPTS,
    deliver_due_reminders,
    notify_owner_payload,
)
from pa.channel.quiet_hours import QuietHours, QuietHoursAdapter
from pa.channel.status import read_status
from pa.channel.telegram import (
    HOLD_OFFLINE,
    HOLD_STOPPED,
    HOLD_VOICE,
    TelegramApiError,
    TelegramChannel,
)
from pa.core.ids import ActionId
from pa.core.models import (
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.ops.runtime import RECONCILE_BATCH
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OWNER,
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


def test_1_a_ten_minute_connection_refusal_costs_no_attempt_and_loses_nothing(
    w: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two new-task notices and one reminder are due. The first send discovers the outage (one
    attempt, one HTTP call); the poller keeps reporting it; nothing more is claimed or sent
    until the poller reaches Telegram again. Afterwards each message goes out exactly once."""
    invite(w)  # the second new-task notice
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.script["sendMessage"] = [OFFLINE]  # the first send meets the outage
    table = ["minute | attempt rows | sendMessage calls | messages sent"]

    def passes() -> None:
        deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)
        deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1")

    passes()
    after_discovery = (attempt_rows(w), fake.count("sendMessage"))
    assert after_discovery == (1, 1)
    table.append(f"0 | {after_discovery[0]} | {after_discovery[1]} | {len(fake.sent)}")
    assert adapter.hold_reason() == HOLD_OFFLINE

    for minute in range(1, 11):
        w.clock.advance(timedelta(minutes=1))
        adapter.note_poll_refusal(refused_poll())  # the poller is the one that keeps trying
        assert adapter.hold_reason() == HOLD_OFFLINE
        passes()
        assert (attempt_rows(w), fake.count("sendMessage")) == after_discovery
        table.append(
            f"{minute} | {attempt_rows(w)} | {fake.count('sendMessage')} | {len(fake.sent)}"
        )
    assert fake.sent == []
    states = {r["state"] for r in rows(w.store, "SELECT state FROM actions")}
    assert states <= {"ready", "known_not_sent"}

    w.clock.advance(timedelta(minutes=1))
    adapter.note_poll_ok()  # getUpdates answers again
    passes()
    table.append(f"11 | {attempt_rows(w)} | {fake.count('sendMessage')} | {len(fake.sent)}")
    passes()  # a further pass sends nothing new
    assert len(fake.sent) == 3  # two notices and the reminder, once each
    assert count(w.store, "actions", "state = 'confirmed'") == 3
    assert attempt_rows(w) == 4  # one failed first attempt, then one per message
    with capsys.disabled():
        sys.stdout.write("\n".join(table) + "\n")


# --- 2. the window ----------


def test_2_the_offline_window_doubles_to_ten_minutes_on_the_monotonic_clock(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    lengths: list[float] = []
    for _ in range(8):
        adapter.note_poll_refusal(refused_poll())
        started = w.clock.monotonic()
        assert adapter.hold_reason() == HOLD_OFFLINE
        while adapter.hold_reason() is not None:
            w.clock.advance(timedelta(seconds=1))
        lengths.append(w.clock.monotonic() - started)
    assert lengths == [30, 60, 120, 240, 480, 600, 600, 600]


def test_2_a_wall_clock_jump_changes_no_hold_and_a_success_clears_the_window(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(refused_poll())
    w.clock.set_wall(w.clock.now() + timedelta(hours=3))  # a DST fall-back or a manual change
    assert adapter.hold_reason() == HOLD_OFFLINE  # monotonic time did not move
    w.clock.advance(timedelta(seconds=31))
    adapter.note_poll_refusal(refused_poll())  # second failure: 60 s
    adapter.note_poll_ok()
    assert adapter.hold_reason() is None
    adapter.note_poll_refusal(refused_poll())  # a new outage starts again at 30 s
    w.clock.advance(timedelta(seconds=31))
    assert adapter.hold_reason() is None


def test_2_a_refusal_during_the_window_does_not_double_it(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(refused_poll())
    for _ in range(5):
        adapter.note_poll_refusal(refused_poll())
    w.clock.advance(timedelta(seconds=31))
    assert adapter.hold_reason() is None


def test_2_a_successful_send_clears_the_window(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.script["sendMessage"] = [OFFLINE]
    assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
        DispatchOutcome.KNOWN_NOT_SENT
    )
    assert adapter.hold_reason() == HOLD_OFFLINE
    w.clock.advance(timedelta(seconds=31))
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert sent.outcome is DispatchOutcome.CONFIRMED and adapter.hold_reason() is None


def test_2_a_poll_that_answers_clears_offline_but_not_stopped(w: World) -> None:
    adapter = telegram_adapter(w, FakeTelegram())
    adapter.note_poll_refusal(
        TelegramApiError(ErrorCategory.PERMISSION_DENIED, "x", token_rejected=True)
    )
    adapter.note_poll_refusal(refused_poll())
    adapter.note_poll_ok()
    assert adapter.hold_reason() == HOLD_STOPPED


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
    for _ in range(3):  # the stopped adapter is not asked again, however long it waits
        w.clock.advance(timedelta(minutes=20))
        old.note_poll_ok()  # a poll cannot undo a rejected token
        assert old.hold_reason() == HOLD_STOPPED
        assert deliver_new_task_notices(w.ctx, w.store, old, w.clock).held is True
    assert attempt_rows(w) == spent and old_fake.count("sendMessage") == 1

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


def test_5_a_silent_voice_holds_before_the_claim_and_the_notice_goes_once_when_it_answers(
    w: World,
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    answering = {"on": False}

    def voice(text: str, kind: str) -> tuple[str | None, bool]:
        return (f"John says: {text}", False) if answering["on"] else (None, True)

    adapter.set_voice(voice)
    action_id = propose_notice(w, adapter, template="reminder")

    first = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert first.outcome is DispatchOutcome.KNOWN_NOT_SENT  # the pass that finds the silence
    assert adapter.hold_reason() == HOLD_VOICE
    spent = attempt_rows(w)
    for _ in range(5):  # N more passes inside the window
        w.clock.advance(timedelta(seconds=5))
        with pytest.raises(PaError) as held:
            w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
        assert held.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert attempt_rows(w) == spent and fake.count("sendMessage") == 0
    assert adapter.hold_reason() != HOLD_OFFLINE  # a silent model is not an outage

    answering["on"] = True
    w.clock.advance(timedelta(minutes=1))
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())

    assert sent.outcome is DispatchOutcome.CONFIRMED and len(fake.sent) == 1
    assert fake.sent[0]["text"].startswith("John says:")
    assert adapter.hold_reason() is None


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
    for _ in range(4):
        rig.w.clock.advance(timedelta(seconds=11))  # past the grace of a just-touched reply
        deliver_held_replies(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock)
    assert rig.fake.count("sendMessage") == MAX_ATTEMPTS  # then no more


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
    w.clock.advance(timedelta(days=2))  # past the action's lifetime
    report = deliver_held_replies(w.ctx, w.store, adapter, w.clock)
    assert report.sent == 0 and report.reasons == (ErrorCategory.APPROVAL_EXPIRED.value,)
    assert adapter.log == []
    assert action_state(w.store, expired.proposal.action_id) == "expired"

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
async def test_10_a_held_answer_whose_action_expired_is_dropped_and_the_health_line_says_why(
    tmp_path: Path,
) -> None:
    rig, _, adapter, channel = supervisor_world(tmp_path)
    adapter.hold = HOLD_OFFLINE
    async with running(rig.supervisor(OWNER)) as sup:
        await sup._deliver(channel, "q3", "an approval line")  # pyright: ignore[reportPrivateUsage]
        rig.vt.clock.advance(timedelta(days=2))  # the hold outlasts the action's lifetime
        adapter.hold = None
        await sup._retry_undelivered(channel)  # pyright: ignore[reportPrivateUsage]
        lines = sup.health.status_lines()
    assert [r for r in adapter.log if r.text == "an approval line"] == []
    assert any("ask_delivery" in ln and "approval_expired" in ln for ln in lines)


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
        sup._chat_agent = cast(Any, object())  # pyright: ignore[reportPrivateUsage]
        sup._confirmations = cast(Any, object())  # pyright: ignore[reportPrivateUsage]
        await rig.vt.run_for(timedelta(minutes=7))  # rejected, then reopened onto `second`
        assert sup._channel is second  # pyright: ignore[reportPrivateUsage]
        assert sup._chat_agent is None  # pyright: ignore[reportPrivateUsage]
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
            sup._undelivered["q"] = ("held", 0, when, None, None)  # pyright: ignore[reportPrivateUsage]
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
    w.clock.advance(timedelta(seconds=31))  # the hold ended just before the next look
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
