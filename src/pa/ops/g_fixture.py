"""Fresh-state gate replays G1 and G2 (plan 13.3), CPU-only, fixture mode, fake effects.

G1, the shared loop: a selected source event becomes one evidenced obligation (a duplicate
delivery changes nothing), the scoped specialist prepares the next step without an owner
request, the owner gets a notice through the effects gateway, the due reminder is delivered
once and not again, a later source cancellation retires the obligation with no open reminder and
no further message, and an authenticated owner correction becomes the current answer. (A pending
reminder retired by cancellation is exercised by `pa fixture d5` and the D4.3 tests: here the
only reminder has already fired.)

G2, the contrasting workflows: a changed meeting and a study deadline reuse the same services.
The meeting's repair becomes an exact calendar proposal, the owner approves it with the
previewed action ID, payload hash and nonce through the owner router, the gateway dispatches it
to a fake calendar and reads it back, and only that domain receipt closes the meeting
obligation. The deadline gets an owner notice and honestly stays open: no submission receipt
exists.

Every external effect goes to an in-memory fake (owner chat, calendar). No model, network,
account or personal data is used; the specialist and triage run through scripted
`FunctionModel`s exactly as in `pa fixture d5`.
"""

from __future__ import annotations

import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import BLOCK_TITLE
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService
from pa.agents.runtime import NextStepService, recover_interrupted_specialist_claims
from pa.channel.commands import OwnerCommandHandler
from pa.channel.notifications import deliver_due_reminders, notify_owner_payload
from pa.channel.owner_router import (
    AssistantEcho,
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
    StoredSentMessages,
)
from pa.channel.previews import render_approval_request, render_reminder_text
from pa.connectors.base import InboundMessage
from pa.connectors.fixture_chat import load_fixture
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, ObligationId
from pa.core.models import (
    ActionPayload,
    ActionState,
    CapabilityId,
    Connection,
    ConnectionState,
    DispatchOutcome,
    FactAuthority,
    FactDelta,
    FactOperation,
    FeedbackCommand,
    FeedbackKind,
    JobKind,
    ObligationKind,
    ObligationState,
    OwnerCommand,
    RepairState,
    RuntimeMode,
    ScheduleWindow,
    SpecialistDomain,
    SpecialistHandoff,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from pa.obligations.service import ObligationService
from pa.ops.d5_fixture import (
    FIXTURE_NOW,
    STUDY_FIXTURE,
    _epoch,
    _triage_model,
    cancel_d5_deadline,
    fixture_role_model,
    seed_d5_workflow,
    stage_d5_source,
)

# The synthetic owner channel of `sim/fixtures/chat/d4-study.json`: trusted configuration.
_OWNER_FIXTURE = load_fixture(STUDY_FIXTURE)
OWNER_CONNECTION = ConnectionId(_OWNER_FIXTURE.connection_id)
OWNER_HANDLE = _OWNER_FIXTURE.owner_handle
CONTROL_CHAT = _OWNER_FIXTURE.control_chat_id
# The synthetic calendar the G2 move acts on; registered by the replay, never a real account.
CALENDAR_CONNECTION = ConnectionId("conn_calendar_fixture")


def _new_database(path: Path | None, prefix: str) -> Path:
    path = path or Path(tempfile.mkdtemp(prefix=prefix)) / "demo.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb"):
            pass
    except FileExistsError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "a gate replay needs a new database") from exc
    return path


