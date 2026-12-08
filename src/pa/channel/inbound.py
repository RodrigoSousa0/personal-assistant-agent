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
  nothing typed in the control chat comes back verbatim. The one exception (D11.3b) is an error
  the raising code marked `owner_visible`: a sentence the code wrote itself ("that task changed in
  the meantime ... send /tasks"), shown as written. The message of any other error, and anything a
  library raised, never reaches the chat.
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
- A reply longer than `MAX_REPLY_CHARS` is clipped on a line boundary by `clip_reply`, with a
  visible "+N more lines" line, and is still one send (D11.3b). The cap sits under the 2,000
  character limit of a payload argument, so the Telegram adapter's own 4,096-unit `fit_message`
  never has anything left to cut.
- The assistant's own echoes and ordinary source content get no reply and no work.
- Keys in `owner_command_receipts` older than the retention are pruned by `prune_receipts`, which
  the `pa run` supervisor calls once per period (D3.14). `process` never prunes: a prune is a
  write transaction, and one per message would put it on every command's latency path. The keys
  hold transport IDs only, and the stale-owner rule below keeps a pruned key from being replayed.

A crash between running a command and sending its reply leaves the command done and unanswered;
the replayed message is refused as already handled and answered with that fixed text.

**Free text (D4.11).** Plain words from the paired owner are a question for John. This loop only
*submits* one: it stores the question (`ConversationLog.record_owner_message`, idempotent on
a redelivery) and sends the "typing..." action, then returns `QUEUED`. It never calls the model:
it runs in the poller's worker thread, which cannot run the async agent, and the model is one
GPU job at a time, owned by the supervisor's ask step. Greetings, thanks and requests to *do*
something are answered here with fixed text and no model. A per-hour cap bounds how many
questions are accepted; over it the owner gets one fixed line and nothing is stored. `/new` and
`/forget chat [confirm]` change the conversation memory. The loop is used from the poller thread
and, for `prune_receipts`, from the supervisor's thread, so its counters and the reply window are
guarded by a lock.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from pa.action_workflows.commands_service import WorkflowCommands
from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, NoticeButton, new_button_token, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.bare_commands import bare_command_reply
from pa.channel.button_tap import ButtonTap, TapAnswer, TapHandler, TapOutcome
from pa.channel.commands import ConversationCommands, OwnerCommandHandler, owner_sentence
from pa.channel.conversation_text import no_conversation
from pa.channel.fallback_text import fallback
from pa.channel.notifications import MAX_ATTEMPTS, notify_owner_payload
from pa.channel.owner_router import (
    AssistantEcho,
    ConversationAction,
    ConversationRequest,
    HelpRequest,
    MemoryAction,
    MemoryRequest,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
    SitesRequest,
    SkillsRequest,
    SourceContent,
    StoredSentMessages,
    ToolsRequest,
    WorkflowsRequest,
)
from pa.channel.owner_text import Styled, commands_as_code, format_for
from pa.channel.prepared_notices import APPROVAL_TEMPLATE
from pa.channel.reply_context import QuotedReplies
from pa.channel.tools_commands import (
    HUB_PAGES,
    SOURCE_NO_PREFIX,
    SOURCE_YES_PREFIX,
    TELEGRAM_CHANNEL,
    ReplyShape,
    ToolsReply,
    ToolsService,
)
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionState,
    CapabilityId,
    DispatchOutcome,
    OwnerInterface,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.conversation import MAX_TURN_CHARS, ConversationLog
from pa.memory.owner_profile import OwnerProfile
from pa.ops.forget_preview import Held
from pa.ops.memory_view import MEMORY_TEMPLATE, MemoryView, split_listing
from pa.ops.source_admin import SourceActions
from pa.skills.listing import SkillListing
from pa.web.commands import SITES_PROPOSAL_TEMPLATE, ReplyKind, SitesCaller, SitesService
from pa.web.confirm import Binding
from pa.web.registry import SiteRegistry

RECEIPT_RETENTION = timedelta(days=30)
REPLY_WINDOW = timedelta(minutes=1)
MAX_REPLIES_PER_WINDOW = 10
MAX_REPLY_CHARS = 1500
REPLY_TEMPLATE = "owner_reply"
# Forget previews and reports: code-written counts the voice must never re-word. Also listed in
# `pa.channel.telegram.VOICE_EXEMPT` (a test pins the two equal).
FORGET_TEMPLATE = "forget_report"
# What a minimal-reply channel gets for `/memory`: the memories are never put in the chat there.
MEMORY_POINTER = "Your saved memories are listed on your computer: run john memory."
MEMORY_TOO_LONG = (
    "Your memory list is too long to send in one go right now. Send /memory again in a "
    "minute, or run john memory on your computer."
)
MEMORY_CUT_SHORT = "That list was cut short. Send /memory again to see all of it."
ANSWER_TEMPLATE = "owner_answer"  # John's answer to a question: rendered by code, never minimised
DEFAULT_ASK_PER_HOUR = 20
# A question the transport says was sent longer ago than this is not answered (the bot was off):
# "today" would be read against the wrong day, and the owner has moved on.
STALE_QUESTION_AFTER = timedelta(minutes=10)
ASK_WINDOW = timedelta(hours=1)

# Fixed refusal text per category. None of it depends on the message.
REFUSAL_TEXT: dict[ErrorCategory, str] = {
    ErrorCategory.AMBIGUOUS: (
        "\u26a0\ufe0f That does not approve anything.\n"
        "To approve, send /approve with the action ID, payload hash and nonce from the "
        "approval request."
    ),
    ErrorCategory.INVALID_INPUT: (
        "\u26a0\ufe0f I did not understand that.\n\n"
        "Try /tasks, /status or /help. Everything else you can just tell me."
    ),
    ErrorCategory.PERMISSION_DENIED: (
        "\u26a0\ufe0f That message cannot be used as a command.\n"
        "It may be a repeat, forwarded, quoted, edited, or not matching the request."
    ),
    # What each remaining category says when the error carries no sentence of its own: what
    # happened, then what to do. None of it depends on the message.
    ErrorCategory.STALE_REVISION: (
        "\u26a0\ufe0f That changed while you were deciding, so nothing was changed.\n"
        "Send /status to see where things stand, then try again."
    ),
    ErrorCategory.APPROVAL_EXPIRED: (
        "\u26a0\ufe0f That approval expired, so nothing was sent.\n"
        "Ask John AI to prepare it again and it will send you a new approval line."
    ),
    ErrorCategory.SOURCE_UNAVAILABLE: (
        "\u26a0\ufe0f John AI could not reach that source, so nothing was changed.\n"
        "It tries again by itself; send /status to see what is failing."
    ),
    ErrorCategory.RATE_LIMITED: (
        "\u26a0\ufe0f The service is limiting requests right now, so nothing was changed.\n"
        "Wait a few minutes and try again."
    ),
    ErrorCategory.BUDGET_EXHAUSTED: (
        "\u26a0\ufe0f John AI used its work budget for this, so nothing was changed.\n"
        "Try again later; send /status to see where things stand."
    ),
    ErrorCategory.KNOWN_NOT_SENT: (
        "\u26a0\ufe0f Nothing was sent.\nSend /status to see why, then try again."
    ),
    ErrorCategory.UNKNOWN_AFTER_DISPATCH: (
        "\u26a0\ufe0f It may have been sent, but John AI could not confirm it and will not "
        "send it again.\nCheck the result yourself."
    ),
    ErrorCategory.VERIFIER_FAILED: (
        "\u26a0\ufe0f John AI could not confirm the result.\n"
        "Check it yourself; send /status to see where things stand."
    ),
}
# The answer to `/help` and to plain text that is not a command (a first "hello"). Fixed: nothing
# the owner typed is echoed, and it does not start with "/", so it can never read as a command.
HELP_TEXT = (
    "Hi, I'm John AI. I read your selected sources and keep your tasks.\n"
    "\n"
    "Ask me about your day, for example \u201cWhat time is my meeting today?\u201d, or tell me "
    "what to do: \u201cremind me to call the dentist Friday at 10\u201d, \u201caccept that "
    "task\u201d, \u201cmove my 3pm to 4pm\u201d.\n"
    "\n"
    "/tasks \u00b7 open and proposed tasks\n"
    "/status \u00b7 how things are\n"
    "/why <id> \u00b7 the evidence\n"
    "/accept <id> \u00b7 keep a proposed task\n"
    "/dismiss <id> \u00b7 drop it\n"
    "/done <id> \u00b7 finish a task\n"
    "/snooze <id> <when> \u00b7 move a reminder\n"
    "/remind <id> <when> \u00b7 one more reminder\n"
    "/due <id> <when> \u00b7 change the due date\n"
    "/rename <id> <title> \u00b7 change the title\n"
    "/wait <id> \u00b7 waiting for someone else; /resume #<id> takes it back\n"
    "/plan <id> \u00b7 the steps; /step <id> <n> done|skip or add <text>\n"
    "/skills \u00b7 the skills I have; /skills disable <skill> turns one off\n"
    "/workflows \u00b7 what I learned to do; /workflows off <name> turns one off\n"
    "/memory \u00b7 what I remember about you; /memory forget <id> removes one\n"
    "/tools \u00b7 sources, skills, sites, web search and MCP tools\n"
    "/sources \u00b7 your connected sources; /sources senders lists excluded senders\n"
    "/mcp \u00b7 connected MCP servers and tools\n"
    "/sites \u00b7 the web sites I may read\n"
    "/stop \u00b7 stop the current answer\n"
    "/new \u00b7 start a new conversation\n"
    "/forget chat \u00b7 erase our conversation\n"
    "/pause <source> \u00b7 stop reading a source\n"
    "/resume <source> \u00b7 read a paused source again\n"
    "/correct <text> \u00b7 fix something I got wrong\n"
    "/approve and /deny \u00b7 answer an approval request\n"
    "/help \u00b7 this list"
)
DEFAULT_REFUSAL_TEXT = (
    "\u26a0\ufe0f That command could not be completed.\nSend /status to see where things stand."
)


class LoopOutcome(StrEnum):
    REPLIED = "replied"  # a command or refusal got its reply, confirmed by the provider
    IGNORED = "ignored"  # source content or the assistant's own echo: no reply, no work
    DUPLICATE = "duplicate"  # this message already has its reply; nothing was sent again
    SKIPPED_RATE_LIMITED = "skipped_rate_limited"  # the cap was reached; no reply was sent
    REPLY_NOT_CONFIRMED = "reply_not_confirmed"  # proposed, but the send was refused or unknown
    QUEUED = "queued"  # a question was stored; the supervisor's ask step answers it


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
    queued: int = 0  # questions stored for the ask step
    ask_rate_limited: int = 0  # questions refused by the hourly cap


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
        conversation: ConversationLog | None = None,
        profile: OwnerProfile | None = None,
        typing: Callable[[], object] | None = None,
        ask_per_hour: int = DEFAULT_ASK_PER_HOUR,
        sites: SitesService | None = None,
        taps: TapHandler | None = None,
        language_of: Callable[[str], str | None] | None = None,
        tools: ToolsService | None = None,
        held: Held | None = None,
        workflows: WorkflowCommands | None = None,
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
        if max_replies < 1 or window <= timedelta(0) or ask_per_hour < 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "the reply cap must be positive")
        if (conversation is None) != (profile is None):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "conversation and profile are given together"
            )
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
        # `pa run` passes the one over its own index and desk (D7.6w); a standalone loop has
        # neither, so its switch-ons say they cannot ask.
        self.workflows = workflows or WorkflowCommands.over(store, clock)
        # `held` is the confirmation desk's count: how many held confirmations a forget would also
        # take away (AD-38 S12). `john run` passes it; the standalone runner has none.
        self._memory = MemoryView(store, clock, held=held)
        self._language_of = language_of
        # The Tools commands (D11.7). A loop built without one gets a service of its own, whose
        # pending disconnect codes then live only here; `build_telegram_channel` passes the one
        # that the tap handler shares, so a button redeems what this loop issued.
        self._tools = tools if tools is not None else _default_tools(store, clock, ctx)
        self._skills = SkillListing(store, clock, unready_tools=self._tools.unready_tools)
        # The pending confirmation codes live in the service, so `john run` passes the one instance
        # that the plain-language `add_site` action uses too; a loop built without one (the
        # standalone runner, a test) gets a service of its own.
        self._sites = sites if sites is not None else SitesService(SiteRegistry(store), clock)
        self._outbox = Outbox(store)
        self._sent = StoredSentMessages(store, ctx.owner_id)
        self._recent: deque[datetime] = deque()
        self._asked: deque[datetime] = deque()
        self._conversation = conversation
        self._conversation_commands = (
            None
            if conversation is None or profile is None
            else ConversationCommands(conversation, profile)
        )
        self._typing = typing
        self._ask_per_hour = ask_per_hour
        self._taps = taps
        self._quotes = QuotedReplies(store, clock)
        # The poller thread and the supervisor's thread both touch the counters and the windows.
        self._lock = threading.Lock()
        self.stats = LoopStats()

    def _bump(self, name: str) -> None:
        with self._lock:
            setattr(self.stats, name, getattr(self.stats, name) + 1)

    def process(self, message: InboundMessage) -> LoopResult:
        """Handle one inbound message. Refusals of the command are replies, not exceptions."""
        now = self._clock.now()
        if self._is_stale_owner_message(message, now):
            if self._sent.find(message.connection_id, message.chat_id, message.provider_message_id):
                # An old echo of the assistant's own message is still an echo.
                self._bump("ignored")
                return LoopResult(LoopOutcome.IGNORED)
            return self._reply(
                message, _refusal_text(ErrorCategory.PERMISSION_DENIED), now, refused=True
            )
        try:
            routed = self._router.route(message)
        except PaError as exc:
            if self._is_stored_question(message, exc):
                # A redelivery (the poller re-reads a batch after a crash) of a question that is
                # already stored: it is answered once, by the ask step; no second reply.
                self._bump("duplicates")
                return LoopResult(LoopOutcome.DUPLICATE)
            if exc.category is ErrorCategory.INVALID_INPUT:
                # A menu entry is sent bare (D11.3a): say what to send next, not "I did not
                # understand". Only reached for a fresh, unforwarded message from the owner.
                usage = bare_command_reply(message.text, self._ctx, self._store, now)
                if usage is not None:
                    return self._reply(message, usage, now, refused=False, commands=True)
            return self._reply(message, _refusal_for(exc), now, refused=True)
        if isinstance(routed, SourceContent | AssistantEcho):
            self._bump("ignored")
            return LoopResult(LoopOutcome.IGNORED)
        if isinstance(routed, HelpRequest):
            return self._reply(message, HELP_TEXT, now, refused=False, commands=True)
        if isinstance(routed, OwnerQuestion):
            return self._question(routed.message, now)
        if isinstance(routed, ConversationRequest):
            return self._conversation_request(routed, now)
        if isinstance(routed, SkillsRequest):
            return self._skills_request(routed, now)
        if isinstance(routed, WorkflowsRequest):
            return self._workflows_request(routed, now)
        if isinstance(routed, MemoryRequest):
            return self._memory_request(routed, now)
        if isinstance(routed, SitesRequest):
            return self._sites_request(routed, now)
        if isinstance(routed, ToolsRequest):
            return self._tools_request(routed, now)
        try:
            result = self._handler.handle(self._ctx, routed, now)
        except PaError as exc:
            return self._reply(message, _refusal_for(exc), now, refused=True)
        return self._reply(message, result.reply, now, refused=False, styled=result.styled)

    def process_tap(
        self, tap: ButtonTap, early: Callable[[TapAnswer], None] | None = None
    ) -> TapOutcome:
        """Handle one tap on a notice's button (D4.17a). The transport has already checked the
        sender, the chat and the chat type; the handler resolves the token against the stored
        notice. A loop built without a tap handler changes nothing and says so."""
        if self._taps is None:
            return TapOutcome(TapAnswer.NO)
        return self._taps.handle(tap, early)

    # --- free text (D4.11) ------------------------------------------------------------------

    def _question(self, message: InboundMessage, now: datetime) -> LoopResult:
        """Submit a question: store it, send the typing action. Never calls the model."""
        log = self._conversation
        if log is None:
            # No conversation here (the standalone runner has no model): say what John can do.
            return self._reply(message, HELP_TEXT, now, refused=True)
        text = message.text
        # Every free-text message of the owner is a question for the chat agent (AD-30): no
        # greeting table, no action hint, no language detector. Code checks structure only (the
        # length, the age, the hourly cap) and speaks the transport's language when it refuses.
        language = (
            None if self._language_of is None else self._language_of(message.provider_message_id)
        )
        if len(text.strip()) > MAX_TURN_CHARS:
            return self._reply(message, fallback("too_long", language), now, refused=False)
        if now - message.sent_at > STALE_QUESTION_AFTER:
            return self._reply(message, fallback("stale", language), now, refused=False)
        if not self._admit_question(now):
            self._bump("ask_rate_limited")
            return self._reply(message, fallback("rate", language), now, refused=False)
        # A swipe-reply to one of John AI's notices keeps which message it quoted (the router
        # accepted the quote only for such a notice); the context pack resolves it later. Recorded
        # first and idempotently, so a crash before the question is stored loses nothing.
        self._quotes.record(
            self._ctx,
            connection_id=message.connection_id,
            chat_id=message.chat_id,
            provider_message_id=message.provider_message_id,
            quoted_message_id=message.quoted_message_id,
        )
        try:
            log.record_owner_message(
                self._ctx,
                connection_id=message.connection_id,
                chat_id=message.chat_id,
                provider_message_id=message.provider_message_id,
                text=text,
                sent_at=message.sent_at,
            )
        except PaError as exc:
            return self._reply(message, _refusal_for(exc), now, refused=True)
        if self._typing is not None:
            self._typing()  # best effort by contract: it never raises
        self._bump("queued")
        return LoopResult(LoopOutcome.QUEUED)

    def _skills_request(self, request: SkillsRequest, now: datetime) -> LoopResult:
        try:
            reply = self._skills.handle(self._ctx, request.action, request.argument)
        except PaError as exc:
            return self._reply(request.message, _refusal_for(exc), now, refused=True)
        return self._reply(request.message, reply.text, now, refused=reply.refused)

    def _workflows_request(self, request: WorkflowsRequest, now: datetime) -> LoopResult:
        try:
            reply = self.workflows.handle(
                self._ctx,
                request.action.value,
                request.argument,
                interface=OwnerInterface.TELEGRAM,
                resource_id=request.message.chat_id,
            )
        except PaError as exc:
            return self._reply(request.message, _refusal_for(exc), now, refused=True)
        return self._reply(request.message, reply.text, now, refused=reply.refused)

    def _memory_request(self, request: MemoryRequest, now: datetime) -> LoopResult:
        """`/memory ...` from the owner's control chat (D11.12). The view goes out as plain text in
        whole-entry pieces, each its own notice that the voice says and checks (OD-6). A minimal
        reply channel gets a pointer and the listing is not even rendered. The pieces are counted
        against the reply cap before the first is sent, and a list that stops midway (a held
        voice, a flood wait) says so in one fixed line, so a list is never silently short. A piece
        that was not sent keeps no text. Forget, pin and unpin answer with one record line that
        holds an ID and never a note. No entity is built from a note's text."""
        message = request.message
        if request.action is MemoryAction.SHOW and self._adapter.minimal_replies:
            return self._reply(message, MEMORY_POINTER, now, refused=False)
        try:
            reply = self._memory.handle(self._ctx, request.action.value, request.argument)
        except PaError as exc:
            return self._reply(message, _refusal_for(exc), now, refused=True)
        if not reply.listing:
            forgetting = request.action in (
                MemoryAction.FORGET,
                MemoryAction.FORGET_CONFIRM,
                MemoryAction.FORGET_SOURCES,
                MemoryAction.FORGET_SOURCES_CONFIRM,
            )
            return self._reply(
                message,
                reply.text,
                now,
                refused=reply.refused,
                commands=reply.refused,
                template=FORGET_TEMPLATE if forgetting else REPLY_TEMPLATE,
            )
        pieces = split_listing(reply.text)
        # One reply stays in hand for the line that says the list was cut short.
        if len(pieces) + 1 > self._reply_room(now):
            return self._reply(message, MEMORY_TOO_LONG, now, refused=False, commands=True)
        result = LoopResult(LoopOutcome.REPLIED)
        for part, piece in enumerate(pieces):
            result = self._reply(
                message, piece, now, refused=False, template=MEMORY_TEMPLATE, part=part
            )
            if result.outcome is LoopOutcome.REPLIED:
                continue
            if result.action_id is not None:
                self._outbox.discard_unsent_memory(self._ctx, result.action_id, now)
            if result.outcome is not LoopOutcome.DUPLICATE:  # a replay has its answer already
                self._reply(
                    message, MEMORY_CUT_SHORT, now, refused=False, commands=True, part=len(pieces)
                )
            break
        return result

    def _sites_request(self, request: SitesRequest, now: datetime) -> LoopResult:
        """`/sites ...` from the owner's control chat. Who is asking comes from this loop's
        trusted configuration (the owner, the owner-chat channel, the configured control chat),
        never from the message; the service decides what the line means and what it may change."""
        try:
            caller = SitesCaller(self._ctx, self._config.control_chat_id)
            reply = self._sites.handle(caller, request.argument)
        except PaError as exc:
            return self._reply(request.message, _refusal_for(exc), now, refused=True)
        # A proposal carries a one-use code: its own template, whose stored text migration 028
        # redacts on every outcome (confirmed, unknown, refused, expired, cancelled).
        return self._reply(
            request.message,
            reply.text,
            now,
            refused=reply.kind is ReplyKind.REFUSED,
            template=SITES_PROPOSAL_TEMPLATE if reply.code else REPLY_TEMPLATE,
        )

    def _tools_request(self, request: ToolsRequest, now: datetime) -> LoopResult:
        """`/tools`, `/sources ...`, `/mcp ...` from the owner's control chat. The binding comes
        from this loop's trusted configuration, never from the message; a hub reply carries one
        button per page and a disconnect request carries Yes and No."""
        message = request.message
        language = (
            None if self._language_of is None else self._language_of(message.provider_message_id)
        )
        binding = Binding(self._ctx.owner_id, TELEGRAM_CHANNEL, self._config.control_chat_id)
        try:
            reply = self._tools.handle(
                self._ctx, request.action, request.argument, binding=binding, language=language
            )
        except PaError as exc:
            return self._reply(message, _refusal_for(exc), now, refused=True)
        text = reply.text if reply.legend is None else f"{reply.text}\n{reply.legend}"
        return self._reply(
            message,
            text,
            now,
            refused=reply.shape is ReplyShape.REFUSED,
            commands=True,
            buttons=self._tools_buttons(message, reply),
        )

    def _tools_buttons(
        self, message: InboundMessage, reply: ToolsReply
    ) -> tuple[NoticeButton, ...]:
        if reply.shape is ReplyShape.HUB:
            intent = self._reply_intent(message)
            kinds = [ButtonKind(f"page_{page}") for page in HUB_PAGES]
            return tuple(
                NoticeButton(kind, new_button_token(self._ctx.owner_id, intent, kind))
                for kind in kinds
            )
        if reply.shape is ReplyShape.CONFIRM and reply.code is not None:
            return (
                NoticeButton(ButtonKind.SOURCE_YES, SOURCE_YES_PREFIX + reply.code),
                NoticeButton(ButtonKind.SOURCE_NO, SOURCE_NO_PREFIX + reply.code),
            )
        return ()

    @staticmethod
    def _reply_intent(message: InboundMessage) -> str:
        return (
            f"owner_reply:{message.connection_id}:{message.chat_id}:"
            f"{message.provider_message_id}:{message.revision}"
        )

    def set_stop(self, stop: Callable[[], bool]) -> None:
        """The supervisor's `/stop`, bound once its channel is open (AD-38 H3)."""
        if self._conversation_commands is not None:
            self._conversation_commands.stop = stop

    def _conversation_request(self, request: ConversationRequest, now: datetime) -> LoopResult:
        commands = self._conversation_commands
        if commands is None:
            text = no_conversation(request.action.value)
            return self._reply(request.message, text, now, refused=False)
        try:
            reply = commands.handle(self._ctx, request.action)
        except PaError as exc:
            return self._reply(request.message, _refusal_for(exc), now, refused=True)
        # A failed confirm is a refusal that keeps its counts: the text is sent as it is, never
        # replaced by the category's fixed sentence (H5a F3).
        return self._reply(
            request.message,
            reply.text,
            now,
            refused=reply.refused,
            template=(
                FORGET_TEMPLATE
                if request.action
                in (ConversationAction.FORGET_ASK, ConversationAction.FORGET_CONFIRM)
                else REPLY_TEMPLATE
            ),
        )

    def _admit_question(self, now: datetime) -> bool:
        """The hourly cap on accepted questions. The database is asked first, so the cap is one
        number for the three interfaces and survives a restart (an app or terminal question counts
        too); a refusal by it never takes a slot of the in-memory window. The count and the
        question's insert are separate transactions, so one hour may hold one more than the cap
        (an app question stored in between): accepted, one question at most."""
        log = self._conversation
        if log is not None and (
            log.owner_questions_since(self._ctx, now - ASK_WINDOW) >= self._ask_per_hour
        ):
            return False
        with self._lock:
            while self._asked and now - self._asked[0] >= ASK_WINDOW:
                self._asked.popleft()
            if len(self._asked) >= self._ask_per_hour:
                return False
            self._asked.append(now)
            return True

    def _is_stored_question(self, message: InboundMessage, exc: PaError) -> bool:
        config = self._config
        log = self._conversation
        return (
            log is not None
            and exc.category is ErrorCategory.PERMISSION_DENIED
            and not message.text.startswith("/")
            and message.connection_id == config.control_connection_id
            and message.chat_id == config.control_chat_id
            and message.sender_handle == config.owner_handle
            and log.find_message(
                self._ctx,
                connection_id=message.connection_id,
                provider_message_id=message.provider_message_id,
            )
            is not None
        )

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
        with self._lock:
            self.stats.pruned_receipts += cursor.rowcount
        return cursor.rowcount

    # --- reply ------------------------------------------------------------------------------

    def _reply(
        self,
        message: InboundMessage,
        text: str,
        now: datetime,
        *,
        refused: bool,
        template: str = REPLY_TEMPLATE,
        styled: Styled | None = None,
        commands: bool = False,
        buttons: tuple[NoticeButton, ...] = (),
        part: int = 0,
    ) -> LoopResult:
        """`styled` carries the spans of a reply code built (a list, a status). `commands` marks
        the commands named in fixed text as code; a refusal is always fixed text, so it is marked
        too. Text that holds anything a person, a model or a source wrote never gets either."""
        if self._capped(now):
            self._bump("skipped_rate_limited")
            return LoopResult(LoopOutcome.SKIPPED_RATE_LIMITED, refused=refused)
        if styled is None and (commands or refused):
            styled = commands_as_code(text)
        clipped = clip_reply(text, MAX_REPLY_CHARS, hint="send /tasks")
        payload = notify_owner_payload(
            self._ctx.owner_id,
            target=self._adapter.chat_id,
            text=clipped,
            template=template,
            format=None if styled is None else format_for(text, clipped, styled.format()),
        )
        if buttons:
            payload = with_buttons(payload, buttons)
        # Transport IDs only, never text. The revision is part of the key: an edit of a message
        # is a different message and gets its own (refusing) reply.
        intent_key = self._reply_intent(message)
        if part:
            intent_key = f"{intent_key}:part{part}"  # a view sent in pieces: one intent each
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
                self._bump("not_confirmed")
                return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, refused=refused)
            if exc.category is ErrorCategory.AMBIGUOUS:
                # The message already has a reply with other text (a replay of a handled
                # command is refused with fixed text, which differs from the first reply).
                self._bump("duplicates")
                return LoopResult(LoopOutcome.DUPLICATE, refused=refused)
            raise
        action_id = proposed.proposal.action_id
        if proposed.linked and proposed.state not in {
            ActionState.READY,
            ActionState.KNOWN_NOT_SENT,
        }:
            self._bump("duplicates")
            return LoopResult(LoopOutcome.DUPLICATE, action_id, refused)
        if not proposed.linked:
            with self._lock:
                self._recent.append(now)
        try:
            if proposed.state is ActionState.KNOWN_NOT_SENT:
                sent = self._outbox.retry_known_not_sent(self._ctx, action_id, self._adapter, now)
            else:
                sent = self._outbox.dispatch(self._ctx, action_id, self._adapter, now)
        except PaError:
            # A held, expired or stale reply is not sent; the loop goes on with the next message.
            self._bump("not_confirmed")
            return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, action_id, refused)
        if sent.outcome is not DispatchOutcome.CONFIRMED:
            self._bump("not_confirmed")
            return LoopResult(LoopOutcome.REPLY_NOT_CONFIRMED, action_id, refused)
        self._bump("replied")
        return LoopResult(LoopOutcome.REPLIED, action_id, refused)

    def _reply_room(self, now: datetime) -> int:
        """How many more replies the cap allows right now."""
        with self._lock:
            while self._recent and now - self._recent[0] >= self._window:
                self._recent.popleft()
            return self._max_replies - len(self._recent)

    def _capped(self, now: datetime) -> bool:
        with self._lock:
            while self._recent and now - self._recent[0] >= self._window:
                self._recent.popleft()
            return len(self._recent) >= self._max_replies


