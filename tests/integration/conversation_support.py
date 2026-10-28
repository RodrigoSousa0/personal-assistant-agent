"""Shared synthetic world for the conversation-memory tests (D4.11b): two owners, each with a
control connection, a virtual clock, the conversation log and the owner's own entity.

Names, handles and message texts are synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.store import Store, open_store
from pa.memory.conversation import ConversationLog, Turn
from pa.memory.identity import IdentityService

OWNER = OwnerId("owner_chat_a")
OTHER = OwnerId("owner_chat_b")
CONTROL_CONN = ConnectionId("conn_chat_control_a")
OTHER_CONN = ConnectionId("conn_chat_control_b")
CONTROL_CHAT = "chat_owner_control"
T0 = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)


def owner_ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


@dataclass(slots=True)
class ChatWorld:
    store: Store
    clock: VirtualClock
    log: ConversationLog
    ctx: TrustedContext
    other_ctx: TrustedContext
    owner_entity: EntityId
    _next: int = 0

    def say(
        self,
        text: str,
        *,
        ctx: TrustedContext | None = None,
        message_id: str | None = None,
        advance: timedelta = timedelta(seconds=30),
    ) -> Turn:
        """The owner sends `text` in the control chat; the clock moves on afterwards."""
        use = ctx or self.ctx
        self._next += 1
        turn = self.log.record_owner_message(
            use,
            connection_id=OTHER_CONN if use.owner_id == OTHER else CONTROL_CONN,
            chat_id=CONTROL_CHAT,
            provider_message_id=message_id or f"tg_{self._next}",
            text=text,
        )
        self.clock.advance(advance)
        return turn


def build_chat_world(tmp_path: Path) -> ChatWorld:
    store = open_store(tmp_path / "pa.db")
    for owner, conn_id in ((OWNER, CONTROL_CONN), (OTHER, OTHER_CONN)):
        store.connections.register_connection(
            owner_ctx(owner),
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_control",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    clock = VirtualClock(T0)
    entity = IdentityService(store, clock).create_entity(owner_ctx(), "Synthetic Owner")
    return ChatWorld(
        store=store,
        clock=clock,
        log=ConversationLog(store, clock),
        ctx=owner_ctx(),
        other_ctx=owner_ctx(OTHER),
        owner_entity=entity.entity_id,
    )
