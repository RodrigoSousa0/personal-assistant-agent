"""What the app server may ask of a line of text before it stores it (AD-38 S5, H1a part B).

It lives in `channel`, not in `appserver`, because the app server may import neither `re` nor the
router's connectors. Two checks, both structural:

- `secret_shaped` / `mask_secrets` find the two credential shapes by plain string scanning: a
  payload hash and a confirmation-book code. They are the same kind of check as detect-secrets:
  they never decide what the owner meant, only that a credential-shaped token must not be stored,
  logged or shown again. Exactly these shapes, no other.
- `line_kind` asks the owner router's own grammar whether a line is a command, the exact
  approval line or a question. The router is run as a parser only (a throwaway replay store, no
  sent-message lookup), so the line kind is never a second opinion on language.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from enum import StrEnum

from pa.channel.inbound import refusal_for
from pa.channel.owner_router import (
    InMemorySeenMessages,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
)
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import OwnerCommand, OwnerCommandKind
from pa.core.results import ErrorCategory, PaError

HIDDEN = "[hidden]"

_HASH_PREFIX = "sha256:"
_HASH_HEX_CHARS = 64
_CONFIRM_MARKERS = ("/sites confirm ", "/sources confirm ")
_APPROVE_MARKER = "/approve "
_HEX = frozenset(string.hexdigits)
_CODE_HALF = 4  # a confirmation code is 4 + 4 letters or digits, shown with a hyphen or a space

# The router only parses; these values name a control chat that exists nowhere.
_CONNECTION = ConnectionId("api_line_check")
_CHAT = "api_line_check"
_HANDLE = "api_line_check"


class LineKind(StrEnum):
    QUESTION = "question"
    COMMAND = "command"
    APPROVE = "approve"


def _hash_end(text: str, start: int) -> int | None:
    """The end of a `sha256:` + 64 or more hexadecimal characters starting at `start`, else None.
    The prefix is matched in either case; so is the hex."""
    if text[start : start + len(_HASH_PREFIX)].lower() != _HASH_PREFIX:
        return None
    end = start + len(_HASH_PREFIX)
    while end < len(text) and text[end] in _HEX:
        end += 1
    return end if end - start - len(_HASH_PREFIX) >= _HASH_HEX_CHARS else None


def _token_end(text: str, start: int) -> int:
    end = start
    while end < len(text) and not text[end].isspace():
        end += 1
    return end


def _approve_end(text: str, start: int) -> int | None:
    """The end of `/approve <id> sha256:<64 hex> [<nonce>]` starting at `start`: the whole line,
    the one-use nonce included, because the hash alone is not the secret and the nonce is. A line
    with no hash after the ID is not this shape."""
    if not text.startswith(_APPROVE_MARKER, start):
        return None
    begin = start + len(_APPROVE_MARKER)
    id_end = _token_end(text, begin)
    if id_end == begin or text[id_end : id_end + 1] != " ":
        return None
    hash_end = _hash_end(text, id_end + 1)
    if hash_end is None:
        return None
    nonce_end = _token_end(text, hash_end + 1) if text[hash_end : hash_end + 1] == " " else hash_end
    return nonce_end if nonce_end > hash_end + 1 else hash_end


def _confirm_end(text: str, start: int) -> int | None:
    """The end of a `/sites confirm <code>` or `/sources confirm <code>` starting at `start`."""
    for marker in _CONFIRM_MARKERS:
        if not text.startswith(marker, start):
            continue
        begin = start + len(marker)
        end = begin
        while end < len(text) and not text[end].isspace():
            end += 1
        if end == begin:
            return None  # a marker with no token is not a code
        token = text[begin:end]
        second = text[end + 1 : end + 1 + _CODE_HALF]
        if (
            len(token) == _CODE_HALF
            and token.isalnum()
            and text[end : end + 1] == " "
            and len(second) == _CODE_HALF
            and second.isalnum()
        ):
            end += 1 + _CODE_HALF  # the code's second half, after the space it is shown with
        return end
    return None


def _spans(text: str) -> list[tuple[int, int]]:
    found: list[tuple[int, int]] = []
    i = 0
    while i < len(text):
        end = _hash_end(text, i) if text[i] in "sS" else None
        if end is None and text[i] == "/":
            end = _approve_end(text, i)
            if end is None:
                end = _confirm_end(text, i)
        if end is None:
            i += 1
        else:
            found.append((i, end))
            i = end
    return found


def secret_shaped(text: str) -> bool:
    """True when `text` holds a payload hash or a confirmation code anywhere in it."""
    return bool(_spans(text))


def mask_secrets(text: str) -> str:
    """`text` with each secret shape replaced by `[hidden]`, and nothing else changed."""
    spans = _spans(text)
    if not spans:
        return text
    parts: list[str] = []
    last = 0
    for begin, end in spans:
        parts.append(text[last:begin])
        parts.append(HIDDEN)
        last = end
    parts.append(text[last:])
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class LineVerdict:
    """What the router's grammar says of a line: its kind, and the sentence the router would
    refuse it with (Telegram's own) when it cannot parse it, else None."""

    kind: LineKind
    refusal: str | None = None


def line_kind(text: str, owner_id: OwnerId, clock: Clock) -> LineKind:
    """The kind of `text` through the router's grammar (see `describe_line`)."""
    return describe_line(text, owner_id, clock).kind


def describe_line(text: str, owner_id: OwnerId, clock: Clock) -> LineVerdict:
    """Read `text` through the router's grammar. Plain words are a `QUESTION`, the exact approval
    line is `APPROVE`, and everything else (every other command, unknown or malformed `/` text,
    anything the router refuses or cannot build) is a `COMMAND`, so a disguised command never
    reaches the model. A line the router refuses carries the router's own refusal sentence."""
    config = OwnerChannelConfig(
        owner_id=owner_id,
        owner_handle=_HANDLE,
        control_chat_id=_CHAT,
        control_connection_id=_CONNECTION,
    )
    router = OwnerRouter(config, InMemorySeenMessages(), clock)
    try:
        message = InboundMessage(
            connection_id=_CONNECTION,
            provider_message_id="line",
            chat_id=_CHAT,
            sender_handle=_HANDLE,
            sent_at=clock.now(),
            text=text,
        )
        routed = router.route(message)
    except PaError as exc:
        return LineVerdict(LineKind.COMMAND, refusal_for(exc))
    except ValueError:  # the line could not even be built into a message
        return LineVerdict(
            LineKind.COMMAND, refusal_for(PaError(ErrorCategory.INVALID_INPUT, "unreadable"))
        )
    if isinstance(routed, OwnerQuestion):
        return LineVerdict(LineKind.QUESTION)
    if isinstance(routed, OwnerCommand) and routed.kind is OwnerCommandKind.APPROVE:
        return LineVerdict(LineKind.APPROVE)
    return LineVerdict(LineKind.COMMAND)


__all__ = [
    "HIDDEN",
    "LineKind",
    "LineVerdict",
    "describe_line",
    "line_kind",
    "mask_secrets",
    "secret_shaped",
]
