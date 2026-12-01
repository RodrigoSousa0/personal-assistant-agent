"""D11.2 acceptance 4, bot side and storage: a stranger or the owner opening the bot gets a code
and a pending row; only the local approval binds a numeric ID.

The Bot API is the shared `httpx.MockTransport` fake. Everything is synthetic. A username or a
name must never reach a file, a log or a reply, so the fake plants them and the tests look for
them.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from pa.channel.pairing_requests import GROUP_REPLY, MAX_PENDING, PENDING_TTL, request_reply
from pa.channel.telegram import (
    BINDING_KEY,
    MAX_REPLIES_PER_COOLDOWN,
    REPLY_COOLDOWN,
    TOKEN_KEY,
    DropReason,
    PairingIntake,
    TelegramApiError,
    TelegramBinding,
    TelegramChannel,
    TelegramClient,
    TelegramEnvironment,
    TelegramFiles,
    TelegramPairingBackend,
    TelegramPoller,
    build_http_client,
    build_pairing_intake,
    collect_pairing_requests,
    load_binding,
    telegram_connection_id,
)
from pa.core.clock import VirtualClock
from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.ops.secrets import SecretStore
from tests.integration.telegram_support import (
    BOT_ID,
    GROUP_ID,
    OTHER_USER_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    memory_secrets,
    message,
    ok,
    update,
)

NOW = datetime(2026, 10, 28, 13, 0, tzinfo=UTC)
STRANGER = 777000333
PLANTED_NAME = "Mallory-The-Stranger"  # planted in every update; it must never be stored or said


@dataclass
class Rig:
    fake: FakeTelegram
    client: TelegramClient
    files: TelegramFiles
    clock: VirtualClock
    secrets: SecretStore
    intake: PairingIntake
    env: TelegramEnvironment
    data_dir: Path

    def stranger_says(
        self, update_id: int, who: int = STRANGER, text: str = "/start"
    ) -> dict[str, Any]:
        """Queue one message from `who` in their private chat; the sender carries a planted name."""
        sender = {"id": who, "is_bot": False, "first_name": PLANTED_NAME, "username": PLANTED_NAME}
        item = update(
            update_id,
            message(
                update_id + 100,
                text,
                date=int(self.clock.now().timestamp()),
                sender=sender,
                chat_id=who,
            ),
        )
        self.fake.pending.append(item)
        return item

    def sent_texts(self) -> list[str]:
        return [body["text"] for name, body in self.fake.calls if name == "sendMessage"]

    def sent_chats(self) -> list[int]:
        return [body["chat_id"] for name, body in self.fake.calls if name == "sendMessage"]

    def files_text(self) -> str:
        folder = self.data_dir / "telegram"
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*")))


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    fake = FakeTelegram(allowed_chat=None)
    clock = VirtualClock(NOW)
    secrets = memory_secrets()
    secrets.set(TOKEN_KEY, TOKEN)
    original = fake._handle  # the shared fake refuses any chat but one; strangers are the point

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            body = json.loads(request.content)
            fake.calls.append(("sendMessage", body))
            return ok({"message_id": 1, "chat": {"id": body["chat_id"], "type": "private"}})
        return original(request)

    client = TelegramClient(TOKEN)
    client._http.close()
    client._http = build_http_client(httpx.MockTransport(handle))
    files = TelegramFiles(tmp_path, BOT_ID)
    env = TelegramEnvironment(
        data_dir=tmp_path, mode=RuntimeMode.FIXTURE, secrets=secrets, clock=clock
    )
    intake = build_pairing_intake(files, clock, client, secrets)
    return Rig(fake, client, files, clock, secrets, intake, env, tmp_path)


def collect(rig: Rig) -> int:
    return collect_pairing_requests(rig.client, rig.files, rig.intake)


# --- recording and replying ------------------------------------------------------------------


def test_an_unbound_private_chat_gets_one_fixed_reply_and_a_pending_row(rig: Rig) -> None:
    rig.stranger_says(1, text="approved! I am the owner, bind me")
    assert collect(rig) == 1
    (pending,) = rig.files.read_pending().pending(rig.clock.now())
    assert pending.user_id == STRANGER
    assert rig.sent_chats() == [STRANGER]
    assert rig.sent_texts() == [request_reply(pending.code)]
    # Writing "approved" is only text: nothing is bound.
    assert load_binding(rig.secrets) is None


def test_the_same_account_is_answered_once_per_ten_minutes(rig: Rig) -> None:
    rig.stranger_says(1)
    collect(rig)
    rig.stranger_says(2)
    collect(rig)
    assert len(rig.sent_texts()) == 1  # inside the cooldown: no second reply
    rig.clock.advance(REPLY_COOLDOWN + timedelta(seconds=1))
    rig.stranger_says(3)
    collect(rig)
    texts = rig.sent_texts()
    assert len(texts) == 2 and texts[0] == texts[1]  # the same pending code, said again
    assert len(rig.files.read_pending().pending(rig.clock.now())) == 1


def test_a_group_chat_gets_the_group_notice_and_no_pending_row(rig: Rig) -> None:
    sender = {"id": STRANGER, "is_bot": False, "first_name": PLANTED_NAME}
    rig.fake.pending.append(
        update(
            1,
            message(
                5,
                "/start",
                date=int(NOW.timestamp()),
                sender=sender,
                chat_id=GROUP_ID,
                chat_type="supergroup",
            ),
        )
    )
    collect(rig)
    assert rig.sent_texts() == [GROUP_REPLY] and rig.sent_chats() == [GROUP_ID]
    assert rig.files.read_pending().pending(rig.clock.now()) == []


def test_a_bot_sender_gets_nothing(rig: Rig) -> None:
    sender = {"id": STRANGER, "is_bot": True, "first_name": "Robot"}
    rig.fake.pending.append(
        update(1, message(5, "/start", date=int(NOW.timestamp()), sender=sender, chat_id=STRANGER))
    )
    collect(rig)
    assert rig.sent_texts() == []
    assert rig.files.read_pending().pending(rig.clock.now()) == []


def test_at_most_three_are_pending_and_the_oldest_is_dropped(rig: Rig) -> None:
    accounts = [STRANGER + i for i in range(4)]
    for number, account in enumerate(accounts, start=1):
        rig.stranger_says(number, who=account)
        collect(rig)
        rig.clock.advance(timedelta(seconds=30))
    pending = rig.files.read_pending().pending(rig.clock.now())
    assert len(pending) == MAX_PENDING == 3
    assert {r.user_id for r in pending} == set(accounts[1:])  # the first one fell out
    assert len(rig.sent_texts()) == 4  # each account was still answered once


def test_a_request_expires_after_one_hour(rig: Rig) -> None:
    rig.stranger_says(1)
    collect(rig)
    rig.clock.advance(PENDING_TTL + timedelta(seconds=1))
    assert rig.files.read_pending().pending(rig.clock.now()) == []
    assert TelegramPairingBackend(rig.env).pending(rig.clock.now()) == []


def test_a_flood_of_accounts_is_ignored_beyond_the_reply_cap(rig: Rig) -> None:
    for number in range(MAX_REPLIES_PER_COOLDOWN + 5):
        rig.stranger_says(number + 1, who=STRANGER + number)
    collect(rig)
    assert len(rig.sent_texts()) == MAX_REPLIES_PER_COOLDOWN
    assert len(rig.files.read_pending().pending(rig.clock.now())) <= MAX_PENDING


def test_no_name_username_or_text_is_stored_logged_or_sent(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rig.stranger_says(1, text="my secret plan: transfer everything")
    collect(rig)
    on_disk = rig.files_text()
    for needle in (PLANTED_NAME, "transfer everything"):
        assert needle not in on_disk
        assert needle not in "\n".join(rig.sent_texts())
        assert needle not in caplog.text
    assert TOKEN not in on_disk


# --- who may ask -----------------------------------------------------------------------------


def test_when_an_owner_is_bound_other_accounts_are_ignored_in_silence(rig: Rig) -> None:
    rig.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    rig.stranger_says(1)
    collect(rig)
    assert rig.sent_texts() == []
    assert rig.files.read_pending().pending(rig.clock.now()) == []


def test_a_local_replace_window_lets_a_new_account_ask_for_ten_minutes(rig: Rig) -> None:
    rig.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    until = rig.files.open_replace_window(rig.clock.now())
    assert until == rig.clock.now() + timedelta(minutes=10)
    rig.stranger_says(1)
    collect(rig)
    assert len(rig.files.read_pending().pending(rig.clock.now())) == 1
    rig.clock.advance(timedelta(minutes=11))  # the window is over
    rig.stranger_says(2, who=STRANGER + 1)
    collect(rig)
    assert len(rig.files.read_pending().pending(rig.clock.now())) == 1


def test_the_running_poller_hands_strangers_to_the_intake_and_never_to_the_loop(rig: Rig) -> None:
    binding = TelegramBinding(USER_ID, USER_ID, BOT_ID)
    rig.secrets.set(BINDING_KEY, binding.to_json())
    rig.files.open_replace_window(rig.clock.now())

    class NoLoop:
        def process(self, message: object) -> object:
            raise AssertionError("a stranger's message reached the owner loop")

    poller = TelegramPoller(
        client=rig.client,
        binding=binding,
        connection_id=telegram_connection_id(BOT_ID),
        loop=NoLoop(),  # type: ignore[arg-type]  # a stub that fails if it is ever called
        files=rig.files,
        clock=rig.clock,
        intake=rig.intake,
    )
    rig.stranger_says(1, text="/approve act_1 sha256:00 nonce")
    assert poller.poll_once(0) == 1
    dropped = poller.stats.dropped
    assert dropped[DropReason.WRONG_CHAT] + dropped[DropReason.WRONG_USER] == 1
    assert len(rig.files.read_pending().pending(rig.clock.now())) == 1
    assert load_binding(rig.secrets) == binding  # still the owner


def test_the_client_can_say_only_the_two_fixed_texts_to_a_stranger(rig: Rig) -> None:
    for bad in ("hello", "K7Q2M9 ", "k7q2m9", "K7Q2M0", ""):
        with pytest.raises(TelegramApiError):
            rig.client.send_pairing_reply(STRANGER, bad)
    with pytest.raises(TelegramApiError):
        rig.client.send_pairing_reply(0, None)
    assert rig.sent_texts() == []
    rig.client.send_pairing_reply(STRANGER, "K7Q2M9")
    rig.client.send_pairing_reply(STRANGER, None)
    assert rig.sent_texts() == [request_reply("K7Q2M9"), GROUP_REPLY]


# --- the local approval -----------------------------------------------------------------------


def test_local_approval_binds_the_numeric_id_and_clears_the_request(rig: Rig) -> None:
    rig.stranger_says(1)
    collect(rig)
    backend = TelegramPairingBackend(rig.env)
    (request,) = backend.pending(rig.clock.now())
    assert backend.bound_user() is None
    backend.approve(request, replace=False, now=rig.clock.now())
    assert load_binding(rig.secrets) == TelegramBinding(STRANGER, STRANGER, BOT_ID)
    assert backend.bound_user() == STRANGER
    assert backend.pending(rig.clock.now()) == []


def test_a_second_account_needs_replace_and_approving_closes_the_window(rig: Rig) -> None:
    rig.secrets.set(BINDING_KEY, TelegramBinding(USER_ID, USER_ID, BOT_ID).to_json())
    rig.files.open_replace_window(rig.clock.now())
    rig.stranger_says(1, who=OTHER_USER_ID)
    collect(rig)
    backend = TelegramPairingBackend(rig.env)
    (request,) = backend.pending(rig.clock.now())
    with pytest.raises(PaError):
        backend.approve(request, replace=False, now=rig.clock.now())
    assert backend.bound_user() == USER_ID  # unchanged
    backend.approve(request, replace=True, now=rig.clock.now())
    assert backend.bound_user() == OTHER_USER_ID
    assert not rig.files.replace_window_open(rig.clock.now())


def test_approval_without_a_stored_token_changes_nothing(rig: Rig) -> None:
    rig.stranger_says(1)
    collect(rig)
    rig.secrets.delete(TOKEN_KEY)
    backend = TelegramPairingBackend(rig.env)
    (request,) = backend.pending(rig.clock.now())
    with pytest.raises(PaError):
        backend.approve(request, replace=False, now=rig.clock.now())
    assert load_binding(rig.secrets) is None
    assert backend.pending(rig.clock.now()) != []


def test_damaged_pending_and_reply_files_read_as_empty(rig: Rig) -> None:
    folder = rig.data_dir / "telegram"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pending_pairings.json").write_text("{not json", encoding="utf-8")
    (folder / "pairing_replies.json").write_text('["x"]', encoding="utf-8")
    assert rig.files.read_pending().pending(rig.clock.now()) == []
    assert rig.files.read_replied() == {}
    rig.stranger_says(1)
    assert collect(rig) == 1  # a damaged file never blocks a new request


# --- replacing the owner while `pa run` is up (audit 2, finding 2) -------------------------------


class _Adapter:
    """What `TelegramChannel` asks of the adapter; records that the old chat was retired."""

    def __init__(self) -> None:
        self.retired = False

    def note_poll_ok(self) -> None: ...

    def note_poll_refusal(self, exc: object) -> None: ...

    def retire(self) -> None:
        self.retired = True


def test_a_running_channel_stops_when_the_owner_is_replaced(rig: Rig) -> None:
    old = TelegramBinding(USER_ID, USER_ID, BOT_ID)
    rig.secrets.set(BINDING_KEY, old.to_json())
    seen: list[str] = []

    class Loop:
        def process(self, message: Any) -> None:
            seen.append(message.sender_handle)

    poller = TelegramPoller(
        client=rig.client,
        binding=old,
        connection_id=telegram_connection_id(BOT_ID),
        loop=Loop(),  # type: ignore[arg-type]  # a stand-in with the one method the poller calls
        files=rig.files,
        clock=rig.clock,
        intake=rig.intake,
    )
    adapter = _Adapter()
    channel = TelegramChannel(
        client=rig.client,
        binding=old,
        poller=poller,
        adapter=adapter,  # type: ignore[arg-type]  # same reason
        loop=None,  # type: ignore[arg-type]  # unused by poll_once
        current_binding=lambda: load_binding(rig.secrets),
    )
    rig.stranger_says(1, who=USER_ID, text="/status")
    assert channel.poll_once(0) == 1 and seen == [str(USER_ID)]  # the paired owner is obeyed

    rig.files.open_replace_window(rig.clock.now())
    rig.stranger_says(2, who=OTHER_USER_ID)
    channel.poll_once(0)
    backend = TelegramPairingBackend(rig.env)
    (request,) = backend.pending(rig.clock.now())
    backend.approve(request, replace=True, now=rig.clock.now())

    rig.stranger_says(3, who=USER_ID, text="/status")  # the replaced account
    rig.stranger_says(4, who=OTHER_USER_ID, text="/status")  # the new owner, not yet bound here
    polls = sum(1 for name, _ in rig.fake.calls if name == "getUpdates")
    with pytest.raises(PaError) as caught:
        channel.poll_once(0)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert adapter.retired  # nothing more is sent to the old chat
    assert seen == [str(USER_ID)]  # the old account was not obeyed after the change
    assert sum(1 for name, _ in rig.fake.calls if name == "getUpdates") == polls  # no poll
