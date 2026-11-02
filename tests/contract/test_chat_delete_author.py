"""A chat-provider delete always carries the author who made it (D3.16 follow-up, D3.17).

Retraction binds a chat delete to the author of the message it deletes (`ingest/retraction.py`):
a delete with no author would bind unconditionally, which is right only where the provider
guarantees it (Gmail). So every chat adapter must stage a DELETE with an author, or refuse the
item as invalid input; it must never stage an authorless one. The three chat providers:

- fixture chat: the line's `sender_handle`, which may not be empty;
- WhatsApp: a revoke's sender, which must be a valid ID;
- Telegram: the Bot API has no delete update, so the control-chat mapper has nothing to stage.
  The test pins that: such an update is dropped and no mapped message is ever a delete.

Synthetic data only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.channel.telegram import DropReason, TelegramBinding, map_update
from pa.connectors.base import InboundMessage
from pa.connectors.fake_whatsapp import FakeChatBridge
from pa.connectors.fixture_chat import load_fixture, normalise
from pa.connectors.whatsapp import BridgeEvent, BridgeEventKind, WhatsAppAdapter
from pa.core.clock import VirtualClock
from pa.core.ids import BatchId, ConnectionId, OwnerId, new_id
from pa.core.models import (
    BatchState,
    Connection,
    ConnectionState,
    EventKind,
    ProviderPage,
    SyncBatch,
    SyncMode,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.sync import DELETE_REJECT_PREFIX

OWNER = OwnerId("owner_delete_author")
CONN = ConnectionId("conn_delete_author")
NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)
AUTHOR = "+00 000 000 001"
WA_AUTHOR = "351000000001@s.whatsapp.net"
WA_CHAT = "120363000000000001@g.us"
WA_PRINCIPAL = "351000000099@s.whatsapp.net"


# --- fixture chat -------------------------------------------------------------------------------


def fixture_file(tmp_path: Path, sender: str) -> Path:
    path = tmp_path / "chat.json"
    line: dict[str, Any] = {
        "provider_message_id": "m1",
        "revision": "2",
        "sender_handle": sender,
        "sent_at": "2026-10-24T19:02:00+02:00",
        "text": "",
        "event_kind": "delete",
    }
    path.write_text(
        json.dumps(
            {
                "connection_id": str(CONN),
                "provider": "fixture_chat",
                "owner_channel": {"owner_handle": "+00 000 000 002", "control_chat_id": "ctl"},
                "chats": [{"chat_id": "chat_a", "selected": True, "messages": [line]}],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_fixture_chat_delete_is_staged_with_its_author(tmp_path: Path) -> None:
    connection = Connection(
        connection_id=CONN,
        owner_id=OWNER,
        provider="fixture_chat",
        provider_principal="+00 000 000 002",
        state=ConnectionState.ACTIVE,
        generation=1,
    )
    (item,) = load_fixture(fixture_file(tmp_path, AUTHOR)).messages()
    event, body = normalise(item, connection, NOW)
    assert event.event_kind is EventKind.DELETE and body == ""
    assert event.author_handle == AUTHOR


@pytest.mark.parametrize("sender", [""])
def test_a_fixture_chat_delete_without_an_author_is_refused_not_staged(
    tmp_path: Path, sender: str
) -> None:
    path = fixture_file(tmp_path, sender)
    with pytest.raises(PaError) as refused:
        list(load_fixture(path).messages())
    assert refused.value.category is ErrorCategory.INVALID_INPUT


def test_an_inbound_message_cannot_be_a_delete_without_an_author() -> None:
    """The model every chat adapter hands to `normalise`: the sender is required."""
    with pytest.raises(ValueError, match="sender_handle"):
        InboundMessage(
            connection_id=CONN,
            provider_message_id="m1",
            chat_id="chat_a",
            sender_handle="",
            sent_at=NOW,
            text="",
            deleted=True,
        )


# --- WhatsApp -----------------------------------------------------------------------------------


def adapter_for(bridge: FakeChatBridge) -> WhatsAppAdapter:
    class NoneSent:
        def find(self, connection_id: str, chat_id: str, provider_message_id: str) -> None:
            return None

    return WhatsAppAdapter(
        bridge,  # type: ignore[arg-type]  # the fake satisfies the bridge protocol
        owner_id=OWNER,
        connection_id=CONN,
        principal=WA_PRINCIPAL,
        selected_chats=(WA_CHAT,),
        sent_messages=NoneSent(),  # type: ignore[arg-type]  # a lookup that finds nothing
        clock=VirtualClock(NOW),
    )


def batch() -> SyncBatch:
    return SyncBatch(
        batch_id=BatchId(new_id("batch")),
        owner_id=OWNER,
        connection_id=CONN,
        connection_generation=1,
        query_fingerprint="sha256:" + "0" * 64,
        mode=SyncMode.REBUILD,
        base_version=0,
        state=BatchState.STAGING,
        staged_items=0,
        staged_bytes=0,
        created_at=NOW,
        updated_at=NOW,
    )


def revoke_event(bridge: FakeChatBridge, sender: object) -> None:
    bridge.append_raw(
        BridgeEvent(
            seq=bridge.head_seq + 1,
            kind=BridgeEventKind.REVOKE,
            message_id="m1",
            chat_id=WA_CHAT,
            sender_handle=sender,  # type: ignore[arg-type]  # a malformed bridge event on purpose
            from_me=False,
            sent_at=None,
            text="",
        )
    )


@pytest.mark.anyio
async def test_a_whatsapp_revoke_is_staged_as_a_delete_with_its_sender() -> None:
    bridge = FakeChatBridge()
    bridge.add_revoke(WA_CHAT, "m1", sender=WA_AUTHOR)
    page = await adapter_for(bridge).fetch_page(batch(), None, None)
    assert isinstance(page, ProviderPage)
    (item,) = page.items
    assert item.event.event_kind is EventKind.DELETE
    assert item.event.author_handle == WA_AUTHOR


@pytest.mark.anyio
@pytest.mark.parametrize("sender", [None, "", "has a space", 7])
async def test_a_whatsapp_revoke_without_a_usable_sender_is_rejected_not_staged(
    sender: object,
) -> None:
    """Never staged as a delete. Since D3.20b it is set aside as a rejected item instead of
    ending the batch, so one such revoke cannot stop the chat source."""
    bridge = FakeChatBridge()
    revoke_event(bridge, sender)
    page = await adapter_for(bridge).fetch_page(batch(), None, None)
    assert isinstance(page, ProviderPage)
    assert page.items == ()
    (rejected,) = page.rejected
    # A revoke that could not be read is a delete that was not applied (D3.20b): the status says so.
    assert rejected.revision.startswith(DELETE_REJECT_PREFIX)


# --- Telegram -----------------------------------------------------------------------------------

BINDING = TelegramBinding(user_id=4242, chat_id=4242, bot_id=99)


def test_telegram_stages_no_delete_and_every_message_it_maps_has_an_author() -> None:
    # The Bot API reports no deletion in a private chat; a delete-shaped update is not a message.
    for shape in ("deleted_business_messages", "message_reaction", "edited_channel_post"):
        assert map_update({"update_id": 1, shape: {"message_id": 5}}, BINDING, CONN) is (
            DropReason.NOT_A_MESSAGE
        )
    mapped = map_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 5,
                "date": int(NOW.timestamp()),
                "chat": {"id": 4242, "type": "private"},
                "from": {"id": 4242, "is_bot": False},
                "text": "hello",
            },
        },
        BINDING,
        CONN,
    )
    assert isinstance(mapped, InboundMessage)
    assert mapped.deleted is False and mapped.sender_handle == "4242"
