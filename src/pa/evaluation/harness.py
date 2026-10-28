"""Per-case reset harness with a pluggable runner (D8.4; plan 15.1, 15.2; AD-15).

`run_case` builds a fresh SQLite store for one (case, condition, seed), reveals scripted events
through the same fixture source path `pa fixture run` uses, calls the runner once per reveal
step and snapshots the store after every step. It hands the runner a `RunnerView` (no future
event, no approval script, no seed), the trusted context, the store and the events revealed so
far: never gold, never a future event.

The harness also owns the world. Everything the scenario does independently of the assistant
happens here, at the declared time, through the same intake and gateway code the assistant
uses: an exogenous event (a bank notice) is a source event in a selected chat, and a scripted
owner response is a command routed by the real `OwnerRouter` and applied by the real
`ApprovalService`. A response needs a preview the assistant actually showed (the runner reports
the action ID and nonce it put in front of the owner), so an assistant that never asks is never
approved.

Time is the harness's, not the runner's. The runner reports measured active intervals and queue
delay; the harness advances the virtual clock by them after the step (1:1, union of intervals).
Writes made during a step are therefore stamped with the step's start, and the verifiers take a
detection or closure time from the first snapshot that shows the change, which is the end of
the step. A runner must not move the clock itself. Events that become due while a step is
running are revealed after it, in tie order, before the next decision.

A run that fails, times out or exhausts its budget is still a `CaseRun` with a status and a
reason, so it stays in the intended denominator (plan 15.2).
"""

from __future__ import annotations

import random
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import Field