def _default_tools(store: Store, clock: Clock, ctx: TrustedContext) -> ToolsService:
    """The Tools service of a loop that was not given one: no secrets, no source registry, so a
    disconnect works and a test says the source cannot be read from here."""
    return ToolsService(store, clock, mode=ctx.mode.value, actions=SourceActions(store, clock))


def _refusal_text(category: ErrorCategory) -> str:
    return REFUSAL_TEXT.get(category, DEFAULT_REFUSAL_TEXT)


def refusal_for(exc: PaError) -> str:
    """What the owner reads for a refused command: the sentence the raising code wrote when it
    marked it `owner_visible` and registered it in `OWNER_SENTENCES`, else the fixed text of the
    category. The flag alone shows nothing. Never `str(exc)`. Public so the app API gives the
    router's own sentence for a line the router refuses (AD-38 D7)."""
    return owner_sentence(exc) or _refusal_text(exc.category)


_refusal_for = refusal_for  # the loop's own call sites keep their name


def clip_reply(text: str, limit: int = MAX_REPLY_CHARS, *, hint: str | None = None) -> str:
    """`text` if it fits in `limit` characters, else a clip that says it is one (D11.3b).

    The clip keeps whole lines and ends with `+N more lines` (and `, <hint>` when given, for
    example `, send /tasks`), so the owner sees that something is missing and how to get it. A
    first line that alone does not fit is cut at a word and ends with `+N more characters`.
    Nothing is cut silently and nothing is split in two: the result is one message, so one send
    and one receipt. Telegram's own 4,096-unit limit (`pa.channel.telegram.fit_message`) stays
    the adapter's last guard; `limit` sits under the 2,000-character payload cap, so it is never
    reached from here."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    total = len(lines)
    used = 0  # characters of the kept lines, with the line breaks between them
    best = 0
    for count, line in enumerate(lines[:-1], start=1):
        used += len(line) + (1 if count > 1 else 0)
        left = total - count
        if used + 1 + len(_more_lines(left, hint)) <= limit:
            best = count
        elif used > limit:
            break
    if best:
        return "\n".join(lines[:best]) + "\n" + _more_lines(total - best, hint)
    return _clip_words(text, limit)


REQUEST_TOO_LONG = "This request was too long to show in full."
# The expiry line `previews.render_approval_request` writes: it is the first of the request's
# three code-authored last lines (`Valid until`, `Approve:`, `Deny:`).
_VALID_UNTIL_HEAD = "Valid until "


def _expiry_line(text: str) -> tuple[int, str, str | None] | None:
    """The last `Valid until 2026-10-28 14:00` line of code-written text: where it starts, the
    clock and the zone abbreviation (None when the line has none, which is every hour but the one
    the clocks repeat). Checked by structure (an ISO date, `HH:MM`, two to five capitals), never
    by wording."""
    found: tuple[int, str, str | None] | None = None
    offset = 0
    for line in text.split("\n"):
        start, offset = offset, offset + len(line) + 1
        if not line.startswith(_VALID_UNTIL_HEAD):
            continue
        fields = line[len(_VALID_UNTIL_HEAD) :].split(" ")
        if len(fields) not in (2, 3):
            continue
        day, clock = fields[0], fields[1]
        zone = fields[2] if len(fields) == 3 else None
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        hours, colon, minutes = clock.partition(":")
        clock_ok = (
            len(day) == 10
            and colon == ":"
            and len(hours) == len(minutes) == 2
            and hours.isascii()
            and minutes.isascii()
            and hours.isdigit()
            and minutes.isdigit()
        )
        zone_ok = zone is None or (
            2 <= len(zone) <= 5 and zone.isascii() and zone.isalpha() and zone.isupper()
        )
        if clock_ok and zone_ok:
            found = (start, clock, zone)
    return found


def clip_approval_request(text: str, limit: int = MAX_REPLY_CHARS) -> str:
    """An approval request that fits is sent whole. One that does not loses its three last lines
    together, so no Approve line survives beside a preview the owner could not read in full, and
    gets one fixed line saying so and when it expires: the owner then knows to ask again."""
    if len(text) <= limit:
        return text
    found = _expiry_line(text)
    if found is not None:
        start, clock, zone = found
        when = f"at {clock}{'' if zone is None else f' {zone}'}"
        body = text[:start].rstrip("\n")
    else:
        when, body = "soon", text
    note = f"{REQUEST_TOO_LONG} It expires {when}; ask again after that."
    return f"{clip_reply(body, limit - len(note) - 1)}\n{note}"


def _more_lines(left: int, hint: str | None) -> str:
    noun = "line" if left == 1 else "lines"
    return f"+{left} more {noun}" + (f", {hint}" if hint else "")


def _clip_words(text: str, limit: int) -> str:
    """Cut at a word when there is no line to stop at; the footer counts what is left out."""
    footer_room = len(f"\n+{len(text)} more characters")
    room = max(limit - footer_room, 0)
    head = text[:room]
    if len(text) > room and not text[room].isspace():
        space = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
        if space > 0:
            head = head[:space]
    body = head.rstrip()
    return f"{body}\n+{len(text) - len(body)} more characters"


# A reply younger than this is still in the hands of the poller thread that proposed it.
HELD_REPLY_GRACE = timedelta(seconds=10)
HELD_REPLY_BATCH = 20  # replies one pass dispatches
HELD_REPLY_SCAN = 200  # rows one pass looks at, so rows that are refused cannot hide newer ones
# A reply or answer that a hold kept back this long is not sent any more: it is cancelled and its
# text erased. The owner has long since asked again, and a text that waits is a text that an
# erasure of its source could miss.
HELD_MAX_AGE = timedelta(minutes=60)


@dataclass(frozen=True, slots=True)
class HeldReplyReport:
    """Counts and fixed category words only; never an ID or text. `reasons` are the categories
    that kept a reply from being sent (an expired or stale action, a paused connection);
    `dropped` replies were older than `HELD_MAX_AGE` and were cancelled and redacted; `failed`
    replies spent their last attempt without being sent."""

    sent: int = 0
    held: bool = False
    reasons: tuple[str, ...] = ()
    dropped: int = 0
    failed: int = 0


def _cancel_and_redact(
    store: Store, owner_id: str, now: datetime, where: str, params: tuple[object, ...]
) -> int:
    """Cancel unsent notices and erase their stored text (the way an erasure trigger does)."""
    with store.db.reader() as conn:  # a pass that finds nothing must not take the writer
        pending = conn.execute(
            "SELECT 1 FROM actions WHERE owner_id = ? AND capability = ? AND state IN (?, ?)"  # noqa: S608 - fixed fragments
            f" AND {where} LIMIT 1",
            (
                owner_id,
                CapabilityId.NOTIFY_OWNER.value,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                *params,
            ),
        ).fetchone()
    if pending is None:
        return 0
    with store.writer.transaction() as conn:
        cursor = conn.execute(
            "UPDATE actions SET state = ?, updated_at = ?, payload_json = NULL, preview = NULL,"  # noqa: S608 - fixed fragments
            " redacted = 1 WHERE owner_id = ? AND capability = ? AND state IN (?, ?)"
            f" AND {where}",
            (
                ActionState.CANCELLED.value,
                to_text(now),
                owner_id,
                CapabilityId.NOTIFY_OWNER.value,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                *params,
            ),
        )
        return cursor.rowcount


def deliver_held_replies(
    ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
) -> HeldReplyReport:
    """Send the command replies that a hold kept from going out (F3).

    A reply that met a flood wait, an outage or a stopped token is left `ready` (or
    `known_not_sent` after a refused request) and the poller never redelivers a handled update,
    so nothing else would send it. This finds those `owner_reply` actions after the hold and
    dispatches each through the outbox's own claim and checks: an expired, stale or revoked
    action is refused there and never sent, an `unknown` outcome is not in the scan, and the
    claim makes a second dispatch of the same reply impossible. A reply older than
    `HELD_MAX_AGE` is cancelled and redacted instead of sent. Only replies for this adapter's
    own connection are looked at. Blocking: call it from a worker thread."""
    now = clock.now()
    dropped = _cancel_and_redact(
        store,
        ctx.owner_id,
        now,
        "json_extract(payload_json, '$.arguments.template') IN (?, ?) AND created_at <= ?"
        " AND target_connection_id = ?",
        (REPLY_TEMPLATE, FORGET_TEMPLATE, to_text(now - HELD_MAX_AGE), adapter.connection_id),
    )
    if send_hold(adapter) is not None:
        return HeldReplyReport(held=True, dropped=dropped)
    with store.db.reader() as conn:
        found = conn.execute(
            "SELECT action_id, state FROM actions WHERE owner_id = ? AND capability = ?"
            " AND json_extract(payload_json, '$.arguments.template') IN (?, ?)"
            " AND ((state = ? ) OR (state = ? AND attempts < ?)) AND updated_at <= ?"
            " AND target_connection_id = ?"
            " ORDER BY updated_at, action_id LIMIT ?",
            (
                ctx.owner_id,
                CapabilityId.NOTIFY_OWNER.value,
                REPLY_TEMPLATE,
                FORGET_TEMPLATE,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                MAX_ATTEMPTS,
                to_text(now - HELD_REPLY_GRACE),
                adapter.connection_id,
                HELD_REPLY_SCAN,
            ),
        ).fetchall()
    outbox = Outbox(store)
    sent = failed = tried = 0
    reasons: set[str] = set()
    for row in found:
        if tried >= HELD_REPLY_BATCH:
            break
        if send_hold(adapter) is not None:
            return HeldReplyReport(sent, True, tuple(sorted(reasons)), dropped, failed)
        action_id = ActionId(row["action_id"])
        try:
            if row["state"] == ActionState.KNOWN_NOT_SENT.value:
                result = outbox.retry_known_not_sent(ctx, action_id, adapter, now)
            else:
                result = outbox.dispatch(ctx, action_id, adapter, now)
        except PaError as exc:
            reasons.add(exc.category.value)  # refused before any claim: costs no slot
            continue
        tried += 1
        sent += result.outcome is DispatchOutcome.CONFIRMED
        if result.outcome is DispatchOutcome.KNOWN_NOT_SENT and result.attempt >= MAX_ATTEMPTS:
            failed += 1  # the scan no longer finds it: say so, do not drop it silently
    return HeldReplyReport(sent, False, tuple(sorted(reasons)), dropped, failed)


def sweep_stale_answers(
    ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
) -> int:
    """Cancel and redact this connection's unsent answers older than `HELD_MAX_AGE`.

    The supervisor's queue of held answers lives in memory, so after a restart nothing else would
    age a stored `ready` or `known_not_sent` answer out before its 24 h expiry. Covers every
    template `_deliver` queues (the answer, an approval request, a one-use code)."""
    now = clock.now()
    return _cancel_and_redact(
        store,
        ctx.owner_id,
        now,
        "json_extract(payload_json, '$.arguments.template') IN (?, ?, ?)"
        " AND created_at <= ? AND target_connection_id = ?",
        (
            ANSWER_TEMPLATE,
            APPROVAL_TEMPLATE,
            SITES_PROPOSAL_TEMPLATE,
            to_text(now - HELD_MAX_AGE),
            adapter.connection_id,
        ),
    )


def discard_held_answer(ctx: TrustedContext, store: Store, clock: Clock, action_id: str) -> None:
    """Cancel one unsent answer and erase its stored text (a hold outlasted `HELD_MAX_AGE`)."""
    _cancel_and_redact(store, ctx.owner_id, clock.now(), "action_id = ?", (action_id,))


def deliver_stored_answer(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    action_id: str,
    refusals: list[ErrorCategory] | None = None,
) -> DispatchOutcome | None:
    """Send an answer that is already stored, by its action ID, never from remembered text.

    The row is read first. A cancelled, expired or redacted action (an erasure cancelled it, or
    its lifetime ran out) is not sent and nothing new is proposed for it, so text an erasure
    removed can never come back. Otherwise it is dispatched through the outbox's own claim."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT state, redacted FROM actions WHERE owner_id = ? AND action_id = ?"
            " AND capability = ?",
            (ctx.owner_id, action_id, CapabilityId.NOTIFY_OWNER.value),
        ).fetchone()

    def refuse(category: ErrorCategory) -> None:
        if refusals is not None:
            refusals.append(category)

    if row is None:
        refuse(ErrorCategory.INVALID_INPUT)
        return None
    state = ActionState(row["state"])
    if row["redacted"] and state in {ActionState.READY, ActionState.KNOWN_NOT_SENT}:
        refuse(ErrorCategory.PERMISSION_DENIED)  # the content was erased
        return None
    if state is ActionState.CONFIRMED:
        return DispatchOutcome.CONFIRMED
    if state is ActionState.UNKNOWN:
        return DispatchOutcome.UNKNOWN  # never sent again
    if state not in {ActionState.READY, ActionState.KNOWN_NOT_SENT}:
        refuse(
            ErrorCategory.APPROVAL_EXPIRED
            if state is ActionState.EXPIRED
            else ErrorCategory.STALE_REVISION
        )
        return None
    outbox = Outbox(store)
    try:
        if state is ActionState.READY:
            return outbox.dispatch(ctx, ActionId(action_id), adapter, clock.now()).outcome
        return outbox.retry_known_not_sent(ctx, ActionId(action_id), adapter, clock.now()).outcome
    except PaError as exc:
        refuse(exc.category)
        return None


