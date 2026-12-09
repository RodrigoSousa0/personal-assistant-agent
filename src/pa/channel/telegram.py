"""Telegram as the owner control channel (AD-27 update of 27 October, slice D3.13).

Only the transport is new. The strict `OwnerRouter` grammar, `OwnerCommandHandler` and
`OwnerChannelLoop` run unchanged; this module maps Bot API updates to `InboundMessage` and sends
the loop's replies through the ordinary `notify_owner` effects path (`TelegramOwnerChannel` is an
`OwnerChannelAdapter`).

Verified against core.telegram.org/bots/api and context7 on 27 October 2026 (see
`docs/operations.md`):

- `getUpdates` takes `offset` (one above the highest `update_id` already received),
  `timeout` (long poll seconds), `limit` and `allowed_updates`; it fails while a webhook is set.
- An `Update` holds at most one of `message` and `edited_message`; a `Message` has `message_id`,
  `date` (Unix time), `chat` (`id`, `type` of private, group, supergroup or channel), optional
  `from` (`id`, `is_bot`, `language_code`), optional `text`, `forward_origin`,
  `reply_to_message`, `external_reply`, `quote`, `caption`.
- An `Update` may hold a `callback_query` (`id`, `from`, `message` with its `chat`, `data` of 1 to
  64 bytes); `answerCallbackQuery` takes its `callback_query_id` and a `text` of at most 200
  characters and must be called to stop the client's progress indicator; `editMessageReplyMarkup`
  takes `chat_id`, `message_id` and a `reply_markup` (an `InlineKeyboardMarkup`), and an empty
  `inline_keyboard` removes the keyboard.
- `sendMessage` takes `chat_id`, `text` (1 to 4096 characters after entity parsing),
  `parse_mode` (never sent here), `entities` (offsets and lengths in UTF-16 code units; a closed
  list of `bold`, `italic`, `code`, `date_time` with `unix_time` and `date_time_format`, and
  `blockquote`), `link_preview_options` (`is_disabled`) and
  `reply_markup`; it returns the sent `Message`.
- `setMyCommands` takes `commands` (name of 1 to 32 lowercase letters, digits or underscores; a
  description of 1 to 256 characters) and a `scope`; the menu here is the fixed `OWNER_MENU`,
  scoped to the paired chat.
- Telegram keeps an unconfirmed update for at most 24 hours, and numbers updates anew after a
  week without any ("the identifier of the next update will be chosen randomly instead of
  sequentially"), so an update offset older than a day proves nothing.
- Every reply has `ok`; a failure also has `error_code`, `description` (never shown here) and
  optionally `parameters.retry_after`.

Rules this module keeps:

- Egress is closed by construction: one HTTPS host, no redirects, no proxy variables, no retries.
  The bot token sits in the URL path, so no error, repr or log line ever carries a request URL:
  errors name a status or an exception class, and the `httpx` logger (which logs every request
  line at INFO) is filtered.
- Eight Bot API methods only (`getMe`, `getUpdates`, `sendMessage`, `sendChatAction`,
  `deleteWebhook`, `setMyCommands`, `answerCallbackQuery`, `editMessageReplyMarkup`), no webhook,
  no listening port of the channel's own (the John AI app listens on loopback, AD-36), no
  `parse_mode`. Inline buttons exist only as the code-built `buttons`
  argument of a `notify_owner` notice (D4.17a, integration-owner decision): a kind from a closed
  list with a fixed symbol as its label and an opaque token as its `callback_data` (at most 40
  characters, so within Telegram's 64 bytes). `answerCallbackQuery` carries a fixed symbol from
  `TapAnswer` and nothing else, and `editMessageReplyMarkup` carries only the buttons of the
  stored notice or none, both only for the paired chat. `sendChatAction` carries
  `{chat_id, action: "typing"}` and nothing else, and only to the paired chat (D4.11,
  integration-owner decision): the "typing..." bubble while John AI
  answers a question. `setMyCommands` (D11.3a, integration-owner decision) is called by code
  with the fixed `OWNER_MENU` and nothing a person or a model wrote, at most once per start.
  `sendMessage` may carry `entities` of five types, all computed by code from code-known offsets
  (the approval line, and the `format` argument of a notice: `pa.channel.owner_text`), never
  `parse_mode`, and never a link, mention, custom emoji, pre or spoiler.
- The token lives in the keyring and nowhere else. The pairing binding (user, chat and bot IDs)
  is a keyring entry too.
- An update from anything but the paired user in the paired private chat is dropped before its
  text is read. Forwarded, quoted and edited flags come from API fields only.
- A send is never repeated: a refusal that provably sent nothing is `known_not_sent`; anything
  after the request may have left is an unknown outcome.

Adapted from Hermes (MIT, Copyright (c) 2025 Nous Research;
NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697), ideas and constants only,
rewritten for this module's stricter rules (see docs/upstream-reuse.md):

- `gateway/pairing.py`: the 8-character code from a 32-character alphabet without 0/O/1/I, drawn
  with `secrets`, and the lockout after five wrong attempts (`PairingSession`). Hermes approves a
  code from its CLI; here the code is typed in the owner's private chat and binds the numeric ID.
- `hermes_cli/status_report.py`: `pa telegram status` as ordered "label: value" lines with a
  tolerant timestamp parse (`_poll_stamp`), shown in Europe/Brussels.

Adapted from OpenClaw (MIT, Copyright (c) 2026 OpenClaw Foundation;
openclaw/openclaw@2e5c67e203e66b27d598370fba591a2cc91b201c), ideas and constants only, rewritten
for this module's stricter rules (see docs/upstream-reuse.md, D11.3a):

- `extensions/telegram/src/network-errors.ts`: a 404 on a bot method is an authentication failure
  like a 401 (`isTelegramAuthenticationError`), and Telegram's `retry_after` is read from the
  error's `parameters` (`readTelegramRetryAfterMs`). Here the wait becomes a capped cooldown that
  the outbox checks before it claims an attempt; no sleeping inside the send path.
- `extensions/telegram/src/sendchataction-401-backoff.ts`: a backoff with 10 percent jitter
  (`jitter: 0.1`). Here it only ever adds time, so a wait Telegram asked for is never shortened.
- `extensions/telegram/src/update-offset-store.ts`: the stored offset belongs to one bot (already
  true here: the file is keyed by bot ID); the state it stores is a mark and a bot identity with
  no age, so the 24 hour rule is ours.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hmac
import json
import logging
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, TypeGuard, runtime_checkable

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from pa.action_workflows.commands_service import WorkflowCommands
from pa.actions.adapters import AdapterAck, EffectAdapter, KnownNotSent, effect_content_hash
from pa.actions.approvals import ApprovalService
from pa.actions.notice_buttons import (
    CONFIRMATION_TEMPLATE,
    ButtonKind,
    NoticeButton,
    buttons_of,
)
from pa.channel.button_tap import ButtonTap, TapAnswer
from pa.channel.commands import (
    NEXT_STEP_MARK,
    OwnerCommandHandler,
    OwnerCommandServices,
    local_time,
)
from pa.channel.inbound import DEFAULT_ASK_PER_HOUR, LoopResult, OwnerChannelLoop
from pa.channel.new_task_notices import GROUP_TEMPLATE, NEW_TASK_TEMPLATE
from pa.channel.notifications import FOLLOW_UP_TEMPLATE
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    SeenMessageStore,
    StoredSentMessages,
)
from pa.channel.owner_text import LABELS, WHY_MARK, decode_format, format_for, validate_entities
from pa.channel.pairing_requests import (
    CODE_ALPHABET,
    GROUP_REPLY,
    PendingPairings,
    PendingRequest,
    RegisterOutcome,
    request_reply,
)
from pa.channel.prepared_notices import APPROVAL_TEMPLATE, PREPARED_TEMPLATE
from pa.channel.skill_confirm import SkillUndos
from pa.channel.tap_handler import ButtonTapHandler
from pa.channel.tools_commands import ToolsService
from pa.channel.transport_language import TransportLanguages, primary_language
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    ActionPayload,
    CapabilityId,
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.conversation import ConversationLog
from pa.memory.feedback import FeedbackService
from pa.memory.owner_profile import OwnerProfile
from pa.ops.forget_preview import Held
from pa.ops.install import owner_command
from pa.ops.live_probes import ensure_outside_repository
from pa.ops.paths import env_search_paths
from pa.ops.secrets import SecretStore, open_windows_secret_store
from pa.ops.source_admin import SourceActions
from pa.ops.sources import SourceRegistry
from pa.web.commands import SitesService

API_HOST = "api.telegram.org"
API_BASE = f"https://{API_HOST}"
ALLOWED_METHODS = frozenset(
    {
        "getMe",
        "getUpdates",
        "sendMessage",
        "sendChatAction",
        "deleteWebhook",
        "setMyCommands",
        "answerCallbackQuery",
        "editMessageReplyMarkup",
    }
)
ALLOWED_UPDATES = ("message", "edited_message", "callback_query")
# What a button shows. Fixed symbols, no words: the owner's language is not the code's to guess.
# One distinct symbol per meaning (D11.8 B.7): the same tick no longer means done, accept and
# confirm at once.
BUTTON_LABELS: dict[ButtonKind, str] = {
    ButtonKind.DONE: "\u2705",  # white heavy check mark
    ButtonKind.LATER: "\u23f0",  # alarm clock
    ButtonKind.WHY: "\u2139\ufe0f",  # information source
    ButtonKind.CONFIRM: "\u2705",
    ButtonKind.CANCEL: "\u2716\ufe0f",  # heavy multiplication x
    ButtonKind.ACCEPT: "\U0001f44d",  # thumbs up
    ButtonKind.DISMISS: "\U0001f5d1\ufe0f",  # wastebasket
    # The `/tools` hub: symbols only (language-neutral); the notice text names each page.
    ButtonKind.PAGE_SOURCES: "\U0001f4e5",  # inbox tray
    ButtonKind.PAGE_SKILLS: "\U0001f9e9",  # puzzle piece
    ButtonKind.PAGE_SITES: "\U0001f310",  # globe
    ButtonKind.PAGE_WEB: "\U0001f50e",  # magnifier
    ButtonKind.PAGE_MCP: "\U0001f50c",  # plug
    ButtonKind.PAGE_SETTINGS: "\u2699\ufe0f",  # gear
    ButtonKind.SOURCE_YES: "\u2705",
    ButtonKind.SOURCE_NO: "\u2716\ufe0f",
    ButtonKind.SKILL_UNDO: "\u21a9\ufe0f",  # leftwards arrow with hook
    ButtonKind.WF_ON: "\u25b6\ufe0f",  # play: switch the workflow on
    ButtonKind.WF_NO: "\u23f8\ufe0f",  # pause: not now
    ButtonKind.EDIT_YES: "\u2705",
    ButtonKind.EDIT_NO: "\u2716\ufe0f",
}
MAX_CALLBACK_DATA_BYTES = 64  # Bot API limit for `callback_data`
MAX_CALLBACK_ID_CHARS = 64
MAX_ANSWERED_CALLBACKS = 128
MAX_NOTICE_BUTTONS = 6
BUTTONS_PER_ROW = 3

TOKEN_SHAPE = re.compile(r"[0-9]{6,12}:[A-Za-z0-9_-]{30,}")  # ASCII digits only
_USERNAME = re.compile(r"[A-Za-z0-9_]{3,64}")
# Fixed keyring names: the only place these values live.
TOKEN_KEY = "telegram_bot_token"  # noqa: S105  # pragma: allowlist secret  (a keyring name, not a credential)
BINDING_KEY = "telegram_owner_binding"

MAX_TEXT_UNITS = 4096  # Bot API text limit (1 to 4096 characters)
TRUNCATION_MARKER = "\n[truncated]"
POLL_TIMEOUT_S = 25
PAIR_POLL_TIMEOUT_S = 10
PAIR_CODE_LENGTH = 8
PAIR_CODE_TTL = timedelta(minutes=5)
PAIR_MAX_ATTEMPTS = 5
PAIR_CLOCK_SKEW_S = 30  # how far a message date may precede the session and still count
_PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  (no 0/O/1/I)
# `/start <code>` is what Telegram sends when the owner opens the deep link
# `t.me/<bot>?start=<code>`; the 8-character code fits the payload alphabet (A-Z a-z 0-9 _ -,
# at most 64 characters). It is judged exactly like `/pair <code>`.
_PAIR_TEXT = re.compile(r"/(?:pair|start)(?:\s|@|$)")
_PAIR_EXACT = re.compile(r"/(?:pair|start) ([A-Za-z0-9]+)")
_BARE_START = re.compile(r"/start(?:@\w+)?")
PENDING_FILE = "pending_pairings.json"
REPLIED_FILE = "pairing_replies.json"
WINDOW_FILE = "pairing_window"
REPLACE_WINDOW = timedelta(minutes=10)  # how long `--replace` lets a new account ask
REPLY_COOLDOWN = timedelta(minutes=10)  # the bot answers one chat once per this long
MAX_REPLIES_PER_COOLDOWN = 10  # across all chats: a flood of accounts is ignored, not answered
REPLIED_KEPT = 50
MAX_BACKOFF_S = 60.0
BACKOFF_JITTER = 0.1  # at most this fraction is added to a wait, never taken from it
# Telegram keeps an unconfirmed update for 24 hours; an offset written longer ago says nothing
# about today's numbering (it restarts at a random value after a quiet week). The small skew
# lets a clock that was set back a little still read its own fresh file.
OFFSET_MAX_AGE = timedelta(hours=24)
OFFSET_FUTURE_SKEW_S = 300
COOLDOWN_CAP_S = 300  # the longest flood wait honoured, whatever `retry_after` says
COOLDOWN_DEFAULT_S = 5  # when a 429 names no wait
BLOCKED_NOTE = "John AI's bot is blocked in Telegram; unblock it there, then send any message"
HOLD_COOLING = "Telegram asked John AI to slow down; nothing is sent until the wait is over"
HOLD_BLOCKED = "the owner chat blocked the bot; nothing is sent until the owner writes again"
HOLD_OFFLINE = "Telegram cannot be reached; messages wait until the connection is back"
HOLD_STOPPED = "Telegram rejected the bot token; messages wait until it is replaced"
# Notices the voice never rewrites (D4.18): the chat agent's own answer, and the requests whose
# codes and wording are the security record of what the owner approves.
VOICE_EXEMPT = frozenset(
    {
        "owner_answer",
        APPROVAL_TEMPLATE,
        CONFIRMATION_TEMPLATE,
        "sites_proposal",
        "briefing",
        # A forget preview or report states what was erased and what is left; a rewrite could drop
        # "Not finished" or swap two counts, so the owner reads the code's text (H5a).
        "forget_report",
    }
)
# `(text, unavailable)` for a notice and its template: the checked rewrite, or None.
Voice = Callable[[str, str], tuple[str | None, bool]]
TYPING_TIMEOUT_S = 5.0  # a typing bubble is not worth a long wait
TYPING_MAX_REJECTIONS = 3  # consecutive 4xx answers (token, block, chat) before typing stops
MAX_KEPT_RESULTS = 100
REPLY_TEMPLATE = "owner_reply"  # the loop's template; only these replies are minimised
# The templates `execute` cuts down in minimal mode (`/memory` asks, D11.12).
_MINIMISED = frozenset(
    {REPLY_TEMPLATE, PREPARED_TEMPLATE, NEW_TASK_TEMPLATE, FOLLOW_UP_TEMPLATE, GROUP_TEMPLATE}
)

_SEND_NOT_STARTED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_LOG = logging.getLogger(__name__)
# Not for secrets: jitter only has to differ between runs, but `secrets` keeps the linter quiet
# about a module-level random generator and is seeded from the operating system.
_JITTER = secrets.SystemRandom()


class _DropTokenLogs(logging.Filter):
    """`httpx` logs `HTTP Request: POST https://api.telegram.org/bot<token>/...` at INFO."""

    def filter(self, record: logging.LogRecord) -> bool:
        return API_HOST not in record.getMessage()


def _silence_url_logs() -> None:
    """Two layers, because the request line carries the token: the logger level stops the INFO
    line at its source, and the filter drops any record naming the host even if a later
    `dictConfig` cleared the filters or lowered the level. `httpcore` logs the host and port
    only (never the path), so it needs neither."""
    logger = logging.getLogger("httpx")
    logger.setLevel(logging.WARNING)
    if not any(isinstance(f, _DropTokenLogs) for f in logger.filters):
        logger.addFilter(_DropTokenLogs())


# --- errors ------------------------------------------------------------------------------------


class TelegramApiError(PaError):
    """A typed Bot API failure. The text is fixed: never a body, a URL or an exception message.

    `maybe_sent` is True when the request may have reached Telegram and acted (the outcome of a
    `sendMessage` is then unknown); False when nothing can have been sent. `conflict` is True for
    HTTP 409: a webhook is set or another process is polling this bot, which the runtime shows
    to the owner instead of retrying silently. `blocked` is True for HTTP 403 "bot was blocked by
    the user": the owner chat cannot be reached until the owner unblocks the bot.
    `not_connected` is True when the request never left this machine (`_SEND_NOT_STARTED`), and
    `token_rejected` when Telegram's own answer says the token is revoked or malformed (401, or
    a 404 with Telegram's error body). Both are set from the transport result, never by reading
    the message: `PERMISSION_DENIED` alone also means "method not allowed" and "wrong chat".
    """

    def __init__(
        self,
        category: ErrorCategory,
        message: str,
        *,
        maybe_sent: bool = False,
        retry_after: int | None = None,
        conflict: bool = False,
        blocked: bool = False,
        not_connected: bool = False,
        token_rejected: bool = False,
    ) -> None:
        super().__init__(category, message)
        self.maybe_sent = maybe_sent
        self.retry_after = retry_after
        self.conflict = conflict
        self.blocked = blocked
        self.not_connected = not_connected
        self.token_rejected = token_rejected


# --- the one HTTP client shape -----------------------------------------------------------------


def _guard_request(request: httpx.Request) -> None:
    """Refuse any request that is not TLS to the Bot API host, before it is sent."""
    if (
        request.url.scheme != "https"
        or request.url.host != API_HOST
        or request.url.port not in (None, 443)
    ):
        raise TelegramApiError(
            ErrorCategory.PERMISSION_DENIED, "request host is not the Telegram API"
        )


def build_http_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """The client every Telegram call uses: one host, no redirects, no proxy variables, bounded
    timeouts. `transport` is the offline test seam."""
    _silence_url_logs()
    return httpx.Client(
        base_url=API_BASE,
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(15.0, connect=5.0),
        event_hooks={"request": [_guard_request]},
    )


@dataclass(frozen=True, slots=True)
class BotIdentity:
    bot_id: int
    username: str


@dataclass(frozen=True, slots=True)
class SentMessage:
    message_id: int
    chat_id: int


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _object(value: object) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


@dataclass(frozen=True, slots=True)
class MenuCommand:
    """One entry of the owner's command menu: a router command word and its description."""

    name: str
    description: str