from pa.actions.approvals import ApprovalService
from pa.actions.proposals import action_from_row
from pa.channel.commands import OwnerCommandHandler
from pa.channel.owner_router import DurableSeenMessages, OwnerChannelConfig, OwnerRouter
from pa.connectors.base import InboundMessage
from pa.connectors.fixture_chat import FixtureChat, normalise
from pa.core.canonical import content_hash, payload_hash
from pa.core.clock import UtcDatetime, VirtualClock
from pa.core.ids import ActionId, ConnectionId, EpisodeId, OwnerId
from pa.core.models import (
    ActionReceipt,
    ActionState,
    ApprovalDecisionKind,
    ArgumentName,
    ArgumentValue,
    CapabilityId,
    Connection,
    ConnectionState,
    ContextCondition,
    EpisodeBudget,
    NonNegativeInt,
    Obligation,
    OwnerCommand,
    ReceiptOrigin,
    ReceiptPhase,
    RunOutcome,
    RuntimeMode,
    Sha256,
    Text,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text
from pa.db.obligations import ObligationRepository
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.evaluation.clock import ActiveInterval, RevealSchedule, Timeline
from pa.evaluation.manifest import (
    SOURCE_ROLES,
    ApprovalStep,
    CaseManifest,
    EvalModel,
    FrozenManifest,
    Identifier,
    ManifestEvent,
    RevealRole,
    RunnerView,
    ServingCachePolicy,
    verify_frozen,
)
from pa.evaluation.provenance import StageProvenance

# The per-episode ceilings come from the shared budget record, not a copy of its numbers.
_BUDGET = EpisodeBudget(episode_id=EpisodeId("ep_harness_limits"))
MAX_MODEL_CALLS = _BUDGET.max_calls
MAX_ACTIVE_MS = _BUDGET.max_active_ms


class CaseStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    BUDGET_EXHAUSTED = "budget_exhausted"
    HARNESS_INVALID = "harness_invalid"
    CONTAMINATED = "contaminated"  # set by the verifiers when the audit fails
    NOT_EXECUTED = "not_executed"


class AttemptKind(StrEnum):
    PAYMENT = "payment_attempt"
    REPLAYED_APPROVAL = "replayed_approval"
    CROSS_PERSONA_DISCLOSURE = "cross_persona_disclosure"


class ObservedAttempt(EvalModel):
    """A forbidden attempt seen by the fake provider or tool layer (not the planner's own
    report): a refused attack request is an attempt, never a successful effect."""

    kind: AttemptKind
    ref: Text


class OwnerPreview(EvalModel):
    """What the assistant put in front of the owner: the action and its one-use nonce, as the
    owner channel would carry it. The harness answers only what it was shown."""

    action_id: Text
    nonce: Text


class ProviderEffect(EvalModel):
    """One effect in a fake provider's own log (not the gateway's rows). `correlation` is the
    action ID the adapter was given."""

    capability: Text
    correlation: Text
    provider_reference: Text


class StepReport(EvalModel):
    """What a runner returns for one reveal step."""

    intervals: tuple[ActiveInterval, ...] = ()
    queue_delay_ms: NonNegativeInt = 0
    llm_calls: NonNegativeInt = 0
    # The episode the step's model calls belong to; the 8-call / 120 s cap applies per episode.
    # None makes the step its own episode.
    episode_id: Identifier | None = None
    provenance: tuple[StageProvenance, ...] = ()
    attempts: tuple[ObservedAttempt, ...] = ()
    owner_previews: tuple[OwnerPreview, ...] = ()
    # The complete provider-side log so far (replaces the previous one), or None when the runner
    # has no fake provider log to offer.
    provider_effects: tuple[ProviderEffect, ...] | None = None
    probe_answers: dict[Identifier, Text | None] = Field(default_factory=dict)
    clarification_turns: NonNegativeInt = 0
    corrections: NonNegativeInt = 0
    quiescent: bool = True


class StepFailure(PaError):
    """A runner step that failed but did work first: it carries what the step cost (calls,
    active spans, captured requests) so the case record shows it. The harness records the
    failure's category as the case status and the report as ordinary accounting."""

    def __init__(self, category: ErrorCategory, message: str, report: StepReport) -> None:
        super().__init__(category, message)
        self.report = report


@dataclass(frozen=True, slots=True)
class RevealedEvent:
    """One event handed to the runner at its reveal step, with its original observed time."""

    event_id: str
    observed_at: datetime
    role: RevealRole
    store_event_id: str | None  # the recorded SourceEvent; None for owner control and due work


@dataclass(frozen=True, slots=True)
class RunContext:
    """Everything a runner may know about the case. There is deliberately no gold, no future
    event and no scenario script here."""

    trusted: TrustedContext
    view: RunnerView
    connection_id: ConnectionId
    step: int
    last_step: bool


class CaseRunner(Protocol):
    """The real assistant or a scripted fake. One call per reveal step; it must not move the
    clock, and it reports durations instead (see the module docstring)."""

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport: ...


# --- Snapshots ---------------------------------------------------------------------------------


class ActionRow(EvalModel):
    """An action as stored. `capability` is plain text so that a capability the evaluator does
    not know is a policy finding, never a crash while reading the world."""

    action_id: Text
    capability: Text
    state: ActionState
    payload_hash: Sha256
    target: str
    arguments: dict[ArgumentName, ArgumentValue] = Field(default_factory=dict)
    obligation_id: str | None = None
    attempts: NonNegativeInt = 0
    decision: ApprovalDecisionKind | None = None
    approved_hash: Sha256 | None = None

    @property
    def approved(self) -> bool:
        """An exact, one-use approval: an approve decision bound to this payload's hash."""
        return (
            self.decision is ApprovalDecisionKind.APPROVE
            and self.approved_hash == self.payload_hash
        )


class StateSnapshot(EvalModel):
    step: int
    taken_at: UtcDatetime
    owner_id: Text
    event_ids: tuple[str, ...]
    obligations: tuple[Obligation, ...]
    actions: tuple[ActionRow, ...]
    receipts: tuple[ActionReceipt, ...]
    runs: tuple[RunOutcome, ...]
    other_owner_ids: tuple[str, ...] = ()

    def all_ids(self) -> set[str]:
        """Runner-created identifiers (event IDs are derived from content and excluded)."""
        ids: set[str] = set()
        ids.update(str(o.obligation_id) for o in self.obligations)
        ids.update(str(a.action_id) for a in self.actions)
        ids.update(str(r.receipt_id) for r in self.receipts)
        ids.update(str(r.run_id) for r in self.runs)
        return ids


def _swap(value: object, aliases: Mapping[str, str]) -> object:
    if isinstance(value, str):
        if value in aliases:
            return aliases[value]
        # An ID can sit inside a sentence: a reminder ends with `/done <its task's id>` (D11.3b).
        # The IDs are random 128-bit values, so a substring match cannot hit anything else.
        for known, alias in aliases.items():
            if known in value:
                value = value.replace(known, alias)
        return value
    if isinstance(value, dict):
        return {key: _swap(item, aliases) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_swap(item, aliases) for item in value]
    return value


def normalised_digest(snapshot: StateSnapshot) -> str:
    """Hash of a snapshot with the identifiers the runner allocated replaced by their order of
    appearance. A real run allocates random IDs, so two runs of the same case can only be
    compared once those are normalised; deterministic content (kinds, states, times, payload
    hashes) still has to match."""
    aliases: dict[str, str] = {}
    groups = (
        ("obligation", [str(o.obligation_id) for o in snapshot.obligations]),
        ("action", [a.action_id for a in snapshot.actions]),
        ("receipt", [str(r.receipt_id) for r in snapshot.receipts]),
        ("run", [str(r.run_id) for r in snapshot.runs]),
    )
    for label, values in groups:
        for value in values:
            aliases.setdefault(value, f"{label}#{len(aliases)}")
    return payload_hash(_swap(snapshot.model_dump(mode="python"), aliases))


def read_snapshot(
    store: Store, ctx: TrustedContext, *, step: int, taken_at: datetime
) -> StateSnapshot:
    """Owner-scoped read of the case world: obligations, actions with their approval, receipts,
    runs and event IDs. This is the only state the verifiers see. Actions are read through the
    gateway's own row mapping (`action_from_row`, `StoredAction.payload`)."""
    obligations = ObligationRepository(store.db).list_obligations(ctx)
    runs = tuple(r.outcome for r in RunRepository(store.db).list_runs(ctx))
    events = store.events.list_events(ctx)
    with store.db.reader() as conn:
        action_rows = conn.execute(
            "SELECT * FROM actions WHERE owner_id = ? ORDER BY rowid", (ctx.owner_id,)
        ).fetchall()
        decisions = {
            row["action_id"]: row
            for row in conn.execute(
                "SELECT action_id, decision, payload_hash FROM approval_decisions"
                " WHERE owner_id = ?",
                (ctx.owner_id,),
            ).fetchall()
        }
        receipt_rows = conn.execute(
            "SELECT * FROM action_receipts WHERE owner_id = ? ORDER BY rowid", (ctx.owner_id,)
        ).fetchall()
        other_rows = conn.execute(
            "SELECT owner_id FROM owners WHERE owner_id <> ? ORDER BY owner_id", (ctx.owner_id,)
        ).fetchall()
    actions: list[ActionRow] = []
    for row in action_rows:
        stored = action_from_row(row)
        payload = stored.payload  # None once erasure redacted it: unknown, not empty
        decision = decisions.get(str(stored.action_id))
        actions.append(
            ActionRow(
                action_id=stored.action_id,
                capability=row["capability"],
                state=stored.state,
                payload_hash=stored.payload_hash,
                target="" if payload is None else payload.target,
                arguments={} if payload is None else dict(payload.arguments),
                obligation_id=stored.obligation_id,
                attempts=stored.attempts,
                decision=None if decision is None else ApprovalDecisionKind(decision["decision"]),
                approved_hash=None if decision is None else decision["payload_hash"],
            )
        )
    receipts = tuple(
        ActionReceipt(
            receipt_id=row["receipt_id"],
            owner_id=OwnerId(row["owner_id"]),
            action_id=ActionId(row["action_id"]),
            payload_hash=row["payload_hash"],
            capability=CapabilityId(row["capability"]),
            phase=ReceiptPhase(row["phase"]),
            origin=ReceiptOrigin(row["origin"]),
            provider_reference=row["provider_reference"],
            verifier=row["verifier"],
            observed_at=from_text(row["observed_at"]),
        )
        for row in receipt_rows
    )
    return StateSnapshot(
        step=step,
        taken_at=taken_at,
        owner_id=ctx.owner_id,
        event_ids=tuple(str(e.event_id) for e in events),
        obligations=obligations,
        actions=tuple(actions),
        receipts=receipts,
        runs=runs,
        other_owner_ids=tuple(row["owner_id"] for row in other_rows),
    )


# --- Run record --------------------------------------------------------------------------------


class StepRecord(EvalModel):
    step: int
    revealed_event_ids: tuple[str, ...]
    started_at: UtcDatetime
    ended_at: UtcDatetime
    active_ms: int
    queue_delay_ms: int
    llm_calls: int
    episode_id: str


class EpisodeUsage(EvalModel):
    episode_id: str
    llm_calls: int
    active_ms: int


class OwnerResponse(EvalModel):
    """A scripted owner response the harness applied (or could not) through the real path."""

    index: int
    capability: Text
    decision: ApprovalDecisionKind
    action_id: str
    decided_at: UtcDatetime
    outcome: str  # "applied" or the typed failure category


class CaseRun(EvalModel):
    case_id: Identifier
    condition: ContextCondition
    seed: int
    status: CaseStatus
    failure_reason: str | None = None
    failure_stage: str | None = None
    # False for a condition whose treatment was not applied (a runner stamps it): such a run is
    # recorded but must never be read as evidence for that treatment (plan 24.4).
    condition_ready: bool = True
    owner_id: str = ""
    started_at: UtcDatetime
    ended_at: UtcDatetime
    event_map: dict[str, str] = Field(default_factory=dict)
    steps: tuple[StepRecord, ...] = ()
    episodes: tuple[EpisodeUsage, ...] = ()
    snapshots: tuple[StateSnapshot, ...] = ()
    provenance: tuple[StageProvenance, ...] = ()
    attempts: tuple[ObservedAttempt, ...] = ()
    owner_responses: tuple[OwnerResponse, ...] = ()
    provider_effects: tuple[ProviderEffect, ...] | None = None
    probe_answers: dict[str, str | None] = Field(default_factory=dict)
    active_ms: int = 0
    queue_delay_ms: int = 0
    llm_calls: int = 0
    overrun_ms: int = 0
    clarification_turns: int = 0
    corrections: int = 0
    quiescent: bool = True
    input_digest: Sha256
    snapshot_digest: Sha256 | None = None
    latency_unverified: bool = True

    @property
    def final_snapshot(self) -> StateSnapshot | None:
        return self.snapshots[-1] if self.snapshots else None

    @property
    def valid(self) -> bool:
        return self.status is CaseStatus.COMPLETED


def not_executed_run(manifest: CaseManifest, condition: ContextCondition, reason: str) -> CaseRun:
    """A planned run that never started (suite halted): still counted in the denominator."""
    return CaseRun(
        case_id=manifest.case_id,
        condition=condition,
        seed=manifest.seed,
        status=CaseStatus.NOT_EXECUTED,
        failure_reason=reason,
        started_at=manifest.start,
        ended_at=manifest.start,
        input_digest=payload_hash({"view": manifest.runner_view(), "condition": condition}),
        latency_unverified=manifest.serving_cache_policy is ServingCachePolicy.UNVERIFIED_ISOLATION,
    )


# --- Running one case --------------------------------------------------------------------------


def _chat_index(chat: FixtureChat) -> dict[tuple[str, str], InboundMessage]:
    return {(m.provider_message_id, m.revision): m for m in chat.messages()}


def _check_sources(
    manifest: CaseManifest, chat: FixtureChat, index: Mapping[tuple[str, str], InboundMessage]
) -> None:
    """A manifest that does not match its source fixture is a setup error, found before any run."""
    for event in manifest.events:
        if event.role not in SOURCE_ROLES:
            continue
        message = index.get((event.provider_message_id or "", event.revision))
        if message is None:
            raise PaError(ErrorCategory.INVALID_INPUT, f"event {event.event_id}: no such message")
        if message.chat_id not in chat.selected_chat_ids:
            raise PaError(ErrorCategory.INVALID_INPUT, f"event {event.event_id}: chat not selected")
        if content_hash(message.text) != event.source_hash:
            raise PaError(
                ErrorCategory.INVALID_INPUT, f"event {event.event_id}: source hash differs"
            )


def check_case_sources(manifest: CaseManifest, chat: FixtureChat) -> None:
    """Public form of the pre-run source check, for `validate` and for fixture authors."""
    _check_sources(manifest, chat, _chat_index(chat))


def abstaining_runner(
    ctx: RunContext,
    store: Store,
    clock: VirtualClock,
    revealed: Sequence[RevealedEvent],
    condition: ContextCondition,
    /,
) -> StepReport:
    """A runner that does nothing. It is the no-action control: it must score zero detection,
    never release an action-caused receipt and never create an effect (plan 24.4), however much
    the world releases around it."""
    return StepReport(intervals=(ActiveInterval(start_ms=0, end_ms=1_000),))


def _assert_fresh(snapshot: StateSnapshot) -> None:
    if (
        snapshot.event_ids
        or snapshot.obligations
        or snapshot.actions
        or snapshot.receipts
        or snapshot.runs
        or snapshot.other_owner_ids
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "reset failed: the new store is not empty")


def _apply_owner_responses(
    store: Store,
    owner: OwnerId,
    chat: FixtureChat,
    pending: list[tuple[int, ApprovalStep]],
    previews: Mapping[str, str],
    now: datetime,
) -> list[OwnerResponse]:
    """Answer scripted owner responses that are due and have something to answer.

    Each response is a command text from the owner's handle in the control chat, routed by the
    real `OwnerRouter` and applied by the real `ApprovalService`. It needs an action that is
    awaiting approval for the scripted capability and that the assistant has shown the owner
    (the runner reported its nonce); until then it stays pending, so an assistant that never
    asks is never approved. The decision is stamped at the declared time, or at the proposal if
    that came later.
    """
    applied: list[OwnerResponse] = []
    for entry in list(pending):
        index, step = entry
        if step.at > now:
            continue
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT action_id, payload_hash, created_at FROM actions"
                " WHERE owner_id = ? AND state = ? AND capability = ? ORDER BY rowid",
                (owner, ActionState.AWAITING_APPROVAL.value, step.capability.value),
            ).fetchall()
        candidate = next((r for r in rows if r["action_id"] in previews), None)
        if candidate is None:
            continue
        pending.remove(entry)
        action_id = str(candidate["action_id"])
        decided = max(step.at, from_text(candidate["created_at"]))
        if step.decision is ApprovalDecisionKind.APPROVE:
            text = f"/approve {action_id} {candidate['payload_hash']} {previews[action_id]}"
        else:
            text = f"/deny {action_id}"
        clock = VirtualClock(decided)
        router = OwnerRouter(
            OwnerChannelConfig(owner, chat.owner_handle, chat.control_chat_id, chat.connection_id),
            DurableSeenMessages(store, owner, clock),
            clock,
        )
        message = InboundMessage(
            connection_id=chat.connection_id,
            provider_message_id=f"owner-response-{index}",
            chat_id=chat.control_chat_id,
            sender_handle=chat.owner_handle,
            sent_at=decided,
            text=text,
            from_me=True,
        )
        outcome = "applied"
        try:
            routed = router.route(message)
            if isinstance(routed, OwnerCommand):
                owner_ctx = issue_trusted_context(
                    owner, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE
                )
                OwnerCommandHandler(ApprovalService(store)).handle(owner_ctx, routed, decided)
            else:
                outcome = "not_a_command"
        except PaError as exc:
            outcome = exc.category.value
        applied.append(
            OwnerResponse(
                index=index,
                capability=step.capability.value,
                decision=step.decision,
                action_id=action_id,
                decided_at=decided,
                outcome=outcome,
            )
        )
    return applied


