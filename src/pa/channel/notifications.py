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

from pa.actions.adapters import OwnerChannelAdapter
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService
from pa.channel.previews import render_reminder_text
from pa.core.clock import Clock
from pa.core.ids import ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    CapabilityId,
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


class _Tally:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def add(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1

    def report(self) -> ReminderReport:
        return ReminderReport(**self.counts)


def deliver_due_reminders(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    worker_id: str,
) -> ReminderReport:
    """Deliver every reminder job that is due now, then report what happened to each."""
    actions = ActionService(store)
    outbox = Outbox(store)
    obligations = ObligationRepository(store.db)
    tally = _Tally()

    def finish(job: Job, state: JobState) -> None:
        store.jobs.complete(ctx, job.job_id, worker_id, state, clock.now())

    while True:
        job = store.jobs.lease_next(
            ctx, worker_id, clock.now(), LEASE_FOR, kinds={JobKind.OBLIGATION_REMINDER}
        )
        if job is None:
            break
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
            tally.add("suppressed_stale")
            finish(job, JobState.SUCCEEDED)
            continue

        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=render_reminder_text(obligation),
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        result: DispatchResult | None = None
        try:
            proposed = actions.propose(
                ctx, payload, intent_key=f"reminder:{job.dedupe_key}", now=now
            )
            action_id = proposed.proposal.action_id
            if proposed.state is ActionState.READY:
                result = outbox.dispatch(ctx, action_id, adapter, now)
            elif proposed.state is ActionState.KNOWN_NOT_SENT:
                result = outbox.retry_known_not_sent(ctx, action_id, adapter, now)
        except PaError as exc:
            if exc.category in {ErrorCategory.STALE_REVISION, ErrorCategory.APPROVAL_EXPIRED}:
                tally.add("suppressed_stale")
            elif exc.category is ErrorCategory.VERIFIER_FAILED:
                tally.add("verifier_failed")
            else:
                raise
            finish(job, JobState.SUCCEEDED)
            continue

        if result is None:
            # Already confirmed, in flight or unresolved: nothing to send from here.
            confirmed = proposed.state is ActionState.CONFIRMED
            tally.add("already_handled" if confirmed else "unknown")
            finish(job, JobState.SUCCEEDED)
        elif result.outcome is DispatchOutcome.CONFIRMED:
            tally.add("delivered")
            finish(job, JobState.SUCCEEDED)
        elif result.outcome is DispatchOutcome.UNKNOWN:
            tally.add("unknown")
            finish(job, JobState.SUCCEEDED)
        elif result.attempt >= MAX_ATTEMPTS:
            tally.add("failed")
            finish(job, JobState.FAILED)
        else:
            # Provably unsent: leave the lease to expire, then the gateway retries.
            tally.add("known_not_sent")
    return tally.report()