# The command menu Telegram shows the owner: six commands (D11.7, R3). It is the ONE table the
# menu is built from, fixed by code, never model or source text. Every other command is reached
# through `/tools` (a hub with buttons) or in plain words to John AI, and the full command parser
# still accepts each of them when typed. `tests/contract/test_telegram_channel.py` fails when a
# command here is not accepted by `owner_router`, when the menu is not these six, and when a
# typed command stops parsing; an entry also needs a `john` verb in
# `pa.cli.program.OWNER_COMMAND_VERBS`.
OWNER_MENU: tuple[MenuCommand, ...] = (
    MenuCommand("tasks", "Your tasks, as John AI sees them"),
    MenuCommand("status", "What John AI is doing right now"),
    MenuCommand("tools", "Everything John AI uses: sources, skills, MCP"),
    MenuCommand("new", "Start a fresh chat with John AI"),
    MenuCommand("stop", "Stop the answer John AI is working on"),
    MenuCommand("help", "What John AI can do for you"),
)


def _utf16_units(text: str) -> int:
    """Telegram counts entity offsets and lengths in UTF-16 code units: a character outside the
    basic plane (an emoji) is two. A lone surrogate is counted, not an error here."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# The code-authored tail of an approval request (`previews.render_approval_request`): the expiry
# line, the approve line and the deny line, last in the text, naming the same action. Anchored at
# the end so a line a preview or a source could carry earlier in the text is never marked, and
# built from the same character classes as the router's `/approve` grammar so a marked span is a
# command it accepts.
_APPROVAL_TAIL = re.compile(
    # The expiry label is the catalogue's, in any language it has (review B, L5): a translated
    # label used to leave the Portuguese request without its tap-to-copy entity.
    r"(?m)^(?:"
    + "|".join(re.escape(table["valid_until"]) for table in LABELS.values())
    + r") [^\n]{1,64}\n"
    r"Approve: (?P<command>/approve (?P<id>[A-Za-z0-9_.-]{1,128}) "
    r"sha256:[0-9a-f]{64} [A-Za-z0-9_-]{8,128})\nDeny: /deny (?P=id)\Z"
)


def approval_entities(text: str) -> list[dict[str, object]] | None:
    """One `code` entity over the `/approve ...` command of the approval line, so the owner can
    tap it to copy exactly what the router needs; None when the text does not end with that
    exact three-line shape.

    The shape is only a check on text the CALLER already knows is an approval request: any text
    can end in these lines (a model answer, a reminder that ends in a source's title), so the
    decision to mark them belongs to the code path that rendered the request. `execute` calls
    this only for a notice whose template is `APPROVAL_TEMPLATE`, which only that code sets."""
    found = _APPROVAL_TAIL.search(text)
    if found is None:
        return None
    start, end = found.span("command")
    return [
        {
            "type": "code",
            "offset": _utf16_units(text[:start]),
            "length": _utf16_units(text[start:end]),
        }
    ]


def _box(entity: Mapping[str, object]) -> tuple[int, int]:
    offset, length = entity["offset"], entity["length"]
    if not isinstance(offset, int) or not isinstance(length, int):
        raise ValueError("an entity has an integer offset and length")
    return offset, offset + length


def _approval_and_format_entities(
    original: str, outgoing: str, format_text: object
) -> list[dict[str, object]] | None:
    """The approval entity plus the notice's own style (bold heading, dates), when the two fit
    together; the approval entity alone otherwise. The command must stay tappable even when the
    style is stale."""
    approval = approval_entities(outgoing)
    if approval is None:
        return None
    styled = _format_entities(original, outgoing, format_text) or []
    taken = approval[0]
    start, end = _box(taken)
    apart = [e for e in styled if _box(e)[1] <= start or _box(e)[0] >= end]
    merged = [*apart, taken]
    try:
        validate_entities(merged, _utf16_units(outgoing))
    except ValueError:
        return approval
    return merged


def _checked_entities(
    text: str, entities: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Refuse anything outside the closed entity list of `owner_text` (bold, italic, code,
    date_time, blockquote): no link, mention, custom emoji, pre or spoiler, no overlap that does
    not nest, nothing outside the text, at most 64. Raised before a request exists."""
    checked = [dict(entity) for entity in entities]
    try:
        validate_entities(checked, _utf16_units(text))
    except ValueError:
        raise TelegramApiError(
            ErrorCategory.INVALID_INPUT, "entities must be from the closed list, inside the text"
        ) from None
    return checked


def _format_entities(
    original: str, outgoing: str, format_text: object
) -> list[dict[str, object]] | None:
    """The entities of a notice's `format` argument for the text actually sent, or None.

    A style error is never a send failure: a malformed or stale `format` (the text was cut or
    replaced after the spans were made) sends the content as plain text. Content first."""
    if not isinstance(format_text, str):
        return None
    fitted = format_for(original, outgoing, format_text)
    if fitted is None:
        return None
    try:
        return decode_format(fitted, _utf16_units(outgoing))
    except ValueError:
        return None


def _task_code_line(text: str, format_text: object) -> str:
    """The code-only line of a new-task notice. Since TGUX the title leads and the second line is
    code only; a notice stored before (resumed as stored) has the code line first and the title,
    the only bold span after it, second. The bold spans tell the two apart, never the words: the
    second line is sent only when the format proves no bold span starts on it, otherwise (and
    without a usable format) the first, as before."""
    lines = text.split("\n")
    if len(lines) < 2 or not isinstance(format_text, str):
        return lines[0]
    try:
        entities = decode_format(format_text, _utf16_units(text))
    except ValueError:
        return lines[0]
    start = _utf16_units(lines[0]) + 1
    end = start + _utf16_units(lines[1])
    offsets = [e.get("offset") for e in entities if e.get("type") == "bold"]
    bold_on_second = any(isinstance(o, int) and start <= o < end for o in offsets)
    return lines[0] if bold_on_second else lines[1]


def keyboard(buttons: Sequence[NoticeButton]) -> dict[str, object]:
    """The `InlineKeyboardMarkup` of a notice: one row, a fixed symbol per kind, the opaque token
    as `callback_data`. Refuses an empty, long or oversized list, so nothing past Telegram's
    limits is sent (a `callback_data` is at most 64 bytes)."""
    if not 1 <= len(buttons) <= MAX_NOTICE_BUTTONS:
        raise TelegramApiError(ErrorCategory.INVALID_INPUT, "a keyboard has 1-6 buttons")
    cells: list[dict[str, str]] = []
    for button in buttons:
        if len(button.token_id.encode("utf-8")) > MAX_CALLBACK_DATA_BYTES:
            raise TelegramApiError(ErrorCategory.INVALID_INPUT, "a button token is too long")
        cells.append({"text": BUTTON_LABELS[button.kind], "callback_data": button.token_id})
    # Up to three buttons are one row, as every notice has always been; the hub wraps into two.
    rows = [cells[i : i + BUTTONS_PER_ROW] for i in range(0, len(cells), BUTTONS_PER_ROW)]
    return {"inline_keyboard": rows}


class TelegramClient:
    """The eight allowed Bot API methods. No retries: one HTTP call per operation."""

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        owner_chat_id: int | None = None,
    ) -> None:
        if not TOKEN_SHAPE.fullmatch(token):
            raise PaError(ErrorCategory.INVALID_INPUT, "that is not a Telegram bot token")
        self._token = token
        self._http = build_http_client(transport)
        # `sendMessage` and `sendChatAction` address this chat and no other.
        self._owner_chat_id = owner_chat_id

    def __repr__(self) -> str:  # never the token
        return "TelegramClient(...)"

    def close(self) -> None:
        self._http.close()

    @property
    def bot_id(self) -> int:
        return int(self._token.split(":", 1)[0])

    def _call(self, method: str, body: Mapping[str, object], *, read_timeout_s: float) -> object:
        if method not in ALLOWED_METHODS:
            raise TelegramApiError(ErrorCategory.PERMISSION_DENIED, "method is not allowed")
        failure: str | None = None
        maybe_sent = True
        not_connected = False
        response: httpx.Response | None = None
        try:
            response = self._http.post(
                f"/bot{self._token}/{method}",
                json=dict(body),
                timeout=httpx.Timeout(15.0, connect=5.0, read=read_timeout_s),
            )
        except TelegramApiError:
            raise
        except Exception as exc:  # httpx messages can carry the URL; keep the class name only
            failure = type(exc).__name__
            not_connected = isinstance(exc, _SEND_NOT_STARTED)
            maybe_sent = not not_connected
        if response is None:
            # Raised here, outside the except block, so the exception has no chained cause that
            # holds the URL.
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"telegram {method} request failed ({failure})",
                maybe_sent=maybe_sent,
                not_connected=not_connected,
            )
        return self._result(method, response)

    @staticmethod
    def _result(method: str, response: httpx.Response) -> object:
        status = response.status_code
        try:
            parsed: object = response.json()
        except ValueError:
            parsed = None
        body = _object(parsed)
        code = body.get("error_code") if body is not None else None
        effective = code if _is_int(code) else status
        if status == 200 and body is not None and body.get("ok") is True and "result" in body:
            return body["result"]
        # 404 is what a revoked or malformed token path answers (OpenClaw network-errors.ts,
        # isTelegramAuthenticationError), and no method of ours is addressed by anything else.
        # It ends the channel for good, so it counts only when Telegram's own error body says so
        # (`ok: false`): a proxy, a captive portal or a CDN answering 404 is an outage.
        telegram_404 = (status == 404 or effective == 404) and (
            body is not None and body.get("ok") is False
        )
        if status == 401 or effective == 401 or telegram_404:
            raise TelegramApiError(
                ErrorCategory.PERMISSION_DENIED,
                f"telegram rejected the bot token ({method})",
                token_rejected=True,
            )
        if status == 404 or effective == 404:
            # Not Telegram's error body: something in between answered. Nothing was processed.
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"something other than Telegram answered HTTP 404 ({method})",
            )
        if status == 403 or effective == 403:
            description = body.get("description") if body is not None else None
            if isinstance(description, str) and "blocked by the user" in description.lower():
                # The description is read here and nowhere else: it is never kept or shown.
                raise TelegramApiError(
                    ErrorCategory.PERMISSION_DENIED,
                    f"telegram will not deliver to the chat ({method})",
                    blocked=True,
                )
        if status == 429 or effective == 429:
            parameters = _object(body.get("parameters")) if body is not None else None
            retry = parameters.get("retry_after") if parameters is not None else None
            raise TelegramApiError(
                ErrorCategory.RATE_LIMITED,
                f"telegram rate limit (HTTP 429, {method})",
                retry_after=retry if _is_int(retry) and retry >= 0 else None,
            )
        if status == 409 or effective == 409:
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"telegram reports a webhook or another getUpdates consumer ({method})",
                conflict=True,
            )
        if 300 <= status < 400:
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"telegram answered a redirect ({method})",
                maybe_sent=True,
            )
        if status >= 500:
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"telegram answered HTTP {status} ({method})",
                maybe_sent=True,
            )
        if status == 200:
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                f"telegram gave an unusable reply ({method})",
                maybe_sent=True,
            )
        raise TelegramApiError(
            ErrorCategory.INVALID_INPUT, f"telegram rejected the request (HTTP {status}, {method})"
        )

    def get_me(self) -> BotIdentity:
        result = _object(self._call("getMe", {}, read_timeout_s=15.0))
        username = result.get("username") if result is not None else None
        bot_id = result.get("id") if result is not None else None
        if (
            result is None
            or not _is_int(bot_id)
            or result.get("is_bot") is not True
            or not isinstance(username, str)
            or not _USERNAME.fullmatch(username)
        ):
            raise TelegramApiError(ErrorCategory.SOURCE_UNAVAILABLE, "getMe gave an unusable reply")
        return BotIdentity(bot_id, username)

    def delete_webhook(self) -> None:
        """Make `getUpdates` usable (it fails while a webhook is set). Pending updates are kept."""
        self._call("deleteWebhook", {}, read_timeout_s=15.0)

    def get_updates(self, offset: int | None, timeout_s: int) -> list[dict[str, Any]]:
        body: dict[str, object] = {
            "timeout": timeout_s,
            "allowed_updates": list(ALLOWED_UPDATES),
        }
        if offset is not None:
            body["offset"] = offset
        result = self._call("getUpdates", body, read_timeout_s=timeout_s + 10.0)
        if not isinstance(result, list):
            raise TelegramApiError(
                ErrorCategory.SOURCE_UNAVAILABLE, "getUpdates gave an unusable reply"
            )
        updates: list[dict[str, Any]] = []
        for item in result:
            update = _object(item)
            if update is None or not _is_int(update.get("update_id")):
                raise TelegramApiError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "getUpdates gave an unusable reply"
                )
            updates.append(update)
        return updates

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        entities: Sequence[Mapping[str, object]] | None = None,
        buttons: Sequence[NoticeButton] = (),
    ) -> SentMessage:
        """Plain text to the paired chat, previews off. `maybe_sent` on the error says whether
        the outcome is unknown. `entities` come from the closed list of `owner_text`
        (see `_checked_entities`); there is no `parse_mode`, so nothing in `text` is ever read as
        markup. `buttons` are the code-built buttons of a notice (`keyboard`): fixed symbols over
        opaque tokens."""
        if self._owner_chat_id is None or chat_id != self._owner_chat_id:
            raise TelegramApiError(
                ErrorCategory.PERMISSION_DENIED, "only the paired chat can be addressed"
            )
        body: dict[str, object] = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if entities is not None:
            body["entities"] = _checked_entities(text, entities)
        if buttons:
            body["reply_markup"] = keyboard(buttons)
        result = _object(self._call("sendMessage", body, read_timeout_s=15.0))
        chat = _object(result.get("chat")) if result is not None else None
        message_id = result.get("message_id") if result is not None else None
        if chat is None or not _is_int(message_id) or chat.get("id") != chat_id:
            # Telegram said ok but the message is not what was addressed: it may have been sent.
            raise TelegramApiError(
                ErrorCategory.UNKNOWN_AFTER_DISPATCH,
                "sendMessage gave an unusable reply",
                maybe_sent=True,
            )
        return SentMessage(int(message_id), chat_id)

    def send_chat_action(self, chat_id: int) -> None:
        """The "typing..." indicator in the paired chat. The body is `chat_id` and the action
        `typing`, nothing else: no text and no other action can be sent. A failure raises; the
        caller ignores it and never retries (`TypingIndicator`)."""
        if self._owner_chat_id is None or chat_id != self._owner_chat_id:
            raise TelegramApiError(
                ErrorCategory.PERMISSION_DENIED, "only the paired chat can be addressed"
            )
        self._call(
            "sendChatAction",
            {"chat_id": chat_id, "action": "typing"},
            read_timeout_s=TYPING_TIMEOUT_S,
        )

    def answer_callback_query(self, callback_id: str, answer: TapAnswer) -> None:
        """Stop the progress indicator on a tapped button, with one fixed symbol. The text is
        a `TapAnswer`, so nothing a person, model or source wrote can be shown. A failure raises;
        the caller treats it as housekeeping and never retries."""
        if not callback_id or len(callback_id) > MAX_CALLBACK_ID_CHARS:
            raise TelegramApiError(ErrorCategory.INVALID_INPUT, "not a callback query id")
        self._call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": TapAnswer(answer).value},
            read_timeout_s=TYPING_TIMEOUT_S,
        )

    def set_keyboard(
        self, chat_id: int, message_id: int, buttons: Sequence[NoticeButton] = ()
    ) -> None:
        """Replace the inline keyboard of a message in the paired chat with `buttons`; none
        removes it (`editMessageReplyMarkup`). Only the paired chat can be addressed, and only
        code-built buttons can be put there. A failure raises; the caller never retries."""
        if self._owner_chat_id is None or chat_id != self._owner_chat_id:
            raise TelegramApiError(
                ErrorCategory.PERMISSION_DENIED, "only the paired chat can be addressed"
            )
        if not _is_int(message_id) or message_id < 1:
            raise TelegramApiError(ErrorCategory.INVALID_INPUT, "not a message number")
        self._call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": keyboard(buttons) if buttons else {"inline_keyboard": []},
            },
            read_timeout_s=TYPING_TIMEOUT_S,
        )

    def set_owner_commands(self) -> None:
        """Show the fixed `OWNER_MENU` in the paired chat (`setMyCommands` with a chat scope).
        It takes no argument: the list is code, so no person, model or source text can reach
        the menu. A failure raises; the caller treats the menu as housekeeping, never retries."""
        if self._owner_chat_id is None:
            raise TelegramApiError(
                ErrorCategory.PERMISSION_DENIED, "only the paired chat can be addressed"
            )
        self._call(
            "setMyCommands",
            {
                "commands": [
                    {"command": entry.name, "description": entry.description}
                    for entry in OWNER_MENU
                ],
                "scope": {"type": "chat", "chat_id": self._owner_chat_id},
            },
            read_timeout_s=15.0,
        )

    def send_pairing_reply(self, chat_id: int, code: str | None) -> None:
        """The one thing the bot says to a chat that is not the paired one (D11.2): a fixed text,
        built here from a pairing code, or the group notice when `code` is None. No caller can
        pass other text, so a stranger is never sent anything a person or a model wrote. The
        outcome is not tracked: the request is on the computer either way."""
        if not _is_int(chat_id) or chat_id == 0:
            raise TelegramApiError(ErrorCategory.INVALID_INPUT, "not a chat number")
        if code is None:
            text = GROUP_REPLY
        elif len(code) == 6 and all(ch in CODE_ALPHABET for ch in code):
            text = request_reply(code)
        else:
            raise TelegramApiError(ErrorCategory.INVALID_INPUT, "not a pairing code")
        self._call(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}},
            read_timeout_s=15.0,
        )


