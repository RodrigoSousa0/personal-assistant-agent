"""The John AI session as an owner channel: the same router and handler as Telegram.

`pa.channel.cli.OwnerCli` already runs `status`, `tasks`, `why`, `approve` and `deny` through the
strict router grammar and `OwnerCommandHandler` with `TrustedChannel.CLI`. It stops at
`OwnerCommand`, so `/accept` and `/dismiss` (an `ObligationDecision`) would be refused there. This
class builds the same pair and also hands decisions to the handler. Owner identity is the
constructor argument, which comes from trusted runtime configuration (`PA_RUN_OWNER` on this
computer's data directory), never from typed text: the router builds every command from the
configured owner and the handler checks it against the trusted context again.

`/correct` records its text as evidence on the control connection, so it works only when a real
control connection and the owner's entity are given (part 2 passes the Telegram connection); until
then the handler refuses it with `source_unavailable`, which the session words as such.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from pa.actions.approvals import ApprovalService, ReissuedApproval
from pa.channel.commands import OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import (
    HelpRequest,
    InMemorySeenMessages,
    ObligationDecision,
    OwnerChannelConfig,
    OwnerRouter,
)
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
from pa.memory.feedback import FeedbackService

_HANDLE = "cli"
# A name no `new_id` can produce: an accidental use fails loudly instead of writing a fact.
NO_ENTITY = EntityId("cli_has_no_correction_subject")


@dataclass(frozen=True, slots=True)
class LocalResult:
    """What the handler said. `text` is its reply, or the refusal's fixed message; `category` is
    set for a refusal."""

    text: str
    category: str | None = None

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
    ) -> None:
        self._store = store
        self._clock = clock
        self.ctx: TrustedContext = issue_trusted_context(owner, TrustedChannel.CLI, mode)
        self._config = OwnerChannelConfig(
            owner_id=owner,
            owner_handle=_HANDLE,
            control_chat_id=_HANDLE,
            control_connection_id=control_connection or ConnectionId(_HANDLE),
            channel=TrustedChannel.CLI,
        )
        # Every line is a fresh message, so replay protection has nothing to protect.
        self._router = OwnerRouter(self._config, InMemorySeenMessages(), clock)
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

    def run(self, text: str) -> LocalResult:
        """Route `text` as the owner's command and run it. A refusal is its typed category."""
        now = self._clock.now()
        message = InboundMessage(
            connection_id=self._config.control_connection_id,
            provider_message_id=f"cli_{uuid.uuid4().hex}",
            chat_id=self._config.control_chat_id,
            sender_handle=self._config.owner_handle,
            sent_at=now,
            text=text,
        )
        try:
            routed = self._router.route(message)
            if isinstance(routed, HelpRequest) or not isinstance(
                routed, OwnerCommand | ObligationDecision
            ):
                raise PaError(ErrorCategory.INVALID_INPUT, "not an owner command")
            return LocalResult(self._handler.handle(self.ctx, routed, now).reply)
        except PaError as exc:
            return LocalResult(str(exc), exc.category.value)

    def reissue(self, action_id: str) -> ReissuedApproval:
        """A new one-use approval for one action still awaiting it (CLI only, by design)."""
        return ApprovalService(self._store).reissue(self.ctx, action_id, self._clock.now())

    def now(self) -> datetime:
        return self._clock.now()
