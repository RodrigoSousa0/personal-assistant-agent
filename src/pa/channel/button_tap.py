"""A tap on an inline button, as the transport hands it to the owner channel (D4.17a, AD-30).

A tap is not a message. It carries no text the owner typed: `token_id` is the opaque
`callback_data` that code put on the button, and what a tap means is looked up from the stored
notice (`ActionService.find_by_button`), never read from the token. So `ButtonTap` is its own
type and never an `InboundMessage`: nothing that routes, quotes or stores owner text can ever
see one.

`TapAnswer` is the whole vocabulary of `answerCallbackQuery`. The toast is fixed and
language-neutral (a symbol, no words), so no person, model or source text reaches it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pa.actions.notice_buttons import NoticeButton
from pa.core.ids import ConnectionId


class TapAnswer(StrEnum):
    """The only texts `answerCallbackQuery` is ever sent."""

    OK = "✓"  # the tap was applied
    WORKING = "…"  # the tap was accepted and the work is under way; the result follows
    NO = "✗"  # nothing changed: unknown, expired, reused, stale or refused
    UNKNOWN = "?"  # the effect was sent but its outcome is not known


@dataclass(frozen=True, slots=True)
class ButtonTap:
    """One press of a button in the paired private chat, from the paired owner.

    The transport builds it only after it has checked the sender, the chat and the chat type
    (`pa.channel.telegram.map_callback`); the fields below are what remained after that.
    `provider_message_id` names the notice the button sits on, in the same `chat:message` form
    that `sent_messages` stores."""

    connection_id: ConnectionId
    chat_id: str
    sender_handle: str
    provider_message_id: str
    callback_id: str
    token_id: str
    # The tapping user's language as the app reports it (`primary_language`), or None. The
    # answer to a tap is worded in it, English when unknown (AD-30 section 11.7).
    language: str | None = None


@dataclass(frozen=True, slots=True)
class TapOutcome:
    """What the transport does after a tap: the one fixed answer, and the keyboard that remains.

    `remaining` is the buttons left on the notice: empty removes the keyboard, a shorter list
    keeps the others (a `why` tap leaves `done` and `later` usable), and None leaves the keyboard
    exactly as it is (nothing was spent, so there is nothing to edit)."""

    answer: TapAnswer
    remaining: tuple[NoticeButton, ...] | None = ()


class TapHandler(Protocol):
    """What the owner-channel loop calls for a tap (`pa.channel.tap_handler.ButtonTapHandler`)."""

    def handle(
        self, tap: ButtonTap, early: Callable[[TapAnswer], None] | None = None
    ) -> TapOutcome:
        """Run the tap. `early`, when given, answers the callback at once: a slow step (a
        calendar dispatch) calls it first, so the callback never times out, and the answer is
        then not sent again."""
        ...
