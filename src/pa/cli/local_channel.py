"""The John AI command line as an owner channel: the same router and handlers as Telegram.

This is the one command service of `john`, for the session and for `john <verb>` alike. Every
line goes through the strict `OwnerRouter` grammar with `TrustedChannel.CLI` and then to what
`OwnerChannelLoop` hands the same result to in Telegram: `OwnerCommandHandler` for commands and
`/accept` and `/dismiss`, the fixed help text for `/help` and greetings, `ConversationCommands`
for `/new` and `/forget chat [confirm]`, `SitesService` for `/sites` (D5.7), and the ask path
for free text. A command added to the
router's grammar reaches here without a change; `tests/integration/test_command_parity.py` lists
the grammar and fails when `john` cannot reach one.

Owner identity is the constructor argument, which comes from trusted runtime configuration
(`PA_RUN_OWNER` on this computer's data directory), never from typed text: the router builds every
command from the configured owner and the handler checks it against the trusted context again.

`/correct` records its text as evidence on the control connection, so it works only when a real
control connection and the owner's entity are given (part 2 passes the Telegram connection); until
then the handler refuses it with `source_unavailable`, which the session words as such.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, cast, runtime_checkable

from pa.action_workflows.commands_service import WorkflowCommands
from pa.actions.approvals import ApprovalService, ReissuedApproval
from pa.channel.api_lines import APP_BARE_LINES
from pa.channel.bare_commands import bare_command_reply
from pa.channel.commands import ConversationCommands, OwnerCommandHandler, OwnerCommandServices
from pa.channel.conversation_text import no_conversation
from pa.channel.inbound import HELP_TEXT, refusal_for
from pa.channel.owner_router import (
    ConversationRequest,
    HelpRequest,
    InMemorySeenMessages,
    MemoryRequest,
    ObligationDecision,
    OwnerChannelConfig,
    OwnerQuestion,
    OwnerRouter,
    SeenMessageStore,
    SitesRequest,
    SkillsRequest,
    ToolsRequest,
    WorkflowsRequest,
)
from pa.channel.tools_commands import ReplyShape, ToolsService
from pa.cli.reply import Reply
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    OwnerCommand,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import CLI_CHAT_ID, interface_of
from pa.memory.feedback import FeedbackService
from pa.ops.deletion_manifest import DeletionManifest
from pa.ops.forget_preview import Held
from pa.ops.memory_view import MemoryView
from pa.ops.source_admin import SourceActions
from pa.skills.listing import SkillListing
from pa.web.commands import ReplyKind as SitesReplyKind
from pa.web.commands import SitesCaller, SitesService
from pa.web.confirm import Binding
from pa.web.registry import SiteRegistry

_HANDLE = "cli"
# A name no `new_id` can produce: an accidental use fails loudly instead of writing a fact.
NO_ENTITY = EntityId("cli_has_no_correction_subject")


class ReplyKind(StrEnum):
    COMMAND = "command"  # a command or a decision, answered by the handler
    HELP = "help"  # /help, /start or a greeting: the fixed help text
    CONVERSATION = "conversation"  # /new, /forget chat [confirm]
    SITES = "sites"  # /sites, /sites add|remove|confirm|refresh
    MEMORY = "memory"  # /memory, /memory forget|pin|unpin <id> (D11.12)
    TOOLS = "tools"  # /tools, /sources ..., /mcp ... (D11.7)
    QUESTION = "question"  # free text, answered by the ask path


class AskPort(Protocol):
    """The ask path for free text (`pa.cli.ask.LazyCliAsk`, or a fake in a test)."""

    @property
    def available(self) -> bool: ...

    def answer(self, text: str) -> str: ...


class ReportingAskPort(Protocol):
    """An ask path that reports its tool calls (`pa.cli.lazy_ask.LazyCliAsk`, which sets
    `reports_activity`). The channel passes `on_activity` only to one of these, and only when
    there is a callback, so a fake without it keeps working."""

    def answer(
        self, text: str, *, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str: ...


@runtime_checkable
class ConfirmingAskPort(Protocol):
    """An ask path that can put its pending confirmations to the owner at the terminal
    (`pa.cli.lazy_ask.LazyCliAsk`); a fake without it asks nothing."""

    def confirm_pending(self) -> list[str]: ...


Gate = Callable[[object], "LocalResult | None"]


class _SeenProbe:
    """Delegates to the replay store and remembers, per thread, that it refused a key, so an API
    caller can tell a replay from any other `permission_denied` without reading the message."""

    def __init__(self, seen: SeenMessageStore) -> None:
        self._seen = seen
        self._local = threading.local()

    def add_if_new(self, key: str) -> bool:
        fresh = self._seen.add_if_new(key)
        self._local.replayed = not fresh
        return fresh

    def reset(self) -> None:
        self._local.replayed = False

    @property
    def replayed(self) -> bool:
        return bool(getattr(self._local, "replayed", False))


@dataclass(frozen=True, slots=True)
class LocalResult:
    """What the handler said. `text` is its reply, or the refusal's fixed message; `category` is
    set for a refusal. `kind` says which of Telegram's branches handled the line."""

    text: str
    category: str | None = None
    kind: ReplyKind = ReplyKind.COMMAND
    # The line was understood and there was nothing to act on (no conversation is kept yet).
    nothing_to_do: bool = False
    # The one-use code of a `/sites add` or `/sites remove` proposal, for a caller that asks
    # yes or no itself and then sends `/sites confirm <code>` (the chat shows the code instead).
    confirm_code: str | None = None
    # A question's answer with its parts (the model's words, the lines code wrote, a private code)
    # kept apart; `text` is the same text joined (v2 section 8.3 a).
    reply: Reply | None = None
    # The desk item of a proposal or a held command (an API session answers with this, never with
    # the book code); empty when the line made none.
    item_id: str = ""
    # The router refused the line because its transport ID was already handled (a replay).
    replayed: bool = False
    # A task edit that changed nothing because it did not fit the task (`CommandResult.refused`):
    # the reply is drawn as usual, and a verb run on its own exits 1.
    declined: bool = False

    @property
    def refused(self) -> bool:
        return self.category is not None


