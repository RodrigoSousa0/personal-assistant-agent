"""Whether a chat may be processed now (D3.21 review): the owner's exclusions, as the ingest
workers see them.

The WhatsApp bridge withholds the text of an excluded chat, but text staged *before* the owner
excluded it is already in the database. Triage and the digest ask this gate before they call the
model for a window, so an excluded chat is not read from storage either.

The gate is a plain callable `(provider, resource_id) -> ChatAccess`; `pa.app` builds it from the
exclusion file. `UNKNOWN` is the fail-closed answer for a file that exists but cannot be read."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

__all__ = ["ChatAccess", "ChatGate"]


class ChatAccess(StrEnum):
    OPEN = "open"  # process the window
    EXCLUDED = "excluded"  # the owner said never to read this chat
    UNKNOWN = "unknown"  # the exclusions cannot be read: wait, do not guess


ChatGate = Callable[[str, str], ChatAccess]
