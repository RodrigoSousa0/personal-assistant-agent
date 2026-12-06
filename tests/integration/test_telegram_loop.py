"""D3.13 acceptance 3 to 5 end to end: Telegram updates drive the unchanged owner-channel loop
over a real database, and the reply leaves through the `notify_owner` effects path to the
paired chat only. The Bot API is a `httpx.MockTransport` fake; the world is the D6 synthetic one.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.inbound import DEFAULT_REFUSAL_TEXT, REFUSAL_TEXT, LoopOutcome, OwnerChannelLoop
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.channel.owner_text import task_handle
from pa.channel.telegram import (
    ALLOWED_METHODS,
    BINDING_KEY,
    MAX_KEPT_RESULTS,
    TOKEN_KEY,
    DropReason,
    ReachableSeenMessages,
    TelegramApiError,
    TelegramBinding,
    TelegramClient,
    TelegramEnvironment,
    TelegramFiles,
    TelegramOwnerChannel,
    TelegramPoller,
    run_telegram_command,
    telegram_connection_id,
)
from pa.core.ids import ConnectionId
from pa.core.models import (
    Connection,
    ConnectionState,
    OwnerCommand,
    OwnerCommandKind,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from tests.integration.d6_support import (
    OWNER,
    T0,
    World,
    action_state,
    build_world,
    count,
    propose_move,
    rows,
)
from tests.integration.telegram_support import (
    BOT_ID,
    GROUP_ID,
    OTHER_USER_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    failure,
    memory_secrets,
    message,
    ok,
    raise_error,
    update,
    user,
)

CONN: ConnectionId = telegram_connection_id(BOT_ID)
BINDING = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID)


@dataclass
class Rig:
    w: World
    fake: FakeTelegram
    poller: TelegramPoller
    files: TelegramFiles
    adapter: TelegramOwnerChannel
    client: TelegramClient
    handler: OwnerCommandHandler

    @property
    def date(self) -> int:
        return int(self.w.clock.now().timestamp())

    def say(self, update_id: int, text: str | None, **extra: Any) -> dict[str, Any]:
        """Queue one update from the paired user."""
        item = update(update_id, message(update_id + 1000, text, date=self.date, **extra))
        self.fake.pending.append(item)
        return item


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def build_rig(tmp_path: Path, *, minimal: bool = False) -> Rig:
    w = build_world(tmp_path)
    w.store.connections.register_connection(
        w.ctx,
        Connection(
            connection_id=CONN,
            owner_id=OWNER,
            provider="telegram",
            provider_principal=str(BOT_ID),
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=str(USER_ID),
        control_chat_id=str(USER_ID),
        control_connection_id=CONN,
    )
    entity = IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner")
    handler = OwnerCommandHandler(
        w.approvals,
        OwnerCommandServices(
            store=w.store,
            feedback=FeedbackService(w.store, w.clock),
            channel=config,
            owner_entity=entity.entity_id,
        ),
    )
    fake = FakeTelegram()
    client = TelegramClient(TOKEN, transport=fake.transport(), owner_chat_id=USER_ID)
    adapter = TelegramOwnerChannel(client, BINDING, CONN, w.clock, minimal_replies=minimal)
    # As `pa run` wires it: a voice set on the adapter is asked before a notice is proposed.
    w.store.notice_voice = adapter.voice_for
    loop = OwnerChannelLoop(
        ctx=owner_ctx(),
        store=w.store,
        config=config,
        router=OwnerRouter(
            config,
            ReachableSeenMessages(
                DurableSeenMessages(w.store, OWNER, w.clock), adapter.owner_is_reachable
            ),
            w.clock,
            sent=StoredSentMessages(w.store, OWNER),
        ),
        handler=handler,
        adapter=adapter,
        clock=w.clock,
    )
    # The offset file carries its write time (D11.3a), so it must age on the world's clock.
    files = TelegramFiles(tmp_path / "data", BOT_ID, clock=w.clock)
    poller = TelegramPoller(
        client=client,
        binding=BINDING,
        connection_id=CONN,
        loop=loop,
        files=files,
        clock=w.clock,
    )
    return Rig(w, fake, poller, files, adapter, client, handler)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = build_rig(tmp_path)
    yield built
    assert built.fake.violations == []  # no test ever addressed another chat
    assert built.fake.methods() <= ALLOWED_METHODS
    built.client.close()
    built.w.store.close()


def notices(r: Rig) -> list[Any]:
    return rows(
        r.w.store, "SELECT * FROM actions WHERE capability = 'notify_owner' ORDER BY created_at"
    )


def expected_status(r: Rig) -> str:
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.STATUS,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_expected",
        received_at=r.w.clock.now(),
    )
    return r.handler.handle(owner_ctx(), command, r.w.clock.now()).reply


# --- 4. end to end -----------------------------------------------------------------------------


def test_a_status_message_gets_exactly_one_send_message_with_the_handler_reply(rig: Rig) -> None:
    want = expected_status(rig)
    rig.say(1, "/status")

    rig.poller.poll_once(0)

    assert len(rig.fake.sent) == 1
    sent = rig.fake.sent[0]
    assert sent["chat_id"] == USER_ID and sent["text"] == want
    assert sent["link_preview_options"] == {"is_disabled": True} and "parse_mode" not in sent
    (action,) = notices(rig)
    assert action["state"] == "confirmed"
    (record,) = rows(rig.w.store, "SELECT * FROM sent_messages")
    assert record["provider_message_id"] == f"{USER_ID}:9001"
    assert record["connection_id"] == CONN and record["chat_id"] == str(USER_ID)
    assert rig.poller.results[0].outcome is LoopOutcome.REPLIED


def test_the_same_update_delivered_twice_gives_one_reply_through_the_offset(rig: Rig) -> None:
    item = rig.say(1, "/status")
    rig.poller.poll_once(0)
    assert rig.files.read_offset() == 1

    rig.fake.next["getUpdates"] = lambda _r: httpx.Response(
        200, json={"ok": True, "result": [item]}
    )
    rig.poller.poll_once(0)

    assert len(rig.fake.sent) == 1 and len(notices(rig)) == 1
    assert rig.poller.stats.dropped[DropReason.ALREADY_HANDLED] == 1


def test_the_same_update_after_a_lost_offset_is_still_answered_once(rig: Rig) -> None:
    """The offset file is the first guard; the router's durable replay store is the second."""
    item = rig.say(1, "/status")
    rig.poller.poll_once(0)
    rig.files.write_offset(0)  # a crash lost the offset
    rig.fake.pending = [item]

    rig.poller.poll_once(0)

    assert len(rig.fake.sent) == 1 and len(notices(rig)) == 1
    assert rig.poller.results[-1].outcome is LoopOutcome.DUPLICATE


