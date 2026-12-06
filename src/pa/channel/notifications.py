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

**Never twice (security review).** A crash between a send and `jobs.complete` leaves the job
leased, and the next pass leases it again, perhaps beside new ones. Before it decides between
singles and a digest, a pass therefore asks, for each job, whether its reminder already went out:
under the job's own intent (`reminder:<key>`) or inside a digest (a per-job record in
`owner_command_receipts`, keyed on the job and the digest's intent, written before the digest is
proposed). A reminder that is confirmed is completed as `already_handled`, one that is `unknown`
or in flight is completed as `unknown`, and neither is listed or sent again. A refused
(`known_not_sent`) one is still owed, and goes into the next message.

**Erasure.** A digest names tasks by ID, kind and due day, so it is its own template
(`reminder_digest`): the outbox keeps no copy of it once it has settled, and it cites the source
events its members rest on, so erasing one of them cancels a pending digest and strips a refused
one (`erase_action_payloads`, migration 011). A member whose source is gone is left out.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, NoticeButton, new_button_token, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService, ProposedAction
from pa.channel.owner_text import GLYPHS, Mark, Marker, Styled, StyledBuilder, label, task_handle
from pa.channel.phone_link import phone_task_link
from pa.channel.previews import digest_item, render_reminder_digest, render_reminder_text
from pa.channel.quiet_hours import QuietHours, is_urgent
from pa.channel.result_lines import one_line
from pa.core.canonical import stable_key
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId, ObligationId, OwnerId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ArgumentName,
    ArgumentValue,
    CapabilityId,
    ConnectionState,
    DispatchOutcome,
    DispatchResult,
    EvidenceRef,
    Job,
    JobKind,
    JobState,
    Obligation,
    ObligationState,
    RetentionState,
    TrustedContext,
    logical_effect_key,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.jobs import JobRepository
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.obligations.reminders import is_follow_up_job, is_late, is_waiting_job, was_due_forms

LEASE_FOR = timedelta(minutes=5)
MAX_ATTEMPTS = 3
# More than this many deliverable reminders in one pass become one digest message.
DIGEST_AFTER = 3
# Jobs leased per pass. It is also the number of lines one digest holds (about 105 characters
# each, inside the 2,000-character limit of a payload argument).
MAX_PASS_JOBS = 15
REMINDER_DIGEST_TEMPLATE = "reminder_digest"
# The briefing's per-item follow-up (it reuses the new-task notice). Kept here, not in
# `pa.channel.briefing`, so the Telegram channel can name it without importing the briefing's
# model stack at CLI start-up.
FOLLOW_UP_TEMPLATE = "briefing_item"
# Notice states that mean the reminder went out, or may have: it is never listed or sent again.
_SENT_STATES = frozenset({ActionState.CONFIRMED, ActionState.UNKNOWN, ActionState.DISPATCHING})
_MEMBER = "digest_member\x1f"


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
    # Reminders that are not urgent and came due inside quiet hours (D6.9): handed back as
    # pending, due when the window ends. Not delivered, not lost, not counted as deferred.
    quiet_held: int = 0


# The buttons of a reminder of one task: finish it, hear about it later, see why.
REMINDER_BUTTONS = (ButtonKind.DONE, ButtonKind.LATER, ButtonKind.WHY)
# The follow-up of a task that waits for someone else has no "later": a snooze is for a task on the
# owner's list, and the notice itself asks whether to take it back.
FOLLOW_UP_BUTTONS = (ButtonKind.DONE, ButtonKind.WHY)


def render_follow_up_text(obligation: Obligation, phone_link: str | None = None) -> Styled:
    """The follow-up notice of a task that waits for someone else (AD-37 section 2): the task, a
    question whether it is still waiting, and the two commands that answer it, as code. Nothing
    changes state by itself; the owner answers with `/resume` or `/done`.

        ⏳ Book the flights
        Still waiting?
        /resume #859af5  /done #859af5
    """
    handle = task_handle(obligation.obligation_id)
    builder = StyledBuilder().add(f"{GLYPHS[Marker.PROGRESS][0]} ")
    builder.add(one_line(obligation.title), Mark.STRONG)
    builder.add(f"\n{label('still_waiting')} {label('follow_up_hint')}\n")
    builder.add(f"/resume {handle}", Mark.CODE).add("  ").add(f"/done {handle}", Mark.CODE)
    if phone_link:
        builder.add(f"\n{label('on_your_phone')}: {phone_link}")
    return builder.build()


