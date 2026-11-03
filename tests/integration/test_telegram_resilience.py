"""D11.3a: the Telegram transport survives what a real week of use does to it.

Offline, against the fake Bot API and the real database, outbox and delivery code. Acceptance:

1. a stored update offset older than 24 hours is ignored (Telegram numbers updates anew after a
   quiet week), and the durable replay store still stops a replay;
2. a 429 `retry_after` becomes a cooldown that the outbox and both delivery passes respect before
   they claim an attempt;
3. the approval line is sent as one `code` entity in exact UTF-16 units, never with `parse_mode`;
4. `setMyCommands` is called once per start with the fixed menu, and its failure is harmless;
5. the poller treats a 404 as a bad token, a blocked bot as a dead target, contains a failure in
   one update and backs off with jitter;
6. no token or message text reaches a log or health line.

Entity and menu contract tests are in `tests/contract/test_telegram_channel.py`.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.actions.adapters import KnownNotSent
from pa.channel.inbound import LoopOutcome
from pa.channel.new_task_notices import NewTaskReport, deliver_new_task_notices
from pa.channel.notifications import ReminderReport, deliver_due_reminders, notify_owner_payload
from pa.channel.prepared_notices import APPROVAL_TEMPLATE
from pa.channel.previews import render_approval_request
from pa.channel.telegram import (
    BLOCKED_NOTE,
    COOLDOWN_CAP_S,
    OFFSET_MAX_AGE,
    OWNER_MENU,
    DropReason,
    TelegramApiError,
    TelegramBinding,
    TelegramClient,
    TelegramOwnerChannel,
    open_telegram_channel,
)
from pa.core.ids import ActionId
from pa.core.models import ActionState, DispatchOutcome, JobKind, JobState
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from tests.integration.d6_support import (
    CONTROL_CONN,
    OWNER,
    World,
    action_state,
    build_world,
    count,
    propose_move,
    rows,
)
from tests.integration.d6_support import (
    OWNER as WORLD_OWNER,
)
from tests.integration.telegram_support import (
    BOT_ID,
    OTHER_USER_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    failure,
    message,
    ok,
    raise_error,
    update,
    user,
)
from tests.integration.test_run_supervisor import running, world_rig
from tests.integration.test_telegram_loop import Rig, build_rig, run_command_world

BLOCKED = "Forbidden: bot was blocked by the user"
OWNER_WORDS = "SYNTHETIC-PRIVATE-WORDS-9431"


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    built.client.close()
    built.w.store.close()


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def telegram_adapter(w: World, fake: FakeTelegram) -> TelegramOwnerChannel:
    """The real Telegram adapter on the world's active control connection."""
    client = TelegramClient(TOKEN, transport=fake.transport(), owner_chat_id=USER_ID)
    binding = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID)
    return TelegramOwnerChannel(client, binding, CONTROL_CONN, w.clock)


def propose_notice(
    w: World,
    adapter: TelegramOwnerChannel,
    text: str = "Synthetic notice",
    template: str = "custom",
) -> ActionId:
    payload = notify_owner_payload(OWNER, target=adapter.chat_id, text=text, template=template)
    proposed = w.actions.propose(
        w.ctx, payload, intent_key=f"notice:{text}", now=w.clock.now(),
        target_connection_id=CONTROL_CONN,
    )  # fmt: skip
    assert proposed.state is ActionState.READY
    return proposed.proposal.action_id


def attempts(w: World) -> list[int]:
    return [
        r["attempts"] for r in rows(w.store, "SELECT attempts FROM actions ORDER BY created_at")
    ]


# --- 1. a stale update offset -------------------------------------------------------------------


