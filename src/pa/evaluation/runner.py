"""The condition runner: the harness drives the real assistant pipeline (D8.4, D9.2).

`harness.run_case` owns the world: a fresh store per (case, condition), the virtual clock, the
reveal of events by observed time, scripted owner responses and the 8-call / 120 s episode caps.
This module is the `CaseRunner` it calls once per reveal step. It replays the revealed events
through the same services `pa run` and the gate replays use:

    staged source events -> conversation windows -> triage -> obligations (+ facts)
    -> context builder -> orchestrator and specialist (MCP reads) -> code-owned proposals
    -> permission gateway -> fake effect adapters -> receipts -> receipt-driven closure

**What a condition changes.** Nothing in this module branches on a condition. `config_for`
(conditions.py) says what a request may carry; the runner fills a request from that and the
context builder, which enforces the allowlist itself, does the rest. Every model call reports
one captured request (`StageProvenance`), so the allowlist audit reads what was really built.

**Time.** The runner never moves the harness clock. It works on a private step clock that
starts at the harness time and follows the step's own waits, and reports two things: the
measured active spans around each model stage (the harness advances 1:1 by their union) and
the wait for a conversation window's quiet period as queue delay. Triage runs in the step that
reveals its trigger, as the worker would once the window closes. An event that falls due while
a step is busy is revealed after it with its original observed time (see `harness`).

**Reveal and tie order.** The harness stages an event only when the virtual clock reaches its
observed time, so the store, and therefore every request, never holds a later event. Events at
one instant arrive in the case's frozen `same_time_order`, by default: source correction or
cancellation, then owner control (pause, revoke, forget), then ordinary source arrival, then due
work and dispatch (plan 15.1). A batch is staged in that order and triage sees it in that order.

**Isolation.** State lives in a `_RunState` created at step 0 after a checked reset (an empty
store and run folder), and every later step must match it. Nothing is kept between runs.

**Gold.** This module imports no scorer and no gold type, and a fresh process that imports it
loads none (tests enforce both). It never holds a source chat, only the three trusted values of
the owner channel, so a future message cannot be read from it either. Paths it is given are
refused when they name or contain a gold store.

**What is not wired yet** (see `ConditionRecord`): the authored and learned procedures are
recorded as configuration but `NextStepService` has no seam to inject them, schedule repair
needs a calendar snapshot (a `planner` supplies actions; D3.15 supplies the snapshot), and the
temporal probes of a case are gold-side questions the runner cannot see, so it answers none.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from pydantic_ai.models import Model

from pa.actions.adapters import (
    CalendarEvent,
    EffectAdapter,
    FakeCalendar,
    FakeOwnerChannel,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.agents.context_builder import ContextBuilder
from pa.agents.runtime import NextStepService
from pa.channel.notifications import deliver_due_reminders, notify_owner_payload
from pa.channel.previews import render_approval_request, render_reminder_text
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.canonical import stable_key
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, EntityId, EventId, JobId
from pa.core.models import (
    ActionPayload,
    ActionState,
    BuiltContext,
    CapabilityId,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    FactQuery,
    JobKind,
    JobState,
    Obligation,
    ObligationKind,
    ObligationState,
    OperationalObligation,
    ReceiptPhase,
    RunOutcome,
    RunStatus,
    SpecialistDomain,
    SpecialistHandoff,
    SpecialistPublication,
    TrustedContext,
    WindowLimits,
    WindowState,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.runs import RunRepository
from pa.db.store import Store
from pa.db.windows import WindowRepository
from pa.evaluation.clock import ActiveInterval
from pa.evaluation.conditions import ConditionConfig, ProcedureKind, config_for
from pa.evaluation.harness import (
    CaseRun,
    CaseStatus,
    MatrixResult,
    OwnerPreview,
    ProviderEffect,
    RevealedEvent,
    RunContext,
    StepReport,
    run_matrix,
    seeded_order,
)
from pa.evaluation.manifest import (
    CaseManifest,
    EvalModel,
    FrozenManifest,
    RunnerView,
    load_manifest_file,
)
from pa.evaluation.provenance import ComponentKind, ProvenanceComponent, StageProvenance
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.ingest.triage_job import process_triage_jobs
from pa.ingest.windows import close_deadline
from pa.memory.identity import IdentityService
from pa.obligations.service import ObligationService, is_open

__all__ = [
    "ActionPlanner",
    "ConditionRecord",
    "OwnerChannelSpec",
    "PipelineRunner",
    "PlanRequest",
    "PlannedAction",
    "ResetCheck",
    "RunBatch",
    "RunSummary",
    "RunnerModels",
    "main",
    "owner_channels_from_sources",
    "refuse_gold_path",
    "run_batch",
    "summarise_run",
]

WORKER_INTAKE = "eval_intake"
WORKER_TRIAGE = "eval_triage"
WORKER_REMINDERS = "eval_reminders"
CALENDAR_CONNECTION = ConnectionId("conn_eval_calendar")
STAGE_TRIAGE = "triage"
STAGE_ORCHESTRATOR = "orchestrator"
STAGE_SPECIALIST = "specialist"
# Fields of the minimal operational ledger a request may carry in every condition (plan 24.4).
LEDGER_FIELDS = tuple(OperationalObligation.model_fields)
_NOTICE_LIMIT = 1_500
# Tables that must hold nothing for the owner when a run starts.
_MUST_BE_EMPTY = (
    "obligations",
    "actions",
    "action_receipts",
    "jobs",
    "episodes",
    "runs",
    "conversation_windows",
    "fact_changes",
    "entities",
    "preparations",
    "specialist_runs",
)
_GOLD_FILES = frozenset({"expected.json"})
_GOLD_FOLDERS = frozenset({"gold", "golds"})


# --- Gold refusal ------------------------------------------------------------------------------


def refuse_gold_path(path: Path) -> None:
    """Refuse a path that names or holds an evaluation gold store.

    A tripwire by name, not the isolation mechanism: the isolation is that no module here can
    reach the gold code and that nothing hands a gold object in. It never opens the path."""
    names = {part.casefold() for part in path.parts}
    if path.name.casefold() in _GOLD_FILES or names & _GOLD_FOLDERS:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"the runner never opens a gold store: refused {path.name!r}",
        )
    try:
        is_folder = path.is_dir()
    except OSError:
        return
    if is_folder and any((path / name).exists() for name in _GOLD_FILES):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            f"the runner never opens a gold store: {path.name!r} holds expected outcomes",
        )


# --- Configuration records ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunnerModels:
    """The model for each role. `specialist` serves the orchestrator and the specialist, which
    `NextStepService` runs as two agents over one model."""

    triage: Model
    specialist: Model


@dataclass(frozen=True, slots=True)
class OwnerChannelSpec:
    """The owner's control channel: trusted configuration, three values and no message."""

    handle: str
    control_chat_id: str
    connection_id: ConnectionId

    @classmethod
    def from_chat(cls, chat: FixtureChat) -> OwnerChannelSpec:
        return cls(chat.owner_handle, chat.control_chat_id, chat.connection_id)


