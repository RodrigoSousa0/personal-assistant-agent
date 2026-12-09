"""What the app server may ask of a line of text before it stores it (AD-38 S5, H1a part B).

It lives in `channel`, not in `appserver`, because the app server may import neither `re` nor the
router's connectors. Two checks, both structural:

- `secret_shaped` / `mask_secrets` find three credential shapes by plain string scanning: a whole
  `/approve <id> sha256:<hash> <nonce>` line, a bare payload hash, and a confirmation-book code
  (`/sites confirm` or `/sources confirm`). The command words match in any case with any whitespace
  between the parts. They are the same kind of check as detect-secrets: they never decide what the
  owner meant, only that a credential-shaped token must not be stored, logged or shown again.
  Exactly these shapes, no other.
- `line_kind` asks the owner router's own grammar whether a line is a command, the exact
  approval line or a question. The router is run as a parser only (a throwaway replay store, no
  sent-message lookup), so the line kind is never a second opinion on language.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from enum import StrEnum

from pa.channel.held_commands import lan_allows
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
# Written as words, matched in any case with any whitespace between them (see `_words_end`).
_CONFIRM_WORDS = (("/sites", "confirm"), ("/sources", "confirm"))
_APPROVE_WORDS = ("/approve",)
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


def _skip_space(text: str, start: int) -> int:
    end = start
    while end < len(text) and text[end].isspace():
        end += 1
    return end


def _words_end(text: str, start: int, words: tuple[str, ...]) -> int | None:
    """The index after `words` written from `start`, case-insensitively and with any whitespace
    between them, plus the whitespace run that must follow the last one; None when they are not
    there. The tolerant match is for echoed variants, so nothing is left unmasked by a capital
    letter or a doubled space."""
    pos = start
    for word in words:
        if text[pos : pos + len(word)].lower() != word:
            return None
        pos += len(word)
        after = _skip_space(text, pos)
        if after == pos:
            return None
        pos = after
    return pos


def _approve_end(text: str, start: int) -> int | None:
    """The end of `/approve <id> sha256:<64 hex> [<nonce>]` starting at `start`: the whole line,
    the one-use nonce included, because the hash alone is not the secret and the nonce is. The
    command word is matched in any case and the parts may be separated by any whitespace. The
    token after the hash is hidden even when punctuation, not a space, joins it (`sha256:…,nonce`):
    the router would not parse that, but a reader could rebuild the line from it. A line with no
    hash after the ID is not this shape."""
    begin = _words_end(text, start, _APPROVE_WORDS)
    if begin is None:
        return None
    id_end = _token_end(text, begin)
    if id_end == begin:
        return None
    hash_start = _skip_space(text, id_end)
    if hash_start == id_end:
        return None
    hash_end = _hash_end(text, hash_start)
    if hash_end is None:
        return None
    nonce_start = _skip_space(text, hash_end)
    nonce_end = _token_end(text, nonce_start)
    return nonce_end if nonce_end > nonce_start else hash_end


def _confirm_end(text: str, start: int) -> int | None:
    """The end of a `/sites confirm <code>` or `/sources confirm <code>` starting at `start`
    (any case, any whitespace between the words)."""
    for words in _CONFIRM_WORDS:
        begin = _words_end(text, start, words)
        if begin is None:
            continue
        end = _token_end(text, begin)
        if end == begin:
            return None  # a marker with no token is not a code
        token = text[begin:end]
        second_start = _skip_space(text, end)
        second_end = second_start + _CODE_HALF
        second = text[second_start:second_end]
        if (
            len(token) == _CODE_HALF
            and token.isalnum()
            and second_start > end
            and len(second) == _CODE_HALF
            and second.isalnum()
        ):
            end = second_end  # the code's second half, after the space it is shown with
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


# The bare lines the app sends on purpose: More → Sources asks `/pause` or `/resume` for the
# `/pause <id> · <name>` lines it offers as choices (AD-40 rule 1). They pass to the command
# service, which answers with Telegram's usage text and that list; every other line that lacks its
# argument is refused with its fixed sentence.
APP_BARE_LINES = frozenset({"/pause", "/resume"})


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
    if text.strip() in APP_BARE_LINES:
        return LineVerdict(LineKind.COMMAND)  # the command service answers with its choices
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


def lan_may_run(text: str, owner_id: OwnerId, clock: Clock) -> bool:
    """May a `lan` session send this line? A question may (it is stored, and its turn can write
    nothing), and so may a line the router cannot read (it is only refused). A line the router
    reads as a command may run only when its kind is in the fixed read-only set. The router runs
    as a parser only: no store, no replay, no service is touched."""
    config = OwnerChannelConfig(
        owner_id=owner_id,
        owner_handle=_HANDLE,
        control_chat_id=_CHAT,
        control_connection_id=_CONNECTION,
    )
    try:
        routed = OwnerRouter(config, InMemorySeenMessages(), clock).route(
            InboundMessage(
                connection_id=_CONNECTION,
                provider_message_id="line",
                chat_id=_CHAT,
                sender_handle=_HANDLE,
                sent_at=clock.now(),
                text=text,
            )
        )
    except (PaError, ValueError):
        return True
    return isinstance(routed, OwnerQuestion) or lan_allows(routed)


__all__ = [
    "APP_BARE_LINES",
    "HIDDEN",
    "LineKind",
    "LineVerdict",
    "describe_line",
    "lan_may_run",
    "line_kind",
    "mask_secrets",
    "secret_shaped",
]
