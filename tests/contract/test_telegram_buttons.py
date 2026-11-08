"""D4.17a transport contract: `callback_query` updates, the two new Bot API methods and the
buttons of a notice. The Bot API is a `httpx.MockTransport` fake; nothing leaves the process.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.integration.telegram_support import (
    BOT_ID,
    GROUP_ID,
    OTHER_USER_ID,
    TOKEN,
    USER_ID,
    FakeTelegram,
    callback,
    message,
    update,
    user,
)

from pa.actions.adapters import KnownNotSent
from pa.actions.notice_buttons import ButtonKind, NoticeButton, new_button_token, with_buttons
from pa.channel.button_tap import ButtonTap, TapAnswer
from pa.channel.notifications import notify_owner_payload
from pa.channel.telegram import (
    BUTTON_LABELS,
    DropReason,
    TelegramApiError,
    TelegramBinding,
    TelegramClient,
    TelegramOwnerChannel,
    keyboard,
    map_callback,
    map_update,
    message_language_code,
    telegram_connection_id,
)
from pa.core.clock import VirtualClock
from pa.core.ids import OwnerId
from pa.core.results import ErrorCategory

OWNER = OwnerId("owner_a")
BINDING = TelegramBinding(user_id=USER_ID, chat_id=USER_ID, bot_id=BOT_ID)
CONN = telegram_connection_id(BOT_ID)
TOKEN_ID = "Tok_0123456789-abcdefghijKLMNOP"  # pragma: allowlist secret  (a made-up button token)
NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)


class Tripwire(dict[str, Any]):
    """A `callback_query` whose `data` must not be read: touching it fails the test."""

    def __getitem__(self, key: str) -> Any:
        if key == "data":
            raise AssertionError("the tap's data was read")
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]  # same contract, plus the trap
        if key == "data":
            raise AssertionError("the tap's data was read")
        return super().get(key, default)


def trapped(item: Mapping[str, Any]) -> dict[str, Any]:
    wrapped = dict(item)
    wrapped["callback_query"] = Tripwire(item["callback_query"])
    return wrapped


def mapped(item: dict[str, Any]) -> ButtonTap | DropReason:
    return map_callback(item, BINDING, CONN)


# --- map_callback ----------------------------------------------


def test_the_owner_in_the_private_chat_gives_a_tap_with_the_notices_message_id() -> None:
    tap = mapped(callback(7, TOKEN_ID, message_id=9001, callback_id="cbx"))

    assert tap == ButtonTap(
        connection_id=CONN,
        chat_id=str(USER_ID),
        sender_handle=str(USER_ID),
        provider_message_id=f"{USER_ID}:9001",
        callback_id="cbx",
        token_id=TOKEN_ID,
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"sender": user(OTHER_USER_ID)}, DropReason.WRONG_USER),
        ({"sender": user(is_bot=True)}, DropReason.BOT_SENDER),
        ({"chat_id": GROUP_ID, "chat_type": "supergroup"}, DropReason.NOT_PRIVATE),
        ({"chat_id": OTHER_USER_ID}, DropReason.WRONG_CHAT),
    ],
    ids=["other user", "bot", "group", "other private chat"],
)
def test_a_tap_from_anyone_else_is_dropped_before_its_data_is_read(
    changes: dict[str, Any], reason: DropReason
) -> None:
    item = trapped(callback(8, TOKEN_ID, **changes))

    assert mapped(item) is reason  # the Tripwire would have raised on a read of `data`


def test_a_tap_with_no_message_or_chat_is_dropped_before_its_data_is_read() -> None:
    inline = callback(9, TOKEN_ID)
    del inline["callback_query"]["message"]
    assert mapped(trapped(inline)) is DropReason.MALFORMED
    no_chat = callback(10, TOKEN_ID)
    del no_chat["callback_query"]["message"]["chat"]
    assert mapped(trapped(no_chat)) is DropReason.MALFORMED
    no_sender = callback(11, TOKEN_ID)
    del no_sender["callback_query"]["from"]
    assert mapped(trapped(no_sender)) is DropReason.WRONG_USER


@pytest.mark.parametrize(
    "data",
    ["", "x" * 41, "x" * 64, "x" * 65, "has space", "col:on", "dot.s", "é", "a\nb", None, 5, []],
)
def test_data_that_is_not_one_of_our_tokens_is_bad_data(data: object) -> None:
    item = callback(12, "placeholder")
    item["callback_query"]["data"] = data
    assert mapped(item) is DropReason.BAD_DATA


def test_a_tap_without_data_is_bad_data_and_a_malformed_id_is_malformed() -> None:
    no_data = callback(13, "placeholder")
    del no_data["callback_query"]["data"]
    assert mapped(no_data) is DropReason.BAD_DATA
    for bad_id in ("", "i" * 65, 7, None):
        item = callback(14, TOKEN_ID)
        item["callback_query"]["id"] = bad_id
        assert mapped(item) is DropReason.MALFORMED
    assert map_callback({"update_id": "x", "callback_query": {}}, BINDING, CONN) is (
        DropReason.MALFORMED
    )
    assert map_callback({"update_id": 1}, BINDING, CONN) is DropReason.NOT_A_MESSAGE


def test_a_message_update_is_not_a_tap_and_a_tap_is_not_a_message() -> None:
    assert map_update(callback(15, TOKEN_ID), BINDING, CONN) is DropReason.NOT_A_MESSAGE
    note = update(16, message(5, "hello", date=1))
    assert map_callback(note, BINDING, CONN) is DropReason.NOT_A_MESSAGE


# --- the two new methods ----------------------------------------------


def client_for(fake: FakeTelegram, **kwargs: Any) -> TelegramClient:
    return TelegramClient(TOKEN, transport=fake.transport(), **kwargs)


def test_answer_callback_query_sends_the_id_and_one_fixed_symbol_only() -> None:
    fake = FakeTelegram()
    client = client_for(fake, owner_chat_id=USER_ID)

    for answer in TapAnswer:
        client.answer_callback_query("cb1", answer)

    assert fake.calls == [
        ("answerCallbackQuery", {"callback_query_id": "cb1", "text": answer.value})
        for answer in TapAnswer
    ]
    assert {t.value for t in TapAnswer} == {"✓", "✗", "?", "…"}  # symbols, no words
    with pytest.raises(ValueError):
        client.answer_callback_query("cb1", "free text")  # type: ignore[arg-type]  # the point
    with pytest.raises(TelegramApiError):
        client.answer_callback_query("", TapAnswer.OK)
    with pytest.raises(TelegramApiError):
        client.answer_callback_query("i" * 65, TapAnswer.OK)
    assert len(fake.calls) == len(TapAnswer)  # the refused ones sent nothing


def test_set_keyboard_removes_or_replaces_the_keyboard_of_one_message() -> None:
    fake = FakeTelegram()
    client = client_for(fake, owner_chat_id=USER_ID)
    keep = [NoticeButton(ButtonKind.DONE, TOKEN_ID)]

    client.set_keyboard(USER_ID, 9001)
    client.set_keyboard(USER_ID, 9002, keep)

    assert fake.calls == [
        (
            "editMessageReplyMarkup",
            {"chat_id": USER_ID, "message_id": 9001, "reply_markup": {"inline_keyboard": []}},
        ),
        (
            "editMessageReplyMarkup",
            {
                "chat_id": USER_ID,
                "message_id": 9002,
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": BUTTON_LABELS[ButtonKind.DONE], "callback_data": TOKEN_ID}]
                    ]
                },
            },
        ),
    ]


def test_set_keyboard_refuses_any_chat_but_the_paired_one_before_sending() -> None:
    fake = FakeTelegram()
    for client in (client_for(fake, owner_chat_id=USER_ID), client_for(fake)):
        with pytest.raises(TelegramApiError) as caught:
            client.set_keyboard(GROUP_ID, 5)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(TelegramApiError):
        client_for(fake).set_keyboard(USER_ID, 5)
    with pytest.raises(TelegramApiError):
        client_for(fake, owner_chat_id=USER_ID).set_keyboard(USER_ID, 0)
    assert fake.requests == []


# --- the buttons of a notice ----------------------------------------------


def test_the_keyboard_is_one_row_of_fixed_symbols_over_the_tokens() -> None:
    buttons = [
        NoticeButton(kind, new_button_token("owner_a", "reminder:x", kind))
        for kind in (ButtonKind.DONE, ButtonKind.LATER, ButtonKind.WHY)
    ]

    (row,) = keyboard(buttons)["inline_keyboard"]  # type: ignore[misc]  # a dict of rows

    assert [(b["text"], b["callback_data"]) for b in row] == [
        (BUTTON_LABELS[b.kind], b.token_id) for b in buttons
    ]
    assert all(len(b["callback_data"].encode()) <= 64 for b in row)
    assert len({BUTTON_LABELS[ButtonKind.LATER], BUTTON_LABELS[ButtonKind.WHY]}) == 2
    # Distinct symbols per meaning, no words (D11.8 B.7).
    assert set(BUTTON_LABELS.values()) == {
        "\u2705",
        "\u23f0",
        "\u2139\ufe0f",
        "\u2716\ufe0f",
        "\U0001f44d",
        "\U0001f5d1\ufe0f",
        "\U0001f4e5",
        "\U0001f9e9",
        "\U0001f310",
        "\U0001f50e",
        "\U0001f50c",
        "\u2699\ufe0f",
        "\u21a9\ufe0f",  # the Undo of a learned skill (AD-33)
        "\u25b6\ufe0f",  # switch a tested workflow on (AD-33 part 2)
        "\u23f8\ufe0f",  # not now
    }
    # The hub's page symbols are new (D11.7): symbols only, never words.


def test_a_keyboard_of_zero_or_seven_buttons_is_refused_and_six_wrap_into_two_rows() -> None:
    one = NoticeButton(ButtonKind.DONE, TOKEN_ID)
    with pytest.raises(TelegramApiError):
        keyboard([])
    with pytest.raises(TelegramApiError):
        keyboard([one] * 7)
    first, second = keyboard([one] * 6)["inline_keyboard"]  # type: ignore[misc]  # rows
    assert len(first) == 3 and len(second) == 3


def test_send_message_puts_the_keyboard_in_the_body_and_nothing_else_changes() -> None:
    fake = FakeTelegram()
    client = client_for(fake, owner_chat_id=USER_ID)
    buttons = [NoticeButton(ButtonKind.WHY, TOKEN_ID)]

    client.send_message(USER_ID, "hello", buttons=buttons)

    assert fake.calls[-1][1] == {
        "chat_id": USER_ID,
        "text": "hello",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": keyboard(buttons),
    }


def adapter_for(fake: FakeTelegram) -> TelegramOwnerChannel:
    client = client_for(fake, owner_chat_id=USER_ID)
    return TelegramOwnerChannel(client, BINDING, CONN, VirtualClock(NOW))


def test_the_adapter_sends_the_buttons_of_the_payload_and_a_plain_notice_has_none() -> None:
    fake = FakeTelegram()
    adapter = adapter_for(fake)
    plain = notify_owner_payload(OWNER, target=str(USER_ID), text="a notice")
    buttoned = with_buttons(plain, [NoticeButton(ButtonKind.DONE, TOKEN_ID)])

    adapter.execute(plain, "act_1")
    adapter.execute(buttoned, "act_2")

    assert "reply_markup" not in fake.sent[0]
    assert fake.sent[1]["reply_markup"] == keyboard([NoticeButton(ButtonKind.DONE, TOKEN_ID)])


def test_the_adapter_refuses_a_malformed_buttons_argument_without_sending() -> None:
    fake = FakeTelegram()
    adapter = adapter_for(fake)
    plain = notify_owner_payload(OWNER, target=str(USER_ID), text="a notice")
    forged = plain.model_copy(
        update={"arguments": {**plain.arguments, "buttons": '[{"kind":"done","token_id":"a:b"}]'}}
    )

    with pytest.raises(KnownNotSent):
        adapter.execute(forged, "act_1")
    assert fake.requests == []


# --- language_code ----------------------------------------------


def test_the_language_code_is_read_from_the_sender_of_a_message_or_an_edit() -> None:
    sender = {**user(), "language_code": "pt-BR"}
    assert message_language_code(update(1, message(5, "x", date=1, sender=sender))) == "pt-BR"
    assert (
        message_language_code(update(2, message(5, "x", date=1, sender=sender), edited=True))
        == "pt-BR"
    )
    assert message_language_code(update(3, message(5, "x", date=1))) is None
    assert message_language_code({"update_id": 4}) is None
