"""Synthetic chat adapter: reads a JSON fixture and reports it as `InboundMessage` records.

The fixture file is trusted test input in fixture mode only. Its `owner_channel` block is how a
fixture author states the owner handle and control chat for the run; message text never feeds
that block or any transport flag.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from pa.connectors.base import InboundMessage
from pa.core.canonical import content_hash, stable_key
from pa.core.clock import ensure_utc
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    EventKind,
    Record,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError


class _FixtureMessage(Record):
    provider_message_id: str
    revision: str = "1"
    sender_handle: str
    sent_at: str
    sender_zone: str | None = None
    text: str
    event_kind: Literal["message", "edit", "delete"] = "message"
    forwarded: bool = False
    quoted_message_id: str | None = None


class _FixtureChat(Record):
    chat_id: str
    selected: bool = False
    messages: tuple[_FixtureMessage, ...]


class _OwnerChannel(Record):
    owner_handle: str
    control_chat_id: str


class _FixtureFile(Record):
    connection_id: str
    provider: str
    owner_channel: _OwnerChannel
    chats: tuple[_FixtureChat, ...]


class FixtureChat:
    """A loaded fixture. Satisfies `ChatAdapter`."""

    def __init__(self, data: _FixtureFile) -> None:
        self._data = data
        self.connection_id = ConnectionId(data.connection_id)
        self.provider = data.provider
        self.owner_handle = data.owner_channel.owner_handle
        self.control_chat_id = data.owner_channel.control_chat_id
        self.selected_chat_ids = frozenset(c.chat_id for c in data.chats if c.selected)

    def messages(self) -> Iterator[InboundMessage]:
        """All chats' messages in arrival order: by sent time, file order breaking ties."""
        items: list[InboundMessage] = []
        for chat in self._data.chats:
            items.extend(self._inbound(chat.chat_id, raw) for raw in chat.messages)
        items.sort(key=lambda m: m.sent_at)  # stable
        yield from items

    def _inbound(self, chat_id: str, raw: _FixtureMessage) -> InboundMessage:
        try:
            sent_at = ensure_utc(datetime.fromisoformat(raw.sent_at))
            return InboundMessage(
                connection_id=self.connection_id,
                provider_message_id=raw.provider_message_id,
                revision=raw.revision,
                chat_id=chat_id,
                sender_handle=raw.sender_handle,
                sent_at=sent_at,
                sender_zone=raw.sender_zone,
                text=raw.text,
                forwarded=raw.forwarded,
                quoted_message_id=raw.quoted_message_id,
                edited=raw.event_kind == EventKind.EDIT.value,
                deleted=raw.event_kind == EventKind.DELETE.value,
                from_me=raw.sender_handle == self.owner_handle,
            )
        except (ValueError, ValidationError) as exc:
            # The message says which field; the text itself is never echoed.
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"fixture message {raw.provider_message_id!r}: invalid timestamp, zone or flags",
            ) from exc


def load_fixture(path: Path) -> FixtureChat:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"cannot read fixture {path.name}") from exc
    try:
        return FixtureChat(_FixtureFile.model_validate(json.loads(raw)))
    except (ValueError, ValidationError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"fixture {path.name} is malformed") from exc


def normalise(
    message: InboundMessage, connection: Connection, observed_at: datetime
) -> tuple[SourceEvent, str]:
    """Turn a routed source message into the stored event and its body.

    The event ID is derived from the event identity (owner, connection, provider ID, revision),
    so redelivery maps to the same event. The anchor keeps the sender's zone; an unknown zone
    stays None rather than becoming the owner's zone or UTC.
    """
    # A delete carries no text, whatever the fixture line says: the store refuses a delete with a
    # body, and the retracted message keeps its own earlier revisions.
    body = "" if message.deleted else message.text
    if message.deleted:
        kind = EventKind.DELETE
    elif message.edited:
        kind = EventKind.EDIT
    else:
        kind = EventKind.MESSAGE
    digest = stable_key(
        "event", connection.owner_id, connection.connection_id, message.provider_message_id,
        message.revision,
    )  # fmt: skip
    event = SourceEvent(
        event_id=EventId("evt_" + digest[7:39]),
        owner_id=connection.owner_id,
        connection_id=connection.connection_id,
        connection_generation=connection.generation,
        provider_id=message.provider_message_id,
        revision=message.revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=kind,
        provider_principal=connection.provider_principal,
        resource_id=message.chat_id,
        author_handle=message.sender_handle,
        source_created_at=message.sent_at,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
            at=message.sent_at,
            zone=message.sender_zone,
        ),
        observed_at=observed_at,
        content_hash=content_hash(body),
    )
    return event, body