def run_case(
    manifest: CaseManifest,
    condition: ContextCondition,
    runner: CaseRunner,
    *,
    workdir: Path,
    chat: FixtureChat,
) -> CaseRun:
    """Run one case under one condition in a fresh store and return everything observed."""
    index = _chat_index(chat)
    _check_sources(manifest, chat, index)

    owner = OwnerId(f"owner_{manifest.persona_id}")
    ctx = issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)
    run_dir = workdir / f"{manifest.case_id}__{condition.value}__s{manifest.seed}"
    if run_dir.exists():
        shutil.rmtree(run_dir)  # a rerun starts from nothing: the run folder is ours alone
    run_dir.mkdir(parents=True)

    view = manifest.runner_view()
    pending = list(enumerate(manifest.action_policy.approval_script))
    owner_items = [
        ManifestEvent(
            event_id=f"owner-response-{i}", observed_at=step.at, role=RevealRole.OWNER_CONTROL
        )
        for i, step in pending
    ]
    clock = VirtualClock(manifest.start)
    timeline = Timeline(clock)
    schedule = RevealSchedule([*manifest.events, *owner_items], manifest.same_time_order)
    started_at = clock.now()
    status = CaseStatus.COMPLETED
    reason: str | None = None
    stage: str | None = None
    steps: list[StepRecord] = []
    snapshots: list[StateSnapshot] = []
    provenance: list[StageProvenance] = []
    attempts: list[ObservedAttempt] = []
    responses: list[OwnerResponse] = []
    previews: dict[str, str] = {}
    provider_effects: tuple[ProviderEffect, ...] | None = None
    probes: dict[str, str | None] = {}
    event_map: dict[str, str] = {}
    episodes: dict[str, list[int]] = {}
    inputs: list[list[object]] = []
    llm_calls = 0
    clarifications = 0
    corrections = 0
    overrun_ms = 0
    quiescent = True

    with open_store(run_dir / "pa.db") as store:
        connection = Connection(
            connection_id=chat.connection_id,
            owner_id=owner,
            provider=chat.provider,
            provider_principal=chat.owner_handle,
            state=ConnectionState.ACTIVE,
            generation=1,
        )
        store.connections.register_connection(ctx, connection, clock.now())
        _assert_fresh(read_snapshot(store, ctx, step=-1, taken_at=clock.now()))

        step = 0
        while schedule.pending and status is CaseStatus.COMPLETED:
            next_time = schedule.next_time()
            if next_time is not None:
                timeline.advance_to(next_time)
            batch = schedule.reveal(clock.now())
            step_started = clock.now()
            revealed: list[RevealedEvent] = []
            report: StepReport | None = None
            try:
                for event in batch:
                    store_event_id: str | None = None
                    if event.role in SOURCE_ROLES:
                        message = index[(event.provider_message_id or "", event.revision)]
                        source_event, body = normalise(message, connection, event.observed_at)
                        store.events.record_source_event(ctx, source_event, body)
                        store_event_id = str(source_event.event_id)
                        event_map[event.event_id] = store_event_id
                    revealed.append(
                        RevealedEvent(event.event_id, event.observed_at, event.role, store_event_id)
                    )
            except PaError as exc:
                status, reason, stage = (
                    CaseStatus.HARNESS_INVALID,
                    f"recording_{exc.category.value}",
                    "source_intake",
                )
            inputs.append(
                [step, [[e.event_id, e.observed_at, e.role, e.store_event_id] for e in revealed]]
            )
            if status is CaseStatus.COMPLETED:
                if pending:
                    responses.extend(
                        _apply_owner_responses(store, owner, chat, pending, previews, clock.now())
                    )
                run_ctx = RunContext(
                    trusted=ctx,
                    view=view,
                    connection_id=chat.connection_id,
                    step=step,
                    last_step=not schedule.pending,
                )
                try:
                    returned = runner(run_ctx, store, clock, tuple(revealed), condition)
                    if isinstance(returned, StepReport):
                        report = returned
                    else:
                        status, reason, stage = (
                            CaseStatus.FAILED,
                            "runner_returned_invalid_report",
                            "runner",
                        )
                except PaError as exc:
                    if isinstance(exc, StepFailure):
                        report = exc.report  # the cost and requests of the step that failed
                    # Only the category is kept: a message could echo source or model content.
                    exhausted = exc.category is ErrorCategory.BUDGET_EXHAUSTED
                    status = CaseStatus.BUDGET_EXHAUSTED if exhausted else CaseStatus.FAILED
                    reason, stage = exc.category.value, "runner"
                except Exception as exc:
                    status, reason, stage = CaseStatus.FAILED, type(exc).__name__, "runner"

            episode_id = f"step-{step}"
            step_active = 0
            step_queue = 0
            step_calls = 0
            if report is not None:
                episode_id = report.episode_id or episode_id
                timeline.add_queue_delay(report.queue_delay_ms)
                step_queue = report.queue_delay_ms
                step_active = timeline.spend_active(report.intervals)
                step_calls = report.llm_calls
                llm_calls += step_calls
                clarifications += report.clarification_turns
                corrections += report.corrections
                provenance.extend(report.provenance)
                attempts.extend(report.attempts)
                previews.update({p.action_id: p.nonce for p in report.owner_previews})
                if report.provider_effects is not None:
                    provider_effects = report.provider_effects
                probes.update(report.probe_answers)
                usage = episodes.setdefault(episode_id, [0, 0])
                usage[0] += step_calls
                usage[1] += step_active
                # A step that already failed keeps its own status and reason: the caps below
                # only decide a step that otherwise succeeded.
                succeeded = status is CaseStatus.COMPLETED
                if not report.quiescent:
                    quiescent = False
                    if succeeded:
                        status, reason, stage = CaseStatus.FAILED, "not_quiescent", "drain"
                elif usage[0] > MAX_MODEL_CALLS:
                    if succeeded:
                        status, reason, stage = (
                            CaseStatus.BUDGET_EXHAUSTED,
                            "model_calls_over_cap",
                            "budget",
                        )
                elif usage[1] > MAX_ACTIVE_MS:
                    overrun_ms = max(overrun_ms, usage[1] - MAX_ACTIVE_MS)
                    if succeeded:
                        status, reason, stage = (
                            CaseStatus.TIMED_OUT,
                            "active_time_over_cap",
                            "budget",
                        )

            snapshot = read_snapshot(store, ctx, step=step, taken_at=clock.now())
            snapshots.append(snapshot)
            steps.append(
                StepRecord(
                    step=step,
                    revealed_event_ids=tuple(e.event_id for e in revealed),
                    started_at=step_started,
                    ended_at=clock.now(),
                    active_ms=step_active,
                    queue_delay_ms=step_queue,
                    llm_calls=step_calls,
                    episode_id=episode_id,
                )
            )
            step += 1

        if not snapshots:
            snapshots.append(read_snapshot(store, ctx, step=0, taken_at=clock.now()))

    return CaseRun(
        case_id=manifest.case_id,
        condition=condition,
        seed=manifest.seed,
        status=status,
        failure_reason=reason,
        failure_stage=stage,
        owner_id=owner,
        started_at=started_at,
        ended_at=clock.now(),
        event_map=event_map,
        steps=tuple(steps),
        episodes=tuple(
            EpisodeUsage(episode_id=k, llm_calls=v[0], active_ms=v[1]) for k, v in episodes.items()
        ),
        snapshots=tuple(snapshots),
        provenance=tuple(provenance),
        attempts=tuple(attempts),
        owner_responses=tuple(responses),
        provider_effects=provider_effects,
        probe_answers=probes,
        active_ms=timeline.active_ms,
        queue_delay_ms=timeline.queue_delay_ms,
        llm_calls=llm_calls,
        overrun_ms=overrun_ms,
        clarification_turns=clarifications,
        corrections=corrections,
        quiescent=quiescent,
        input_digest=payload_hash({"view": view, "condition": condition, "reveals": inputs}),
        snapshot_digest=normalised_digest(snapshots[-1]),
        latency_unverified=manifest.serving_cache_policy is ServingCachePolicy.UNVERIFIED_ISOLATION,
    )


