"""The owner-channel loop: one inbound control-chat message in, at most one reply out (AD-27 #2).

`OwnerChannelLoop.process` is channel independent. Whatever feeds it (the WhatsApp bridge later,
a fake source now) hands over an `InboundMessage`; the loop routes it with `OwnerRouter`, runs a
command with `OwnerCommandHandler` and sends the reply through the ordinary effects path: a
`notify_owner` action to the configured control chat, proposed, dispatched by the `Outbox` and
receipted, never a direct provider call.

Rules the loop keeps:

- The reply's intent key is built from the message's own transport IDs, so the same message
  delivered again finds the same intent and never sends a second reply.
- A refusal gets fixed text chosen by its category. It never echoes the owner's message, so
  nothing typed in the control chat comes back verbatim.
- A command reply is built by the handler from stored records. `/tasks` and `/why` carry titles
  and next actions that derive from source text; the handler cleans and bounds them. Every reply
  starts with a fixed prefix of its own ("Status", "Open tasks", "Obligation", "Approved", ...)
  and none begins with "/", so a reply can never fullmatch the command grammar even if it comes
  back as an echo whose provider ID was not recorded.
- A control-chat message from the owner's handle sent before the receipt retention is not routed
  at all: its replay key may already be pruned, so a re-delivered old `/pause` (history sync
  after re-pairing) must not run again. It gets the fixed permission-denied text.
- Replies are capped per window. A command beyond the cap still runs, because the owner asked
  for it; only its reply is skipped and counted, so no feedback loop can form.
- The assistant's own echoes and ordinary source content get no reply and no work.
- Keys in `owner_command_receipts` older than the retention are pruned by `prune_receipts`, which
  the `pa run` supervisor calls once per period (D3.14). `process` never prunes: a prune is a
  write transaction, and one per message would put it on every command's latency path. The keys
  hold transport IDs only, and the stale-owner rule below keeps a pruned key from being replayed.

A crash between running a command and sending its reply leaves the command done and unanswered;
the replayed message is refused as already handled and answered with that fixed text.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pa.actions.adapters import OwnerChannelAdapter
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.commands import OwnerCommandHandler
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_router import (
    AssistantEcho,
    HelpRequest,
    OwnerChannelConfig,
    OwnerRouter,
    SourceContent,
    StoredSentMessages,
)
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store

RECEIPT_RETENTION = timedelta(days=30)
REPLY_WINDOW = timedelta(minutes=1)
MAX_REPLIES_PER_WINDOW = 10
MAX_REPLY_CHARS = 1500
REPLY_TEMPLATE = "owner_reply"

# Fixed refusal text per category. None of it depends on the message.
REFUSAL_TEXT: dict[ErrorCategory, str] = {
    ErrorCategory.AMBIGUOUS: (
        "That does not approve anything. To approve, send /approve with the action ID, payload "
        "hash and nonce from the approval request."
    ),
    ErrorCategory.INVALID_INPUT: (
        "I did not understand that. Commands: /status, /tasks, /why, /correct, /pause, /resume, "
        "/accept, /dismiss, /deny, /approve, /help."
    ),
    ErrorCategory.PERMISSION_DENIED: (
        "That message cannot be used as a command. It may be a repeat, forwarded, quoted, "
        "edited, or not matching the request."
    ),
}
# The answer to `/help` and to plain text that is not a command (a first "hello"). Fixed: nothing
# the owner typed is echoed, and it does not start with "/", so it can never read as a command.
HELP_TEXT = (
    "Hi, I'm John AI. I read your selected sources and keep your tasks. Try: /status (how things "
    "are), /tasks (open and proposed tasks), /why <id> (the evidence), /accept <id> or "
    "/dismiss <id> (proposed tasks), /help (this list)."
)
DEFAULT_REFUSAL_TEXT = (
    "That command could not be completed. Send /status to see where things stand."
)


class LoopOutcome(StrEnum):
    REPLIED = "replied"  # a command or refusal got its reply, confirmed by the provider
    IGNORED = "ignored"  # source content or the assistant's own echo: no reply, no work
    DUPLICATE = "duplicate"  # this message already has its reply; nothing was sent again
    SKIPPED_RATE_LIMITED = "skipped_rate_limited"  # the cap was reached; no reply was sent
    REPLY_NOT_CONFIRMED = "reply_not_confirmed"  # proposed, but the send was refused or unknown


@dataclass(frozen=True, slots=True)
class LoopResult:
    outcome: LoopOutcome
    action_id: ActionId | None = None
    # True when the message was a refusal (or the command was refused) rather than a command.
    refused: bool = False


@dataclass(slots=True)
class LoopStats:
    """Counts since the loop was built; content-free."""

    replied: int = 0
    ignored: int = 0
    duplicates: int = 0
    skipped_rate_limited: int = 0
    not_confirmed: int = 0
    pruned_receipts: int = 0


class OwnerChannelLoop:
    def __init__(
        self,
        *,
        ctx: TrustedContext,
        store: Store,
        config: OwnerChannelConfig,
        router: OwnerRouter,
        handler: OwnerCommandHandler,
        adapter: OwnerChannelAdapter,
        clock: Clock,
        max_replies: int = MAX_REPLIES_PER_WINDOW,
        window: timedelta = REPLY_WINDOW,
    ) -> None:
        if ctx.owner_id != config.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the context is for another owner")
        if adapter.chat_id != config.control_chat_id or (
            adapter.connection_id != config.control_connection_id
        ):
            # The reply target is trusted configuration; an adapter for another chat would send
            # owner notices somewhere the router never treats as the control chat.
            raise PaError(
                ErrorCategory.INVALID_INPUT, "the adapter is not the configured control chat"
            )
        if max_replies < 1 or window <= timedelta(0):
            raise PaError(ErrorCategory.INVALID_INPUT, "the reply cap must be positive")
        self._ctx = ctx
        self._store = store
        self._config = config
        self._router = router
        self._handler = handler
        self._adapter = adapter
        self._clock = clock
        self._max_replies = max_replies
        self._window = window
        self._actions = ActionService(store)
        self._outbox = Outbox(store)
        self._sent = StoredSentMessages(store, ctx.owner_id)
        self._recent: deque[datetime] = deque()
        self.stats = LoopStats()

    def process(self, message: InboundMessage) -> LoopResult:
        """Handle one inbound message. Refusals of the command are replies, not exceptions."""
        now = self._clock.now()
        if self._is_stale_owner_message(message, now):
            if self._sent.find(message.connection_id, message.chat_id, message.provider_message_id):
                # An old echo of the assistant's own message is still an echo.
                self.stats.ignored += 1
                return LoopResult(LoopOutcome.IGNORED)
            return self._reply(
                message, _refusal_text(ErrorCategory.PERMISSION_DENIED), now, refused=True
            )
        try:
            routed = self._router.route(message)
        except PaError as exc:
            if exc.category is ErrorCategory.INVALID_INPUT and not message.text.startswith("/"):
                # Plain words in the control chat: say what the assistant is and can do. A
                # slash command that did not parse keeps the "did not understand" refusal.
                return self._reply(message, HELP_TEXT, now, refused=True)
            return self._reply(message, _refusal_text(exc.category), now, refused=True)
        if isinstance(routed, SourceContent | AssistantEcho):
            self.stats.ignored += 1
            return LoopResult(LoopOutcome.IGNORED)
        if isinstance(routed, HelpRequest):
            return self._reply(message, HELP_TEXT, now, refused=False)
        try:
            result = self._handler.handle(self._ctx, routed, now)
        except PaError as exc:
            return self._reply(message, _refusal_text(exc.category), now, refused=True)
        return self._reply(message, result.reply, now, refused=False)

    def _is_stale_owner_message(self, message: InboundMessage, now: datetime) -> bool:
        config = self._config
        return (
            message.connection_id == config.control_connection_id
            and message.chat_id == config.control_chat_id
            and message.sender_handle == config.owner_handle
            and now - message.sent_at > RECEIPT_RETENTION
        )

    def prune_receipts(self, now: datetime) -> int:
        """Delete replay keys older than the retention. A replay inside it is still refused."""
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM owner_command_receipts WHERE owner_id = ? AND recorded_at < ?",
                (self._ctx.owner_id, to_text(now - RECEIPT_RETENTION)),
            )
        self.stats.pruned_receipts += cursor.rowcount
        return cursor.rowcount

    # --- reply ------------------------------------------------------------------------------

    def _reply(
        self, message: InboundMessage, text: str, now: datetime, *, refused: bool
    ) -> LoopResult:
        if self._capped(now):
            self.stats.skipped_rate_limited += 1
            return LoopResult(LoopOutcome.SKIPPED_RATE_LIMITED, refused=refused)
        payload = notify_owner_payload(
            self._ctx.owner_id,
            target=self._adapter.chat_id,
            text=text[:MAX_REPLY_CHARS],
            template=REPLY_TEMPLATE,
        )
        # Transport IDs only, never text. The revision is part of the key: an edit of a message
        # is a different message and gets its own (refusing) reply.
        intent_key = (
            f"owner_reply:{message.connection_id}:{message.chat_id}:"
            f"{message.provider_message_id}:{message.revision}"
        )
        try:
            proposed = self._actions.propose(
                self._ctx,
                payload,
                intent_key=intent_key,
                now=now,
                target_connection_id=ConnectionId(self._adapter.connection_id),
            )
        except PaError as exc:
            if exc.category is ErrorCategory.SOURCE_UNAVAILABLE:
                # The control connection is no longer active: nothing is proposed or sent.
                self.stats.not_confirmed += 1
                return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, refused=refused)
            if exc.category is ErrorCategory.AMBIGUOUS:
                # The message already has a reply with other text (a replay of a handled
                # command is refused with fixed text, which differs from the first reply).
                self.stats.duplicates += 1
                return LoopResult(LoopOutcome.DUPLICATE, refused=refused)
            raise
        action_id = proposed.proposal.action_id
        if proposed.linked and proposed.state not in {
            ActionState.READY,
            ActionState.KNOWN_NOT_SENT,
        }:
            self.stats.duplicates += 1
            return LoopResult(LoopOutcome.DUPLICATE, action_id, refused)
        if not proposed.linked:
            self._recent.append(now)
        try:
            if proposed.state is ActionState.KNOWN_NOT_SENT:
                sent = self._outbox.retry_known_not_sent(self._ctx, action_id, self._adapter, now)
            else:
                sent = self._outbox.dispatch(self._ctx, action_id, self._adapter, now)
        except PaError:
            # A held, expired or stale reply is not sent; the loop goes on with the next message.
            self.stats.not_confirmed += 1
            return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, action_id, refused)
        if sent.outcome is not DispatchOutcome.CONFIRMED:
            self.stats.not_confirmed += 1
            return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, action_id, refused)
        self.stats.replied += 1
        return LoopResult(LoopOutcome.REPLIED, action_id, refused)

    def _capped(self, now: datetime) -> bool:
        while self._recent and now - self._recent[0] >= self._window:
            self._recent.popleft()
        return len(self._recent) >= self._max_replies


def _refusal_text(category: ErrorCategory) -> str:
    return REFUSAL_TEXT.get(category, DEFAULT_REFUSAL_TEXT)
