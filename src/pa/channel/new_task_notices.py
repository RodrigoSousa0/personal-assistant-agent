"""The owner is told once when a message becomes an obligation (D3.14b item 6).

Triage never sends anything. The supervisor's outbox pass calls `deliver_new_task_notices`, which
finds the owner's obligations that were created recently and have no notice yet, and sends each
one content-minimal `notify_owner` message through the ordinary effects gateway: `ActionService`
proposes it, `Outbox` dispatches it, the receipt verifier checks it. Nothing here talks to
Telegram directly and nothing opens a model call, so a stopped model never delays a notice.

Idempotence. The intent key names the obligation and the revision it was noticed at, and the scan
leaves out every obligation that already has a `new_task` notice, so a re-delivered source
message (which only links to the existing obligation), a restart or a second pass sends nothing
new. A notice that is `ready` or `known_not_sent` is still found, so a crash between proposing
and sending, or a provably unsent message, is retried (at most `MAX_ATTEMPTS` times). An
`unknown` outcome is never sent again.

The look-back bounds the scan: an obligation older than `LOOKBACK` is not announced late, because
the reminder digest and `/tasks` already cover it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from pa.actions.adapters import OwnerChannelAdapter
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.notifications import MAX_ATTEMPTS, notify_owner_payload
from pa.channel.previews import render_new_task_notice
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionState,
    DispatchOutcome,
    LinkOutcome,
    ObligationState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store

NEW_TASK_TEMPLATE = "new_task"
LOOKBACK = timedelta(hours=24)
MAX_PER_PASS = 10

_FIND = (
    "SELECT o.obligation_id FROM obligations o JOIN obligation_events e"
    " ON e.owner_id = o.owner_id AND e.obligation_id = o.obligation_id AND e.reason = ?"
    " WHERE o.owner_id = ? AND o.state IN (?, ?) AND e.recorded_at >= ?"
    # An obligation whose source the owner erased is not announced: its text is gone.
    " AND NOT EXISTS (SELECT 1 FROM obligation_redactions d WHERE d.owner_id = o.owner_id"
    " AND d.obligation_id = o.obligation_id)"
    " AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.owner_id = o.owner_id"
    " AND a.obligation_id = o.obligation_id AND a.capability = 'notify_owner'"
    " AND json_extract(a.payload_json, '$.arguments.template') = ?"
    # Still to send: proposed but not dispatched, or provably not sent (bounded retries).
    " AND NOT (a.state IN (?, ?) AND a.attempts < ?))"
    " ORDER BY e.recorded_at, o.obligation_id LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class NewTaskReport:
    """Counts only; never an ID or any text."""

    delivered: int = 0
    unknown: int = 0
    known_not_sent: int = 0
    deferred: int = 0
    failed: int = 0
    skipped_recovery: bool = False


def deliver_new_task_notices(
    ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
) -> NewTaskReport:
    """Send the notice for every obligation created in the look-back that has none yet. One
    obligation's failure never stops the pass. Blocking: call it from a worker thread."""
    if store.recovery.is_recovering():
        return NewTaskReport(skipped_recovery=True)  # nothing is sent during a recovery fence
    now = clock.now()
    with store.db.reader() as conn:
        found = conn.execute(
            _FIND,
            (
                LinkOutcome.CREATED.value,
                ctx.owner_id,
                ObligationState.PROPOSED.value,
                ObligationState.ACTIVE.value,
                to_text(now - LOOKBACK),
                NEW_TASK_TEMPLATE,
                ActionState.READY.value,
                ActionState.KNOWN_NOT_SENT.value,
                MAX_ATTEMPTS,
                MAX_PER_PASS,
            ),
        ).fetchall()
    obligations = ObligationRepository(store.db)
    actions = ActionService(store)
    outbox = Outbox(store)
    counts = {"delivered": 0, "unknown": 0, "known_not_sent": 0, "deferred": 0, "failed": 0}
    for row in found:
        obligation = obligations.get_obligation(ctx, row["obligation_id"])
        if obligation is None:
            continue
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=render_new_task_notice(obligation),
            template=NEW_TASK_TEMPLATE,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        try:
            proposed = actions.propose(
                ctx,
                payload,
                intent_key=f"new_task:{obligation.obligation_id}:{obligation.revision}",
                now=now,
                target_connection_id=ConnectionId(adapter.connection_id),
            )
            if proposed.state is ActionState.READY:
                result = outbox.dispatch(ctx, proposed.proposal.action_id, adapter, now)
            elif proposed.state is ActionState.KNOWN_NOT_SENT:
                result = outbox.retry_known_not_sent(ctx, proposed.proposal.action_id, adapter, now)
            else:
                continue  # confirmed, in flight or unresolved: nothing to send from here
        except PaError as exc:
            if exc.category in {
                ErrorCategory.SOURCE_UNAVAILABLE,  # the control connection is not active
                ErrorCategory.KNOWN_NOT_SENT,  # held by recovery: nothing was written
            }:
                counts["deferred"] += 1
            else:
                counts["failed"] += 1
            continue
        if result.outcome is DispatchOutcome.CONFIRMED:
            counts["delivered"] += 1
        elif result.outcome is DispatchOutcome.UNKNOWN:
            counts["unknown"] += 1
        else:
            counts["known_not_sent"] += 1
    return NewTaskReport(
        delivered=counts["delivered"],
        unknown=counts["unknown"],
        known_not_sent=counts["known_not_sent"],
        deferred=counts["deferred"],
        failed=counts["failed"],
    )
