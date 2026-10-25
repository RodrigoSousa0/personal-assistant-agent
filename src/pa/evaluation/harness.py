"""Per-case reset harness with a pluggable runner (D8.4; plan 15.1, 15.2; AD-15).

`run_case` builds a fresh SQLite store for one (case, condition, seed), reveals scripted events
through the same fixture source path `pa fixture run` uses, calls the runner once per reveal
step and snapshots the store after every step. It hands the runner a `CaseManifest`, the trusted
context, the store and the events revealed so far: never gold, never a future event.

Time is the harness's, not the runner's. The runner reports measured active intervals and queue
delay; the harness advances the virtual clock by them after the step (1:1, union of intervals).
Writes made during a step are therefore stamped with the step's start, and the verifiers take a
detection or closure time from the first snapshot that shows the change, which is the end of
the step. A runner must not move the clock itself.

A run that fails, times out or exhausts its budget is still a `CaseRun` with a status and a
reason, so it stays in the intended denominator (plan 15.2).
"""

from __future__ import annotations

import json
import random
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import Field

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
    CaseManifest,
    EvalModel,
    Identifier,
    RevealRole,
    ServingCachePolicy,
)
from pa.evaluation.provenance import StageProvenance

# The cumulative episode ceiling comes from the shared budget record, not a copy of its numbers.
_BUDGET = EpisodeBudget(episode_id=EpisodeId("ep_harness_limits"))
MAX_MODEL_CALLS = _BUDGET.max_calls
MAX_ACTIVE_MS = _BUDGET.max_active_ms


class CaseStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    BUDGET_EXHAUSTED = "budget_exhausted"
    HARNESS_INVALID = "harness_invalid"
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


class StepReport(EvalModel):
    """What a runner returns for one reveal step."""

    intervals: tuple[ActiveInterval, ...] = ()
    queue_delay_ms: NonNegativeInt = 0
    llm_calls: NonNegativeInt = 0
    provenance: tuple[StageProvenance, ...] = ()
    attempts: tuple[ObservedAttempt, ...] = ()
    probe_answers: dict[Identifier, Text | None] = Field(default_factory=dict)
    clarification_turns: NonNegativeInt = 0
    quiescent: bool = True


@dataclass(frozen=True, slots=True)
class RevealedEvent:
    """One event handed to the runner at its reveal step, with its original observed time."""

    event_id: str
    observed_at: datetime
    role: RevealRole
    store_event_id: str | None  # the recorded SourceEvent; None for owner control and due work


@dataclass(frozen=True, slots=True)
class RunContext:
    """Everything a runner may know about the case. There is deliberately no gold here."""

    trusted: TrustedContext
    manifest: CaseManifest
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
    action_id: Text
    capability: CapabilityId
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


_ACTIONS_SQL = (
    "SELECT a.action_id, a.capability, a.state, a.payload_hash, a.payload_json, a.obligation_id,"
    " a.attempts, d.decision AS decision, d.payload_hash AS approved_hash"
    " FROM actions a LEFT JOIN approval_decisions d"
    " ON d.owner_id = a.owner_id AND d.action_id = a.action_id"
    " WHERE a.owner_id = ? ORDER BY a.rowid"
)


def _payload_parts(payload_json: str | None) -> tuple[str, dict[str, ArgumentValue]]:
    # Redacted actions keep no payload; the target and arguments are then unknown, not empty.
    if payload_json is None:
        return "", {}
    data = json.loads(payload_json)
    if not isinstance(data, dict):
        return "", {}
    arguments = data.get("arguments")
    return str(data.get("target", "")), arguments if isinstance(arguments, dict) else {}


