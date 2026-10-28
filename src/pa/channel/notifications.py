"""Reminder delivery: due reminder jobs become owner notices through the effects gateway.

A reminder job is a durable intent to tell the owner about an obligation at a revision. This
module turns it into at most one `notify_owner` action per job (the job's dedupe key is the
intent key), dispatches it through the outbox and completes the job. It leases reminder jobs
only. A reminder whose obligation was cancelled, closed or revised since the job was created is
suppressed, so the owner is never nagged about something that changed (plan 16, backlog D6).

A crash between propose and dispatch re-leases the job; proposing again links to the same
action and dispatch continues only while it is still `ready`. An `unknown` notice is reported
and never sent a second time. A provably unsent notice (`known_not_sent`) is retried by the
gateway on a later lease, up to `MAX_ATTEMPTS`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService
from pa.channel.previews import render_reminder_text
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    DispatchResult,
    Job,
    JobKind,
    JobState,
    ObligationState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.obligations import ObligationRepository
from pa.db.store import Store

LEASE_FOR = timedelta(minutes=5)
MAX_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class ReminderReport:
    delivered: int = 0
    suppressed_stale: int = 0
    already_handled: int = 0
    known_not_sent: int = 0
    unknown: int = 0
    verifier_failed: int = 0
    failed: int = 0
    skipped_recovery: int = 0
    # The owner control connection is not active: nothing was proposed, the reminder stays due.
    deferred: int = 0
    # An equivalent action for another target connection exists (a row from before migration
    # 020): neither linked nor duplicated, the reminder is looked at again later.
    ambiguous: int = 0
    # The owner channel asked not to be used now (Telegram's flood wait, a blocked chat): the
    # pass stopped before leasing, so no job and no attempt was touched.
    held: bool = False


def notify_owner_payload(
    owner_id: OwnerId,
    *,
    target: str,
    text: str,
    template: str = "reminder",
    obligation_id: ObligationId | None = None,
    obligation_revision: int | None = None,
) -> ActionPayload:
    """The typed `notify_owner` payload. `target` is trusted configuration (the owner's own
    control chat), never a value from a model or a source."""
    spec = spec_for(CapabilityId.NOTIFY_OWNER)
    return ActionPayload(
        owner_id=owner_id,
        capability=CapabilityId.NOTIFY_OWNER,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=target,
        arguments={"template": template, "text": text},
        obligation_id=obligation_id,
        obligation_revision=obligation_revision,
        policy_revision=POLICY_REVISION,
    )


def deliver_due_reminders(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    worker_id: str,
) -> ReminderReport:
    """Deliver every reminder job that is due now, then report what happened to each.

    One job's failure never stops the pass: a typed gateway error on a job is counted as
    `failed`, the job is completed as failed if this worker still holds its lease, and the next
    job is tried. An action left `unknown` is never sent again from here.
    """
    # Recovery fence (plan 24.7): while the instance is in recovery no reminder is leased or
    # sent. Due reminders are recorded as skipped and stay pending for after the release.
    skipped = store.recovery.skip_due_reminders(ctx, clock.now())
    if skipped is not None:
        return ReminderReport(skipped_recovery=skipped)
    if send_hold(adapter) is not None:
        return ReminderReport(held=True)

    actions = ActionService(store)
    outbox = Outbox(store)
    obligations = ObligationRepository(store.db)
    counts: dict[str, int] = {}

    def handle(job: Job) -> tuple[str, JobState | None]:
        """What happened to this job and how to complete it (None: leave the lease to expire,
        so a provably unsent notice is retried on a later lease)."""
        now = clock.now()
        obligation = (
            None
            if job.obligation_id is None
            else obligations.get_obligation(ctx, job.obligation_id)
        )
        if (
            obligation is None
            or job.obligation_revision is None
            or obligation.state is not ObligationState.ACTIVE
            or obligation.revision != job.obligation_revision
        ):
            return "suppressed_stale", JobState.SUCCEEDED

        # A paused, revoked or forgotten control connection defers the reminder instead of
        # consuming it: nothing is proposed, the job keeps its lease until it expires (the
        # existing pass interval, never a tighter re-lease) and is evaluated again then, so the
        # owner still gets it after resuming. A copy already stored as an action was cancelled
        # by the connection change; the next pass proposes a new one for the new generation.
        control = store.connections.get_connection(ctx, ConnectionId(adapter.connection_id))
        if control is None or control.state is not ConnectionState.ACTIVE:
            return "deferred", None

        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=render_reminder_text(obligation),
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        result: DispatchResult | None = None
        try:
            # The notice acts on the owner's control connection: pausing or revoking it cancels
            # this reminder instead of sending it later (migration 020).
            proposed = actions.propose(
                ctx,
                payload,
                intent_key=f"reminder:{job.dedupe_key}",
                now=now,
                target_connection_id=ConnectionId(adapter.connection_id),
            )
            action_id = proposed.proposal.action_id
            if proposed.state is ActionState.READY:
                result = outbox.dispatch(ctx, action_id, adapter, now)
            elif proposed.state is ActionState.KNOWN_NOT_SENT:
                result = outbox.retry_known_not_sent(ctx, action_id, adapter, now)
        except PaError as exc:
            if exc.category in {ErrorCategory.STALE_REVISION, ErrorCategory.APPROVAL_EXPIRED}:
                return "suppressed_stale", JobState.SUCCEEDED
            if exc.category is ErrorCategory.VERIFIER_FAILED:
                return "verifier_failed", JobState.SUCCEEDED
            if exc.category is ErrorCategory.AMBIGUOUS:
                # Same intent and payload, but the stored action has no target or another one
                # (an action from before migration 020). Linking would spend consent for one
                # connection on another and a second action would duplicate the reminder, so
                # nothing is proposed. Deferred, not failed and not closed: a pending legacy
                # action expires within its lifetime (24 hours), after which the next pass
                # proposes a targeted one and the reminder is sent once; closing the job now
                # could lose a reminder whose legacy action was never dispatched.
                return "ambiguous", None
            if exc.category in {ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.KNOWN_NOT_SENT}:
                # The connection changed after the check above, or its target is held by
                # recovery: nothing was sent and the action keeps its state. Same deferral.
                return "deferred", None
            raise

        if result is None:
            # Already confirmed, in flight or unresolved: nothing to send from here.
            confirmed = proposed.state is ActionState.CONFIRMED
            return ("already_handled" if confirmed else "unknown"), JobState.SUCCEEDED
        if result.outcome is DispatchOutcome.CONFIRMED:
            return "delivered", JobState.SUCCEEDED
        if result.outcome is DispatchOutcome.UNKNOWN:
            return "unknown", JobState.SUCCEEDED
        if result.attempt >= MAX_ATTEMPTS:
            return "failed", JobState.FAILED
        # Provably unsent: leave the lease to expire, then the gateway retries.
        return "known_not_sent", None

    held = False
    while True:
        if send_hold(adapter) is not None:
            # A send in this pass met the flood wait or a blocked chat: lease nothing more, so
            # the remaining jobs keep their state and attempt count until the hold ends.
            held = True
            break
        job = store.jobs.lease_next(
            ctx, worker_id, clock.now(), LEASE_FOR, kinds={JobKind.OBLIGATION_REMINDER}
        )
        if job is None:
            break
        try:
            tag, final = handle(job)
        except PaError:
            tag, final = "failed", JobState.FAILED
        counts[tag] = counts.get(tag, 0) + 1
        if final is not None:
            try:
                store.jobs.complete(ctx, job.job_id, worker_id, final, clock.now())
            except PaError as exc:
                # The lease was lost: another worker owns the job now. Anything else is real.
                if exc.category is not ErrorCategory.STALE_REVISION:
                    raise
    return ReminderReport(**counts, held=held)