# --- stored state ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TelegramBinding:
    """The one paired Telegram user and private chat, and the bot they are paired with."""

    user_id: int
    chat_id: int
    bot_id: int

    def __post_init__(self) -> None:
        if min(self.user_id, self.chat_id, self.bot_id) <= 0 or self.user_id != self.chat_id:
            # A private chat has the user's ID as its own.
            raise PaError(ErrorCategory.INVALID_INPUT, "the Telegram binding is not valid")

    def to_json(self) -> str:
        return json.dumps(
            {"user_id": self.user_id, "chat_id": self.chat_id, "bot_id": self.bot_id},
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> TelegramBinding:
        try:
            loaded: object = json.loads(text)
            data = _object(loaded)
            if data is None or not all(
                _is_int(data.get(k)) for k in ("user_id", "chat_id", "bot_id")
            ):
                raise ValueError
            return cls(int(data["user_id"]), int(data["chat_id"]), int(data["bot_id"]))
        except (ValueError, PaError):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "the stored Telegram binding is unreadable; pair again"
            ) from None

    def masked(self) -> str:
        return f"user ...{str(self.user_id)[-3:]}, chat ...{str(self.chat_id)[-3:]}"


def load_binding(secrets_store: SecretStore) -> TelegramBinding | None:
    stored = secrets_store.get(BINDING_KEY)
    return None if not stored else TelegramBinding.from_json(stored)


def telegram_connection_id(bot_id: int) -> ConnectionId:
    return ConnectionId(f"conn_telegram_{bot_id}")


def _plain_number(text: str) -> bool:
    """ASCII digits only and short enough that `int()` is cheap: `isdigit` accepts a superscript
    two, and `int` of a huge string is slow."""
    return text.isascii() and text.isdecimal() and len(text) <= 18