def _ctx() -> TrustedContext:
    from pa.app import FIXTURE_OWNER

    return issue_trusted_context(FIXTURE_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def _startup_recovery(store: Store, ctx: TrustedContext, clock: VirtualClock) -> int:
    """What a starting worker does under exclusive admission (plan 16): stranded specialist
    claims are retired and in-flight effects become unknown. The new database holds none; the
    calls show the order, and their counts are reported."""
    return recover_interrupted_specialist_claims(store, ctx) + Outbox(store).recover_in_flight(
        ctx, clock.now()
    )


def _owner_channel(clock: VirtualClock) -> FakeOwnerChannel:
    return FakeOwnerChannel(str(OWNER_CONNECTION), CONTROL_CHAT, clock, owner_handle=OWNER_HANDLE)


def _router(store: Store, ctx: TrustedContext, clock: VirtualClock) -> OwnerRouter:
    return OwnerRouter(
        OwnerChannelConfig(ctx.owner_id, OWNER_HANDLE, CONTROL_CHAT, OWNER_CONNECTION),
        DurableSeenMessages(store, ctx.owner_id, clock),
        clock,
        sent=StoredSentMessages(store, ctx.owner_id),
    )


def _notify(
    store: Store,
    ctx: TrustedContext,
    channel: FakeOwnerChannel,
    clock: VirtualClock,
    *,
    text: str,
    template: str,
    intent_key: str,
    obligation_id: ObligationId | None,
    obligation_revision: int,
) -> tuple[ActionId, DispatchOutcome]:
    payload = notify_owner_payload(
        ctx.owner_id,
        target=CONTROL_CHAT,
        text=text,
        template=template,
        obligation_id=obligation_id,
        obligation_revision=obligation_revision,
    )
    proposed = ActionService(store).propose(
        ctx,
        payload,
        intent_key=intent_key,
        now=clock.now(),
        target_connection_id=ConnectionId(channel.connection_id),
    )
    result = Outbox(store).dispatch(ctx, proposed.proposal.action_id, channel, clock.now())
    return proposed.proposal.action_id, result.outcome


def _echoes_suppressed(store: Store, ctx: TrustedContext, channel: FakeOwnerChannel) -> bool:
    router = _router(store, ctx, VirtualClock(FIXTURE_NOW))
    echoes = channel.inbound_echoes()
    return bool(echoes) and all(isinstance(router.route(m), AssistantEcho) for m in echoes)


def _receipt_count(store: Store, ctx: TrustedContext, action_id: ActionId) -> int:
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT count(*) FROM action_receipts WHERE owner_id = ? AND action_id = ?",
            (ctx.owner_id, action_id),
        ).fetchone()[0]


def _open_reminders(store: Store, ctx: TrustedContext, obligation_id: ObligationId) -> int:
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT count(*) FROM jobs WHERE owner_id = ? AND obligation_id = ? AND kind = ?"
            " AND state IN ('pending', 'leased')",
            (ctx.owner_id, obligation_id, JobKind.OBLIGATION_REMINDER.value),
        ).fetchone()[0]


def _require(checks: dict[str, bool], gate: str) -> None:
    failed = sorted(name for name, ok in checks.items() if not ok)
    if failed:
        raise PaError(ErrorCategory.VERIFIER_FAILED, f"{gate} replay failed: {', '.join(failed)}")