def test_an_offset_written_eight_days_ago_is_ignored_and_update_17_is_handled_once(
    rig: Rig,
) -> None:
    rig.files.write_offset(5_000_000)
    rig.w.clock.advance(timedelta(days=8))
    item = rig.say(17, "/status")  # Telegram numbered the update anew after a quiet week

    rig.poller.poll_once(0)

    first = next(body for name, body in rig.fake.calls if name == "getUpdates")
    assert "offset" not in first  # 5,000,001 would have hidden update 17 for good
    assert len(rig.fake.sent) == 1 and rig.poller.stats.delivered == 1
    assert rig.poller.stats.dropped[DropReason.ALREADY_HANDLED] == 0
    assert rig.files.read_offset() == 17  # a fresh mark replaces the stale one

    # The same update again, as if the offset had been lost: the durable store refuses it.
    (rig.files._dir / "offset").unlink()  # pyright: ignore[reportPrivateUsage] - simulate the crash
    rig.fake.pending = [item]
    rig.poller.poll_once(0)
    assert len(rig.fake.sent) == 1
    assert rig.poller.results[-1].outcome is LoopOutcome.DUPLICATE


def test_a_fresh_offset_is_still_used_and_suppresses_a_redelivery(rig: Rig) -> None:
    rig.say(40, "/status")
    rig.poller.poll_once(0)
    rig.w.clock.advance(OFFSET_MAX_AGE - timedelta(minutes=1))  # just inside the day
    rig.poller.poll_once(0)

    bodies = [body for name, body in rig.fake.calls if name == "getUpdates"]
    assert bodies[1]["offset"] == 41


def test_an_offset_just_over_a_day_old_is_ignored(rig: Rig) -> None:
    rig.files.write_offset(40)
    rig.w.clock.advance(OFFSET_MAX_AGE + timedelta(minutes=1))
    assert rig.files.read_offset() == 0
    rig.poller.poll_once(0)
    first = next(body for name, body in rig.fake.calls if name == "getUpdates")
    assert "offset" not in first


@pytest.mark.parametrize("what", ["legacy", "future", "bot"])
def test_an_offset_of_unknown_age_is_ignored(rig: Rig, what: str) -> None:
    """A file from before the timestamp existed, one dated in the future (the clock moved back)
    and one for another bot all read as absent; the durable store is the guard then."""
    now = int(rig.w.clock.now().timestamp())
    text = {
        "legacy": f"{BOT_ID}:900",
        "future": f"{BOT_ID}:900:{now + 3600}",
        "bot": f"{BOT_ID + 1}:900:{now}",
    }[what]
    folder = rig.files._dir  # pyright: ignore[reportPrivateUsage] - write the raw file
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "offset").write_text(text, encoding="utf-8")
    assert rig.files.read_offset() == 0


def test_a_redelivered_approve_after_the_offset_was_ignored_is_refused(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    action_id = proposed.proposal.action_id
    line = f"/approve {action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    item = rig.say(1, line)
    rig.poller.poll_once(0)
    assert count(rig.w.store, "approval_decisions") == 1 and len(rig.fake.sent) == 1

    rig.w.clock.advance(timedelta(hours=25))  # the offset is now too old to trust
    assert rig.files.read_offset() == 0
    rig.fake.pending = [item]
    rig.poller.poll_once(0)

    assert count(rig.w.store, "approval_decisions") == 1  # no second approval
    assert len(rig.fake.sent) == 1  # and no second reply
    assert rig.poller.results[-1].outcome is LoopOutcome.DUPLICATE
    assert action_state(rig.w.store, action_id) == "ready"


# --- 2. the flood cooldown -----------------------------------------------------------------------


def test_a_429_cools_the_channel_down_and_the_retry_waits_for_it(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = lambda _r: failure(429, retry_after=120)

    first = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert first.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert fake.count("sendMessage") == 1 and attempts(w) == [1]
    for _ in range(2):  # +30 s and +60 s
        w.clock.advance(timedelta(seconds=30))
        with pytest.raises(PaError) as held:
            w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
        assert held.value.category is ErrorCategory.KNOWN_NOT_SENT
        assert fake.count("sendMessage") == 1  # no HTTP call
        assert attempts(w) == [1]  # and no attempt consumed
        assert action_state(w.store, action_id) == "known_not_sent"
        assert count(w.store, "dispatch_attempts") == 1

    w.clock.advance(timedelta(seconds=61))  # +121 s: past the 120 s Telegram asked for
    again = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())

    assert again.outcome is DispatchOutcome.CONFIRMED
    assert fake.count("sendMessage") == 2 and len(fake.sent) == 1  # one message reached the chat
    assert attempts(w) == [2] and count(w.store, "actions") == 1


@pytest.mark.parametrize(
    ("retry_after", "waits"),
    [(86_400, COOLDOWN_CAP_S), (None, 5), (0, 5)],
)
def test_the_cooldown_is_capped_and_has_a_default(
    w: World, retry_after: int | None, waits: int
) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = lambda _r: (
        failure(429) if retry_after is None else failure(429, retry_after=retry_after)
    )
    w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    w.clock.advance(timedelta(seconds=waits - 1))
    with pytest.raises(PaError):
        w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    w.clock.advance(timedelta(seconds=2))
    sent = w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())

    assert sent.outcome is DispatchOutcome.CONFIRMED