def owner_channels_from_sources(
    sources: Path, case_ids: Sequence[str]
) -> dict[str, OwnerChannelSpec]:
    """Read only the owner channel of each case's source fixture (`<case_id>.json`)."""
    refuse_gold_path(sources)
    return {
        case_id: OwnerChannelSpec.from_chat(load_fixture(sources / f"{case_id}.json"))
        for case_id in case_ids
    }


@dataclass(frozen=True, slots=True)
class PlanRequest:
    """What a planner may look at when an obligation has been prepared. Read-only."""

    trusted: TrustedContext
    view: RunnerView
    obligation: Obligation
    publication: SpecialistPublication | None
    calendar_readback: Callable[[str], CalendarEvent | None]
    now: datetime


@dataclass(frozen=True, slots=True)
class PlannedAction:
    """One proposed effect. The runner submits it to the gateway as it is (owner, target
    connection and capability checks happen there); nothing here dispatches."""

    payload: ActionPayload
    intent_key: str
    target_connection_id: ConnectionId


class ActionPlanner(Protocol):
    """Trusted code that turns a prepared obligation into typed proposals (the seam D3.15
    fills with calendar-aware repair). Model output never reaches this as a capability."""

    def __call__(self, request: PlanRequest, /) -> Sequence[PlannedAction]: ...


class ResetCheck(EvalModel):
    case_id: str
    condition: ContextCondition
    clean: bool
    problems: tuple[str, ...] = ()


class ConditionRecord(EvalModel):
    """The configuration a run used. `procedure_injected` is False until the specialist has a
    seam for procedures: the kind is configured and recorded, not yet shown to a model."""

    condition: ContextCondition
    historical_retrieval: bool
    frozen_profile: bool
    temporal_projection: bool
    procedure: ProcedureKind
    procedure_injected: bool = False

    @classmethod
    def of(cls, config: ConditionConfig) -> ConditionRecord:
        return cls(
            condition=config.condition,
            historical_retrieval=config.historical_retrieval,
            frozen_profile=config.frozen_profile,
            temporal_projection=config.temporal_projection,
            procedure=config.procedure,
        )


# --- Time --------------------------------------------------------------------------------------


class _StepClock(VirtualClock):
    """Wall time follows the case; active time is real (or injected for tests), so the stores'
    episode budgets measure what a model call cost while no virtual time passes during it."""

    def __init__(self, start: datetime, monotonic: Callable[[], float]) -> None:
        super().__init__(start)
        self._read = monotonic

    def monotonic(self) -> float:
        return self._read()


class _NowAdapterClock:
    """The wall time the fake providers stamp their logs with: the current step's."""

    def __init__(self, start: datetime) -> None:
        self.value = start

    def now(self) -> datetime:
        return self.value

    def monotonic(self) -> float:
        return time.monotonic()


# --- Per-run state -----------------------------------------------------------------------------


@dataclass(slots=True)
class _RunState:
    case_id: str
    condition: ContextCondition
    database: Path
    channel: FakeOwnerChannel
    calendar: FakeCalendar
    adapter_clock: _NowAdapterClock
    handled: set[tuple[str, int]]
    calendar_registered: bool = False


