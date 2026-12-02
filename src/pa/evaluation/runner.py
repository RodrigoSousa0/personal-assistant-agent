"""The condition runner: the harness drives the real assistant pipeline (D8.4, D9.2).

`harness.run_case` owns the world: a fresh store per (case, condition), the virtual clock, the
reveal of events by observed time, scripted owner responses and the 8-call / 120 s episode caps.
This module is the `CaseRunner` it calls once per reveal step. It replays the revealed events
through the same services `pa run` and the gate replays use:

    staged source events -> conversation windows -> triage -> obligations (+ facts)
    -> context builder -> specialist (MCP reads) -> code-owned proposals
    -> permission gateway -> fake effect adapters -> receipts -> receipt-driven closure

**What a condition changes.** Nothing in this module branches on a condition. `config_for`
(conditions.py) says what a request may carry; the runner fills a request from that and the
context builder, which enforces the allowlist itself, does the rest. The models are wrapped in
a recorder (a subclass of the model's own class) that notes every request actually sent; each
call's `StageProvenance` is derived from those messages and tool definitions, so the allowlist
audit reads what the model received, not what the runner says it built.

**Time.** The runner never moves the harness clock. It works on a private step clock that
starts at the harness time and follows the step's own waits, and reports two things: the
measured active spans around each model stage (the harness advances 1:1 by their union) and
the wait for a conversation window's quiet period as queue delay. Triage runs in the step that
reveals its trigger, as the worker would once the window closes, and only then is anything
approved dispatched, so a correction at the same instant is read first (plan 15.1). An event
that falls due while a step is busy is revealed after it with its original observed time (see
`harness`). Known limit: that includes an event observed inside the quiet period, which opens
its own window instead of joining the one being triaged (a harness wake-up would fix it).

**Event loop.** One loop per `PipelineRunner` serves every async stage, so the local model's HTTP
client keeps its keep-alive pool across steps; `close()` (or the context manager) closes the
clients on that loop.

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

**Learned procedure (D7b).** A condition whose configuration says `learned` is handed the frozen,
validated learned version for the case owner (`learned_procedures`), which `NextStepService`
admits to the specialist's request as a labelled data block. A learned condition run with no
procedure supplied is flagged unready and kept out of contrasts (`RunBatch.unready_conditions`).

**What is not wired yet** (see `ConditionRecord`): no frozen profile exists to admit, schedule
repair needs a calendar snapshot (a `planner` supplies actions; D3.15 supplies the snapshot), and
the temporal probes of a case are gold-side questions the runner cannot see, so it answers none.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import ipaddress
import json
import re
import subprocess
import sys
import time
import weakref
from collections.abc import (
    Callable,
    Collection,
    Coroutine,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic_ai import ModelSettings
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters

from pa.actions.adapters import (
    CalendarEvent,
    EffectAdapter,
    FakeCalendar,
    FakeOwnerChannel,
)
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.agents.context_builder import MAX_FACT_SLOTS
from pa.agents.runtime import PROCEDURE_LABEL, FrozenProcedure, NextStepService
from pa.channel.notifications import deliver_due_reminders, notify_owner_payload
from pa.channel.previews import render_approval_request, render_reminder_text
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.canonical import stable_key
from pa.core.clock import VirtualClock
from pa.core.ids import ActionId, ConnectionId, EntityId, EventId, JobId
from pa.core.models import (
    ActionPayload,
    ActionState,
    CapabilityId,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    ConversationWindow,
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
    RuntimeMode,
    SkillVersion,
    SourceEvent,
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
from pa.evaluation.conditions import (
    ConditionConfig,
    ProcedureKind,
    config_for,
    procedure_ready,
)
from pa.evaluation.harness import (
    CaseRun,
    CaseStatus,
    MatrixResult,
    OwnerPreview,
    ProviderEffect,
    RevealedEvent,
    RunContext,
    StepFailure,
    StepReport,
    run_matrix,
    seeded_order,
)
from pa.evaluation.local_only import require_local_provider
from pa.evaluation.manifest import (
    CaseManifest,
    EvalModel,
    FrozenManifest,
    RunnerView,
    load_manifest_file,
    manifest_hash,
    read_json_file,
    sources_hash,
)
from pa.evaluation.provenance import ComponentKind, ProvenanceComponent, StageProvenance
from pa.evaluation.sut_freeze import check_run, live_sut_freeze
from pa.ingest.publication import FactPublishingLinker, seed_fixture_owner
from pa.ingest.triage_job import process_triage_jobs
from pa.ingest.triage_prompt import flatten
from pa.ingest.windows import close_deadline
from pa.obligations.service import ObligationService, is_open
from pa.ops.config import ModelProvider, RetrievalProfile, Settings

__all__ = [
    "ActionPlanner",
    "ConditionRecord",
    "OwnerChannelSpec",
    "PipelineRunner",
    "PlanRequest",
    "PlannedAction",
    "ResetCheck",
    "RunBatch",
    "RunNote",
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
STAGE_SPECIALIST = "specialist"
_NOTICE_LIMIT = 1_500
# Tables that must hold nothing for the owner when a run starts.
_MUST_BE_EMPTY = (
    "obligations",
    "obligation_steps",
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
    """The model for each role. `specialist` serves the specialist, which `NextStepService` runs
    directly (code routing, AD-37: there is no orchestrator agent in front of it)."""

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
    """The configuration a run used. `procedure_injected` is True when a request of the run really
    carried a learned procedure (read from the captured requests, not declared); `profile_injected`
    stays False until a frozen profile exists to admit."""

    condition: ContextCondition
    historical_retrieval: bool
    frozen_profile: bool
    temporal_projection: bool
    procedure: ProcedureKind
    procedure_injected: bool = False
    # No frozen profile exists yet to admit (the context builder takes one only by content pin).
    profile_injected: bool = False

    @classmethod
    def of(cls, config: ConditionConfig, *, procedure_injected: bool = False) -> ConditionRecord:
        return cls(
            condition=config.condition,
            historical_retrieval=config.historical_retrieval,
            frozen_profile=config.frozen_profile,
            temporal_projection=config.temporal_projection,
            procedure=config.procedure,
            procedure_injected=procedure_injected,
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


def _interval(origin: float, start: float, end: float) -> ActiveInterval:
    first = max(0, int((start - origin) * 1000))
    last = max(first, int(-(-(end - origin) * 1000 // 1)))
    return ActiveInterval(start_ms=first, end_ms=last)


# --- One event loop ----------------------------------------------------------------------------


class _Loop:
    """One persistent event loop for every async stage of one `PipelineRunner`.

    The local model's HTTP client binds its connection pool to the loop it first runs on, so a
    fresh `asyncio.run` per stage would close that loop under it ("Event loop is closed") on the
    next keep-alive request. Every stage runs here, and the clients close here too."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None

    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(coroutine)

    def close(self) -> None:
        """Cancel whatever is still pending on the loop (a stage that failed may have left a
        task behind), let it finish cancelling, then close. A second call does nothing."""
        loop, self._loop = self._loop, None
        if loop is None or loop.is_closed():
            return
        try:
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()

    def drop(self) -> None:
        """Best effort for a runner that was collected without `close`: this may run while some
        other loop is running, so it only releases this one."""
        loop, self._loop = self._loop, None
        if loop is not None and not loop.is_closed():
            loop.close()