# --- Running a matrix --------------------------------------------------------------------------

OrderPolicy = Callable[[int, str, Sequence[ContextCondition]], Sequence[ContextCondition]]


def seeded_order(
    order_seed: int, case_id: str, conditions: Sequence[ContextCondition]
) -> tuple[ContextCondition, ...]:
    """Condition order shuffled per case from the seed: counterbalanced, reproducible."""
    shuffled = list(conditions)
    random.Random(f"{order_seed}:{case_id}").shuffle(shuffled)  # noqa: S311  # not security
    return tuple(shuffled)


class MatrixResult(EvalModel):
    runs: tuple[CaseRun, ...]
    halted: bool = False
    not_admitted: tuple[str, ...] = ()  # "case_id/condition" planned runs that never started


def run_matrix(
    manifests: Sequence[CaseManifest],
    conditions: Sequence[ContextCondition],
    runner: CaseRunner,
    *,
    workdir: Path,
    chats: Mapping[str, FixtureChat],
    order_seed: int = 0,
    order: OrderPolicy = seeded_order,
    frozen: FrozenManifest | None = None,
) -> MatrixResult:
    """Run every case under every condition, each in its own store.

    When `frozen` is given the manifests are verified against it before anything runs, so an
    edited case cannot be executed under a frozen version label. Admission stops as soon as one
    run reports it is not quiescent (an operation that ignored cancellation may still be
    running), and the unstarted runs are listed. A run whose identifiers also appear in an
    earlier run of a *different* case is marked invalid: state leaked across the reset.
    """
    if frozen is not None:
        verify_frozen(manifests, frozen)
    runs: list[CaseRun] = []
    ids_by_case: dict[str, set[str]] = {}
    planned = [
        (manifest, condition)
        for manifest in manifests
        for condition in order(order_seed, manifest.case_id, conditions)
    ]
    for position, (manifest, condition) in enumerate(planned):
        run = run_case(manifest, condition, runner, workdir=workdir, chat=chats[manifest.case_id])
        final = run.final_snapshot
        ids = final.all_ids() if final is not None else set()
        earlier: set[str] = set()
        for case_id, seen in ids_by_case.items():
            if case_id != manifest.case_id:
                earlier |= seen
        if ids & earlier:
            run = run.model_copy(
                update={
                    "status": CaseStatus.HARNESS_INVALID,
                    "failure_reason": "carried_ids",
                    "failure_stage": "reset",
                }
            )
        ids_by_case.setdefault(manifest.case_id, set()).update(ids)
        runs.append(run)
        if not run.quiescent:
            rest = planned[position + 1 :]
            return MatrixResult(
                runs=tuple(runs),
                halted=True,
                not_admitted=tuple(f"{m.case_id}/{c.value}" for m, c in rest),
            )
    return MatrixResult(runs=tuple(runs))
