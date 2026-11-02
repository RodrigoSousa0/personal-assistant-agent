"""D4.17a: the router's quote rule. A swipe-reply to one of John AI's own messages is the owner
talking about it, so it may be a question; a quote of anything else, a forwarded message, an
edited one and every slash line keep being refused. The rule reads the stored provider IDs of the
messages John AI sent, never the owner's words.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from pa.channel.owner_router import (
    HelpRequest,
    InMemorySeenMessages,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
)
from pa.channel.reply_context import quoted_provider_id
from pa.connectors.base import InboundMessage
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, OwnerId
from pa.core.results import ErrorCategory, PaError

OWNER = OwnerId("owner_fixture")
HANDLE = "555000111"
CHAT = "555000111"
CONN = ConnectionId("conn_telegram")
NOW = datetime(2026, 10, 24, 17, 10, tzinfo=UTC)
SENT_ID = f"{CHAT}:9001"  # a message John AI sent, in the `chat:message` form `sent_messages` keeps


class Sent:
    """The assistant's own messages, by (connection, chat, provider message ID)."""

    def __init__(self, *known: str) -> None:
        self.known = set(known)

    def find(self, connection_id: str, chat_id: str, provider_message_id: str) -> ActionId | None:
        if connection_id == CONN and chat_id == CHAT and provider_message_id in self.known:
            return ActionId("act_sent")
        return None


def router(sent: Sent | None) -> OwnerRouter:
    config = OwnerChannelConfig(
        owner_id=OWNER, owner_handle=HANDLE, control_chat_id=CHAT, control_connection_id=CONN
    )
    return OwnerRouter(config, InMemorySeenMessages(), VirtualClock(NOW), sent=sent)


_n = iter(range(1, 10_000))


def reply(text: str, quoted: str | None = "9001", **overrides: Any) -> InboundMessage:
    fields: dict[str, Any] = {
        "connection_id": CONN,
        "provider_message_id": f"{CHAT}:{next(_n) + 100}",
        "chat_id": CHAT,
        "sender_handle": HANDLE,
        "sent_at": NOW,
        "text": text,
        "quoted_message_id": quoted,
    }
    fields.update(overrides)
    return InboundMessage(**fields)


def test_a_reply_to_a_message_john_ai_sent_is_a_question() -> None:
    routed = router(Sent(SENT_ID)).route(reply("done"))

    assert isinstance(routed, OwnerQuestion)
    assert routed.message.quoted_message_id == "9001"  # the loop keeps it with the question


def test_the_bare_number_and_the_chat_form_both_name_the_sent_message() -> None:
    assert isinstance(router(Sent("9001")).route(reply("done")), OwnerQuestion)
    assert isinstance(router(Sent(SENT_ID)).route(reply("done", quoted=SENT_ID)), OwnerQuestion)
    assert quoted_provider_id(CHAT, "9001") == SENT_ID == quoted_provider_id(CHAT, SENT_ID)


def test_a_greeting_in_a_reply_is_a_message_to_the_chat_agent() -> None:
    assert isinstance(router(Sent(SENT_ID)).route(reply("hello")), OwnerQuestion)
    assert isinstance(router(Sent(SENT_ID)).route(reply("  ")), HelpRequest)


@pytest.mark.parametrize(
    "case",
    [
        {"quoted": "4242"},  # a message John AI did not send
        {"quoted": "unknown"},  # a reply of some other kind
        {"forwarded": True},
        {"edited": True},
        {"deleted": True},
        {"text": "/status"},  # a command is never a reply
        {"text": "/done task_1"},
        {"text": "​/status"},  # a command hidden behind a zero-width character
    ],
    ids=["other message", "unknown kind", "forwarded", "edited", "deleted", "slash", "done", "zw"],
)
def test_everything_else_in_a_reply_is_refused(case: dict[str, Any]) -> None:
    kwargs = {"text": "done", **case}
    with pytest.raises(PaError) as caught:
        router(Sent(SENT_ID)).route(reply(**kwargs))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_typed_yes_in_a_reply_is_a_message_not_a_decision() -> None:
    """Words decide nothing (AD-30): the router returns a question for the agent, which has no
    tool that approves; the exact line or a tap is the only approval."""
    routed = router(Sent(SENT_ID)).route(reply("yes"))
    assert isinstance(routed, OwnerQuestion)


def test_a_router_that_cannot_tell_what_john_ai_sent_refuses_every_quote() -> None:
    with pytest.raises(PaError) as caught:
        router(None).route(reply("done"))
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_the_same_reply_twice_is_refused_as_already_handled() -> None:
    first = router(Sent(SENT_ID))
    message = reply("done")
    assert isinstance(first.route(message), OwnerQuestion)
    with pytest.raises(PaError) as caught:
        first.route(message)
    assert "already handled" in str(caught.value)


def test_a_quote_of_the_owners_own_earlier_message_is_refused() -> None:
    # The owner's typing is not a message John AI sent, even in the same chat.
    with pytest.raises(PaError):
        router(Sent(SENT_ID)).route(reply("done", quoted="9100"))


def test_another_senders_reply_is_source_content_not_a_question() -> None:
    from pa.channel.owner_router import SourceContent

    routed = router(Sent(SENT_ID)).route(reply("done", sender_handle="999"))
    assert isinstance(routed, SourceContent)
