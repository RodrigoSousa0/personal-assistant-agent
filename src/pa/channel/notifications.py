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

**After an outage (D11.3b).** Reminders that come due together because John AI was not running
are not an undifferentiated burst:

- A reminder delivered more than `LATE_AFTER` after its time ends with `(was due 08:00)`. The
  label is computed from the job's own time, so every retry can recognise the notice it sent
  earlier (`_send_notice` tries the other spellings of the same text before it gives up on a
  conflict).
- When more than three reminders are deliverable in one pass they become one digest message
  that lists each task by ID, kind and due day (typed records only, never a title). Every job is
  completed with the digest's outcome, so none is skipped and none is sent twice; a crash that
  replays the same set finds the same digest action. A pass takes at most `MAX_PASS_JOBS` jobs,
  the number one digest lists, so a longer backlog is delivered as several digests, paced one per
  pass, and nothing is dropped to make a message fit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.channel.previews import digest_item, render_reminder_digest, render_reminder_text
from pa.core.canonical import stable_key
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
    Obligation,
    ObligationState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.obligations.reminders import is_late, was_due_forms, was_due_text

LEASE_FOR = timedelta(minutes=5)
MAX_ATTEMPTS = 3
# More than this many deliverable reminders in one pass become one digest message.
DIGEST_AFTER = 3
# Jobs leased per pass. It is also the number of lines one digest holds (about 105 characters
# each, inside the 2,000-character limit of a payload argument).
MAX_PASS_JOBS = 15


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
    # How many of the delivered reminders reached the owner late (they carry "was due ...").
    late: int = 0
    # Digest messages delivered, each standing for several reminders (counted in `delivered`).
    digests: int = 0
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


@dataclass(frozen=True, slots=True)
class _Due:
    """A leased reminder whose obligation still stands."""

    job: Job
    obligation: Obligation
    late: bool


# What happened to one job (or to a whole digest) and how to complete it. `None` leaves the lease
# to expire, so a provably unsent notice is retried on a later lease.
_Outcome = tuple[str, JobState | None]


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
    late = 0
    digests = 0

    def finish(job: Job, outcome: _Outcome) -> None:
        tag, final = outcome
        counts[tag] = counts.get(tag, 0) + 1
        if final is not None:
            try:
                store.jobs.complete(ctx, job.job_id, worker_id, final, clock.now())
            except PaError as exc:
                # The lease was lost: another worker owns the job now. Anything else is real.
                if exc.category is not ErrorCategory.STALE_REVISION:
                    raise

    held = False
    leased: list[Job] = []
    while len(leased) < MAX_PASS_JOBS:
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
        leased.append(job)

    due: list[_Due] = []
    for job in leased:
        try:
            obligation = (
                None
                if job.obligation_id is None
                else obligations.get_obligation(ctx, job.obligation_id)
            )
        except PaError:
            finish(job, ("failed", JobState.FAILED))
            continue
        if (
            obligation is None
            or job.obligation_revision is None
            or obligation.state is not ObligationState.ACTIVE
            or obligation.revision != job.obligation_revision
        ):
            finish(job, ("suppressed_stale", JobState.SUCCEEDED))
            continue
        due.append(_Due(job, obligation, is_late(job.run_at, clock.now())))

    # A paused, revoked or forgotten control connection defers the reminders instead of
    # consuming them: nothing is proposed, each job keeps its lease until it expires (the
    # existing pass interval, never a tighter re-lease) and is evaluated again then, so the
    # owner still gets them after resuming. A copy already stored as an action was cancelled by
    # the connection change; the next pass proposes a new one for the new generation.
    if due:
        control = store.connections.get_connection(ctx, ConnectionId(adapter.connection_id))
        if control is None or control.state is not ConnectionState.ACTIVE:
            for item in due:
                finish(item.job, ("deferred", None))
            due = []

    if len(due) > DIGEST_AFTER:
        try:
            outcome = _send_digest(ctx, actions, outbox, adapter, clock, due)
        except PaError:
            outcome = ("failed", JobState.FAILED)
        for item in due:
            finish(item.job, outcome)
        if outcome[0] == "delivered":
            digests += 1
            late += sum(1 for item in due if item.late)
    else:
        for item in due:
            if send_hold(adapter) is not None:
                held = True  # the rest keep their leases and are looked at after the hold
                break
            try:
                outcome = _send_single(ctx, actions, outbox, adapter, clock, item)
            except PaError:
                outcome = ("failed", JobState.FAILED)
            finish(item.job, outcome)
            if outcome[0] == "delivered" and item.late:
                late += 1
    return ReminderReport(**counts, late=late, digests=digests, held=held)


