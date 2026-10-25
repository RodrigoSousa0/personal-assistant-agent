"""Owner router: tells a strict owner command from source content (plan 24.2, H-5, H-6).

Inputs are an `InboundMessage` (transport facts) and an `OwnerChannelConfig` from trusted runtime
configuration. The result is an `OwnerCommand`, `SourceContent`, or a raised `PaError`
(`AMBIGUOUS`, `PERMISSION_DENIED`, `INVALID_INPUT`). The command grammar is matched against the
whole text, so a command embedded in a longer message, quoted, forwarded or edited text never
becomes one. Rejection messages never echo the message text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId, OwnerId
from pa.core.models import OwnerCommand, OwnerCommandKind, TrustedChannel
from pa.core.results import ErrorCategory, PaError

_ID = r"[A-Za-z0-9_.-]{1,128}"
_NONCE = r"[A-Za-z0-9_-]{8,128}"
_HASH = r"sha256:[0-9a-f]{64}"
MAX_CORRECTION_CHARS = 1000
_BREAKS = r"\r\n\u2028\u2029\x85"  # any line break makes the message more than one line
# One line, starting with a non-space character, at most MAX_CORRECTION_CHARS long.
_FREE_TEXT = rf"[^{_BREAKS} ][^{_BREAKS}]{{0,{MAX_CORRECTION_CHARS - 1}}}"

# One entry per command; `fullmatch` on the untouched text: it starts at the first character,
# has single spaces between parts, and cannot span lines (no `.` and no `$` slack).
_GRAMMAR: tuple[tuple[OwnerCommandKind, re.Pattern[str]], ...] = (
    (OwnerCommandKind.STATUS, re.compile(r"/status")),
    (OwnerCommandKind.TASKS, re.compile(r"/tasks")),
    (OwnerCommandKind.WHY, re.compile(rf"/why (?P<argument>{_ID})")),
    (OwnerCommandKind.CORRECT, re.compile(rf"/correct (?P<argument>{_FREE_TEXT})")),
    (OwnerCommandKind.PAUSE, re.compile(rf"/pause (?P<argument>{_ID})")),
    (OwnerCommandKind.RESUME, re.compile(rf"/resume (?P<argument>{_ID})")),
    (OwnerCommandKind.DENY, re.compile(rf"/deny (?P<action_id>{_ID})")),
    (
        OwnerCommandKind.APPROVE,
        re.compile(rf"/approve (?P<action_id>{_ID}) (?P<payload_hash>{_HASH}) (?P<nonce>{_NONCE})"),
    ),
)

_BARE_CONFIRMATIONS = frozenset(
    {
        "yes",
        "y",
        "yep",
        "yeah",
        "sure",
        "sim",
        "ok",
        "okay",
        "approve",
        "approved",
        "confirm",
        "confirmed",
        "go ahead",
        "do it",
        "aprovo",
        "aprovado",
    }
)


@dataclass(frozen=True, slots=True)
class OwnerChannelConfig:
    """Trusted runtime configuration: who the owner is and which chat, on which connection, is
    the control chat. A chat ID and handle are only unique within one provider connection, so
    the same strings arriving over another connection are never commands."""

    owner_id: OwnerId
    owner_handle: str
    control_chat_id: str
    control_connection_id: ConnectionId
    channel: TrustedChannel = TrustedChannel.OWNER_CHAT

    def __post_init__(self) -> None:
        # An empty handle would match any message with an empty sender.
        if not (
            self.owner_id
            and self.owner_handle
            and self.control_chat_id
            and self.control_connection_id
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "owner channel config is incomplete")


@dataclass(frozen=True, slots=True)
class SourceContent:
    """The message is ordinary source text; pass it to intake."""

    message: InboundMessage


class SeenMessageStore(Protocol):
    def add_if_new(self, key: str) -> bool:
        """Record `key`; False if it was already recorded (atomic check-and-add)."""
        ...


class InMemorySeenMessages:
    """Replay protection for this slice; a durable store arrives with approvals (D6)."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def add_if_new(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


def _is_bare_confirmation(text: str) -> bool:
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in text.casefold()
        if not unicodedata.category(ch).startswith(("P", "S"))
    )
    return " ".join(kept.split()) in _BARE_CONFIRMATIONS


class OwnerRouter:
    def __init__(self, config: OwnerChannelConfig, seen: SeenMessageStore, clock: Clock) -> None:
        self._config = config
        self._seen = seen
        self._clock = clock

    def route(self, message: InboundMessage) -> OwnerCommand | SourceContent:
        config = self._config
        if (
            message.connection_id != config.control_connection_id
            or message.chat_id != config.control_chat_id
            or message.sender_handle != config.owner_handle
        ):
            return SourceContent(message)

        if message.forwarded or message.quoted_message_id is not None:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "forwarded or quoted messages are not commands"
            )
        if message.edited or message.deleted:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "edited or deleted messages are not commands"
            )
        key = f"{message.connection_id}\x1f{message.chat_id}\x1f{message.provider_message_id}"
        if not self._seen.add_if_new(key):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this message was already handled")

        for kind, pattern in _GRAMMAR:
            match = pattern.fullmatch(message.text)
            if match is None:
                continue
            fields = match.groupdict()
            argument = fields.get("argument")
            if argument is not None and any(
                unicodedata.category(ch) in {"Cc", "Cf"} for ch in argument
            ):
                # Vertical tab, form feed, bidi overrides and zero-width characters can split a
                # line or hide text on display; a command argument carries none of them.
                raise PaError(ErrorCategory.INVALID_INPUT, "command text has control characters")
            action_id = fields.get("action_id")
            return OwnerCommand(
                owner_id=config.owner_id,
                kind=kind,
                channel=config.channel,
                provider_message_id=message.provider_message_id,
                received_at=self._clock.now(),
                action_id=None if action_id is None else ActionId(action_id),
                payload_hash=fields.get("payload_hash"),
                nonce=fields.get("nonce"),
                argument=argument,
            )

        if message.text.startswith("/"):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "unknown or malformed command: it must match the command grammar exactly",
            )
        if _is_bare_confirmation(message.text):
            raise PaError(
                ErrorCategory.AMBIGUOUS,
                "a bare confirmation approves nothing; send /approve with the exact action ID, "
                "payload hash and nonce shown in the preview",
            )
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            "the control chat accepts commands only (/status, /tasks, /why, /correct, /pause, "
            "/resume, /deny, /approve)",
        )