def test_the_adapter_itself_sends_nothing_while_cooling_down(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["sendMessage"] = lambda _r: failure(429, retry_after=60)
    with pytest.raises(KnownNotSent):
        adapter.execute(notify_owner_payload(OWNER, target=adapter.chat_id, text="a"), "c1")
    assert adapter.hold_reason() is not None
    with pytest.raises(KnownNotSent):  # a caller that skipped the outbox check is still stopped
        adapter.execute(notify_owner_payload(OWNER, target=adapter.chat_id, text="b"), "c2")
    assert fake.count("sendMessage") == 1
    w.clock.advance(timedelta(seconds=61))
    assert adapter.hold_reason() is None


def test_an_unknown_outcome_is_not_a_cooldown_and_is_not_retried(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    action_id = propose_notice(w, adapter)
    fake.next["sendMessage"] = raise_error(lambda r: httpx.ReadTimeout("x", request=r))

    result = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN and adapter.hold_reason() is None
    with pytest.raises(PaError):
        w.outbox.retry_known_not_sent(w.ctx, action_id, adapter, w.clock.now())
    assert fake.count("sendMessage") == 1


def test_new_task_notices_wait_out_the_cooldown_and_then_send_once(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["sendMessage"] = lambda _r: failure(429, retry_after=120)

    first = deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)
    assert first.known_not_sent == 1 and fake.count("sendMessage") == 1

    for _ in range(2):
        w.clock.advance(timedelta(seconds=30))
        report = deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)
        assert report == NewTaskReport(held=True)
        assert fake.count("sendMessage") == 1  # not even a propose-and-claim
    assert attempts(w) == [1]

    w.clock.advance(timedelta(seconds=61))
    last = deliver_new_task_notices(w.ctx, w.store, adapter, w.clock)

    assert last.delivered == 1
    assert len(fake.sent) == 1 and fake.count("sendMessage") == 2
    assert count(w.store, "actions") == 1


def reminder_job(w: World) -> Any:
    (job,) = (j for j in w.store.jobs.list_jobs(w.ctx) if j.kind is JobKind.OBLIGATION_REMINDER)
    return job


def test_a_reminder_pass_during_the_cooldown_leases_nothing(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["sendMessage"] = lambda _r: failure(429, retry_after=100)
    action_id = propose_notice(w, adapter)
    w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())  # some other notice was flooded
    before = reminder_job(w)

    report = deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1")

    assert report == ReminderReport(held=True)
    after = reminder_job(w)
    assert after.state is JobState.PENDING and after.attempt == before.attempt  # not even leased
    assert fake.count("sendMessage") == 1

    w.clock.advance(timedelta(seconds=101))
    done = deliver_due_reminders(w.ctx, w.store, adapter, w.clock, "worker_1")

    assert done == ReminderReport(delivered=1)
    assert fake.count("sendMessage") == 2 and len(fake.sent) == 1


def test_a_429_on_get_updates_still_sleeps_in_the_poller(rig: Rig) -> None:
    sleeps: list[float] = []
    rig.fake.script["getUpdates"] = [lambda _r: failure(429, retry_after=9)]
    rig.poller.run(lambda: len(sleeps) == 1, sleep=sleeps.append, timeout_s=0, jitter=lambda: 0.0)
    assert sleeps == [9.0] and rig.fake.count("getUpdates") == 1


# --- 3. the approval line, end to end ------------------------------------------------------------


def test_the_approval_request_leaves_through_the_outbox_with_its_entity(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    approve = f"/approve act_1 sha256:{'a' * 64} nonce1234567"
    request = render_approval_request(
        action_id=ActionId("act_1"),
        payload_hash="sha256:" + "a" * 64,
        nonce="nonce1234567",
        preview="🎄 Prepared change",
        expires_at=w.clock.now() + timedelta(hours=24),
    ).text
    action_id = propose_notice(w, adapter, request, template=APPROVAL_TEMPLATE)

    result = w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())

    assert result.outcome is DispatchOutcome.CONFIRMED  # the receipt still matches the text
    (body,) = fake.sent
    assert body["text"] == request
    assert body["entities"] == [
        {"type": "code", "offset": request.index(approve) + 2, "length": len(approve)}
    ]
    assert all("parse_mode" not in call for _, call in fake.calls)


def test_the_same_lines_in_a_reply_or_a_reminder_leave_without_an_entity(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    request = render_approval_request(
        action_id=ActionId("act_1"),
        payload_hash="sha256:" + "a" * 64,
        nonce="nonce1234567",
        preview="Prepared change",
        expires_at=w.clock.now() + timedelta(hours=24),
    ).text
    for template in ("owner_reply", "owner_answer", "reminder"):
        action_id = propose_notice(w, adapter, f"{template}: {request}", template=template)
        assert w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now()).outcome is (
            DispatchOutcome.CONFIRMED
        )
    assert len(fake.sent) == 3 and all("entities" not in body for body in fake.sent)


# --- 4. the command menu at start ----------------------------------------------------------------


def opened(tmp_path: Path) -> tuple[FakeTelegram, Any, Path]:
    fake, env, db, _w, _obligation = run_command_world(tmp_path)
    return fake, env, db


def test_the_menu_is_sent_once_at_start_with_exactly_the_fixed_list(tmp_path: Path) -> None:
    fake, env, db = opened(tmp_path)
    with open_store(db) as store:
        channel = open_telegram_channel(store, env, OWNER)
        assert channel is not None
        channel.prepare()
        channel.prepare()  # the supervisor may call it again after a failed start
        channel.close()

    assert fake.count("setMyCommands") == 1
    (body,) = fake.menus
    assert body["commands"] == [
        {"command": e.name, "description": e.description} for e in OWNER_MENU
    ]
    assert body["scope"] == {"type": "chat", "chat_id": USER_ID}
    assert fake.methods() <= {"getMe", "deleteWebhook", "setMyCommands"}


@pytest.mark.parametrize(
    "answer",
    [
        lambda _r: failure(429, retry_after=3),
        lambda _r: httpx.Response(500),
        lambda _r: failure(404, "Not Found"),
        lambda _r: failure(403, BLOCKED),
        raise_error(lambda r: httpx.ConnectTimeout("x", request=r)),
    ],
)
def test_a_failing_menu_call_never_fails_the_start_and_is_not_retried(
    tmp_path: Path, answer: Any, caplog: pytest.LogCaptureFixture
) -> None:
    fake, env, db = opened(tmp_path)
    fake.next["setMyCommands"] = answer
    with open_store(db) as store, caplog.at_level(logging.DEBUG):
        channel = open_telegram_channel(store, env, OWNER)
        assert channel is not None
        bot = channel.prepare()
        channel.prepare()
        channel.close()

    assert bot.bot_id == BOT_ID and fake.count("setMyCommands") == 1
    assert fake.count("deleteWebhook") == 2  # the rest of the start went on as usual
    assert TOKEN not in caplog.text and "api.telegram.org" not in caplog.text


def test_the_menu_is_not_sent_for_the_wrong_bot(tmp_path: Path) -> None:
    fake, env, db = opened(tmp_path)
    fake.next["getMe"] = lambda _r: ok(
        {"id": BOT_ID + 1, "is_bot": True, "username": "other_bot", "first_name": "B"}
    )
    with open_store(db) as store:
        channel = open_telegram_channel(store, env, OWNER)
        assert channel is not None
        with pytest.raises(PaError):
            channel.prepare()
        channel.close()
    assert fake.count("setMyCommands") == 0


# --- 5. the poller's classification --------------------------------------------------------------


def test_a_404_on_get_updates_is_a_bad_token_and_stops_the_poller_at_once(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    sleeps: list[float] = []
    rig.fake.script["getUpdates"] = [lambda _r: failure(404, "Not Found")] * 5

    with caplog.at_level(logging.DEBUG), pytest.raises(TelegramApiError) as caught:
        rig.poller.run(lambda: False, sleep=sleeps.append, timeout_s=0)

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert sleeps == [] and rig.fake.count("getUpdates") == 1  # no backoff, no second call
    assert sum("poller stopped" in r.getMessage() for r in caplog.records) == 1
    assert TOKEN not in caplog.text and TOKEN not in str(caught.value)


def test_a_blocked_bot_marks_the_target_dead_until_the_owner_writes_again(rig: Rig) -> None:
    rig.say(1, "/status")
    rig.fake.next["sendMessage"] = lambda _r: failure(403, BLOCKED)

    rig.poller.poll_once(0)

    assert rig.poller.results[0].outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert rig.adapter.blocked_note() == BLOCKED_NOTE
    assert "John AI" in BLOCKED_NOTE and "unblock" in BLOCKED_NOTE
    assert rows(rig.w.store, "SELECT state FROM actions")[0]["state"] == "known_not_sent"
    assert rig.fake.count("sendMessage") == 1

    # While it is dead nothing is attempted: the reminder is not even leased.
    report = deliver_due_reminders(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock, "worker_1")
    assert report == ReminderReport(held=True) and rig.fake.count("sendMessage") == 1
    assert rig.adapter.hold_reason() is not None

    # The owner unblocked the bot and wrote: that proves the chat is reachable again.
    rig.say(2, "/status")
    rig.poller.poll_once(0)

    assert rig.adapter.blocked_note() is None and rig.adapter.hold_reason() is None
    assert rig.fake.count("sendMessage") == 2 and len(rig.fake.sent) == 1
    after = deliver_due_reminders(rig.w.ctx, rig.w.store, rig.adapter, rig.w.clock, "worker_1")
    assert after == ReminderReport(delivered=1)


def test_a_dead_target_is_cleared_by_a_confirmed_send_too(w: World) -> None:
    fake = FakeTelegram()
    adapter = telegram_adapter(w, fake)
    fake.next["sendMessage"] = lambda _r: failure(403, BLOCKED)
    with pytest.raises(KnownNotSent):
        adapter.execute(notify_owner_payload(OWNER, target=adapter.chat_id, text="a"), "c1")
    assert adapter.blocked_note() == BLOCKED_NOTE
    adapter.owner_is_reachable()
    adapter.execute(notify_owner_payload(OWNER, target=adapter.chat_id, text="b"), "c2")
    assert adapter.blocked_note() is None and len(fake.sent) == 1


def test_another_403_does_not_mark_the_target_dead(rig: Rig) -> None:
    rig.say(1, "/status")
    rig.fake.next["sendMessage"] = lambda _r: failure(403, "Forbidden: some other reason")
    rig.poller.poll_once(0)
    assert rig.adapter.blocked_note() is None and rig.adapter.hold_reason() is None


def test_a_failure_that_is_not_a_pa_error_in_one_update_is_contained(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rig.say(1, "/status")
    rig.say(2, "/tasks")
    original = rig.poller._loop.process  # pyright: ignore[reportPrivateUsage] - patch point
    seen: list[str] = []

    def process(msg: Any) -> Any:
        seen.append(msg.text)
        if msg.text == "/status":
            raise ValueError(f"boom {TOKEN} {OWNER_WORDS}")  # a library error with content
        return original(msg)

    monkeypatch.setattr(rig.poller._loop, "process", process)  # pyright: ignore[reportPrivateUsage]

    with caplog.at_level(logging.DEBUG):
        handled = rig.poller.poll_once(0)

    assert handled == 2 and seen == ["/status", "/tasks"]  # the next update was handled
    assert rig.poller.stats.loop_errors == 1 and len(rig.fake.sent) == 1
    assert rig.files.read_offset() == 2  # and the poison update is not fetched again
    assert "ValueError" in caplog.text  # the class name is the whole diagnosis
    assert TOKEN not in caplog.text and OWNER_WORDS not in caplog.text


def test_a_keyboard_interrupt_is_not_contained(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.say(1, "/status")

    def process(_msg: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(rig.poller._loop, "process", process)  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(KeyboardInterrupt):
        rig.poller.poll_once(0)


def test_the_reconnect_backoff_has_jitter_that_never_shortens_a_wait(rig: Rig) -> None:
    rig.fake.script["getUpdates"] = [
        lambda _r: httpx.Response(502),
        lambda _r: httpx.Response(502),
        lambda _r: httpx.Response(502),
        lambda _r: failure(429, retry_after=9),
    ]
    sleeps: list[float] = []
    rig.poller.run(lambda: len(sleeps) == 4, sleep=sleeps.append, timeout_s=0, jitter=lambda: 1.0)
    assert sleeps == pytest.approx([1.1, 2.2, 4.4, 9.9])  # at most 10 percent on top

    rig.fake.script["getUpdates"] = [lambda _r: httpx.Response(502)] * 3
    plain: list[float] = []
    rig.poller.run(lambda: len(plain) == 3, sleep=plain.append, timeout_s=0, jitter=lambda: 0.0)
    assert plain == [1.0, 2.0, 4.0]


def test_the_default_jitter_is_random_but_bounded(rig: Rig) -> None:
    def waits() -> list[float]:
        rig.fake.script["getUpdates"] = [lambda _r: httpx.Response(502)] * 6
        found: list[float] = []
        rig.poller.run(lambda: len(found) == 6, sleep=found.append, timeout_s=0)
        return found

    first, second = waits(), waits()
    for sequence in (first, second):
        for given, nominal in zip(sequence, [1, 2, 4, 8, 16, 32], strict=True):
            assert nominal <= given <= nominal * 1.1 + 1e-9
    assert first != second  # two runs do not retry in lockstep


# --- 6. no token and no message text in any log or health line -----------------------------------


def test_nothing_the_transport_says_carries_the_token_or_the_owner_words(
    rig: Rig, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "second").mkdir()
    w = build_world(tmp_path / "second")  # the rig owns tmp_path itself
    said: list[str] = []
    with caplog.at_level(logging.DEBUG):
        # A 404, a blocked bot, a flood wait and a contained failure, each with owner words around.
        for status, description in ((404, f"Not Found {OWNER_WORDS}"), (403, BLOCKED)):
            rig.fake.next["getUpdates"] = lambda _r, s=status, d=description: failure(s, d)
            with pytest.raises(TelegramApiError) as caught:
                rig.poller.poll_once(0)
            said += [str(caught.value), repr(caught.value)]
        rig.say(1, f"/status {OWNER_WORDS}")
        rig.fake.next["sendMessage"] = lambda _r: failure(429, OWNER_WORDS, retry_after=30)
        rig.poller.poll_once(0)
        said += [rig.adapter.hold_reason() or "", rig.adapter.blocked_note() or ""]
        rig.say(2, f"/tasks {OWNER_WORDS}")
        rig.fake.next["sendMessage"] = lambda _r: failure(403, BLOCKED)
        rig.w.clock.advance(timedelta(seconds=40))
        rig.poller.poll_once(0)
        said += [rig.adapter.hold_reason() or "", rig.adapter.blocked_note() or ""]

        fake = FakeTelegram()
        adapter = telegram_adapter(w, fake)
        fake.next["sendMessage"] = lambda _r: failure(429, OWNER_WORDS, retry_after=30)
        with pytest.raises(KnownNotSent) as refused:
            adapter.execute(notify_owner_payload(OWNER, target=adapter.chat_id, text="x"), "c")
        said += [str(refused.value), adapter.hold_reason() or ""]
        action_id = propose_notice(w, adapter, f"notice {OWNER_WORDS}")
        with pytest.raises(PaError) as held:
            w.outbox.dispatch(w.ctx, action_id, adapter, w.clock.now())
        said.append(str(held.value))

    everything = caplog.text + "\n".join(said)
    assert TOKEN not in everything and "api.telegram.org" not in everything
    assert OWNER_WORDS not in everything and "synthetic_pa_bot" not in everything
    assert str(USER_ID) not in caplog.text  # logs name no chat or account number
    w.store.close()


# --- what `pa run` shows (the supervisor's health lines) -----------------------------------------


@pytest.mark.anyio
async def test_a_blocked_bot_is_one_health_line_until_the_owner_writes_again(
    tmp_path: Path,
) -> None:
    rig, _, channel = world_rig(tmp_path)
    state: dict[str, str | None] = {"note": BLOCKED_NOTE}
    # The fake channel gains the optional port the way `TelegramChannel` has it.
    channel.blocked_note = lambda: state["note"]  # pyright: ignore[reportAttributeAccessIssue] - optional port added to the fake

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        await rig.vt.run_for(timedelta(seconds=30))
        shown = [ln for ln in sup.health.status_lines() if ln.startswith("owner_channel")]
        state["note"] = None
        await rig.vt.run_for(timedelta(seconds=30))
        cleared = [ln for ln in sup.health.status_lines() if ln.startswith("owner_channel")]

    assert len(shown) == 1 and BLOCKED_NOTE in shown[0]
    assert TOKEN not in shown[0]
    assert cleared == []


@pytest.mark.anyio
async def test_a_404_from_the_bot_api_stops_the_poller_like_a_401_with_one_health_line(
    tmp_path: Path,
) -> None:
    with pytest.raises(TelegramApiError) as caught:
        TelegramClient._result("getUpdates", failure(404, "Not Found"))  # pyright: ignore[reportPrivateUsage] - the real classification
    rig, _, channel = world_rig(tmp_path, script=[caught.value])

    async with running(rig.supervisor(WORLD_OWNER)) as sup:
        # D3.20a: the channel is opened again every five minutes, so look before that.
        await rig.vt.run_for(timedelta(minutes=4))
        lines = [ln for ln in sup.health.status_lines() if ln.startswith("owner_channel")]

    assert channel.polls == 1  # not polled again with a token Telegram does not know
    assert len(lines) == 1 and "stopped" in lines[0] and "permission_denied" in lines[0]


# --- review fixes: a 404 is terminal only from Telegram, a locked database is retried, ----------
# --- and only a fresh owner message ends a blocked-bot hold --------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        lambda _r: httpx.Response(404),
        lambda _r: httpx.Response(404, text="<html>Not Found</html>"),
        lambda _r: httpx.Response(404, json={"description": "Not Found"}),
        lambda _r: httpx.Response(404, json={"ok": True, "result": []}),
        lambda _r: httpx.Response(404, json=["not", "an", "object"]),
    ],
)
def test_a_404_that_is_not_a_telegram_error_backs_off_and_does_not_stop_the_poller(
    rig: Rig, answer: Any
) -> None:
    """A proxy, a captive portal or a CDN can answer 404 for the Bot API path. Only Telegram's
    own error body (`ok: false`) says the token is unknown; anything else is an outage."""
    rig.fake.script["getUpdates"] = [answer]
    sleeps: list[float] = []
    rig.say(1, "/status")
    rig.poller.run(
        lambda: len(rig.fake.sent) == 1,
        sleep=sleeps.append,
        timeout_s=0,
        jitter=lambda: 0.0,
    )
    assert sleeps == [1.0]  # the normal backoff, then the next poll worked
    assert len(rig.fake.sent) == 1


def say_blocked(rig: Rig) -> None:
    """The bot is blocked: the first reply is refused with 403."""
    rig.say(1, "/status")
    rig.fake.next["sendMessage"] = lambda _r: failure(403, BLOCKED)
    rig.poller.poll_once(0)
    assert rig.adapter.blocked_note() == BLOCKED_NOTE


def test_a_redelivered_old_message_does_not_end_a_blocked_bot_hold(rig: Rig) -> None:
    say_blocked(rig)
    (rig.files._dir / "offset").unlink()  # pyright: ignore[reportPrivateUsage] - lose the offset
    rig.fake.pending = [update(1, message(1001, "/status", date=rig.date))]

    rig.poller.poll_once(0)  # Telegram hands the same message over again

    assert rig.poller.results[-1].outcome is LoopOutcome.DUPLICATE
    assert rig.adapter.blocked_note() == BLOCKED_NOTE  # still held: nothing proves a change


def test_a_forwarded_or_edited_owner_message_does_not_end_the_hold_but_a_fresh_one_does(
    rig: Rig,
) -> None:
    say_blocked(rig)
    rig.say(2, "/status", forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)})
    rig.fake.pending.append(
        update(3, message(3003, "/status", date=rig.date, edit_date=rig.date + 5), edited=True)
    )
    rig.poller.poll_once(0)
    assert rig.adapter.blocked_note() == BLOCKED_NOTE

    rig.say(4, "/status")
    rig.poller.poll_once(0)
    assert rig.adapter.blocked_note() is None


def test_a_stranger_does_not_end_the_hold(rig: Rig) -> None:
    say_blocked(rig)
    rig.fake.pending.append(
        update(
            5,
            message(
                5005, "/status", date=rig.date, sender=user(OTHER_USER_ID), chat_id=OTHER_USER_ID
            ),
        )
    )
    rig.poller.poll_once(0)
    assert rig.adapter.blocked_note() == BLOCKED_NOTE


def locked(rig: Rig, monkeypatch: pytest.MonkeyPatch, *, on: str) -> list[str]:
    """Make `process` raise `database is locked` for the message whose text is `on`, once."""
    original = rig.poller._loop.process  # pyright: ignore[reportPrivateUsage] - patch point
    seen: list[str] = []

    def process(msg: Any) -> Any:
        seen.append(msg.text)
        if msg.text == on and seen.count(on) == 1:
            raise sqlite3.OperationalError("database is locked")
        return original(msg)

    monkeypatch.setattr(rig.poller._loop, "process", process)  # pyright: ignore[reportPrivateUsage]
    return seen


def test_a_locked_database_retries_the_poll_instead_of_losing_the_message(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.say(1, "/status")
    locked(rig, monkeypatch, on="/status")

    with pytest.raises(sqlite3.OperationalError):
        rig.poller.poll_once(0)
    assert rig.files.read_offset() == 0 and rig.fake.sent == []  # nothing was confirmed

    rig.poller.poll_once(0)  # Telegram hands the update over again
    assert len(rig.fake.sent) == 1 and rig.files.read_offset() == 1


def test_a_locked_database_mid_batch_does_not_answer_the_first_message_twice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.say(1, "/status")
    rig.say(2, "/tasks")
    locked(rig, monkeypatch, on="/tasks")

    with pytest.raises(sqlite3.OperationalError):
        rig.poller.poll_once(0)
    assert rig.files.read_offset() == 0 and len(rig.fake.sent) == 1  # /status was answered

    rig.poller.poll_once(0)  # the whole batch again: the seen-store refuses /status
    assert len(rig.fake.sent) == 2 and rig.files.read_offset() == 2
    assert [b["text"].startswith("Open tasks") for b in rig.fake.sent] == [False, True]


def test_the_run_loop_backs_off_on_a_locked_database_and_goes_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.say(1, "/status")
    locked(rig, monkeypatch, on="/status")
    sleeps: list[float] = []

    rig.poller.run(
        lambda: len(rig.fake.sent) == 1, sleep=sleeps.append, timeout_s=0, jitter=lambda: 0.0
    )

    assert sleeps == [1.0] and len(rig.fake.sent) == 1


def test_any_other_exception_is_still_contained_and_the_update_is_confirmed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.say(1, "/status")

    def process(_msg: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(rig.poller._loop, "process", process)  # pyright: ignore[reportPrivateUsage]
    rig.poller.poll_once(0)
    assert rig.poller.stats.loop_errors == 1 and rig.files.read_offset() == 1