class TelegramFiles:
    """Non-secret state under `<data_dir>/telegram/`: the update offset, the last poll time and
    the bot username. Numbers and a public name only, never content."""

    def __init__(
        self, data_dir: Path, bot_id: int | None = None, *, clock: Clock | None = None
    ) -> None:
        self._dir = data_dir / "telegram"
        # The offset belongs to one bot: another bot starts its update numbers elsewhere, so an
        # offset left by a previous bot would hide every new update.
        self._bot_id = bot_id
        # Real time unless a test ages the file: it is the age of the file on disk that matters,
        # and every reader of the offset file must agree on which clock that is.
        self._clock = clock if clock is not None else SystemClock()

    def _write(self, name: str, text: str, *, private: bool = False) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        target = self._dir / name
        temporary = target.with_name(name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        if private:
            with contextlib.suppress(OSError):  # owner only; a no-op on Windows
                temporary.chmod(0o600)
        temporary.replace(target)

    def _read(self, name: str) -> str | None:
        try:
            return (self._dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def read_offset(self) -> int:
        """The highest `update_id` already handled for this bot; 0 when none, when the file
        names another bot, when it is older than 24 hours or unusable (the router's durable
        replay store is then the guard). The file is `<bot_id>:<update_id>:<written_at>`, ASCII
        digits only and bounded; `written_at` is Unix seconds.

        Telegram keeps an unconfirmed update for 24 hours at most, so nothing is lost by asking
        again from the start, and after a quiet week it numbers updates anew, so an old offset
        would hide every new update. A file without a time (written before this rule) has an
        unknown age and counts as old."""
        text = self._read("offset")
        if text is None or self._bot_id is None:
            return 0
        parts = text.split(":")
        if len(parts) != 3 or not all(_plain_number(part) for part in parts):
            return 0
        bot, offset, written = parts
        if int(bot) != self._bot_id:
            return 0
        age_s = int(self._clock.now().timestamp()) - int(written)
        if age_s > OFFSET_MAX_AGE.total_seconds() or age_s < -OFFSET_FUTURE_SKEW_S:
            return 0
        return int(offset)

    def write_offset(self, update_id: int) -> None:
        if self._bot_id is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "the update offset needs a bot")
        stamp = int(self._clock.now().timestamp())
        self._write("offset", f"{self._bot_id}:{update_id}:{stamp}")

    def read_last_poll(self) -> str | None:
        """The last poll time as an ISO timestamp, None when there is none, "unknown" when the
        file holds anything else (a status line must not print arbitrary file content)."""
        text = self._read("last_poll")
        if text is None:
            return None
        try:
            return datetime.fromisoformat(text).isoformat()
        except ValueError:
            return "unknown"

    def write_last_poll(self, when: datetime) -> None:
        self._write("last_poll", when.astimezone(UTC).isoformat())

    def read_bot_username(self) -> str | None:
        name = self._read("bot_username")
        return name if name and _USERNAME.fullmatch(name) else None

    def write_bot_username(self, username: str) -> None:
        self._write("bot_username", username)

    # --- pending pairing requests (D11.2) -----------------------------------------------------
    # Account numbers and one-time codes of people who opened the bot: owner-only files, never
    # logged, never shown unmasked. They are a request list, not a trust list: only the owner's
    # local approval binds an account.

    def read_pending(self) -> PendingPairings:
        return PendingPairings.from_json(self._read(PENDING_FILE))

    def write_pending(self, book: PendingPairings) -> None:
        self._write(PENDING_FILE, book.to_json(), private=True)

    def read_replied(self) -> dict[int, datetime]:
        """When the bot last answered each chat (by number), for the once-per-10-minutes rule.
        Damaged content reads as empty."""
        found: dict[int, datetime] = {}
        try:
            loaded: object = json.loads(self._read(REPLIED_FILE) or "{}")
            for key, value in (loaded if isinstance(loaded, dict) else {}).items():
                when = datetime.fromisoformat(str(value))
                if _plain_number(str(key).lstrip("-")) and when.tzinfo is not None:
                    found[int(key)] = when
        except (ValueError, TypeError):
            return {}
        return found

    def write_replied(self, replied: Mapping[int, datetime]) -> None:
        newest = sorted(replied.items(), key=lambda item: item[1], reverse=True)[:REPLIED_KEPT]
        self._write(
            REPLIED_FILE,
            json.dumps({str(k): v.isoformat() for k, v in newest}, sort_keys=True),
            private=True,
        )

    def open_replace_window(self, now: datetime) -> datetime:
        """Local act (`john pairing list --replace`): for a short while the bot records requests
        from other accounts although John is paired. Returns when it closes."""
        until = now + REPLACE_WINDOW
        self._write(WINDOW_FILE, until.isoformat(), private=True)
        return until

    def replace_window_open(self, now: datetime) -> bool:
        text = self._read(WINDOW_FILE)
        if not text:
            return False
        try:
            return datetime.fromisoformat(text) > now
        except ValueError:
            return False

    def close_replace_window(self) -> None:
        with contextlib.suppress(OSError):
            (self._dir / WINDOW_FILE).unlink()


# --- inbound mapping ---------------------------------------------------------------------------


class DropReason(StrEnum):
    NOT_A_MESSAGE = "not_a_message"
    MALFORMED = "malformed"
    NOT_PRIVATE = "not_private"
    WRONG_CHAT = "wrong_chat"
    BOT_SENDER = "bot_sender"
    WRONG_USER = "wrong_user"
    NO_TEXT = "no_text"
    ALREADY_HANDLED = "already_handled"
    BAD_DATA = "bad_data"  # a tap from the owner whose `callback_data` is not one of our tokens


_FORWARD_FIELDS = ("forward_origin", "forward_from", "forward_from_chat", "forward_date")


def map_update(
    update: Mapping[str, Any], binding: TelegramBinding, connection_id: ConnectionId
) -> InboundMessage | DropReason:
    """One `getUpdates` item to an `InboundMessage`, or the reason it was dropped.

    The paired private chat and the paired user are checked before `text` is touched, so text
    from anyone else is never read. Flags come from API fields, never from the text.
    """
    update_id = update.get("update_id")
    if not _is_int(update_id):
        return DropReason.MALFORMED
    edited = False
    if "message" in update:
        raw = update["message"]
    elif "edited_message" in update:
        raw, edited = update["edited_message"], True
    else:
        return DropReason.NOT_A_MESSAGE
    message = _object(raw)
    chat = _object(message.get("chat")) if message is not None else None
    if message is None or chat is None:
        return DropReason.MALFORMED
    if chat.get("type") != "private":
        return DropReason.NOT_PRIVATE
    if chat.get("id") != binding.chat_id or not _is_int(chat.get("id")):
        return DropReason.WRONG_CHAT
    sender = _object(message.get("from"))
    if sender is None:
        return DropReason.WRONG_USER
    if sender.get("is_bot") is not False:
        return DropReason.BOT_SENDER
    if sender.get("id") != binding.user_id or not _is_int(sender.get("id")):
        return DropReason.WRONG_USER
    message_id, date = message.get("message_id"), message.get("date")
    if not _is_int(message_id) or not _is_int(date) or message_id < 1 or date < 0:
        return DropReason.MALFORMED
    try:
        sent_at = datetime.fromtimestamp(date, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return DropReason.MALFORMED
    # Only now is the text read.
    text = message.get("text")
    if not isinstance(text, str) or not text:
        return DropReason.NO_TEXT
    reply = _object(message.get("reply_to_message"))
    if reply is not None and _is_int(reply.get("message_id")):
        quoted: str | None = str(reply["message_id"])
    elif "reply_to_message" in message or "external_reply" in message or "quote" in message:
        quoted = "unknown"  # a reply of some kind: never a command
    else:
        quoted = None
    edit_date = message.get("edit_date")
    revision = "1"
    if edited:
        revision = f"edit-{edit_date}" if _is_int(edit_date) else f"edit-u{update_id}"
    return InboundMessage(
        connection_id=connection_id,
        provider_message_id=f"{binding.chat_id}:{message_id}",
        revision=revision,
        chat_id=str(binding.chat_id),
        sender_handle=str(binding.user_id),
        sent_at=sent_at,
        text=text,
        forwarded=any(field_name in message for field_name in _FORWARD_FIELDS),
        quoted_message_id=quoted,
        edited=edited,
        from_me=False,
    )


def message_language_code(update: Mapping[str, Any]) -> object:
    """The sender's `language_code` of a message update, or None. Call it only for an update that
    `map_update` accepted: it does not check who sent it."""
    raw = update.get("message", update.get("edited_message"))
    message = _object(raw)
    sender = _object(message.get("from")) if message is not None else None
    return None if sender is None else sender.get("language_code")


def _is_token(data: object) -> TypeGuard[str]:
    """Is `data` shaped like a button token: 1-40 ASCII letters, digits, `_` or `-`? (Within
    Telegram's 64 bytes by construction.) Structure only; whether a notice holds it is looked up."""
    return (
        isinstance(data, str)
        and 1 <= len(data) <= 40
        and data.isascii()
        and all(ch.isalnum() or ch in "_-" for ch in data)
    )


def map_callback(
    update: Mapping[str, Any], binding: TelegramBinding, connection_id: ConnectionId
) -> ButtonTap | DropReason:
    """One `getUpdates` item holding a `callback_query` to a `ButtonTap`, or the reason it was
    dropped.

    The sender, the chat and the chat type are checked before `data` is read, so the data of
    anyone else's tap is never looked at (D4.17a). Like a message, only the paired user in the
    paired private chat counts; a group, a bot, another user and an inline-mode query (no
    `message`) are all dropped. A tap whose `data` is not a plausible token is `BAD_DATA`."""
    update_id = update.get("update_id")
    if not _is_int(update_id):
        return DropReason.MALFORMED
    if "callback_query" not in update:
        return DropReason.NOT_A_MESSAGE
    query = _object(update["callback_query"])
    if query is None:
        return DropReason.MALFORMED
    message = _object(query.get("message"))
    chat = _object(message.get("chat")) if message is not None else None
    if message is None or chat is None:
        return DropReason.MALFORMED  # also an inline-mode query: it has no chat of ours
    if chat.get("type") != "private":
        return DropReason.NOT_PRIVATE
    if chat.get("id") != binding.chat_id or not _is_int(chat.get("id")):
        return DropReason.WRONG_CHAT
    sender = _object(query.get("from"))
    if sender is None:
        return DropReason.WRONG_USER
    if sender.get("is_bot") is not False:
        return DropReason.BOT_SENDER
    if sender.get("id") != binding.user_id or not _is_int(sender.get("id")):
        return DropReason.WRONG_USER
    message_id, callback_id = message.get("message_id"), query.get("id")
    if (
        not _is_int(message_id)
        or message_id < 1
        or not isinstance(callback_id, str)
        or not 1 <= len(callback_id) <= MAX_CALLBACK_ID_CHARS
    ):
        return DropReason.MALFORMED
    # Only now is `data` read.
    data = query.get("data")
    if not _is_token(data):
        return DropReason.BAD_DATA
    return ButtonTap(
        connection_id=connection_id,
        chat_id=str(binding.chat_id),
        sender_handle=str(binding.user_id),
        provider_message_id=f"{binding.chat_id}:{message_id}",
        callback_id=callback_id,
        token_id=data,
        language=primary_language(sender.get("language_code")),
    )


# --- pairing -----------------------------------------------------------------------------------


class PairOutcome(StrEnum):
    PAIRED = "paired"
    IGNORED = "ignored"  # not a /pair message at all: no attempt is used
    WRONG_CODE = "wrong_code"
    REFUSED_NOT_PRIVATE = "refused_not_private"
    REFUSED_BOT = "refused_bot"
    REFUSED_FORWARDED = "refused_forwarded"
    REFUSED_EDITED = "refused_edited"
    REFUSED_MALFORMED = "refused_malformed"
    EXPIRED = "expired"
    LOCKED = "locked"  # the attempts are used up
    USED = "used"  # the code already paired
    START_WITHOUT_CODE = "start_without_code"  # the bot was opened without the link; no attempt


class PairingSession:
    """A one-time code: 8 characters, single use, valid for 5 minutes, at most 5 attempts.

    Pairing binds the numeric Telegram user ID from the update, never a username (usernames can
    change or be taken). `/start <code>` (the deep link) is judged exactly like `/pair <code>`.

    Every message that looks like `/pair ...` or `/start ...` uses an attempt, whatever its chat,
    sender or flags, so a group or forwarded guess is not a free try. The right code from a
    group, a bot or a forward is still refused.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        code: str | None = None,
        ttl: timedelta = PAIR_CODE_TTL,
        max_attempts: int = PAIR_MAX_ATTEMPTS,
    ) -> None:
        self._clock = clock
        self._code = code or "".join(
            secrets.choice(_PAIR_ALPHABET) for _ in range(PAIR_CODE_LENGTH)
        )
        self._started_at = clock.now()
        self._expires_at = self._started_at + ttl
        self._max_attempts = max_attempts
        self.attempts = 0
        self.paired: tuple[int, int] | None = None
        self.counts: Counter[PairOutcome] = Counter()

    def __repr__(self) -> str:  # the code is shown once, to the owner, and nowhere else
        return f"PairingSession(attempts={self.attempts}, paired={self.paired is not None})"

    @property
    def code(self) -> str:
        return self._code

    @property
    def started_at(self) -> datetime:
        return self._started_at

    @property
    def expires_at(self) -> datetime:
        return self._expires_at

    @property
    def finished(self) -> bool:
        return (
            self.paired is not None
            or self.attempts >= self._max_attempts
            or self._clock.now() >= self._expires_at
        )

    def offer(self, update: Mapping[str, Any]) -> PairOutcome:
        outcome = self._judge(update)
        self.counts[outcome] += 1
        return outcome

    def _judge(self, update: Mapping[str, Any]) -> PairOutcome:
        if self.paired is not None:
            return PairOutcome.USED
        if self._clock.now() >= self._expires_at:
            return PairOutcome.EXPIRED
        edited = "message" not in update
        message = _object(update.get("edited_message" if edited else "message"))
        text = message.get("text") if message is not None else None
        if message is None or not isinstance(text, str) or not _PAIR_TEXT.match(text):
            return PairOutcome.IGNORED
        if _BARE_START.fullmatch(text):
            # Telegram sends a bare /start whenever the bot is opened by hand. It carries no code,
            # so it must not use up one of the attempts.
            return PairOutcome.START_WITHOUT_CODE
        if self.attempts >= self._max_attempts:
            return PairOutcome.LOCKED
        self.attempts += 1
        # The code is compared first. A correct code that arrives somewhere it must not work
        # (a group, a bot, a forward, a quote, an edit) has been seen by whoever reads that
        # context, so the session is burned and a fresh code is needed.
        match = _PAIR_EXACT.fullmatch(text)
        code_matches = match is not None and hmac.compare_digest(
            match.group(1).encode("utf-8"), self._code.encode("utf-8")
        )
        refusal, ids = self._context(message, edited=edited)
        if refusal is not None:
            if code_matches:
                self.attempts = self._max_attempts
            return refusal
        if not code_matches or ids is None:
            return PairOutcome.WRONG_CODE
        self.paired = ids
        return PairOutcome.PAIRED

    @staticmethod
    def _context(
        message: Mapping[str, Any], *, edited: bool
    ) -> tuple[PairOutcome | None, tuple[int, int] | None]:
        """Why this message cannot pair (or None), and the user and chat IDs when it can."""
        chat, sender = _object(message.get("chat")), _object(message.get("from"))
        if chat is None or sender is None:
            return PairOutcome.REFUSED_MALFORMED, None
        if chat.get("type") != "private":
            return PairOutcome.REFUSED_NOT_PRIVATE, None
        if sender.get("is_bot") is not False:
            return PairOutcome.REFUSED_BOT, None
        if any(name in message for name in (*_FORWARD_FIELDS, "reply_to_message")):
            return PairOutcome.REFUSED_FORWARDED, None
        if edited:
            return PairOutcome.REFUSED_EDITED, None
        user_id, chat_id = sender.get("id"), chat.get("id")
        if not _is_int(user_id) or not _is_int(chat_id) or user_id != chat_id or user_id <= 0:
            return PairOutcome.REFUSED_MALFORMED, None
        return None, (user_id, chat_id)


# --- pending pairing requests (D11.2) ----------------------------------------------------------


class PairingIntake:
    """The bot side of `john pairing`: an account that opens the bot gets a short code and a
    pending row; the owner approves it on the computer (`pa.cli.pairing`). It never binds.

    Strict limits, all checked here:

    - it listens only while no owner is bound, or inside the short window a local
      `john pairing list --replace` opened; otherwise every other account is ignored in silence;
    - it reads three facts of an update (chat type, chat number, sender number and bot flag),
      never its text, the sender's name or username, and never logs any of them;
    - a private chat gets one fixed reply per 10 minutes, a group gets the fixed group notice,
      and at most 10 replies go out per 10 minutes in all; beyond that nothing is recorded;
    - the list keeps at most 3 requests for 1 hour (`PendingPairings`).
    """

    def __init__(
        self,
        files: TelegramFiles,
        clock: Clock,
        *,
        bound: Callable[[], bool],
        send: Callable[[int, str | None], object],
    ) -> None:
        self._files = files
        self._clock = clock
        self._bound = bound
        self._send = send
        self.recorded = 0  # content-free counts for the caller
        self.answered = 0

    def accepting(self) -> bool:
        return not self._bound() or self._files.replace_window_open(self._clock.now())

    def offer(self, update: Mapping[str, Any]) -> RegisterOutcome | None:
        """Handle an update from an account that is not the paired owner. Returns what became of
        it, or None when the intake is closed or the update is not a message."""
        if not self.accepting():
            return None
        message = _object(update.get("message"))
        chat = _object(message.get("chat")) if message is not None else None
        sender = _object(message.get("from")) if message is not None else None
        if chat is None or sender is None:
            return None
        chat_id, chat_type, user_id = chat.get("id"), chat.get("type"), sender.get("id")
        if not _is_int(chat_id) or not isinstance(chat_type, str):
            return None
        now = self._clock.now()
        replied = {
            key: when
            for key, when in self._files.read_replied().items()
            if now - when < REPLY_COOLDOWN
        }
        if chat_id in replied or len(replied) >= MAX_REPLIES_PER_COOLDOWN:
            return None  # answered a moment ago, or a flood: no record, no reply
        book = self._files.read_pending()
        outcome, request = book.register(
            chat_type=chat_type,
            user_id=user_id if chat_id == user_id else None,  # a private chat has the user's number
            is_bot=sender.get("is_bot") is not False,
            now=now,
        )
        code: str | None
        if outcome is RegisterOutcome.NOT_PRIVATE:
            code = None
        elif outcome in {RegisterOutcome.RECORDED, RegisterOutcome.ALREADY_PENDING}:
            code = None if request is None else request.code
        else:
            return outcome  # a bot or a malformed sender: nothing recorded, nothing said
        if outcome is RegisterOutcome.RECORDED:
            self._files.write_pending(book)
            self.recorded += 1
        try:
            self._send(chat_id, code)
        except PaError:
            pass  # the request (if any) is on the computer; the answer is a courtesy
        else:
            self.answered += 1
        replied[chat_id] = now
        self._files.write_replied(replied)
        return outcome


def collect_pairing_requests(
    client: TelegramClient,
    files: TelegramFiles,
    intake: PairingIntake,
    *,
    timeout_s: int = 0,
    protect_user: int | None = None,
) -> int:
    """One `getUpdates` batch for the on-demand case: no `pa run` is polling (John is not paired
    yet, or not running), so `john pairing list` asks Telegram itself. Every update it read is
    confirmed, so none is read twice, with one exception: `protect_user` is the paired owner's
    number, and the first update from that account (and everything after it, since a confirmed
    offset covers all lower ones) stays unconfirmed. The owner's own commands are never read and
    confirmed away here; `pa run` still gets them. Returns how many requests were recorded."""
    confirmed = files.read_offset()
    updates = client.get_updates(confirmed + 1 if confirmed else None, timeout_s)
    before = intake.recorded
    highest = confirmed
    for update in updates:
        update_id = int(update["update_id"])
        if update_id <= confirmed:
            continue
        if protect_user is not None and _update_sender(update) == protect_user:
            break
        highest = max(highest, update_id)
        intake.offer(update)
    if highest != confirmed:
        files.write_offset(highest)
    return intake.recorded - before


def _update_sender(update: Mapping[str, Any]) -> int | None:
    """The account number a message update came from; nothing else of it is read."""
    message = _object(update.get("message"))
    sender = _object(message.get("from")) if message is not None else None
    found = None if sender is None else sender.get("id")
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def build_pairing_intake(
    files: TelegramFiles,
    clock: Clock,
    client: TelegramClient,
    secrets_store: SecretStore,
) -> PairingIntake:
    """The intake over a client and the keyring. `bound` is read on every update, so an approval
    made meanwhile closes it at once."""

    def bound() -> bool:
        try:
            return load_binding(secrets_store) is not None
        except PaError:
            return True  # an unreadable pairing is not "no owner": fail closed

    return PairingIntake(files, clock, bound=bound, send=client.send_pairing_reply)


def register_telegram_connection(
    db: Path, owner: OwnerId, mode: RuntimeMode, bot_id: int, clock: Clock
) -> ConnectionId:
    """Make the paired bot's control connection exist in the database (idempotent)."""
    connection_id = telegram_connection_id(bot_id)
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, mode)
    with open_store(db) as store:
        if store.connections.get_connection(ctx, connection_id) is None:
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=connection_id,
                    owner_id=owner,
                    provider="telegram",
                    provider_principal=str(bot_id),
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                clock.now(),
            )
    return connection_id