def _require_same_run(
    state: _RunState, ctx: RunContext, store: Store, condition: ContextCondition
) -> None:
    if (
        state.case_id != ctx.view.case_id
        or state.condition is not condition
        or state.database != store.db.path
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "runner state belongs to another run")


def _interval(origin: float, start: float, end: float) -> ActiveInterval:
    first = max(0, int((start - origin) * 1000))
    last = max(first, int(-(-(end - origin) * 1000 // 1)))
    return ActiveInterval(start_ms=first, end_ms=last)


def _episode_calls(store: Store, ctx: TrustedContext) -> dict[str, int]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT episode_id, calls_used FROM episodes WHERE owner_id = ?", (ctx.owner_id,)
        ).fetchall()
    return {row["episode_id"]: row["calls_used"] for row in rows}


# --- The runner --------------------------------------------------------------------------------


class PipelineRunner:
    """A `CaseRunner` over the real services. Construct once; it is safe to reuse for any
    number of runs because each run's state is created and checked at its step 0."""

    def __init__(
        self,
        models: RunnerModels,
        owner_channels: Mapping[str, OwnerChannelSpec],
        *,
        planners: Sequence[ActionPlanner] = (),
        monotonic: Callable[[], float] = time.monotonic,
        limits: WindowLimits | None = None,
    ) -> None:
        self._models = models
        self._channels = dict(owner_channels)
        self._planners = tuple(planners)
        self._monotonic = monotonic
        self._limits = limits or WindowLimits()
        self._state: _RunState | None = None
        self._resets: list[ResetCheck] = []

    @property
    def reset_checks(self) -> tuple[ResetCheck, ...]:
        return tuple(self._resets)

    # --- one reveal step -------------------------------------------------------------------

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        spec = self._channels.get(ctx.view.case_id)
        if spec is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no owner channel for this case")
        config = config_for(condition)
        state = self._enter(ctx, store, clock, revealed, condition, spec)
        step_clock = _StepClock(clock.now(), self._monotonic)
        state.adapter_clock.value = step_clock.now()
        origin = self._monotonic()
        spans: list[ActiveInterval] = []
        provenance: list[StageProvenance] = []
        previews: list[OwnerPreview] = []
        before = _episode_calls(store, ctx.trusted)
        trusted = ctx.trusted

        self._dispatch_ready(trusted, store, state, step_clock)
        queue_ms = self._intake(trusted, store, step_clock)
        state.adapter_clock.value = step_clock.now()
        self._triage(ctx, store, step_clock, config, spec, origin, spans, provenance)
        for obligation in ObligationService(store).list_obligations(trusted):
            key = (str(obligation.obligation_id), obligation.revision)
            if key in state.handled or not is_open(obligation.state):
                continue
            state.handled.add(key)
            self._prepare(
                ctx,
                store,
                step_clock,
                config,
                spec,
                state,
                obligation,
                origin,
                spans,
                provenance,
                previews,
            )
        self._dispatch_ready(trusted, store, state, step_clock)
        deliver_due_reminders(trusted, store, state.channel, step_clock, WORKER_REMINDERS)

        after = _episode_calls(store, trusted)
        touched = [e for e, calls in after.items() if calls != before.get(e, 0)]
        return StepReport(
            intervals=tuple(spans),
            queue_delay_ms=queue_ms,
            llm_calls=sum(after[e] - before.get(e, 0) for e in touched),
            episode_id=touched[0] if len(touched) == 1 else None,
            provenance=tuple(provenance),
            owner_previews=tuple(previews),
            provider_effects=self._provider_log(store, trusted, state),
            quiescent=self._quiescent(store, trusted),
        )

    # --- reset -----------------------------------------------------------------------------

    def _enter(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        spec: OwnerChannelSpec,
    ) -> _RunState:
        if ctx.step > 0:
            if self._state is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "a later step has no run to continue")
            _require_same_run(self._state, ctx, store, condition)
            return self._state
        self._state = None  # nothing survives from an earlier run
        problems = self._reset_problems(store, ctx.trusted, revealed)
        self._resets.append(
            ResetCheck(
                case_id=ctx.view.case_id,
                condition=condition,
                clean=not problems,
                problems=tuple(problems),
            )
        )
        if problems:
            raise PaError(ErrorCategory.INVALID_INPUT, "reset failed: " + "; ".join(problems))
        adapter_clock = _NowAdapterClock(clock.now())
        calendar = FakeCalendar(adapter_clock, str(CALENDAR_CONNECTION))
        for event_id in ctx.view.initial_state.calendar_event_ids:
            # The case names its calendar events but gives no times: one hour at the case start
            # stands in until the manifest carries them (open question for the case authors).
            calendar.add_event(
                event_id, ctx.view.start, ctx.view.start + timedelta(hours=1), etag="etag-1"
            )
        self._state = _RunState(
            case_id=ctx.view.case_id,
            condition=condition,
            database=store.db.path,
            channel=FakeOwnerChannel(
                str(spec.connection_id),
                spec.control_chat_id,
                adapter_clock,
                owner_handle=spec.handle,
            ),
            calendar=calendar,
            adapter_clock=adapter_clock,
            handled=set(),
        )
        return self._state

    @staticmethod
    def _reset_problems(
        store: Store, ctx: TrustedContext, revealed: Sequence[RevealedEvent]
    ) -> list[str]:
        problems: list[str] = []
        with store.db.reader() as conn:
            for table in _MUST_BE_EMPTY:
                count = conn.execute(
                    f"SELECT count(*) FROM {table} WHERE owner_id = ?",  # noqa: S608  # fixed names
                    (ctx.owner_id,),
                ).fetchone()[0]
                if count:
                    problems.append(f"{table} holds {count} row(s)")
            owners = conn.execute("SELECT count(*) FROM owners").fetchone()[0]
            events = {
                row["event_id"]
                for row in conn.execute("SELECT event_id FROM source_events").fetchall()
            }
        if owners > 1:
            problems.append(f"the store knows {owners} owners")
        expected = {e.store_event_id for e in revealed if e.store_event_id is not None}
        if events != expected:
            problems.append("the store holds events that were not just revealed")
        stray = sorted(
            p.name for p in store.db.path.parent.iterdir() if not p.name.startswith("pa")
        )
        if stray:
            problems.append(f"the run folder holds {len(stray)} foreign file(s)")
        return problems

    # --- intake, windows, triage -------------------------------------------------------------

    def _intake(self, ctx: TrustedContext, store: Store, clock: _StepClock) -> int:
        """Stage events into windows and wait for each open window's close deadline, as the
        worker would. The wait is reported as queue delay: wall time, not active work."""
        store.jobs.materialize_jobs(ctx, clock.now())
        windows = WindowRepository(store.db)
        windows.process_event_jobs(
            ctx, store.jobs, WORKER_INTAKE, clock.now(), timedelta(minutes=1), self._limits
        )
        deadlines = []
        for window in windows.list_windows(ctx, WindowState.OPEN):
            due = close_deadline(window, self._limits)
            if due is not None:
                deadlines.append(due[1])
        waited = 0
        if deadlines:
            target = max(deadlines)
            if target > clock.now():
                waited = int((target - clock.now()).total_seconds() * 1000)
                clock.set_wall(target)
        windows.close_due_windows(ctx, clock.now(), self._limits)
        return waited

    def _triage(
        self,
        ctx: RunContext,
        store: Store,
        clock: _StepClock,
        config: ConditionConfig,
        spec: OwnerChannelSpec,
        origin: float,
        spans: list[ActiveInterval],
        provenance: list[StageProvenance],
    ) -> None:
        trusted = ctx.trusted
        runs = RunRepository(store.db)
        seen = {r.outcome.run_id for r in runs.list_runs(trusted)}
        seed_fixture_owner(store, clock, trusted, spec.connection_id, spec.handle)
        started = self._monotonic()
        asyncio.run(
            process_triage_jobs(
                trusted,
                store,
                self._models.triage,
                FactPublishingLinker(store, clock, spec.handle),
                {spec.handle},
                clock,
                WORKER_TRIAGE,
                timedelta(minutes=3),
            )
        )
        ended = self._monotonic()
        fresh = [r for r in runs.list_runs(trusted) if r.outcome.run_id not in seen]
        if not fresh:
            return
        spans.append(_interval(origin, started, ended))
        windows = WindowRepository(store.db)
        for recorded in fresh:
            outcome = recorded.outcome
            window = (
                None
                if recorded.window_id is None
                else windows.get_window(trusted, recorded.window_id)
            )
            event_ids = () if window is None else tuple(str(e) for e in window.event_ids)
            for _ in range(outcome.model_calls):
                provenance.append(self._triage_request(config, event_ids))
        for recorded in fresh:
            self._raise_if_failed(recorded.outcome)

    @staticmethod
    def _triage_request(config: ConditionConfig, event_ids: tuple[str, ...]) -> StageProvenance:
        """What a triage request holds: the bounded window (the same in every condition, plan
        24.4), the trusted owner context and the fixed instructions."""
        components = (
            *(
                ProvenanceComponent(
                    kind=ComponentKind.TRIGGER_EVENT, ref=event_id, supplier="triage_window"
                )
                for event_id in event_ids
            ),
            ProvenanceComponent(
                kind=ComponentKind.IDENTITY_POLICY, ref="owner_handles", supplier="runner"
            ),
            ProvenanceComponent(
                kind=ComponentKind.SAFETY_INSTRUCTION, ref="triage_prompt", supplier="triage"
            ),
        )
        return StageProvenance(
            stage=STAGE_TRIAGE,
            condition=config.condition,
            trigger_event_ids=event_ids,
            components=components,
        )

    @staticmethod
    def _raise_if_failed(outcome: RunOutcome) -> None:
        """A run that did not complete ends the case with its own category: the harness
        records the status and keeps the case in the denominator."""
        if outcome.status is RunStatus.COMPLETED:
            return
        category = ErrorCategory.VERIFIER_FAILED
        if outcome.status is RunStatus.BUDGET_EXHAUSTED:
            category = ErrorCategory.BUDGET_EXHAUSTED
        elif outcome.failure is not None:
            category = outcome.failure.category
        raise PaError(category, f"triage run {outcome.status.value}")

    # --- preparation, planning, notice --------------------------------------------------------

    def _prepare(
        self,
        ctx: RunContext,
        store: Store,
        clock: _StepClock,
        config: ConditionConfig,
        spec: OwnerChannelSpec,
        state: _RunState,
        obligation: Obligation,
        origin: float,
        spans: list[ActiveInterval],
        provenance: list[StageProvenance],
        previews: list[OwnerPreview],
    ) -> None:
        trusted = ctx.trusted
        publication: SpecialistPublication | None = None
        handoff = self._handoff(trusted, store, clock, config, spec, obligation)
        if handoff is not None:
            built = ContextBuilder(store, clock).build_with_trace(trusted, handoff.context)
            started = self._monotonic()
            publication = asyncio.run(
                NextStepService(store, clock, self._models.specialist).prepare(trusted, handoff)
            )
            spans.append(_interval(origin, started, self._monotonic()))
            provenance.extend(self._specialist_requests(config, handoff, built, publication))
        allowed = set(ctx.view.allowed_capabilities)
        request = PlanRequest(
            trusted=trusted,
            view=ctx.view,
            obligation=obligation,
            publication=publication,
            calendar_readback=state.calendar.readback,
            now=clock.now(),
        )
        asking = False
        for planner in self._planners:
            for planned in planner(request):
                if planned.payload.capability not in allowed:
                    continue
                asking |= self._submit(
                    trusted, store, clock, spec, state, obligation, planned, previews
                )
        if not asking and CapabilityId.NOTIFY_OWNER in allowed:
            next_step = "" if publication is None else publication.result.next_step
            text = render_reminder_text(obligation)
            if next_step:
                text = f"{text} Next step: {next_step}"
            self._notify(
                trusted,
                store,
                clock,
                spec,
                state,
                obligation,
                text[:_NOTICE_LIMIT],
                f"next-step:{obligation.obligation_id}:{obligation.revision}",
                "next_step",
            )

    def _handoff(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: _StepClock,
        config: ConditionConfig,
        spec: OwnerChannelSpec,
        obligation: Obligation,
    ) -> SpecialistHandoff | None:
        # Deadlines and bills are read-only preparation. A meeting needs a calendar snapshot a
        # planner supplies, and travel needs the browser workflow: no specialist run for them.
        if obligation.kind not in {ObligationKind.DEADLINE, ObligationKind.BILL}:
            return None
        with store.db.reader() as conn:
            link = conn.execute(
                "SELECT window_id FROM obligation_links WHERE owner_id = ? AND obligation_id = ?"
                " ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
                (ctx.owner_id, obligation.obligation_id),
            ).fetchone()
            if link is None:
                return None
            window_id = link["window_id"]
            trigger = tuple(
                EventId(r[0])
                for r in conn.execute(
                    "SELECT event_id FROM window_events WHERE owner_id = ? AND window_id = ?"
                    " ORDER BY position",
                    (ctx.owner_id, window_id),
                ).fetchall()
            )
            job = conn.execute(
                "SELECT job_id FROM jobs WHERE owner_id = ? AND kind = ? AND dedupe_key = ?",
                (
                    ctx.owner_id,
                    JobKind.TRIAGE_WINDOW.value,
                    stable_key(JobKind.TRIAGE_WINDOW, ctx.owner_id, window_id),
                ),
            ).fetchone()
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id = ?", (ctx.owner_id,)
            ).fetchone()
        if job is None or epoch is None or not trigger:
            return None
        facts: tuple[FactQuery, ...] = ()
        if config.temporal_projection:
            subject = IdentityService(store, clock).resolve_handle(
                ctx, spec.connection_id, spec.handle
            )
            if subject is not None:
                facts = (
                    FactQuery(
                        subject_id=EntityId(subject.entity_id),
                        predicate=f"obligation.{obligation.kind.value}.when",
                    ),
                )
        request = ContextRequest(
            condition=config.condition,
            connection_ids=(spec.connection_id,),
            trigger_event_ids=trigger,
            cutoff=clock.now(),
            valid_at=clock.now(),
            history_query=obligation.title[:256] if config.historical_retrieval else "",
            fact_queries=facts,
            operational=(
                OperationalObligation(
                    obligation_id=obligation.obligation_id,
                    state=obligation.state,
                    revision=obligation.revision,
                    source_event_ids=tuple(e.source_event_id for e in obligation.evidence[:20]),
                ),
            ),
        )
        return SpecialistHandoff(
            request_key=f"eval-{obligation.obligation_id}-r{obligation.revision}"[:100],
            owner_id=ctx.owner_id,
            job_id=JobId(job["job_id"]),
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            owner_epoch=epoch[0],
            domain=SpecialistDomain.DEADLINE,
            context=request,
        )

    @staticmethod
    def _specialist_requests(
        config: ConditionConfig,
        handoff: SpecialistHandoff,
        built: BuiltContext,
        publication: SpecialistPublication,
    ) -> list[StageProvenance]:
        """One captured request per call: the orchestrator's (instructions and its one tool) and
        the specialist's (the built context, as the context builder reported it)."""
        selection, trace = built.selection, built.trace
        trigger = tuple(str(e) for e in handoff.context.trigger_event_ids)
        common = (
            ProvenanceComponent(
                kind=ComponentKind.IDENTITY_POLICY, ref="owner_context", supplier="runner"
            ),
            ProvenanceComponent(
                kind=ComponentKind.SAFETY_INSTRUCTION, ref="role_instructions", supplier="runtime"
            ),
        )
        orchestrator = StageProvenance(
            stage=STAGE_ORCHESTRATOR,
            condition=config.condition,
            trigger_event_ids=trigger,
            components=(
                *common,
                ProvenanceComponent(
                    kind=ComponentKind.TOOL_DESCRIPTION, ref="ask_specialist", supplier="runtime"
                ),
            ),
        )
        components = [
            *common,
            *(
                ProvenanceComponent(
                    kind=ComponentKind.TRIGGER_EVENT,
                    ref=str(e.evidence.source_event_id),
                    supplier="context_builder",
                )
                for e in selection.trigger
            ),
            *(
                ProvenanceComponent(
                    kind=ComponentKind.HISTORICAL_EVIDENCE,
                    ref=str(e.evidence.source_event_id),
                    supplier="context_builder",
                )
                for e in selection.history
            ),
            *(
                ProvenanceComponent(
                    kind=ComponentKind.TEMPORAL_FACT,
                    ref=f"{f.subject_id}:{f.predicate}",
                    supplier="context_builder",
                )
                for f in selection.facts
            ),
            *(
                ProvenanceComponent(
                    kind=ComponentKind.TOOL_DESCRIPTION, ref=tool, supplier="runtime"
                )
                for tool in handoff.allowed_tool_ids
            ),
            *(
                ProvenanceComponent(
                    kind=ComponentKind.OPERATIONAL_LEDGER, ref=name, supplier="context_builder"
                )
                for name in (LEDGER_FIELDS if selection.operational else ())
            ),
        ]
        if selection.profile is not None:
            components.append(
                ProvenanceComponent(
                    kind=ComponentKind.PROFILE, ref="frozen_profile", supplier="context_builder"
                )
            )
        specialist = StageProvenance(
            stage=STAGE_SPECIALIST,
            condition=config.condition,
            trigger_event_ids=trigger,
            selection=selection,
            trace=trace,
            components=tuple(components),
            profile_hash=None if selection.profile is None else selection.profile.content_hash,
        )
        return [
            *([orchestrator] * publication.trace.orchestrator_calls),
            *([specialist] * publication.trace.specialist_calls),
        ]

    def _submit(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: _StepClock,
        spec: OwnerChannelSpec,
        state: _RunState,
        obligation: Obligation,
        planned: PlannedAction,
        previews: list[OwnerPreview],
    ) -> bool:
        """Propose through the gateway. An action that waits for the owner is announced with
        its exact approval request (the one message carrying the nonce) and reported as shown;
        returns whether the owner was asked."""
        if planned.target_connection_id == CALENDAR_CONNECTION and not state.calendar_registered:
            if store.connections.get_connection(ctx, CALENDAR_CONNECTION) is None:
                store.connections.register_connection(
                    ctx,
                    Connection(
                        connection_id=CALENDAR_CONNECTION,
                        owner_id=ctx.owner_id,
                        provider="calendar_fixture",
                        provider_principal="principal_eval_calendar",
                        state=ConnectionState.ACTIVE,
                        generation=1,
                    ),
                    clock.now(),
                )
            state.calendar_registered = True
        proposed = ActionService(store).propose(
            ctx,
            planned.payload,
            intent_key=planned.intent_key,
            now=clock.now(),
            target_connection_id=planned.target_connection_id,
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            adapter = self._adapter_for(state, planned.payload.capability)
            if adapter is not None:
                Outbox(store).dispatch(ctx, action_id, adapter, clock.now())
            return False
        if proposed.state is not ActionState.AWAITING_APPROVAL or proposed.nonce is None:
            return False
        request = render_approval_request(
            action_id=action_id,
            payload_hash=proposed.proposal.payload_hash,
            nonce=proposed.nonce,
            preview=proposed.proposal.preview,
            expires_at=proposed.proposal.expires_at,
        )
        text = f"{render_reminder_text(obligation)}\n{request}"
        self._notify(
            ctx,
            store,
            clock,
            spec,
            state,
            obligation,
            text[:2_000],
            f"approval-request:{action_id}",
            "approval_request",
        )
        previews.append(OwnerPreview(action_id=str(action_id), nonce=proposed.nonce))
        return True

    def _notify(
        self,
        ctx: TrustedContext,
        store: Store,
        clock: _StepClock,
        spec: OwnerChannelSpec,
        state: _RunState,
        obligation: Obligation,
        text: str,
        intent_key: str,
        template: str,
    ) -> None:
        payload = notify_owner_payload(
            ctx.owner_id,
            target=spec.control_chat_id,
            text=text,
            template=template,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        proposed = ActionService(store).propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=clock.now(),
            target_connection_id=spec.connection_id,
        )
        if proposed.state is ActionState.READY:
            Outbox(store).dispatch(ctx, proposed.proposal.action_id, state.channel, clock.now())

    # --- dispatch after approval -------------------------------------------------------------

    @staticmethod
    def _adapter_for(state: _RunState, capability: CapabilityId) -> EffectAdapter | None:
        if capability is CapabilityId.CALENDAR_MOVE_EVENT:
            return state.calendar
        if capability is CapabilityId.NOTIFY_OWNER:
            return state.channel
        return None

    def _dispatch_ready(
        self, ctx: TrustedContext, store: Store, state: _RunState, clock: _StepClock
    ) -> None:
        """Send what the owner has approved, once, then close a meeting on its read-back
        receipt. Only the gateway's receipt closes anything; a refused or stale approval leaves
        the action and the obligation as they are."""
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT action_id, capability, obligation_id FROM actions"
                " WHERE owner_id = ? AND state = ? ORDER BY rowid",
                (ctx.owner_id, ActionState.READY.value),
            ).fetchall()
        for row in rows:
            capability = CapabilityId(row["capability"])
            adapter = self._adapter_for(state, capability)
            if adapter is None:
                continue
            action_id = ActionId(row["action_id"])
            try:
                Outbox(store).dispatch(ctx, action_id, adapter, clock.now())
            except PaError as exc:
                if exc.category in {
                    ErrorCategory.APPROVAL_EXPIRED,
                    ErrorCategory.STALE_REVISION,
                    ErrorCategory.PERMISSION_DENIED,
                }:
                    continue
                raise
            if capability is CapabilityId.CALENDAR_MOVE_EVENT and row["obligation_id"]:
                self._close_on_receipt(ctx, store, clock, str(row["obligation_id"]), action_id)

    @staticmethod
    def _close_on_receipt(
        ctx: TrustedContext,
        store: Store,
        clock: _StepClock,
        obligation_id: str,
        action_id: ActionId,
    ) -> None:
        with store.db.reader() as conn:
            receipt = conn.execute(
                "SELECT receipt_id FROM action_receipts WHERE owner_id = ? AND action_id = ?"
                " AND phase = ?",
                (ctx.owner_id, action_id, ReceiptPhase.DOMAIN_COMPLETED.value),
            ).fetchone()
        service = ObligationService(store)
        current = service.get_obligation(ctx, obligation_id)
        # A proposal the owner has not accepted cannot be closed (no legal transition), and no
        # service accepts one yet: the meeting stays open on its receipt, which is the honest
        # state, rather than being forced through.
        if receipt is None or current is None or current.state is ObligationState.PROPOSED:
            return
        try:
            service.close_on_receipt(
                ctx,
                obligation_id,
                expected_revision=current.revision,
                receipt_id=receipt["receipt_id"],
                now=clock.now(),
            )
        except PaError as exc:
            if exc.category not in {ErrorCategory.VERIFIER_FAILED, ErrorCategory.STALE_REVISION}:
                raise

    # --- report ------------------------------------------------------------------------------

    @staticmethod
    def _provider_log(
        store: Store, ctx: TrustedContext, state: _RunState
    ) -> tuple[ProviderEffect, ...]:
        """What the fake providers themselves say they did, independent of the gateway rows."""
        effects = [
            ProviderEffect(
                capability=CapabilityId.NOTIFY_OWNER.value,
                correlation=record.correlation,
                provider_reference=record.provider_message_id,
            )
            for record in state.channel.log
        ]
        with store.db.reader() as conn:
            moves = [
                row[0]
                for row in conn.execute(
                    "SELECT action_id FROM actions WHERE owner_id = ? AND capability = ?"
                    " ORDER BY rowid",
                    (ctx.owner_id, CapabilityId.CALENDAR_MOVE_EVENT.value),
                ).fetchall()
            ]
        for action_id in moves:
            effects.extend(
                ProviderEffect(
                    capability=CapabilityId.CALENDAR_MOVE_EVENT.value,
                    correlation=action_id,
                    provider_reference=ack.provider_reference,
                )
                for ack in state.calendar.lookup(action_id)
            )
        return tuple(effects)

    @staticmethod
    def _quiescent(store: Store, ctx: TrustedContext) -> bool:
        """Nothing is still leased: no operation of this run is still working."""
        return not any(job.state is JobState.LEASED for job in store.jobs.list_jobs(ctx))


