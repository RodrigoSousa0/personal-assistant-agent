"""The one notice that tells the owner a saved routine has an updated candidate (D5.6c).

Honing and drift healing only ever store a *candidate* version. This module sends the owner one
`notify_owner` message with Accept and Dismiss buttons, through the ordinary effects path
(`ActionService` proposes, `Outbox` dispatches, the receipt verifier checks) and the same button
mechanics as an invited task. What a tap means is looked up from the stored notice, never read
from the token: the notice's `task_ref` names the workflow, the version and the first 128 bits of
the payload hash it was sent for. `ButtonTapHandler` approves exactly that stored payload (the
same `WorkflowApprovals.approve` the CLI uses, with the stored hash) or retires the candidate, and
refuses if the candidate changed, was already decided, or is not the version the notice named.

The text is written by code from IDs and counts: no page text, no model text.
"""

from __future__ import annotations

from datetime import datetime

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.notifications import notice_buttons, notify_owner_payload
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import ActionState, DispatchOutcome, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.workflows.store import StoredWorkflow

WORKFLOW_TEMPLATE = "workflow_candidate"
_PREFIX = "wf"
_HASH_CHARS = 32  # 128 bits of the payload hash: enough to bind the tap to this exact payload
_SEP = ":"


def workflow_ref(stored: StoredWorkflow) -> str:
    """`wf:<workflow id>:<version>:<hash prefix>`, at most 105 characters (a notice's task_ref
    holds 128). The workflow ID is a lowercase identifier without a colon."""
    digest = stored.payload_hash.removeprefix("sha256:")[:_HASH_CHARS]
    return _SEP.join((_PREFIX, stored.workflow.workflow_id, str(stored.workflow.version), digest))


def parse_workflow_ref(ref: str | None) -> tuple[str, int, str] | None:
    """The `(workflow id, version, hash prefix)` of a workflow notice's ref, or None for any
    other task ref. Structure only: no text of the owner or of a page is read."""
    if ref is None:
        return None
    parts = ref.split(_SEP)
    if len(parts) != 4 or parts[0] != _PREFIX or not parts[2].isdigit():
        return None
    return parts[1], int(parts[2]), parts[3]


def matches(stored: StoredWorkflow, ref: tuple[str, int, str]) -> bool:
    return (
        stored.workflow.workflow_id == ref[0]
        and stored.workflow.version == ref[1]
        and stored.payload_hash.removeprefix("sha256:").startswith(ref[2])
    )


def render_workflow_notice(stored: StoredWorkflow, origin: str | None) -> str:
    w = stored.workflow
    why = origin or "updated"
    return (
        f"A saved routine for {w.site_key} ({w.workflow_id}) has an updated version "
        f"{w.version}: {why}. Accept to use it or Dismiss to drop it. "
        f"Payload {stored.payload_hash[:19]}"
    )[:900]


def deliver_workflow_notice(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    stored: StoredWorkflow,
    origin: str | None,
) -> DispatchOutcome | None:
    """Send the notice for one candidate, once. The intent key names the workflow, the version
    and the hash prefix, so a repeat call finds the stored notice and sends nothing again; None
    means nothing was sent from here (already delivered, held, or the channel is unavailable).
    Blocking: call it from a worker thread."""
    if store.recovery.is_recovering() or send_hold(adapter) is not None:
        return None
    ref = workflow_ref(stored)
    now: datetime = clock.now()
    intent_key = f"workflow_candidate:{ref}"
    payload = with_buttons(
        notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=render_workflow_notice(stored, origin),
            template=WORKFLOW_TEMPLATE,
        ),
        notice_buttons(ctx.owner_id, intent_key, (ButtonKind.ACCEPT, ButtonKind.DISMISS)),
    )
    actions = ActionService(store)
    try:
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
            task_ref=ref,
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            return Outbox(store).dispatch(ctx, action_id, adapter, now).outcome
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            return Outbox(store).retry_known_not_sent(ctx, action_id, adapter, now).outcome
    except PaError as exc:
        if exc.category in {
            ErrorCategory.SOURCE_UNAVAILABLE,  # the control connection is not active
            ErrorCategory.KNOWN_NOT_SENT,  # held by recovery: nothing was written
        }:
            return None
        raise
    return None  # confirmed, in flight or unresolved: nothing to send from here