class TelegramPairingBackend:
    """`pa.cli.pairing.PairingBackend` over the pending file and the keyring. Approving binds
    the numeric ID of the request (a private chat has the user's number as its own); a username
    is never stored or compared. The caller has already asked the owner, with No as default."""

    def __init__(
        self,
        env: TelegramEnvironment,
        *,
        db: Path | None = None,
        owner: OwnerId | None = None,
    ) -> None:
        self._env = env
        self._files = TelegramFiles(env.data_dir)
        self._db = db
        self._owner = owner

    @property
    def bot_username(self) -> str | None:
        return self._files.read_bot_username()

    def pending(self, now: datetime) -> list[PendingRequest]:
        return self._files.read_pending().pending(now)

    def bound_user(self) -> int | None:
        try:
            binding = load_binding(self._env.secret_store())
        except PaError:
            return None
        return None if binding is None else binding.user_id

    def approve(self, request: PendingRequest, *, replace: bool, now: datetime) -> None:
        secrets_store = self._env.secret_store()
        try:
            existing = load_binding(secrets_store)
        except PaError:
            if not replace:
                raise
            existing = None
        if existing is not None and existing.user_id != request.user_id and not replace:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "already paired; approving needs --replace"
            )
        token = secrets_store.get(TOKEN_KEY)
        if not token or not TOKEN_SHAPE.fullmatch(token):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "no bot token is stored")
        bot_id = int(token.split(":", 1)[0])
        binding = TelegramBinding(user_id=request.user_id, chat_id=request.user_id, bot_id=bot_id)
        if self._db is not None and self._owner is not None and self._db.is_file():
            register_telegram_connection(
                self._db, self._owner, self._env.mode, bot_id, self._env.clock
            )
        secrets_store.set(BINDING_KEY, binding.to_json())
        book = self._files.read_pending()
        book.remove(request)
        self._files.write_pending(book)
        self._files.close_replace_window()


# --- a fresh owner message ends a blocked-bot hold ---------------------------------------------


class ReachableSeenMessages:
    """The router's replay store, noting each message it sees for the first time.

    The router reaches the store only for a message from the paired owner in the control chat
    that is not forwarded, quoted or edited, and only then asks whether it was seen. A message
    that is new there is proof the owner can write to the bot, so `on_new` ends a blocked-bot
    hold (`TelegramOwnerChannel.owner_is_reachable`) before the reply is sent. A message Telegram
    hands over again is not new, so a redelivery proves nothing about the chat."""

    def __init__(self, inner: SeenMessageStore, on_new: Callable[[], object]) -> None:
        self._inner = inner
        self._on_new = on_new

    def add_if_new(self, key: str) -> bool:
        fresh = self._inner.add_if_new(key)
        if fresh:
            with contextlib.suppress(Exception):  # a flag reset must not cost the message
                self._on_new()
        return fresh


# --- outbound adapter --------------------------------------------------------------------------

_TASK_HEADER = re.compile(r"(?:Open tasks|Proposed) \u00b7 \d+|No open tasks\.")
_TASK_TITLE = re.compile(r"(?P<number>\d+)\. .*")
_TASK_DETAIL = re.compile(r"   (?P<due>.+) \u00b7 (?P<id>#?[A-Za-z0-9_.-]+)")
# The footer names each decision command with a real handle from the list (D11.10).
_TASK_FOOTER = re.compile(
    r"/(?:done|accept|dismiss) #[A-Za-z0-9_.-]*(?:  /(?:done|accept|dismiss) #[A-Za-z0-9_.-]*)*"
)


# The "+N more" marker `/tasks` writes, and the clip marker of `inbound.clip_reply` (D11.3b): both
# hold a count and a command only, so they are safe to keep, and without them a clipped list
# would end silently.
_MORE_MARKER = re.compile(r"\+\d+ more(?: lines?)?(?:, send /tasks)?")


def minimal_reply(text: str) -> str:
    """`/tasks` and `/why` replies reduced to numbers, dates and IDs: no titles, no next step.

    Fail closed: a line of a recognised reply that does not have the expected shape is dropped
    rather than sent. Other replies are returned unchanged.
    """
    lines = text.split("\n")
    if lines[0].startswith(("Open tasks", "No open tasks", "Proposed")):
        # The headers carry counts only and the footer the three decision commands; a task is a
        # numbered title line (dropped, its number kept) and a detail line with its date and ID.
        kept: list[str] = []
        number: str | None = None
        for line in lines:
            title = _TASK_TITLE.fullmatch(line)
            detail = _TASK_DETAIL.fullmatch(line)
            if title is not None:
                number = title["number"]
            elif detail is not None and number is not None:
                kept.append(f"{number}. {detail['due']} \u00b7 {detail['id']}")
                number = None
            elif not line or any(
                m.fullmatch(line) for m in (_MORE_MARKER, _TASK_HEADER, _TASK_FOOTER)
            ):
                kept.append(line)
        return "\n".join(kept)
    if lines[0].startswith(WHY_MARK):
        # Every line but the next step, the one that can hold words from a source or a model.
        return "\n".join(line for line in lines if not line.startswith(NEXT_STEP_MARK))
    return text


def _first_and_last(text: str) -> str:
    """The first and the last line of a notice whose middle can hold words from a source."""
    lines = text.split("\n")
    return lines[0] if len(lines) < 2 else f"{lines[0]}\n\n{lines[-1]}"


def fit_message(text: str) -> str:
    """At most 4096 UTF-16 units, cut with a marker. A message is never split in two."""
    if len(text.encode("utf-16-le")) // 2 <= MAX_TEXT_UNITS:
        return text
    budget = MAX_TEXT_UNITS - len(TRUNCATION_MARKER)
    kept: list[str] = []
    for char in text:
        units = 2 if ord(char) > 0xFFFF else 1
        if budget < units:
            break
        kept.append(char)
        budget -= units
    return "".join(kept) + TRUNCATION_MARKER


OFFLINE_FIRST_S = 30.0  # the first window after a connection that never opened
OFFLINE_CAP_S = 600.0  # the longest window; each further failure doubles up to this
HOLD_CEILING_S = 1800.0  # a hold with no probe for this long is probed on the next tick


@runtime_checkable
class ChannelProbe(Protocol):
    """An owner channel whose Offline or Stopped hold is lifted by asking it. The supervisor calls
    `probe_if_due` from its own step, in a worker thread; it never sends and spends no attempt."""

    def probe_if_due(self) -> bool: ...


class _Window:
    """A hold that stays until something proves it is over. The window only paces the proof: when
    it has run out a probe is due, a failed probe or poll doubles the next window (up to the cap),
    and only `release` (a probe or a poll that got through) lifts the hold. A window that ends
    alone releases nothing. Not thread safe: the owner channel calls it under its lock."""

    def __init__(self, first_s: float, cap_s: float) -> None:
        self._first = first_s
        self._cap = cap_s
        self.held = False
        self._due = 0.0
        self._last = 0.0
        self._since = 0.0  # when the hold began, or when it was last probed

    def arm(self, now: float) -> None:
        """A failure. The first one holds and starts a window; one after the window ran out (a
        failed probe or poll) doubles it; one inside a window says nothing new and changes
        nothing."""
        if not self.held:
            self.held = True
            self._last = self._first
            self._due = now + self._last
            self._since = now
        elif now >= self._due:
            self._last = min(self._cap, self._last * 2)
            self._due = now + self._last

    def due(self, now: float) -> bool:
        return self.held and now >= self._due

    def overdue(self, now: float, ceiling_s: float) -> bool:
        """Held for the whole ceiling with no probe: the next tick probes, whatever the window."""
        return self.held and now - self._since >= ceiling_s

    def probed(self, now: float) -> None:
        self._since = now

    def release(self) -> None:
        self.held = False
        self._due = 0.0
        self._last = 0.0


class TelegramOwnerChannel:
    """`OwnerChannelAdapter` for the paired Telegram chat. The destination is the binding, not
    the payload: a payload for another target is refused before anything is sent."""

    def __init__(
        self,
        client: TelegramClient,
        binding: TelegramBinding,
        connection_id: ConnectionId,
        clock: Clock,
        *,
        minimal_replies: bool = False,
    ) -> None:
        self._client = client
        self._binding = binding
        self._connection_id = connection_id
        self._clock = clock
        self._minimal = minimal_replies
        # In memory only, shared by the poller thread and the outbox thread.
        self._lock = threading.Lock()
        self._cooldown_until = 0.0  # on `clock.monotonic()`: a wall-clock jump cannot stretch it
        self._blocked = False
        # Offline (a connection that never opened) and Stopped (the token was rejected) hold until
        # a probe (`getMe`) or a poll gets through; the window only paces the probe.
        self._offline = _Window(OFFLINE_FIRST_S, OFFLINE_CAP_S)
        self._stopped = _Window(OFFLINE_FIRST_S, OFFLINE_CAP_S)
        self._retired = False  # the paired chat was replaced: this adapter never sends again
        self._probing = False  # single flight: one probe at a time, never inside `hold_reason`
        self._voice: Voice | None = None
        self.voice_written = 0
        self.voice_fallbacks = 0  # notices sent as code wrote them after every draft failed

    @property
    def connection_id(self) -> str:
        return str(self._connection_id)

    @property
    def minimal_replies(self) -> bool:
        """Whether this chat gets pointers instead of content (`/memory` asks, D11.12)."""
        return self._minimal

    @property
    def chat_id(self) -> str:
        return str(self._binding.chat_id)

    # --- when not to send (D11.3a) ------------------------------------------------------------

    def hold_reason(self) -> str | None:
        """A fixed sentence when no send should be tried now, else None. The outbox asks before
        it claims an attempt (`pa.actions.adapters.SendHold`), so a flood wait or a blocked bot
        costs no attempt and no HTTP call. The text names no chat, account or message."""
        now = self._clock.monotonic()
        with self._lock:
            if self._blocked:
                return HOLD_BLOCKED
            if self._retired or self._stopped.held:
                return HOLD_STOPPED
            if self._cooldown_until > now:
                return HOLD_COOLING
            if self._offline.held:
                return HOLD_OFFLINE
        return None

    def blocked_note(self) -> str | None:
        """The health line for a blocked bot, else None (shown by `pa run` beside the channel)."""
        with self._lock:
            return BLOCKED_NOTE if self._blocked else None

    def owner_is_reachable(self) -> None:
        """The owner wrote in the paired chat, so it is not blocked any more."""
        with self._lock:
            self._blocked = False

    def _note_refusal(self, exc: TelegramApiError) -> None:
        if exc.blocked:
            with self._lock:
                already, self._blocked = self._blocked, True
            if not already:
                _LOG.warning("owner channel: the bot is blocked in the paired chat")
        elif exc.token_rejected:
            with self._lock:
                already = self._stopped.held
                self._stopped.arm(self._clock.monotonic())
            if not already:
                _LOG.warning("owner channel: the bot token was rejected; sending stops")
        elif exc.category is ErrorCategory.RATE_LIMITED:
            # Telegram's own wait, capped: a hint of a day must not silence the channel for a
            # day, and a missing hint gets a short wait.
            seconds = min(float(exc.retry_after or COOLDOWN_DEFAULT_S), float(COOLDOWN_CAP_S))
            with self._lock:
                self._cooldown_until = max(self._cooldown_until, self._clock.monotonic() + seconds)
        elif exc.not_connected or (
            exc.category is ErrorCategory.SOURCE_UNAVAILABLE
            and not exc.maybe_sent
            and not exc.conflict
        ):
            # The request never left, or something other than Telegram answered (a proxy's 404):
            # nothing was processed, and asking again at once only spends attempts.
            with self._lock:
                self._offline.arm(self._clock.monotonic())

    def note_poll_ok(self) -> None:
        """`getUpdates` answered: Telegram can be reached and the token is valid, so Offline and
        Stopped end (a send that was refused with a 401 while polls worked would otherwise stop
        sending for good). A blocked chat is not undone: only the owner writing again does that."""
        with self._lock:
            self._offline.release()
            self._stopped.release()

    def note_poll_refusal(self, exc: TelegramApiError) -> None:
        """What a failed poll says about the channel, in the same typed terms as a failed send."""
        self._note_refusal(exc)

    def retire(self) -> None:
        """Stop for good: the owner was replaced, and this adapter's client still points at the
        old chat. A probe or a good poll must not reopen it; the supervisor builds a new one."""
        with self._lock:
            self._retired = True

    def clear_stopped(self) -> None:
        """The supervisor reopened onto this very adapter (a fixed token read back); a new
        adapter starts without the stop."""
        with self._lock:
            self._stopped.release()

    def probe_due(self) -> bool:
        """Whether a held channel has waited out its window and may be probed. No I/O."""
        now = self._clock.monotonic()
        with self._lock:
            return self._offline.due(now) or self._stopped.due(now)

    def probe_if_due(self) -> bool:
        """Ask Telegram `getMe` once when a held channel's window has run out; True when a probe
        was made (blocking: the supervisor calls it in a worker thread, never on the event loop,
        and `hold_reason` never does). One probe at a time. An answer releases Offline and
        Stopped; a failure doubles the next window; either way no send was claimed and no
        attempt was spent."""
        now = self._clock.monotonic()
        with self._lock:
            waiting = any(
                w.due(now) or w.overdue(now, HOLD_CEILING_S) for w in (self._offline, self._stopped)
            )
            if self._probing or not waiting:
                return False
            self._probing = True
        try:
            try:
                self._client.get_me()
            except TelegramApiError as exc:
                self._note_refusal(exc)
                with self._lock:
                    later = self._clock.monotonic()
                    for window in (self._offline, self._stopped):
                        if window.held:
                            window.arm(later)  # doubles: this window had run out
                            window.probed(later)
            else:
                with self._lock:
                    self._offline.release()
                    self._stopped.release()
        finally:
            with self._lock:
                self._probing = False
        return True

    def set_voice(self, voice: Voice | None) -> None:
        """Have notices said in the model's own words before they are stored (D4.18). `pa run`
        sets it when `PA_VOICE=model`; without it every notice goes out as code wrote it."""
        self._voice = voice

    def voice_for(self, payload: ActionPayload) -> Callable[[], ActionPayload] | None:
        """How to say this notice in the model's words, or None when it goes out as code wrote it
        (no voice, an exempt template, another chat, or a minimised template in minimal mode).

        The gateway calls it before the notice is proposed (`Store.notice_voice`), never after
        the dispatch claim: the rewritten text is what is stored, hashed and sent, so a slow or
        silent model can only delay a proposal, never strand a claimed send. When the model is
        silent or its draft fails the check, the code text is used, counted."""
        voice = self._voice
        template = payload.arguments.get("template")
        text = payload.arguments.get("text")
        if (
            voice is None
            or template in VOICE_EXEMPT
            or payload.capability is not CapabilityId.NOTIFY_OWNER
            or payload.target != self.chat_id
            or not isinstance(text, str)
            or not text
        ):
            return None
        if self._minimal and template in _MINIMISED:
            # `execute` cuts these down to code-only lines; a rewrite of the full text could move
            # the dropped words (a task title) into the part that is kept.
            return None

        def speak() -> ActionPayload:
            spoken, unavailable = voice(
                fit_message(text), template if isinstance(template, str) else "notice"
            )
            if spoken is not None and spoken.strip():
                arguments = {k: v for k, v in payload.arguments.items() if k != "format"}
                # The spans were made for the text code wrote; a rewrite is sent plain.
                arguments["text"] = fit_message(spoken)
                self.voice_written += 1
                return payload.model_copy(update={"arguments": arguments})
            self.voice_fallbacks += 1
            _LOG.warning(
                "owner channel: a notice was sent as code wrote it (%s)",
                "model silent" if unavailable else "no usable draft",
            )
            return payload

        return speak

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        text = payload.arguments.get("text")
        if (
            payload.capability is not CapabilityId.NOTIFY_OWNER
            or payload.target != self.chat_id
            or not isinstance(text, str)
            or not text
        ):
            raise KnownNotSent("the Telegram channel only accepts notices for the paired chat")
        held = self.hold_reason()
        if held is not None:
            # The outbox checks first; this is the backstop for a caller that did not.
            raise KnownNotSent(held)
        outgoing = text
        if self._minimal and payload.arguments.get("template") == REPLY_TEMPLATE:
            outgoing = minimal_reply(text)
        elif self._minimal and payload.arguments.get("template") == PREPARED_TEMPLATE:
            # Kind and status on the first line and the `/why` command on the last; the open
            # questions, options and site between them are dropped (the buttons, where the
            # notice has them, are not part of the text and stay).
            outgoing = _first_and_last(text)
        elif self._minimal and payload.arguments.get("template") in {
            NEW_TASK_TEMPLATE,
            FOLLOW_UP_TEMPLATE,
        }:
            # The second line of a new-task notice (also the briefing's follow-up, which reuses
            # it) is the code-only sentence (headline, due day); the first is the task title,
            # which comes from the source's words, and the source and phone lines are dropped.
            # Cut out of the middle, the line is sent plain (its date span does not survive).
            outgoing = _task_code_line(text, payload.arguments.get("format"))
        elif self._minimal and payload.arguments.get("template") == GROUP_TEMPLATE:
            # The count on the first line is code only; the listed titles are dropped.
            outgoing = text.split("\n", 1)[0]
        outgoing = fit_message(outgoing)
        if not outgoing.strip():
            raise KnownNotSent("the notice has no text to send")
        # Marked only when the code that built this notice said it is an approval request.
        entities = (
            _approval_and_format_entities(text, outgoing, payload.arguments.get("format"))
            if payload.arguments.get("template") == APPROVAL_TEMPLATE
            else _format_entities(text, outgoing, payload.arguments.get("format"))
        )
        try:
            buttons = buttons_of(payload)
        except PaError:
            raise KnownNotSent("the notice buttons are not well formed") from None
        try:
            sent = self._client.send_message(
                self._binding.chat_id, outgoing, entities=entities, buttons=buttons
            )
        except TelegramApiError as exc:
            if not exc.maybe_sent:
                self._note_refusal(exc)
                raise KnownNotSent(
                    f"telegram did not send the message ({exc.category.value})"
                ) from None
            raise  # unknown: the outbox settles it as unknown and never resends
        self.owner_is_reachable()  # a delivered message proves the chat is not blocked
        with self._lock:
            self._offline.release()  # and that Telegram can be reached
        return AdapterAck(
            provider_reference=f"{sent.chat_id}:{sent.message_id}",
            content_hash=effect_content_hash(payload),
            observed_at=self._clock.now(),
            connection_id=self.connection_id,
            chat_id=self.chat_id,
        )

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        """The Bot API cannot list a bot's sent messages, so an unknown outcome stays unknown."""
        return ()