def notice_buttons(
    owner_id: OwnerId, intent_key: str, kinds: tuple[ButtonKind, ...]
) -> tuple[NoticeButton, ...]:
    """The buttons of the notice stored under `intent_key`. The token is a hash of the owner, the
    intent and the kind, so proposing the same notice again builds the same payload and finds the
    stored action (`new_button_token`). Never used for a confirmation: its token is issued."""
    return tuple(NoticeButton(kind, new_button_token(owner_id, intent_key, kind)) for kind in kinds)


def notify_owner_payload(
    owner_id: OwnerId,
    *,
    target: str,
    text: str,
    template: str = "reminder",
    obligation_id: ObligationId | None = None,
    obligation_revision: int | None = None,
    format: str | None = None,
) -> ActionPayload:
    """The typed `notify_owner` payload. `target` is trusted configuration (the owner's own
    control chat), never a value from a model or a source. `format` is the compact span list of
    `owner_text.encode_format`, code-built; without it the payload is what it always was."""
    spec = spec_for(CapabilityId.NOTIFY_OWNER)
    arguments: dict[ArgumentName, ArgumentValue] = {"template": template, "text": text}
    if format:
        arguments["format"] = format
    return ActionPayload(
        owner_id=owner_id,
        capability=CapabilityId.NOTIFY_OWNER,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=target,
        arguments=arguments,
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
    quiet: QuietHours | None = None,
    data_dir: Path | None = None,
) -> ReminderReport:
    """Deliver every reminder job that is due now, then report what happened to each.

    One job's failure never stops the pass: a typed gateway error on a job is counted as
    `failed`, the job is completed as failed if this worker still holds its lease, and the next
    job is tried. An action left `unknown` is never sent again from here.

    `quiet` (D6.9): inside quiet hours a reminder is held until the window ends unless its task
    is due before then (`is_urgent`). Holding moves the pending job's time, so a crash at any
    point leaves it durable and the one notice still goes out once.

    `data_dir` lets a single-task reminder end with the "On your phone" link (`phone_link`); None
    never adds one. A digest stands for several tasks and never carries it.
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
            or obligation.revision != job.obligation_revision
            or not _deliverable_in(obligation.state, job.dedupe_key)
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

    # What already went out (a crash left its job leased) is completed, not sent again.
    remaining: list[_Due] = []
    for item in due:
        went = _went_out(store, ctx, adapter, item)
        if went is None:
            remaining.append(item)
        else:
            finish(item.job, went)
    due = remaining

    quiet_held = 0
    if quiet is not None and due and quiet.contains(clock.now()):
        due, quiet_held = _hold_for_quiet(store, ctx, quiet, worker_id, clock.now(), due)

    # A follow-up asks the owner a question and names two commands, which a digest line (kind and
    # day only) cannot carry, so it is always sent on its own and never counts towards a digest.
    follow_ups = [item for item in due if is_follow_up_job(item.job.dedupe_key)]
    due = [item for item in due if not is_follow_up_job(item.job.dedupe_key)]

    cited: list[EvidenceRef] = []
    if len(due) > DIGEST_AFTER:
        due, cited = _sources_of(store, ctx, due, finish)

    if len(due) > DIGEST_AFTER:
        try:
            outcome = _send_digest(ctx, store, actions, outbox, adapter, clock, due, cited)
        except PaError:
            outcome = ("failed", JobState.FAILED)
        for item in due:
            finish(item.job, outcome)
        if outcome[0] == "delivered":
            digests += 1
            late += sum(1 for item in due if item.late)
        singles = follow_ups
    else:
        singles = [*due, *follow_ups]
    for item in singles:
        if send_hold(adapter) is not None:
            held = True  # the rest keep their leases and are looked at after the hold
            break
        try:
            outcome = _send_single(ctx, store, actions, outbox, adapter, clock, item, data_dir)
        except PaError:
            outcome = ("failed", JobState.FAILED)
        finish(item.job, outcome)
        if outcome[0] == "delivered" and item.late:
            late += 1
    return ReminderReport(**counts, late=late, digests=digests, held=held, quiet_held=quiet_held)


def _deliverable_in(state: ObligationState, dedupe_key: str) -> bool:
    """Whether a reminder job may be delivered for a task in `state`. A task on the owner's list
    (`active`) delivers every reminder of its revision. One that waits for someone else delivers
    only its follow-up and the reminders the owner asked for with `/remind`; the derived and
    snoozed reminders of any revision are not (AD-37 section 2). No other state delivers one."""
    if state is ObligationState.ACTIVE:
        return True
    return state is ObligationState.WAITING_EXTERNAL and is_waiting_job(dedupe_key)


def _hold_for_quiet(
    store: Store,
    ctx: TrustedContext,
    quiet: QuietHours,
    worker_id: str,
    now: datetime,
    due: list[_Due],
) -> tuple[list[_Due], int]:
    """Hand every non-urgent reminder back as pending, due when quiet hours end; keep the urgent
    ones. The job keeps its dedupe key and attempt count, so nothing is dropped and the intent
    (hence the one notice) is the same when it is delivered."""
    until = quiet.next_end(now)
    urgent: list[_Due] = []
    held = 0
    for item in due:
        if is_urgent(item.obligation, quiet, now):
            urgent.append(item)
            continue
        try:
            with store.writer.transaction() as conn:
                JobRepository.defer_in(conn, ctx, item.job.job_id, worker_id, until, now)
            held += 1
        except PaError as exc:
            # The lease was lost: another worker holds the job now and decides about it.
            if exc.category is not ErrorCategory.STALE_REVISION:
                raise
    return urgent, held


def _send_single(
    ctx: TrustedContext,
    store: Store,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    item: _Due,
    data_dir: Path | None = None,
) -> _Outcome:
    """One reminder, with its lateness label when it is late.

    The label depends on the clock, so a retry can find the notice its first attempt proposed
    with the other wording. The candidates are therefore every spelling of the same reminder,
    this pass's first, and a conflict with an earlier spelling moves on to the next."""
    now = clock.now()
    # The link can appear, vanish or change between two attempts; a stored notice with other
    # content is resumed as stored by `_send_notice` (`resume_stored_notice`).
    link = phone_task_link(data_dir, item.obligation.obligation_id)
    if is_follow_up_job(item.job.dedupe_key):
        return _send_notice(
            ctx,
            store,
            actions,
            outbox,
            adapter,
            now,
            texts=[render_follow_up_text(item.obligation, phone_link=link)],
            intent_key=f"reminder:{item.job.dedupe_key}",
            pin=item.obligation,
            buttons=FOLLOW_UP_BUTTONS,
        )
    # The late label is the dated form whatever day it is: the weekday form was English, and the
    # clock-only form hid which day (D11.8).
    dated = was_due_forms(item.job.run_at)[2]
    plain = render_reminder_text(item.obligation, phone_link=link)
    current = render_reminder_text(item.obligation, was_due=dated, phone_link=link)
    ordered = [current, plain] if item.late else [plain, current]
    return _send_notice(
        ctx,
        store,
        actions,
        outbox,
        adapter,
        now,
        texts=list(dict.fromkeys(ordered)),
        intent_key=f"reminder:{item.job.dedupe_key}",
        pin=item.obligation,
        # A task that waits for someone else has no reminder to move, so no "later" button.
        buttons=(
            REMINDER_BUTTONS
            if item.obligation.state is ObligationState.ACTIVE
            else FOLLOW_UP_BUTTONS
        ),
    )


