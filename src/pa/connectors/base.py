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
from pa.core.results import ErrorCategory, PaError


class AccessDenied(PaError):
    """A provider refused one request (`permission_denied`), without the grant being gone.

    A 401 that survives a refresh, a 403 for anything but quota, or a token endpoint that refuses
    for a reason other than a dead grant. The category is still `permission_denied`, so health and
    the owner notice see it, but the sync runner keeps the staged batch for the next run instead
    of abandoning it. Only a dead grant (`invalid_grant`), a missing consent and a credential that
    is another account's end a batch as revoked (D3.20b S4); those are plain `PaError`s."""


class RateLimited(PaError):
    """A provider asked for fewer requests (`rate_limited`), with its `Retry-After` when it sent
    one as a number of seconds (`None` otherwise: a date, a missing or an unreadable header).

    A subclass, so every handler of `PaError` and its category still sees what it did; only a
    reader that may repeat an idempotent GET after a pause looks at `retry_after_s`."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_s: float | None = None,
        reason: str | None = None,
        call: str | None = None,
        retry_after_present: bool = False,
    ) -> None:
        super().__init__(ErrorCategory.RATE_LIMITED, message)
        self.retry_after_s = retry_after_s
        # Diagnostics, all code-written: Google's validated reason token (`[A-Za-z]{1,40}`), the
        # fixed name of the call that failed and whether the header was there at all. Nothing
        # else of the response body is kept.
        self.reason = reason
        self.call = call
        self.retry_after_present = retry_after_present
        # In-page pauses taken before the reader gave up; set by the reader that paused.
        self.backoffs = 0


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