class TypingIndicator:
    """The "typing..." bubble for the paired chat (comparison item 6; OpenClaw
    `sendchataction-401-backoff.ts` for the failure policy).

    `send` is best effort: it never raises, never retries and never carries text. A network
    error, a 5xx or a rate limit is ignored (the next call tries again). After
    `TYPING_MAX_REJECTIONS` answers in a row that Telegram refused (token rejected, bot blocked,
    chat gone) typing stops for the life of the process, because a bot that keeps sending
    actions that are refused gets its token revoked. Safe to call from several threads."""

    def __init__(self, client: TelegramClient, chat_id: int) -> None:
        self._client = client
        self._chat_id = chat_id
        self._lock = threading.Lock()
        self._rejections = 0
        self.sent = 0
        self.failed = 0

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._rejections >= TYPING_MAX_REJECTIONS

    def send(self) -> bool:
        """True when Telegram accepted the action."""
        if self.stopped:
            return False
        try:
            self._client.send_chat_action(self._chat_id)
        except TelegramApiError as exc:
            rejected = exc.category in {
                ErrorCategory.PERMISSION_DENIED,
                ErrorCategory.INVALID_INPUT,
            }
            with self._lock:
                self.failed += 1
                self._rejections = self._rejections + 1 if rejected else 0
                stopped_now = self._rejections == TYPING_MAX_REJECTIONS
            if stopped_now:
                _LOG.warning("typing indicator stopped: telegram keeps refusing it")
            return False
        except Exception:  # best effort by design: nothing here may disturb the caller
            with self._lock:
                self.failed += 1
            return False
        with self._lock:
            self.sent += 1
            self._rejections = 0
        return True


# --- poll loop ---------------------------------------------------------------------------------


@dataclass(slots=True)
class PollStats:
    """Counts since the poller was built; content-free."""

    batches: int = 0
    updates: int = 0
    delivered: int = 0
    taps: int = 0  # taps on a button that were handled (whatever they answered)
    loop_errors: int = 0
    dropped: Counter[DropReason] = field(default_factory=Counter)


_STRANGER_DROPS = frozenset({DropReason.NOT_PRIVATE, DropReason.WRONG_CHAT, DropReason.WRONG_USER})


class TelegramPoller:
    def __init__(
        self,
        *,
        client: TelegramClient,
        binding: TelegramBinding,
        connection_id: ConnectionId,
        loop: OwnerChannelLoop,
        files: TelegramFiles,
        clock: Clock,
        intake: PairingIntake | None = None,
        languages: TransportLanguages | None = None,
    ) -> None:
        self._client = client
        self._binding = binding
        self._connection_id = connection_id
        self._loop = loop
        self._files = files
        self._clock = clock
        self._intake = intake
        # The sender's language per message, in memory only (`transport_language`).
        self.languages = TransportLanguages() if languages is None else languages
        # Callbacks already answered, so a batch read again never answers one twice.
        self._answered: deque[str] = deque(maxlen=MAX_ANSWERED_CALLBACKS)
        self.stats = PollStats()
        # The last results only: a long run must not grow without bound.
        self.results: deque[LoopResult] = deque(maxlen=MAX_KEPT_RESULTS)

    def poll_once(self, timeout_s: int = POLL_TIMEOUT_S) -> int:
        """One long poll and its batch. The offset is written after the batch, so a crash inside
        it replays updates that the router's durable store then refuses."""
        confirmed = self._files.read_offset()
        updates = self._client.get_updates(confirmed + 1 if confirmed else None, timeout_s)
        self.stats.batches += 1
        highest = confirmed
        for update in updates:
            update_id = int(update["update_id"])
            self.stats.updates += 1
            if update_id <= confirmed:
                self.stats.dropped[DropReason.ALREADY_HANDLED] += 1
                continue
            highest = max(highest, update_id)
            try:
                self._handle(update)
            except sqlite3.OperationalError:
                # The database is locked or busy: the message was neither handled nor lost yet.
                # Raised BEFORE the offset is written, so Telegram hands the batch over again
                # (messages already handled in it are refused by the seen-store, never answered
                # twice). Every other failure is contained below.
                raise
            except Exception as exc:  # one update must never stall the channel (any library error)
                # Counted and logged by class (and category) only: an exception message can hold
                # the message text or the request URL, which carries the token. The update is
                # still confirmed below, so a poison update is not fetched again.
                self.stats.loop_errors += 1
                kind = exc.category.value if isinstance(exc, PaError) else type(exc).__name__
                _LOG.warning("owner channel: one update could not be handled (%s)", kind)
        if highest != confirmed:
            self._files.write_offset(highest)
        self._files.write_last_poll(self._clock.now())
        return len(updates)

    def _handle(self, update: Mapping[str, Any]) -> None:
        if "callback_query" in update:
            self._handle_tap(update)
            return
        mapped = map_update(update, self._binding, self._connection_id)
        if isinstance(mapped, DropReason):
            self.stats.dropped[mapped] += 1
            if self._intake is not None and mapped in _STRANGER_DROPS:
                # Another account (or a group) wrote to the bot. Only while the owner has
                # opened the replace window does this record a request; it never reads text.
                self._intake.offer(update)
            return
        self.languages.note(mapped.provider_message_id, message_language_code(update))
        self.results.append(self._loop.process(mapped))
        self.stats.delivered += 1

    def _handle_tap(self, update: Mapping[str, Any]) -> None:
        """A press on a button. Strangers' taps are dropped without an answer or a look at their
        data. The owner's tap is handled by the loop's tap handler, then answered once with its
        fixed symbol, and the keyboard is replaced by what the handler left (none, or the other
        buttons). Both calls are housekeeping: a failure is logged by category, never retried."""
        mapped = map_callback(update, self._binding, self._connection_id)
        if mapped is DropReason.BAD_DATA:
            # The owner pressed something that is not one of our buttons. They are owed an
            # answer to stop the progress indicator; nothing else happens.
            self.stats.dropped[mapped] += 1
            self._answer(_callback_id(update), TapAnswer.NO)
            return
        if isinstance(mapped, DropReason):
            self.stats.dropped[mapped] += 1
            return

        def early(answer: TapAnswer) -> None:
            self._answer(mapped.callback_id, answer)

        try:
            outcome = self._loop.process_tap(mapped, early)
        except sqlite3.OperationalError:
            raise  # busy database: the batch is read again and the tap handled then
        except Exception:
            self._answer(mapped.callback_id, TapAnswer.NO)
            raise
        self.stats.taps += 1
        self._answer(mapped.callback_id, outcome.answer)  # a no-op when `early` already answered
        self._rewrite_keyboard(mapped, outcome.remaining)

    def _answer(self, callback_id: str | None, answer: TapAnswer) -> None:
        """Answer a callback at most once, however many times its update is handled."""
        if callback_id is None or callback_id in self._answered:
            return
        self._answered.append(callback_id)
        try:
            self._client.answer_callback_query(callback_id, answer)
        except TelegramApiError as exc:
            _LOG.warning("owner channel: a tap was not answered (%s)", exc.category.value)

    def _rewrite_keyboard(self, tap: ButtonTap, remaining: Sequence[NoticeButton] | None) -> None:
        if remaining is None:
            return  # nothing was spent: the keyboard stays as it is (no edit, no "not modified")
        message_id = int(tap.provider_message_id.rsplit(":", 1)[1])
        try:
            self._client.set_keyboard(self._binding.chat_id, message_id, remaining)
        except TelegramApiError as exc:
            _LOG.warning("owner channel: a keyboard was not updated (%s)", exc.category.value)

    def run(
        self,
        stop: Callable[[], bool],
        *,
        sleep: Callable[[float], None] = time.sleep,
        timeout_s: int = POLL_TIMEOUT_S,
        after_batch: Callable[[], object] | None = None,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        """Poll until `stop()`. Failures back off here (never in the client); a rejected token
        (HTTP 401 or 404) ends the run. `after_batch` runs after every poll that returned (the
        standalone runner prunes old replay keys there). `jitter` returns a fraction between 0
        and 1 of `BACKOFF_JITTER` to add to a wait, so restarts after one outage do not retry in
        step; it only ever lengthens a wait, never a flood wait Telegram asked for."""
        draw = _JITTER.random if jitter is None else jitter
        delay = 1.0
        while not stop():
            try:
                self.poll_once(timeout_s)
                if after_batch is not None:
                    after_batch()
            except TelegramApiError as exc:
                if exc.category is ErrorCategory.PERMISSION_DENIED and not exc.blocked:
                    _LOG.warning("telegram poller stopped: Telegram rejected the bot token")
                    raise
                if exc.category is ErrorCategory.RATE_LIMITED:
                    wait = min(float(exc.retry_after or 5), MAX_BACKOFF_S)
                else:
                    wait = delay
                    delay = min(delay * 2, MAX_BACKOFF_S)
                sleep(wait * (1.0 + BACKOFF_JITTER * max(0.0, min(1.0, draw()))))
                continue
            except sqlite3.OperationalError:
                # A locked database is retried from the same offset after the normal backoff.
                _LOG.warning("owner channel: the database was busy; the poll is retried")
                sleep(delay * (1.0 + BACKOFF_JITTER * max(0.0, min(1.0, draw()))))
                delay = min(delay * 2, MAX_BACKOFF_S)
                continue
            delay = 1.0


def _callback_id(update: Mapping[str, Any]) -> str | None:
    query = _object(update.get("callback_query"))
    value = query.get("id") if query is not None else None
    return value if isinstance(value, str) and 1 <= len(value) <= MAX_CALLBACK_ID_CHARS else None


class TelegramChannel:
    """The parts `pa run` drives for the owner channel (D3.7): the poller, the owner-channel
    adapter that reminders use and the loop whose receipts the supervisor prunes. It adds no
    behaviour: `prepare` and `poll_once` are the steps `pa telegram run` already performs, split
    so a supervisor can run each one off the event loop and cancel between them."""

    def __init__(
        self,
        *,
        client: TelegramClient,
        binding: TelegramBinding,
        poller: TelegramPoller,
        adapter: TelegramOwnerChannel,
        loop: OwnerChannelLoop,
        typing: TypingIndicator | None = None,
        languages: TransportLanguages | None = None,
        current_binding: Callable[[], TelegramBinding | None] | None = None,
    ) -> None:
        self._client = client
        self._binding = binding
        # The keyring's pairing now; `approve --replace` changes it while `pa run` is up.
        self._current_binding = current_binding
        self.poller = poller
        # The sender's language per message, for the text code writes when the model cannot
        # (D4.17a): `languages.lookup(provider_message_id)`, English when unknown.
        self.languages = poller.languages if languages is None else languages
        self._adapter = adapter
        self._loop = loop
        self.typing = typing
        self._menu_tried = False

    @property
    def adapter(self) -> TelegramOwnerChannel:
        return self._adapter

    def language_of(self, provider_message_id: str) -> str | None:
        """The language the sender's app reported for one message (`pa.ops.runtime.LanguagePort`),
        None when it is unknown, forgotten or the process restarted."""
        return self.languages.lookup(provider_message_id)

    def set_stop(self, stop: Callable[[], bool]) -> None:
        self._loop.set_stop(stop)

    def send_typing(self) -> bool:
        """One "typing..." action to the paired chat, best effort (blocking; see
        `TypingIndicator`). The supervisor repeats it while a question is being answered."""
        return False if self.typing is None else self.typing.send()

    def blocked_note(self) -> str | None:
        """The health line while the owner has blocked the bot, else None (`pa run` shows it
        beside the channel)."""
        return self._adapter.blocked_note()

    def prepare(self) -> BotIdentity:
        """Confirm the token belongs to the paired bot, free `getUpdates` and show the command
        menu (blocking). `pa run` calls this once per start; the menu is tried once per channel
        object even if a failed start calls it again."""
        bot = self._client.get_me()
        if bot.bot_id != self._binding.bot_id:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "the bot behind the token is not the paired bot",
            )
        self._client.delete_webhook()
        self._show_menu_once()
        return bot

    def _show_menu_once(self) -> None:
        """Housekeeping: the menu is a convenience, so a refusal or an outage is logged by
        category and the start goes on. Never retried: a retry loop on a method that keeps
        failing is how a bot gets rate limited."""
        if self._menu_tried:
            return
        self._menu_tried = True
        try:
            self._client.set_owner_commands()
        except PaError as exc:  # every client failure is a TelegramApiError, a PaError
            _LOG.warning("owner channel: the command menu was not set (%s)", exc.category.value)

    def poll_once(self, timeout_s: int) -> int:
        """One long poll and its batch (blocking, so run it in a worker thread). What the poll
        found is told to the adapter, so sends stop spending attempts while Telegram cannot be
        reached and start again as soon as a poll gets through.

        A pairing that is no longer the keyring's stops the channel before any update is read:
        the supervisor's reopen path then builds it again for the new owner."""
        if self._current_binding is not None and self._current_binding() != self._binding:
            self._adapter.retire()
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the paired Telegram owner changed; reopening"
            )
        try:
            handled = self.poller.poll_once(timeout_s)
        except TelegramApiError as exc:
            self._adapter.note_poll_refusal(exc)
            raise
        self._adapter.note_poll_ok()
        return handled

    def poll_counts(self) -> dict[str, int]:
        """What the poller could not handle since it was built, as counts: `errors` (updates
        that raised) and one entry per reason an update was dropped. A replay the router
        already knew (`already_handled`) is not a drop. Never content."""
        stats = self.poller.stats
        counts = {"errors": stats.loop_errors}
        counts.update(
            {
                reason.value: n
                for reason, n in stats.dropped.items()
                if n and reason is not DropReason.ALREADY_HANDLED
            }
        )
        return counts

    def prune_receipts(self, now: datetime) -> int:
        return self._loop.prune_receipts(now)

    def close(self) -> None:
        self._client.close()