def _action_state(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    *,
    intent_key: str,
    pin: Obligation | None,
) -> ActionState | None:
    """The state of the notice stored under `intent_key` that went out or may have, else None.
    The effect key does not depend on the text, so the notice is found whatever it said."""
    probe = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text="-",
        obligation_id=None if pin is None else pin.obligation_id,
        obligation_revision=None if pin is None else pin.revision,
    )
    key = logical_effect_key(probe, intent_key)
    with store.db.reader() as conn:
        found = conn.execute(
            "SELECT state FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
            " AND effect_occurrence = 1",
            (ctx.owner_id, key),
        ).fetchall()
    states = {ActionState(row["state"]) for row in found}
    for state in (ActionState.CONFIRMED, ActionState.UNKNOWN, ActionState.DISPATCHING):
        if state in states:
            return state
    return None


def resume_stored_notice(
    ctx: TrustedContext,
    store: Store,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    now: datetime,
    *,
    intent_key: str,
    payload: ActionPayload,
) -> tuple[ActionState, DispatchResult | None] | None:
    """The notice already stored under `intent_key`, driven on as stored; None when none is.

    A `propose` with other text answers `ambiguous` while an earlier attempt is still reserved.
    The outbox sends the stored payload, never a text guessed here. A ready notice is sent once,
    a provably unsent one is retried, and a confirmed, in-flight or unknown one is not sent
    again (the caller never reports `unknown` as delivered). Only a notice stored for this very
    connection is resumed: an action from before migration 020 has no target, and sending it
    would spend consent for one connection on another, so it stays deferred."""
    key = logical_effect_key(payload, intent_key)
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT action_id, state FROM actions WHERE owner_id = ? AND logical_effect_key = ?"
            " AND effect_occurrence = 1 AND target_connection_id = ? ORDER BY rowid",
            (ctx.owner_id, key, adapter.connection_id),
        ).fetchall()
    for row in rows:
        state, action_id = ActionState(row["state"]), ActionId(row["action_id"])
        if state is ActionState.READY:
            return state, outbox.dispatch(ctx, action_id, adapter, now)
        if state is ActionState.KNOWN_NOT_SENT:
            return state, outbox.retry_known_not_sent(ctx, action_id, adapter, now)
        if state in {ActionState.CONFIRMED, ActionState.UNKNOWN, ActionState.DISPATCHING}:
            return state, None
    return None