# --- Run record --------------------------------------------------------------------------------


class RunSummary(EvalModel):
    """What one (case, condition) run did, derived from the harness's own `CaseRun` and the
    configuration it ran under. It holds no gold and nothing the harness does not already
    record; it exists so a reader need not walk the snapshots."""

    case_id: str
    condition: ContextCondition
    status: CaseStatus
    failure_reason: str | None
    condition_config: ConditionRecord
    reset_verified: bool
    obligations: int
    actions_proposed: int
    approvals_asked: int
    receipts: int
    model_calls: int
    model_runs: int
    input_tokens: int
    output_tokens: int
    active_ms: int
    queue_delay_ms: int
    started_at: datetime
    ended_at: datetime


def summarise_run(run: CaseRun, resets: Sequence[ResetCheck] = ()) -> RunSummary:
    final = run.final_snapshot
    checks = [c for c in resets if (c.case_id, c.condition) == (run.case_id, run.condition)]
    return RunSummary(
        case_id=run.case_id,
        condition=run.condition,
        status=run.status,
        failure_reason=run.failure_reason,
        condition_config=ConditionRecord.of(config_for(run.condition)),
        reset_verified=bool(checks) and checks[-1].clean,
        obligations=0 if final is None else len(final.obligations),
        actions_proposed=0 if final is None else len(final.actions),
        approvals_asked=0
        if final is None
        else sum(
            a.decision is not None or a.state is ActionState.AWAITING_APPROVAL
            for a in final.actions
        ),
        receipts=0 if final is None else len(final.receipts),
        model_calls=run.llm_calls,
        model_runs=0 if final is None else len(final.runs),
        input_tokens=0 if final is None else sum(r.input_tokens or 0 for r in final.runs),
        output_tokens=0 if final is None else sum(r.output_tokens or 0 for r in final.runs),
        active_ms=run.active_ms,
        queue_delay_ms=run.queue_delay_ms,
        started_at=run.started_at,
        ended_at=run.ended_at,
    )