def _send_single(
    ctx: TrustedContext,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    item: _Due,
) -> _Outcome:
    """One reminder, with its lateness label when it is late.

    The label depends on the clock, so a retry can find the notice its first attempt proposed
    with the other wording. The candidates are therefore every spelling of the same reminder,
    this pass's first, and a conflict with an earlier spelling moves on to the next."""
    now = clock.now()
    plain = render_reminder_text(item.obligation)
    current = render_reminder_text(item.obligation, was_due=was_due_text(item.job.run_at, now))
    others = [
        render_reminder_text(item.obligation, was_due=form)
        for form in was_due_forms(item.job.run_at)
    ]
    ordered = [current, plain, *others] if item.late else [plain, current, *others]
    return _send_notice(
        ctx,
        actions,
        outbox,
        adapter,
        now,
        texts=list(dict.fromkeys(ordered)),
        intent_key=f"reminder:{item.job.dedupe_key}",
        pin=item.obligation,
    )


def _send_digest(
    ctx: TrustedContext,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    due: list[_Due],
) -> _Outcome:
    """The reminders that came due together, as one message.

    The lines and the intent key come from the jobs alone (their time written with its date, not
    relative to today), so replaying the same set after a crash finds the same action and sends
    nothing twice. The notice is not pinned to one obligation: it stands for several."""
    ordered = sorted(due, key=lambda item: (item.job.run_at, item.job.job_id))
    text = render_reminder_digest(
        [digest_item(item.obligation, was_due_forms(item.job.run_at)[2]) for item in ordered]
    )
    key = stable_key("reminder_digest", ctx.owner_id, *(i.job.dedupe_key for i in ordered))
    return _send_notice(
        ctx,
        actions,
        outbox,
        adapter,
        clock.now(),
        texts=[text],
        intent_key=f"reminder_digest:{key}",
        pin=None,
    )


def _send_notice(
    ctx: TrustedContext,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    now: datetime,
    *,
    texts: list[str],
    intent_key: str,
    pin: Obligation | None,
) -> _Outcome:
    """Propose the notice under `intent_key` and dispatch it, then say what became of it.

    `texts` are the wordings of one reminder, preferred first. Only a conflict (`ambiguous`:
    the same intent exists with other content) moves on to the next one."""
    proposed: ProposedAction | None = None
    result: DispatchResult | None = None
    for index, text in enumerate(texts):
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=text,
            obligation_id=None if pin is None else pin.obligation_id,
            obligation_revision=None if pin is None else pin.revision,
        )
        try:
            # The notice acts on the owner's control connection: pausing or revoking it cancels
            # this reminder instead of sending it later (migration 020).
            proposed = actions.propose(
                ctx,
                payload,
                intent_key=intent_key,
                now=now,
                target_connection_id=ConnectionId(adapter.connection_id),
            )
            if proposed.state is ActionState.READY:
                result = outbox.dispatch(ctx, proposed.proposal.action_id, adapter, now)
            elif proposed.state is ActionState.KNOWN_NOT_SENT:
                result = outbox.retry_known_not_sent(ctx, proposed.proposal.action_id, adapter, now)
        except PaError as exc:
            if exc.category is ErrorCategory.AMBIGUOUS and index + 1 < len(texts):
                continue
            return _refused(exc)
        break
    if proposed is None:  # unreachable: the loop either proposes or returns
        return "failed", JobState.FAILED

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


def _refused(exc: PaError) -> _Outcome:
    """What a typed gateway error means for the reminder; an unexpected one is raised again."""
    if exc.category in {ErrorCategory.STALE_REVISION, ErrorCategory.APPROVAL_EXPIRED}:
        return "suppressed_stale", JobState.SUCCEEDED
    if exc.category is ErrorCategory.VERIFIER_FAILED:
        return "verifier_failed", JobState.SUCCEEDED
    if exc.category is ErrorCategory.AMBIGUOUS:
        # Same intent and payload, but the stored action has no target or another one (an
        # action from before migration 020). Linking would spend consent for one connection on
        # another and a second action would duplicate the reminder, so nothing is proposed.
        # Deferred, not failed and not closed: a pending legacy action expires within its
        # lifetime (24 hours), after which the next pass proposes a targeted one and the
        # reminder is sent once; closing the job now could lose a reminder whose legacy action
        # was never dispatched.
        return "ambiguous", None
    if exc.category in {ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.KNOWN_NOT_SENT}:
        # The connection changed after the check above, or its target is held by recovery:
        # nothing was sent and the action keeps its state. Same deferral.
        return "deferred", None
    raise exc
