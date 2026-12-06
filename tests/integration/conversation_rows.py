"""Stores an owner message and John's reply to it, for tests that need a finished exchange.

Production stores the two separately (`record_owner_message`, then `record_reply`).
"""

from __future__ import annotations

from datetime import datetime

from pa.core.models import TrustedContext
from pa.memory.conversation import ConversationLog, Turn


def record_exchange(
    log: ConversationLog,
    ctx: TrustedContext,
    *,
    connection_id: str,
    chat_id: str,
    provider_message_id: str,
    text: str,
    reply: str,
    sent_at: datetime | None = None,
    cited: tuple[str, ...] = (),
    plan: dict[str, object] | None = None,
) -> tuple[Turn, Turn]:
    owner_turn = log.record_owner_message(
        ctx,
        connection_id=connection_id,
        chat_id=chat_id,
        provider_message_id=provider_message_id,
        text=text,
        sent_at=sent_at,
    )
    answer = log.record_reply(ctx, owner_turn, reply, cited=cited, plan=plan)
    assert answer is not None
    return owner_turn, answer