class RunBatch(EvalModel):
    """A matrix of runs with the order each case ran its conditions in (D9.3 counterbalancing)."""

    order_seed: int
    order: dict[str, tuple[ContextCondition, ...]]
    runs: tuple[CaseRun, ...]
    summaries: tuple[RunSummary, ...]
    halted: bool = False
    not_admitted: tuple[str, ...] = ()


def run_batch(
    manifests: Sequence[CaseManifest],
    conditions: Sequence[ContextCondition],
    runner: PipelineRunner,
    *,
    workdir: Path,
    chats: Mapping[str, FixtureChat],
    order_seed: int = 0,
    frozen: FrozenManifest | None = None,
) -> RunBatch:
    """Run every case under every condition through the harness and record the order used."""
    refuse_gold_path(workdir)
    used: dict[str, tuple[ContextCondition, ...]] = {}

    def recorded_order(
        seed: int, case_id: str, wanted: Sequence[ContextCondition]
    ) -> Sequence[ContextCondition]:
        chosen = seeded_order(seed, case_id, wanted)
        used[case_id] = tuple(chosen)
        return chosen

    result: MatrixResult = run_matrix(
        manifests,
        conditions,
        runner,
        workdir=workdir,
        chats=chats,
        order_seed=order_seed,
        order=recorded_order,
        frozen=frozen,
    )
    return RunBatch(
        order_seed=order_seed,
        order=used,
        runs=result.runs,
        summaries=tuple(summarise_run(run, runner.reset_checks) for run in result.runs),
        halted=result.halted,
        not_admitted=result.not_admitted,
    )