def deliver_owner_answer(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    *,
    provider_message_id: str,
    text: str,
    template: str = ANSWER_TEMPLATE,
    format: str | None = None,
    refusals: list[ErrorCategory] | None = None,
    action_ref: list[str] | None = None,
) -> DispatchOutcome | None:
    """Send John's answer to one question through the ordinary effects path (D4.11).

    `template` is `ANSWER_TEMPLATE` unless code made the text an approval request (D4.15), which
    the channel then marks for tapping; both are redacted from the stored action once settled.

    The supervisor's ask step calls this, off the event loop (it is a network call). The intent
    key names the question's transport message, so a retry or a restart finds the same action
    and never sends a second answer; a different text for the same question is refused, not
    sent. The target is the control chat from trusted configuration, never from the model.
    Returns the dispatch outcome, or None when nothing was sent from here (the control
    connection is inactive, the action was already settled, or it is held). The category of a
    refusal is appended to `refusals` when the caller gives a list."""
    now = clock.now()
    actions = ActionService(store)
    sent_text = (
        clip_approval_request(text, MAX_REPLY_CHARS)
        if template == APPROVAL_TEMPLATE
        else clip_reply(text, MAX_REPLY_CHARS)
    )
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=sent_text,
        template=template,
        # A clip changes the text; only the spans wholly inside what is still the same survive.
        format=format_for(text, sent_text, format) if template != APPROVAL_TEMPLATE else None,
    )
    intent_key = f"owner_answer:{adapter.connection_id}:{adapter.chat_id}:{provider_message_id}"
    try:
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        action_id = proposed.proposal.action_id
        if action_ref is not None:
            action_ref.append(str(action_id))  # what a held answer is queued by, never its text
        outbox = Outbox(store)
        if proposed.state is ActionState.READY:
            return outbox.dispatch(ctx, action_id, adapter, now).outcome
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            return outbox.retry_known_not_sent(ctx, action_id, adapter, now).outcome
    except PaError as exc:
        if refusals is not None:
            refusals.append(exc.category)  # why, for the caller's health line; never text
        return None
    return None  # confirmed, in flight or unresolved: nothing to send from here