def _owner_entity(store: Store, ctx: TrustedContext) -> EntityId:
    from pa.ops.onboarding import find_owner_entity  # local: onboarding imports this module

    found = find_owner_entity(store, ctx)
    return found if found is not None else EntityId("telegram_has_no_owner_entity_yet")


def conversation_services(
    store: Store,
    ctx: TrustedContext,
    clock: Clock,
    connection_id: ConnectionId,
    held: Held | None = None,
    *,
    also_connection_ids: tuple[ConnectionId, ...] = (),
) -> tuple[ConversationLog, OwnerProfile]:
    """The conversation memory for the paired control connection: the log of the owner's
    messages and John's replies, and the owner's profile built from what the owner stated. Both
    come from trusted configuration (the pairing and the owner entity `pa setup` made), never
    from a message."""
    log = ConversationLog(store, clock)
    profile = OwnerProfile(
        store,
        clock,
        log,
        control_connection_id=connection_id,
        owner_entity=_owner_entity(store, ctx),
        held=held,
        also_connection_ids=also_connection_ids,
    )
    return log, profile


def tools_service(
    store: Store,
    env: TelegramEnvironment,
    web_search: Callable[[], str | None] | None,
    registry: Callable[[], SourceRegistry | None] | None,
) -> ToolsService:
    """The one Tools service of this channel: the loop issues disconnect codes in it and the tap
    handler redeems them. Telegram is paired by definition. `web_search` (the state word the
    process computes from its settings and the keyring) and `registry` (the process's source
    registry, for `/sources test`) come from the caller that owns them; without them the web
    search row says it is off and a test says the source cannot be read from here."""
    from pa.connectors.neonize_bridge import whatsapp_dir  # lazy: keeps the bridge off import

    return ToolsService(
        store,
        env.clock,
        mode=env.mode.value,
        actions=SourceActions(
            store,
            env.clock,
            secrets=env.secret_store(),
            whatsapp_folder=whatsapp_dir(env.data_dir),
        ),
        registry=registry or (lambda: None),
        web_search=web_search or (lambda: None),
        data_dir=env.data_dir,
    )


def build_telegram_channel(
    store: Store,
    *,
    client: TelegramClient,
    binding: TelegramBinding,
    owner: OwnerId,
    env: TelegramEnvironment,
    minimal_replies: bool,
    ask_per_hour: int | None = None,
    sites: SitesService | None = None,
    effects: Mapping[CapabilityId, EffectAdapter] | None = None,
    web_search: Callable[[], str | None] | None = None,
    registry: Callable[[], SourceRegistry | None] | None = None,
    skill_undos: SkillUndos | None = None,
    tools: ToolsService | None = None,
    held: Held | None = None,
    workflows: WorkflowCommands | None = None,
) -> TelegramChannel:
    """Wire the router, handler, adapter, loop and poller for an existing store. The paired
    Telegram connection must be active.

    `ask_per_hour` switches on conversation (D4.11): free text from the owner is stored as a
    question for `pa run` to answer, `/new` and `/forget chat` work, and a typing action is sent
    when a question is accepted. It is the per-hour cap on such questions. None (the standalone
    `pa telegram run`, which has no model) leaves plain words answered with the help text.

    `sites` is the process's one trusted-sites service (D5.7): its pending confirmation codes
    live in it, so the plain-language `add_site` action must hold the same instance. Without one
    the loop makes a service of its own, which is right for a process that has no such action.

    `effects` are the process's effect adapters by capability (the calendar writer). A tap on a
    confirmation button dispatches the confirmed change through them and tells the owner the
    result; without them a confirm tap changes nothing, and the buttons of reminders and
    new-task notices (done, later, why) still work."""
    connection_id = telegram_connection_id(binding.bot_id)
    ctx = issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, env.mode)
    connection = store.connections.get_connection(ctx, connection_id)
    if connection is None or connection.state is not ConnectionState.ACTIVE:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "the Telegram connection is missing or not active; run john telegram pair",
        )
    config = OwnerChannelConfig(
        owner_id=owner,
        owner_handle=str(binding.user_id),
        control_chat_id=str(binding.chat_id),
        control_connection_id=connection_id,
        channel=TrustedChannel.OWNER_CHAT,
    )
    adapter = TelegramOwnerChannel(
        client, binding, connection_id, env.clock, minimal_replies=minimal_replies
    )
    router = OwnerRouter(
        config,
        # A new owner message (not a redelivery) ends a blocked-bot hold, before its reply.
        ReachableSeenMessages(
            DurableSeenMessages(store, owner, env.clock), adapter.owner_is_reachable
        ),
        env.clock,
        sent=StoredSentMessages(store, owner),
    )
    handler = OwnerCommandHandler(
        ApprovalService(store),
        OwnerCommandServices(
            store=store,
            feedback=FeedbackService(store, env.clock),
            channel=config,
            # The owner entity `pa setup` made. Without one (setup was never run) /correct
            # fails loudly instead of writing a fact about an invented subject.
            owner_entity=_owner_entity(store, ctx),
        ),
    )
    conversation: ConversationLog | None = None
    profile: OwnerProfile | None = None
    typing: TypingIndicator | None = None
    if ask_per_hour is not None:
        conversation, profile = conversation_services(
            store,
            ctx,
            env.clock,
            connection_id,
            held=held,
            also_connection_ids=(LOCAL_OWNER_CONNECTION_ID,),
        )
        typing = TypingIndicator(client, binding.chat_id)
    languages = TransportLanguages()
    # `john run` passes the process-level service, so a pending disconnect outlives a channel
    # reopen (H1b D12); the standalone runner has none and builds its own, as before.
    tools = tools if tools is not None else tools_service(store, env, web_search, registry)
    taps = ButtonTapHandler(
        ctx=ctx,
        store=store,
        config=config,
        handler=handler,
        adapter=adapter,
        clock=env.clock,
        effects=effects,
        tools=tools,
        skills=skill_undos,
    )
    loop = OwnerChannelLoop(
        ctx=ctx,
        store=store,
        config=config,
        router=router,
        handler=handler,
        adapter=adapter,
        clock=env.clock,
        conversation=conversation,
        profile=profile,
        typing=None if typing is None else typing.send,
        ask_per_hour=DEFAULT_ASK_PER_HOUR if ask_per_hour is None else ask_per_hour,
        sites=sites,
        taps=taps,
        language_of=languages.lookup,
        tools=tools,
        held=held,
        workflows=workflows,
    )
    files = TelegramFiles(env.data_dir, binding.bot_id)
    poller = TelegramPoller(
        client=client,
        binding=binding,
        connection_id=connection_id,
        loop=loop,
        files=files,
        clock=env.clock,
        intake=build_pairing_intake(files, env.clock, client, env.secret_store()),
        languages=languages,
    )
    return TelegramChannel(
        client=client,
        binding=binding,
        poller=poller,
        adapter=adapter,
        loop=loop,
        typing=typing,
        languages=languages,
        current_binding=lambda: load_binding(env.secret_store()),
    )


# --- settings and command line -----------------------------------------------------------------


class TelegramSettings(BaseSettings):
    """`PA_TELEGRAM_MINIMAL_REPLIES`, read from the environment and from `.env` exactly as
    `pa.ops.config.Settings` is (docs/setup.md tells the owner to put it there)."""

    model_config = SettingsConfigDict(
        env_prefix="PA_", env_file=".env", env_file_encoding="utf-8-sig", extra="ignore"
    )

    telegram_minimal_replies: bool = False

    def __init__(self, **values: Any) -> None:
        # The data directory's `.env` as well as the current folder's, as the CLI reads them, so
        # the setting does not turn off when `john` runs from another folder.
        values.setdefault("_env_file", env_search_paths())
        super().__init__(**values)


@dataclass(slots=True)
class TelegramEnvironment:
    """Everything a command touches that a test replaces."""

    data_dir: Path
    mode: RuntimeMode = RuntimeMode.FIXTURE
    secrets: SecretStore | None = None
    transport: httpx.BaseTransport | None = None
    clock: Clock = field(default_factory=SystemClock)
    read_token: Callable[[str], str] = getpass.getpass
    sleep: Callable[[float], None] = time.sleep
    minimal_replies: bool | None = None
    default_owner: str | None = None  # PA_RUN_OWNER: what `--owner` defaults to
    # The next action of a section that comes before Telegram (settings, instance) when it is not
    # done, else None. `pa onboard` supplies it so `pa telegram status` and `pa onboard` agree.
    earlier_next: Callable[[], str | None] | None = None

    def secret_store(self) -> SecretStore:
        if self.secrets is None:
            self.secrets = open_windows_secret_store()
        return self.secrets


def add_telegram_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    telegram = commands.add_parser(
        "telegram", help="the Telegram control channel: pair, check, run"
    )
    sub = telegram.add_subparsers(dest="telegram_command", required=True)
    sub.add_parser("import-token", help="read the bot token (hidden input) into the keyring")
    pair = sub.add_parser("pair", help="bind your Telegram account with a one-time code")
    run = sub.add_parser("run", help="long-poll the bot and answer control-chat commands")
    for parser in (pair, run):
        parser.add_argument(
            "--db", type=Path, help="SQLite file (default: the database for the current mode)"
        )
        parser.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
    pair.add_argument("--replace", action="store_true", help="replace an existing pairing")
    status = sub.add_parser("status", help="token, bot, webhook, pairing, next step")
    status.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR)")


def run_telegram_command(
    args: argparse.Namespace, emit: Callable[[str], None], env: TelegramEnvironment
) -> int:
    """`pa telegram import-token|pair|run|status`. Prints a bot username, counts and masked IDs;
    never the token, a chat ID in full, a URL or message text."""
    try:
        try:
            ensure_outside_repository(env.data_dir)
        except PaError:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "the data directory is inside a git working tree; set PA_DATA_DIR to a folder "
                "outside the repository",
            ) from None
        match args.telegram_command:
            case "import-token":
                return _import_token(emit, env)
            case "pair":
                return _pair(args, emit, env)
            case "run":
                return _run(args, emit, env)
            case _:
                return _status(args, emit, env)
    except PaError as exc:
        emit(str(exc))
        return 1


def _import_token(emit: Callable[[str], None], env: TelegramEnvironment) -> int:
    token = env.read_token("Telegram bot token (input hidden): ").strip()
    if not TOKEN_SHAPE.fullmatch(token):
        raise PaError(ErrorCategory.INVALID_INPUT, "that is not a Telegram bot token")
    store = env.secret_store()
    client = TelegramClient(token, transport=env.transport)
    try:
        bot = client.get_me()
    finally:
        client.close()
    store.set(TOKEN_KEY, token)
    TelegramFiles(env.data_dir).write_bot_username(bot.username)
    emit(f"stored the token for @{bot.username} in the keyring")
    return 0


def _client_from_keyring(
    env: TelegramEnvironment, *, owner_chat_id: int | None = None
) -> TelegramClient:
    token = env.secret_store().get(TOKEN_KEY)
    if not token:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "no bot token is stored; run john telegram import-token",
        )
    return TelegramClient(token, transport=env.transport, owner_chat_id=owner_chat_id)


def minimal_replies_setting(env: TelegramEnvironment) -> bool:
    """`PA_TELEGRAM_MINIMAL_REPLIES`, unless the environment object fixes it."""
    if env.minimal_replies is not None:
        return env.minimal_replies
    return TelegramSettings().telegram_minimal_replies


def open_telegram_channel(
    store: Store,
    env: TelegramEnvironment,
    owner: OwnerId,
    *,
    ask_per_hour: int | None = None,
    sites: SitesService | None = None,
    effects: Mapping[CapabilityId, EffectAdapter] | None = None,
    web_search: Callable[[], str | None] | None = None,
    registry: Callable[[], SourceRegistry | None] | None = None,
    skill_undos: SkillUndos | None = None,
    tools: ToolsService | None = None,
    held: Held | None = None,
    workflows: WorkflowCommands | None = None,
) -> TelegramChannel | None:
    """The owner channel for `pa run`: None when the keyring holds no pairing (the CLI stays the
    channel), otherwise the poller and adapter for the paired bot. Nothing is sent or polled
    here; `TelegramChannel.prepare` makes the first request. `ask_per_hour` turns conversation
    on (see `build_telegram_channel`); `pa run` passes it, the standalone runner does not."""
    secrets_store = env.secret_store()
    binding = load_binding(secrets_store)
    if binding is None:
        return None
    client = _client_from_keyring(env, owner_chat_id=binding.chat_id)
    try:
        if client.bot_id != binding.bot_id:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the pairing belongs to another bot; pair again"
            )
        return build_telegram_channel(
            store,
            client=client,
            binding=binding,
            owner=owner,
            env=env,
            minimal_replies=minimal_replies_setting(env),
            ask_per_hour=ask_per_hour,
            sites=sites,
            effects=effects,
            web_search=web_search,
            registry=registry,
            skill_undos=skill_undos,
            tools=tools,
            held=held,
            workflows=workflows,
        )
    except BaseException:
        client.close()
        raise


