"""The one command runner of the app API (AD-38 R4, R7, S2, N3, N5; H1c).

`CommandRunner.run` runs one line of an app or terminal session through the supervisor's own
`LocalOwnerChannel`, the same router and handlers as Telegram and the terminal, and answers with a
typed `CommandOutcome`. It lives outside `pa.appserver` because it writes: the app server may not
import `pa.actions` or `pa.web`, so the chat route reaches it through the `commands` port of
`ChatDeps`, as it reaches `connection` and `wake`.

What an API session does with a request is `held_commands.behaviour`, decided on the router's
types: run it, let the service propose it (answer with the desk item's ID, never the book code),
hold the exact request as a `command` item, or refuse it. A `lan` session runs only the fixed
read-only set. A held command runs once, when the owner decides it with an app code through the
confirmation desk, which calls `apply_held` below.

One channel is cached per (control connection, interface): the chat reference the holds are bound
to is the interface's (`john-app` or `john-cli`), and the replay store is the durable one, keyed on
the transport ID and never on text, so a replay is refused atomically and across a restart.

Nothing here reads the owner's words to decide anything, logs a line, an argument or a code, sends
to Telegram, or calls `reissue`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from pa.action_workflows.commands_service import WorkflowCommands
from pa.channel.commands import ConversationCommands
from pa.channel.held_changes import CommandApplied, ConfirmationDesk
from pa.channel.held_commands import (
    ERASING,
    HELD_REPLY,
    Behaviour,
    Decision,
    HeldCommand,
    HeldCommandKind,
    behaviour,
    lan_allows,
)
from pa.channel.inbound import MEMORY_POINTER, REFUSAL_TEXT
from pa.channel.owner_router import (
    ConversationAction,
    ConversationRequest,
    DurableSeenMessages,
    MemoryAction,
    MemoryRequest,
    SeenMessageStore,
    SitesAction,
    SitesRequest,
    SkillsAction,
    SkillsRequest,
    ToolsAction,
    ToolsRequest,
)
from pa.cli.local_channel import NO_ENTITY, LocalOwnerChannel, LocalResult, ReplyKind
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    OwnerCommand,
    OwnerCommandKind,
    OwnerInterface,
    RuntimeMode,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import APP_CHAT_ID, CLI_CHAT_ID
from pa.web.confirm import Binding

_BINDING_CHANNEL = "cli"  # the app and the terminal act as `cli` (the sites caller's channel)
LAN_ORIGIN = "lan"
_PERMISSION = REFUSAL_TEXT[ErrorCategory.PERMISSION_DENIED]
_UNAVAILABLE = REFUSAL_TEXT[ErrorCategory.SOURCE_UNAVAILABLE]


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """What one line came to. `reply` is code-written text (never the line, never a code);
    `confirmation_id` is the desk item of a held or proposed command; `replayed` says the router
    refused the transport ID as already handled."""

    executed: bool
    category: str | None
    reply: str | None
    confirmation_id: str | None = None
    replayed: bool = False


class _ApiSeen:
    """The router's replay key holds the control connection, which changes when Telegram is paired
    or unpaired. An API line is keyed on its transport ID alone (`app:<id>`, `terminal:<id>`) behind
    one fixed prefix, so a connection change never makes a replayed `client_id` look new."""

    def __init__(self, inner: SeenMessageStore) -> None:
        self._inner = inner

    def add_if_new(self, key: str) -> bool:
        return self._inner.add_if_new("api\x1f" + key.rsplit("\x1f", 1)[-1])


class CommandRunner:
    def __init__(
        self,
        store: Store,
        owner: OwnerId,
        clock: Clock,
        mode: RuntimeMode,
        *,
        desk: ConfirmationDesk,
        conversation: ConversationCommands | None,
        connection: Callable[[], ConnectionId | None],
        owner_entity: Callable[[], EntityId | None],
        seen: SeenMessageStore | None = None,
        workflows: WorkflowCommands | None = None,
    ) -> None:
        self._workflows = workflows
        self._store = store
        self._owner = owner
        self._clock = clock
        self._mode = mode
        self._desk = desk
        self._conversation = conversation
        self._connection = connection
        self._entity = owner_entity
        self._seen = _ApiSeen(
            seen if seen is not None else DurableSeenMessages(store, owner, clock)
        )
        self._channels: dict[tuple[str | None, OwnerInterface], LocalOwnerChannel] = {}
        self._lock = threading.Lock()
        desk.set_command_applier(self.apply_held)

    # --- the channel ------------------------------------------------------------------------

    @staticmethod
    def _chat_of(interface: OwnerInterface) -> str:
        return APP_CHAT_ID if interface is OwnerInterface.APP else CLI_CHAT_ID

    def _channel(self, interface: OwnerInterface) -> LocalOwnerChannel:
        """The supervisor's one channel for this interface, built on first use. The control
        connection is read now (a store read) and only `/correct` uses it; none leaves that
        command `source_unavailable`, as the terminal without a pairing."""
        connection = self._connection()
        key = (None if connection is None else str(connection), interface)
        with self._lock:
            found = self._channels.get(key)
            if found is None:
                entity = self._entity() if connection is not None else None
                found = LocalOwnerChannel(
                    self._store,
                    self._owner,
                    self._clock,
                    self._mode,
                    control_connection=connection,
                    owner_entity=entity if entity is not None else NO_ENTITY,
                    conversation=self._conversation,
                    sites=self._desk.sites,
                    tools=self._desk.tools,
                    held=self._desk.count,
                    chat_id=self._chat_of(interface),
                    seen=self._seen,
                    workflows=self._workflows,
                )
                self._channels[key] = found
            return found

    # --- one line ---------------------------------------------------------------------------

    def run(
        self,
        line: str,
        *,
        interface: OwnerInterface,
        origin: str,
        message_id: str,
        language: str | None,
        minimal: bool,
    ) -> CommandOutcome:
        """Run one line the route has already shown to be a parseable command. Blocking (the
        store): call it in a worker thread."""
        channel = self._channel(interface)
        chosen: list[Decision] = []

        def gate(routed: object) -> LocalResult | None:
            if origin == LAN_ORIGIN and not lan_allows(routed):
                return LocalResult(_PERMISSION, ErrorCategory.PERMISSION_DENIED.value)
            decision = behaviour(routed)
            if (
                isinstance(routed, OwnerCommand)
                and routed.kind is OwnerCommandKind.APPROVE
                and interface is not OwnerInterface.TERMINAL
            ):
                decision = Decision(Behaviour.REFUSE)  # the bare `/approve` is the terminal's
            chosen.append(decision)
            match decision.behaviour:
                case Behaviour.REFUSE:
                    return LocalResult(_PERMISSION, ErrorCategory.PERMISSION_DENIED.value)
                case Behaviour.HOLD:
                    command = cast(HeldCommand, decision.held)  # a HOLD always names it
                    binding = Binding(str(self._owner), _BINDING_CHANNEL, self._chat_of(interface))
                    issued = self._desk.commands.hold(binding, command, interface)
                    return LocalResult(HELD_REPLY, kind=ReplyKind.COMMAND, item_id=issued.item_id)
                case _:
                    if (
                        minimal
                        and isinstance(routed, MemoryRequest)
                        and routed.action is MemoryAction.SHOW
                    ):
                        return LocalResult(MEMORY_POINTER, kind=ReplyKind.MEMORY)
                    return None

        result = channel.run(line, message_id=message_id, gate=gate, language=language)
        decision = chosen[0] if chosen else None
        if result.replayed:
            return CommandOutcome(False, ErrorCategory.PERMISSION_DENIED.value, None, replayed=True)
        if decision is not None and decision.behaviour is Behaviour.HOLD and result.item_id:
            return CommandOutcome(False, None, HELD_REPLY, result.item_id)
        if decision is not None and decision.behaviour is Behaviour.PROPOSE:
            if result.category is not None:
                return CommandOutcome(False, result.category, result.text)
            if not result.item_id:  # a proposal with no item cannot be decided: say so, honestly
                return CommandOutcome(False, ErrorCategory.SOURCE_UNAVAILABLE.value, _UNAVAILABLE)
            return CommandOutcome(False, None, HELD_REPLY, result.item_id)
        return CommandOutcome(result.category is None, result.category, result.text)

    # --- a held command, once the owner approved it ------------------------------------------

    def apply_held(
        self,
        ctx: TrustedContext,
        command: HeldCommand,
        interface: OwnerInterface,
        language: str | None,
    ) -> CommandApplied:
        """Run the exact held request through the same channel branch Telegram's service uses.
        A typed refusal comes back as its category (the desk answers `not_applied`). After an
        erasing command the desk is swept at once, so held items that rested on what was erased
        and their app codes go before the next request (the heartbeat stays the backstop)."""
        channel = self._channel(interface)
        result = channel.apply(self._request_of(command), language=language)
        if command.kind in ERASING:
            self._desk.sweep(ctx, self._clock.now())
        return CommandApplied(result.text, result.category)

    def _request_of(self, command: HeldCommand) -> object:
        """The typed request the router would have built for this command. The message is a
        placeholder: no handler reads it, and nothing here is routed from text."""
        message = InboundMessage(
            connection_id=ConnectionId(_BINDING_CHANNEL),
            provider_message_id=f"held_{command.kind.value}",
            chat_id=_BINDING_CHANNEL,
            sender_handle=_BINDING_CHANNEL,
            sent_at=self._clock.now(),
            text=f"held {command.kind.value}",
        )
        match command.kind:
            case HeldCommandKind.FORGET_CHAT:
                return ConversationRequest(ConversationAction.FORGET_CONFIRM, message)
            case HeldCommandKind.FORGET_NOTE:
                return MemoryRequest(MemoryAction.FORGET_CONFIRM, command.argument, message)
            case HeldCommandKind.FORGET_NOTE_MESSAGES:
                return MemoryRequest(MemoryAction.FORGET_SOURCES_CONFIRM, command.argument, message)
            case HeldCommandKind.SKILL_ENABLE:
                return SkillsRequest(message, SkillsAction.ENABLE, command.argument)
            case HeldCommandKind.SKILLS_LEARNING_ON:
                return SkillsRequest(message, SkillsAction.LEARNING, "on")
            case HeldCommandKind.SITES_REFRESH:
                argument = "refresh" + (f" {command.argument}" if command.argument else "")
                return SitesRequest(SitesAction.REFRESH, argument, message)
            case HeldCommandKind.INCLUDE_SENDER:
                return ToolsRequest(ToolsAction.INCLUDE_SENDER, command.argument, message)
            case _:
                raise PaError(ErrorCategory.INVALID_INPUT, "not a held command")


__all__ = ["LAN_ORIGIN", "CommandOutcome", "CommandRunner"]