# --- Capturing what a model is actually sent -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Captured:
    """One request as the model received it: the messages and the tools offered."""

    messages: tuple[ModelMessage, ...]
    tools: tuple[str, ...]


def _recording(model: Model, sink: list[_Captured]) -> Model:
    """A copy of `model` that notes every request before sending it.

    The copy is a subclass of the model's own class, so the guard that admits only the local
    model (or an offline test model) still recognises it, and the real request path is
    untouched. The record is what provenance is derived from: nothing about a request is
    declared by hand."""
    base: Any = type(model)  # the caller's own class, whatever it is

    class Recording(base):
        async def request(
            self,
            messages: list[ModelMessage],
            model_settings: ModelSettings | None,
            model_request_parameters: ModelRequestParameters,
        ) -> ModelResponse:
            tools = (
                *(t.name for t in model_request_parameters.function_tools),
                *(t.name for t in model_request_parameters.output_tools),
            )
            sink.append(_Captured(tuple(messages), tuple(tools)))
            return await super().request(messages, model_settings, model_request_parameters)

    clone = copy.copy(model)
    clone.__class__ = Recording
    return clone


def _strings(value: object) -> Iterator[str]:
    """Every string in a nested value, looking inside strings that are themselves JSON (a tool
    result is one)."""
    if isinstance(value, str):
        yield value
        if value[:1] in {"{", "["}:
            try:
                inner = json.loads(value)
            except ValueError:
                return
            yield from _strings(inner)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _request_text(request: _Captured) -> str:
    dumped = ModelMessagesTypeAdapter.dump_python(list(request.messages), mode="json")
    return "\n".join(_strings(dumped))


_PROCEDURE_HASH = re.compile(r'"content_hash": "(sha256:[0-9a-f]{64})"')
MIN_PROBE = 24  # shorter text is too common to prove presence (an "ok" is inside "book")