def pair_owner(
    client: TelegramClient,
    session: PairingSession,
    files: TelegramFiles,
    *,
    clock: Clock,
    on_wait: Callable[[int], None] | None = None,
    on_outcome: Callable[[PairOutcome], None] | None = None,
    retry_command: str = owner_command("telegram", "pair"),
) -> tuple[int, int]:
    """Long-poll until the right `/pair` (or `/start`) arrives, the code expires or its attempts
    are used. Updates seen meanwhile are confirmed, so old chat history is never replayed as
    commands. `on_wait` gets the seconds left before each poll and `on_outcome` what became of
    each update: a guided setup shows a countdown and a plain-language hint from them. They
    carry no message text and cannot change the verdict.

    Telegram keeps undelivered updates for up to 24 hours, and a stranger may have written to the
    bot before this session existed. An update dated before the session started (less a small
    clock skew) is confirmed but never offered, so it cannot use up the five attempts. The code
    did not exist then, so no message from before can have carried it."""
    confirmed = files.read_offset()
    cutoff = int(session.started_at.timestamp()) - PAIR_CLOCK_SKEW_S
    while not session.finished:
        remaining = max(1, math.ceil((session.expires_at - clock.now()).total_seconds()))
        if on_wait is not None:
            on_wait(remaining)
        updates = client.get_updates(
            confirmed + 1 if confirmed else None, min(PAIR_POLL_TIMEOUT_S, remaining)
        )
        for update in updates:
            update_id = int(update["update_id"])
            if update_id <= confirmed:
                continue
            confirmed = update_id
            if not _sent_since(update, cutoff):
                continue
            outcome = session.offer(update)
            if on_outcome is not None:
                on_outcome(outcome)
            if session.paired is not None:
                break
        if updates:
            files.write_offset(confirmed)
        if session.paired is not None:
            return session.paired
    refused = sum(
        n for outcome, n in session.counts.items() if outcome not in {PairOutcome.IGNORED}
    )
    if session.attempts >= PAIR_MAX_ATTEMPTS:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"pairing failed: all {PAIR_MAX_ATTEMPTS} attempts were used ({refused} messages "
            f"refused); run {retry_command} again",
        )
    raise PaError(
        ErrorCategory.APPROVAL_EXPIRED, f"pairing code expired; run {retry_command} again"
    )


def _sent_since(update: Mapping[str, Any], cutoff: int) -> bool:
    """Is the message dated at or after `cutoff` (Unix seconds)? A missing or odd date is not."""
    message = _object(update.get("message") or update.get("edited_message"))
    date = message.get("date") if message is not None else None
    return _is_int(date) and date >= cutoff


def _resolve_db_and_owner(
    args: argparse.Namespace, env: TelegramEnvironment
) -> tuple[Path, OwnerId]:
    """`--db` and `--owner`, defaulting to the current mode's database and `PA_RUN_OWNER`. A
    missing database says which mode it looked in and where, because a fixture-mode `pa setup`
    and a personal-mode `pair` look in different folders."""
    owner_text = getattr(args, "owner", None) or env.default_owner
    if not owner_text:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "no owner: set PA_RUN_OWNER in .env or pass --owner"
        )
    db: Path = getattr(args, "db", None) or telegram_db_path(env)
    if not db.is_file():
        mode = env.mode.value
        other_mode = (
            RuntimeMode.PERSONAL if env.mode is RuntimeMode.FIXTURE else RuntimeMode.FIXTURE
        )
        other = telegram_db_path(TelegramEnvironment(data_dir=env.data_dir, mode=other_mode))
        hint = (
            f"; a database exists at {other} ({other_mode.value} mode): set "
            f"PA_MODE={other_mode.value} in .env to use it"
            if other.is_file()
            else ""
        )
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"no database at {db} (mode: {mode}); nothing was created. Run john onboard, "
            f"or john setup --owner {owner_text}{hint}",
        )
    return db, OwnerId(owner_text)


def _pair(args: argparse.Namespace, emit: Callable[[str], None], env: TelegramEnvironment) -> int:
    db, owner = _resolve_db_and_owner(args, env)
    secrets_store = env.secret_store()
    try:
        existing = load_binding(secrets_store)
    except PaError:
        if not args.replace:
            raise
        existing = None  # an unreadable binding is exactly what --replace is for
    if existing is not None and not args.replace:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "already paired; pass --replace to pair another account"
        )
    client = _client_from_keyring(env)
    try:
        bot = client.get_me()
        # Keyed by the bot: another bot's stored offset reads as 0 and is overwritten here.
        files = TelegramFiles(env.data_dir, bot.bot_id)
        client.delete_webhook()
        session = PairingSession(env.clock)
        emit(f"pairing code: {session.code}")
        emit(
            f"in a private chat with @{bot.username}, send exactly: /pair {session.code}  "
            "(valid 5 minutes, 5 attempts)"
        )
        user_id, chat_id = pair_owner(client, session, files, clock=env.clock)
    finally:
        client.close()
    binding = TelegramBinding(user_id=user_id, chat_id=chat_id, bot_id=bot.bot_id)
    connection_id = register_telegram_connection(db, owner, env.mode, bot.bot_id, env.clock)
    secrets_store.set(BINDING_KEY, binding.to_json())
    files.write_bot_username(bot.username)
    emit(f"paired {binding.masked()} with @{bot.username}; connection {connection_id}")
    return 0


def _run(args: argparse.Namespace, emit: Callable[[str], None], env: TelegramEnvironment) -> int:
    secrets_store = env.secret_store()
    binding = load_binding(secrets_store)
    if binding is None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "not paired; run john telegram pair")
    db, owner = _resolve_db_and_owner(args, env)
    client = _client_from_keyring(env, owner_chat_id=binding.chat_id)
    if client.bot_id != binding.bot_id:
        client.close()
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "the pairing belongs to another bot; pair again"
        )
    minimal = (
        env.minimal_replies
        if env.minimal_replies is not None
        else TelegramSettings().telegram_minimal_replies
    )
    try:
        with open_store(db) as store:
            channel = build_telegram_channel(
                store,
                client=client,
                binding=binding,
                owner=owner,
                env=env,
                minimal_replies=minimal,
            )
            bot = channel.prepare()
            emit(f"polling as @{bot.username}; Ctrl-C stops")
            # No supervisor prunes here, so this runner does: at start and after every batch.
            channel.prune_receipts(env.clock.now())
            try:
                channel.poller.run(
                    lambda: False,
                    sleep=env.sleep,
                    after_batch=lambda: channel.prune_receipts(env.clock.now()),
                )
            except KeyboardInterrupt:
                emit("stopped")
            stats = channel.poller.stats
            emit(
                f"updates {stats.updates}, handled {stats.delivered}, errors {stats.loop_errors}, "
                f"dropped {sum(stats.dropped.values())}"
            )
    finally:
        client.close()
    return 0


def _status(args: argparse.Namespace, emit: Callable[[str], None], env: TelegramEnvironment) -> int:
    """Token, bot, webhook, pairing, control connection, setup message and last poll, then the
    one next action for the first piece that is missing. No secret is printed."""
    db = getattr(args, "db", None) or telegram_db_path(env)
    pieces = telegram_pieces(env, db, probe=True)
    for piece in pieces:
        emit(f"{piece.name}: {piece.detail}")
    files = TelegramFiles(env.data_dir, _paired_bot_id(env))
    emit(f"last poll: {_poll_stamp(files.read_last_poll())}")
    emit(f"offset: {files.read_offset()}")
    earlier = env.earlier_next() if env.earlier_next is not None else None
    missing = next((p for p in pieces if not p.ok and p.next_action), None)
    emit(f"next: {earlier or (missing.next_action if missing else owner_command('run'))}")
    return 0


def _poll_stamp(value: str | None) -> str:
    """The stored last-poll time as Brussels wall time with its zone (CET or CEST tells the two
    02:30s of 25 October apart), "never" when there is none and "unknown" when the file holds
    anything else. Adapted from Hermes `timestamp_or`: a bad value is a default, not a crash."""
    if value is None:
        return "never"
    try:
        stamp = datetime.fromisoformat(value)
        if not 1970 <= stamp.year <= 2200:  # range-check before any zone arithmetic
            return "unknown"
        return local_time(stamp)
    except (ValueError, OverflowError):
        return "unknown"


def _paired_bot_id(env: TelegramEnvironment) -> int | None:
    try:
        binding = load_binding(env.secret_store())
    except PaError:
        return None
    return binding.bot_id if binding is not None else None


# --- what is set up, and what to do next (shared by `pa telegram status` and `pa onboard`) -----

ONBOARD_TELEGRAM = owner_command("onboard", "telegram")
ONBOARD_INSTANCE = owner_command("onboard", "instance")
SETUP_TEMPLATE = "setup_check"
SETUP_TEXT = "Setup complete; try /status"
DB_FILE_NAME = "pa.db"


@dataclass(frozen=True, slots=True)
class TelegramPiece:
    """One thing the control channel needs. `next_action` is the single command that fixes it
    (None when it is fine or when another piece's action comes first)."""

    name: str
    ok: bool
    detail: str
    next_action: str | None = None


def telegram_db_path(env: TelegramEnvironment) -> Path:
    """Where `pa setup` puts the database for this mode (the same rule as `database_path`)."""
    base = env.data_dir / "fixture" if env.mode is RuntimeMode.FIXTURE else env.data_dir
    return base / DB_FILE_NAME


def setup_intent_key(binding: TelegramBinding) -> str:
    """One setup message per paired chat, however often the guided setup runs."""
    return f"onboard:setup:{telegram_connection_id(binding.bot_id)}:{binding.chat_id}"


def _read_only(db: Path) -> sqlite3.Connection | None:
    if not db.is_file():
        return None
    try:
        return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None


def connection_state(db: Path, connection_id: ConnectionId) -> str | None:
    """The state of the Telegram connection row, read without taking the instance lock; None
    when there is no database or no row."""
    conn = _read_only(db)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT state FROM connections WHERE connection_id = ? AND provider = 'telegram'",
            (connection_id,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return None if row is None else str(row[0])


def setup_message_state(db: Path, binding: TelegramBinding) -> str | None:
    """The state of the setup message sent to the paired chat (None when never proposed)."""
    conn = _read_only(db)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT state FROM actions WHERE capability = 'notify_owner'"
            " AND instr(payload_json, ?) > 0 AND instr(payload_json, ?) > 0"
            " ORDER BY created_at DESC LIMIT 1",
            (f'"template":"{SETUP_TEMPLATE}"', f'"target":"{binding.chat_id}"'),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return None if row is None else str(row[0])


def telegram_pieces(env: TelegramEnvironment, db: Path, *, probe: bool) -> list[TelegramPiece]:
    """The pieces of a working control channel. `probe=False` reads only the keyring, the
    non-secret files and the database (no network). `probe=True` also asks Telegram whether the
    bot answers (`getMe`) and whether a webhook blocks `getUpdates`, using the allowed methods
    only."""
    secrets_store = env.secret_store()
    token = secrets_store.get(TOKEN_KEY)
    try:
        binding = load_binding(secrets_store)
        binding_error = False
    except PaError:
        binding, binding_error = None, True
    files = TelegramFiles(env.data_dir, binding.bot_id if binding is not None else None)
    username = files.read_bot_username()
    name = f"@{username}" if username else "unknown"
    token_bot_id = int(token.split(":", 1)[0]) if token and TOKEN_SHAPE.fullmatch(token) else None

    pieces: list[TelegramPiece] = []
    if not token:
        pieces.append(TelegramPiece("token", False, "absent", ONBOARD_TELEGRAM))
    elif token_bot_id is None:
        pieces.append(
            TelegramPiece("token", False, "stored value is not a bot token", ONBOARD_TELEGRAM)
        )
    else:
        pieces.append(TelegramPiece("token", True, "present"))
    if probe:
        pieces.append(_probe_bot(env, token, token_bot_id, name))
        pieces.append(_probe_webhook(env, token, token_bot_id, db))

    if binding_error:
        pieces.append(
            TelegramPiece(
                "binding", False, "unreadable; pair again with --replace", ONBOARD_TELEGRAM
            )
        )
    elif binding is None:
        pieces.append(TelegramPiece("binding", False, "absent", ONBOARD_TELEGRAM))
    elif token_bot_id is not None and token_bot_id != binding.bot_id:
        pieces.append(
            TelegramPiece(
                "binding", False, "belongs to another bot than the stored token", ONBOARD_TELEGRAM
            )
        )
    else:
        pieces.append(TelegramPiece("binding", True, binding.masked()))

    if not db.is_file():
        pieces.append(TelegramPiece("connection", False, "no database yet", ONBOARD_INSTANCE))
        pieces.append(TelegramPiece("setup message", False, "not sent", ONBOARD_INSTANCE))
        return pieces
    state = (
        connection_state(db, telegram_connection_id(binding.bot_id))
        if binding is not None
        else None
    )
    if state == "active":
        pieces.append(TelegramPiece("connection", True, "registered"))
    else:
        detail = "not registered" if state is None else f"registered but {state}"
        pieces.append(TelegramPiece("connection", False, detail, ONBOARD_TELEGRAM))
    sent = setup_message_state(db, binding) if binding is not None else None
    if sent in {"confirmed", "unknown"}:
        pieces.append(TelegramPiece("setup message", True, "sent" if sent == "confirmed" else sent))
    else:
        pieces.append(TelegramPiece("setup message", False, "not sent", ONBOARD_TELEGRAM))
    return pieces


def _probe_bot(
    env: TelegramEnvironment, token: str | None, token_bot_id: int | None, name: str
) -> TelegramPiece:
    if not token or token_bot_id is None:
        return TelegramPiece("bot", False, name)
    client = TelegramClient(token, transport=env.transport)
    try:
        bot = client.get_me()
    except TelegramApiError as exc:
        if exc.category is ErrorCategory.PERMISSION_DENIED:
            return TelegramPiece(
                "bot",
                False,
                f"{name} (Telegram rejected the token: revoked or replaced)",
                ONBOARD_TELEGRAM,
            )
        return TelegramPiece("bot", False, f"{name} (no answer: {exc.category.value}; try again)")
    finally:
        client.close()
    return TelegramPiece("bot", True, f"@{bot.username} (answers)")


def _probe_webhook(
    env: TelegramEnvironment, token: str | None, token_bot_id: int | None, db: Path
) -> TelegramPiece:
    from pa.ops.run_status import lock_is_held  # local: keeps the import graph shallow

    if not token or token_bot_id is None:
        return TelegramPiece("webhook", False, "not checked (no usable token)")
    if lock_is_held(db):
        return TelegramPiece("webhook", True, "not checked while john run is polling")
    client = TelegramClient(token, transport=env.transport)
    try:
        client.get_updates(None, 0)  # no offset: nothing is confirmed, nothing is lost
    except TelegramApiError as exc:
        if exc.conflict:
            return TelegramPiece(
                "webhook",
                False,
                "a webhook is set, or another program polls this bot",
                ONBOARD_TELEGRAM,
            )
        return TelegramPiece("webhook", False, f"not checked ({exc.category.value})")
    finally:
        client.close()
    return TelegramPiece("webhook", True, "none set")
