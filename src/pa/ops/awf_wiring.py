"""The process wiring of learned action workflows (AD-35, D7.6w): the real runner, index, offers
and learned-notice notifier that `pa.app` hands to `build_action_workflow_services`.

Two things are late-bound because the process builds them in the other order: the chat
environment the check pass reads through (the services are built first and the environment holds
them), and the open Telegram channel (it is opened, and reopened, by the supervisor).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from pydantic_ai.models import Model

from pa.action_workflows.commands_service import WorkflowCommands
from pa.action_workflows.invoker import LiveInvoker, read_only_invoker
from pa.action_workflows.memory import AwfIndex
from pa.action_workflows.offers import HeldOffers
from pa.action_workflows.runner import StepRunner
from pa.action_workflows.services import ActionWorkflowServices, build_action_workflow_services
from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.actions.adapters import OwnerChannelAdapter
from pa.agents.chat_tools import ChatEnv
from pa.channel.action_workflow_notices import TelegramAwfNotices
from pa.channel.skill_confirm import SkillUndos
from pa.core.action_workflows import StoredActionWorkflow
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.conversation import CLI_CHAT_ID

if TYPE_CHECKING:
    from pa.ops.ask_compose import ChatParts
    from pa.ops.runtime import OwnerChannelPort
    from pa.web.commands import SitesService

_LOG = logging.getLogger(__name__)


async def _inline[T](fn: Callable[[], T]) -> T:
    return fn()


class Notices(Protocol):
    def present(
        self, code: str | None, stored: StoredActionWorkflow, language: str | None = None
    ) -> ErrorCategory | None: ...


NoticesFactory = Callable[[TrustedContext, Store, OwnerChannelAdapter, Clock], Notices]


@dataclass(slots=True)
class ChannelRef:
    """The open owner channel, set by the supervisor each time the workflow step looks."""

    port: OwnerChannelPort | None = None


class LateCheckingIndex(AwfIndex):
    """The `awf:` index that also holds the chat environment, bound after construction (`bind`). The
    check pass finds its read source on the index; an unbound one is a typed refusal, never a
    silent skip."""

    def __init__(
        self, store: Store, workflows: SqliteActionWorkflowStore, clock: Clock, model: Model
    ) -> None:
        super().__init__(store, workflows, clock)
        self._model = model
        self._env: ChatEnv | None = None

    def bind(self, env: ChatEnv) -> None:
        self._env = env

    def bind_parts(
        self,
        parts: ChatParts,
        *,
        clock: Clock,
        store: Store,
        owner: OwnerId,
        control_connection_id: ConnectionId,
        owner_entity: EntityId,
        sites: SitesService,
    ) -> None:
        """Bind the environment `parts` makes. The check only reads, so it needs no transport:
        its reads run inline (the terminal session does the same). Binding twice keeps the first."""
        if self._env is not None:
            return
        agent = parts.agent(
            self._model,
            clock,
            store,
            owner_id=owner,
            control_connection_id=control_connection_id,
            control_chat_id=CLI_CHAT_ID,
            owner_entity=owner_entity,
            blocking=_inline,
            sites=sites,
        )
        self.bind(agent.env)

    def reader(self, ctx: TrustedContext, sent_at: datetime) -> LiveInvoker:
        if self._env is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the check has no chat environment")
        return read_only_invoker(self._env, ctx, sent_at=sent_at, model=self._model)


class AwfNotifier:
    """Satisfies `offers.LearnedNotifier`. Telegram and a terminal turn are told on the open
    Telegram channel (a terminal turn has no sink of its own: its session is synchronous). The
    app shows the held item itself, so it needs nothing sent. Nothing open: the item, or
    `/workflows`, carries it."""

    def __init__(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: Clock,
        channel: ChannelRef,
        notices: NoticesFactory = TelegramAwfNotices,
    ) -> None:
        self._ctx = ctx
        self._store = store
        self._clock = clock
        self._channel = channel
        self._notices = notices

    def present(
        self, stored: StoredActionWorkflow, asked_in: OwnerInterface, token: str | None
    ) -> None:
        port = self._channel.port
        if asked_in is OwnerInterface.APP or port is None:
            return
        adapter: OwnerChannelAdapter = port.adapter
        failed = self._notices(self._ctx, self._store, adapter, self._clock).present(token, stored)
        if failed is not None:
            _LOG.warning("action workflow notice not sent (%s)", failed.value)


@dataclass(frozen=True, slots=True)
class WiredWorkflows:
    services: ActionWorkflowServices
    index: LateCheckingIndex
    channel: ChannelRef
    commands: WorkflowCommands


def wire_action_workflows(
    store: Store,
    clock: Clock,
    *,
    undos: SkillUndos,
    model: Model,
    ctx: TrustedContext,
    notices: NoticesFactory = TelegramAwfNotices,
) -> WiredWorkflows:
    """Services for a personal-mode process. `undos` is the one book the desk and the Telegram tap
    handler share. The caller binds the chat environment (`index.bind`) once it has built it."""
    channel = ChannelRef()
    index = LateCheckingIndex(store, SqliteActionWorkflowStore(store, clock), clock, model)
    services = build_action_workflow_services(
        store,
        clock,
        index=index,
        offers=HeldOffers(undos, undos.workflows, AwfNotifier(ctx, store, clock, channel, notices)),
        runner=StepRunner(),
    )
    commands = WorkflowCommands(services.store, services.lifecycle, services.offers)
    return WiredWorkflows(services, index, channel, commands)