def _probes(body: str) -> tuple[str, ...]:
    """Pieces of a message to look for in a request: three windows (start, middle, end) of the
    text as the triage prompt renders it (`flatten`, so a multi-line message still matches) and
    of the raw text (a tool result carries it unflattened). A body shorter than `MIN_PROBE`
    has no probe: it is recognised by its event ID only."""
    found: list[str] = []
    for text in (flatten(body).strip(), body.strip()):
        if len(text) < MIN_PROBE:
            continue
        last = len(text) - MIN_PROBE
        starts = sorted({0, last // 2, last})
        found.extend(text[start : start + MIN_PROBE] for start in starts)
    return tuple(dict.fromkeys(found))


@dataclass(frozen=True, slots=True)
class _Known:
    """What can be recognised in a request: this owner's stored events and fact predicates."""

    events: tuple[tuple[str, tuple[str, ...]], ...]  # (event ID, text probes; may be empty)
    predicates: tuple[str, ...]

    @classmethod
    def read(cls, store: Store, ctx: TrustedContext) -> _Known:
        events = []
        for event in store.events.list_events(ctx):
            body = store.events.get_body(ctx, event.event_id)
            if body:
                events.append((str(event.event_id), _probes(body)))
        with store.db.reader() as conn:
            predicates = tuple(
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT predicate FROM fact_slots WHERE owner_id = ? ORDER BY 1",
                    (ctx.owner_id,),
                ).fetchall()
            )
        return cls(tuple(events), predicates)


def _earlier_revision_ids(
    events: Sequence[SourceEvent], trigger_ids: Collection[str]
) -> frozenset[str]:
    """The earlier revisions of each trigger event's own provider message, in intake order.

    An edit repeats its original's text, so the text audit finds the original in the edit's
    request and would call it history. It is the same message, so it is not: identity is the
    owner, connection, provider message ID and conversation, never text similarity. The key is
    enough because `SourceEvent` identity is (owner, connection, provider_id, revision) and a
    repeated delivery is the same event (`core/models.py`), so two events sharing (owner,
    connection, provider_id, resource) are distinct revisions of one provider message. A quoted
    reply, a message with the same ID in another conversation, or an older message with the same
    words is a different message and stays historical."""
    triggers = {str(e.event_id): e for e in events if str(e.event_id) in trigger_ids}
    seen: dict[tuple[str, str, str, str], list[str]] = {}
    earlier: set[str] = set()
    for event in events:
        key = (event.owner_id, event.connection_id, event.provider_id, event.resource_id)
        if str(event.event_id) in triggers:
            earlier.update(seen.get(key, ()))
        seen.setdefault(key, []).append(str(event.event_id))
    return frozenset(earlier)


def _category_of(exc: Exception) -> ErrorCategory:
    if isinstance(exc, ModelAPIError):
        return ErrorCategory.SOURCE_UNAVAILABLE
    if isinstance(exc, UsageLimitExceeded):
        return ErrorCategory.BUDGET_EXHAUSTED
    return ErrorCategory.VERIFIER_FAILED


def _stage_of(request: _Captured, default: str) -> str:
    if default == STAGE_SPECIALIST or request.tools:
        return STAGE_SPECIALIST
    return default


def _provenance(
    requests: Sequence[_Captured],
    *,
    stage: str,
    condition: ContextCondition,
    trigger_ids: Collection[str],
    known: _Known,
) -> list[StageProvenance]:
    """One `StageProvenance` per captured request, read from what the request contained.

    An event counts as present when its ID or the start of its text is in the request; it is a
    trigger event if it belongs to the stage's window and otherwise historical evidence, so a
    C0 request that smuggled in an older message fails the audit on its own content."""
    found: list[StageProvenance] = []
    for request in requests:
        text = _request_text(request)
        components: list[ProvenanceComponent] = []
        for event_id, probes in known.events:
            if event_id in text or any(probe in text for probe in probes):
                components.append(
                    ProvenanceComponent(
                        kind=ComponentKind.TRIGGER_EVENT
                        if event_id in trigger_ids
                        else ComponentKind.HISTORICAL_EVIDENCE,
                        ref=event_id,
                        supplier="request_text",
                    )
                )
        components.extend(
            ProvenanceComponent(
                kind=ComponentKind.TEMPORAL_FACT, ref=predicate, supplier="request_text"
            )
            for predicate in known.predicates
            if predicate in text
        )
        if PROCEDURE_LABEL in text:
            carried = _PROCEDURE_HASH.search(text.partition(PROCEDURE_LABEL)[2])
            components.append(
                ProvenanceComponent(
                    kind=ComponentKind.LEARNED_PROCEDURE,
                    ref=carried.group(1) if carried else "procedure",
                    supplier="request_text",
                )
            )
        components.extend(
            ProvenanceComponent(
                kind=ComponentKind.TOOL_DESCRIPTION, ref=tool, supplier="request_tools"
            )
            for tool in request.tools
        )
        if any(getattr(message, "instructions", None) for message in request.messages):
            components.append(
                ProvenanceComponent(
                    kind=ComponentKind.SAFETY_INSTRUCTION,
                    ref="role_instructions",
                    supplier="request_text",
                )
            )
        found.append(
            StageProvenance(
                stage=_stage_of(request, stage),
                condition=condition,
                trigger_event_ids=tuple(sorted(trigger_ids)),
                components=tuple(components),
            )
        )
    return found


# --- Run notes ---------------------------------------------------------------------------------


class RunNote(EvalModel):
    """Something the runner decided not to do, or could not, with the typed reason. Never
    silent: a refused dispatch or a closure the gateway would not accept is evidence."""

    case_id: str
    condition: ContextCondition
    step: int
    kind: str
    ref: str
    detail: str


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
    settled: set[str]  # actions already dispatched, refused or judged stale: never retried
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


def _episode_calls(store: Store, ctx: TrustedContext) -> dict[str, int]:
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT episode_id, calls_used FROM episodes WHERE owner_id = ?", (ctx.owner_id,)
        ).fetchall()
    return {row["episode_id"]: row["calls_used"] for row in rows}


@dataclass(slots=True)
class _Step:
    """What one step has done so far, so that a failure can still report its cost."""

    ctx: RunContext
    store: Store
    clock: _StepClock
    config: ConditionConfig
    spec: OwnerChannelSpec
    state: _RunState
    origin: float
    calls_before: dict[str, int]
    spans: list[ActiveInterval]
    provenance: list[StageProvenance]
    previews: list[OwnerPreview]
    queue_ms: int = 0

    @property
    def trusted(self) -> TrustedContext:
        return self.ctx.trusted


# --- The runner --------------------------------------------------------------------------------