class LocalOwnerChannel:
    def __init__(
        self,
        store: Store,
        owner: OwnerId,
        clock: Clock,
        mode: RuntimeMode = RuntimeMode.FIXTURE,
        *,
        control_connection: ConnectionId | None = None,
        owner_entity: EntityId = NO_ENTITY,
        conversation: ConversationCommands | None = None,
        ask: AskPort | None = None,
        sites: SitesService | None = None,
        tools: ToolsService | None = None,
        memory_voice: Callable[[str], str | None] | None = None,
        manifest: Callable[[], DeletionManifest | None] | None = None,
        held: Held | None = None,
        chat_id: str = CLI_CHAT_ID,
        seen: SeenMessageStore | None = None,
        workflows: WorkflowCommands | None = None,
    ) -> None:
        self._store = store
        # The chat reference holds are bound to: the terminal's, or the app's when the supervisor
        # runs API commands through this channel (AD-38 H1c).
        self._chat_id = chat_id
        self._clock = clock
        self._conversation = conversation
        self._ask = ask
        # One instance per process holds the pending codes; the plain-language `add_site` action
        # of the session's ask path is given this same one (`program.open_world`).
        self.sites = sites if sites is not None else SitesService(SiteRegistry(store), clock)
        self.ctx: TrustedContext = issue_trusted_context(owner, TrustedChannel.CLI, mode)
        self._config = OwnerChannelConfig(
            owner_id=owner,
            owner_handle=_HANDLE,
            control_chat_id=_HANDLE,
            control_connection_id=control_connection or ConnectionId(_HANDLE),
            channel=TrustedChannel.CLI,
        )
        # The terminal's lines are fresh messages, so its replay store protects nothing. An API
        # caller passes the durable one and a transport ID per line, so a replay is refused by
        # the router, atomically and across a restart.
        self._probe = _SeenProbe(seen if seen is not None else InMemorySeenMessages())
        self._router = OwnerRouter(self._config, self._probe, clock)
        # The supervisor passes the one over its own index and desk (D7.6w).
        self.workflows = workflows or WorkflowCommands.over(store, clock)
        # The confirmation desk's count, when this channel lives in the supervisor's process;
        # None in the standalone terminal (AD-38 S12).
        self.memory = MemoryView(store, clock, manifest, held=held)
        # Says the `/memory` listing in the voice's words (OD-6): the listing, or None to show
        # it as code wrote it (the voice is off, no real model, or every draft was refused).
        self._memory_voice = memory_voice
        # The same service the Telegram loop uses; its disconnect codes live in it.
        self.tools = (
            tools
            if tools is not None
            else ToolsService(store, clock, mode=mode.value, actions=SourceActions(store, clock))
        )
        self._skills = SkillListing(store, clock, unready_tools=self.tools.unready_tools)
        self._handler = OwnerCommandHandler(
            ApprovalService(store),
            OwnerCommandServices(
                store=store,
                feedback=FeedbackService(store, clock),
                channel=self._config,
                owner_entity=owner_entity,
            ),
        )

    @property
    def owner(self) -> OwnerId:
        return self.ctx.owner_id

    @property
    def can_ask(self) -> bool:
        """Is there an ask path for free text (a paired Telegram control connection)?"""
        return self._ask is not None and self._ask.available

    def run(
        self,
        text: str,
        *,
        on_activity: Callable[[str, str | None], None] | None = None,
        message_id: str | None = None,
        gate: Gate | None = None,
        language: str | None = "en",
    ) -> LocalResult:
        """Route `text` as the owner's line and run it. A refusal is its typed category.
        `on_activity` (the session's activity lines) reaches only the ask path: it is told each
        tool call's name and result category, never an argument or a result.

        An API session passes its transport `message_id` (the audit ID of `/deny` and `/approve`
        then names the interface) and a `gate`, called with the routed request after the router
        and before any service runs: it may answer instead (hold, refuse). With a gate a refusal
        is Telegram's fixed sentence for its category, never the exception's text."""
        now = self._clock.now()
        message = InboundMessage(
            connection_id=self._config.control_connection_id,
            provider_message_id=message_id or f"cli_{uuid.uuid4().hex}",
            chat_id=self._config.control_chat_id,
            sender_handle=self._config.owner_handle,
            sent_at=now,
            text=text,
        )
        self._probe.reset()
        try:
            routed = self._router.route(message)
            if gate is not None:
                answered = gate(routed)
                if answered is not None:
                    return answered
            return self.execute(routed, on_activity=on_activity, language=language, now=now)
        except PaError as exc:
            return self._refused(exc, text, now, api=gate is not None)

    def _refused(self, exc: PaError, text: str, now: datetime, *, api: bool) -> LocalResult:
        if api and text.strip() not in APP_BARE_LINES:
            return LocalResult(refusal_for(exc), exc.category.value, replayed=self._probe.replayed)
        if exc.category is ErrorCategory.INVALID_INPUT:
            # A command typed without its argument: the same guidance Telegram sends when the
            # owner taps a menu entry (`pa.channel.bare_commands`).
            usage = bare_command_reply(text, self.ctx, self._store, now)
            if usage is not None:
                return LocalResult(usage)
        return LocalResult(str(exc), exc.category.value)

    def apply(self, routed: object, *, language: str | None = "en") -> LocalResult:
        """Run a request the router already read (a held command the owner has just approved), as
        the line itself would have run. A refusal is the fixed sentence of its category."""
        now = self._clock.now()
        try:
            return self.execute(routed, on_activity=None, language=language, now=now)
        except PaError as exc:
            return self._refused(exc, "", now, api=True)

    def execute(
        self,
        routed: object,
        *,
        on_activity: Callable[[str, str | None], None] | None,
        language: str | None,
        now: datetime,
    ) -> LocalResult:
        """The branch Telegram's loop hands each routed request to. May raise `PaError`."""
        if isinstance(routed, HelpRequest):
            return LocalResult(HELP_TEXT, kind=ReplyKind.HELP)
        if isinstance(routed, ConversationRequest):
            return self._converse(routed)
        if isinstance(routed, SkillsRequest):
            answer = self._skills.handle(self.ctx, routed.action, routed.argument)
            return LocalResult(
                answer.text, ErrorCategory.INVALID_INPUT.value if answer.refused else None
            )
        if isinstance(routed, WorkflowsRequest):
            said = self.workflows.handle(
                self.ctx,
                routed.action.value,
                routed.argument,
                interface=interface_of(self._chat_id),
                resource_id=self._chat_id,
            )
            return LocalResult(
                said.text, ErrorCategory.INVALID_INPUT.value if said.refused else None
            )
        if isinstance(routed, MemoryRequest):
            return self._memory_request(routed)
        if isinstance(routed, SitesRequest):
            return self._sites_request(routed)
        if isinstance(routed, ToolsRequest):
            return self._tools_request(routed, language)
        if isinstance(routed, OwnerQuestion):
            answer_text = self._question(routed.message.text, on_activity)
            return LocalResult(
                answer_text,
                kind=ReplyKind.QUESTION,
                reply=answer_text if isinstance(answer_text, Reply) else None,
            )
        if not isinstance(routed, OwnerCommand | ObligationDecision):
            raise PaError(ErrorCategory.INVALID_INPUT, "not an owner command")
        handled = self._handler.handle(self.ctx, routed, now)
        return LocalResult(handled.reply, declined=handled.refused)

    def _memory_request(self, request: MemoryRequest) -> LocalResult:
        """The same service as Telegram, on the CLI channel. The listing is said by the voice when
        it is on; a record line (forget, pin, unpin) and a refusal are code's."""
        reply = self.memory.handle(self.ctx, request.action.value, request.argument)
        text = reply.text
        if reply.listing and self._memory_voice is not None:
            text = self._memory_voice(text) or text
        refused = None
        if reply.refused:
            refused = (reply.category or ErrorCategory.INVALID_INPUT).value
        return LocalResult(text, refused, kind=ReplyKind.MEMORY)

    def _tools_request(self, request: ToolsRequest, language: str | None = "en") -> LocalResult:
        """The same service as Telegram, on the CLI channel. A disconnect answers with its code so
        the caller can put a y/N to the owner and then send `/sources confirm <code>`; the terminal
        never has to show the code."""
        binding = Binding(self.ctx.owner_id, _HANDLE, self._chat_id)
        reply = self.tools.handle(
            self.ctx, request.action, request.argument, binding=binding, language=language
        )
        refused = ErrorCategory.INVALID_INPUT.value if reply.shape is ReplyShape.REFUSED else None
        return LocalResult(
            reply.text,
            refused,
            kind=ReplyKind.TOOLS,
            confirm_code=reply.code,
            item_id=reply.item_id,
        )

    def _sites_request(self, request: SitesRequest) -> LocalResult:
        """The same service and the same grammar as Telegram. The caller is this computer's owner
        on the CLI channel; a refusal keeps its typed category."""
        reply = self.sites.handle(SitesCaller(self.ctx, self._chat_id), request.argument)
        if reply.kind is SitesReplyKind.REFUSED:
            category = None if reply.category is None else reply.category.value
            return LocalResult(
                reply.text, category or ErrorCategory.INVALID_INPUT.value, kind=ReplyKind.SITES
            )
        return LocalResult(
            reply.text, kind=ReplyKind.SITES, confirm_code=reply.code, item_id=reply.item_id
        )

    def _converse(self, request: ConversationRequest) -> LocalResult:
        if self._conversation is None:  # as the Telegram loop without a conversation
            return LocalResult(
                no_conversation(request.action.value),
                kind=ReplyKind.CONVERSATION,
                nothing_to_do=True,
            )
        reply = self._conversation.handle(self.ctx, request.action)
        return LocalResult(
            reply.text,
            None if reply.category is None else reply.category.value,
            kind=ReplyKind.CONVERSATION,
            nothing_to_do=reply.nothing_to_do,
        )

    def confirm_pending(self) -> list[str]:
        """Put the confirmations the last answer asked for to the owner (a `y/N` prompt) and
        return the line of each. Called by the caller after it has shown the answer."""
        ask = self._ask
        return ask.confirm_pending() if isinstance(ask, ConfirmingAskPort) else []

    def stop_running(self) -> str | None:
        """`/stop` through the running app (H3); None: no `john run`, use the local path."""
        found = getattr(self._ask, "stop", None)
        return None if found is None else found()

    def stop_waiting(self) -> None:
        """Esc or Ctrl-C ended the wait: tell an ask path that waits on the app API."""
        stop = getattr(self._ask, "stop_waiting", None)
        if stop is not None:
            stop()

    def approve_by_id(self, action_id: str, *, deny: bool = False) -> str | None:
        """Approve or deny through the running app (H2a); None: use the local path."""
        found = getattr(self._ask, "approve", None)
        return None if found is None else found(action_id, deny=deny)

    def late_answers(self) -> list[str]:
        """Answers of questions the owner stopped waiting for, read once."""
        late = getattr(self._ask, "late_answers", None)
        return [] if late is None else late()

    def _question(
        self, text: str, on_activity: Callable[[str, str | None], None] | None = None
    ) -> str:
        if self._ask is None or not self._ask.available:
            return HELP_TEXT  # nothing to ask against: what Telegram answers without a model
        ask = self._ask
        if on_activity is not None and getattr(ask, "reports_activity", False):
            return cast(ReportingAskPort, ask).answer(text, on_activity=on_activity)
        return ask.answer(text)

    def reissue(self, action_id: str) -> ReissuedApproval:
        """A new one-use approval for one action still awaiting it (CLI only, by design)."""
        return ApprovalService(self._store).reissue(self.ctx, action_id, self._clock.now())

    def now(self) -> datetime:
        return self._clock.now()