async def run_g1_demo(path: Path | None = None) -> dict[str, Any]:
    """Gate G1 replay: the shared loop from one source event to an owner notice."""
    path = _new_database(path, "pa-g1-")
    ctx = _ctx()
    clock = VirtualClock(FIXTURE_NOW)
    handoff = await seed_d5_workflow(path)

    # A duplicate delivery of the same source replays the same window: no new event, job,
    # obligation or model call (the scripted model would answer, but it is never asked).
    from pa.app import run_fixture_triage

    with open_store(path) as store:
        runs_before = len(RunRepository(store.db).list_runs(ctx))
        events_before = len(store.events.list_events(ctx))
    if not await run_fixture_triage(
        path, _triage_model(ObligationKind.DEADLINE), fixture_path=STUDY_FIXTURE
    ):
        raise PaError(ErrorCategory.VERIFIER_FAILED, "duplicate delivery replay failed")

    report: dict[str, Any] = {"fixture_only": True, "gate": "G1"}
    with open_store(path) as store:
        report["recovered_at_start"] = _startup_recovery(store, ctx, clock)
        obligations = ObligationService(store)
        deadlines = [
            o for o in obligations.list_obligations(ctx) if o.kind is ObligationKind.DEADLINE
        ]
        report["obligations_after_duplicate"] = len(deadlines)
        report["duplicate_added_events"] = len(store.events.list_events(ctx)) - events_before
        report["duplicate_added_runs"] = len(RunRepository(store.db).list_runs(ctx)) - runs_before
        if len(deadlines) != 1:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "expected exactly one deadline obligation")
        obligation = deadlines[0]

        # The next step is prepared without any owner request.
        handoff = handoff.model_copy(update={"owner_epoch": _epoch(store, ctx)})
        prepared = await NextStepService(store, clock, fixture_role_model()).prepare(ctx, handoff)
        report["next_step_status"] = prepared.result.status
        report["specialist_separate"] = (
            prepared.trace.specialist_calls > 0 and prepared.trace.orchestrator_calls > 0
        )

        # Owner notice through the gateway, then its transport echo comes back.
        channel = _owner_channel(clock)
        notice_text = (
            f"{render_reminder_text(obligation)} Next step prepared "
            f"({prepared.result.status}); nothing was sent or booked."
        )
        notice, outcome = _notify(
            store,
            ctx,
            channel,
            clock,
            text=notice_text,
            template="next_step",
            intent_key=f"next-step:{prepared.preparation.proposal_id}",
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        report["notice_outcome"] = outcome.value
        report["notice_receipts"] = _receipt_count(store, ctx, notice)
        report["echo_suppressed"] = _echoes_suppressed(store, ctx, channel)

        # The derived reminder is delivered once at its due time, never twice.
        due = min(
            job.run_at
            for job in store.jobs.list_jobs(ctx)
            if job.kind is JobKind.OBLIGATION_REMINDER and job.obligation_id is not None
        )
        clock.set_wall(max(clock.now(), due))
        first = deliver_due_reminders(ctx, store, channel, clock, "g1_worker")
        again = deliver_due_reminders(ctx, store, channel, clock, "g1_worker")
        report["reminders_delivered"] = first.delivered
        report["reminders_delivered_on_repeat"] = again.delivered
        report["owner_messages_sent"] = len(channel.log)

        sent_before_cancel = len(channel.log)

    # A later source message cancels the task: no reminder stays open and nothing more is sent.
    await cancel_d5_deadline(path)
    with open_store(path) as store:
        cancelled = ObligationService(store).get_obligation(ctx, obligation.obligation_id)
        report["cancellation_retires_obligation"] = (
            cancelled is not None and cancelled.state is ObligationState.CANCELLED
        )
        report["no_open_reminder_after_cancellation"] = (
            _open_reminders(store, ctx, obligation.obligation_id) == 0
        )
        clock.advance(timedelta(days=3))
        after = deliver_due_reminders(ctx, store, channel, clock, "g1_worker")
        report["sent_after_cancellation"] = len(channel.log) - sent_before_cancel + after.delivered

        # An authenticated owner correction (style feedback from the owner channel) becomes the
        # current answer. It is staged after the last triage run on purpose: a staged source in
        # the study chat would itself be windowed and triaged by the next replay.
        subject = IdentityService(store, clock).resolve_handle(ctx, OWNER_CONNECTION, OWNER_HANDLE)
        if subject is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "synthetic owner identity missing")
        ref = stage_d5_source(
            store, ctx, OWNER_CONNECTION, "g1_style", "Owner: keep notices short."
        )
        epoch_before = _epoch(store, ctx)  # after staging: only the feedback may move it now
        FeedbackService(store, clock).apply(
            ctx,
            FeedbackCommand(
                feedback_key="g1_style",
                kind=FeedbackKind.STYLE,
                delta=FactDelta(
                    mutation_key="g1_style",
                    subject_id=subject.entity_id,
                    predicate="style.notice",
                    operation=FactOperation.ASSERT,
                    value="concise",
                    effective=TimeWindow(start=FIXTURE_NOW, uncertain=False),
                    observed_at=FIXTURE_NOW,
                    evidence=(ref,),
                    authority=FactAuthority.OWNER,
                    expected_revision=0,
                ),
            ),
        )
        answer = FactService(store, clock).query(
            ctx,
            subject.entity_id,
            "style.notice",
            valid_at=FIXTURE_NOW,
            known_at=clock.now(),
            connection_ids=(OWNER_CONNECTION,),
        )
        report["correction_is_current_answer"] = (
            len(answer.assertions) == 1 and answer.assertions[0].value == "concise"
        )
        # Every derived context built before the correction is fenced by the epoch change.
        report["correction_advances_epoch"] = _epoch(store, ctx) > epoch_before
    _require(
        {
            "one_obligation": report["obligations_after_duplicate"] == 1,
            "duplicate_no_event": report["duplicate_added_events"] == 0,
            "duplicate_no_inference": report["duplicate_added_runs"] == 0,
            "next_step_prepared": report["next_step_status"] in {"needs_context", "proposed"},
            "separate_specialist": report["specialist_separate"],
            "notice_confirmed": report["notice_outcome"] == "confirmed",
            "notice_receipted": report["notice_receipts"] == 1,
            "echo_suppressed": report["echo_suppressed"],
            "reminder_once": report["reminders_delivered"] == 1
            and report["reminders_delivered_on_repeat"] == 0,
            "correction_reflected": report["correction_is_current_answer"]
            and report["correction_advances_epoch"],
            "cancellation": report["cancellation_retires_obligation"]
            and report["no_open_reminder_after_cancellation"],
            "nothing_after_cancel": report["sent_after_cancellation"] == 0,
        },
        "G1",
    )
    return report