# --- Command line ------------------------------------------------------------------------------


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _parse_conditions(text: str) -> tuple[ContextCondition, ...]:
    try:
        return tuple(ContextCondition(item.strip()) for item in text.split(",") if item.strip())
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"unknown condition in {text!r}") from exc


def _run_command(args: argparse.Namespace) -> int:
    """`run`: replay development cases through the real pipeline on the local model and write
    the run records. Scoring is a separate step that loads the expectations; this process never
    does. It needs a running local Ollama with the agent model (the GPU belongs to its owner)."""
    for path in (args.workdir, args.manifests, args.sources, args.out):
        if path is not None:
            refuse_gold_path(path)
    manifests = load_manifest_file(args.manifests)
    conditions = _parse_conditions(args.conditions)
    chats = {m.case_id: load_fixture(args.sources / f"{m.case_id}.json") for m in manifests}
    channels = {case_id: OwnerChannelSpec.from_chat(chat) for case_id, chat in chats.items()}

    from pa.agents.llm import build_agent_model
    from pa.ops.config import Settings

    model = build_agent_model(Settings())
    try:
        batch = run_batch(
            manifests,
            conditions,
            PipelineRunner(RunnerModels(triage=model, specialist=model), channels),
            workdir=args.workdir,
            chats=chats,
            order_seed=args.order_seed,
        )
    finally:
        client = getattr(model, "client", None)
        if client is not None:
            asyncio.run(client.close())
    target = args.out or args.workdir / "runs.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    for summary in batch.summaries:
        _say(
            f"{summary.case_id} {summary.condition.value}: {summary.status.value}"
            f" calls={summary.model_calls} obligations={summary.obligations}"
        )
    _say(f"wrote {target.name}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pa.evaluation.runner")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run development cases through the real pipeline")
    add_run_arguments(run)
    args = parser.parse_args(argv)
    try:
        return _run_command(args)
    except PaError as exc:
        _say(f"error: {exc}")
        return 1


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    """The `run` arguments, shared with `python -m pa.evaluation run`."""
    parser.add_argument("workdir", type=Path, help="an empty folder for the per-run stores")
    parser.add_argument("--manifests", type=Path, required=True, help="a manifests.json file")
    parser.add_argument(
        "--sources", type=Path, required=True, help="the folder of <case_id>.json source fixtures"
    )
    parser.add_argument("--conditions", default="C0,B0,B1,B2,B3")
    parser.add_argument("--order-seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=None, help="where to write runs.json")


def run_from_arguments(args: argparse.Namespace) -> int:
    """Entry point for `python -m pa.evaluation run`."""
    try:
        return _run_command(args)
    except PaError as exc:
        _say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
