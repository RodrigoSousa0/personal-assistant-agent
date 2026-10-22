"""Transport record and adapter protocol shared by every chat adapter.

An `InboundMessage` is what the adapter observed on the wire. Its flags (forwarded, quoted,
edited, deleted, from_me) are transport metadata: nothing in `text` can change them, which is
what lets the owner router trust them and distrust the text.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol, Self

from pydantic import model_validator

from pa.core.clock import UtcDatetime, ZoneKey
from pa.core.ids import ConnectionId
from pa.core.models import Record, Text


class InboundMessage(Record):
    connection_id: ConnectionId
    provider_message_id: Text
    revision: Text = "1"
    chat_id: Text
    sender_handle: Text
    sent_at: UtcDatetime
    # None means the adapter does not know the sender's zone; it is never defaulted.
    sender_zone: ZoneKey | None = None
    text: str
    forwarded: bool = False
    quoted_message_id: str | None = None
    edited: bool = False
    deleted: bool = False
    from_me: bool = False

    @model_validator(mode="after")
    def _one_revision_kind(self) -> Self:
        if self.edited and self.deleted:
            raise ValueError("a message cannot be both edited and deleted")
        return self


class ChatAdapter(Protocol):
    """A source of chat messages in arrival order. Adapters report; they never decide."""

    def messages(self) -> Iterator[InboundMessage]: ...