def _move_payload(
    ctx: TrustedContext, handoff: SpecialistHandoff, slot: ScheduleWindow
) -> ActionPayload:
    if handoff.schedule is None:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "schedule handoff has no repair snapshot")
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    return ActionPayload(
        owner_id=ctx.owner_id,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target=handoff.schedule.calendar_id,
        arguments={
            "calendar_id": handoff.schedule.calendar_id,
            "event_id": handoff.schedule.provider_event_id,
            "etag": handoff.schedule.expected_provider_revision,
            "title": BLOCK_TITLE,
            "start": to_text(slot.start),
            "end": to_text(slot.end),
        },
        obligation_id=handoff.obligation_id,
        obligation_revision=handoff.obligation_revision,
        policy_revision=POLICY_REVISION,
    )


async def run_g2_demo(path: Path | None = None) -> dict[str, Any]:
    """Gate G2 replay: schedule change and study deadline through the same services."""
    path = _new_database(path, "pa-g2-")
    ctx = _ctx()
    clock = VirtualClock(FIXTURE_NOW)
    deadline = await seed_d5_workflow(path)
    schedule = await seed_d5_workflow(path, SpecialistDomain.SCHEDULE)
    report: dict[str, Any] = {"fixture_only": True, "gate": "G2"}
    with open_store(path) as store:
        report["recovered_at_start"] = _startup_recovery(store, ctx, clock)
        deadline = deadline.model_copy(update={"owner_epoch": _epoch(store, ctx)})
        service = NextStepService(store, clock, fixture_role_model())
        study = await service.prepare(ctx, deadline)
        meeting = await service.prepare(ctx, schedule)
        repair = meeting.result.repair
        report["deadline_status"] = study.result.status
        report["schedule_status"] = meeting.result.status
        report["repair_state"] = None if repair is None else repair.state.value
        report["specialist_trace"] = {
            "mcp_protocol": meeting.trace.protocol_version,
            "mcp_calls": list(meeting.trace.called_tools),
            "episode_calls": meeting.trace.budget.calls_used,
        }
        if repair is None or repair.state is not RepairState.PROPOSED or repair.slot is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "the meeting repair proposed no slot")
        if schedule.schedule is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "schedule handoff has no snapshot")

        calendar = FakeCalendar(clock, str(CALENDAR_CONNECTION))
        current = schedule.schedule.current
        calendar.add_event(
            schedule.schedule.provider_event_id,
            current.start,
            current.end,
            etag=schedule.schedule.expected_provider_revision,
        )
        channel = _owner_channel(clock)
        actions = ActionService(store)

        # The exact calendar change waits for the owner; the preview carries the one-use nonce.
        payload = _move_payload(ctx, schedule, repair.slot)
        store.connections.register_connection(
            ctx,
            Connection(
                connection_id=CALENDAR_CONNECTION,
                owner_id=ctx.owner_id,
                provider="calendar_fixture",
                provider_principal="principal_calendar_fixture",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            clock.now(),
        )
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=f"{schedule.schedule.provider_event_id}:{payload.arguments['etag']}",
            now=clock.now(),
            target_connection_id=CALENDAR_CONNECTION,
        )
        if proposed.nonce is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "an owner-approval action has a nonce")
        move_id = proposed.proposal.action_id
        report["move_state_before_approval"] = proposed.state.value
        request_text = render_approval_request(
            action_id=move_id,
            payload_hash=proposed.proposal.payload_hash,
            nonce=proposed.nonce,
            preview=proposed.proposal.preview,
            expires_at=proposed.proposal.expires_at,
        )
        _, request_outcome = _notify(
            store,
            ctx,
            channel,
            clock,
            text=request_text.text,
            template="approval_request",
            intent_key=f"approval-request:{move_id}",
            obligation_id=schedule.obligation_id,
            obligation_revision=schedule.obligation_revision,
        )
        report["approval_request_sent"] = request_outcome.value

        # Dispatch before consent is refused; the owner then answers in the control chat.
        try:
            Outbox(store).dispatch(ctx, move_id, calendar, clock.now())
            report["dispatch_before_approval_refused"] = False
        except PaError:
            report["dispatch_before_approval_refused"] = True
        # The owner copies the exact command shown in the request (action ID, hash, nonce).
        approve_line = next(
            line.removeprefix("Approve: ")
            for line in request_text.text.splitlines()
            if line.startswith("Approve: /approve ")
        )
        clock.advance(timedelta(minutes=2))
        reply = InboundMessage(
            connection_id=OWNER_CONNECTION,
            provider_message_id="g2_owner_reply_1",
            chat_id=CONTROL_CHAT,
            sender_handle=OWNER_HANDLE,
            sent_at=clock.now(),
            text=approve_line,
            from_me=True,
        )
        router = _router(store, ctx, clock)
        routed = router.route(reply)
        if not isinstance(routed, OwnerCommand):
            raise PaError(ErrorCategory.VERIFIER_FAILED, "the owner's approval was not a command")
        owner_ctx = issue_trusted_context(ctx.owner_id, TrustedChannel.OWNER_CHAT, ctx.mode)
        decided = OwnerCommandHandler(ApprovalService(store)).handle(owner_ctx, routed, clock.now())
        report["approval_executed"] = decided.executed
        try:
            router.route(reply)
            report["replayed_approval_refused"] = False
        except PaError as exc:
            report["replayed_approval_refused"] = exc.category is ErrorCategory.PERMISSION_DENIED
        report["echo_suppressed"] = _echoes_suppressed(store, ctx, channel)

        # Dispatch, read back, and only then close the meeting obligation on that receipt.
        result = Outbox(store).dispatch(ctx, move_id, calendar, clock.now())
        report["move_outcome"] = result.outcome.value
        moved = calendar.readback(schedule.schedule.provider_event_id)
        report["readback_matches"] = (
            moved is not None and moved.start == repair.slot.start and moved.end == repair.slot.end
        )
        with store.db.reader() as conn:
            receipt = conn.execute(
                "SELECT receipt_id, phase FROM action_receipts WHERE owner_id = ? AND action_id = ?"
                " ORDER BY phase",
                (ctx.owner_id, move_id),
            ).fetchall()
        report["move_receipt_phases"] = [r["phase"] for r in receipt]
        obligations = ObligationService(store)
        before = obligations.get_obligation(ctx, schedule.obligation_id)
        if before is None or not receipt:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "meeting obligation or receipt missing")
        closed = obligations.close_on_receipt(
            ctx,
            schedule.obligation_id,
            expected_revision=before.revision,
            receipt_id=receipt[0]["receipt_id"],
            now=clock.now(),
        )
        report["meeting_state"] = closed.state.value
        report["meeting_receipt"] = closed.receipt_id is not None
        report["move_dispatches"] = calendar.moves
        stored = ActionService(store).get(ctx, move_id)
        report["move_state"] = None if stored is None else stored.state.value

        # The study deadline gets a notice and stays open: preparation is not submission.
        study_obligation = obligations.get_obligation(ctx, deadline.obligation_id)
        if study_obligation is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "deadline obligation missing")
        _, study_outcome = _notify(
            store,
            ctx,
            channel,
            clock,
            text=(
                f"{render_reminder_text(study_obligation)} Preparation needs more context; "
                "the assignment stays open until a submission receipt exists."
            ),
            template="next_step",
            intent_key=f"next-step:{study.preparation.proposal_id}",
            obligation_id=study_obligation.obligation_id,
            obligation_revision=study_obligation.revision,
        )
        report["deadline_notice"] = study_outcome.value
        try:
            obligations.close_on_receipt(
                ctx,
                study_obligation.obligation_id,
                expected_revision=study_obligation.revision,
                receipt_id=receipt[0]["receipt_id"],
                now=clock.now(),
            )
            report["deadline_refuses_foreign_receipt"] = False
        except PaError as exc:
            report["deadline_refuses_foreign_receipt"] = (
                exc.category is ErrorCategory.VERIFIER_FAILED
            )
        still = obligations.get_obligation(ctx, deadline.obligation_id)
        report["deadline_state"] = None if still is None else still.state.value
    _require(
        {
            "deadline_needs_context": report["deadline_status"] == "needs_context",
            "schedule_proposed": report["schedule_status"] == "proposed",
            "repair_proposed": report["repair_state"] == "proposed",
            "awaits_approval": report["move_state_before_approval"]
            == ActionState.AWAITING_APPROVAL.value,
            "request_sent": report["approval_request_sent"] == "confirmed",
            "no_dispatch_without_consent": report["dispatch_before_approval_refused"],
            "approved": report["approval_executed"],
            "replay_refused": report["replayed_approval_refused"],
            "echo_suppressed": report["echo_suppressed"],
            "moved_once": report["move_outcome"] == "confirmed" and report["move_dispatches"] == 1,
            "readback": report["readback_matches"],
            "domain_receipt": "domain_completed" in report["move_receipt_phases"],
            "meeting_closed_on_receipt": report["meeting_state"] == "closed"
            and report["meeting_receipt"],
            "deadline_notice": report["deadline_notice"] == "confirmed",
            "deadline_open": report["deadline_state"] == ObligationState.ACTIVE.value,
            "foreign_receipt_refused": report["deadline_refuses_foreign_receipt"],
        },
        "G2",
    )
    return report