def _went_out(
    store: Store, ctx: TrustedContext, adapter: OwnerChannelAdapter, item: _Due
) -> _Outcome | None:
    """How a reminder that already went out is closed, or None when it is still owed: not sent,
    refused, or its notice never settled (such a notice expires on its own)."""
    states = [
        _action_state(
            store,
            ctx,
            adapter,
            intent_key=f"reminder:{item.job.dedupe_key}",
            pin=item.obligation,
        )
    ]
    prefix = f"{_MEMBER}{item.job.dedupe_key}\x1f"
    with store.db.reader() as conn:
        records = conn.execute(
            "SELECT message_key FROM owner_command_receipts"
            " WHERE owner_id = ? AND substr(message_key, 1, ?) = ?",
            (ctx.owner_id, len(prefix), prefix),
        ).fetchall()
    for record in records:
        digest_key = str(record["message_key"])[len(prefix) :]
        states.append(
            _action_state(
                store,
                ctx,
                adapter,
                intent_key=f"reminder_digest:{digest_key}",
                pin=None,
            )
        )
    sent = {state for state in states if state is not None}
    if ActionState.CONFIRMED in sent:
        return "already_handled", JobState.SUCCEEDED
    if sent:
        return "unknown", JobState.SUCCEEDED
    return None


def _source_gone(store: Store, ctx: TrustedContext, ref: EvidenceRef) -> bool | None:
    """True when the source event a task rests on is erased or retracted, False when it can be
    cited, None when it exists but is not the revision the task recorded (not citable)."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT retention, revision, provider_id, EXISTS (SELECT 1 FROM source_retractions r"
            " WHERE r.owner_id = source_events.owner_id AND r.event_id = source_events.event_id)"
            " AS retracted FROM source_events WHERE owner_id = ? AND event_id = ?",
            (ctx.owner_id, ref.source_event_id),
        ).fetchone()
    if row is None or row["retention"] != RetentionState.RETAINED.value or row["retracted"]:
        return True
    if row["revision"] != ref.revision or row["provider_id"] != ref.provider_id:
        return None
    return False


MAX_CITED = 16  # the most evidence references one proposal may carry


def _sources_of(
    store: Store,
    ctx: TrustedContext,
    due: list[_Due],
    finish: Callable[[Job, _Outcome], None],
) -> tuple[list[_Due], list[EvidenceRef]]:
    """The members whose sources still exist, and the references the digest will cite.

    A member whose source was erased or retracted is closed as stale and left out. Each member
    contributes its first citable reference, then the spare room is filled with more, so erasing
    the source of any member cancels a pending digest."""
    kept: list[_Due] = []
    per_member: list[list[EvidenceRef]] = []
    for item in due:
        usable: list[EvidenceRef] = []
        gone = False
        for ref in item.obligation.evidence:
            verdict = _source_gone(store, ctx, ref)
            if verdict:
                gone = True
                break
            if verdict is False:
                usable.append(ref)
        if gone:
            finish(item.job, ("suppressed_stale", JobState.SUCCEEDED))
            continue
        kept.append(item)
        per_member.append(usable)
    cited: dict[tuple[str, str], EvidenceRef] = {}
    for depth in range(max((len(refs) for refs in per_member), default=0)):
        for refs in per_member:
            if depth < len(refs) and len(cited) < MAX_CITED:
                cited.setdefault((refs[depth].source_event_id, refs[depth].revision), refs[depth])
    return kept, list(cited.values())


def _record_members(
    store: Store, ctx: TrustedContext, now: datetime, ordered: list[_Due], digest_key: str
) -> None:
    """Write, before the digest is proposed, which digest each job is part of. A later pass reads
    it to keep a reminder that went out in that digest from going out in another."""
    with store.writer.transaction() as conn:
        for item in ordered:
            conn.execute(
                "INSERT OR IGNORE INTO owner_command_receipts (owner_id, message_key, recorded_at)"
                " VALUES (?, ?, ?)",
                (ctx.owner_id, f"{_MEMBER}{item.job.dedupe_key}\x1f{digest_key}", to_text(now)),
            )


def _send_digest(
    ctx: TrustedContext,
    store: Store,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    due: list[_Due],
    cited: list[EvidenceRef],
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
    _record_members(store, ctx, clock.now(), ordered, key)
    return _send_notice(
        ctx,
        store,
        actions,
        outbox,
        adapter,
        clock.now(),
        texts=[text],
        intent_key=f"reminder_digest:{key}",
        pin=None,
        template=REMINDER_DIGEST_TEMPLATE,
        evidence=tuple(cited),
    )


def _send_notice(
    ctx: TrustedContext,
    store: Store,
    actions: ActionService,
    outbox: Outbox,
    adapter: OwnerChannelAdapter,
    now: datetime,
    *,
    texts: list[Styled],
    intent_key: str,
    pin: Obligation | None,
    template: str = "reminder",
    evidence: tuple[EvidenceRef, ...] = (),
    buttons: tuple[ButtonKind, ...] = (),
) -> _Outcome:
    """Propose the notice under `intent_key` and dispatch it, then say what became of it.

    `texts` are the wordings of one reminder, preferred first. Only a conflict (`ambiguous`:
    the same intent exists with other content) moves on to the next one."""
    proposed: ProposedAction | None = None
    state: ActionState | None = None
    result: DispatchResult | None = None
    # Every wording with its buttons first, then without them: a notice proposed before buttons
    # existed (or by a build that sent none) has the same intent and other content, and is
    # resumed as it was stored instead of being deferred until it expires.
    # The same wording without its style comes next: a notice stored by a build before `format`
    # existed has the same intent and other content (D11.8).
    wordings = [*texts, *(Styled(text.text) for text in texts)]
    variants = [(text, buttons) for text in wordings]
    if buttons:
        variants += [(text, ()) for text in wordings]
    for index, (text, kinds) in enumerate(variants):
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=text.text,
            template=template,
            obligation_id=None if pin is None else pin.obligation_id,
            obligation_revision=None if pin is None else pin.revision,
            format=text.format(),
        )
        if kinds:
            payload = with_buttons(payload, notice_buttons(ctx.owner_id, intent_key, kinds))
        try:
            # The notice acts on the owner's control connection: pausing or revoking it cancels
            # this reminder instead of sending it later (migration 020).
            proposed = actions.propose(
                ctx,
                payload,
                intent_key=intent_key,
                evidence=evidence,
                now=now,
                target_connection_id=ConnectionId(adapter.connection_id),
            )
            state = proposed.state
            if state is ActionState.READY:
                result = outbox.dispatch(ctx, proposed.proposal.action_id, adapter, now)
            elif state is ActionState.KNOWN_NOT_SENT:
                result = outbox.retry_known_not_sent(ctx, proposed.proposal.action_id, adapter, now)
        except PaError as exc:
            if exc.category is ErrorCategory.AMBIGUOUS:
                # A stored notice with other content (a phone link that appeared, vanished or
                # changed): resume it as stored instead of guessing its text.
                try:
                    resumed = resume_stored_notice(
                        ctx, store, outbox, adapter, now, intent_key=intent_key, payload=payload
                    )
                except PaError as inner:
                    return _refused(inner)
                if resumed is not None:
                    state, result = resumed
                    break
                if index + 1 < len(variants):
                    continue
            return _refused(exc)
        break
    if state is None:  # unreachable: the loop either proposes, resumes or returns
        return "failed", JobState.FAILED

    if result is None:
        # Already confirmed, in flight or unresolved: nothing to send from here.
        confirmed = state is ActionState.CONFIRMED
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