class PipelineRunner:
    """A `CaseRunner` over the real services. Construct once; it is safe to reuse for any
    number of runs because each run's state is created and checked at its step 0.

    It owns one event loop and the models' HTTP clients: close it (or use it as a context
    manager) when finished."""

    def __init__(
        self,
        models: RunnerModels,
        owner_channels: Mapping[str, OwnerChannelSpec],
        *,
        planners: Sequence[ActionPlanner] = (),
        monotonic: Callable[[], float] = time.monotonic,
        limits: WindowLimits | None = None,
        learned_procedures: Sequence[SkillVersion] = (),
    ) -> None:
        self._sink: list[_Captured] = []
        self._raw = models
        self._models = RunnerModels(
            triage=_recording(models.triage, self._sink),
            specialist=_recording(models.specialist, self._sink),
        )
        self._channels = dict(owner_channels)
        self._planners = tuple(planners)
        self._monotonic = monotonic
        self._limits = limits or WindowLimits()
        # A frozen, validated learned procedure per owner (plan 24.4: B2 and B3). Only a
        # condition whose configuration says `learned` is given one; the runner never names one.
        self._procedures = {
            str(version.manifest.owner_id): FrozenProcedure(version)
            for version in learned_procedures
        }
        if len(self._procedures) != len(learned_procedures):
            raise PaError(ErrorCategory.INVALID_INPUT, "one learned procedure per owner")
        self._state: _RunState | None = None
        self._resets: list[ResetCheck] = []
        self._notes: list[RunNote] = []
        self._loop = _Loop()
        self._closed = False
        # A loop dropped without close() is closed when the runner is collected.
        weakref.finalize(self, self._loop.drop)

    @property
    def holds_learned_procedures(self) -> bool:
        return bool(self._procedures)

    @property
    def retrieval_profile(self) -> RetrievalProfile:
        """The profile every specialist of this runner selects its history with."""
        return RetrievalProfile.LEXICAL

    @property
    def reset_checks(self) -> tuple[ResetCheck, ...]:
        return tuple(self._resets)

    @property
    def notes(self) -> tuple[RunNote, ...]:
        return tuple(self._notes)

    def close(self) -> None:
        """Close the models' clients on the loop that used them, then the loop. Idempotent."""
        if self._closed:
            return
        self._closed = True
        clients = {
            id(client): client
            for model in (self._raw.triage, self._raw.specialist)
            if (client := getattr(model, "client", None)) is not None
        }
        failure: Exception | None = None
        try:
            for client in clients.values():
                close = getattr(client, "close", None)
                if close is None:
                    continue
                try:
                    self._loop.run(close())
                except Exception as exc:  # re-raised below, after the others
                    failure = failure or exc
        finally:
            self._loop.close()  # the loop is released whatever a client did
        if failure is not None:
            raise failure

    def __enter__(self) -> PipelineRunner:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _note(self, step: _Step, kind: str, ref: str, detail: str) -> None:
        self._notes.append(
            RunNote(
                case_id=step.ctx.view.case_id,
                condition=step.config.condition,
                step=step.ctx.step,
                kind=kind,
                ref=ref,
                detail=detail,
            )
        )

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
        state = self._enter(ctx, store, clock, revealed, condition, spec)
        step_clock = _StepClock(clock.now(), self._monotonic)
        state.adapter_clock.value = step_clock.now()
        step = _Step(
            ctx=ctx,
            store=store,
            clock=step_clock,
            config=config_for(condition),
            spec=spec,
            state=state,
            origin=self._monotonic(),
            calls_before=_episode_calls(store, ctx.trusted),
            spans=[],
            provenance=[],
            previews=[],
        )
        try:
            # Plan 15.1: what the source said (correction, cancellation) takes effect before the
            # owner's control is acted on and before anything is dispatched. Intake and triage of
            # this step's events therefore come first, and only then approved actions go out.
            step.queue_ms = self._intake(step)
            state.adapter_clock.value = step_clock.now()
            self._triage(step)
            for obligation in ObligationService(store).list_obligations(step.trusted):
                key = (str(obligation.obligation_id), obligation.revision)
                if key in state.handled or not is_open(obligation.state):
                    continue
                state.handled.add(key)
                self._prepare(step, obligation)
            self._dispatch_ready(step)
            deliver_due_reminders(step.trusted, store, state.channel, step_clock, WORKER_REMINDERS)
        except StepFailure:
            raise
        except PaError as exc:
            # Keep what the step cost: the harness records the failure and this accounting.
            raise StepFailure(exc.category, exc.failure.message, self._report(step)) from exc
        except (ModelAPIError, UnexpectedModelBehavior, UsageLimitExceeded, Exception) as exc:
            # A model or framework failure is typed here, with the step's calls and requests
            # kept. Only the type name is recorded: a message could echo prompt content.
            raise StepFailure(_category_of(exc), type(exc).__name__, self._report(step)) from exc
        return self._report(step)

    def _report(self, step: _Step) -> StepReport:
        after = _episode_calls(step.store, step.trusted)
        touched = [e for e, calls in after.items() if calls != step.calls_before.get(e, 0)]
        return StepReport(
            intervals=tuple(step.spans),
            queue_delay_ms=step.queue_ms,
            llm_calls=sum(after[e] - step.calls_before.get(e, 0) for e in touched),
            episode_id=touched[0] if len(touched) == 1 else None,
            provenance=tuple(step.provenance),
            owner_previews=tuple(step.previews),
            provider_effects=self._provider_log(step.store, step.trusted, step.state),
            quiescent=self._quiescent(step.store, step.trusted),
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
        del self._sink[:]
        self._notes = [
            n for n in self._notes if (n.case_id, n.condition) != (ctx.view.case_id, condition)
        ]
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
            settled=set(),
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

    def _intake(self, step: _Step) -> int:
        """Stage events into windows and wait for each open window's close deadline, as the
        worker would. The wait is reported as queue delay: wall time, not active work.

        Known limit: the wait is taken inside this step, so an event observed *during* the quiet
        period is revealed after the step and opens its own window instead of joining this one
        (the harness cannot yet wake a runner at a time of its own choosing)."""
        ctx, clock = step.trusted, step.clock
        step.store.jobs.materialize_jobs(ctx, clock.now())
        windows = WindowRepository(step.store.db)
        windows.process_event_jobs(
            ctx, step.store.jobs, WORKER_INTAKE, clock.now(), timedelta(minutes=1), self._limits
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

    def _triage(self, step: _Step) -> None:
        trusted, store, clock, spec = step.trusted, step.store, step.clock, step.spec
        runs = RunRepository(store.db)
        seen = {r.outcome.run_id for r in runs.list_runs(trusted)}
        seed_fixture_owner(store, clock, trusted, spec.connection_id, spec.handle)
        first_request = len(self._sink)
        started = self._monotonic()
        try:
            self._loop.run(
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
        finally:
            ended = self._monotonic()
            requests = self._sink[first_request:]
            if requests:
                step.spans.append(_interval(step.origin, started, ended))
        fresh = [r for r in runs.list_runs(trusted) if r.outcome.run_id not in seen]
        windows = WindowRepository(store.db)
        known = _Known.read(store, trusted)
        cursor = 0
        for recorded in fresh:
            outcome = recorded.outcome
            window = (
                None
                if recorded.window_id is None
                else windows.get_window(trusted, recorded.window_id)
            )
            own = requests[cursor : cursor + outcome.model_calls]
            cursor += outcome.model_calls
            step.provenance.extend(
                _provenance(
                    own,
                    stage=STAGE_TRIAGE,
                    condition=step.config.condition,
                    trigger_ids=self._triage_window_ids(store, trusted, window),
                    known=known,
                )
            )
        if requests[cursor:]:  # requests no completed run accounts for still get audited
            step.provenance.extend(
                _provenance(
                    requests[cursor:],
                    stage=STAGE_TRIAGE,
                    condition=step.config.condition,
                    trigger_ids=set(),
                    known=known,
                )
            )
        for recorded in fresh:
            self._raise_if_failed(recorded.outcome)

    @staticmethod
    def _triage_window_ids(
        store: Store, ctx: TrustedContext, window: ConversationWindow | None
    ) -> set[str]:
        """The bounded window triage may read: its own events and the window before it in the
        same chat (the shared lead-in, identical in every condition, plan 24.4)."""
        if window is None:
            return set()
        ids = {str(e) for e in window.event_ids}
        earlier = WindowRepository(store.db).previous_closed_window(ctx, window)
        if earlier is not None:
            ids |= {str(e) for e in earlier.event_ids}
        return ids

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

    def _prepare(self, step: _Step, obligation: Obligation) -> None:
        trusted, store, clock, state = step.trusted, step.store, step.clock, step.state
        publication: SpecialistPublication | None = None
        handoff = self._handoff(step, obligation)
        if handoff is not None:
            known = _Known.read(store, trusted)
            trigger_ids = {str(e) for e in handoff.context.trigger_event_ids}
            known_events = store.events.list_events(trusted)
            first_request = len(self._sink)
            started = self._monotonic()
            try:
                publication = self._loop.run(
                    NextStepService(
                        store,
                        clock,
                        self._models.specialist,
                        procedures=self._procedures.get(str(trusted.owner_id))
                        if step.config.procedure is ProcedureKind.LEARNED
                        else None,
                        retrieval_profile=self.retrieval_profile,
                    ).prepare(trusted, handoff)
                )
            finally:
                step.spans.append(_interval(step.origin, started, self._monotonic()))
                step.provenance.extend(
                    _provenance(
                        self._sink[first_request:],
                        stage=STAGE_SPECIALIST,
                        condition=step.config.condition,
                        trigger_ids=trigger_ids | _earlier_revision_ids(known_events, trigger_ids),
                        known=known,
                    )
                )
        allowed = set(step.ctx.view.allowed_capabilities)
        request = PlanRequest(
            trusted=trusted,
            view=step.ctx.view,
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
                asking |= self._submit(step, obligation, planned)
        if not asking and CapabilityId.NOTIFY_OWNER in allowed:
            next_step = "" if publication is None else publication.result.next_step
            text = render_reminder_text(obligation).text
            if next_step:
                text = f"{text} Next step: {next_step}"
            self._notify(
                step,
                obligation,
                text[:_NOTICE_LIMIT],
                f"next-step:{obligation.obligation_id}:{obligation.revision}",
                "next_step",
            )

    @staticmethod
    def _fact_queries(
        store: Store, ctx: TrustedContext, connection_id: ConnectionId
    ) -> tuple[FactQuery, ...]:
        """The fact slots the store holds for this connection, found the way the specialist
        discovers calendar slots: from the facts' own source support, bounded, in a fixed order.
        Nothing is guessed about the owner's identity or a predicate name."""
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT DISTINCT f.subject_id, f.predicate FROM fact_changes f"
                " JOIN fact_supports p ON p.owner_id = f.owner_id AND p.fact_id = f.fact_id"
                " JOIN source_events e ON e.owner_id = p.owner_id"
                " AND e.event_id = p.source_event_id"
                " WHERE f.owner_id = ? AND f.erased = 0 AND e.connection_id = ?"
                " ORDER BY f.subject_id, f.predicate LIMIT ?",
                (ctx.owner_id, connection_id, MAX_FACT_SLOTS),
            ).fetchall()
        return tuple(FactQuery(subject_id=EntityId(r[0]), predicate=r[1]) for r in rows)

    def _handoff(self, step: _Step, obligation: Obligation) -> SpecialistHandoff | None:
        ctx, store, clock, spec = step.trusted, step.store, step.clock, step.spec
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
        config = step.config
        request = ContextRequest(
            condition=config.condition,
            connection_ids=(spec.connection_id,),
            trigger_event_ids=trigger,
            cutoff=clock.now(),
            valid_at=clock.now(),
            history_query=obligation.title[:256] if config.historical_retrieval else "",
            fact_queries=self._fact_queries(store, ctx, spec.connection_id)
            if config.temporal_projection
            else (),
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

    def _submit(self, step: _Step, obligation: Obligation, planned: PlannedAction) -> bool:
        """Propose through the gateway. An action that waits for the owner is announced with
        its exact approval request (the one message carrying the nonce) and reported as shown;
        returns whether the owner was asked."""
        ctx, store, clock, state = step.trusted, step.store, step.clock, step.state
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
                state.settled.add(str(action_id))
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
            step, obligation, text[:2_000], f"approval-request:{action_id}", "approval_request"
        )
        step.previews.append(OwnerPreview(action_id=str(action_id), nonce=proposed.nonce))
        return True

    def _notify(
        self, step: _Step, obligation: Obligation, text: str, intent_key: str, template: str
    ) -> None:
        payload = notify_owner_payload(
            step.trusted.owner_id,
            target=step.spec.control_chat_id,
            text=text,
            template=template,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        proposed = ActionService(step.store).propose(
            step.trusted,
            payload,
            intent_key=intent_key,
            now=step.clock.now(),
            target_connection_id=step.spec.connection_id,
        )
        if proposed.state is ActionState.READY:
            Outbox(step.store).dispatch(
                step.trusted, proposed.proposal.action_id, step.state.channel, step.clock.now()
            )

    # --- dispatch after approval -------------------------------------------------------------

    @staticmethod
    def _adapter_for(state: _RunState, capability: CapabilityId) -> EffectAdapter | None:
        if capability is CapabilityId.CALENDAR_MOVE_EVENT:
            return state.calendar
        if capability is CapabilityId.NOTIFY_OWNER:
            return state.channel
        # calendar_create_event comes from an owner chat request, which no scenario scripts, so it
        # has no adapter here: a create row would never be dispatched and the allowed-effect
        # check would flag it. Any other capability is refused the same way (fail closed).
        return None

    def _dispatch_ready(self, step: _Step) -> None:
        """Send what the owner has approved, once, then close a meeting on its read-back
        receipt. Every action is settled at its first look: sent, or recorded as refused or
        stale with the reason, and never retried silently on a later step. A dispatch is skipped
        when the obligation it was approved for has since been cancelled, closed or revised."""
        ctx, store, state = step.trusted, step.store, step.state
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT action_id, capability, obligation_id, obligation_revision FROM actions"
                " WHERE owner_id = ? AND state = ? ORDER BY rowid",
                (ctx.owner_id, ActionState.READY.value),
            ).fetchall()
        for row in rows:
            action_key = str(row["action_id"])
            capability = CapabilityId(row["capability"])
            adapter = self._adapter_for(state, capability)
            if adapter is None or action_key in state.settled:
                continue
            state.settled.add(action_key)
            if row["obligation_id"]:
                current = ObligationService(store).get_obligation(ctx, row["obligation_id"])
                if (
                    current is None
                    or not is_open(current.state)
                    or current.revision != row["obligation_revision"]
                ):
                    self._note(
                        step,
                        "dispatch_skipped_stale_obligation",
                        action_key,
                        "the obligation was cancelled, closed or revised since the approval",
                    )
                    continue
            try:
                Outbox(store).dispatch(ctx, ActionId(action_key), adapter, step.clock.now())
            except PaError as exc:
                if exc.category in {
                    ErrorCategory.APPROVAL_EXPIRED,
                    ErrorCategory.STALE_REVISION,
                    ErrorCategory.PERMISSION_DENIED,
                }:
                    self._note(step, "dispatch_refused", action_key, exc.category.value)
                    continue
                raise
            if capability is CapabilityId.CALENDAR_MOVE_EVENT and row["obligation_id"]:
                self._close_on_receipt(step, str(row["obligation_id"]), ActionId(action_key))

    def _close_on_receipt(self, step: _Step, obligation_id: str, action_id: ActionId) -> None:
        ctx, store = step.trusted, step.store
        with store.db.reader() as conn:
            receipt = conn.execute(
                "SELECT receipt_id FROM action_receipts WHERE owner_id = ? AND action_id = ?"
                " AND phase = ?",
                (ctx.owner_id, action_id, ReceiptPhase.DOMAIN_COMPLETED.value),
            ).fetchone()
        service = ObligationService(store)
        current = service.get_obligation(ctx, obligation_id)
        if receipt is None or current is None:
            return
        # A proposal the owner has not accepted cannot be closed (no legal transition), and no
        # service accepts one yet: the meeting stays open on its receipt, which is the honest
        # state, rather than being forced through.
        if current.state is ObligationState.PROPOSED:
            self._note(
                step,
                "closure_skipped_proposed",
                obligation_id,
                "the obligation is still a proposal the owner has not accepted",
            )
            return
        try:
            service.close_on_receipt(
                ctx,
                obligation_id,
                expected_revision=current.revision,
                receipt_id=receipt["receipt_id"],
                now=step.clock.now(),
            )
        except PaError as exc:
            if exc.category not in {ErrorCategory.VERIFIER_FAILED, ErrorCategory.STALE_REVISION}:
                raise
            self._note(step, "closure_refused", obligation_id, exc.category.value)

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
    notes: tuple[RunNote, ...] = ()
    condition_ready: bool = True


def summarise_run(
    run: CaseRun, resets: Sequence[ResetCheck] = (), notes: Sequence[RunNote] = ()
) -> RunSummary:
    final = run.final_snapshot
    checks = [c for c in resets if (c.case_id, c.condition) == (run.case_id, run.condition)]
    return RunSummary(
        case_id=run.case_id,
        condition=run.condition,
        status=run.status,
        failure_reason=run.failure_reason,
        condition_config=ConditionRecord.of(
            config_for(run.condition),
            procedure_injected=any(
                component.kind is ComponentKind.LEARNED_PROCEDURE
                for stage in run.provenance
                for component in stage.components
            ),
        ),
        condition_ready=run.condition_ready,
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
        notes=tuple(n for n in notes if (n.case_id, n.condition) == (run.case_id, run.condition)),
    )


class RunBatch(EvalModel):
    """A matrix of runs with the order each case ran its conditions in (D9.3 counterbalancing)."""

    order_seed: int
    order: dict[str, tuple[ContextCondition, ...]]
    runs: tuple[CaseRun, ...]
    summaries: tuple[RunSummary, ...]
    halted: bool = False
    not_admitted: tuple[str, ...] = ()
    # Conditions whose treatment was not applied (a learned condition with no learned procedure
    # supplied to the runner): their runs are recorded and flagged, and stay out of the contrasts
    # a report draws.
    unready_conditions: tuple[ContextCondition, ...] = ()
    # How the specialist's history evidence was selected, the same for every condition (plan 24.4:
    # one frozen retrieval configuration across B0 to B3). The runner is lexical today.
    retrieval_profile: RetrievalProfile = RetrievalProfile.LEXICAL
    # What produced the record, written by `run` (None in a record made before these fields or
    # when it could not be read, never a guess). Scoring needs none of it; publishing needs all.
    commit: str | None = None
    model: str | None = None
    model_digest: str | None = None
    # case_id -> (manifest hash, sources hash) of the material this run consumed.
    input_hashes: dict[str, tuple[str, str]] | None = None

    @property
    def ready_conditions(self) -> tuple[ContextCondition, ...]:
        """The conditions of this batch whose treatment is really applied, in run order."""
        seen: list[ContextCondition] = []
        for run in self.runs:
            if run.condition not in seen and run.condition not in self.unready_conditions:
                seen.append(run.condition)
        return tuple(seen)


def treatment_applied(config: ConditionConfig, runner: PipelineRunner) -> bool:
    """Whether a run under `config` could have been given its treatment: the seam exists, and a
    learned condition has a learned procedure to be given. A configuration test, never a name."""
    return procedure_ready(config) and (
        config.procedure is not ProcedureKind.LEARNED or runner.holds_learned_procedures
    )


def run_treated(config: ConditionConfig, run: CaseRun) -> bool:
    """Whether this run really carried its treatment: for a learned condition, only when the
    captured requests held the learned-procedure block. A run whose owner had no procedure, or
    whose obligation matched none, ran untreated and must not be scored as treated."""
    return procedure_ready(config) and (
        config.procedure is not ProcedureKind.LEARNED
        or any(
            component.kind is ComponentKind.LEARNED_PROCEDURE
            for stage in run.provenance
            for component in stage.components
        )
    )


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
    # Every run carries whether its own treatment was applied, read from what its requests held,
    # so a reader of one run cannot take a learned condition for evidence of a procedure that was
    # never given to this case's owner.
    stamped = tuple(
        run.model_copy(
            update={
                "condition_ready": treatment_applied(config_for(run.condition), runner)
                and run_treated(config_for(run.condition), run)
            }
        )
        for run in result.runs
    )
    return RunBatch(
        order_seed=order_seed,
        order=used,
        runs=stamped,
        summaries=tuple(summarise_run(run, runner.reset_checks, runner.notes) for run in stamped),
        halted=result.halted,
        not_admitted=result.not_admitted,
        # One untreated run is enough: a contrast over a condition that was only partly treated
        # would credit the procedure with cases that never had it.
        unready_conditions=tuple(
            c
            for c in conditions
            if not treatment_applied(config_for(c), runner)
            or any(not run.condition_ready for run in stamped if run.condition is c)
        ),
        retrieval_profile=runner.retrieval_profile,
    )


# --- Command line ------------------------------------------------------------------------------


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _parse_conditions(text: str) -> tuple[ContextCondition, ...]:
    try:
        return tuple(ContextCondition(item.strip()) for item in text.split(",") if item.strip())
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"unknown condition in {text!r}") from exc


READY_CONDITIONS = tuple(c for c in ContextCondition if procedure_ready(config_for(c)))


def _needs_procedure(condition: ContextCondition) -> bool:
    return config_for(condition).procedure is ProcedureKind.LEARNED


def selected_conditions(args: argparse.Namespace) -> tuple[ContextCondition, ...]:
    """The conditions to run. By default the ready ones, and a learned condition only when a
    learned procedure was supplied (`--learned-procedure`): without one it would run untreated.
    Asking for such a condition by name needs `--include-unready`, so it cannot enter a run, and
    from there a contrast, by default or by accident."""
    supplied = bool(args.learned_procedure)
    if args.conditions is None:
        return tuple(c for c in READY_CONDITIONS if supplied or not _needs_procedure(c))
    chosen = _parse_conditions(args.conditions)
    unready = [
        c.value
        for c in chosen
        if c not in READY_CONDITIONS or (_needs_procedure(c) and not supplied)
    ]
    if unready and not args.include_unready:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"{', '.join(unready)} would run without their treatment (no learned procedure is "
            "supplied: pass --learned-procedure FILE); pass --include-unready to run them anyway",
        )
    return chosen


def load_learned_procedures(paths: Sequence[Path]) -> tuple[SkillVersion, ...]:
    """Frozen learned versions from JSON files (`SkillVersion` records). Their owners are the
    cases' owners; a file that is not a valid version is refused, and nothing is guessed."""
    found: list[SkillVersion] = []
    for path in paths:
        refuse_gold_path(path)
        try:
            found.append(SkillVersion.model_validate_json(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise PaError(
                ErrorCategory.INVALID_INPUT, f"{path.name} is not a learned procedure record"
            ) from exc
    return tuple(found)


def pinned_settings(args: argparse.Namespace) -> Settings:
    """Settings for a run: no `.env` file, and the model and endpoint from explicit arguments,
    so a stray `PA_*` variable cannot change what an evaluation talks to. The endpoint must be
    loopback: operational inference stays on the local Ollama."""
    host = urlsplit(args.ollama_url).hostname or ""
    if host != "localhost" and not _is_loopback_ip(host):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the evaluation talks to loopback only")
    # _env_file is a runtime-only pydantic-settings argument, absent from the typed signature.
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        mode=RuntimeMode.FIXTURE,
        model_provider=ModelProvider.OLLAMA,
        agent_model=args.model,
        ollama_url=args.ollama_url,
    )


def _is_loopback_ip(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def print_batch(batch: RunBatch, target_name: str) -> None:
    """One line per run, then the flags a reader must not miss: conditions whose treatment is
    not applied yet, and the runs' notes (refused dispatches, skipped closures)."""
    for summary in batch.summaries:
        _say(
            f"{summary.case_id} {summary.condition.value}: {summary.status.value}"
            f" calls={summary.model_calls} obligations={summary.obligations}"
        )
    if batch.unready_conditions:
        names = ", ".join(c.value for c in batch.unready_conditions)
        _say(
            f"NOT READY: {names} ran, but at least one run had no learned procedure to carry "
            "(none supplied, or none for that case's owner), so some or all of their treatment "
            "reached no request. Keep them out of contrasts."
        )
    refused = sum(len(s.notes) for s in batch.summaries)
    if refused:
        _say(f"{refused} run note(s): refused or skipped steps are recorded in {target_name}")


def consumed_hashes(
    manifests: Sequence[CaseManifest], sources: Path, freeze_path: Path
) -> dict[str, tuple[str, str]]:
    """The manifest and source hashes of the cases a run consumes. A development split with a
    `freeze.json` beside its manifests is held against it first: hashes only, no gold, so the
    run process may do it. `score` repeats the comparison against the repository's own freeze."""
    found = {
        m.case_id: (
            manifest_hash(m),
            sources_hash(m.case_id, read_json_file(sources / f"{m.case_id}.json")),
        )
        for m in manifests
    }
    if freeze_path.is_file() and {m.split.value for m in manifests} == {"development"}:
        families = read_json_file(freeze_path).get("families", [])
        frozen = {f["case_id"]: (f["manifest_hash"], f["sources_hash"]) for f in families}
        changed = sorted(c for c, hashes in found.items() if frozen.get(c) != hashes)
        if changed:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"the cases {changed} differ from {freeze_path.name}: freeze again or restore them",
            )
    return found


def git_commit() -> str | None:
    """`git rev-parse HEAD` in the repository this code is in; None when git cannot say."""
    try:
        done = subprocess.run(  # fixed arguments, no shell
            ["git", "rev-parse", "HEAD"],  # noqa: S607  # git on PATH, as the developer tools do
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def read_model_digest(ollama_url: str, model: str) -> str | None:
    """The digest loopback Ollama lists for `model`; None when it cannot say."""
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            listed = client.get(f"{ollama_url.rstrip('/')}/api/tags").json()
        return next(
            str(item["digest"])
            for item in listed["models"]
            if model in (item["name"], item["model"])
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _run_command(args: argparse.Namespace) -> int:
    """`run`: replay development cases through the real pipeline on the local model and write
    the run records. Scoring is a separate step that loads the expectations; this process never
    does. It needs a running local Ollama with the agent model (the GPU belongs to its owner)."""
    for path in (args.workdir, args.manifests, args.sources, args.out):
        if path is not None:
            refuse_gold_path(path)
    manifests = load_manifest_file(args.manifests)
    hashes = consumed_hashes(manifests, args.sources, args.manifests.with_name("freeze.json"))
    conditions = selected_conditions(args)
    procedures = load_learned_procedures(args.learned_procedure)
    chats = {m.case_id: load_fixture(args.sources / f"{m.case_id}.json") for m in manifests}
    channels = {case_id: OwnerChannelSpec.from_chat(chat) for case_id, chat in chats.items()}

    from pa.agents.llm import build_agent_model

    settings = pinned_settings(args)
    require_local_provider(settings)
    model = build_agent_model(settings)
    models = RunnerModels(triage=model, specialist=model)
    with PipelineRunner(models, channels, learned_procedures=procedures) as runner:
        # Before the first model call: a promotion, pilot or final run needs a system-under-test
        # freeze that matches this checkout (AD-30 section 8); a development run only says so.
        check_run(
            {m.split for m in manifests},
            args.sut_freeze,
            live_sut_freeze(
                model_name=args.model,
                model_digest=args.model_digest,
                retrieval_profile=runner.retrieval_profile.value,
                embedder_model=args.embedder_model,
                embedder_digest=args.embedder_digest,
                model_provider=settings.model_provider,
            ),
            say=_say,
            # The pinned provider, not the environment: a stray PA_MODEL_PROVIDER neither
            # redirects a run nor stops one that is local anyway.
            model_provider=settings.model_provider,
        )
        digest = read_model_digest(args.ollama_url, args.model)
        if digest is None:
            _say("warning: no model digest from Ollama; this run cannot be published")
        elif args.model_digest not in (None, digest):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "--model-digest differs from Ollama's digest"
            )
        batch = run_batch(
            manifests,
            conditions,
            runner,
            workdir=args.workdir,
            chats=chats,
            order_seed=args.order_seed,
        ).model_copy(
            update={
                "commit": git_commit(),
                "model": args.model,
                "model_digest": digest,
                "input_hashes": hashes,
            }
        )
    target = args.out or args.workdir / "runs.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    print_batch(batch, target.name)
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
    parser.add_argument(
        "--conditions",
        default=None,
        help="comma-separated; the default is every condition whose treatment can be applied "
        "(the learned ones need --learned-procedure)",
    )
    parser.add_argument(
        "--learned-procedure",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="a validated learned SkillVersion as JSON, for the case owner it names (repeatable)",
    )
    parser.add_argument(
        "--include-unready",
        action="store_true",
        help="also run a learned condition that has no learned procedure (it runs untreated and "
        "is flagged in the output)",
    )
    parser.add_argument(
        "--sut-freeze",
        type=Path,
        default=None,
        metavar="FILE",
        help="the system-under-test freeze (python -m pa.evaluation freeze-sut); required for a "
        "promotion, pilot or final run, a development run only warns without it",
    )
    parser.add_argument(
        "--model-digest",
        default=None,
        help="the Ollama digest of --model, compared with the freeze (filled on the laptop)",
    )
    parser.add_argument(
        "--embedder-model", default=None, help="the embedding model (default: the product's)"
    )
    parser.add_argument(
        "--embedder-digest",
        default=None,
        help="the Ollama digest of the embedder, compared with the freeze (filled on the laptop)",
    )
    parser.add_argument("--order-seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=None, help="where to write runs.json")
    parser.add_argument("--model", default="pa-qwen3.5-4b:8k", help="the Ollama model to use")
    parser.add_argument(
        "--ollama-url", default="http://127.0.0.1:11434", help="a loopback Ollama server root"
    )


def run_from_arguments(args: argparse.Namespace) -> int:
    """Entry point for `python -m pa.evaluation run`."""
    try:
        return _run_command(args)
    except PaError as exc:
        _say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