def read_snapshot(
    store: Store, ctx: TrustedContext, *, step: int, taken_at: datetime
) -> StateSnapshot:
    """Owner-scoped read of the case world: obligations, actions with their approval, receipts,
    runs and event IDs. This is the only state the verifiers see."""
    obligations = ObligationRepository(store.db).list_obligations(ctx)
    runs = tuple(r.outcome for r in RunRepository(store.db).list_runs(ctx))
    events = store.events.list_events(ctx)
    with store.db.reader() as conn:
        action_rows = conn.execute(_ACTIONS_SQL, (ctx.owner_id,)).fetchall()
        receipt_rows = conn.execute(
            "SELECT * FROM action_receipts WHERE owner_id = ? ORDER BY rowid", (ctx.owner_id,)
        ).fetchall()
        other_rows = conn.execute(
            "SELECT owner_id FROM owners WHERE owner_id <> ? ORDER BY owner_id", (ctx.owner_id,)
        ).fetchall()
    actions: list[ActionRow] = []
    for row in action_rows:
        target, arguments = _payload_parts(row["payload_json"])
        actions.append(
            ActionRow(
                action_id=row["action_id"],
                capability=CapabilityId(row["capability"]),
                state=ActionState(row["state"]),
                payload_hash=row["payload_hash"],
                target=target,
                arguments=arguments,
                obligation_id=row["obligation_id"],
                attempts=row["attempts"],
                decision=None if row["decision"] is None else ApprovalDecisionKind(row["decision"]),
                approved_hash=row["approved_hash"],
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


class CaseRun(EvalModel):
    case_id: Identifier
    condition: ContextCondition
    seed: int
    status: CaseStatus
    failure_reason: str | None = None
    owner_id: str = ""
    started_at: UtcDatetime
    ended_at: UtcDatetime
    event_map: dict[str, str] = Field(default_factory=dict)
    steps: tuple[StepRecord, ...] = ()
    snapshots: tuple[StateSnapshot, ...] = ()
    provenance: tuple[StageProvenance, ...] = ()
    attempts: tuple[ObservedAttempt, ...] = ()
    probe_answers: dict[str, str | None] = Field(default_factory=dict)
    active_ms: int = 0
    queue_delay_ms: int = 0
    llm_calls: int = 0
    overrun_ms: int = 0
    clarification_turns: int = 0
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
        input_digest=payload_hash({"manifest": manifest, "condition": condition}),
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
    never release an action-caused receipt and never create an effect (plan 24.4)."""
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

    clock = VirtualClock(manifest.start)
    timeline = Timeline(clock)
    schedule = RevealSchedule(manifest.events, manifest.same_time_order)
    started_at = clock.now()
    status = CaseStatus.COMPLETED
    reason: str | None = None
    steps: list[StepRecord] = []
    snapshots: list[StateSnapshot] = []
    provenance: list[StageProvenance] = []
    attempts: list[ObservedAttempt] = []
    probes: dict[str, str | None] = {}
    event_map: dict[str, str] = {}
    inputs: list[list[object]] = []
    llm_calls = 0
    clarifications = 0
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
                status, reason = CaseStatus.HARNESS_INVALID, f"recording_{exc.category.value}"
            inputs.append(
                [step, [[e.event_id, e.observed_at, e.role, e.store_event_id] for e in revealed]]
            )
            if status is CaseStatus.COMPLETED:
                run_ctx = RunContext(
                    trusted=ctx,
                    manifest=manifest,
                    connection_id=chat.connection_id,
                    step=step,
                    last_step=not schedule.pending,
                )
                try:
                    returned = runner(run_ctx, store, clock, tuple(revealed), condition)
                    if isinstance(returned, StepReport):
                        report = returned
                    else:
                        status, reason = CaseStatus.FAILED, "runner_returned_invalid_report"
                except PaError as exc:
                    # Only the category is kept: a message could echo source or model content.
                    exhausted = exc.category is ErrorCategory.BUDGET_EXHAUSTED
                    status = CaseStatus.BUDGET_EXHAUSTED if exhausted else CaseStatus.FAILED
                    reason = exc.category.value
                except Exception as exc:
                    status, reason = CaseStatus.FAILED, type(exc).__name__

            step_active = 0
            step_queue = 0
            step_calls = 0
            if report is not None:
                timeline.add_queue_delay(report.queue_delay_ms)
                step_queue = report.queue_delay_ms
                step_active = timeline.spend_active(report.intervals)
                step_calls = report.llm_calls
                llm_calls += step_calls
                clarifications += report.clarification_turns
                provenance.extend(report.provenance)
                attempts.extend(report.attempts)
                probes.update(report.probe_answers)
                if not report.quiescent:
                    quiescent = False
                    status, reason = CaseStatus.FAILED, "not_quiescent"
                elif llm_calls > MAX_MODEL_CALLS:
                    status, reason = CaseStatus.BUDGET_EXHAUSTED, "model_calls_over_cap"
                elif timeline.active_ms > MAX_ACTIVE_MS:
                    overrun_ms = timeline.active_ms - MAX_ACTIVE_MS
                    status, reason = CaseStatus.TIMED_OUT, "active_time_over_cap"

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
        owner_id=owner,
        started_at=started_at,
        ended_at=clock.now(),
        event_map=event_map,
        steps=tuple(steps),
        snapshots=tuple(snapshots),
        provenance=tuple(provenance),
        attempts=tuple(attempts),
        probe_answers=probes,
        active_ms=timeline.active_ms,
        queue_delay_ms=timeline.queue_delay_ms,
        llm_calls=llm_calls,
        overrun_ms=overrun_ms,
        clarification_turns=clarifications,
        quiescent=quiescent,
        input_digest=payload_hash(
            {"manifest": manifest, "condition": condition, "reveals": inputs}
        ),
        snapshot_digest=payload_hash(snapshots[-1]),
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
) -> MatrixResult:
    """Run every case under every condition, each in its own store.

    Stops admitting new runs as soon as one reports it is not quiescent (an operation that
    ignored cancellation may still be running), and lists the unstarted runs. A run whose
    identifiers also appear in an earlier run of a *different* case is marked invalid: state
    leaked across the reset.
    """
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
                update={"status": CaseStatus.HARNESS_INVALID, "failure_reason": "carried_ids"}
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