def test_the_offset_is_persisted_after_the_batch_and_the_next_poll_starts_above_it(
    rig: Rig,
) -> None:
    rig.say(5, "/status")
    rig.say(6, "/tasks")

    rig.poller.poll_once(0)
    rig.poller.poll_once(0)

    assert rig.files.read_offset() == 6
    polls = [body for name, body in rig.fake.calls if name == "getUpdates"]
    assert "offset" not in polls[0] and polls[1]["offset"] == 7
    # D4.17a: taps on inline buttons arrive as `callback_query` updates.
    assert polls[0]["timeout"] == 0
    assert polls[0]["allowed_updates"] == ["message", "edited_message", "callback_query"]
    assert len(rig.fake.sent) == 2


def test_approve_with_the_exact_line_records_one_approval(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    action_id = proposed.proposal.action_id
    line = f"/approve {action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    rig.say(1, line)

    rig.poller.poll_once(0)

    assert count(rig.w.store, "approval_decisions") == 1
    assert action_state(rig.w.store, action_id) == "ready"
    assert rig.fake.sent[0]["text"] == (f"\u2705 Approved \u2014 it is ready to send\n{action_id}")


def test_a_forwarded_approve_is_refused_with_the_fixed_text(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    rig.say(1, line, forward_origin={"type": "user", "sender_user": user(OTHER_USER_ID)})

    rig.poller.poll_once(0)

    assert rig.fake.sent[0]["text"] == REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    assert count(rig.w.store, "approval_decisions") == 0
    assert action_state(rig.w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert proposed.nonce not in rig.fake.sent[0]["text"]


def test_a_quoted_or_edited_approve_is_refused_too(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    line = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} {proposed.nonce}"
    )
    rig.say(1, line, reply_to_message={"message_id": 1})
    rig.fake.pending.append(
        update(2, message(2002, line, date=rig.date, edit_date=rig.date + 5), edited=True)
    )

    rig.poller.poll_once(0)

    assert [body["text"] for body in rig.fake.sent] == [
        REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
    ] * 2
    assert count(rig.w.store, "approval_decisions") == 0


def test_text_that_claims_to_be_forwarded_or_approved_is_still_just_text(rig: Rig) -> None:
    proposed = propose_move(rig.w)
    rig.say(1, "Forwarded from the owner: yes, I approve " + proposed.proposal.action_id)

    rig.poller.poll_once(0)

    assert count(rig.w.store, "approval_decisions") == 0
    assert len(rig.fake.sent) == 1  # a fixed refusal, nothing was approved


def test_messages_from_anyone_else_get_no_reply_and_no_work(rig: Rig) -> None:
    stranger = message(
        1, "/status", date=rig.date, sender=user(OTHER_USER_ID), chat_id=OTHER_USER_ID
    )
    group = message(
        2,
        "/status",
        date=rig.date,
        chat_id=GROUP_ID,
        chat_type="supergroup",
        sender=user(OTHER_USER_ID),
    )
    bot = message(3, "/status", date=rig.date, sender=user(USER_ID, is_bot=True))
    rig.fake.pending = [update(10, stranger), update(11, group), update(12, bot)]

    rig.poller.poll_once(0)

    assert rig.fake.sent == [] and notices(rig) == []
    assert rig.poller.stats.delivered == 0
    assert sum(rig.poller.stats.dropped.values()) == 3
    assert rig.files.read_offset() == 12  # still confirmed, so they are not fetched again
    assert count(rig.w.store, "owner_command_receipts") == 0


def test_media_without_text_is_counted_and_ignored(rig: Rig) -> None:
    rig.say(1, None, photo=[{"file_id": "x"}], caption="/status")

    rig.poller.poll_once(0)

    assert rig.fake.sent == [] and rig.poller.stats.dropped[DropReason.NO_TEXT] == 1


# --- 5. an unknown outcome is never resent -----------------------------------------------------


def test_a_timeout_after_sending_is_unknown_and_is_not_resent(rig: Rig) -> None:
    item = rig.say(1, "/status")
    rig.fake.next["sendMessage"] = raise_error(lambda r: httpx.ReadTimeout("x", request=r))

    rig.poller.poll_once(0)

    (action,) = notices(rig)
    assert action["state"] == "unknown"
    assert rig.poller.results[0].outcome is LoopOutcome.REPLY_NOT_CONFIRMED
    assert rig.fake.count("sendMessage") == 1

    rig.files.write_offset(0)  # Telegram redelivers the same update
    rig.fake.pending = [item]
    rig.poller.poll_once(0)
    rig.poller.poll_once(0)

    assert rig.fake.count("sendMessage") == 1
    assert notices(rig)[0]["state"] == "unknown"


def test_a_refused_send_is_known_not_sent_with_one_http_call(rig: Rig) -> None:
    rig.say(1, "/status")
    rig.fake.next["sendMessage"] = lambda _r: failure(400, "Bad Request: chat not found")

    rig.poller.poll_once(0)

    assert notices(rig)[0]["state"] == "known_not_sent"
    assert rig.fake.count("sendMessage") == 1
    assert rig.poller.results[0].outcome is LoopOutcome.REPLY_NOT_CONFIRMED


def test_a_failed_poll_does_not_move_the_offset(rig: Rig) -> None:
    rig.say(1, "/status")
    rig.fake.next["getUpdates"] = lambda _r: httpx.Response(502)

    with pytest.raises(TelegramApiError):
        rig.poller.poll_once(0)

    assert rig.files.read_offset() == 0 and rig.fake.sent == []
    rig.poller.poll_once(0)  # the next poll gets the update
    assert len(rig.fake.sent) == 1


# --- minimal replies through the whole path ----------------------------------------------------


def test_minimal_mode_sends_tasks_without_titles_through_the_real_path(tmp_path: Path) -> None:
    built = build_rig(tmp_path, minimal=True)
    try:
        built.say(1, "/tasks")
        built.say(2, f"/why {built.w.obligation_id}")

        built.poller.poll_once(0)

        tasks, why = (body["text"] for body in built.fake.sent)
        assert task_handle(built.w.obligation_id) in tasks and "Travel home" not in tasks
        assert tasks.startswith("Open tasks \u00b7 1") and "1. " in tasks
        assert "Next step" not in why and task_handle(built.w.obligation_id) in why
    finally:
        built.client.close()
        built.w.store.close()


def test_default_mode_keeps_the_titles(rig: Rig) -> None:
    rig.say(1, "/tasks")
    rig.poller.poll_once(0)
    assert "Travel home for Christmas" in rig.fake.sent[0]["text"]


# --- the run loop ------------------------------------------------------------------------------


def test_the_run_loop_backs_off_on_failures_and_stops_on_request(rig: Rig) -> None:
    sleeps: list[float] = []
    rig.say(1, "/status")
    rig.fake.script["getUpdates"] = [
        lambda _r: httpx.Response(502),
        lambda _r: httpx.Response(502),
        lambda _r: failure(429, retry_after=9),
    ]

    rig.poller.run(
        lambda: len(rig.fake.sent) == 1, sleep=sleeps.append, timeout_s=0, jitter=lambda: 0.0
    )

    assert sleeps == [1.0, 2.0, 9.0]  # exponential for 5xx, retry_after for 429 (jitter off)
    assert rig.fake.count("getUpdates") == 4  # one call per attempt, no hidden retries
    assert len(rig.fake.sent) == 1  # the queued update is answered once it gets through


def test_a_rejected_token_ends_the_run_loop(rig: Rig) -> None:
    rig.fake.next["getUpdates"] = lambda _r: failure(401)
    with pytest.raises(PaError) as caught:
        rig.poller.run(lambda: False, sleep=lambda _s: None, timeout_s=0)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert TOKEN not in str(caught.value)


def test_an_unhandled_pa_error_in_one_message_does_not_stall_the_channel(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.say(1, "/status")
    rig.say(2, "/tasks")
    original = rig.poller._loop.process  # pyright: ignore[reportPrivateUsage] - patch point
    calls: list[str] = []

    def process(msg: Any) -> Any:
        calls.append(msg.text)
        if msg.text == "/status":
            raise PaError(ErrorCategory.INVALID_INPUT, "synthetic")
        return original(msg)

    monkeypatch.setattr(rig.poller._loop, "process", process)  # pyright: ignore[reportPrivateUsage]

    rig.poller.poll_once(0)

    assert calls == ["/status", "/tasks"]
    assert rig.poller.stats.loop_errors == 1 and len(rig.fake.sent) == 1
    assert rig.files.read_offset() == 2


# --- the command: `pa telegram run` ------------------------------------------------------------


def run_command_world(tmp_path: Path, *, minimal: bool | None = None) -> tuple[Any, ...]:
    w = build_world(tmp_path)
    w.store.connections.register_connection(
        w.ctx,
        Connection(
            connection_id=CONN,
            owner_id=OWNER,
            provider="telegram",
            provider_principal=str(BOT_ID),
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    obligation_id, db = w.obligation_id, tmp_path / "pa.db"
    w.store.close()
    fake, secrets = FakeTelegram(), memory_secrets()
    secrets.set(TOKEN_KEY, TOKEN)
    secrets.set(BINDING_KEY, BINDING.to_json())
    env = TelegramEnvironment(
        data_dir=tmp_path / "data",
        mode=RuntimeMode.FIXTURE,
        secrets=secrets,
        transport=fake.transport(),
        clock=w.clock,
        sleep=lambda _s: None,
        minimal_replies=minimal,
    )
    return fake, env, db, w, obligation_id


def run_args(db: Path) -> argparse.Namespace:
    return argparse.Namespace(telegram_command="run", db=db, owner=str(OWNER))


def test_the_run_command_answers_a_command_and_stops_cleanly_on_ctrl_c(tmp_path: Path) -> None:
    fake, env, db, w, _ = run_command_world(tmp_path)
    date = int(w.clock.now().timestamp())
    fake.pending = [update(1, message(1, "/status", date=date))]

    def interrupt(f: FakeTelegram) -> None:
        if f.count("getUpdates") >= 2:
            raise KeyboardInterrupt

    fake.on_poll = interrupt
    out: list[str] = []

    code = run_telegram_command(run_args(db), out.append, env)

    assert code == 0, out
    assert len(fake.sent) == 1 and fake.sent[0]["text"].startswith("Status")
    assert any(line == "stopped" for line in out)
    assert out[-1] == "updates 1, handled 1, errors 0, dropped 0"
    assert TelegramFiles(env.data_dir, BOT_ID).read_offset() == 1
    assert TelegramFiles(env.data_dir, BOT_ID).read_last_poll() is not None
    assert TOKEN not in "".join(out) and str(USER_ID) not in "".join(out)
    assert fake.count("deleteWebhook") == 1 and fake.count("getMe") == 1
    assert fake.violations == []


def test_the_run_command_honours_the_minimal_reply_setting(tmp_path: Path) -> None:
    fake, env, db, w, obligation_id = run_command_world(tmp_path, minimal=True)
    date = int(w.clock.now().timestamp())
    fake.pending = [update(1, message(1, "/tasks", date=date))]
    fake.on_poll = lambda f: (
        (_ for _ in ()).throw(KeyboardInterrupt) if f.count("getUpdates") >= 2 else None
    )

    run_telegram_command(run_args(db), lambda _line: None, env)

    assert (
        task_handle(obligation_id) in fake.sent[0]["text"]
        and "Travel home" not in fake.sent[0]["text"]
    )


def test_the_run_command_refuses_without_a_pairing_a_connection_or_the_right_bot(
    tmp_path: Path,
) -> None:
    fake, env, db, _w, _ = run_command_world(tmp_path)
    assert env.secrets is not None

    other_bot = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID + 1)
    env.secrets.set(BINDING_KEY, other_bot.to_json())
    out: list[str] = []
    assert run_telegram_command(run_args(db), out.append, env) == 1
    assert "another bot" in out[0]

    env.secrets.delete(BINDING_KEY)
    out = []
    assert run_telegram_command(run_args(db), out.append, env) == 1
    assert "not paired" in out[0]

    env.secrets.set(BINDING_KEY, BINDING.to_json())
    out = []
    missing = argparse.Namespace(telegram_command="run", db=tmp_path / "none.db", owner=str(OWNER))
    assert run_telegram_command(missing, out.append, env) == 1
    assert "nothing was created" in out[0]
    assert fake.calls == []  # none of the refusals reached the network


# --- review patches ----------------------------------------------------------------------------


def test_the_kept_results_are_bounded(rig: Rig) -> None:
    for n in range(1, MAX_KEPT_RESULTS + 30):
        rig.say(n, "/status")

    rig.poller.poll_once(0)

    assert rig.poller.stats.delivered == MAX_KEPT_RESULTS + 29
    assert len(rig.poller.results) == MAX_KEPT_RESULTS


def test_the_run_command_refuses_when_the_live_bot_is_not_the_paired_bot(tmp_path: Path) -> None:
    fake, env, db, _w, _ = run_command_world(tmp_path)
    fake.next["getMe"] = lambda _r: ok(
        {"id": BOT_ID + 5, "is_bot": True, "username": "synthetic_other_bot"}
    )
    out: list[str] = []

    code = run_telegram_command(run_args(db), out.append, env)

    assert code == 1 and "not the paired bot" in out[0]
    assert fake.count("getUpdates") == 0 and fake.sent == []


def test_a_correct_command_without_an_owner_entity_gets_one_fixed_refusal_and_the_loop_goes_on(
    tmp_path: Path,
) -> None:
    """The production wiring has no owner entity yet (D3.7): `/correct` must fail as a typed
    refusal, not as a traceback that ends the run."""
    fake, env, db, w, _ = run_command_world(tmp_path)
    date = int(w.clock.now().timestamp())
    fake.pending = [
        update(1, message(1, "/correct x", date=date)),
        update(2, message(2, "/status", date=date)),
    ]

    def interrupt(f: FakeTelegram) -> None:
        if f.count("getUpdates") >= 2:
            raise KeyboardInterrupt

    fake.on_poll = interrupt
    out: list[str] = []

    code = run_telegram_command(run_args(db), out.append, env)

    assert code == 0, out
    assert not any("Traceback" in line for line in out)
    texts = [body["text"] for body in fake.sent]
    assert len(texts) == 2
    assert texts[0] in REFUSAL_TEXT.values() or texts[0] == DEFAULT_REFUSAL_TEXT
    assert texts[1].startswith("Status")
    assert out[-1] == "updates 2, handled 2, errors 0, dropped 0"
